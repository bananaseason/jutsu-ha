"""Stream proxy: Range/HEAD/Content-Length/Content-Type passthrough, upstream errors, poster cache, registry."""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator

import aiohttp
import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from custom_components.jutsu_tv.artwork.models import Artwork
from custom_components.jutsu_tv.playback.proxy import (
    DLNA_HEADERS,
    MAX_STREAM_RESUMES,
    StreamProxy,
    StreamRegistry,
    artwork_url,
    image_headers,
    poster_url,
    stream_url,
    upstream_headers,
)

BLOB = bytes(range(256)) * 400  # 102 400 bytes
CUT = 1000  # bytes a flaky upstream body carries before it hangs up


class Upstream:
    """Minimal Range-capable file server that records the request headers it saw."""

    def __init__(self) -> None:
        self.requests: list[dict[str, str]] = []
        self.cuts_left = 0
        self.poster_hits = 0
        self.poster_headers: list[dict[str, str]] = []

    async def video(self, request: web.Request) -> web.StreamResponse:
        self.requests.append(dict(request.headers))
        rng = request.headers.get("Range")
        if rng:
            start, _, end = rng.removeprefix("bytes=").partition("-")
            s = int(start)
            e = int(end) if end else len(BLOB) - 1
            body = BLOB[s : e + 1]
            return web.Response(
                status=206,
                body=body,
                headers={
                    "Content-Range": f"bytes {s}-{e}/{len(BLOB)}",
                    "Content-Type": "application/octet-stream",
                },
            )
        return web.Response(body=BLOB, headers={"Content-Type": "application/octet-stream"})

    async def flaky(self, request: web.Request) -> web.StreamResponse:
        """The CDN after a long pause: the next ``cuts_left`` bodies stop after CUT bytes, then it serves normally."""
        if self.cuts_left <= 0:
            return await self.video(request)
        self.cuts_left -= 1
        self.requests.append(dict(request.headers))
        rng = request.headers.get("Range")
        start, _, end = (rng or "bytes=0-").removeprefix("bytes=").partition("-")
        s, e = int(start), int(end) if end else len(BLOB) - 1
        resp = web.StreamResponse(status=206 if rng else 200)
        resp.content_length = e - s + 1
        if rng:
            resp.headers["Content-Range"] = f"bytes {s}-{e}/{len(BLOB)}"
        await resp.prepare(request)
        await resp.write(BLOB[s : s + CUT])
        assert request.transport is not None
        request.transport.close()  # hang up mid-body
        return resp

    async def moved(self, request: web.Request) -> web.Response:
        """A redirect to the same server under its other name (``localhost`` → ``127.0.0.1``): another host."""
        self.requests.append(dict(request.headers))
        port = request.url.port
        raise web.HTTPFound(f"http://127.0.0.1:{port}/v.mp4")

    async def forbidden(self, request: web.Request) -> web.Response:
        return web.Response(status=403, text="no")

    async def poster(self, request: web.Request) -> web.Response:
        self.poster_hits += 1
        self.poster_headers.append(dict(request.headers))
        return web.Response(body=b"\x89PNGfake", content_type="image/png")

    def app(self) -> web.Application:
        app = web.Application()
        app.add_routes(
            [
                web.get("/v.mp4", self.video),
                web.get("/flaky", self.flaky),
                web.get("/moved", self.moved),
                web.get("/forbidden", self.forbidden),
                web.get("/p.png", self.poster),
            ]
        )
        return app


@pytest.fixture
async def upstream() -> AsyncIterator[tuple[Upstream, str]]:
    up = Upstream()
    server = TestServer(up.app())
    await server.start_server()
    yield up, str(server.make_url("/"))
    await server.close()


@pytest.fixture
async def proxy_client() -> AsyncIterator[tuple[StreamProxy, TestClient]]:
    proxy = StreamProxy(StreamRegistry(), poster_headers={"Referer": "https://site.invalid/"})
    app = web.Application()
    app.add_routes(proxy.routes())
    async with TestClient(TestServer(app)) as c:
        yield proxy, c
    await proxy.close()


# --- registry ------------------------------------------------------------------------------------------------


