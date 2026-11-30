"""AniList GraphQL and Kitsu JSON:API search → :class:`Candidate` lists, with rate limiting and 429 retries.

Neither API needs a key. AniList allows 90 requests/min; ``RateLimiter`` keeps us at ``per_minute`` (30 by
default) and a 429 is retried after the ``Retry-After`` header. Kitsu gets the same spacing and retry logic.
Parsers are pure so recorded JSON fixtures drive the tests.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx

from ..artwork.models import DESCRIPTION_MAX, MAX_TAGS, AnimeMeta, Candidate

ANILIST_URL = "https://graphql.anilist.co"
KITSU_URL = "https://kitsu.io/api/edge/anime"
PER_PAGE = 8
DEFAULT_RETRY_AFTER_S = 60.0
MAX_RETRY_AFTER_S = 120.0
USER_AGENT = "jutsu-tv (https://github.com/kleinpimmel/jutsu-ha)"

# one entry of ``Page.media``: titles and pictures for the matcher, scores/genres/tags for ratings and recommendations
MEDIA_FIELDS = """
      id
      format
      episodes
      seasonYear
      status
      averageScore
      meanScore
      popularity
      genres
      tags { name rank isMediaSpoiler }
      description(asHtml: false)
      title { romaji english native }
      synonyms
      coverImage { extraLarge large }
      bannerImage
""".rstrip()

ANILIST_QUERY = (
    """
query ($search: String, $perPage: Int) {
  Page(page: 1, perPage: $perPage) {
    media(search: $search, type: ANIME) {"""
    + MEDIA_FIELDS
    + """
    }
  }
}
"""
).strip()

ANILIST_BY_ID_QUERY = (
    """
