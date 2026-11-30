"""The stream and image views: public routes that dispatch to the proxy of the named config entry."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from aiohttp import web
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import MockConfigEntry

from custom_components.jutsu_tv.const import DOMAIN
from custom_components.jutsu_tv.playback.proxy import StreamProxy, StreamRegistry, stream_url
from custom_components.jutsu_tv.views import async_register_views

BLOB = bytes(range(256)) * 100
POSTER = b"\x89PNG-poster"


async def video(request: web.Request) -> web.StreamResponse:
    rng = request.headers.get("Range")
    if rng:
        start, _, end = rng.removeprefix("bytes=").partition("-")
        s, e = int(start), int(end) if end else len(BLOB) - 1
        return web.Response(
            status=206,
            body=BLOB[s : e + 1],
            headers={"Content-Range": f"bytes {s}-{e}/{len(BLOB)}", "Content-Type": "video/mp4"},
        )
    return web.Response(body=BLOB, headers={"Content-Type": "video/mp4"})


async def poster(request: web.Request) -> web.StreamResponse:
    return web.Response(body=POSTER, content_type="image/png")


@pytest.fixture
async def upstream(aiohttp_server):
    app = web.Application()
    app.router.add_get("/ep.mp4", video)
    app.router.add_get("/poster.png", poster)
    return await aiohttp_server(app)


@pytest.fixture
async def entry(hass: HomeAssistant, upstream) -> MockConfigEntry:
    await async_setup_component(hass, "http", {})
    async_register_views(hass)
    async_register_views(hass)  # registering twice is harmless
    config_entry = MockConfigEntry(domain=DOMAIN, entry_id="entry1")
    config_entry.add_to_hass(hass)
    config_entry.mock_state(hass, ConfigEntryState.LOADED)
    proxy = StreamProxy(StreamRegistry())
    config_entry.runtime_data = SimpleNamespace(proxy=proxy)
    yield config_entry
    await proxy.close()


def base(entry: MockConfigEntry) -> str:
    return f"/api/jutsu_tv/{entry.entry_id}"


async def test_stream_get_range_and_head(hass_client_no_auth, entry, upstream) -> None:
    proxy: StreamProxy = entry.runtime_data.proxy
    token = proxy.registry.register(str(upstream.make_url("/ep.mp4")), {"User-Agent": "tv-test"})
    client = await hass_client_no_auth()  # no Authorization header: the TV cannot send one
    path = stream_url(base(entry), token)

    full = await client.get(path)
    assert full.status == 200 and await full.read() == BLOB
    assert full.headers["Accept-Ranges"] == "bytes" and full.headers["Content-Type"] == "video/mp4"

    part = await client.get(path, headers={"Range": "bytes=100-199"})
    assert part.status == 206 and await part.read() == BLOB[100:200]
    assert part.headers["Content-Range"] == f"bytes 100-199/{len(BLOB)}"

    head = await client.head(path)
    assert head.status == 200 and head.headers["Content-Length"] == str(len(BLOB))
    assert await head.read() == b""


async def test_unknown_token_is_404(hass_client_no_auth, entry) -> None:
    client = await hass_client_no_auth()
    assert (await client.get(f"{base(entry)}/stream/nope")).status == 404
    assert (await client.head(f"{base(entry)}/stream/nope")).status == 404


async def test_missing_unloaded_or_idle_entry_is_404(hass: HomeAssistant, hass_client_no_auth, entry) -> None:
    proxy: StreamProxy = entry.runtime_data.proxy
    token = proxy.registry.register("http://127.0.0.1:9/x.mp4", {})
    client = await hass_client_no_auth()
    assert (await client.get(f"/api/jutsu_tv/missing/stream/{token}")).status == 404
    assert (await client.get("/api/jutsu_tv/missing/poster/onepiece")).status == 404

    entry.mock_state(hass, ConfigEntryState.NOT_LOADED)
    assert (await client.get(stream_url(base(entry), token))).status == 404

    entry.mock_state(hass, ConfigEntryState.LOADED)
    entry.runtime_data = None  # loaded but no runtime: nothing to serve
    assert (await client.get(stream_url(base(entry), token))).status == 404


async def test_poster_and_artwork(hass_client_no_auth, entry, upstream) -> None:
    proxy: StreamProxy = entry.runtime_data.proxy
    proxy.register_artwork("onepiece", str(upstream.make_url("/poster.png")), None)
    client = await hass_client_no_auth()

    cover = await client.get(f"{base(entry)}/poster/onepiece")
    assert cover.status == 200 and await cover.read() == POSTER
    assert cover.headers["Content-Type"] == "image/png"

    banner = await client.get(f"{base(entry)}/artwork/onepiece")  # no banner: the cover stands in
    assert banner.status == 200 and await banner.read() == POSTER
    assert (await client.get(f"{base(entry)}/artwork/onepiece?kind=cover")).status == 200
    assert (await client.get(f"{base(entry)}/artwork/onepiece?kind=huge")).status == 400
    assert (await client.get(f"{base(entry)}/poster/unknown-anime")).status == 404


async def test_image_routes_take_only_well_formed_slugs(hass_client_no_auth, entry) -> None:
    """The URL is decoded, so ``%3F``/``%2F`` reach the view as ``?``/``/``: such a slug is 404 before any lookup."""
    asked: list[str] = []

    def resolver(slug: str):
        asked.append(slug)

    proxy: StreamProxy = entry.runtime_data.proxy
    proxy._artwork_resolver = resolver
    proxy._poster_fallback = resolver
    client = await hass_client_no_auth()
    for slug in ("index.php%3Faction%3Dlogout%26x%3D", "a%2Fb", "-lead", "UPPER", "a%20b", "%2e%2e"):
        for route in ("poster", "artwork"):
            assert (await client.get(f"{base(entry)}/{route}/{slug}")).status == 404, (route, slug)
    assert asked == []
    assert (
        await client.get(f"{base(entry)}/poster/well-formed-1")
    ).status == 404  # shaped like a slug: looked up
    assert asked  # ... but only through the callbacks the entry was wired with


async def test_a_foreign_config_entry_is_404(hass: HomeAssistant, hass_client_no_auth, entry) -> None:
    other = MockConfigEntry(domain="other_domain", entry_id="foreign")
    other.add_to_hass(hass)
    other.mock_state(hass, ConfigEntryState.LOADED)
    proxy = StreamProxy(StreamRegistry())
    other.runtime_data = SimpleNamespace(proxy=proxy)
    token = proxy.registry.register("http://127.0.0.1:9/x.mp4", {})
    client = await hass_client_no_auth()
    assert (await client.get(f"/api/jutsu_tv/foreign/stream/{token}")).status == 404
    assert (await client.get("/api/jutsu_tv/foreign/poster/onepiece")).status == 404
    await proxy.close()