def test_registry_dedupes_and_evicts() -> None:
    reg = StreamRegistry(capacity=2)
    t1 = reg.register("http://a/1.mp4", {"Referer": "r"})
    assert reg.register("http://a/1.mp4", {"Referer": "r"}) == t1  # same url + headers -> same token
    assert reg.register("http://a/1.mp4", {"Referer": "x"}) != t1
    reg.register("http://a/3.mp4", {})
    assert reg.get(t1) is None and len(reg) == 2  # oldest evicted
    tok = reg.register("http://a/4.mp4", {})
    reg.forget(tok)
    assert reg.get(tok) is None


def test_registry_pins_survive_eviction_until_released() -> None:
    reg = StreamRegistry(capacity=2)
    cur = reg.register("http://a/cur.mp4", {}, pin=True)
    nxt = reg.register("http://a/next.mp4", {}, pin=True)
    for i in range(5):  # unrelated registrations never evict a pinned token
        reg.register(f"http://a/{i}.mp4", {})
    assert reg.pinned(cur) and reg.pinned(nxt) and len(reg) == 2
    assert reg.register("http://a/cur.mp4", {}, pin=True) == cur  # a second session shares the token
    reg.release(cur)
    assert reg.get(cur) is not None  # still held by the other session
    reg.release(cur)
    assert reg.get(cur) is None and not reg.pinned(cur)
    reg.release("unknown")  # harmless
    reg.release(nxt)
    assert len(reg) == 0


def test_url_builders_and_tokens() -> None:
    base = "http://ha.example:8123/api/jutsu_tv/entry1"
    token = StreamRegistry().register("http://a/x.mp4", {"Cookie": "a=b"})
    assert len(token) >= 22  # 128 bit and more, url-safe
    assert stream_url(base + "/", token) == f"{base}/stream/{token}"
    assert poster_url(base, "onepiece") == f"{base}/poster/onepiece"
    assert artwork_url(base + "/", "onepiece") == f"{base}/artwork/onepiece?kind=banner"
    assert artwork_url(base, "onepiece", "cover") == f"{base}/artwork/onepiece?kind=cover"
    assert StreamProxy().registry is not StreamProxy().registry  # no shared global registry


# --- /stream ---------------------------------------------------------------------------------------------------


async def test_full_get_forwards_headers_and_forces_video_type(upstream, proxy_client) -> None:
    up, base = upstream
    proxy, client = proxy_client
    token = proxy.registry.register(base + "v.mp4", {"Referer": "https://site.invalid/", "Cookie": "s=1"})
    resp = await client.get(f"/stream/{token}")
    assert resp.status == 200
    assert resp.headers["Content-Type"] == "video/mp4"
    assert resp.headers["Content-Length"] == str(len(BLOB))
    assert resp.headers["Accept-Ranges"] == "bytes" and resp.headers["Cache-Control"] == "no-store"
    for k, v in DLNA_HEADERS.items():
        assert resp.headers[k] == v
    assert await resp.read() == BLOB
    seen = up.requests[-1]
    # the CDN (not the site's host) gets the Referer but never the session cookies
    assert seen["Referer"] == "https://site.invalid/" and "Cookie" not in seen and "Range" not in seen


def test_stream_cookies_go_to_the_site_hosts_only() -> None:
    headers = {"Referer": "https://jut.su/", "Cookie": "dle_password=x", "User-Agent": "ua"}
    assert upstream_headers(headers, "https://jut.su/v.mp4") == headers
    assert upstream_headers(headers, "https://media.jut.su/v.mp4") == headers
    cdn = upstream_headers({**headers, "Range": "bytes=0-"}, "https://abc.yandexwebcache.org/v.mp4")
    assert cdn == {"Referer": "https://jut.su/", "User-Agent": "ua", "Range": "bytes=0-"}
    assert "Cookie" not in upstream_headers(
        headers, "https://notjut.su/v.mp4"
    )  # a look-alike is not a subdomain


async def test_a_redirect_to_another_host_drops_the_cookies(upstream, proxy_client) -> None:
    up, base = upstream
    proxy, client = proxy_client
    site = base.replace("127.0.0.1", "localhost")
    headers = {"Referer": "http://localhost/", "Cookie": "s=1", "User-Agent": "ua"}
    token = proxy.registry.register(site + "moved", headers)
    resp = await client.get(f"/stream/{token}")
    assert resp.status == 200 and await resp.read() == BLOB
    first, followed = up.requests[-2], up.requests[-1]
    assert first["Cookie"] == "s=1"  # the site's own host
    assert "Cookie" not in followed and followed["Referer"] == "http://localhost/"  # the hop to another host


