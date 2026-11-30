"""``ArtworkResolver``: cache → providers in ``provider_order`` → jut.su thumbnail; never raises for a lookup.

* fresh cache row (younger than ``cache_days``) → returned as is;
* otherwise each provider is searched until a hit is accepted; ``"jutsu"`` in the order means "stop here, use the
  site's thumbnail". AniList goes through :class:`~jutsu_tv.artwork.anilist.AniListMatcher` (original title, slug,
  Russian title against the synonyms, then the LLM; the page of the anime is read once when its original title is
  unknown) and the decision is stored in ``anilist_match`` - later refreshes fetch that id, an LLM pick is kept
  forever and ``rematch=True`` forgets it. Kitsu keeps the plain two-query search;
* a provider error (network, 5xx, persistent 429) skips to the next provider; when every provider failed the
  stale row (if any) or an **uncached** jut.su fallback is returned so the next lookup retries;
* a confident miss is cached too (as ``source="jutsu"``, never over a real AniList / Kitsu row), so unknown titles do
  not hammer the APIs; the miss is also noted in ``anilist_match.tried_at`` for the backfill's back-off;
* an AniList match also carries the entry's scores, genres and tags (``Artwork.meta``, table ``anime_meta``), a Kitsu
  match its community rating; a fresh AniList / Kitsu row cached before that existed is searched once more (once per
  process) to fill them in;
* every AniList entry accepted or refreshed also stores its titles and synonyms (``anime_title``, source ``anilist``:
  the matcher finds the anime by them); :meth:`ArtworkResolver.backfill_titles` fetches them for the matches that
  predate that (``artwork/titles.py``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from ..artwork.anilist import AniListMatcher, LlmBudget, LlmFn
from ..artwork.match import MAX_QUERIES, MIN_SCORE, best_match, normalize, queries
from ..artwork.models import PROVIDERS, Artwork, Candidate
from ..artwork.providers import HttpProviders, ProviderError
from ..artwork.titles import SOURCE as TITLE_SOURCE
from ..artwork.titles import alt_titles, backfill_titles
from ..core.models import Anime
from ..log import event, get_logger

AnimeLookup = Callable[[str], Awaitable[Anime | None]]
AnimeEnrich = Callable[
    [str], Awaitable[Anime | None]
]  # reads the anime page, stores it, returns the stored row
LLM_PER_RUN = 20
# after a failed titles backfill (AniList down / rate limited) the next try waits this long
TITLES_RETRY_S = 3600


class ArtworkStore(Protocol):
    async def get_artwork(self, slug: str) -> Artwork | None: ...
    async def set_artwork(self, art: Artwork) -> Artwork: ...
    async def get_anilist_match(self, slug: str) -> Any: ...
    async def set_anilist_match(
        self, slug: str, anilist_id: int, strategy: str, score: float | None
    ) -> None: ...
    async def note_anilist_attempt(self, slug: str) -> None: ...
    async def delete_anilist_match(self, slug: str) -> bool: ...


def _originals(anime: Anime, details: Any) -> list[str]:
    """Original titles of an anime: the facts block's (romaji) first, then ``title_en``; duplicates dropped."""
    out: list[str] = []
    for title in (details.original_title if details is not None else None, anime.title_en):
        title = (title or "").strip()
        if title and normalize(title) not in {normalize(o) for o in out}:
            out.append(title)
    return out


def _utcnow() -> datetime:
    return datetime.now(UTC)