query ($id: Int) {
  Media(id: $id, type: ANIME) {"""
    + MEDIA_FIELDS
    + """
  }
}
"""
).strip()

# the titles of up to ``TITLES_PER_PAGE`` entries in one request (the backfill of ``anime_title``, artwork/titles.py)
TITLES_PER_PAGE = 50
ANILIST_TITLES_QUERY = """
query ($ids: [Int], $perPage: Int) {
  Page(page: 1, perPage: $perPage) {
    media(id_in: $ids, type: ANIME) {
      id
      title { romaji english native }
      synonyms
    }
  }
}
""".strip()

DISCOVER_PER_PAGE = 25
DISCOVER_MAX_PAGES = 2
DISCOVER_FORMATS = ("TV", "TV_SHORT", "ONA")  # series; a request for a film asks for ("MOVIE", "OVA")
FILM_FORMATS = ("MOVIE", "OVA")

Sleep = Callable[[float], Awaitable[None]]


class ProviderError(Exception):
    """The provider answered with an error status, kept rate limiting us or was unreachable."""


class RateLimiter:
    """Minimum spacing between requests; ``sleep``/``clock`` are injectable for tests."""

    def __init__(
        self,
        per_minute: float,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self.interval = 60.0 / per_minute if per_minute > 0 else 0.0
        self._clock = clock
        self._sleep = sleep
        self._next_at: float | None = None
        self._lock = asyncio.Lock()

    async def wait(self) -> None:
        async with self._lock:
            now = self._clock()
            if self._next_at is not None and now < self._next_at:
                await self._sleep(self._next_at - now)
                now = self._clock()
            self._next_at = now + self.interval


@dataclass(slots=True)
class DiscoverQuery:
    """AniList ``Page(media(...))`` filters of one recommendation search; empty fields are left out of the query."""

    genres: list[str] = field(default_factory=list)  # any-of
    tags: list[str] = field(default_factory=list)  # any-of
    min_score: int | None = None  # averageScore_greater (0..100)
    start_after: int | None = None  # first year the title may start in
    start_before: int | None = None  # last year
    min_episodes: int | None = None
    max_episodes: int | None = None
    formats: list[str] = field(default_factory=list)  # MediaFormat values; empty = ``DISCOVER_FORMATS``


def discover_request(q: DiscoverQuery, page: int = 1, per_page: int = DISCOVER_PER_PAGE) -> dict[str, Any]:
    """GraphQL payload (query text + variables) for one page of the best-rated anime matching ``q``."""
    decl = ["$page: Int", "$perPage: Int", "$formats: [MediaFormat]"]
    args = [
        "type: ANIME",
        "isAdult: false",
        "format_in: $formats",
        "status_not: NOT_YET_RELEASED",
        'genre_not_in: ["Hentai"]',
        "sort: [SCORE_DESC, POPULARITY_DESC]",
    ]
    variables: dict[str, Any] = {
        "page": page,
        "perPage": per_page,
        "formats": list(q.formats or DISCOVER_FORMATS),
    }

    def add(name: str, gql_type: str, arg: str, value: Any) -> None:
        if value is None or value == []:
            return
        decl.append(f"${name}: {gql_type}")
        args.append(f"{arg}: ${name}")
        variables[name] = value

    add("genres", "[String]", "genre_in", q.genres)
    add("tags", "[String]", "tag_in", q.tags)
    add("minScore", "Int", "averageScore_greater", q.min_score)
    add("after", "FuzzyDateInt", "startDate_greater", q.start_after * 10000 if q.start_after else None)
    add(
        "before",
        "FuzzyDateInt",
        "startDate_lesser",
        q.start_before * 10000 + 1232 if q.start_before else None,
    )
    add("epsMin", "Int", "episodes_greater", q.min_episodes - 1 if q.min_episodes else None)
    add("epsMax", "Int", "episodes_lesser", q.max_episodes + 1 if q.max_episodes else None)
    query = (
        f"query ({', '.join(decl)}) {{\n  Page(page: $page, perPage: $perPage) {{\n"
        f"    pageInfo {{ hasNextPage }}\n    media({', '.join(args)}) {{{MEDIA_FIELDS}\n    }}\n  }}\n}}"
    )
    return {"query": query, "variables": variables}


# --- parsers (pure) ---------------------------------------------------------------------------------------------


def parse_anilist(data: dict[str, Any]) -> list[Candidate]:
    media = (((data or {}).get("data") or {}).get("Page") or {}).get("media") or []
    out: list[Candidate] = []
    for rank, m in enumerate(media):
        title = m.get("title") or {}
        titles = [t for t in (title.get("romaji"), title.get("english"), title.get("native")) if t]
        synonyms = [s for s in (m.get("synonyms") or []) if s]
        titles += synonyms
        cover = m.get("coverImage") or {}
        out.append(
            Candidate(
                meta=parse_meta(m),
                source="anilist",
                id=str(m.get("id", "")),
                titles=titles,
                synonyms=synonyms,
                cover_url=cover.get("extraLarge") or cover.get("large"),
                banner_url=m.get("bannerImage"),
                year=m.get("seasonYear"),
                episodes=m.get("episodes"),
                format=m.get("format"),
                rank=rank,
            )
        )
    return out


_RE_TAGS = re.compile(r"<[^>]+>")
_RE_SPACES = re.compile(r"\s+")


def clean_description(text: str | None) -> str:
    """AniList synopsis → one short plain-text paragraph (tags and line breaks gone, cut at a word boundary)."""
    plain = _RE_SPACES.sub(" ", _RE_TAGS.sub(" ", text or "")).strip()
    if len(plain) <= DESCRIPTION_MAX:
        return plain
    cut = plain[:DESCRIPTION_MAX].rsplit(" ", 1)[0].rstrip(",;:- ")
    return cut + "…"


def _opt_int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def parse_meta(m: dict[str, Any]) -> AnimeMeta:
    """The metadata of one AniList ``media`` entry (everything optional: unreleased titles have no score)."""
    tags = [
        {"name": str(t["name"]), "rank": int(t.get("rank") or 0)}
        for t in (m.get("tags") or [])
        if isinstance(t, dict) and t.get("name") and not t.get("isMediaSpoiler")
    ]
    tags.sort(key=lambda t: -t["rank"])
    return AnimeMeta(
        anilist_id=_opt_int(m.get("id")),
        average_score=_opt_int(m.get("averageScore")),
        mean_score=_opt_int(m.get("meanScore")),
        popularity=_opt_int(m.get("popularity")),
        genres=[str(g) for g in (m.get("genres") or []) if g],
        tags=tags[:MAX_TAGS],
        episodes=_opt_int(m.get("episodes")),
        season_year=_opt_int(m.get("seasonYear")),
        status=m.get("status") or None,
        description=clean_description(m.get("description")),
    )


_KITSU_STATUS = {
    "current": "RELEASING",
    "finished": "FINISHED",
    "upcoming": "NOT_YET_RELEASED",
    "unreleased": "NOT_YET_RELEASED",
    "tba": "NOT_YET_RELEASED",
}


def _kitsu_meta(a: dict[str, Any], year: int | None) -> AnimeMeta | None:
    """Kitsu's community rating (``averageRating``, 0..100 as a string) as the score; no genres or tags (those are
    separate resources there). None when Kitsu has no rating for the title."""
    try:
        score = round(float(a.get("averageRating")))
    except TypeError, ValueError:
        return None
    return AnimeMeta(
        average_score=score or None,
        popularity=_opt_int(a.get("userCount")),
        episodes=_opt_int(a.get("episodeCount")),
        season_year=year,
        status=_KITSU_STATUS.get(str(a.get("status") or "")),
        description=clean_description(a.get("synopsis")),
    )


def parse_kitsu(data: dict[str, Any]) -> list[Candidate]:
    out: list[Candidate] = []
    for rank, item in enumerate((data or {}).get("data") or []):
        a = item.get("attributes") or {}
        titles = [a.get("canonicalTitle")] + list((a.get("titles") or {}).values())
        titles += a.get("abbreviatedTitles") or []
        poster = a.get("posterImage") or {}
        banner = a.get("coverImage") or {}  # Kitsu's "cover" is the wide header image
        start = str(a.get("startDate") or "")
        out.append(
            Candidate(
                meta=_kitsu_meta(a, int(start[:4]) if start[:4].isdigit() else None),
                source="kitsu",
                id=str(item.get("id", "")),
                titles=[t for t in titles if t],
                cover_url=poster.get("original") or poster.get("large"),
                banner_url=banner.get("original") or banner.get("large"),
                year=int(start[:4]) if start[:4].isdigit() else None,
                episodes=a.get("episodeCount"),
                format=(a.get("subtype") or "").upper() or None,
                rank=rank,
            )
        )
    return out


# --- HTTP --------------------------------------------------------------------------------------------------------


class HttpProviders:
    """``anilist(query)`` / ``kitsu(query)`` over one ``httpx.AsyncClient`` (injectable for tests)."""

    def __init__(
        self,
        client: httpx.AsyncClient | None = None,
        *,
        per_minute: float = 30,
        max_retries: int = 2,
        timeout_s: float = 15,
        clock: Callable[[], float] = time.monotonic,
        sleep: Sleep = asyncio.sleep,
    ) -> None:
        self._client = client
        self._own_client = client is None
        self._timeout = timeout_s
        self._sleep = sleep
        self._max_retries = max_retries
        self.requests: dict[str, int] = {
            "anilist": 0,
            "kitsu": 0,
        }  # sent so far (the budget tests and logs read it)
        self._limiters = {
            "anilist": RateLimiter(per_minute, clock=clock, sleep=sleep),
            "kitsu": RateLimiter(per_minute, clock=clock, sleep=sleep),
        }

    def client(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(timeout=self._timeout, headers={"User-Agent": USER_AGENT})
            self._own_client = True
        return self._client

    async def close(self) -> None:
        if self._client is not None and self._own_client and not self._client.is_closed:
            await self._client.aclose()

    async def fetch(self, provider: str, query: str) -> list[Candidate]:
        if provider == "anilist":
            return await self.anilist(query)
        if provider == "kitsu":
            return await self.kitsu(query)
        raise ProviderError(f"unknown artwork provider {provider!r}")

    async def anilist(self, query: str) -> list[Candidate]:
        payload = {"query": ANILIST_QUERY, "variables": {"search": query, "perPage": PER_PAGE}}
        resp = await self._request(
            "anilist",
            lambda: self.client().post(ANILIST_URL, json=payload, headers={"Accept": "application/json"}),
        )
        return parse_anilist(resp.json())

    async def anilist_by_id(self, anilist_id: int) -> Candidate | None:
        """One entry by its AniList id (a stored match is refreshed this way, no search); None = no such entry."""
        payload = {"query": ANILIST_BY_ID_QUERY, "variables": {"id": anilist_id}}
        try:
            resp = await self._request(
                "anilist",
                lambda: self.client().post(ANILIST_URL, json=payload, headers={"Accept": "application/json"}),
            )
        except ProviderError as e:
            if "status 404" in str(e):  # AniList answers 404 for an id it does not have (any more)
                return None
            raise
        media = ((resp.json() or {}).get("data") or {}).get("Media")
        if not isinstance(media, dict):
            return None
        found = parse_anilist({"data": {"Page": {"media": [media]}}})
        return found[0] if found else None

    async def anilist_titles(self, ids: Sequence[int]) -> dict[int, Candidate]:
        """``{id: Candidate}`` with only the titles and synonyms filled in, for up to ``TITLES_PER_PAGE`` entries in ONE
        request (the rest of ``ids`` is ignored); an id AniList does not have is missing from the answer."""
        wanted = list(dict.fromkeys(int(i) for i in ids))[:TITLES_PER_PAGE]
        if not wanted:
            return {}
        payload = {"query": ANILIST_TITLES_QUERY, "variables": {"ids": wanted, "perPage": TITLES_PER_PAGE}}
        resp = await self._request(
            "anilist",
            lambda: self.client().post(ANILIST_URL, json=payload, headers={"Accept": "application/json"}),
        )
        return {int(c.id): c for c in parse_anilist(resp.json()) if c.id.isdigit()}

    async def discover(self, q: DiscoverQuery, *, pages: int = DISCOVER_MAX_PAGES) -> list[Candidate]:
        """Best-rated anime matching ``q``, up to ``pages`` pages of 25 (one rate-limited request each), best first.

        The ``rank`` of a candidate is its position over all pages; a failing second page keeps the first."""
        out: list[Candidate] = []
        for page in range(1, max(1, pages) + 1):
            payload = discover_request(q, page)
            try:
                resp = await self._request(
                    "anilist",
                    lambda payload=payload: self.client().post(
                        ANILIST_URL, json=payload, headers={"Accept": "application/json"}
                    ),
                )
            except ProviderError:
                if page == 1:
                    raise
                break
            data = resp.json()
            batch = parse_anilist(data)
            for cand in batch:
                cand.rank += len(out)
            out.extend(batch)
            has_next = ((((data or {}).get("data") or {}).get("Page") or {}).get("pageInfo") or {}).get(
                "hasNextPage"
            )
            if not has_next or not batch:
                break
        return out

    async def kitsu(self, query: str) -> list[Candidate]:
        params = {"filter[text]": query, "page[limit]": str(PER_PAGE)}
        resp = await self._request(
            "kitsu",
            lambda: self.client().get(
                KITSU_URL, params=params, headers={"Accept": "application/vnd.api+json"}
            ),
        )
        return parse_kitsu(resp.json())

    async def _request(self, provider: str, send: Callable[[], Awaitable[httpx.Response]]) -> httpx.Response:
        for attempt in range(self._max_retries + 1):
            await self._limiters[provider].wait()
            self.requests[provider] += 1
            try:
                resp = await send()
            except httpx.HTTPError as e:
                raise ProviderError(f"{provider}: {e.__class__.__name__}: {e}") from e
            if resp.status_code == 429:
                if attempt < self._max_retries:
                    await self._sleep(_retry_after(resp))
                    continue
                raise ProviderError(f"{provider}: still rate limited after {self._max_retries} retries")
            if resp.status_code >= 400:
                raise ProviderError(f"{provider}: status {resp.status_code}")
            try:
                resp.json()
            except ValueError as e:
                raise ProviderError(f"{provider}: invalid JSON") from e
            return resp
        raise ProviderError(f"{provider}: no response")  # pragma: no cover - loop always returns or raises


def _retry_after(resp: httpx.Response) -> float:
    raw = resp.headers.get("Retry-After", "")
    try:
        value = float(raw)
    except ValueError:
        value = DEFAULT_RETRY_AFTER_S
    return max(0.0, min(value, MAX_RETRY_AFTER_S))
