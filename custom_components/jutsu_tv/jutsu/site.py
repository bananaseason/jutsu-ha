"""Constants, regexes and URL builders for jut.su. Nothing else may contain site-specific strings.

Everything here was derived from anonymous pages (see tests/unit/fixtures/jutsu/README.md) and
from the site's own player bundle (``/templates/school/js/custom_player.js``). Every ``RE_*`` pattern is pinned to a
fixture by ``tests/unit/test_site_contract.py`` — when the site changes, that test is the alarm and this is the file to fix.
"""

from __future__ import annotations

import base64
import re

BASE_URL = "https://jut.su"
ENCODING = "windows-1251"
COOKIE_DOMAIN = ".jut.su"

# --- paths -----------------------------------------------------------------------------------------------------
CATALOG_PATH = "/anime/"
LOGIN_PATH = "/"  # the login form (``main_login_form``) is rendered on every page; no dedicated login URL
LOGIN_FORM_ACTION = "/"  # ``<form class="login_panel_f" method="post" action="" name="main_login_form">``
SEARCH_PATH = "/anime/"  # POST, ajax (see ``search_form``); answers ``SEARCH_EMPTY`` when nothing matches
SEARCH_EMPTY = "empty"
AJAX_PREVIOUSLY_VIEWED = "/engine/ajax/previously_viewed.php"
AJAX_PREVIOUSLY_VIEWED_TIME = "/engine/ajax/previously_viewed_time.php"
AJAX_NEXT_ACTION = "/engine/ajax/anime_next_action.php"
AJAX_OK = "ok"

# --- player facts (from custom_player.js) -----------------------------------------------------------------------
PLAYER_SAVE_INTERVAL_S = 37  # the site player posts its position every 37 s
VIEWED_AFTER_S = (
    2 * PLAYER_SAVE_INTERVAL_S
)  # after 2 intervals it switches to previously_viewed.php&mark_as_viewed=yes
VID_DUR_MARK_MAX_S = 150  # ``vid_dur_mark`` is only sent for very short videos (1 < duration < 150 s)
ANONYMOUS_GROUP = 5  # ``dle_group`` of anonymous visitors (the player skips server tracking for it)
PLACEHOLDER_SOURCE_MARK = (
    "/templates/school/images/pixel.png"  # anonymous / no Jutsu+: all sources point here
)
GATED_MARK = 'class="tab_need_plus"'  # "Для просмотра серии необходимо наличие Jutsu+"
QUALITIES = (1080, 720, 480, 360)

# --- cookies ---------------------------------------------------------------------------------------------------
COOKIE_USER_ID = "dle_user_id"  # DLE auth cookies; present only after login
COOKIE_PASSWORD = "dle_password"
COOKIE_CURRENT_TIME = "player[currenttime]"  # "[.685|120.!.686|30.]" — JSON with quotes→"." and commas→"!"
COOKIE_ANIME_NEXT = (
    "player[anime_next]"  # "<pview_id>.<..>.<..>.<..>.<..>.<seconds>.." entries joined by ".."
)

# --- page globals (episode page) ---------------------------------------------------------------------------------
RE_LOGIN_HASH = re.compile(r"var\s+dle_login_hash\s*=\s*'([^']*)'")
# The player's own hash: the progress/next-action ajax endpoints validate THIS one, not dle_login_hash
# (a page carries both, with different values; only the player's hash gets "ok").
RE_PLAYER_HASH = re.compile(r"the_login_hash\s*=\s*['\"]([0-9a-f]{8,})['\"]")
# The player ids are opaque tokens to the site's own player (``custom_player.js`` puts them into the progress queries and
# the position cookies as they are): digits on anime pages, a letter prefix on the /naruuto/ hub's episodes
# (``pview_id = "n1115"``, ``pview_category = "n"``).
RE_PVIEW_ID = re.compile(r'pview_id\s*=\s*"([0-9a-z]+)"')
RE_PVIEW_BLOB = re.compile(r'eval\(\s*Base64\.decode\(\s*"([A-Za-z0-9+/=]+)"')  # carries pview_category & co
RE_PVIEW_CATEGORY = re.compile(r'pview_category\s*=\s*"([0-9a-z]+)"')
RE_PVIEW_SEASON = re.compile(r'pview_season\s*=\s*"(\d+)"')
RE_PVIEW_EPISODE = re.compile(r'pview_episode\s*=\s*"(\d+)"')
RE_PVIEW_ANIME = re.compile(r'pview_anime\s*=\s*"([^"]*)"')
RE_VIDEO_DURATION = re.compile(r"this_video_duration\s*=\s*(\d+)")
# the player's timecodes, in the same blob (Bleach 1: 0 / 102 / 1308 of 1384 s; One Piece 1000: 44 / 125 / 1395 of 1430 s,
# a cold open before the opening). Anonymous public pages do not carry them.
RE_VIDEO_INTRO_START = re.compile(r"video_intro_start\s*=\s*[\"']?(\d+)")
RE_VIDEO_INTRO_END = re.compile(r"video_intro_end\s*=\s*[\"']?(\d+)")
RE_VIDEO_OUTRO_START = re.compile(r"video_outro_start\s*=\s*[\"']?(\d+)")
RE_EPISODE_LOGGED_START = re.compile(r"episode_logged_start\s*=\s*(\d+)")  # logged-in pages: saved position

