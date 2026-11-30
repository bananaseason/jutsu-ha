"""Which AniList entry is this jut.su anime? Strategies in the order of how much they can be trusted.

jut.su titles are Russian («Низкоквалифицированный ниндзя»), AniList's search index is romaji / English / native
plus the fan ``synonyms`` — so a search by the Russian title alone finds about half of the library. The cure is to
search by what AniList knows and to keep the Russian title for the places it can match (the synonyms):

1. ``original`` — the site's «Оригинальное название» (romaji, kept in ``anime.title_en``) against the entry's romaji /
   English / native titles;
2. ``fuzzy``    — the same search, but every title of the entry counts, synonyms included;
3. ``slug``     — jut.su slugs are mostly romaji (``yozakura-san-chi``): searched when it adds something, accepted on a
   stricter score and only when no second entry is as good;
4. ``synonym``  — the Russian title (and aliases) searched on AniList, matched against the synonyms (and, as proof, the
   original title against the titles of what came back); a weak match must lead the runner-up;
5. ``llm``      — nothing above decided: ONE question to the LLM with the five likeliest entries already fetched
   (no further AniList request); its pick must still pass the year / episode-count check;
6. ``cached``   — a decision stored in ``anilist_match`` (the resolver uses it, no search at all).

Every accepted entry is verified against the release years of the page's facts block (± one year) and the episode
count (``match.score``). A NONE from the LLM is not remembered as an answer. AniList requests go through the
rate limiter of :class:`~jutsu_tv.artwork.providers.HttpProviders` (30/min); the LLM through :class:`LlmBudget`.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from ..artwork.match import (
    MIN_SCORE,
    TitleKind,
    best_match,
    normalize,
    queries,
    ranked,
    slug_title,
    year_conflict,
)
from ..artwork.models import Candidate
from ..artwork.providers import HttpProviders
from ..core.models import Anime
from ..core.resolve import NONE, parse_pick
from ..log import event, get_logger

STRATEGIES = ("cached", "original", "fuzzy", "slug", "synonym", "llm")
SLUG_MIN_SCORE = 88.0
SYNONYM_MIN_SCORE = 85.0
LLM_CANDIDATES = 5
LLM_YEAR_SLACK = 2
LLM_EPISODE_FACTOR = 1.5  # an entry with more episodes than the whole site listing (+2) is not this anime
MAX_RUSSIAN_QUERIES = 2

LlmFn = Callable[[str], Awaitable[str]]

PROMPT_HEAD = (
    "You match an anime from the Russian streaming site jut.su to the right AniList entry. The site lists a whole "
    "franchise under one title; the right entry is the series itself (its first season), not a movie, special or "
    "spin-off, unless only such entries are listed.\n"
    'Answer with JSON only: {"answer": "<id of the entry>"} or {"answer": "NONE"} when none of them is this anime.'
)


@dataclass(slots=True)
class LlmBudget:
    """LLM questions still allowed in this run (the resolver resets it per backfill run)."""

    remaining: int

    def take(self) -> bool:
        if self.remaining <= 0:
            return False
        self.remaining -= 1
        return True


@dataclass(slots=True)
class MatchResult:
    candidate: Candidate
    strategy: str  # one of STRATEGIES
    score: float


class AniListMatcher:
    def __init__(
        self,
        providers: HttpProviders,
        *,
        llm: LlmFn | None = None,
        llm_timeout_s: float = 20.0,
        min_score: float = MIN_SCORE,
        log: logging.Logger | None = None,
    ) -> None:
        self.providers = providers
        self.llm = llm
        self.llm_timeout_s = llm_timeout_s
        self.min_score = min_score
        self.log = log or get_logger("artwork")

    async def match(
        self,
        anime: Anime,
        *,
        originals: Sequence[str] = (),
        years: Sequence[int] = (),
        allow_llm: bool = True,
        budget: LlmBudget | None = None,
    ) -> MatchResult | None:
        """The AniList entry for ``anime`` or None. Raises ``ProviderError`` when AniList itself fails.

        ``originals``: the original titles known, the facts block's «Оригинальное название» first (default: the
        anime's ``title_en``)."""
        originals = _distinct(originals or [anime.title_en or ""])
        original = originals[0] if originals else ""
        slug_q = slug_title(anime.slug)
        asked: set[str] = set()
        seen: dict[str, Candidate] = {}

        async def search(query: str) -> list[Candidate]:
            asked.add(normalize(query))
            found = await self.providers.anilist(query)
            for cand in found:
                seen.setdefault(cand.id, cand)
            return found

        # (a) + (b): the original title(s)
        for title in originals:
            if normalize(title) in asked:
                continue
            found = await search(title)
            if hit := self._accept(anime, found, "original", [title], "official", years):
                return hit
            if hit := self._accept(anime, found, "fuzzy", [title], "all", years):
                return hit
        # slug words, when they are not the title we just searched
        if slug_q and normalize(slug_q) not in asked:
            found = await search(slug_q)
            if hit := self._accept(
                anime, found, "slug", [slug_q, *originals], "all", years, SLUG_MIN_SCORE, ambiguity_gap=True
            ):
                return hit
        # (c) the Russian title against the synonyms
        russian = _russian_queries(anime, asked)
        for query in russian:
            found = await search(query)
            proofs = [q for q in (query, *originals, slug_q) if q]
            if hit := self._accept(
                anime, found, "synonym", proofs, "all", years, SYNONYM_MIN_SCORE, ambiguity_gap=True
            ):
                return hit
        # (d) the LLM chooses among what was fetched
        if allow_llm and self.llm is not None:
            return await self._ask_llm(anime, original, list(seen.values()), years, budget)
        return None

    # --- internals --------------------------------------------------------------------------------------------

    def _accept(
        self,
        anime: Anime,
        found: list[Candidate],
        strategy: str,
        qs: Sequence[str],
        kind: TitleKind,
        years: Sequence[int],
        min_score: float | None = None,
        *,
        ambiguity_gap: bool = False,
    ) -> MatchResult | None:
        hit = best_match(
            anime,
            found,
            min_score=min_score or self.min_score,
            queries_=[q for q in qs if q],
            kind=kind,
            years=years,
            ambiguity_gap=3.0 if ambiguity_gap else 0.0,
        )
        return MatchResult(hit[0], strategy, hit[1]) if hit else None

    async def _ask_llm(
        self,
        anime: Anime,
        original: str,
        pool: list[Candidate],
        years: Sequence[int],
        budget: LlmBudget | None,
    ) -> MatchResult | None:
        assert self.llm is not None
        every = [q for q in (original, slug_title(anime.slug), anime.title_ru, *anime.aliases) if q]
        top = ranked(anime, pool, queries_=every, years=years)[
            :LLM_CANDIDATES
        ]  # a Cyrillic title scores 0 on all
        if not top:
            return None
        if budget is not None and not budget.take():
            event(self.log, "artwork.llm_skipped", slug=anime.slug, reason="budget")
            return None
        ids = [c.id for _, c in top]
        outcome = "error"
        pick: Candidate | None = None
        try:
            async with asyncio.timeout(self.llm_timeout_s):
                text = await self.llm(build_prompt(anime, original, [c for _, c in top], years))
            answer = parse_answer(text, ids)
            outcome = answer or "unparsable"
            if answer is not None and answer != NONE:
                pick = next(c for _, c in top if c.id == answer)
        except Exception as e:  # noqa: BLE001 - a dead LLM must not break artwork; the title stays unrated for now
            outcome = f"error:{type(e).__name__}"
        if pick is not None and not verified(anime, pick, years):
            outcome = f"rejected:{pick.id}"
            pick = None
        event(
            self.log,
            "artwork.llm",
            level=logging.INFO if pick is not None or outcome == NONE else logging.WARNING,
            slug=anime.slug,
            picked=outcome,
            candidates=len(top),
        )
        if pick is None:
            return None
        return MatchResult(pick, "llm", next(s for s, c in top if c.id == pick.id))


