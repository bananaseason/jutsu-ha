from __future__ import annotations

import base64

import pytest

from custom_components.jutsu_tv.core.models import Episode, Source
from custom_components.jutsu_tv.jutsu import episode as ep_mod
from custom_components.jutsu_tv.jutsu.client import GatedError, LoginExpired, ParseError
from tests.unit.conftest import LOGIN_COOKIES, REAL_MP4, FakeTransport, fixture_text, logged_in_page

PAGE = "episode_oneepiece_1_anonymous.html"
PATH = "oneepiece/episode-1.html"


def test_parse_episode_page() -> None:
    ep = ep_mod.parse_episode_page(fixture_text(PAGE), "/" + PATH)
    assert ep.anime_slug == "oneepiece"
    assert ep.number == 1 and ep.season is None and ep.kind == "episode"
    assert ep.path == PATH
    assert ep.pview_id == "685"
    assert ep.category == "3"
    assert ep.title == "Я - Луффи! Я стану Королём Пиратов!"
    assert ep.label == "Ван Пис 1 серия"
    assert ep.duration_s == 1500  # this_video_duration beats the coarse <meta duration=T25M>
    assert ep.next_path == "oneepiece/episode-2.html"
    assert ep.resume_s is None
    # the player's timecodes ride in the same blob (the public fixture carries them too)
    assert (ep.intro_start_s, ep.intro_end_s, ep.outro_start_s) == (0, 125, 1387)


def test_parse_episode_page_logged_in_resume() -> None:
    ep = ep_mod.parse_episode_page(logged_in_page(fixture_text(PAGE), resume_s=845), PATH)
    assert ep.resume_s == 845


def test_parse_naruto_hub_episode_page() -> None:
    """A /naruuto/ episode: letter-prefixed player ids, «<h1 class="video_h">Смотреть …», an absolute next link."""
    ep = ep_mod.parse_episode_page(
        fixture_text("episode_naruuto_3_120_anonymous.html"), "naruuto/season-3/episode-120.html"
    )
    assert (ep.anime_slug, ep.season, ep.number, ep.pview_id, ep.category) == ("naruuto", 3, 120, "n942", "n")
    assert ep.label == "Боруто: 120 серия" and ep.duration_s == 1434
    assert (ep.intro_start_s, ep.intro_end_s, ep.outro_start_s) == (0, 94, 1314)
    assert ep.next_path == "naruuto/season-3/episode-121.html"


def test_parse_episode_page_falls_back_to_meta_duration_and_blob_globals() -> None:
    html = fixture_text(PAGE).replace(
        "eval( Base64", "eval( Nope"
    )  # blob gone → category/duration from elsewhere
    ep = ep_mod.parse_episode_page(html, PATH)
    assert ep.category is None and ep.duration_s == 1500 or ep.duration_s == 25 * 60
    # unrecognisable path: slug / number / season come from the blob globals
    ep2 = ep_mod.parse_episode_page(fixture_text(PAGE), "weird/url")
    assert (ep2.anime_slug, ep2.number, ep2.season, ep2.pview_id) == ("onepiece", 1, None, "685")
    with pytest.raises(ParseError):
        ep_mod.parse_episode_page("<html>no globals</html>", "weird/url")


def test_parse_episode_page_season_from_path() -> None:
    ep = ep_mod.parse_episode_page("<html></html>", "shingekii-no-kyojin/season-2/episode-3.html")
    assert (ep.anime_slug, ep.season, ep.number, ep.pview_id, ep.duration_s) == (
        "shingekii-no-kyojin",
        2,
        3,
        None,
        None,
    )
    film = ep_mod.parse_episode_page("<html></html>", "oneepiece/film-4.html")
    assert film.kind == "film" and film.is_film


def blob_page(script: str) -> str:
    """A page whose ``eval(Base64.decode("..."))`` blob decodes to ``script`` (plus the ``pview_`` globals)."""
    text = 'pview_anime = "bleach"; pview_category = "7"; ' + script
    return f'<script>eval(Base64.decode("{base64.b64encode(text.encode()).decode()}"));</script>'