# --- episode page markup -------------------------------------------------------------------------------------------
RE_SOURCE_TAG = re.compile(r"<source\b([^>]*)>")
RE_ATTR = re.compile(r'([\w-]+)="([^"]*)"')
RE_WAP_PLAYER = re.compile(r'data-player-(\d+)="([^"]+)"')
# the /naruuto/ hub's episode pages: «<h1 class="video_h"><span itemprop="name">Смотреть Боруто: 120 серия</span>», an
# absolute next-episode link
RE_EPISODE_H1 = re.compile(
    r'<h1 class="(?:header_video|video_h)[^"]*"><span itemprop="name">(?:<i>[^<]*</i>|Смотреть )?([^<]+)</span></h1>'
)
RE_EPISODE_TITLE = re.compile(r'<div class="video_plate_title"><span>.*?<h2>([^<]*)</h2>', re.DOTALL)
RE_META_DURATION = re.compile(r'<meta itemprop="duration" content="([^"]+)"')
RE_ISO_DURATION = re.compile(r"^P?T?(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?$")
RE_NEXT_EPISODE = re.compile(
    r'<a href="(?:https://jut\.su)?/([^"]+)" class="[^"]*there_is_link_to_next_episode[^"]*"'
)
RE_EPISODE_POSTER = re.compile(r'<video id="my-player"[^>]*poster="([^"]+)"')
RE_EPISODE_ANIME_LINK = re.compile(r'<div class="the_invis the_hildi">\s*<a href="/([a-z0-9-]+)/">')
RE_CANONICAL = re.compile(r'<link rel="canonical" href="([^"]+)"')
RE_PAGE_TITLE = re.compile(r"<title>([^<]*)</title>")