async def test_range_get_is_passed_through(upstream, proxy_client) -> None:
    up, base = upstream
    proxy, client = proxy_client
    token = proxy.registry.register(base + "v.mp4", {})
    resp = await client.get(f"/stream/{token}", headers={"Range": "bytes=100-199"})
    assert resp.status == 206
    assert resp.headers["Content-Range"] == f"bytes 100-199/{len(BLOB)}"
    assert resp.headers["Content-Length"] == "100"
    assert await resp.read() == BLOB[100:200]
    assert up.requests[-1]["Range"] == "bytes=100-199"
    resp = await client.get(f"/stream/{token}", headers={"Range": "bytes=102000-"})
    assert resp.status == 206 and await resp.read() == BLOB[102000:]


async def test_head_reports_full_length_without_body(upstream, proxy_client) -> None:
    up, base = upstream
    proxy, client = proxy_client
    token = proxy.registry.register(base + "v.mp4", {})
    resp = await client.head(f"/stream/{token}")
    assert resp.status == 200
    assert resp.headers["Content-Length"] == str(len(BLOB))
    assert resp.headers["Content-Type"] == "video/mp4" and resp.headers["Accept-Ranges"] == "bytes"
    assert await resp.read() == b""
    assert up.requests[-1]["Range"] == "bytes=0-0"  # one byte fetched upstream, nothing streamed


async def test_unknown_token_404(proxy_client) -> None:
    _, client = proxy_client
    assert (await client.get("/stream/nope")).status == 404
    assert (await client.head("/stream/nope")).status == 404


async def test_upstream_status_error_becomes_502(upstream, proxy_client) -> None:
    _, base = upstream
    proxy, client = proxy_client
    token = proxy.registry.register(base + "forbidden", {})
    resp = await client.get(f"/stream/{token}")
    assert resp.status == 502 and "403" in await resp.text()


async def test_expired_link_is_reresolved_once(upstream, proxy_client) -> None:
    """A signed jut.su URL 403s after expiry: the entry's refresher re-resolves it and the request is retried."""
    up, base = upstream
    proxy, client = proxy_client
    fresh: list[str] = []

    async def refresh() -> str | None:
        fresh.append(base + "v.mp4")
        return base + "v.mp4"

    token = proxy.registry.register(base + "forbidden", {"Referer": "r"}, refresh=refresh)
    resp = await client.get(f"/stream/{token}", headers={"Range": "bytes=0-9"})
    assert resp.status == 206 and len(await resp.read()) == 10
    assert fresh == [base + "v.mp4"] and proxy.registry.get(token).url == base + "v.mp4"
    assert up.requests[-1]["Referer"] == "r"
    resp = await client.get(f"/stream/{token}", headers={"Range": "bytes=0-9"})  # now served directly
    assert resp.status == 206 and len(fresh) == 1


async def test_reresolve_failure_or_same_url_is_502(upstream, proxy_client) -> None:
    _, base = upstream
    proxy, client = proxy_client

    async def nothing() -> str | None:
        return None

    async def same() -> str | None:
        return base + "forbidden"

    async def boom() -> str | None:
        raise RuntimeError("site down")

    for refresh in (nothing, same, boom):
        token = proxy.registry.register(base + "forbidden", {"x": refresh.__name__}, refresh=refresh)
        resp = await client.get(f"/stream/{token}")
        assert resp.status == 502 and "403" in await resp.text()


@pytest.mark.parametrize(
    ("rng", "want", "ranges"),
    [
        (None, BLOB, [None, f"bytes={CUT}-"]),
        ("bytes=100-", BLOB[100:], ["bytes=100-", f"bytes={100 + CUT}-"]),
        ("bytes=100-50099", BLOB[100:50100], ["bytes=100-50099", f"bytes={100 + CUT}-50099"]),
    ],
)
async def test_cut_body_is_resumed_from_the_byte_already_sent(
    upstream, proxy_client, rng, want, ranges
) -> None:
    """The CDN hung up on the paused TV: the same response carries on from a new upstream Range request."""
    up, base = upstream
    proxy, client = proxy_client
    up.cuts_left = 1
    token = proxy.registry.register(base + "flaky", {"Referer": "r"})
    resp = await client.get(f"/stream/{token}", headers={"Range": rng} if rng else {})
    assert resp.status == (206 if rng else 200)
    assert await resp.read() == want
    assert [r.get("Range") for r in up.requests] == ranges
    assert up.requests[-1]["Referer"] == "r"