class ArtworkResolver:
    def __init__(
        self,
        store: ArtworkStore,
        *,
        providers: HttpProviders | None = None,
        provider_order: Sequence[str] = PROVIDERS,
        cache_days: int = 30,
        min_score: float = MIN_SCORE,
        lookup: AnimeLookup | None = None,
        stored: AnimeLookup | None = None,
        enrich: AnimeEnrich | None = None,
        llm: LlmFn | None = None,
        llm_per_run: int = LLM_PER_RUN,
        llm_timeout_s: float = 20.0,
        now: Callable[[], datetime] = _utcnow,
        log: logging.Logger | None = None,
    ) -> None:
        self.store = store
        self.providers = providers or HttpProviders()
        self.order = tuple(provider_order) or PROVIDERS
        self.ttl = timedelta(days=cache_days)
        self.min_score = min_score
        self.lookup = lookup
        self.stored = stored  # like ``lookup`` but answers from the database only (never reads the site)
        self.enrich = enrich
        self._enriched: set[str] = set()
        self._meta_tried: set[str] = set()
        self._now = now
        self.log = log or get_logger("artwork")
        self.matcher = AniListMatcher(
            self.providers, llm=llm, llm_timeout_s=llm_timeout_s, min_score=min_score, log=self.log
        )
        self.llm_per_run = llm_per_run
        self.llm_budget = LlmBudget(llm_per_run)
        self._titles_lock = asyncio.Lock()
        self._titles_retry_at: datetime | None = None  # a failed backfill waits for this moment

    def new_run(self) -> None:
        """A new backfill run: the LLM budget is full again."""
        self.llm_budget = LlmBudget(self.llm_per_run)

    async def close(self) -> None:
        await self.providers.close()

    async def backfill_titles(self) -> int:
        """Fetch the AniList titles of the matched slugs that have none stored for their current match (≈ one request
        per 50 slugs, through the providers' rate limiter). Cheap when there is nothing to do - one SQL query - so the
        watcher calls it on every pass; a failed run (AniList down) is not retried for ``TITLES_RETRY_S``. Returns
        how many slugs were stored; never raises."""
        has_tables = all(hasattr(self.store, name) for name in ("anilist_titles_due", "replace_titles"))
        if not has_tables or self._titles_lock.locked():
            return 0
        if self._titles_retry_at is not None and self._now() < self._titles_retry_at:
            return 0
        async with self._titles_lock:
            try:
                stored, ok = await backfill_titles(self.store, self.providers.anilist_titles, log=self.log)
            except Exception as e:  # noqa: BLE001 - titles are an extra; the matcher works without them
                event(self.log, "titles.backfill_failed", level=logging.WARNING, error=repr(e)[:200])
                stored, ok = 0, False
            self._titles_retry_at = None if ok else self._now() + timedelta(seconds=TITLES_RETRY_S)
            return stored

    async def _store_titles(self, slug: str, cand: Candidate) -> None:
        """Keep the titles of the accepted / refreshed AniList entry (``anime_title``); an extra, never raises."""
        save = getattr(self.store, "replace_titles", None)
        if save is None or not cand.id.isdigit():
            return
        try:
            await save(slug, TITLE_SOURCE, alt_titles(cand), ref=int(cand.id))
        except Exception as e:  # noqa: BLE001
            event(self.log, "artwork.titles_failed", level=logging.WARNING, slug=slug, error=repr(e)[:200])

    # --- public -----------------------------------------------------------------------------------------------

    async def resolve(
        self,
        anime: Anime,
        *,
        force: bool = False,
        rematch: bool = False,
        allow_llm: bool = True,
        enrich: bool = True,
        years: Sequence[int] = (),
    ) -> Artwork:
        """``force`` re-searches although the cache is fresh (a stored AniList match is still honoured);
        ``rematch`` forgets the stored match first; ``allow_llm`` / ``enrich`` switch the two expensive steps off
        (the proxy and the catalogue grid); ``years`` are release years the caller knows (the catalogue card's)."""
        cached = await self.store.get_artwork(anime.slug)
        fresh = cached is not None and self.is_fresh(cached) and not self._lacks_meta(cached)
        if cached is not None and fresh and not force and not rematch:
            return cached
        self._meta_tried.add(anime.slug)
        if rematch:
            await self.store.delete_anilist_match(anime.slug)
        anime, originals, known_years, incomplete = await self._prepare(anime, enrich=enrich)
        art, cacheable = await self._search(
            anime, originals, years or known_years, allow_llm=allow_llm, incomplete=incomplete
        )
        if cached is not None and cached.source in ("anilist", "kitsu") and art.source == "jutsu":
            # nothing found this time: keep the real row (re-stamped, so it is not searched again at once)
            return await self.store.set_artwork(cached) if cacheable else cached
        if cacheable:
            return await self._store(art)
        return cached if cached is not None else art

    async def _store(self, art: Artwork) -> Artwork:
        strategy = art.strategy
        stored = await self.store.set_artwork(art)
        stored.strategy = strategy
        return stored

    async def resolve_slug(self, slug: str, *, stored_only: bool = False) -> Artwork | None:
        """For the proxy: cache first; unknown slugs are looked up through ``lookup`` when configured.

        ``stored_only`` (the public image routes) uses ``stored`` in place of ``lookup``, so a slug the database does
        not know costs no request to the site."""
        cached = await self.store.get_artwork(slug)
        if cached is not None and self.is_fresh(cached):
            return cached  # the proxy only needs the pictures; ratings are filled in by ``resolve``
        anime = None
        finder = self.stored if stored_only else self.lookup
        if finder is not None:
            try:
                anime = await finder(slug)
            except Exception as e:  # noqa: BLE001 - a missing poster must not break the dashboard
                event(self.log, "artwork.lookup_failed", level=logging.INFO, slug=slug, error=repr(e))
        if anime is None:
            return cached
        return await self.resolve(anime, allow_llm=False, enrich=False)  # an image request must stay quick

    def _lacks_meta(self, art: Artwork) -> bool:
        """A fresh AniList / Kitsu row without scores (cached before ``anime_meta`` existed): one more search."""
        return art.source in ("anilist", "kitsu") and art.meta is None and art.slug not in self._meta_tried

    def is_fresh(self, art: Artwork) -> bool:
        if not art.fetched_at:
            return False
        try:
            fetched = datetime.fromisoformat(art.fetched_at)
        except ValueError:
            return False
        if fetched.tzinfo is None:
            fetched = fetched.replace(tzinfo=UTC)
        return self._now() - fetched < self.ttl

    # --- internals --------------------------------------------------------------------------------------------

    async def _prepare(self, anime: Anime, *, enrich: bool) -> tuple[Anime, list[str], list[int], bool]:
        """``(anime, originals, years, incomplete)``: the original titles (the facts block's «Оригинальное название»
        first, then ``title_en``) and the release years of the facts block; the anime page is read once when either
        is unknown — without the years two entries of one title cannot be told apart (``hunter-hunter``, the site's
        148 episodes of 2011, went to the 1999 series). ``incomplete``: no original title and the page could not be
        read, so a miss must not be cached."""
        details = await self._details(anime.slug)
        originals = _originals(anime, details)
        failed = False
        unknown = not originals or details is None
        if unknown and enrich and self.enrich is not None and anime.slug not in self._enriched:
            self._enriched.add(anime.slug)
            try:
                page = await self.enrich(anime.slug)
            except Exception as e:  # noqa: BLE001 - the site may be down or the session expired
                failed = True
                event(self.log, "artwork.enrich_failed", level=logging.INFO, slug=anime.slug, error=repr(e))
                page = None
            if page is not None:
                details = await self._details(anime.slug)
                originals = _originals(page, details)
                if not anime.episode_count and page.episode_count:
                    anime = replace(anime, episode_count=page.episode_count)
        years = list(details.years) if details is not None else []
        return anime, originals, years, failed and not originals

    async def _details(self, slug: str) -> Any:
        getter = getattr(self.store, "get_details", None)
        return await getter(slug) if getter is not None else None

    async def _search(
        self, anime: Anime, originals: list[str], years: Sequence[int], *, allow_llm: bool, incomplete: bool
    ) -> tuple[Artwork, bool]:
        """(artwork, cacheable): cacheable is False when a provider failed (or the title is known only by its
        Russian name because its page could not be read) and nothing matched."""
        failed = incomplete
        for provider in self.order:
            if provider == "jutsu":
                break
            try:
                if provider == "anilist":
                    art = await self._search_anilist(anime, originals, years, allow_llm=allow_llm)
                else:
                    art = await self._search_provider(provider, anime)
            except ProviderError as e:
                failed = True
                event(
                    self.log, "artwork.provider_error", level=logging.WARNING, provider=provider, error=str(e)
                )
                continue
            if art is not None:
                return art, True
        return self._jutsu(anime), not failed

    async def _search_anilist(
        self, anime: Anime, originals: list[str], years: Sequence[int], *, allow_llm: bool
    ) -> Artwork | None:
        stored = await self.store.get_anilist_match(anime.slug)
        if stored is not None and stored.anilist_id:
            cand = await self.providers.anilist_by_id(stored.anilist_id)
            if cand is not None and cand.cover_url:
                await self._store_titles(anime.slug, cand)
                event(
                    self.log,
                    "artwork.match",
                    slug=anime.slug,
                    provider="anilist",
                    strategy="cached",
                    decided_by=stored.strategy,
                    id=cand.id,
                    banner=bool(cand.banner_url),
                )
                return Artwork(
                    anime.slug,
                    cand.cover_url,
                    cand.banner_url or None,
                    "anilist",
                    meta=cand.meta,
                    strategy="cached",
                )
            await self.store.delete_anilist_match(anime.slug)  # the entry is gone: decide again
        result = await self.matcher.match(
            anime, originals=originals, years=years, allow_llm=allow_llm, budget=self.llm_budget
        )
        if result is None:
            await self.store.note_anilist_attempt(anime.slug)
            event(
                self.log,
                "artwork.nomatch",
                level=logging.INFO,
                slug=anime.slug,
                provider="anilist",
                llm=allow_llm and self.matcher.llm is not None,
            )
            return None
        cand = result.candidate
        await self.store.set_anilist_match(anime.slug, int(cand.id), result.strategy, round(result.score, 1))
        await self._store_titles(anime.slug, cand)
        event(
            self.log,
            "artwork.match",
            slug=anime.slug,
            provider="anilist",
            strategy=result.strategy,
            id=cand.id,
            score=round(result.score),
            banner=bool(cand.banner_url),
        )
        return Artwork(
            anime.slug,
            cand.cover_url or "",
            cand.banner_url or None,
            "anilist",
            meta=cand.meta,
            strategy=result.strategy,
        )

    async def _search_provider(self, provider: str, anime: Anime) -> Artwork | None:
        for query in queries(anime)[:MAX_QUERIES]:
            candidates = await self.providers.fetch(provider, query)
            match = best_match(anime, candidates, min_score=self.min_score)
            if match is None:
                continue
            cand, score = match
            event(
                self.log,
                "artwork.match",
                slug=anime.slug,
                provider=provider,
                strategy="title",
                id=cand.id,
                score=round(score),
                banner=bool(cand.banner_url),
            )
            return Artwork(
                anime.slug, cand.cover_url or "", cand.banner_url or None, source=provider, meta=cand.meta
            )
        return None

    def _jutsu(self, anime: Anime) -> Artwork:
        return Artwork(anime.slug, anime.poster_url or "", None, source="jutsu")
