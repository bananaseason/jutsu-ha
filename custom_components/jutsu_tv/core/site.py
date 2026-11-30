"""The service's view of a video site: one object bundling the site's module functions.

`Service` only talks to a :class:`Site`; :class:`JutsuSite` adapts the ``jutsu`` package and
:class:`fakes.FakeSite` replaces it in tests. Another site implements the same protocol.
"""

from __future__ import annotations

from typing import Any, Literal, Protocol

from ..core.browse import CatalogFilters, CatalogPage, CatalogQuery
from ..core.models import Anime, Episode, Home, QueueAdd, Source
from ..jutsu.client import AuthFailed, GatedError, LoginExpired, SiteError

__all__ = ["AuthFailed", "GatedError", "JutsuSite", "LoginExpired", "Site", "SiteError"]


class Site(Protocol):
    async def search(self, query: str, *, limit: int = 10) -> list[Anime]: ...
    async def anime(self, slug: str) -> Anime: ...
    async def my_list(self, *, max_pages: int = 3) -> list[Anime]: ...
    async def sources(self, ep: Episode) -> list[Source]: ...
    async def resume_point(self, anime: Anime) -> tuple[Episode, int]: ...
    async def save_position(self, ep: Episode, position_s: int, duration_s: int) -> None: ...
    async def mark_watched(self, ep: Episode) -> None: ...
    async def next_action(self, ep: Episode, action: Literal["watched", "dontshow"]) -> None: ...
    async def add_to_queue(self, slug: str) -> QueueAdd: ...
    async def home(self) -> Home: ...
    async def catalog_filters(self) -> CatalogFilters: ...
    async def browse(self, query: CatalogQuery) -> CatalogPage: ...
    async def check_login(self) -> bool: ...
    def stream_headers(self) -> dict[str, str]: ...
    async def login(self, login: str, password: str) -> bool: ...
    def last_fetch_anonymous(self) -> bool: ...


def jutsu_available() -> bool:
    """True when the jut.su adapter functions the site wrapper needs exist."""
    try:
        from ..jutsu import catalog, client, episode, progress
    except ImportError:  # pragma: no cover
        return False
    return all(
        hasattr(mod, name)
        for mod, name in (
            (client, "JutsuClient"),
            (catalog, "search"),
            (catalog, "anime"),
            (episode, "sources"),
            (progress, "resume_point"),
            (progress, "save_position"),
            (progress, "mark_watched"),
        )
    )


class JutsuSite:
    """Adapter over the ``jutsu`` package. ``client`` is a ``JutsuClient``; ``referer`` is the site origin."""

    def __init__(self, client: Any, *, referer: str, user_agent: str) -> None:
        from ..jutsu import catalog, episode, home, progress

        self._client = client
        self._home = home
        self._catalog = catalog
        self._episode = episode
        self._progress = progress
        self._referer = referer
        self._user_agent = user_agent

    async def search(self, query: str, *, limit: int = 10) -> list[Anime]:
        return await self._catalog.search(self._client, query, limit=limit)

    async def anime(self, slug: str) -> Anime:
        return await self._catalog.anime(self._client, slug)

    async def my_list(self, *, max_pages: int = 3) -> list[Anime]:
        return await self._catalog.my_list(self._client, max_pages=max_pages)

    async def sources(self, ep: Episode) -> list[Source]:
        return await self._episode.sources(self._client, ep)

    async def resume_point(self, anime: Anime) -> tuple[Episode, int]:
        return await self._progress.resume_point(self._client, anime)

    async def save_position(self, ep: Episode, position_s: int, duration_s: int) -> None:
        await self._progress.save_position(self._client, ep, position_s, duration_s)

    async def mark_watched(self, ep: Episode) -> None:
        await self._progress.mark_watched(self._client, ep)

    async def next_action(self, ep: Episode, action: Literal["watched", "dontshow"]) -> None:
        await self._progress.next_action(self._client, ep, action)

    async def add_to_queue(self, slug: str) -> QueueAdd:
        """The anime page's «Добавить в раздел «На очереди»» (``progress.add_to_queue``)."""
        return await self._progress.add_to_queue(self._client, slug)

    async def home(self) -> Home:
        """The account's front page: queue, recommendations, new episodes (empty when the session is anonymous)."""
        return await self._home.fetch_home(self._client)

    async def catalog_filters(self) -> CatalogFilters:
        """The catalogue's genres, themes, years and orders (``/anime/``, anonymous is fine)."""
        return await self._catalog.filters(self._client)

    async def browse(self, query: CatalogQuery) -> CatalogPage:
        """One page of the catalogue under the query's filters (the site's ajax filter form)."""
        return await self._catalog.browse(
            self._client,
            genres=query.genres,
            types=query.types,
            years=query.years,
            sort=query.sort,
            text=query.text,
            page=query.page,
        )

    async def check_login(self) -> bool:
        """Live check of the session: the front page carries a login hash only for a logged-in account."""
        try:
            await self._client.get("/")
        except LoginExpired:
            return False
        return bool(self._client.login_hash)

    def stream_headers(self) -> dict[str, str]:
        """Headers of a request that needs the session. The stream proxy sends the ``Cookie`` only to the site's own
        hosts and the video CDN gets the User-Agent and Referer alone (``playback.proxy.upstream_headers``)."""
        cookies = self._client.cookies()
        headers = {"Referer": self._referer, "User-Agent": self._user_agent}
        if cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        return headers

    async def login(self, login: str, password: str) -> bool:
        """Programmatic DLE login (``jutsu.auth``); raises ``AuthFailed`` or ``SiteError``."""
        from ..jutsu import auth

        return await auth.login(self._client, login, password)

    def last_fetch_anonymous(self) -> bool:
        """True when the last page the client fetched carried an empty ``dle_login_hash`` (expiry pre-emption)."""
        return getattr(self._client, "login_hash", None) == ""
