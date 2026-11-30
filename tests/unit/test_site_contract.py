"""Every regex in jutsu/site.py must match its fixture — the alarm when jut.su changes."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from custom_components.jutsu_tv.jutsu import catalog, site
from tests.unit.conftest import LOGIN_HASH, fixture_text, logged_in_page

EPISODE = "episode_oneepiece_1_anonymous.html"
ANIME = "anime_oneepiece.html"
AOT = "anime_shingekii-no-kyojin.html"
CATALOG = "catalog_page1.html"
SEARCH = "search_ajax_van_pis.html"
HOME = "home_logged_in.html"
BROWSE = "catalog_browse_action_comedy_2024_2025.html"
HUB = "anime_naruuto.html"
HUB_SEASON = "anime_naruuto_season-3.html"
HUB_FILMS = "anime_naruuto_film.html"
QUEUE_ADD = "anime_queue_add_logged_in.html"
LOGGED_IN = "<logged-in episode (synthesised from the anonymous fixture)>"
CLOUDFLARE = "<cloudflare challenge page>"

SYNTHETIC = {
    LOGGED_IN: lambda: logged_in_page(fixture_text(EPISODE), resume_s=845),
    CLOUDFLARE: lambda: (
        "<html><head><title>Just a moment...</title></head><body>cf-browser-verification</body></html>"
    ),
}

# RE name → (fixture, expected group(1) of the first match, or None for "just matches")
CONTRACT: dict[str, tuple[str, str | None]] = {
    "RE_LOGIN_HASH": (EPISODE, ""),
    "RE_PLAYER_HASH": (LOGGED_IN, LOGIN_HASH),
    "RE_PVIEW_ID": (EPISODE, "685"),
    "RE_PVIEW_BLOB": (EPISODE, None),
    "RE_PVIEW_CATEGORY": ("<blob>", "3"),
    "RE_PVIEW_SEASON": ("<blob>", "0"),
    "RE_PVIEW_EPISODE": ("<blob>", "1"),
    "RE_PVIEW_ANIME": ("<blob>", "onepiece"),
    "RE_VIDEO_DURATION": ("<blob>", "1500"),
    "RE_VIDEO_INTRO_START": ("<blob>", "0"),
    "RE_VIDEO_INTRO_END": ("<blob>", "125"),
    "RE_VIDEO_OUTRO_START": ("<blob>", "1387"),
    "RE_EPISODE_LOGGED_START": (LOGGED_IN, "845"),
    "RE_SOURCE_TAG": (EPISODE, None),
    "RE_ATTR": (EPISODE, None),
    "RE_WAP_PLAYER": (EPISODE, "1080"),
    "RE_EPISODE_H1": (EPISODE, "Ван Пис 1 серия"),
    "RE_EPISODE_TITLE": (EPISODE, "Я - Луффи! Я стану Королём Пиратов!"),
    "RE_META_DURATION": (EPISODE, "T25M"),
    "RE_ISO_DURATION": ("<literal:T25M>", None),
    "RE_NEXT_EPISODE": (EPISODE, "oneepiece/episode-2.html"),
    "RE_EPISODE_POSTER": (EPISODE, "https://gen.jut.su/uploads/preview/3/0/0/1_1536907292.jpg"),
    "RE_EPISODE_ANIME_LINK": (EPISODE, "oneepiece"),
    "RE_CANONICAL": (EPISODE, "https://jut.su/oneepiece/episode-1.html"),
    "RE_PAGE_TITLE": (EPISODE, "Смотреть Ван Пис 1 серия на Jut.su"),
    "RE_ANIME_NAME": (ANIME, "Ван Пис"),
    "RE_ANIME_ALT_NAME": (ANIME, "One Piece"),
    "RE_ANIME_ORIGINAL": (ANIME, "One Piece"),
    "RE_ANIME_POSTER": (ANIME, "https://gen.jut.su/uploads/animethumbs/anime_onepiece.jpg"),
    "RE_ANIME_H1": (AOT, "Атака титанов"),
    "RE_ANIME_ONGOING": (ANIME, None),
    "RE_ANIME_NOT_FOUND": ('<literal:<div class="clear berrors">>', None),
    "RE_ANIME_FACTS": (ANIME, None),
    "RE_ANIME_GENRES_LINE": (ANIME, None),
    "RE_ANIME_THEMES_LINE": (AOT, None),
    "RE_ANIME_YEARS_LINE": (AOT, None),
    "RE_ANIME_FACT_LINK": (ANIME, "adventure"),
    "RE_ANIME_AGE": (ANIME, "16"),
    "RE_ANIME_DESCRIPTION": (ANIME, None),
    "RE_DESCRIPTION_NOISE": (ANIME, None),
    "RE_ANIME_SITE_RATING": (ANIME, "8.7"),
    "RE_ANIME_SITE_VOTES": (AOT, "144922"),
    "RE_LIST_TOKEN": (AOT, "shingekii-no-kyojin/season-1"),
    "RE_HUB_H1": (HUB, "Наруто"),
    "RE_HUB_SECTION": (HUB, "naruuto/season-1"),
    "RE_SECTION_H1": (HUB_SEASON, "Боруто. Третий сезон Наруто"),
    "RE_SECTION_FILM": (HUB_FILMS, "naruuto/film-1.html"),
    "RE_SEASON_HEADING_NUMBER": ("<literal:2 сезон>", "2"),
    "RE_EPISODE_PATH": ("<literal:shingekii-no-kyojin/season-2/episode-3.html>", None),
    "RE_SEASON_PATH": ("<literal:shingekii-no-kyojin/season-2/>", None),
    "RE_QUEUE_ADD_BUTTON": (QUEUE_ADD, None),
    "RE_PALL_CATEGORY": (QUEUE_ADD, "4242"),
    "RE_PALL_SEASON": (
        "<literal:var pall_season = 2;>",
        "2",
    ),  # never seen on a page: pinned to the site's script
    "RE_CATALOG_ITEM": (CATALOG, None),  # group order is pinned in test_catalog_item_groups
    "RE_ITEM_NAME": (CATALOG, "Атака титанов"),
    "RE_ITEM_LINES": (CATALOG, None),
    "RE_ITEM_IMAGE": (CATALOG, "https://gen.jut.su/uploads/animethumbs/anime_shingeki-no-kyojin.jpg"),
    "RE_ITEM_TOOLTIP_TITLES": (CATALOG, "Атака титанов"),
    "RE_ITEM_ONGOING": (SEARCH, None),
    "RE_COUNT_SEASONS": ("<literal:4 сезона>", "4"),
    "RE_COUNT_EPISODES": ("<literal:89 серий>", "89"),
    "RE_COUNT_FILMS": ("<literal:2 фильма>", "2"),
    "RE_CATALOG_NEXT_PAGE": (CATALOG, "2"),
    "RE_ITEM_YEAR": (BROWSE, "2025"),
    "RE_FILTER_OPTION": (CATALOG, "anime_choose_ganre"),
    "RE_HOME_QUEUE_BLOCK": (HOME, None),
    "RE_HOME_QUEUE_HREF": (HOME, "sample-quest/season-3/episode-4.html"),
    "RE_HOME_QUEUE_IMAGE": (HOME, "https://gen.jut.su/uploads/animethumbs/anime_sample-quest.jpg"),
    "RE_HOME_QUEUE_TITLE": (HOME, "Пример: Поход героев"),
    "RE_HOME_QUEUE_EPISODE": (HOME, "4 серия (3 сезон)"),
    "RE_HOME_QUEUE_PROGRESS": (HOME, "0"),
    "RE_HOME_QUEUE_IDS": (HOME, "9001"),
    "RE_HOME_QUEUE_WATCHED": (HOME, None),
    "RE_HOME_REC_ITEM": (HOME, "sample-isekai"),
    "RE_HOME_NEW_ITEM": (HOME, "Пример: Новое поколение"),
    "RE_CLOUDFLARE": (CLOUDFLARE, None),
    "RE_LOGIN_FORM": (EPISODE, "login_name"),
}


def _subject(name: str) -> str:
    if name == "<blob>":
        return site.decode_pview_blob(fixture_text(EPISODE))
    if name.startswith("<literal:"):
        return name[len("<literal:") : -1]
    if name in SYNTHETIC:
        return SYNTHETIC[name]()
    return fixture_text(name)


def test_every_regex_is_in_the_contract() -> None:
    patterns = {n for n, v in vars(site).items() if n.startswith("RE_") and isinstance(v, re.Pattern)}
    assert patterns == set(CONTRACT), "add new RE_* patterns to CONTRACT (and remove dead ones)"


@pytest.mark.parametrize("name", sorted(CONTRACT))
def test_regex_matches_fixture(name: str) -> None:
    fixture, expected = CONTRACT[name]
    pattern: re.Pattern[str] = getattr(site, name)
    m = pattern.search(_subject(fixture))
    assert m, f"{name} no longer matches {fixture}"
    if expected is not None:
        groups = [g for g in m.groups() if g is not None]
        assert (groups[0] if groups else m.group(0)) == expected


def test_episode_page_markers() -> None:
    page = fixture_text(EPISODE)
    assert site.GATED_MARK in page
    assert site.PLACEHOLDER_SOURCE_MARK in page
    assert site.is_placeholder_source("https://gen.jut.su/templates/school/images/pixel.png?720")
    assert not site.is_placeholder_source("https://cdn.example/v.mp4")
    assert "var dle_login_hash = '" + LOGIN_HASH in logged_in_page(page)


def test_anime_page_markers() -> None:
    page = fixture_text(ANIME)
    assert site.EPISODE_LIST_START in page
    assert site.EPISODE_LIST_END in page


def test_decode_pview_blob() -> None:
    script = site.decode_pview_blob(fixture_text(EPISODE))
    assert 'pview_category = "3"' in script
    assert "this_video_duration = 1500" in script
    assert site.decode_pview_blob('eval( Base64.decode( "!!!notbase64" ) )') == ""
    assert site.decode_pview_blob('eval( Base64.decode( "aGVsbG8=" ) )') == ""  # "hello": no pview globals
    assert site.decode_pview_blob('eval( Base64.decode( "aGVsbG8" ) )') == ""  # bad padding


@pytest.mark.parametrize(
    ("value", "seconds"),
    [("T25M", 1500), ("PT1H2M3S", 3723), ("T45S", 45), ("", None), ("garbage", None), ("PT", None)],
)
def test_parse_iso_duration(value: str, seconds: int | None) -> None:
    assert site.parse_iso_duration(value) == seconds


def test_url_builders() -> None:
    assert site.anime_path("oneepiece") == "/oneepiece/"
    assert site.anime_url("oneepiece") == "https://jut.su/oneepiece/"
    assert site.season_path("aot", 2) == "aot/season-2/"
    assert site.episode_path("oneepiece", 1) == "oneepiece/episode-1.html"
    assert site.episode_path("aot", 3, season=2) == "aot/season-2/episode-3.html"
    assert site.episode_path("oneepiece", 4, kind="film") == "oneepiece/film-4.html"
    assert site.episode_url("/oneepiece/episode-1.html") == "https://jut.su/oneepiece/episode-1.html"
    assert site.catalog_path() == "/anime/"
    assert site.catalog_path(3) == "/anime/page-3/"
    assert site.poster_url("x") == "https://gen.jut.su/uploads/animethumbs/anime_x.jpg"
    assert site.search_form("ван пис", 2) == {
        "ajax_load": "yes",
        "start_from_page": "2",
        "show_search": "ван пис",
        "anime_of_user": "",
    }


def test_progress_params_match_the_player() -> None:
    assert site.previously_viewed_time_params("h", "685", "3", 120, mark_as_viewed=False) == {
        "the_login_hash": "h",
        "pview_id": "685",
        "pview_category": "3",
        "pview_id_seconds": "120",
        "mark_as_viewed": "no",
        "mark_as_restart": "no",
    }
    assert (
        site.previously_viewed_time_params("h", "685", "3", 120, mark_as_viewed=True, ending=True)[
            "mark_as_restart"
        ]
        == "yes"
    )
    end = site.previously_viewed_end_params("h", "685", "3", duration_s=1500)
    assert end == {
        "the_login_hash": "h",
        "pview_id": "685",
        "pview_category": "3",
        "mark_as_restart": "yes",
        "is_shareplay": "no",
    }
    assert (
        site.previously_viewed_end_params("h", "685", "3", duration_s=90, shareplay=True)["vid_dur_mark"]
        == "90"
    )
    assert site.previously_viewed_end_params("h", "685", "3", duration_s=90)["is_shareplay"] == "no"
    assert site.next_action_form("h", "685", "3", "watched") == {
        "the_login_hash": "h",
        "pview_id": "685",
        "pview_category": "3",
        "an_action": "watched",
    }


def test_queue_add_button_and_form() -> None:
    """«Добавить в раздел «На очереди»»: the button and ``pall_category`` of a logged-in anime page, and the site
    script's POST (``custom.js`` ``add_to_the_next_anime``)."""
    page = fixture_text(QUEUE_ADD)
    assert len(site.RE_QUEUE_ADD_BUTTON.findall(page)) == 1
    # the player hash the endpoint validates is the page's ``the_login_hash``, not ``dle_login_hash``
    assert site.RE_PLAYER_HASH.search(page).group(1) == "2" * 12
    assert site.RE_LOGIN_HASH.search(page).group(1) == "1" * 12
    assert site.RE_PALL_SEASON.search(page) is None  # never seen live: the season is 0
    # the anonymous pages have no button (it is rendered for the logged-in account without a record of the anime)
    for name in (ANIME, AOT, HUB, HUB_SEASON, HUB_FILMS, EPISODE):
        assert site.RE_QUEUE_ADD_BUTTON.search(fixture_text(name)) is None, name
        assert site.RE_PALL_CATEGORY.search(fixture_text(name)) is None, name
    # the id of the /naruuto/ hub is a string; the number is not quoted on the other pages
    assert site.RE_PALL_CATEGORY.search('var pall_category = "n";').group(1) == "n"
    assert site.RE_PALL_CATEGORY.search("var pall_category = 1299;").group(1) == "1299"
    assert site.RE_PALL_SEASON.search('var pall_season = "3";').group(1) == "3"
    # the button's twin ``add_to_anime_next_category_right`` is not the button
    assert site.RE_QUEUE_ADD_BUTTON.search('<div class="add_to_anime_next_category_right"></div>') is None
    assert site.queue_add_form("h", "1299") == {
        "the_login_hash": "h",
        "pview_id": "1",
        "pview_category": "1299",
        "pview_season": "0",
        "an_action": "add_to",
    }
    assert list(site.queue_add_form("h", "1299")) == [  # the field order of the site's script
        "the_login_hash",
        "pview_id",
        "pview_category",
        "pview_season",
        "an_action",
    ]
    assert site.queue_add_form("h", "n")["pview_id"] == "n1"
    assert site.queue_add_form("h", "n")["pview_category"] == "n"
    assert site.queue_add_form("h", "1299", 2)["pview_season"] == "2"
    assert site.queue_add_form("h", 1299)["pview_category"] == "1299"  # type: ignore[arg-type]


