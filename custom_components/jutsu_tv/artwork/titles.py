"""The alternative titles of a matched AniList entry: what to keep of them, and the backfill that fetches them.

Matching a jut.su anime by what the user types needs every name AniList knows: romaji, English, native and the
``synonyms`` (Russian fan titles among them: «Моя геройская академия», «Атака титанов»). They live in the
``anime_title`` table (migration 7, source ``anilist``) and reach the matcher as ``Anime.aliases``
(``Repo.list_anime``). Two writers:

* :class:`~jutsu_tv.artwork.resolver.ArtworkResolver` stores the titles of every entry it accepts or refreshes
  (``_search_anilist``), no extra request: the candidate carries them;
* :func:`backfill_titles` fetches them for the slugs matched *before* that existed (and for any slug whose titles
  went missing): ``Page(media(id_in: …))``, 50 entries per request, ≈ 12 requests for a library of 560. A slug is due
  while ``anime_title_sync.ref`` differs from its ``anilist_match.anilist_id``; whatever AniList answers is recorded,
  so a finished backfill costs one SQL query per call.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable
from typing import Protocol

from ..artwork.models import Candidate
from ..artwork.providers import TITLES_PER_PAGE, ProviderError
from ..log import event, get_logger

SOURCE = "anilist"

_RE_LATIN = re.compile("[A-Za-zÀ-ɏ]")
_RE_CYRILLIC = re.compile("[Ѐ-ӿ]")


def alt_titles(cand: Candidate) -> list[str]:
    """The titles of an AniList entry worth keeping, the most useful first: English, romaji, the Cyrillic synonyms,
    the Latin ones, the native title last.

    AniList's synonyms come in every language («Ataque a los Titanes», «מתקפת הטיטאנים», «进击的巨人»); only Latin and
    Cyrillic ones are kept — nobody types the rest into a Telegram chat. The official native title stays (it is what
    a MyAnimeList / AniList page shows)."""
    official = cand.titles[: len(cand.titles) - len(cand.synonyms)]
    latin_official = [t for t in official if _RE_LATIN.search(t)]
    native = [t for t in official if not _RE_LATIN.search(t)]
    cyrillic = [s for s in cand.synonyms if _RE_CYRILLIC.search(s)]
    latin = [s for s in cand.synonyms if _RE_LATIN.search(s) and not _RE_CYRILLIC.search(s)]
    return [
        *reversed(latin_official),
        *cyrillic,
        *latin,
        *native,
    ]  # AniList lists romaji first, English second


class TitleStore(Protocol):
    async def anilist_titles_due(self) -> list[tuple[str, int]]: ...
    async def replace_titles(
        self, slug: str, source: str, titles: list[str], *, ref: int | None = None
    ) -> int: ...


FetchTitles = Callable[[list[int]], Awaitable[dict[int, Candidate]]]


async def backfill_titles(
    store: TitleStore,
    fetch: FetchTitles,
    *,
    batch: int = TITLES_PER_PAGE,
    log: logging.Logger | None = None,
) -> tuple[int, bool]:
    """Fetch and store the AniList titles of every matched slug that has none for its current match.

    ``fetch`` is ``HttpProviders.anilist_titles`` (rate limited by the providers). Returns ``(slugs stored, ok)``:
    ``ok`` is False when AniList failed — the batches before the failure are kept, the rest is due next time. An id
    AniList does not know is recorded with no titles (not due again until the match changes). Never raises for a
    provider error."""
    log = log or get_logger("artwork")
    due = await store.anilist_titles_due()
    if not due:
        return 0, True
    by_id: dict[int, list[str]] = {}
    for slug, anilist_id in due:
        by_id.setdefault(anilist_id, []).append(slug)
    ids = list(by_id)
    stored = 0
    for i in range(0, len(ids), batch):
        chunk = ids[i : i + batch]
        try:
            found = await fetch(chunk)
        except ProviderError as e:
            event(log, "titles.backfill_failed", level=logging.WARNING, error=str(e)[:200], left=len(ids) - i)
            return stored, False
        for anilist_id in chunk:
            cand = found.get(anilist_id)
            titles = alt_titles(cand) if cand is not None else []
            for slug in by_id[anilist_id]:
                await store.replace_titles(slug, SOURCE, titles, ref=anilist_id)
                stored += 1
        event(log, "titles.backfill", batch=i // batch + 1, entries=len(found), asked=len(chunk))
    return stored, True
