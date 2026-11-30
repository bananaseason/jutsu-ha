from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from custom_components.jutsu_tv.jutsu import site
from custom_components.jutsu_tv.jutsu.client import (
    JutsuClient,
    LoginExpired,
    NotFound,
    SiteError,
    decode_body,
    load_cookie_export,
)
from tests.unit.conftest import (
    LOGIN_COOKIES,
    USER_AGENT,
    FakeTransport,
    StepClock,
    fixture_bytes,
    fixture_text,
)

CP1251_PAGE = "<html><body>Привет</body><script>var dle_login_hash = 'abc';</script></html>"


async def test_get_decodes_windows_1251_and_sends_browser_headers(
    fake_site: FakeTransport, make_client
) -> None:
    fake_site.routes["/oneepiece/"] = fixture_bytes("anime_oneepiece.html")
    client = make_client()
    body = await client.get("oneepiece/")  # leading slash optional
    assert "Смотреть Ван Пис все серии" in body
    request = fake_site.requests[0]
    assert request.headers["User-Agent"] == USER_AGENT
    assert request.headers["Referer"] == "https://jut.su/"
    assert "X-Requested-With" not in request.headers
    assert client.login_hash == ""  # the page carried an empty hash → anonymous


async def test_decode_without_charset_header(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/p"] = lambda _r: httpx.Response(200, content=CP1251_PAGE.encode("cp1251"))
    client = make_client()
    assert "Привет" in await client.get("/p")
    assert client.login_hash == "abc"


def test_decode_body_unknown_charset_falls_back() -> None:
    response = httpx.Response(
        200, content="Привет".encode("cp1251"), headers={"content-type": "text/html; charset=nope"}
    )
    assert decode_body(response) == "Привет"


async def test_rate_limit(fake_site: FakeTransport, make_client, step_clock: StepClock) -> None:
    fake_site.routes["/a"] = "a"
    fake_site.routes["/b"] = "b"
    client = make_client(min_interval_s=1.5)
    await client.get("/a")
    assert step_clock.sleeps == []
    step_clock.now += 0.4
    await client.get("/b")
    assert step_clock.sleeps == [pytest.approx(1.1)]
    step_clock.now += 5
    await client.get("/a")
    assert len(step_clock.sleeps) == 1


async def test_retries_then_success(fake_site: FakeTransport, make_client, step_clock: StepClock) -> None:
    calls = {"n": 0}

    def flaky(_request: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] < 3:
            return httpx.Response(503, content=b"down")
        return httpx.Response(200, content="ok".encode("cp1251"))

    fake_site.routes["/x"] = flaky
    client = make_client(min_interval_s=0, backoff_s=0.5)
    assert await client.get("/x") == "ok"
    assert calls["n"] == 3
    assert step_clock.sleeps == [0.5, 1.0]


async def test_site_error_after_retries(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/x"] = (502, "bad gateway")
    client = make_client(min_interval_s=0, retries=2)
    with pytest.raises(SiteError, match="2 attempts"):
        await client.get("/x")
    assert len(fake_site.requests) == 2


async def test_network_error_is_retried(fake_site: FakeTransport, make_client) -> None:
    def boom(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route")

    fake_site.routes["/x"] = boom
    client = make_client(min_interval_s=0, retries=2)
    with pytest.raises(SiteError):
        await client.get("/x")
    assert len(fake_site.requests) == 2


async def test_cloudflare_challenge(fake_site: FakeTransport, make_client) -> None:
    challenge = "<html><head><title>Just a moment...</title></head></html>"
    fake_site.routes["/cf200"] = challenge
    fake_site.routes["/cf403"] = (403, challenge)
    client = make_client(min_interval_s=0, retries=1)
    with pytest.raises(SiteError, match="Cloudflare"):
        await client.get("/cf200")
    with pytest.raises(SiteError, match="403"):
        await client.get("/cf403")


async def test_not_found_and_other_4xx(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/forbidden"] = (403, "plain forbidden")
    client = make_client(min_interval_s=0)
    with pytest.raises(NotFound):
        await client.get("/missing")
    with pytest.raises(SiteError, match="403"):
        await client.get("/forbidden")
    assert len(fake_site.requests) == 2  # no retries for hard 4xx


async def test_require_login(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/anon"] = fixture_text("episode_oneepiece_1_anonymous.html")
    fake_site.routes["/in"] = CP1251_PAGE
    fake_site.routes["/ajax"] = "ok"
    client = make_client()
    with pytest.raises(LoginExpired):
        await client.get("/anon", require_login=True)
    with pytest.raises(LoginExpired):
        await client.ensure_login_hash()
    assert await client.get("/in", require_login=True)
    assert await client.ensure_login_hash() == "abc"
    assert (
        await client.post("/ajax", {"a": "b"}, require_login=True) == "ok"
    )  # hash is remembered across ajax


async def test_ensure_login_hash_fetches_front_page(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/"] = CP1251_PAGE
    client = make_client()
    assert client.login_hash is None
    assert await client.ensure_login_hash() == "abc"
    assert fake_site.paths() == ["/"]


def test_cookies_from_export(tmp_path: Path, fake_site: FakeTransport) -> None:
    profile = tmp_path / "profile"
    profile.mkdir()
    export = [
        *LOGIN_COOKIES,
        {"name": "player[volume]", "value": "0.5", "domain": "jut.su", "path": "/"},
        {"name": "foreign", "value": "x", "domain": ".example.com", "path": "/"},
        {"name": "nodomain", "value": "y"},
        {"value": "no name"},
        "junk",
    ]
    (profile / "cookies.json").write_text(json.dumps(export), "utf-8")
    client = JutsuClient(profile, user_agent=USER_AGENT, transport=fake_site.transport())
    jar = client.cookies()
    assert jar == {"dle_user_id": "u42", "dle_password": "hash", "player[volume]": "0.5", "nodomain": "y"}
    assert client.has_login_cookies()
    assert client.cookies_path == profile / "cookies.json"
    (profile / "cookies.json").write_text("[]", "utf-8")
    assert client.reload_cookies() == 0
    assert client.cookies() == {} and not client.has_login_cookies()


async def test_cookies_are_sent(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/x"] = "x"
    client = make_client(LOGIN_COOKIES)
    await client.get("/x")
    assert "dle_user_id=u42" in fake_site.requests[0].headers["Cookie"]


def test_load_cookie_export_edge_cases(tmp_path: Path) -> None:
    assert load_cookie_export(tmp_path / "missing.json") == []
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", "utf-8")
    assert load_cookie_export(bad) == []
    bad.write_text('{"name": "a", "value": "b"}', "utf-8")  # not a list
    assert load_cookie_export(bad) == []


async def test_context_manager(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/x"] = "x"
    async with make_client() as client:
        assert await client.get("/x") == "x"


def test_site_constants_used_by_client() -> None:
    assert site.COOKIE_DOMAIN == ".jut.su"