# --- anime page markup ------------------------------------------------------------------------------------------------
RE_ANIME_NAME = re.compile(r'<meta itemprop="name" content="([^"]*)">')
RE_ANIME_ALT_NAME = re.compile(r'<meta itemprop="alternateName" content="([^"]*)">')
RE_ANIME_ORIGINAL = re.compile(r"Оригинальное название: <b>([^<]*)</b>")
RE_ANIME_POSTER = re.compile(r'<div class="all_anime_title" style="background: url\(\'([^\']+)\'\)')
RE_ANIME_H1 = re.compile(
    r'<h1 class="header_video allanimevideo anime_padding_for_title">Смотреть (.+?) все серии'
)
RE_ANIME_ONGOING = re.compile(r"В данный момент выходят новые серии")
RE_ANIME_NOT_FOUND = re.compile(r'<div class="clear berrors">')
# The facts block under the episode list (anonymous pages carry it too; checked on /oneepiece/ and
# /shingekii-no-kyojin/): «Жанры: <a href="/anime/<key>/"><i>Аниме </i>боевик</a>, …»,
# «Темы: …», «Год выпуска: …» / «Годы выпуска: …», «Оригинальное название: <b>…</b>», «Возрастной рейтинг: <span
# class="age_rating_all age_rating_16">16<small>+</small></span>», then the description paragraph and the site's own
# rating (schema.org ``ratingValue`` / ``ratingCount``). The description is salted with hidden ``<i>keyword </i>``
# insertions (SEO noise the page hides with CSS) — every ``<i>…</i>`` inside it is dropped, as is the trailing
# «обзор …» link span; ``<b>`` text is kept, ``<br>`` is a line break.
RE_ANIME_FACTS = re.compile(r'<div class="under_video_additional[^"]*"[^>]*>(.*?)</div>', re.DOTALL)
RE_ANIME_GENRES_LINE = re.compile(r"Жанры?:(.*?)(?:<br>|$)", re.DOTALL)
RE_ANIME_THEMES_LINE = re.compile(r"Темы?:(.*?)(?:<br>|$)", re.DOTALL)
RE_ANIME_YEARS_LINE = re.compile(r"Год(?:ы)? выпуска:(.*?)(?:<br>|$)", re.DOTALL)
RE_ANIME_FACT_LINK = re.compile(r'<a href="/anime/([a-z0-9-]+)/"><i>[^<]*</i>([^<]*)</a>')
RE_ANIME_AGE = re.compile(r'class="age_rating_all age_rating_(\d+)"')
RE_ANIME_DESCRIPTION = re.compile(
    r'<p class="under_video (?:the_hildi )?uv_rounded_bottom[^"]*"[^>]*>\s*<span>(.*?)</span>\s*</p>',
    re.DOTALL,
)
RE_DESCRIPTION_NOISE = re.compile(
    r"<i>[^<]*</i>|<span class=\"analitika_in_category_link\">.*?</span>", re.DOTALL
)
RE_ANIME_SITE_RATING = re.compile(r'<span itemprop="ratingValue">([\d.]+)</span>')
RE_ANIME_SITE_VOTES = re.compile(r'<span itemprop="ratingCount">(\d+)</span>')
EPISODE_LIST_START = '<h1 class="header_video allanimevideo'  # «… anime_padding_for_title"> on anime pages
EPISODE_LIST_END = '<div class="under_video_additional'
# one alternation so the list is read in document order: season link | heading | episode button. A hub's section
# page (below) writes the buttons with absolute links, the episode title in a ``title`` attribute and an empty
# ``<sup title="Серия вне сюжета манги (филлер)"></sup>`` after the text of a filler. A logged-in page adds a progress
# line inside the button of an episode the account has started: ``<span class="a_dur_line"><span style="width: 62%; ">
# </span></span>`` before the closing tag.
RE_LIST_TOKEN = re.compile(
    r'<div class="the_invis"><a href="/([^"]+?)/?">([^<]*)</a></div>'  # 1 season path, 2 season link text
    r'|<h2 class="([^"]*the-anime-season[^"]*)"(?: title="([^"]*)")?>([^<]*)</h2>'  # 3 class, 4 orig title, 5 text
    r'|<a href="(?:https://jut\.su)?/([^"]+)" class="short-btn [^"]*video[^"]*"(?: title="[^"]*")?>'
    r"<i>([^<]*)</i>([^<]*)(?:<sup[^>]*></sup>)?"  # 6 path, 7 prefix, 8 text
    r'(?:<span class="a_dur_line"><span style="width:\s*(\d+(?:\.\d+)?)%;?\s*"></span></span>)?</a>'  # 9 progress %
)
# A franchise hub (/naruuto/) is not an anime page: «<h1 class="mail_h">Все серии аниме Наруто</h1>»
# over catalogue-like tiles, one per section page — /naruuto/season-1/ … /season-3/ (Наруто, Ураганные хроники,
# Боруто), /film/, /ova/, /chibi/. A season page is an anime page of its own (its h1 without
# ``anime_padding_for_title``, the facts block, the episode buttons above); the film page lists the films as plain
# links. The OVA (``game-ova-N.html``) and chibi (``chibi/episode-N.html``) pages are left out: those paths are
# not episode paths (``RE_EPISODE_PATH``), so nothing could play them.
RE_HUB_H1 = re.compile(r'<h1 class="mail_h"[^>]*>Все серии аниме ([^<]+)</h1>')
RE_HUB_SECTION = re.compile(
    r'<div class="all_anime_global">\s*<a href="/([a-z0-9-]+/(?:season-\d+|film))/">\s*<div class="all_anime">'
    r'\s*<div class="all_anime_halftop">\s*</div>\s*<img src="([^"]+)">'
)
RE_SECTION_H1 = re.compile(r'<h1 class="header_video allanimevideo">([^<]+)</h1>')
RE_SECTION_FILM = re.compile(
    r'<a href="(?:https://jut\.su)?/([a-z0-9-]+/film-\d+\.html)" class="pos_rel">([^<]*)</a>'
)
FILMS_HEADING_CLASS = "films_title"
RE_SEASON_HEADING_NUMBER = re.compile(r"(\d+)\s*сезон")
RE_EPISODE_PATH = re.compile(
    r"^(?P<slug>[a-z0-9-]+)/(?:season-(?P<season>\d+)/)?(?P<kind>episode|film)-(?P<number>\d+)\.html$"
)
RE_SEASON_PATH = re.compile(r"^(?P<slug>[a-z0-9-]+)/season-(?P<season>\d+)/?$")
# Logged-in anime pages flag the account's episodes with an extra class on the episode button
# (`class="short-btn green video the_hildi this_anime_was_watched"`). A finished episode has the class alone; an
# episode that was started carries the class too, plus a progress line inside the button (see ``RE_LIST_TOKEN``);
# an untouched one has neither.
WATCHED_BUTTON_MARK = "this_anime_was_watched"