def _distinct(titles: Sequence[str]) -> list[str]:
    out: list[str] = []
    for title in titles:
        title = (title or "").strip()
        if normalize(title) and normalize(title) not in {normalize(o) for o in out}:
            out.append(title)
    return out


def _russian_queries(anime: Anime, asked: set[str]) -> list[str]:
    out: list[str] = []
    for q in queries(Anime(slug=anime.slug, title_ru=anime.title_ru, aliases=anime.aliases)):
        if normalize(q) not in asked and normalize(q) not in {normalize(o) for o in out}:
            out.append(q)
    return out[:MAX_RUSSIAN_QUERIES]


def verified(anime: Anime, cand: Candidate, years: Sequence[int]) -> bool:
    """The check an LLM pick must pass: release year (± 2) and episode count against what the site says."""
    if year_conflict(cand, years, LLM_YEAR_SLACK):
        return False
    if anime.episode_count and cand.episodes:
        return cand.episodes <= anime.episode_count * LLM_EPISODE_FACTOR + 2
    return True


def build_prompt(anime: Anime, original: str, candidates: list[Candidate], years: Sequence[int]) -> str:
    facts = [f'ru="{anime.title_ru}"']
    if original:
        facts.append(f'original="{original}"')
    facts.append(f'slug="{anime.slug}"')
    if years:
        facts.append("years=" + ", ".join(str(y) for y in years))
    if anime.episode_count:
        facts.append(f"episodes={anime.episode_count}")
    lines = []
    for cand in candidates:
        official = cand.titles[: len(cand.titles) - len(cand.synonyms)]
        parts = [f"id={cand.id}", " / ".join(official) or "?"]
        if cand.synonyms:
            parts.append("synonyms: " + "; ".join(cand.synonyms[:4]))
        parts.append(" ".join(str(x) for x in (cand.format, cand.year) if x))
        if cand.episodes:
            parts.append(f"{cand.episodes} eps")
        lines.append("- " + " | ".join(p for p in parts if p))
    return f"{PROMPT_HEAD}\nSite entry: {'; '.join(facts)}\nAniList candidates:\n" + "\n".join(lines) + "\n"


_RE_INT = re.compile(r"(?<![\w.])\d{1,9}(?![\w.])")


def parse_answer(text: str, ids: list[str]) -> str | None:
    """The chosen candidate id, ``NONE``, or None when the answer is unusable (also when it names an unknown id)."""
    pick = parse_pick(text, ids)
    if pick is not None:
        return pick
    mentioned = {m.group(0) for m in _RE_INT.finditer(text or "") if m.group(0) in ids}
    return next(iter(mentioned)) if len(mentioned) == 1 else None
