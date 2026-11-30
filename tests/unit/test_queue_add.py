"""``progress.add_to_queue``: the anime page's «Добавить в раздел «На очереди»» button (site layer, ``httpx.MockTransport``)."""

from __future__ import annotations

import logging
from urllib.parse import parse_qs

import pytest

from custom_components.jutsu_tv.jutsu import progress, site
from custom_components.jutsu_tv.jutsu.client import LoginExpired, ParseError, SiteError
from tests.unit.conftest import LOGIN_COOKIES, LOGIN_HASH, FakeTransport, fixture_text, logged_in_page

QUEUE_ADD_PAGE = fixture_text(
    "anime_queue_add_logged_in.html"
)  # dle hash 1111…, the_login_hash 2222…, id 4242
SLUG = "sample-detective"
PAGE_HASH = "222222222222"
DLE_HASH = "111111111111"


def _form(request) -> dict[str, list[str]]:
    return dict(parse_qs(request.content.decode()))


def _posts(fake_site: FakeTransport) -> list:
    return [r for r in fake_site.requests if r.method == "POST"]


async def test_added(fake_site: FakeTransport, make_client, caplog) -> None:
    fake_site.routes[f"/{SLUG}/"] = QUEUE_ADD_PAGE
    fake_site.routes[site.AJAX_NEXT_ACTION] = "ok"
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    with caplog.at_level(logging.INFO):
        assert await progress.add_to_queue(client, SLUG) == "added"
    assert fake_site.paths() == [f"/{SLUG}/", site.AJAX_NEXT_ACTION]  # one GET, one POST, nothing else
    request = fake_site.requests[-1]
    assert request.method == "POST"
    assert request.headers["X-Requested-With"] == "XMLHttpRequest"
    assert _form(request) == {
        "the_login_hash": [PAGE_HASH],
        "pview_id": ["1"],
        "pview_category": ["4242"],
        "pview_season": ["0"],
        "an_action": ["add_to"],
    }
    assert request.content.decode() == (
        f"the_login_hash={PAGE_HASH}&pview_id=1&pview_category=4242&pview_season=0&an_action=add_to"
    )  # the field order of the site's script
    assert "event=queue_add slug=sample-detective category=4242" in caplog.text


async def test_the_hash_is_the_players_of_the_page_with_the_button(
    fake_site: FakeTransport, make_client
) -> None:
    """The endpoint validates ``the_login_hash``; ``dle_login_hash`` and a hash remembered from another page are wrong."""
    fake_site.routes["/"] = logged_in_page(fixture_text("anime_oneepiece.html"))
    fake_site.routes[f"/{SLUG}/"] = QUEUE_ADD_PAGE
    fake_site.routes[site.AJAX_NEXT_ACTION] = "ok"
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    assert await client.ensure_login_hash() == LOGIN_HASH  # a hash from an earlier page is remembered
    assert await progress.add_to_queue(client, SLUG) == "added"
    sent = _form(fake_site.requests[-1])["the_login_hash"]
    assert sent == [PAGE_HASH] and sent != [DLE_HASH] and sent != [LOGIN_HASH]


async def test_unavailable_when_the_page_has_no_button(fake_site: FakeTransport, make_client, caplog) -> None:
    """An anime the account has a record of (queue / watched) shows no button: nothing is POSTed."""
    page = logged_in_page(fixture_text("anime_oneepiece.html"))
    assert site.RE_QUEUE_ADD_BUTTON.search(page) is None
    fake_site.routes["/oneepiece/"] = page
    fake_site.routes[site.AJAX_NEXT_ACTION] = "ok"
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    with caplog.at_level(logging.INFO):
        assert await progress.add_to_queue(client, "oneepiece") == "unavailable"
    assert fake_site.paths() == ["/oneepiece/"]
    assert _posts(fake_site) == []
    assert "event=queue_add_unavailable slug=oneepiece" in caplog.text