# --- the anime page's «На очереди» button (logged in) ---------------------------------------------------------------
# Read from the site's ``custom.js`` (``add_to_the_next_anime``) and verified against the live site: the main page of an
# anime (``/<slug>/``, not a season page) carries «Добавить в раздел «На очереди»» while the account has no record of
# it (not in the queue, never watched; «Не показывать» on a never-watched anime brings the button back). Its inline
# script defines the anime's id: ``var pall_category = 1299;`` (a string on the /naruuto/ hub: ``"n"``). The click
# POSTs ``anime_next_action.php`` (``queue_add_form``) and treats exactly ``ok`` as success; the anime then shows up in
# «На очереди» at episode 1 and the button is gone. ``pall_season`` is read by the same script
# (``typeof(pall_season) != "undefined"``) but was never seen on any page, so the season is 0 unless a page sets it.
RE_QUEUE_ADD_BUTTON = re.compile(r'<div class="add_to_anime_next_category"[^>]*>')
RE_PALL_CATEGORY = re.compile(r"""\bvar\s+pall_category\s*=\s*["']?([0-9a-z]+)""")
RE_PALL_SEASON = re.compile(r"""\bpall_season\s*=\s*["']?(\d+)""")
ACTION_ADD_TO = "add_to"
QUEUE_ADD_PVIEW_ID = "1"  # ``var the_id = 1;``
QUEUE_ADD_HUB_CATEGORY = "n"  # ``if (pall_category == "n") the_id = "n1";`` — the /naruuto/ hub
QUEUE_ADD_HUB_PVIEW_ID = "n1"

# --- catalogue / search markup ---------------------------------------------------------------------------------------
RE_CATALOG_ITEM = re.compile(
    r'<div class="(all_anime_global[^"]*)" id="anime_fs_(\d+)"><a href="/([a-z0-9-]+)/">(.*?)<span class="the_invis">',
    re.DOTALL,
)
# Logged-in catalogue / search blocks carry an extra class on the item when the anime is in the user's
# "Мои аниме" list (the block then also shows the rating stars and «Убрать из списка моих аниме»).
CATALOG_VIEWED_CLASS = "this_anime_is_viewed"
RE_ITEM_NAME = re.compile(r'<div class="aaname">([^<]*)</div>')
RE_ITEM_LINES = re.compile(r'<div class="aailines">\s*(.*?)\s*</div>', re.DOTALL)
RE_ITEM_IMAGE = re.compile(r'<div class="all_anime_image" style="background: url\(\'([^\']+)\'\)')
RE_ITEM_TOOLTIP_TITLES = re.compile(r'class="tooltip_title_in_anime">([^<]*)</a><br>([^<]*)</span>')
RE_ITEM_ONGOING = re.compile(r'class="all_anime_ongoing"')
RE_COUNT_SEASONS = re.compile(r"(\d+)\s+сезон")
RE_COUNT_EPISODES = re.compile(r"(\d+)\s+сери")
RE_COUNT_FILMS = re.compile(r"(\d+)\s+фильм")
RE_CATALOG_NEXT_PAGE = re.compile(r'<a class="vnright" href="/anime/page-(\d+)/">')
# first release year of an item (the tooltip's «Год выпуска: <a>2025</a>» / «Годы выпуска: <a>2013</a>, …»)
RE_ITEM_YEAR = re.compile(r'Годы? выпуска: <a href="/anime/[^"]*/">(\d{4})</a>')