async def test_cut_body_gives_up_after_the_resume_budget(upstream, proxy_client) -> None:
    up, base = upstream
    proxy, client = proxy_client
    up.cuts_left = 99
    token = proxy.registry.register(base + "flaky", {})
    resp = await client.get(f"/stream/{token}")
    with contextlib.suppress(aiohttp.ClientPayloadError):
        body = await asyncio.wait_for(resp.read(), 5)
        assert len(body) < len(BLOB)
    assert len(up.requests) == 1 + MAX_STREAM_RESUMES


async def test_upstream_unreachable_becomes_502(proxy_client) -> None:
    proxy, client = proxy_client
    token = proxy.registry.register("http://127.0.0.1:1/v.mp4", {})
    resp = await client.get(f"/stream/{token}")
    assert resp.status == 502


# --- /poster -----------------------------------------------------------------------------------------------------


def test_image_headers_keep_cookies_on_the_site_only() -> None:
    site = {"Referer": "https://jut.su/", "Cookie": "dle_password=x", "User-Agent": "ua"}
    assert image_headers(site, "https://gen.jut.su/uploads/a.jpg") == site
    assert image_headers(site, "https://jut.su/a.jpg") == site
    assert image_headers(site, "https://s4.anilist.co/file/a.jpg") == {"User-Agent": "ua"}
    assert image_headers(site, "https://media.kitsu.io/a.jpg") == {"User-Agent": "ua"}
    assert image_headers(site, "https://notjut.su/a.jpg") == {"User-Agent": "ua"}
    assert image_headers({}, "https://jut.su/a.jpg") == {}


async def test_poster_from_a_third_party_host_gets_no_site_cookies(upstream) -> None:
    up, base = upstream
    proxy = StreamProxy(
        StreamRegistry(),
        poster_headers={"Referer": "https://site.invalid/", "Cookie": "s=1", "User-Agent": "ua"},
    )
    app = web.Application()
    app.add_routes(proxy.routes())
    async with TestClient(TestServer(app)) as client:
        proxy.register_artwork("onepiece", base + "p.png", base + "p.png?banner")
        assert (await client.get("/artwork/onepiece?kind=banner")).status == 200
    await proxy.close()
    seen = up.poster_headers[-1]
    assert "Cookie" not in seen and "Referer" not in seen and seen["User-Agent"] == "ua"


async def test_poster_is_proxied_and_cached(upstream, proxy_client) -> None:
    up, base = upstream
    proxy, client = proxy_client
    assert (await client.get("/poster/onepiece")).status == 404
    proxy.register_poster("onepiece", base + "p.png")
    resp = await client.get("/poster/onepiece")
    assert resp.status == 200 and resp.headers["Content-Type"] == "image/png"
    assert await resp.read() == b"\x89PNGfake" and "max-age" in resp.headers["Cache-Control"]
    await client.get("/poster/onepiece")
    assert up.poster_hits == 1  # cached
    proxy.register_poster("onepiece", base + "p.png")  # same url keeps the cache
    await client.get("/poster/onepiece")
    assert up.poster_hits == 1
    proxy.register_poster("onepiece", base + "p.png?v=2")  # new url -> refetch
    await client.get("/poster/onepiece")
    assert up.poster_hits == 2


async def test_artwork_banner_falls_back_to_cover(upstream, proxy_client) -> None:
    up, base = upstream
    proxy, client = proxy_client
    assert (await client.get("/artwork/onepiece?kind=banner")).status == 404
    assert (await client.get("/artwork/onepiece?kind=sideways")).status == 400
    proxy.register_artwork("onepiece", base + "p.png", None)
    resp = await client.get("/artwork/onepiece?kind=banner")  # no banner known -> the cover
    assert resp.status == 200 and resp.headers["Content-Type"] == "image/png"
    assert (await client.get("/artwork/onepiece?kind=cover")).status == 200
    assert (await client.get("/artwork/onepiece")).status == 200  # kind defaults to banner
    assert up.poster_hits == 1  # one upstream fetch, served from the cover cache afterwards
    proxy.register_artwork("onepiece", base + "p.png", base + "p.png?banner")
    await client.get("/artwork/onepiece?kind=banner")
    assert up.poster_hits == 2 and proxy.image_url("onepiece", "banner") == base + "p.png?banner"
    proxy.register_artwork("onepiece", None, None)  # provider lost the banner: back to the cover
    assert proxy.image_url("onepiece", "banner") is None and proxy.image_url("onepiece") == base + "p.png"
    assert proxy.image_url("nope") is None