async def test_anonymous_raises_login_expired(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/oneepiece/"] = fixture_text("anime_oneepiece.html")  # dle_login_hash = ''
    fake_site.routes[site.AJAX_NEXT_ACTION] = "ok"
    with pytest.raises(LoginExpired):
        await progress.add_to_queue(make_client(min_interval_s=0), "oneepiece")
    assert _posts(fake_site) == []


async def test_anonymous_page_with_the_button_markup_still_raises(
    fake_site: FakeTransport, make_client
) -> None:
    page = QUEUE_ADD_PAGE.replace(f"dle_login_hash = '{DLE_HASH}'", "dle_login_hash = ''")
    fake_site.routes[f"/{SLUG}/"] = page
    fake_site.routes[site.AJAX_NEXT_ACTION] = "ok"
    with pytest.raises(LoginExpired):
        await progress.add_to_queue(make_client(min_interval_s=0), SLUG)
    assert _posts(fake_site) == []


@pytest.mark.parametrize("reply", ["Error", "", "okend", "ok|extra", "<html>login</html>", "Не найдено"])
async def test_a_reply_other_than_ok_is_a_site_error(
    fake_site: FakeTransport, make_client, caplog, reply: str
) -> None:
    fake_site.routes[f"/{SLUG}/"] = QUEUE_ADD_PAGE
    fake_site.routes[site.AJAX_NEXT_ACTION] = reply
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    with caplog.at_level(logging.WARNING), pytest.raises(SiteError) as raised:
        await progress.add_to_queue(client, SLUG)
    assert not isinstance(raised.value, ParseError)
    assert SLUG in str(raised.value) and "На очереди" in str(raised.value)
    assert "event=queue_add_refused slug=sample-detective category=4242 season=0" in caplog.text
    assert len(_posts(fake_site)) == 1  # no retry


async def test_a_long_refusal_is_cut(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes[f"/{SLUG}/"] = QUEUE_ADD_PAGE
    fake_site.routes[site.AJAX_NEXT_ACTION] = "x" * 5000
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    with pytest.raises(SiteError) as raised:
        await progress.add_to_queue(client, SLUG)
    assert len(str(raised.value)) < 200


async def test_a_server_failure_is_a_site_error(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes[f"/{SLUG}/"] = QUEUE_ADD_PAGE
    fake_site.routes[site.AJAX_NEXT_ACTION] = (403, "forbidden")
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    with pytest.raises(SiteError):
        await progress.add_to_queue(client, SLUG)


async def test_the_naruto_hub_category_n_uses_pview_id_n1(fake_site: FakeTransport, make_client) -> None:
    """The site's script: ``if (pall_category == "n") the_id = "n1"`` (``pall_category`` is a string there)."""
    page = QUEUE_ADD_PAGE.replace("var pall_category = 4242;", 'var pall_category = "n";')
    assert page != QUEUE_ADD_PAGE
    fake_site.routes["/naruuto/"] = page
    fake_site.routes[site.AJAX_NEXT_ACTION] = "ok"
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    assert await progress.add_to_queue(client, "naruuto") == "added"
    assert _form(fake_site.requests[-1]) == {
        "the_login_hash": [PAGE_HASH],
        "pview_id": ["n1"],
        "pview_category": ["n"],
        "pview_season": ["0"],
        "an_action": ["add_to"],
    }


@pytest.mark.parametrize(
    "definition",
    ["var pall_season = 2;", 'var pall_season = "2";', "pall_season=2;", "var pall_season = '2'"],
)
async def test_pall_season_is_honoured_when_the_page_defines_it(
    fake_site: FakeTransport, make_client, definition: str
) -> None:
    page = QUEUE_ADD_PAGE.replace("var pall_category = 4242;", f"var pall_category = 4242; {definition}")
    assert page != QUEUE_ADD_PAGE
    fake_site.routes[f"/{SLUG}/"] = page
    fake_site.routes[site.AJAX_NEXT_ACTION] = "ok"
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    assert await progress.add_to_queue(client, SLUG) == "added"
    form = _form(fake_site.requests[-1])
    assert form["pview_season"] == ["2"] and form["pview_category"] == ["4242"] and form["pview_id"] == ["1"]


async def test_the_season_is_zero_without_pall_season(fake_site: FakeTransport, make_client) -> None:
    assert "pall_season" not in QUEUE_ADD_PAGE
    fake_site.routes[f"/{SLUG}/"] = QUEUE_ADD_PAGE
    fake_site.routes[site.AJAX_NEXT_ACTION] = "ok"
    await progress.add_to_queue(make_client(LOGIN_COOKIES, min_interval_s=0), SLUG)
    assert _form(fake_site.requests[-1])["pview_season"] == ["0"]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("var pall_category = 4242;", ""),  # the button without the script that names the anime
        (f"var the_login_hash = '{PAGE_HASH}';", ""),  # the button without the hash the endpoint validates
    ],
)
async def test_a_button_page_without_the_ids_is_a_parse_error(
    fake_site: FakeTransport, make_client, old: str, new: str
) -> None:
    page = QUEUE_ADD_PAGE.replace(old, new)
    assert page != QUEUE_ADD_PAGE
    fake_site.routes[f"/{SLUG}/"] = page
    fake_site.routes[site.AJAX_NEXT_ACTION] = "ok"
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    with pytest.raises(ParseError):
        await progress.add_to_queue(client, SLUG)
    assert _posts(fake_site) == []  # nothing is guessed: no POST with a missing id


async def test_unknown_slug_is_not_found(fake_site: FakeTransport, make_client) -> None:
    from custom_components.jutsu_tv.jutsu.client import NotFound

    with pytest.raises(NotFound):
        await progress.add_to_queue(make_client(LOGIN_COOKIES, min_interval_s=0), "no-such-anime")