# --- catalogue filters (https://jut.su/anime/, the «Выбрать категории» panel) ----------------------------------------
# One radio line per option; the id carries the key the site's own script puts into the URL
# (``anime_ganre_<key>`` genres and «Тип» themes, ``anime_year_<key>``, ``anime_order_<key>``). The classes tell the
# block apart: ``anime_choose_type`` = «Тип» (Меха, Школа, …; it is a *theme* on the site), ``anime_choose_year``,
# ``anime_choose_order``, genres carry none of them.
RE_FILTER_OPTION = re.compile(
    r'<div class="anime_choose_radio_line ([^"]*)"><div class="anime_choose_radio_button">'
    r'<div class="anime_choose_radio_button_in[^"]*" id="anime_(?:ganre|year|order)_([^"]+)"></div></div>'
    r'<span><a href="/anime/[^"]*">([^<]*)</a></span>'
)
FILTER_CLASS_TYPE = "anime_choose_type"
FILTER_CLASS_YEAR = "anime_choose_year"
FILTER_CLASS_ORDER = "anime_choose_order"
FILTER_KEY = re.compile(r"[a-z0-9-]+")
# The site's own script (anime_sort.js, ``anime_browser_path``) POSTs the same ajax form as the quick search to
# ``/anime/<genres joined by "-">/<years joined by "-and-">/order-by-<order>/``; 30 items per page, a shorter answer
# is the last page, ``empty`` = nothing (``load_by_scroll`` / ``count_new_blocks >= 30``).
CATALOG_PAGE_SIZE = 30
ORDER_DEFAULT = "default"  # the site's key of «По рейтингу»; it has no ``order-by-`` segment
SORT_RATING = "rating"  # our name for it (the other orders keep the site's keys: name, count, date, add)

# --- the user's front page (logged in): «На очереди» / «Рекомендации» / «Новые серии» ---------------------------------
# Confirmed on a logged-in capture of https://jut.su/ (a long queue, recommendations, new episode blocks of
# which one is a manga chapter). The page is the same for everybody, only the queue is personal.
FRONT_PAGE = "/"
# one queue entry: ``<div class="anime_next_block"><a href="https://jut.su/<path>" class="anime_next_block_link">…</a>``;
# the link is the only ``<a>`` inside, the action buttons are ``<div>``s
RE_HOME_QUEUE_BLOCK = re.compile(r'<div class="anime_next_block">(.*?</a>)', re.DOTALL)
RE_HOME_QUEUE_HREF = re.compile(r'<a href="(?:https://jut\.su)?/([^"]+)" class="anime_next_block_link">')
RE_HOME_QUEUE_IMAGE = re.compile(r'class="[^"]*anime_next_image"[^>]*url\(\'([^\']+)\'\)')
RE_HOME_QUEUE_TITLE = re.compile(r'<div class="anime_next_title" title="([^"]*)">')
RE_HOME_QUEUE_EPISODE = re.compile(r'<div class="anime_next_episode" title="([^"]*)">')
# the inner span's width is the share already watched (the whole line is ``display: none`` at 0 %)
RE_HOME_QUEUE_PROGRESS = re.compile(r'class="a_dur_line a_dur_line_next"[^>]*><span style="width:\s*(\d+)%')
# the widget's buttons carry the player ids: ``indabid`` = pview_id, ``indabcat`` = pview_category (what
# ``anime_next_action.php`` takes), so a queue item can be acted on without fetching its episode page
RE_HOME_QUEUE_IDS = re.compile(r'indabid="([0-9a-z]+)" indabcat="([0-9a-z]+)"')
# ``<div class="anime_next_image_watched"></div>`` is rendered on every entry; a modifier class or content on it
# flags a watched one (never seen set on the user's capture, so the parser treats it as unconfirmed)
RE_HOME_QUEUE_WATCHED = re.compile(r'<div class="anime_next_image_watched((?: [^"]+)?)">([^<]*)</div>')
# one recommendation tile: slug, poster, title, one-line teaser
RE_HOME_REC_ITEM = re.compile(
    r'<div class="rec_all_anime_global"><a href="/([a-z0-9-]+)/">.*?'
    r'<img src="([^"]+)" class="rec_all_anime_image"/>.*?'
    r'<div class="rec_aaname">([^<]*)</div>\s*(?:<div class="rec_aailines">\s*(.*?)\s*</div>)?',
    re.DOTALL,
)
# one «Новые серии» entry: block title (a ``<span>Манга</span>`` title does not match), the episode link
# (``l_e_m_l`` = "last episode"; manga chapters link to ``/<slug>/<n>/1.html`` and lack the class), preview, label
RE_HOME_NEW_ITEM = re.compile(
    r'<div class="b-g-title">([^<]*)</div>\s*<div id="laststoryhere">\s*'
    r'<a class="media_link l_e_m_l" href="(?:https://jut\.su)?/([^"]+)"[^>]*>\s*'
    r'<img src="([^"]+)"[^>]*>\s*<span[^>]*>([^<]*)</span>',
    re.DOTALL,
)

