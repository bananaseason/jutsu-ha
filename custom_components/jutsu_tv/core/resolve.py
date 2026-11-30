"""LLM-assisted title resolution (``TitleResolver``): which catalogue entry does «ван пис» / «атака титанов 2» / «one piece» mean?

Pipeline of :meth:`TitleResolver.resolve`:

1. the slug itself, then the SQLite alias cache (``title_alias``: decisions made by the LLM earlier, instant);
2. fuzzy matching over the local catalogue (``matching.match``); the best candidate is *sure* when its score is
   >= ``sure_threshold`` and the runner-up is >= 8 points behind (an exact title with no other exact one counts too)
   - no LLM is asked;
3. otherwise ONE short question to an LLM with the top-N candidates (ru / en / original titles, year, episode
   count): «which entry does the user mean? answer with the slug or NONE, JSON only»; a pick is cached;
4. nothing decided locally → the ``search`` callback is run (the service's: the site's quick search, then AniList as
   the translator for English titles and fan names, ``core/alt_search.py``) and its results go through the same
   steps 2-3; when it finds nothing the undecided local candidates stay for the numbered list (not after an LLM NONE);
5. NONE, a timeout or any LLM failure → the caller's disambiguation list; with no LLM at all (or
   ``enabled = false``) the behaviour is exactly the old one: one strong match is picked, else the list.

The LLM is a plain ``async (prompt) -> text`` function, so tests pass fakes. Two transports are provided: the HA
Assist agent through ``conversation.process`` (:class:`HaAgentLlm`) and an OpenAI-compatible endpoint
(:class:`OpenAiLlm`); :func:`build_llm` chains them (HA first, direct as the fallback). Prompts are English with the
data (titles, query) in the user's language and are never logged at INFO.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from ..config import ResolverConfig
from ..core.matching import PLAUSIBLE_SCORE, STRONG_GAP, STRONG_SCORE, normalize
from ..core.models import Anime
from ..log import event, get_logger

SURE_GAP = 8  # points (0..100) the best candidate must be ahead of the runner-up to skip the LLM
EXACT = 0.99  # a score this high means the query *is* a title or alias
NONE = "NONE"  # the LLM's "none of these"

LlmFn = Callable[[str], Awaitable[str]]
MatcherFn = Callable[[str, list[Anime]], list[Any]]  # items have .anime and .score (0..1)
SearchFn = Callable[[str], Awaitable[list[Anime]]]  # the site's quick search; callers upsert the results

# how a result came about (ResolveResult.source)
SRC_SLUG, SRC_ALIAS, SRC_SURE, SRC_LLM, SRC_SINGLE, SRC_LEGACY = (
    "slug",
    "alias",
    "sure",
    "llm",
    "single",
    "legacy",
)
SRC_LLM_NONE, SRC_NONE = "llm_none", "none"

CONF_LLM = 0.9  # confidence reported for an LLM pick (cache hits report 1.0, fuzzy picks their score)


@dataclass(slots=True)
class ResolveResult:
    """``slug`` is set when the title was decided; otherwise ``candidates`` (best first) feed the numbered list."""

    slug: str | None
    confidence: float = 0.0  # 0..1
    candidates: list[Anime] = field(default_factory=list)
    source: str = SRC_NONE
    llm_used: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "slug": self.slug,
            "confidence": round(self.confidence, 3),
            "source": self.source,
            "llm_used": self.llm_used,
            "candidates": [{"slug": a.slug, "title": a.title} for a in self.candidates],
        }


# --- prompt & answer parsing ---------------------------------------------------------------------------------------

PROMPT_HEAD = (
    "You are a catalogue lookup helper for an anime streaming site, not a home assistant: do not use any tools, "
    "do not control any devices. The user typed or said an anime title; it may be a Russian or English "
    "translation, a transliteration, a nickname, an abbreviation or have typos. A said title comes from speech "
    'recognition: it may be spelled the way it sounds, with a misheard extra word or a word missing ("Харими '
    'Наджуцу" was "Хоримия"); judge by sound too. Choose the catalogue entry the '
    "user means. Sequels, seasons and films are separate entries: take the one the query names; if it names no "
    "season, prefer the main (first) series. If none of the entries is clearly the one meant, answer NONE.\n"
    'Answer with JSON only and nothing else: {"slug": "<slug of the entry>"} or {"slug": "NONE"}.\n'
)


def _year(anime: Anime) -> str | None:
    for ep in anime.episodes():
        if ep.published_at:
            return ep.published_at[:4]
    return None


def _line(n: int, anime: Anime) -> str:
    parts = [f"{n}. slug={anime.slug}", f"ru: {anime.title_ru}"]
    if anime.title_en:
        parts.append(f"en: {anime.title_en}")
    others = [a for a in anime.aliases if a and a not in (anime.title_ru, anime.title_en)]
    if others:
        parts.append("also known as: " + "; ".join(others[:4]))
    if (year := _year(anime)) is not None:
        parts.append(f"year: {year}")
    count = anime.episode_count or len(anime.episodes())
    if count:
        parts.append(f"episodes: {count}")
    if anime.kind and anime.kind != "tv":
        parts.append(f"kind: {anime.kind}")
    return " | ".join(parts)


def build_prompt(query: str, candidates: list[Anime]) -> str:
    entries = "\n".join(_line(i, a) for i, a in enumerate(candidates, 1))
    return f'{PROMPT_HEAD}\nUser query: "{query}"\nCatalogue entries:\n{entries}\n'


_RE_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_RE_OBJECT = re.compile(r"\{[^{}]*\}")
_ANSWER_KEYS = ("slug", "answer", "pick", "choice", "result")


def _is_none(value: Any) -> bool:
    return value is None or (
        isinstance(value, str) and value.strip().strip("\"'`.").upper() in (NONE, "NULL", "")
    )


def parse_pick(text: str, slugs: list[str]) -> str | None:
    """The slug the LLM chose, ``NONE`` for «none of them», or None when the answer is unusable.

    Tolerant: code fences, ``<think>`` blocks, prose around the JSON, other key names, a bare slug. A slug that is
    not among ``slugs`` is unusable (the model invented it).
    """
    known = {s.lower(): s for s in slugs}
    text = _RE_THINK.sub(" ", text or "")
    for m in _RE_OBJECT.finditer(text):
        try:
            obj = json.loads(m.group(0))
        except ValueError:
            continue
        if not isinstance(obj, dict):
            continue
        for key in _ANSWER_KEYS:
            if key in obj:
                value = obj[key]
                if _is_none(value):
                    return NONE
                if isinstance(value, str) and value.strip().lower() in known:
                    return known[value.strip().lower()]
                return None  # a JSON answer that names something unknown
    bare = text.strip().strip("`\"'. \n").lower()
    if bare in known:
        return known[bare]
    if bare.upper() == NONE:
        return NONE
    mentioned = {
        s
        for low, s in known.items()
        if re.search(rf"(?<![\w-]){re.escape(low)}(?![\w-])", text, re.IGNORECASE)
    }
    if len(mentioned) == 1:
        return next(iter(mentioned))
    if not mentioned and re.search(r"\bNONE\b", text):
        return NONE
    return None


# --- transports ----------------------------------------------------------------------------------------------------


class HaAgentLlm:
    """Asks a Home Assistant conversation agent through ``conversation.process`` (a service call with a response).

    ``ha`` is a :class:`~jutsu_tv.ha.bridge.HassBridge`: its replies are ``{"service_response": ...}``."""

    def __init__(self, ha: Any, agent_id: str, *, timeout_s: float = 8.0, language: str = "en") -> None:
        self.ha = ha
        self.agent_id = agent_id
        self.timeout_s = timeout_s
        self.language = language

    async def __call__(self, prompt: str) -> str:
        async with asyncio.timeout(self.timeout_s):
            data = await self.ha.call_service(
                "conversation",
                "process",
                {"agent_id": self.agent_id, "text": prompt, "language": self.language},
                return_response=True,
            )
        return speech_of(data)


def speech_of(data: Any) -> str:
    """``response.speech.plain.speech`` out of a ``conversation.process`` reply (the bridge wraps it in ``service_response``)."""
    if isinstance(data, dict) and isinstance(data.get("service_response"), dict):
        data = data["service_response"]
    try:
        speech = data["response"]["speech"]["plain"]["speech"]
    except (KeyError, TypeError) as e:
        raise ValueError("conversation.process reply has no response.speech.plain.speech") from e
    if not isinstance(speech, str) or not speech.strip():
        raise ValueError("conversation.process returned an empty speech")
    return speech


PostFn = Callable[[str, dict[str, Any], float], Awaitable[dict[str, Any]]]


async def _aiohttp_post(url: str, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    import aiohttp

    timeout = aiohttp.ClientTimeout(total=timeout_s)
    async with aiohttp.ClientSession(timeout=timeout) as session, session.post(url, json=payload) as resp:
        if resp.status >= 400:
            raise RuntimeError(f"LLM endpoint answered HTTP {resp.status}")
        return await resp.json(content_type=None)


class OpenAiLlm:
    """An OpenAI-compatible ``/v1/chat/completions`` endpoint (e.g. the Ollama proxy); no key by default."""

    def __init__(self, url: str, model: str, *, timeout_s: float = 8.0, post: PostFn | None = None) -> None:
        self.url = url
        self.model = model
        self.timeout_s = timeout_s
        self._post = post or _aiohttp_post

    async def __call__(self, prompt: str) -> str:
        payload: dict[str, Any] = {
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
            "stream": False,
        }
        if self.model:
            payload["model"] = self.model
        async with asyncio.timeout(self.timeout_s):
            data = await self._post(self.url, payload, self.timeout_s)
        try:
            content = data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as e:
            raise ValueError("LLM reply has no choices[0].message.content") from e
        if not isinstance(content, str) or not content.strip():
            raise ValueError("LLM returned an empty answer")
        return content


class ChainLlm:
    """Try each transport in order; the first usable answer wins, the last error is raised when all fail."""

    def __init__(self, *llms: LlmFn, log: logging.Logger | None = None) -> None:
        self.llms = llms
        self.log = log or get_logger("resolve")

    async def __call__(self, prompt: str) -> str:
        error: Exception = RuntimeError("no LLM transport configured")
        for llm in self.llms:
            try:
                return await llm(prompt)
            except Exception as e:  # noqa: BLE001 - any transport failure moves on to the next one
                error = e
                event(
                    self.log,
                    "resolve.llm_transport_error",
                    level=logging.WARNING,
                    transport=type(llm).__name__,
                    error=repr(e)[:200],
                )
        raise error


def build_llm(cfg: ResolverConfig, ha: Any = None, *, post: PostFn | None = None) -> LlmFn | None:
    """HA agent first (when ``ha`` and ``agent_id``), the direct endpoint as the fallback; None = no LLM at all."""
    if not cfg.enabled:
        return None
    use_ha = ha is not None and bool(cfg.agent_id)
    use_direct = bool(cfg.llm_url)
    share = 0.6 if use_ha and use_direct else 1.0  # leave the fallback some of the overall limit
    transports: list[LlmFn] = []
    if use_ha:
        transports.append(HaAgentLlm(ha, cfg.agent_id, timeout_s=cfg.timeout_s * share))
    if use_direct:
        transports.append(OpenAiLlm(cfg.llm_url, cfg.llm_model, timeout_s=cfg.timeout_s, post=post))
    if not transports:
        return None
    return transports[0] if len(transports) == 1 else ChainLlm(*transports)


# --- the resolver --------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Pool:
    """Candidates with their fuzzy scores, best first."""

    items: list[tuple[Anime, float]]

    @property
    def animes(self) -> list[Anime]:
        return [a for a, _ in self.items]


class TitleResolver:
    def __init__(
        self,
        repo: Any,
        matcher: MatcherFn,
        cfg: ResolverConfig,
        *,
        llm: LlmFn | None = None,
        log: logging.Logger | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.repo = repo
        self.matcher = matcher
        self.cfg = cfg
        self.llm = llm if cfg.enabled else None
        self.log = log or get_logger("resolve")
        self._clock = clock

    async def resolve(
        self, query: str, *, search: SearchFn | None = None, use_cache: bool = True
    ) -> ResolveResult:
        """Decide which catalogue entry ``query`` means; ``search`` (the site's quick search) is the last resort."""
        query = (query or "").strip()
        norm = normalize(query)
        if not norm:
            return ResolveResult(None)
        by_slug = await self.repo.get_anime(query, with_episodes=False)
        if by_slug is not None:
            return ResolveResult(by_slug.slug, 1.0, [by_slug], SRC_SLUG)
        if self.cfg.enabled and use_cache:
            cached = await self._cached(norm)
            if cached is not None:
                return ResolveResult(cached.slug, 1.0, [cached], SRC_ALIAS)

        catalogue = await self.repo.list_anime()
        local = self._pool(query, catalogue)
        result = ResolveResult(None)
        if local.items:
            result = await self._decide(query, norm, local)
            if result.slug is not None or search is None:
                return result
        if search is None:
            return result
        found = await search(query)
        if not found:
            undecided_locally = bool(result.candidates) and result.source != SRC_LLM_NONE
            if undecided_locally:  # they stay for the numbered list
                return result
            return ResolveResult(None, llm_used=result.llm_used)
        if len(found) == 1:
            return ResolveResult(found[0].slug, 1.0, found, SRC_SINGLE)
        site = self._pool(query, found, keep_all=True)
        site_result = await self._decide(query, norm, site)
        site_result.llm_used = site_result.llm_used or result.llm_used
        return site_result

    # --- steps ---------------------------------------------------------------------------------------------------

    async def _cached(self, norm: str) -> Anime | None:
        slug = await self.repo.get_alias(norm)
        if slug is None:
            return None
        anime = await self.repo.get_anime(slug, with_episodes=False)
        if anime is None:  # the entry vanished from the catalogue: forget the stale decision
            await self.repo.delete_alias(norm)
        return anime

    def _pool(self, query: str, catalogue: list[Anime], *, keep_all: bool = False) -> _Pool:
        matches = self.matcher(query, catalogue) if catalogue else []
        items = [(m.anime, float(m.score)) for m in matches if keep_all or m.score >= PLAUSIBLE_SCORE]
        if keep_all:  # site results the matcher dropped stay on the list (the site found them for a reason)
            seen = {a.slug for a, _ in items}
            items += [(a, 0.0) for a in catalogue if a.slug not in seen]
        return _Pool(items)

    async def _decide(self, query: str, norm: str, pool: _Pool) -> ResolveResult:
        animes = pool.animes
        if self.cfg.enabled:
            sure = self._sure(pool)
            if sure is not None:
                return ResolveResult(sure.slug, pool.items[0][1], animes, SRC_SURE)
            if self.llm is not None:
                verdict = await self._ask(query, animes[: self.cfg.top_n])
                if verdict == NONE:
                    return ResolveResult(None, 0.0, animes, SRC_LLM_NONE, llm_used=True)
                if verdict is not None:
                    await self.repo.set_alias(norm, verdict, "llm")
                    chosen = next(a for a in animes if a.slug == verdict)
                    return ResolveResult(chosen.slug, CONF_LLM, animes, SRC_LLM, llm_used=True)
        legacy = self._legacy(pool)
        if legacy is not None:
            return ResolveResult(
                legacy.slug, pool.items[0][1], animes, SRC_LEGACY, llm_used=self.llm is not None
            )
        return ResolveResult(None, 0.0, animes, SRC_NONE, llm_used=self.llm is not None)

    def _sure(self, pool: _Pool) -> Anime | None:
        if not pool.items:
            return None
        best, best_score = pool.items[0]
        runner = pool.items[1][1] if len(pool.items) > 1 else 0.0
        if best_score >= EXACT > runner:  # the query *is* one title and nothing else is that exact
            return best
        if best_score * 100 >= self.cfg.sure_threshold and (best_score - runner) * 100 >= SURE_GAP:
            return best
        return None

    @staticmethod
    def _legacy(pool: _Pool) -> Anime | None:
        """The pre-LLM rule: one strong match wins (>= 0.85 and 0.15 ahead, or practically exact)."""
        if not pool.items:
            return None
        best, best_score = pool.items[0]
        runner = pool.items[1][1] if len(pool.items) > 1 else 0.0
        if best_score >= STRONG_SCORE and best_score - runner >= STRONG_GAP:
            return best
        if best_score >= EXACT:
            return best
        return None

    async def _ask(self, query: str, candidates: list[Anime]) -> str | None:
        """One LLM question; the picked slug, ``NONE``, or None when it failed / timed out / answered nonsense."""
        assert self.llm is not None
        started = self._clock()
        picked: str | None
        try:
            async with asyncio.timeout(self.cfg.timeout_s):
                text = await self.llm(build_prompt(query, candidates))
            picked = parse_pick(text, [a.slug for a in candidates])
            outcome = picked if picked is not None else "unparsable"
        except Exception as e:  # noqa: BLE001 - timeouts, HA/HTTP errors: the numbered list is the fallback
            picked, outcome = None, f"error:{type(e).__name__}"
            self.log.debug("resolve llm failure: %r", e)
        event(
            self.log,
            "resolve.llm",
            level=logging.INFO if picked is not None else logging.WARNING,
            query=query,
            picked=outcome,
            candidates=len(candidates),
            ms=round((self._clock() - started) * 1000),
        )
        return picked
