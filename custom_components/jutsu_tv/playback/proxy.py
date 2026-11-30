"""Stream proxy: ``GET/HEAD .../stream/{token}`` forwards an upstream mp4 with configurable headers/cookies.

Why: DLNA renderers and Chromecasts send neither cookies nor a Referer and some refuse https, so the TV plays
``http://<home assistant>/api/jutsu_tv/<entry id>/stream/<token>`` and this module fetches the real URL.
Guarantees the renderers need: plain http, ``Range`` passthrough (206 + ``Content-Range``), ``HEAD`` with the
full ``Content-Length``, ``Content-Type: video/mp4``, ``Accept-Ranges: bytes``, chunked streaming without
buffering the file. Nothing is cached. Tokens are random (144 bit) and expire with the registry's capacity, except
**pinned** ones (the current and the queued-next episode of a live session): those survive until the session
releases them. A signed link can expire mid-episode: an entry may carry a ``refresh`` coroutine that
re-resolves the mp4 URL, and the proxy calls it once on an upstream 403/404/410 before answering 502.
The CDN also drops a connection a paused renderer stopped draining: a body cut upstream is continued from the
byte already sent on a new ``Range`` request inside the same response (``stream.resumed``), up to 3 times.

``.../poster/{slug}`` (the portrait cover) and ``.../artwork/{slug}?kind=banner|cover`` (the wide banner,
falling back to the cover) are the small cached image proxies for the UI (same module, same session).
Images are registered by the service (``register_artwork``) or resolved lazily through ``artwork_resolver``
(``ArtworkResolver.resolve_slug``: SQLite cache → AniList/Kitsu, for anime the database already knows) so posters survive a restart;
``poster_fallback`` is the last resort for the cover. The image routes are public, so a slug must match
:data:`SLUG_RE` and the resolver / fallback callbacks given to the proxy must answer from stored data only (never
fetch the site for a slug nobody registered); the image caches are bounded (least recently used first).

The URL builders take ``public_url`` = ``<base url>/api/jutsu_tv/<entry id>``; the HTTP views in ``views.py`` hand
requests to :meth:`StreamProxy.handle_stream`, :meth:`~StreamProxy.handle_poster` and
:meth:`~StreamProxy.handle_artwork`.
"""

from __future__ import annotations

import inspect
import logging
import re
import secrets
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlsplit

import aiohttp
from aiohttp import web

from ..log import event, get_logger

STREAM_PREFIX = "/stream/"
POSTER_PREFIX = "/poster/"
ARTWORK_PREFIX = "/artwork/"
ARTWORK_KINDS = ("cover", "banner")
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9-]*")  # the site's anime slugs; anything else never reaches a lookup
MAX_IMAGES = 512  # cached images (slug, kind); the least recently used are forgotten
MAX_RESOLVE_ATTEMPTS = 1024  # slugs the resolver was asked about; the least recently asked are forgotten
VIDEO_TYPE = "video/mp4"
DLNA_HEADERS = {
    "transferMode.dlna.org": "Streaming",
    "contentFeatures.dlna.org": "DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000",
}
REFRESH_STATUSES = frozenset({403, 404, 410})  # a signed link that expired: re-resolve once
REFRESH_MIN_INTERVAL_S = 5.0  # a renderer fires many Range requests; do not hammer the site on a 403 storm
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
MAX_REDIRECTS = 5
MAX_STREAM_RESUMES = 3  # upstream drops one response may survive (each resumes at the byte already sent)
RE_SINGLE_RANGE = re.compile(r"bytes=(\d+)-(\d*)")
HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "transfer-encoding",
    "te",
    "trailer",
    "upgrade",
    "proxy-authorization",
}


def is_slug(value: str) -> bool:
    """True for a well-formed anime slug (``a-z``, digits, hyphens; not starting with a hyphen)."""
    return SLUG_RE.fullmatch(value) is not None


Refresher = Callable[[], Awaitable[str | None]]  # re-resolves the upstream URL; None = could not


def _single_range(rng: str | None) -> tuple[int, int | None] | None:
    """(first byte, last byte or None) of the request: (0, None) without ``Range``, None for forms we cannot resume."""
    if not rng:
        return 0, None
    m = RE_SINGLE_RANGE.fullmatch(rng.strip())
    if m is None:
        return None
    return int(m.group(1)), int(m.group(2)) if m.group(2) else None


@dataclass(slots=True)
class StreamEntry:
    url: str
    headers: dict[str, str]
    created_at: float
    content_type: str = VIDEO_TYPE
    refresh: Refresher | None = None
    refreshed_at: float = 0.0
    pins: int = 0  # > 0: held by a live session, never evicted; ``release`` forgets it at 0


