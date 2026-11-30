"""AniList as the translator for a title the jut.su quick search cannot find («attack on titan», «my hero academia»).

jut.su's quick search is a punctuation-blind substring match over the site's own Russian title and the romaji
original — and nothing else: English titles and Russian fan names find nothing. The resolver's last resort (``Service._site_candidates``) runs it with the raw
query; when that finds nothing, :class:`AltSearch` asks AniList instead, whose search knows every name (romaji,
English, native, synonyms), and maps what it answers to jut.su:

1. AniList ``search(query)`` — one request through the artwork providers (rate limited, ``timeout_s`` at most);
2. the first ``max_hits`` hits whose titles really resemble the query (AniList's search is generous: «AoT» returns
   an OVA called «Attack on Skytree» first; series go before films before OVAs) — the catalogue matcher's own
   scoring, so «AoT» counts as an exact name but not as a fuzzy one;
3. each hit → a jut.su anime: a known mapping first (``anilist_match`` / ``anilist_slug``: no site request), else the
   jut.su quick search with the hit's romaji title (and its Russian synonym or English title), season markers dropped
   (:func:`jutsu_tv.core.recommend.candidate_queries`), the answer verified against the hit's titles (the recommender's
   ``match_score``, a spin-off with a similar name is not taken for the title). At most ``max_site_requests`` per
   command; one query serves all seasons of a franchise.

The callables are injected, so tests pass fakes; :func:`build_alt_search` wires the real ones. Nothing here raises:
AniList down, the site down, a timeout → whatever was found so far (an empty list = «not found», as before).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from ..artwork.models import Candidate
from ..artwork.providers import HttpProviders
from ..core.matching import compact_length, match, normalize
from ..core.models import Anime
from ..core.recommend import VERIFY_SCORE, candidate_queries, match_score
from ..db.repo import Repo
from ..log import event, get_logger

MIN_QUERY_CHARS = 3  # a shorter query is not worth an AniList request
MAX_HITS = 3  # AniList hits (that resemble the query) mapped to jut.su
MAX_SITE_REQUESTS = 3  # jut.su quick searches one command may add
# AniList may sit behind the library backfill in the rate limiter: a command does not wait longer than this
TIMEOUT_S = 8.0
MIN_RELEVANCE = 0.7  # matching score (0..1) of an AniList hit's titles against the query
FORMAT_ORDER = {"TV": 0, "TV_SHORT": 1, "ONA": 1, "MOVIE": 2}  # series first; OVAs and specials last (3)

AnilistSearch = Callable[[str], Awaitable[list[Candidate]]]
KnownSlug = Callable[[int], Awaitable[str | None]]  # AniList id → the jut.su slug it is known to be
LoadAnime = Callable[[str], Awaitable[Anime | None]]  # slug → the catalogue row
SiteSearch = Callable[[str], Awaitable[list[Anime]]]  # the jut.su quick search


def relevance(query: str, cand: Candidate) -> float:
    """How well ``query`` matches one of the titles of an AniList hit, 0..1 (short synonyms like «AoT» exact only)."""
    found = match(query, [Anime(slug=cand.id, title_ru="", aliases=list(cand.titles))], limit=1)
    return found[0].score if found else 0.0


class AltSearch:
    def __init__(
        self,
        anilist: AnilistSearch,
        known_slug: KnownSlug,
        load_anime: LoadAnime,
        site_search: SiteSearch,
        *,
        max_hits: int = MAX_HITS,
        max_site_requests: int = MAX_SITE_REQUESTS,
        timeout_s: float = TIMEOUT_S,
        min_relevance: float = MIN_RELEVANCE,
        log: logging.Logger | None = None,
    ) -> None:
        self.anilist = anilist
        self.known_slug = known_slug
        self.load_anime = load_anime
        self.site_search = site_search
        self.max_hits = max_hits
        self.max_site_requests = max_site_requests
        self.timeout_s = timeout_s
        self.min_relevance = min_relevance
        self.log = log or get_logger("alt_search")

    async def __call__(self, query: str) -> list[Anime]:
        """The jut.su anime AniList's search for ``query`` points at, best hit first; [] when there are none."""
        query = (query or "").strip()
        if compact_length(normalize(query)) < MIN_QUERY_CHARS:
            return []
        try:
            async with asyncio.timeout(self.timeout_s):
                hits = await self.anilist(query)
        except Exception as e:  # noqa: BLE001 - ProviderError, a timeout, anything: «not found» is the answer
            event(self.log, "alt_search.anilist_failed", level=logging.INFO, query=query, error=repr(e)[:200])
            return []
        relevant = [c for c in hits if relevance(query, c) >= self.min_relevance]
        # «AoT» lists three OVAs before the series: series first, AniList's own order within a format
        relevant = sorted(relevant, key=lambda c: FORMAT_ORDER.get(c.format or "", 3))[: self.max_hits]
        found: dict[str, Anime] = {}
        run = _Run()
        for cand in relevant:
            anime = await self._known(cand)
            if anime is None and not run.stopped:
                anime = await self._on_site(cand, run)
            if anime is not None:
                found.setdefault(anime.slug, anime)
        event(
            self.log,
            "alt_search",
            query=query,
            hits=len(hits),
            relevant=len(relevant),
            found=",".join(found) or "-",
            site_requests=run.requests,
        )
        return list(found.values())

    async def _known(self, cand: Candidate) -> Anime | None:
        """The catalogue row of an AniList entry whose jut.su slug is already known (no site request)."""
        if not cand.id.isdigit():
            return None
        try:
            slug = await self.known_slug(int(cand.id))
            return await self.load_anime(slug) if slug else None
        except Exception as e:  # noqa: BLE001 - the site search below is the fallback
            event(self.log, "alt_search.lookup_failed", level=logging.WARNING, error=repr(e)[:200])
            return None

    async def _on_site(self, cand: Candidate, run: _Run) -> Anime | None:
        """The jut.su anime that is this AniList entry (its romaji title searched on the site, the answer verified)."""
        for query in candidate_queries(cand):
            key = normalize(query)
            if key not in run.memo:
                if run.requests >= self.max_site_requests:
                    run.stopped = True
                    return None
                run.requests += 1
                try:
                    run.memo[key] = await self.site_search(query)
                except Exception as e:  # noqa: BLE001 - the site is down: stop asking, keep what we have
                    run.stopped = True
                    event(self.log, "alt_search.site_failed", level=logging.WARNING, error=repr(e)[:200])
                    return None
            best = max(run.memo[key], key=lambda a: match_score(a, cand), default=None)
            if best is not None and match_score(best, cand) >= VERIFY_SCORE:
                return best
        return None


class _Run:
    """The site requests of one command: answers by normalised query, how many were sent, whether to stop."""

    def __init__(self) -> None:
        self.memo: dict[str, list[Anime]] = {}
        self.requests = 0
        self.stopped = False


def build_alt_search(repo: Repo, providers: HttpProviders, site_search: SiteSearch, **kw: Any) -> AltSearch:
    """The real wiring: AniList through the artwork providers (their rate limiter), the mappings and catalogue rows
    from the repo, the site's quick search."""

    async def load(slug: str) -> Anime | None:
        return await repo.get_anime(slug, with_episodes=False)

    return AltSearch(providers.anilist, repo.find_slug_by_anilist, load, site_search, **kw)