async def test_artwork_resolver_fills_unknown_slugs_once_per_ttl(upstream) -> None:
    _, base = upstream
    calls: list[str] = []
    clock = {"now": 0.0}

    async def resolver(slug: str) -> Artwork | None:
        calls.append(slug)
        if slug == "boom":
            raise RuntimeError("provider down")
        if slug == "onepiece":
            return Artwork(slug, base + "p.png", base + "p.png?banner", "anilist")
        return None

    proxy = StreamProxy(
        StreamRegistry(), artwork_resolver=resolver, poster_ttl_s=100, clock=lambda: clock["now"]
    )
    app = web.Application()
    app.add_routes(proxy.routes())
    async with TestClient(TestServer(app)) as client:
        assert (await client.get("/artwork/onepiece?kind=banner")).status == 200
        assert (await client.get("/poster/onepiece")).status == 200
        assert calls == ["onepiece"] and proxy.image_url("onepiece", "banner") == base + "p.png?banner"
        assert (await client.get("/poster/unknown")).status == 404
        assert (await client.get("/artwork/unknown")).status == 404
        assert calls == ["onepiece", "unknown"]  # a miss is not retried within the TTL
        clock["now"] += 101
        assert (await client.get("/poster/unknown")).status == 404
        assert calls == ["onepiece", "unknown", "unknown"]
        assert (await client.get("/artwork/boom")).status == 404  # resolver errors are swallowed
    await proxy.close()


async def test_poster_fallback_still_serves_the_cover_for_banner(upstream) -> None:
    _, base = upstream
    proxy = StreamProxy(StreamRegistry(), poster_fallback=lambda slug: base + "p.png")
    app = web.Application()
    app.add_routes(proxy.routes())
    async with TestClient(TestServer(app)) as client:
        assert (await client.get("/artwork/anything?kind=banner")).status == 200
        assert proxy.image_url("anything") == base + "p.png" and proxy.image_url("anything", "banner") is None
    await proxy.close()


async def test_poster_upstream_errors(upstream, proxy_client) -> None:
    _, base = upstream
    proxy, client = proxy_client
    proxy.register_poster("bad", base + "forbidden")
    assert (await client.get("/poster/bad")).status == 502
    proxy.register_poster("gone", "http://127.0.0.1:1/x.png")
    assert (await client.get("/poster/gone")).status == 502


async def test_session_is_reused_and_closed(proxy_client) -> None:
    proxy, _ = proxy_client
    s1 = await proxy.session()
    assert await proxy.session() is s1
    await proxy.close()
    assert s1.closed
    s2 = await proxy.session()
    assert s2 is not s1


def test_image_caches_are_bounded_least_recently_used_first() -> None:
    proxy = StreamProxy(StreamRegistry(), max_images=3)
    for slug in ("a", "b", "c"):
        proxy.register_poster(slug, f"http://img/{slug}")
    proxy._touch("a", "cover")  # ``a`` is used again, so ``b`` is the least recently used
    proxy.register_poster("d", "http://img/d")
    assert [proxy.image_url(s) for s in ("a", "b", "c", "d")] == [
        "http://img/a",
        None,
        "http://img/c",
        "http://img/d",
    ]


async def test_resolve_attempts_are_bounded() -> None:
    asked: list[str] = []

    async def resolver(slug: str) -> None:
        asked.append(slug)

    proxy = StreamProxy(StreamRegistry(), artwork_resolver=resolver, max_resolve_attempts=4)
    for n in range(50):
        await proxy._try_resolver(f"slug-{n}")
    assert len(proxy._resolve_attempts) == 4 and len(asked) == 50


async def test_a_malformed_slug_is_not_looked_up() -> None:
    asked: list[str] = []
    proxy = StreamProxy(
        StreamRegistry(),
        artwork_resolver=lambda s: asked.append(s),
        poster_fallback=lambda s: asked.append(s),
    )
    app = web.Application()
    app.add_routes(proxy.routes())
    async with TestClient(TestServer(app)) as client:
        assert (await client.get("/poster/x%3Fy")).status == 404
        assert (await client.get("/artwork/Bad_Slug")).status == 404
    assert asked == []
    await proxy.close()