@dataclass(slots=True)
class PosterEntry:
    url: str
    body: bytes | None = None
    content_type: str = "image/jpeg"
    fetched_at: float = 0.0
    headers: dict[str, str] = field(default_factory=dict)


class StreamRegistry:
    """token → upstream url + headers; bounded, oldest unpinned evicted first."""

    def __init__(self, *, capacity: int = 64, clock: Callable[[], float] = time.monotonic) -> None:
        self._entries: OrderedDict[str, StreamEntry] = OrderedDict()
        self._capacity = capacity
        self._clock = clock

    def register(
        self,
        url: str,
        headers: dict[str, str] | None = None,
        *,
        content_type: str = VIDEO_TYPE,
        refresh: Refresher | None = None,
        pin: bool = False,
    ) -> str:
        """Token for ``url``; the same url+headers give the same token (stable for restarts of play).

        ``pin=True`` holds the entry for a session (count-based: two sessions sharing a token must both
        :meth:`release` it). ``refresh`` replaces the entry's re-resolver.
        """
        wanted = dict(headers or {})
        for token, entry in self._entries.items():
            if entry.url == url and entry.headers == wanted:
                self._entries.move_to_end(token)
                if refresh is not None:
                    entry.refresh = refresh
                if pin:
                    entry.pins += 1
                return token
        token = secrets.token_urlsafe(18)  # 144 bit
        self._entries[token] = StreamEntry(
            url, wanted, self._clock(), content_type, refresh=refresh, pins=1 if pin else 0
        )
        self._evict()
        return token

    def _evict(self) -> None:
        while len(self._entries) > self._capacity:
            victim = next((tok for tok, e in self._entries.items() if e.pins == 0), None)
            if victim is None:
                return
            del self._entries[victim]

    def get(self, token: str) -> StreamEntry | None:
        return self._entries.get(token)

    def forget(self, token: str) -> None:
        self._entries.pop(token, None)

    def release(self, token: str) -> None:
        """Drop one pin; the entry is forgotten once nobody holds it."""
        entry = self._entries.get(token)
        if entry is None:
            return
        entry.pins = max(0, entry.pins - 1)
        if entry.pins == 0:
            del self._entries[token]

    def pinned(self, token: str) -> bool:
        entry = self._entries.get(token)
        return entry is not None and entry.pins > 0

    def __len__(self) -> int:
        return len(self._entries)


def stream_path(token: str) -> str:
    return f"{STREAM_PREFIX}{token}"


def stream_url(public_url: str, token: str) -> str:
    return public_url.rstrip("/") + stream_path(token)


def poster_url(public_url: str, slug: str) -> str:
    return public_url.rstrip("/") + POSTER_PREFIX + slug


def artwork_url(public_url: str, slug: str, kind: str = "banner") -> str:
    return f"{public_url.rstrip('/')}{ARTWORK_PREFIX}{slug}?kind={kind}"


def image_headers(site_headers: dict[str, str], image_url: str) -> dict[str, str]:
    """Headers for fetching ``image_url``: the site's own (Referer, Cookie, User-Agent) only when the image
    lives on the site's domain (``Referer`` host or a subdomain of it); third-party CDNs (AniList, Kitsu)
    get the User-Agent alone, so the session cookies never leave the site."""
    site_host = (urlsplit(site_headers.get("Referer", "")).hostname or "").lower()
    host = (urlsplit(image_url).hostname or "").lower()
    if site_host and host and (host == site_host or host.endswith("." + site_host)):
        return dict(site_headers)
    return {k: v for k, v in site_headers.items() if k.lower() == "user-agent"}


def _same_site(site_headers: dict[str, str], url: str) -> bool:
    site_host = (
        urlsplit(next((v for k, v in site_headers.items() if k.lower() == "referer"), "")).hostname or ""
    ).lower()
    host = (urlsplit(url).hostname or "").lower()
    return bool(site_host and host and (host == site_host or host.endswith("." + site_host)))


def upstream_headers(headers: dict[str, str], url: str) -> dict[str, str]:
    """Headers for one upstream request of a stream: the session cookies go to the site's own hosts only (the
    ``Referer`` names the site); the video CDN gets the rest (User-Agent, Referer, ``Range``)."""
    if _same_site(headers, url):
        return dict(headers)
    return {k: v for k, v in headers.items() if k.lower() not in ("cookie", "authorization")}


