"""Pick the provider hit that is the anime we have: fuzzy title match, verified by the episode count.

``best_match`` is also what the AniList strategies of ``artwork/anilist.py`` are built from: it can look only at
the official titles or only the synonyms of a candidate, take explicit queries, verify the release years and demand a
lead over the runner-up when the evidence is weak (a slug or a Russian title).

Scores are rapidfuzz ``WRatio`` (0..100) between the normalized jut.su titles (English/original first, then the
Russian title and aliases — AniList synonyms often carry the Russian title) and every title of a candidate; a
candidate loses a little per position in the provider's ranking and ``EPISODE_PENALTY`` when both episode
counts are known and differ wildly (a 1-episode film vs. a 1000-episode series). Below ``MIN_SCORE`` nothing is
accepted and the next provider is asked.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from typing import Literal

from rapidfuzz import fuzz

from ..artwork.models import Candidate
from ..core.models import Anime

MIN_SCORE = 80.0
RANK_PENALTY = 1.5
EPISODE_PENALTY = 15.0
SEASON_PENALTY = 5.0
EPISODE_RATIO_OK = 0.5
MAX_QUERIES = 2
YEAR_PENALTY = 12.0
YEAR_SLACK = 1  # AniList's ``seasonYear`` may be a year off the site's list (winter seasons, late airing)
SHORT_QUERY = (
    5  # shorter normalized queries are compared as a whole (WRatio's partial match is far too generous)
)
AMBIGUOUS_GAP = 3.0  # a runner-up this close makes a weak (slug / Russian) match ambiguous ...
CERTAIN_SCORE = 95.0  # ... unless the best one is practically exact

TitleKind = Literal["all", "official", "synonyms"]

_PUNCT = re.compile(r"[^\w\s]+", re.UNICODE)
_SPACES = re.compile(r"\s+")


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    text = _PUNCT.sub(" ", text)
    return _SPACES.sub(" ", text).strip()


def queries(anime: Anime) -> list[str]:
    """Search strings in the order worth trying: original/English title, Russian title, aliases."""
    out: list[str] = []
    seen: set[str] = set()
    for value in (anime.title_en, anime.title_ru, *anime.aliases):
        key = normalize(value or "")
        if key and key not in seen:
            seen.add(key)
            out.append((value or "").strip())
    return out


def slug_title(slug: str) -> str:
    """jut.su slugs are mostly the romaji title (``yozakura-san-chi``, ``gray-man``): words to search AniList for.
    Empty when the slug carries nothing readable (too short, digits only)."""
    words = normalize(slug.replace("-", " ").replace("_", " "))
    return words if len(words) >= 3 and not words.replace(" ", "").isdigit() else ""


def title_score(query: str, titles: list[str]) -> float:
    nq = normalize(query)
    if not nq:
        return 0.0
    best = 0.0
    for title in titles:
        nt = normalize(title or "")
        if nt:
            ratio = fuzz.ratio if min(len(nq), len(nt)) < SHORT_QUERY else fuzz.WRatio
            best = max(best, float(ratio(nq, nt)))
    return best


def titles_of(cand: Candidate, kind: TitleKind = "all") -> list[str]:
    """The candidate's titles: ``official`` = romaji / English / native, ``synonyms`` = AniList's extra titles."""
    if kind == "all":
        return cand.titles
    if kind == "synonyms":
        return list(cand.synonyms)
    return cand.titles[: len(cand.titles) - len(cand.synonyms)]


def year_conflict(cand: Candidate, years: Sequence[int], slack: int = YEAR_SLACK) -> bool:
    """True when both sides know a year and the candidate started outside the site's years (± ``slack``)."""
    return bool(years and cand.year and not min(years) - slack <= cand.year <= max(years) + slack)


def score(
    anime: Anime,
    cand: Candidate,
    *,
    queries_: Sequence[str] | None = None,
    kind: TitleKind = "all",
    years: Sequence[int] = (),
) -> float:
    qs = queries(anime) if queries_ is None else queries_
    titles = titles_of(cand, kind)
    best = max((title_score(q, titles) for q in qs), default=0.0)
    best -= cand.rank * RANK_PENALTY
    if anime.episode_count and cand.episodes:
        ratio = min(anime.episode_count, cand.episodes) / max(anime.episode_count, cand.episodes)
        if ratio < EPISODE_RATIO_OK:
            # an entry far LONGER than the whole site listing is another show; one far shorter is usually a season
            # of the franchise the site lists as one title (or a film: the title score keeps those below)
            best -= EPISODE_PENALTY if cand.episodes > anime.episode_count else SEASON_PENALTY
    if year_conflict(cand, years):
        best -= YEAR_PENALTY
    return best


def ranked(
    anime: Anime,
    candidates: list[Candidate],
    *,
    queries_: Sequence[str] | None = None,
    kind: TitleKind = "all",
    years: Sequence[int] = (),
) -> list[tuple[float, Candidate]]:
    """Candidates with a cover, best score first."""
    scored = [
        (score(anime, c, queries_=queries_, kind=kind, years=years), c) for c in candidates if c.cover_url
    ]
    return sorted(scored, key=lambda sc: sc[0], reverse=True)


def best_match(
    anime: Anime,
    candidates: list[Candidate],
    *,
    min_score: float = MIN_SCORE,
    queries_: Sequence[str] | None = None,
    kind: TitleKind = "all",
    years: Sequence[int] = (),
    ambiguity_gap: float = 0.0,
) -> tuple[Candidate, float] | None:
    """The best-scoring candidate with a usable cover, or None when nothing reaches ``min_score``.

    ``ambiguity_gap`` > 0: a different candidate within that many points (and the best one short of
    ``CERTAIN_SCORE``) means the evidence does not decide between them: None."""
    order = ranked(anime, candidates, queries_=queries_, kind=kind, years=years)
    if not order or order[0][0] < min_score:
        return None
    best_score, best = order[0]
    rivals = (
        c for s, c in order[1:] if s >= min_score and best_score - s < ambiguity_gap and c.id != best.id
    )
    if ambiguity_gap and best_score < CERTAIN_SCORE and next(rivals, None) is not None:
        return None
    return best, best_score
