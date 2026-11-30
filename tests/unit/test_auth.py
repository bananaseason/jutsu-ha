"""Programmatic DLE login (jutsu/auth.py) against a fake transport: form fields, verification, cookie export."""

from __future__ import annotations

import json
import logging
import stat
from urllib.parse import parse_qs

import httpx
import pytest

from custom_components.jutsu_tv.jutsu import auth, site
from custom_components.jutsu_tv.jutsu.client import AuthFailed, load_cookie_export
from tests.unit.conftest import LOGIN_HASH, FakeTransport

LOGIN, PASSWORD = "viewer@example.com", "s3cret-pass"
ANON_PAGE = "<html><script>var dle_login_hash = '';</script></html>"
USER_PAGE = f"<html><script>var dle_login_hash = '{LOGIN_HASH}';</script></html>"


def dle_site(fake_site: FakeTransport, *, set_cookies: bool = True, accept: bool = True) -> None:
    """A DataLife Engine front page: anonymous until the form post with the right credentials."""

    def front(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            ok = (
                accept
                and form.get(site.LOGIN_FIELD_NAME) == LOGIN
                and form.get(site.LOGIN_FIELD_PASSWORD) == PASSWORD
                and form.get(site.LOGIN_FIELD_SUBMIT) == "submit"
            )
            if not ok:
                return httpx.Response(200, text=ANON_PAGE + '<div class="berrors">bad</div>')
            headers = [("content-type", "text/html; charset=windows-1251")]
            if set_cookies:
                headers += [
                    ("set-cookie", f"{site.COOKIE_USER_ID}=42; Domain=.jut.su; Path=/; HttpOnly"),
                    ("set-cookie", f"{site.COOKIE_PASSWORD}=deadbeef; Domain=.jut.su; Path=/; HttpOnly"),
                ]
            return httpx.Response(200, content=USER_PAGE.encode(site.ENCODING), headers=headers)
        cookie = request.headers.get("cookie", "")
        page = USER_PAGE if (site.COOKIE_USER_ID in cookie or not set_cookies and accept) else ANON_PAGE
        return httpx.Response(
            200,
            content=page.encode(site.ENCODING),
            headers={"content-type": "text/html; charset=windows-1251"},
        )

    fake_site.routes["/"] = front


async def test_login_posts_the_dle_form_and_exports_cookies(
    make_client, fake_site: FakeTransport, caplog
) -> None:
    dle_site(fake_site)
    client = make_client(cookies=[])
    with caplog.at_level(logging.INFO):
        assert await auth.login(client, LOGIN, PASSWORD) is True
    post = next(r for r in fake_site.requests if r.method == "POST")
    form = {k: v[0] for k, v in parse_qs(post.content.decode()).items()}
    assert form == site.login_form(LOGIN, PASSWORD)
    assert form[site.LOGIN_FIELD_REMEMBER] == "0" and "x-requested-with" not in post.headers
    assert post.url.path == site.LOGIN_FORM_ACTION
    assert fake_site.paths() == ["/", "/"]  # the form post, then the verification fetch
    assert client.login_hash == LOGIN_HASH and client.has_login_cookies()
    path = client.cookies_path
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    exported = {c["name"]: c for c in json.loads(path.read_text())}
    assert exported[site.COOKIE_USER_ID]["value"] == "42"
    assert exported[site.COOKIE_USER_ID]["domain"] == ".jut.su" and exported[site.COOKIE_USER_ID]["httpOnly"]
    assert {c["name"] for c in load_cookie_export(path)} >= {site.COOKIE_USER_ID, site.COOKIE_PASSWORD}
    # the password never reaches the log, the login is masked
    assert PASSWORD not in caplog.text and LOGIN not in caplog.text and "vi***" in caplog.text


async def test_fresh_client_reads_the_export(make_client, fake_site: FakeTransport) -> None:
    dle_site(fake_site)
    client = make_client(cookies=[])
    await auth.login(client, LOGIN, PASSWORD)
    other = make_client()  # same profile dir, no cookies written by the test
    assert other.has_login_cookies()
    await other.get("/")
    assert other.login_hash == LOGIN_HASH


async def test_wrong_password_raises_and_writes_nothing(make_client, fake_site: FakeTransport) -> None:
    dle_site(fake_site)
    client = make_client(cookies=[])
    with pytest.raises(AuthFailed, match="vi\\*\\*\\*") as info:
        await auth.login(client, LOGIN, "nope")
    assert "nope" not in str(info.value)
    assert json.loads(client.cookies_path.read_text()) == [] and client.login_hash == ""  # export untouched


async def test_hash_without_login_cookies_is_a_failure(make_client, fake_site: FakeTransport) -> None:
    dle_site(fake_site, set_cookies=False)
    client = make_client(cookies=[])
    with pytest.raises(AuthFailed, match=site.COOKIE_USER_ID):
        await auth.login(client, LOGIN, PASSWORD)
    assert json.loads(client.cookies_path.read_text()) == []


async def test_empty_credentials_never_hit_the_site(make_client, fake_site: FakeTransport) -> None:
    dle_site(fake_site)
    client = make_client(cookies=[])
    with pytest.raises(AuthFailed):
        await auth.login(client, "", PASSWORD)
    with pytest.raises(AuthFailed):
        await auth.login(client, LOGIN, "")
    assert fake_site.requests == []


async def test_relogin_forgets_the_old_player_hash(make_client, fake_site: FakeTransport) -> None:
    dle_site(fake_site)
    client = make_client(cookies=[])
    client._player_hash = "stale"  # what a previous episode page left behind
    await auth.login(client, LOGIN, PASSWORD)
    assert client._player_hash is None
    assert await client.ensure_login_hash() == LOGIN_HASH


def test_mask_login() -> None:
    assert auth.mask_login("viewer") == "vi***"
    assert auth.mask_login(" a ") == "a***"
    assert auth.mask_login("") == ""


async def test_the_cookie_file_is_written_off_the_event_loop(
    make_client, fake_site: FakeTransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    dle_site(fake_site)
    seen: list[int] = []
    real = auth.write_cookie_export

    def spy(profile_dir, cookies):
        seen.append(threading.get_ident())
        return real(profile_dir, cookies)

    monkeypatch.setattr(auth, "write_cookie_export", spy)
    assert await auth.login(make_client(cookies=[]), LOGIN, PASSWORD) is True
    assert seen and seen[0] != threading.get_ident()