class StreamProxy:
    def __init__(
        self,
        registry: StreamRegistry | None = None,
        *,
        session_factory: Callable[[], aiohttp.ClientSession] | None = None,
        chunk_size: int = 256 * 1024,
        upstream_timeout_s: float = 30,
        poster_ttl_s: float = 24 * 3600,
        poster_headers: dict[str, str] | None = None,
        poster_fallback: Callable[[str], Any] | None = None,
        artwork_resolver: Callable[[str], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        max_images: int = MAX_IMAGES,
        max_resolve_attempts: int = MAX_RESOLVE_ATTEMPTS,
    ) -> None:
        # not ``registry or ...``: an empty registry is falsy (``__len__``)
        self.registry = registry if registry is not None else StreamRegistry()
        self._session_factory = session_factory
        self._session: aiohttp.ClientSession | None = None
        self._chunk = chunk_size
        self._timeout = aiohttp.ClientTimeout(
            total=None, sock_connect=upstream_timeout_s, sock_read=upstream_timeout_s
        )
        self._images: OrderedDict[tuple[str, str], PosterEntry] = OrderedDict()  # (slug, kind) -> entry, LRU
        self._max_images = max_images
        self._max_attempts = max_resolve_attempts
        self._poster_ttl = poster_ttl_s
        self._poster_headers = dict(poster_headers or {})
        self._poster_fallback = (
            poster_fallback  # slug -> upstream URL for posters never registered (after a restart)
        )
        self._artwork_resolver = artwork_resolver  # slug -> object with cover_url/banner_url, or None
        self._resolve_attempts: OrderedDict[str, float] = OrderedDict()  # slug -> when asked, LRU
        self._clock = clock
        self.log = get_logger("proxy")

    # --- wiring -----------------------------------------------------------------------------------------

    def routes(self) -> list[web.RouteDef]:
        """Plain aiohttp routes (used by the tests); inside Home Assistant the views in ``views.py`` serve them."""
        return [
            web.get(
                STREAM_PREFIX + "{token}", self.handle_stream
            ),  # aiohttp serves HEAD through the same handler
            web.get(POSTER_PREFIX + "{slug}", self.handle_poster),
            web.get(ARTWORK_PREFIX + "{slug}", self.handle_artwork),
        ]

    def register_poster(self, slug: str, url: str) -> None:
        """Remember the portrait cover of ``slug`` (a different URL replaces the cached image)."""
        self._register(slug, "cover", url)

    def register_artwork(self, slug: str, cover_url: str | None, banner_url: str | None) -> None:
        if cover_url:
            self._register(slug, "cover", cover_url)
        if banner_url:
            self._register(slug, "banner", banner_url)
        elif (slug, "banner") in self._images:
            del self._images[(slug, "banner")]  # the provider has no banner any more: serve the cover

    def image_url(self, slug: str, kind: str = "cover") -> str | None:
        entry = self._images.get((slug, kind))
        return entry.url if entry else None

    def _register(self, slug: str, kind: str, url: str) -> None:
        current = self._images.get((slug, kind))
        if current is None or current.url != url:
            self._images[(slug, kind)] = PosterEntry(url)
        self._images.move_to_end((slug, kind))
        while len(self._images) > self._max_images:
            self._images.popitem(last=False)

    async def session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            if self._session_factory is not None:
                self._session = self._session_factory()
            else:
                self._session = aiohttp.ClientSession(timeout=self._timeout, auto_decompress=False)
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    # --- /stream ----------------------------------------------------------------------------------------

    async def handle_stream(self, request: web.Request) -> web.StreamResponse:
        entry = self.registry.get(request.match_info["token"])
        if entry is None:
            raise web.HTTPNotFound(text="unknown stream token")
        upstream_headers = {k: v for k, v in entry.headers.items() if k.lower() not in HOP_BY_HOP}
        is_head = request.method == "HEAD"
        rng = request.headers.get("Range")
        if is_head:
            upstream_headers["Range"] = "bytes=0-0"
        elif rng:
            upstream_headers["Range"] = rng
        session = await self.session()
        upstream = await self._fetch(session, entry, upstream_headers)
        if upstream.status in REFRESH_STATUSES and await self._refresh(entry):
            upstream.release()
            upstream.close()
            upstream = await self._fetch(session, entry, upstream_headers)
        try:
            if upstream.status >= 400:
                event(self.log, "stream.upstream_status", status=upstream.status)
                raise web.HTTPBadGateway(text=f"upstream status {upstream.status}")
            headers = self._response_headers(upstream, entry, is_head=is_head, ranged=bool(rng))
            status = 200 if is_head else (206 if upstream.status == 206 else 200)
            resp = web.StreamResponse(status=status, headers=headers)
            if is_head:
                await resp.prepare(request)
                return resp
            await resp.prepare(request)
            bounds = _single_range(rng)
            offset, end = bounds if bounds else (0, None)
            resumes = 0
            while True:
                try:
                    async for chunk in upstream.content.iter_chunked(self._chunk):
                        try:
                            await resp.write(chunk)
                        except ConnectionResetError as e:  # the renderer hung up (seek, stop, probing)
                            event(self.log, "stream.aborted", error=type(e).__name__)
                            return resp
                        offset += len(chunk)
                except (aiohttp.ClientPayloadError, aiohttp.ClientConnectionError) as e:
                    # The CDN drops a connection a paused renderer stopped draining (the TV then gets a cut
                    # body and gives up). Carry on from the byte the renderer already has, on a fresh upstream
                    # request, inside the same response.
                    fresh = None
                    if bounds and resumes < MAX_STREAM_RESUMES:
                        fresh = await self._resume(session, entry, upstream_headers, offset, end)
                    if fresh is None:
                        event(self.log, "stream.aborted", error=type(e).__name__)
                        if request.transport is not None:
                            request.transport.close()  # a cut body must end the connection, or the renderer waits
                        return resp
                    resumes += 1
                    event(self.log, "stream.resumed", offset=offset, error=type(e).__name__)
                    upstream.release()
                    upstream = fresh
                    continue
                break
            await resp.write_eof()
            return resp
        finally:
            upstream.release()
            if is_head:
                upstream.close()

    async def _resume(
        self,
        session: aiohttp.ClientSession,
        entry: StreamEntry,
        headers: dict[str, str],
        offset: int,
        end: int | None,
    ) -> aiohttp.ClientResponse | None:
        """A new upstream request for bytes ``offset``…``end``; None when the upstream will not serve it."""
        headers = {**headers, "Range": f"bytes={offset}-{'' if end is None else end}"}
        try:
            upstream = await self._fetch(session, entry, headers)
            if upstream.status in REFRESH_STATUSES and await self._refresh(entry):
                upstream.release()
                upstream.close()
                upstream = await self._fetch(session, entry, headers)
        except web.HTTPBadGateway:
            return None
        if upstream.status != 206:
            event(self.log, "stream.resume_refused", status=upstream.status)
            upstream.release()
            return None
        return upstream

    async def _fetch(
        self, session: aiohttp.ClientSession, entry: StreamEntry, headers: dict[str, str]
    ) -> aiohttp.ClientResponse:
        url = entry.url
        try:
            # redirects are followed here, one hop at a time, so the cookies never follow a hop to another host
            for _ in range(MAX_REDIRECTS + 1):
                resp = await session.get(url, headers=upstream_headers(headers, url), allow_redirects=False)
                location = resp.headers.get("Location")
                if resp.status not in REDIRECT_STATUSES or not location:
                    return resp
                resp.release()
                url = urljoin(str(resp.url), location)
        except (aiohttp.ClientError, TimeoutError) as e:
            event(self.log, "stream.upstream_error", error=repr(e))
            raise web.HTTPBadGateway(text="upstream unreachable") from e
        event(self.log, "stream.upstream_error", error="too many redirects")
        raise web.HTTPBadGateway(text="upstream unreachable")

    async def _refresh(self, entry: StreamEntry) -> bool:
        """Re-resolve the upstream URL (expired signature); True when a retry with ``entry.url`` makes sense."""
        if entry.refresh is None:
            return False
        now = self._clock()
        if now - entry.refreshed_at < REFRESH_MIN_INTERVAL_S:
            return entry.refreshed_at > 0  # refreshed for another request moments ago: retry with its URL
        entry.refreshed_at = now
        try:
            fresh = await entry.refresh()
        except Exception as e:  # noqa: BLE001 - the site failing must surface as 502, not a crash
            event(self.log, "stream.refresh_failed", level=logging.WARNING, error=repr(e))
            return False
        if not fresh:
            event(self.log, "stream.refresh_failed", level=logging.WARNING, error="no source")
            return False
        changed = fresh != entry.url
        entry.url = fresh
        event(self.log, "stream.refreshed", changed=changed)
        return changed

    def _response_headers(
        self, upstream: aiohttp.ClientResponse, entry: StreamEntry, *, is_head: bool, ranged: bool
    ) -> dict[str, str]:
        headers: dict[str, str] = {"Accept-Ranges": "bytes", "Cache-Control": "no-store", **DLNA_HEADERS}
        ctype = upstream.headers.get("Content-Type", "")
        headers["Content-Type"] = ctype if ctype.startswith("video/") else entry.content_type
        total, content_range = _parse_content_range(upstream.headers.get("Content-Range"))
        length = upstream.headers.get("Content-Length")
        if is_head:
            if total is not None:
                headers["Content-Length"] = str(total)
            elif length is not None and upstream.status == 200:
                headers["Content-Length"] = length
            return headers
        if upstream.status == 206 and content_range:
            headers["Content-Range"] = content_range
        if length is not None:
            headers["Content-Length"] = length
        return headers

    # --- /poster and /artwork ---------------------------------------------------------------------------

    async def handle_poster(self, request: web.Request) -> web.Response:
        return await self._serve_image(request, request.match_info["slug"], "cover")

    async def handle_artwork(self, request: web.Request) -> web.Response:
        kind = request.query.get("kind", "banner")
        if kind not in ARTWORK_KINDS:
            raise web.HTTPBadRequest(text=f"kind must be one of {', '.join(ARTWORK_KINDS)}")
        return await self._serve_image(request, request.match_info["slug"], kind)

    def _touch(self, slug: str, kind: str) -> PosterEntry | None:
        entry = self._images.get((slug, kind))
        if entry is not None:
            self._images.move_to_end((slug, kind))
        return entry

    async def _entry(self, slug: str, kind: str) -> PosterEntry | None:
        entry = self._touch(slug, kind)
        if entry is None:
            await self._try_resolver(slug)
            entry = self._images.get((slug, kind))
        if entry is None and kind == "cover" and self._poster_fallback is not None:
            url = await self._call(self._poster_fallback, slug, "poster_fallback")
            if url:
                self.register_poster(slug, str(url))
                entry = self._images.get((slug, kind))
        if entry is None and kind == "banner":
            return await self._entry(slug, "cover")  # no wide image: the cover still makes a hero
        return entry

    async def _try_resolver(self, slug: str) -> None:
        """Ask the artwork resolver once per ``poster_ttl`` for a slug the service never registered."""
        if self._artwork_resolver is None:
            return
        now = self._clock()
        last = self._resolve_attempts.get(slug)
        if last is not None and now - last < self._poster_ttl:
            return
        self._resolve_attempts[slug] = now
        self._resolve_attempts.move_to_end(slug)
        while len(self._resolve_attempts) > self._max_attempts:
            self._resolve_attempts.popitem(last=False)
        art = await self._call(self._artwork_resolver, slug, "artwork_resolver")
        if art is not None:
            self.register_artwork(
                slug, getattr(art, "cover_url", None) or None, getattr(art, "banner_url", None) or None
            )

    async def _call(self, fn: Callable[[str], Any], slug: str, name: str) -> Any:
        try:
            result = fn(slug)
            if inspect.isawaitable(result):
                result = await result
            return result
        except Exception as e:  # noqa: BLE001 - a missing poster must not break the UI
            self.log.info("event=%s_failed slug=%s err=%s", name, slug, e)
            return None

    async def _serve_image(self, request: web.Request, slug: str, kind: str) -> web.Response:
        if not is_slug(slug):
            raise web.HTTPNotFound(text="unknown poster")
        entry = await self._entry(slug, kind)
        if entry is None:
            raise web.HTTPNotFound(text="unknown poster")
        now = self._clock()
        if entry.body is None or now - entry.fetched_at > self._poster_ttl:
            session = await self.session()
            try:
                headers = image_headers(self._poster_headers, entry.url)
                async with session.get(entry.url, headers=headers) as upstream:
                    if upstream.status != 200:
                        raise web.HTTPBadGateway(text=f"upstream status {upstream.status}")
                    entry.body = await upstream.read()
                    entry.content_type = upstream.headers.get("Content-Type", "image/jpeg").split(";")[0]
                    entry.fetched_at = now
            except (aiohttp.ClientError, TimeoutError) as e:
                if entry.body is None:
                    raise web.HTTPBadGateway(text="upstream unreachable") from e
        return web.Response(
            body=entry.body,
            content_type=entry.content_type,
            headers={"Cache-Control": "public, max-age=3600"},
        )


def _parse_content_range(value: str | None) -> tuple[int | None, str | None]:
    """``bytes 0-0/12345`` → (12345, value); total None when unknown (``*``)."""
    if not value or not value.startswith("bytes "):
        return None, None
    _, _, total = value.partition("/")
    try:
        return (int(total) if total.strip() != "*" else None), value
    except ValueError:
        return None, value