# --- login form (DataLife Engine, rendered on every page) ----------------------------------------------------------
# <input type="text" name="login_name"> <input type="password" name="login_password"> <input name="login" value="submit">
RE_LOGIN_FORM = re.compile(
    r'<form class="login_panel_f" method="post" action="[^"]*" name="main_login_form">.*?'
    r'name="(login_name)".*?name="login_password".*?name="login" type="hidden" value="submit"',
    re.DOTALL,
)
LOGIN_FIELD_NAME = "login_name"
LOGIN_FIELD_PASSWORD = "login_password"
LOGIN_FIELD_SUBMIT = "login"
LOGIN_FIELD_REMEMBER = "login_not_save"  # DLE: "0" = keep the session cookies (remember me)

# --- error pages ----------------------------------------------------------------------------------------------------
RE_CLOUDFLARE = re.compile(r"<title>Just a moment\.\.\.</title>|cf-browser-verification|challenge-platform")


# --- URL / path builders -------------------------------------------------------------------------------------------
def anime_path(slug: str) -> str:
    return f"/{slug}/"


def anime_url(slug: str) -> str:
    return BASE_URL + anime_path(slug)


def season_path(slug: str, season: int) -> str:
    return f"{slug}/season-{season}/"


def episode_path(slug: str, number: int, *, season: int | None = None, kind: str = "episode") -> str:
    """Relative episode path, e.g. ``oneepiece/episode-1.html`` or ``shingekii-no-kyojin/season-2/episode-3.html``."""
    season_part = f"season-{season}/" if season else ""
    return f"{slug}/{season_part}{kind}-{number}.html"


def episode_url(path: str) -> str:
    return f"{BASE_URL}/{path.lstrip('/')}"


def catalog_path(page: int = 1) -> str:
    return CATALOG_PATH if page <= 1 else f"{CATALOG_PATH}page-{page}/"


def browse_path(genres: list[str], years: list[str], order: str = ORDER_DEFAULT) -> str:
    """``/anime/action-comedy/2024-and-2025/order-by-name/`` — the path the site's filter panel POSTs to.

    ``genres`` holds the keys of both blocks «Жанр» and «Тип» (the site mixes them into one list); keys are
    ``[a-z0-9-]`` only (raises ``ValueError`` otherwise), so a path can never be injected.
    """
    parts: list[str] = []
    for keys in (genres, years):
        for key in keys:
            if not FILTER_KEY.fullmatch(key):
                raise ValueError(f"bad catalogue filter key {key!r}")
    if genres:
        parts.append("-".join(genres))
    if years:
        parts.append("-and-".join(years))
    order = ORDER_DEFAULT if order in ("", SORT_RATING) else order
    if order != ORDER_DEFAULT:
        if not FILTER_KEY.fullmatch(order):
            raise ValueError(f"bad catalogue order {order!r}")
        parts.append(f"order-by-{order}")
    return CATALOG_PATH + "".join(f"{part}/" for part in parts)


def poster_url(slug: str) -> str:
    return f"https://gen.jut.su/uploads/animethumbs/anime_{slug}.jpg"


def login_form(login: str, password: str) -> dict[str, str]:
    """Body of the DLE login POST (``main_login_form``); ``login_not_save=0`` asks for the persistent cookies."""
    return {
        LOGIN_FIELD_NAME: login,
        LOGIN_FIELD_PASSWORD: password,
        LOGIN_FIELD_SUBMIT: "submit",
        LOGIN_FIELD_REMEMBER: "0",
    }


def search_form(query: str, page: int = 1) -> dict[str, str]:
    """Form body of the catalogue's ajax search (same request the "Быстрый поиск" box sends)."""
    return {"ajax_load": "yes", "start_from_page": str(page), "show_search": query, "anime_of_user": ""}


