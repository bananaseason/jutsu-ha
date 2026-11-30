from __future__ import annotations

import logging
from urllib.parse import parse_qs, urlparse

import pytest

from custom_components.jutsu_tv.core.models import Anime, Episode, Season
from custom_components.jutsu_tv.jutsu import catalog, progress, site
from custom_components.jutsu_tv.jutsu.client import LoginExpired, ParseError
from tests.unit.conftest import LOGIN_COOKIES, LOGIN_HASH, FakeTransport, fixture_text, logged_in_page

PAGE = "episode_oneepiece_1_anonymous.html"
PATH = "oneepiece/episode-1.html"
LOGGED_IN = logged_in_page(fixture_text(PAGE), resume_s=845)


def _ep(**kw) -> Episode:
    base = {
        "anime_slug": "oneepiece",
        "number": 1,
        "path": PATH,
        "pview_id": "685",
        "category": "3",
        "duration_s": 1500,
    }
    base.update(kw)
    return Episode(**base)


def _query(request) -> dict[str, str]:
    return {k: v[0] for k, v in parse_qs(urlparse(str(request.url)).query).items()}


def test_position_hints_reads_encoded_cookie_names() -> None:
    cookies = {
        "player%5Bcurrenttime%5D": "%5B.685%7C120.%21.686%7C30.%5D",
        "player[anime_next]": "686.3.0.0.2.99.0..700.3.0.0.1.5.0",
        "player[volume]": "0.4",
    }
    assert progress.position_hints(cookies) == {
        "685": 120,
        "686": 30,
        "700": 5,
    }  # live position beats the next-list
    assert progress.position_hints({}) == {}


def test_choose_candidate() -> None:
    eps = [_ep(number=n, path=f"oneepiece/episode-{n}.html", pview_id=str(600 + n)) for n in range(1, 5)]
    assert progress.choose_candidate(eps, {}) is eps[0]
    assert progress.choose_candidate(eps, {"602": 50}) is eps[1]
    eps[0].watched = eps[1].watched = True
    assert progress.choose_candidate(eps, {}) is eps[2]
    assert progress.choose_candidate(eps, {"602": 50}) is eps[2]  # watched beats a stale cookie position
    for ep in eps:
        ep.watched = True
    assert progress.choose_candidate(eps, {}) is eps[-1]