@pytest.mark.parametrize(
    ("script", "expected"),
    [
        # the opening right at the start
        (
            'video_intro_start = 0; video_intro_end = 102; video_music_intro = "x"; video_outro_start = 1308; '
            + "this_video_duration = 1384;",
            (0, 102, 1308),
        ),
        # One Piece 1000: a cold open, then the opening
        (
            "video_intro_start = 44; video_intro_end = 125; video_outro_start = 1395; this_video_duration = 1430;",
            (44, 125, 1395),
        ),
        ("this_video_duration = 1384;", (None, None, None)),  # the page carries no timecodes
        ("video_intro_start = 0; video_intro_end = 102; this_video_duration = 1384;", (0, 102, None)),
        ("video_outro_start = 1308; this_video_duration = 1384;", (None, None, 1308)),  # an ending only
        # quoted numbers are read, garbage is not
        ('video_intro_start = "5"; video_intro_end = "90"; video_outro_start = "1300";', (5, 90, 1300)),
        ('video_intro_start = "x"; video_intro_end = ""; video_outro_start = null;', (None, None, None)),
        # meaningless: the opening ends before / when it starts, past the end of the video, an end before it
        ("video_intro_start = 90; video_intro_end = 90; video_outro_start = 1300;", (None, None, 1300)),
        ("video_intro_start = 90; video_intro_end = 60; video_outro_start = 1300;", (None, None, 1300)),
        ("video_intro_start = 0; video_intro_end = 1500; this_video_duration = 1384;", (None, None, None)),
        ("video_intro_start = 0; video_intro_end = 0; video_outro_start = 0;", (None, None, None)),
        ("video_intro_start = 0; video_intro_end = 102; video_outro_start = 100;", (0, 102, None)),
        ("video_intro_start = 0; video_intro_end = 102; video_outro_start = 102;", (0, 102, None)),
        (
            "video_intro_start = 0; video_intro_end = 102; video_outro_start = 1384; this_video_duration = 1384;",
            (0, 102, None),
        ),
        # without a duration the ending is only checked against the opening
        ("video_intro_start = 0; video_intro_end = 102; video_outro_start = 1384;", (0, 102, 1384)),
    ],
)
def test_parse_timecodes(script: str, expected: tuple[int | None, int | None, int | None]) -> None:
    ep = ep_mod.parse_episode_page(blob_page(script), "bleach/episode-1.html")
    assert (ep.intro_start_s, ep.intro_end_s, ep.outro_start_s) == expected


def test_timecodes_reach_an_episode_from_the_anime_list() -> None:
    """``sources()`` merges the page's facts into the catalogue's Episode: the timecodes included."""
    listed = Episode(anime_slug="oneepiece", number=1, path=PATH)
    ep_mod._merge(listed, ep_mod.parse_episode_page(fixture_text(PAGE), PATH))
    assert (listed.intro_start_s, listed.intro_end_s, listed.outro_start_s) == (0, 125, 1387)
    ep_mod._merge(
        listed, Episode(anime_slug="oneepiece", number=1, path=PATH)
    )  # a page without them keeps them
    assert (listed.intro_start_s, listed.intro_end_s, listed.outro_start_s) == (0, 125, 1387)


def test_parse_sources_placeholders_and_real() -> None:
    anon = ep_mod.parse_sources(fixture_text(PAGE))
    assert [s.quality for s in anon] == [1080, 720, 480, 360]
    assert all("pixel.png" in s.url for s in anon)
    real = ep_mod.parse_sources(logged_in_page(fixture_text(PAGE)))
    assert real[0] == Source(quality=1080, url=REAL_MP4.format(q=1080), lang="ru")
    assert ep_mod.is_gated(fixture_text(PAGE)) is True
    assert ep_mod.is_gated(logged_in_page(fixture_text(PAGE))) is False
    assert ep_mod.is_gated("<html>no player</html>") is False


def test_parse_sources_wap_fallback_and_junk() -> None:
    html = '<span data-player-720="https://x/720.mp4" data-player-480="https://x/480.mp4"></span>'
    assert [s.quality for s in ep_mod.parse_sources(html)] == [720, 480]
    assert ep_mod.parse_sources('<source src="https://x/a.mp4" label="auto">') == []
    assert ep_mod.parse_sources('<source type="video/mp4" res="720">') == []
    assert ep_mod.parse_sources('<source src="https://x/a.mp4" label="720p">')[0].quality == 720


def test_sources_from_page_errors() -> None:
    with pytest.raises(LoginExpired):
        ep_mod.sources_from_page(fixture_text(PAGE), PATH)
    with pytest.raises(GatedError):
        ep_mod.sources_from_page(logged_in_page(fixture_text(PAGE), real_sources=False), PATH)
    with pytest.raises(ParseError):
        ep_mod.sources_from_page("<html>no player</html>", PATH)


async def test_episode_and_sources_over_http(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/" + PATH] = logged_in_page(fixture_text(PAGE), resume_s=12)
    client = make_client(LOGIN_COOKIES)
    ep = await ep_mod.episode(client, PATH)
    assert ep.pview_id == "685" and ep.resume_s == 12
    listed = Episode(anime_slug="oneepiece", number=1, path=PATH, label="")
    found = await ep_mod.sources(client, listed)
    assert [s.quality for s in found] == [1080, 720, 480, 360]
    assert listed.pview_id == "685" and listed.category == "3" and listed.label == "Ван Пис 1 серия"
    assert listed.duration_s == 1500 and listed.next_path == "oneepiece/episode-2.html"
    assert (listed.intro_start_s, listed.intro_end_s, listed.outro_start_s) == (0, 125, 1387)
    assert client.login_hash and client.login_hash != ""


async def test_sources_anonymous_raises_login_expired(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/" + PATH] = fixture_text(PAGE)
    client = make_client()
    with pytest.raises(LoginExpired):
        await ep_mod.sources(client, Episode(anime_slug="oneepiece", number=1, path=PATH))
    assert client.login_hash == ""


async def test_sources_gated_when_logged_in(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/" + PATH] = logged_in_page(fixture_text(PAGE), real_sources=False)
    with pytest.raises(GatedError):
        await ep_mod.sources(make_client(LOGIN_COOKIES), Episode(anime_slug="oneepiece", number=1, path=PATH))