def previously_viewed_time_params(
    login_hash: str,
    pview_id: str,
    category: str,
    position_s: int,
    *,
    mark_as_viewed: bool,
    ending: bool = False,
) -> dict[str, str]:
    """Query of the periodic position save of the site player (every ``PLAYER_SAVE_INTERVAL_S``)."""
    return {
        "the_login_hash": login_hash,
        "pview_id": str(pview_id),
        "pview_category": str(category),
        "pview_id_seconds": str(position_s),
        "mark_as_viewed": "yes" if mark_as_viewed else "no",
        "mark_as_restart": "yes" if ending else "no",
    }


def previously_viewed_end_params(
    login_hash: str, pview_id: str, category: str, *, duration_s: int | None = None, shareplay: bool = False
) -> dict[str, str]:
    """Query of the "episode ended" mark of the site player (``mark_video_as_ended``)."""
    params = {
        "the_login_hash": login_hash,
        "pview_id": str(pview_id),
        "pview_category": str(category),
        "mark_as_restart": "yes",
        "is_shareplay": "yes" if shareplay else "no",
    }
    if duration_s is not None and 1 < duration_s < VID_DUR_MARK_MAX_S:
        params["vid_dur_mark"] = str(duration_s)
    return params


def next_action_form(login_hash: str, pview_id: str, category: str, action: str) -> dict[str, str]:
    """``anime_next_action.php`` body; ``action`` is ``watched`` or ``dontshow``."""
    return {
        "the_login_hash": login_hash,
        "pview_id": str(pview_id),
        "pview_category": str(category),
        "an_action": action,
    }


def queue_add_form(login_hash: str, category: str, season: int | str = 0) -> dict[str, str]:
    """``anime_next_action.php`` body of the anime page's «Добавить в раздел «На очереди»» (``add_to_the_next_anime``).

    ``category`` is the page's ``pall_category``; ``pview_id`` is ``1`` (``n1`` on the /naruuto/ hub), ``season`` is
    the page's ``pall_season`` when it defines one, else 0. Field order as in the site's script.
    """
    category = str(category)
    return {
        "the_login_hash": login_hash,
        "pview_id": QUEUE_ADD_HUB_PVIEW_ID if category == QUEUE_ADD_HUB_CATEGORY else QUEUE_ADD_PVIEW_ID,
        "pview_category": category,
        "pview_season": str(season),
        "an_action": ACTION_ADD_TO,
    }


# --- small decoders -------------------------------------------------------------------------------------------------
def decode_pview_blob(html: str) -> str:
    """The episode page hides ``pview_category`` & co in ``eval(Base64.decode("..."))``; return the decoded script."""
    for blob in RE_PVIEW_BLOB.findall(html):
        try:
            text = base64.b64decode(blob).decode("utf-8", "replace")
        except ValueError:
            continue
        if "pview_" in text:
            return text
    return ""


def parse_iso_duration(value: str) -> int | None:
    """``T25M`` / ``PT1H2M3S`` → seconds."""
    m = RE_ISO_DURATION.match(value.strip())
    if not m or not any(m.groups()):
        return None
    hours, minutes, seconds = (int(g) if g else 0 for g in m.groups())
    return hours * 3600 + minutes * 60 + seconds


def is_placeholder_source(url: str) -> bool:
    return PLACEHOLDER_SOURCE_MARK in url


def parse_current_time_cookie(value: str) -> dict[str, int]:
    """``player[currenttime]`` → {pview_id: seconds}."""
    result: dict[str, int] = {}
    for entry in value.strip("[]").split("!"):
        entry = entry.strip(". ")
        if "|" not in entry:
            continue
        pview_id, _, seconds = entry.partition("|")
        if _is_site_id(pview_id) and seconds.isdigit():
            result[pview_id] = int(seconds)
    return result


def parse_anime_next_cookie(value: str) -> dict[str, int]:
    """``player[anime_next]`` → {pview_id: seconds} (field 0 = pview_id, field 5 = seconds, per the player)."""
    result: dict[str, int] = {}
    for entry in value.split(".."):
        fields = entry.split(".")
        if len(fields) >= 6 and _is_site_id(fields[0]) and fields[5].isdigit():
            result[fields[0]] = int(fields[5])
    return result


def _is_site_id(text: str) -> bool:
    """A player id as the site writes it: ``685``, ``n1115`` (see ``RE_PVIEW_ID``)."""
    return bool(text) and text.isascii() and text.isalnum() and text == text.lower()