async def test_save_position_periodic_call(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/"] = LOGGED_IN
    fake_site.routes[site.AJAX_PREVIOUSLY_VIEWED_TIME] = "ok"
    fake_site.routes[site.AJAX_PREVIOUSLY_VIEWED] = "ok"
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    ep = _ep()
    await progress.save_position(client, ep, 5, 1500)  # ≤ 10 s: the player never sends it
    assert fake_site.requests == []
    await progress.save_position(client, ep, 60, 1500)
    assert fake_site.paths() == ["/", site.AJAX_PREVIOUSLY_VIEWED_TIME]
    assert _query(fake_site.requests[-1]) == {
        "the_login_hash": LOGIN_HASH,
        "pview_id": "685",
        "pview_category": "3",
        "pview_id_seconds": "60",
        "mark_as_viewed": "no",
        "mark_as_restart": "no",
    }
    assert ep.resume_s == 60
    await progress.save_position(client, ep, 120, 1400)
    assert fake_site.paths()[-1] == site.AJAX_PREVIOUSLY_VIEWED
    assert _query(fake_site.requests[-1])["mark_as_viewed"] == "yes"
    assert ep.duration_s == 1400


async def test_save_position_fetches_ids_when_missing(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/" + PATH] = LOGGED_IN
    fake_site.routes[site.AJAX_PREVIOUSLY_VIEWED_TIME] = "ok"
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    ep = Episode(anime_slug="oneepiece", number=1, path=PATH)
    await progress.save_position(client, ep, 30, 0)
    assert fake_site.paths() == ["/" + PATH, site.AJAX_PREVIOUSLY_VIEWED_TIME]  # no extra front-page fetch
    assert ep.pview_id == "685" and ep.category == "3"


NARUTO_PATH = "naruuto/season-3/episode-120.html"


async def test_progress_of_a_naruto_hub_episode_sends_the_ids_as_the_page_has_them(
    fake_site: FakeTransport, make_client
) -> None:
    """The /naruuto/ hub's episodes carry ``pview_id = "n942"`` / ``pview_category = "n"``; the site player puts them into
    the progress queries as they are (``custom_player.js``). Read as numbers they were None and every save raised."""
    page = fixture_text("episode_naruuto_3_120_anonymous.html")
    page = page.replace("dle_login_hash = ''", f"dle_login_hash = '{LOGIN_HASH}'")
    page = page.replace("the_login_hash = ''", f"the_login_hash = '{LOGIN_HASH}'")
    fake_site.routes["/" + NARUTO_PATH] = page
    fake_site.routes[site.AJAX_PREVIOUSLY_VIEWED_TIME] = "ok"
    fake_site.routes[site.AJAX_PREVIOUSLY_VIEWED] = "ok"
    fake_site.routes[site.AJAX_NEXT_ACTION] = "ok"
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    ep = Episode(anime_slug="naruuto", number=120, season=3, path=NARUTO_PATH)
    await progress.save_position(client, ep, 60, 0)
    query = _query(fake_site.requests[-1])
    assert (query["pview_id"], query["pview_category"], query["pview_id_seconds"]) == ("n942", "n", "60")
    await progress.mark_watched(client, ep)
    assert _query(fake_site.requests[-2])["pview_id"] == "n942" and ep.watched is True
    assert progress.position_hints({"player[currenttime]": "[.n942|300.!.685|30.]"}) == {
        "n942": 300,
        "685": 30,
    }


async def test_save_position_anonymous(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/"] = fixture_text(PAGE)
    with pytest.raises(LoginExpired):
        await progress.save_position(make_client(min_interval_s=0), _ep(), 60, 1500)


async def test_ids_parse_error(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/"] = LOGGED_IN
    fake_site.routes["/x/episode-1.html"] = (
        "<html>" + LOGGED_IN[LOGGED_IN.find("<script") : LOGGED_IN.find("</script>") + 9]
    )
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    with pytest.raises(ParseError):
        await progress.mark_watched(client, Episode(anime_slug="x", number=1, path="x/episode-1.html"))


async def test_mark_watched_end_mark(fake_site: FakeTransport, make_client, caplog) -> None:
    fake_site.routes["/"] = LOGGED_IN
    fake_site.routes[site.AJAX_PREVIOUSLY_VIEWED] = "nope"
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    ep = _ep()
    with caplog.at_level(logging.WARNING):
        await progress.mark_watched(client, ep)
    end_calls = [r for r in fake_site.requests if site.AJAX_PREVIOUSLY_VIEWED in str(r.url)]
    assert _query(end_calls[-1]) == {
        "the_login_hash": LOGIN_HASH,
        "pview_id": "685",
        "pview_category": "3",
        "mark_as_restart": "yes",
        "is_shareplay": "no",
    }
    assert ep.watched is True
    assert "progress_unexpected_reply" in caplog.text
    short = _ep(duration_s=90)
    await progress.mark_watched(client, short)
    end_calls = [r for r in fake_site.requests if site.AJAX_PREVIOUSLY_VIEWED in str(r.url)]
    assert _query(end_calls[-1])["vid_dur_mark"] == "90"
    # like the site player: no queue «Просмотрено» (next_action) after the end mark
    assert not any(site.AJAX_NEXT_ACTION in str(r.url) for r in fake_site.requests)


async def test_saves_after_the_end_mark_say_restart(fake_site: FakeTransport, make_client) -> None:
    """After the end mark the player saves with mark_as_restart=yes; "no" kept the tile in «На очереди»."""
    fake_site.routes["/"] = LOGGED_IN
    fake_site.routes[site.AJAX_PREVIOUSLY_VIEWED] = "ok"
    fake_site.routes[site.AJAX_PREVIOUSLY_VIEWED_TIME] = "ok"
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    ep = _ep()
    await progress.mark_watched(client, ep)
    assert ep.end_marked is True
    await progress.save_position(client, ep, 1425, 1429)
    assert fake_site.paths()[-1] == site.AJAX_PREVIOUSLY_VIEWED_TIME
    query = _query(fake_site.requests[-1])
    assert query["mark_as_restart"] == "yes" and query["mark_as_viewed"] == "no"
    assert query["pview_id_seconds"] == "1425"
    rewatch = _ep()  # watched on the site long ago, started again: an ordinary save, no restart
    rewatch.watched = True
    await progress.save_position(client, rewatch, 300, 1429)
    assert _query(fake_site.requests[-1])["mark_as_restart"] == "no"


async def test_next_action_post(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/"] = LOGGED_IN
    fake_site.routes[site.AJAX_NEXT_ACTION] = "ok"
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    ep = _ep()
    await progress.next_action(client, ep, "watched")
    request = fake_site.requests[-1]
    assert request.method == "POST"
    assert dict(parse_qs(request.content.decode())) == {
        "the_login_hash": [LOGIN_HASH],
        "pview_id": ["685"],
        "pview_category": ["3"],
        "an_action": ["watched"],
    }
    assert ep.watched is True
    await progress.next_action(client, _ep(), "dontshow")


@pytest.mark.parametrize(("reply", "warned"), [("okend", False), ("oknext|13698|2|5", False), ("nope", True)])
async def test_next_action_watched_replies(
    fake_site: FakeTransport, make_client, caplog, reply, warned
) -> None:
    """The site answers «Просмотрено» on the last released episode with "okend" — a success, like its own JS."""
    fake_site.routes["/"] = LOGGED_IN
    fake_site.routes[site.AJAX_NEXT_ACTION] = reply
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    ep = _ep()
    with caplog.at_level(logging.WARNING):
        await progress.next_action(client, ep, "watched")
    assert ep.watched is True
    assert ("progress_unexpected_reply" in caplog.text) is warned


async def test_resume_point_logged_in(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/oneepiece/"] = fixture_text("anime_oneepiece.html")
    fake_site.routes["/" + PATH] = LOGGED_IN
    client = make_client(LOGIN_COOKIES, min_interval_s=0)
    anime = await catalog.anime(client, "oneepiece")
    ep, position = await progress.resume_point(client, anime)
    assert ep.path == PATH and position == 845
    assert ep.pview_id == "685" and ep.category == "3" and ep.resume_s == 845
    assert fake_site.paths() == ["/oneepiece/", "/" + PATH]


async def test_resume_point_uses_cookie_position_and_watched_marks(
    fake_site: FakeTransport, make_client
) -> None:
    page_no_resume = logged_in_page(fixture_text(PAGE))
    fake_site.routes["/oneepiece/episode-2.html"] = page_no_resume
    cookies = [
        *LOGIN_COOKIES,
        {"name": "player[currenttime]", "value": "[.685|120.]", "domain": ".jut.su", "path": "/"},
    ]
    client = make_client(cookies, min_interval_s=0)
    e1 = Episode(anime_slug="oneepiece", number=1, path=PATH, watched=True)
    e2 = Episode(anime_slug="oneepiece", number=2, path="oneepiece/episode-2.html")
    anime = Anime(
        slug="oneepiece",
        title_ru="Ван Пис",
        seasons=[Season(number=None, title=None, path=None, kind="arc", episodes=[e1, e2])],
    )
    ep, position = await progress.resume_point(client, anime)
    assert ep is e2 and position == 120  # id 685 comes from the page; cookie says 120 s


async def test_resume_point_errors(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/" + PATH] = fixture_text(PAGE)
    client = make_client(min_interval_s=0)
    with pytest.raises(ParseError):
        await progress.resume_point(client, Anime(slug="oneepiece", title_ru="x"))
    anime = Anime(
        slug="oneepiece",
        title_ru="x",
        seasons=[
            Season(number=None, title=None, path=None, kind="arc", episodes=[Episode("oneepiece", 1, PATH)])
        ],
    )
    with pytest.raises(LoginExpired):
        await progress.resume_point(client, anime)