def test_cookie_parsers() -> None:
    assert site.parse_current_time_cookie("[.685|120.!.686|30.]") == {"685": 120, "686": 30}
    assert site.parse_current_time_cookie("[]") == {}
    assert site.parse_current_time_cookie("[.x|y.]") == {}
    assert site.parse_anime_next_cookie("685.3.0.0.1.845.0..686.3.0.0.2.10.0") == {"685": 845, "686": 10}
    assert site.parse_anime_next_cookie("short") == {}


def test_catalog_item_groups() -> None:
    m = site.RE_CATALOG_ITEM.search(fixture_text(CATALOG))
    assert m
    item_class, category_id, slug, _block = m.groups()
    assert item_class.startswith("all_anime_global") and category_id == "11" and slug == "shingekii-no-kyojin"
    assert site.CATALOG_VIEWED_CLASS not in item_class.split()  # anonymous capture: nothing is "in my anime"


PRIVATE = Path(__file__).parent / "fixtures" / "jutsu" / "private"


@pytest.mark.skipif(not (PRIVATE / "anime_oneepiece.html").exists(), reason="user's logged-in capture absent")
def test_watched_mark_matches_the_logged_in_capture() -> None:
    """A local logged-in capture (gitignored): the watched class is on green episode buttons, never on films."""
    page = (PRIVATE / "anime_oneepiece.html").read_text("utf-8", errors="replace")
    seasons = catalog.parse_episode_list(page, "oneepiece")
    episodes = [e for s in seasons if s.kind != "films" for e in s.episodes]
    films = [e for s in seasons if s.kind == "films" for e in s.episodes]
    assert sum(1 for e in episodes if e.watched) > 100
    assert all(e.watched is None for e in films)


@pytest.mark.skipif(not (PRIVATE / "catalog.html").exists(), reason="user's logged-in capture absent")
def test_catalog_viewed_class_matches_the_logged_in_capture() -> None:
    page = (PRIVATE / "catalog.html").read_text("utf-8", errors="replace")
    items = catalog.parse_catalog_items(page)
    assert any(a.in_my_list for a in items) and any(not a.in_my_list for a in items)


@pytest.mark.skipif(not (PRIVATE / "home.html").exists(), reason="user's logged-in capture absent")
def test_home_page_matches_the_logged_in_capture() -> None:
    """The user's real front page (gitignored): a long queue in site order, recommendations, new episodes."""
    from custom_components.jutsu_tv.jutsu.home import parse_home

    home = parse_home((PRIVATE / "home.html").read_text("utf-8", errors="replace"))
    assert len(home.queue) >= 3 and all(q.episode_path.startswith(q.slug + "/") for q in home.queue)
    assert all(q.title and q.episode_label and q.poster_url for q in home.queue)
    assert home.recommendations and all(c.title and c.poster_url for c in home.recommendations)
    assert home.new_episodes and all(n.episode_path.endswith(".html") for n in home.new_episodes)
