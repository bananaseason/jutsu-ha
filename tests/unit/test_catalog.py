from __future__ import annotations

import pytest

from custom_components.jutsu_tv.core.models import Anime, Episode, Season
from custom_components.jutsu_tv.jutsu import catalog, site
from custom_components.jutsu_tv.jutsu.client import ParseError
from tests.unit.conftest import FakeTransport, fixture_text, logged_in_anime_page, logged_in_catalog


def test_parse_catalog_items_first_page() -> None:
    items = catalog.parse_catalog_items(fixture_text("catalog_page1.html"))
    assert len(items) == 30
    aot = items[0]
    assert aot.slug == "shingekii-no-kyojin"
    assert aot.category_id == 11
    assert aot.title_ru == "Атака титанов"
    assert aot.title_en == "Shingeki no Kyojin"
    assert aot.poster_url == "https://gen.jut.su/uploads/animethumbs/anime_shingeki-no-kyojin.jpg"
    assert (aot.seasons_count, aot.episode_count, aot.films_count) == (4, 89, 2)
    assert aot.ongoing is False
    opm = next(a for a in items if a.slug == "onepuunchman")
    assert (opm.seasons_count, opm.episode_count, opm.films_count) == (3, 36, None)
    assert catalog.parse_next_page(fixture_text("catalog_page1.html")) == 2


def test_parse_search_result() -> None:
    items = catalog.parse_catalog_items(fixture_text("search_ajax_van_pis.html"))
    assert items[0].slug == "oneepiece"
    assert items[0].category_id == 3
    assert items[0].title_ru == "Ван Пис"
    assert items[0].title_en == "One Piece"
    assert items[0].ongoing is True
    assert len(items) == 9
    assert catalog.parse_next_page(fixture_text("search_ajax_van_pis.html")) is None


def test_parse_catalog_items_skips_broken_block() -> None:
    html = '<div class="all_anime_global" id="anime_fs_9"><a href="/x/"><div>no name</div><span class="the_invis">'
    assert catalog.parse_catalog_items(html) == []


async def test_search_uses_the_ajax_form(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/anime/"] = fixture_text("search_ajax_van_pis.html")
    client = make_client()
    found = await catalog.search(client, "ван пис", limit=3)
    assert [a.slug for a in found] == ["oneepiece", "koroshi-ai", "kiniro-mosaic"]
    request = fake_site.requests[0]
    assert request.method == "POST"
    assert request.headers["X-Requested-With"] == "XMLHttpRequest"
    assert b"ajax_load=yes" in request.content
    assert (
        b"show_search=%D0%B2%D0%B0%D0%BD+%D0%BF%D0%B8%D1%81" in request.content
    )  # utf-8, like the site's JS


async def test_search_empty(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/anime/"] = site.SEARCH_EMPTY
    client = make_client()
    assert await catalog.search(client, "zzz") == []
    assert await catalog.search(client, "   ") == []
    assert len(fake_site.requests) == 1


def test_parse_anime_page_one_piece_arcs_and_films() -> None:
    op = catalog.parse_anime_page(fixture_text("anime_oneepiece.html"), "oneepiece")
    assert op.title_ru == "Ван Пис"
    assert op.title_en == "One Piece"
    assert op.poster_url == "https://gen.jut.su/uploads/animethumbs/anime_onepiece.jpg"
    assert op.ongoing is True
    assert op.has_seasons is False
    assert op.seasons_count is None
    assert op.episode_count == 1180
    assert op.films_count == 14
    first = op.seasons[0]
    assert (first.kind, first.number, first.title, first.path) == ("arc", None, "На заре приключений", None)
    assert [ep.number for ep in first.episodes] == [1, 2, 3]
    ep1 = op.episodes()[0]
    assert ep1.path == "oneepiece/episode-1.html"
    assert ep1.season is None
    assert ep1.label == "Ван Пис 1 серия"
    assert ep1.group == "На заре приключений"
    assert ep1.watched is None
    assert op.episodes()[-1].path == "oneepiece/episode-1180.html"
    assert op.seasons[-1].kind == "films"
    assert op.films()[-1].path == "oneepiece/film-14.html"
    assert op.films()[-1].is_film and op.films()[-1].label == "Ван Пис 14 фильм"
    assert op.films()[-1].season is None


def test_parse_anime_page_attack_on_titan_seasons() -> None:
    aot = catalog.parse_anime_page(fixture_text("anime_shingekii-no-kyojin.html"), "shingekii-no-kyojin")
    assert aot.title_ru == "Атака титанов"
    assert aot.title_en == "Shingeki no Kyojin"
    assert aot.ongoing is False
    assert aot.has_seasons
    assert [(s.kind, s.number, len(s.episodes)) for s in aot.seasons] == [
        ("season", 1, 25),
        ("season", 2, 12),
        ("season", 3, 22),
        ("season", 4, 30),
        ("films", None, 2),
    ]
    assert aot.seasons[1].path == "shingekii-no-kyojin/season-2/"
    assert aot.seasons[1].title == "2 сезон"
    assert (aot.seasons_count, aot.episode_count, aot.films_count) == (4, 89, 2)
    s2e3 = aot.find_episode(3, season=2)
    assert s2e3 and s2e3.path == "shingekii-no-kyojin/season-2/episode-3.html"
    assert s2e3.label == "Атака титанов 2 сезон 3 серия"
    assert aot.find_episode(3).season == 1  # no season given → first season that has the number
    assert aot.find_episode(99) is None
    assert aot.neighbour(aot.find_episode(1, 2), -1).path == "shingekii-no-kyojin/season-1/episode-25.html"
    assert aot.neighbour(aot.episodes()[-1], +1) is None
    assert aot.neighbour(Episode(anime_slug="x", number=1, path="x/episode-1.html"), +1) is None


def test_parse_anime_page_errors() -> None:
    with pytest.raises(ParseError):
        catalog.parse_anime_page('<div class="clear berrors">nope</div>', "nope")
    with pytest.raises(ParseError):
        catalog.parse_anime_page("<html><body>nothing</body></html>", "nope")
    with pytest.raises(ParseError):
        catalog.parse_episode_list('<meta itemprop="name" content="X">', "x")


def test_parse_episode_list_synthetic_cases() -> None:
    html = (
        site.EPISODE_LIST_START
        + "Смотреть X все серии</h1>"
        + '<a href="/x/episode-1.html" class="short-btn green video the_hildi"><i>X </i>1 серия</a>'
        + '<a href="/other/episode-1.html" class="short-btn green video the_hildi"><i>Y </i>1 серия</a>'
        + '<h2 class="b-b-title the-anime-season center">Без номера</h2>'
        + '<a href="/x/episode-2.html" class="short-btn green video the_hildi this_anime_was_watched"><i>X </i>2 серия</a>'
        + '<h2 class="b-b-title the-anime-season center">Пусто</h2>'
        + site.EPISODE_LIST_END
    )
    seasons = catalog.parse_episode_list(html, "x")
    assert [(s.kind, s.title, [e.number for e in s.episodes]) for s in seasons] == [
        ("arc", None, [1]),
        ("arc", "Без номера", [2]),
    ]
    assert seasons[1].episodes[0].watched is True  # the logged-in watched mark


def test_parse_episode_list_without_end_marker_and_heading_number() -> None:
    html = (
        site.EPISODE_LIST_START
        + '<h2 class="b-b-title the-anime-season center">3 сезон</h2>'
        + '<a href="/x/season-3/episode-1.html" class="short-btn black video the_hildi"><i>X 3 сезон </i>1 серия</a>'
    )
    seasons = catalog.parse_episode_list(html, "x")
    assert seasons[0].kind == "season" and seasons[0].number == 3 and seasons[0].path is None


async def test_anime_fetches_the_page(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/shingekii-no-kyojin/"] = fixture_text("anime_shingekii-no-kyojin.html")
    info = await catalog.anime(make_client(), "shingekii-no-kyojin")
    assert info.slug == "shingekii-no-kyojin" and len(info.episodes()) == 89
    assert fake_site.paths() == ["/shingekii-no-kyojin/"]


NARUTO_SECTIONS = ("season-1", "season-2", "season-3", "film")


def naruto_pages() -> dict[str, str]:
    return {f"naruuto/{p}": fixture_text(f"anime_naruuto_{p}.html") for p in NARUTO_SECTIONS}


def test_parse_hub_page_naruto() -> None:
    """/naruuto/ is a hub over section pages (the «Новые серии» row of Boruto points into it): one anime with the
    three season pages as numbered seasons (fillers included), the films, and the first season's facts."""
    naruto = catalog.parse_hub_page(fixture_text("anime_naruuto.html"), "naruuto", naruto_pages())
    assert naruto.title_ru == "Наруто" and naruto.title_en == "Naruto"
    assert naruto.poster_url == "https://gen.jut.su/templates/school/images/anime_naruto_season-1.jpg"
    assert [(s.kind, s.number, s.path, len(s.episodes)) for s in naruto.seasons] == [
        ("season", 1, "naruuto/season-1/", 220),
        ("season", 2, "naruuto/season-2/", 500),
        ("season", 3, "naruuto/season-3/", 293),
        ("films", None, None, 11),
    ]
    assert naruto.seasons[2].title == "Боруто. Третий сезон Наруто"
    assert (naruto.seasons_count, naruto.episode_count, naruto.films_count) == (3, 1013, 11)
    last = naruto.find_episode(293, season=3)
    assert (
        last and last.path == "naruuto/season-3/episode-293.html" and last.label == "Наруто 3 сезон 293 серия"
    )
    filler = naruto.find_episode(26, season=1)
    assert filler and filler.label == "Наруто 1 сезон 26 серия"
    assert naruto.seasons[0].episodes[0].group == "Введение"  # the arcs of a season page
    film = naruto.films()[0]
    assert film.path == "naruuto/film-1.html" and film.label.startswith("Первый фильм Наруто")
    assert naruto.details.original_title == "Naruto" and naruto.details.age_rating == 16
    assert naruto.details.description.startswith("Познакомьтесь с Наруто Узумаки")
    with pytest.raises(ParseError, match="no title found"):
        catalog.parse_anime_page(fixture_text("anime_naruuto.html"), "naruuto")


async def test_anime_reads_the_sections_of_a_hub(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/naruuto/"] = fixture_text("anime_naruuto.html")
    for path, body in naruto_pages().items():
        fake_site.routes[f"/{path}/"] = body
    naruto = await catalog.anime(make_client(), "naruuto")
    assert naruto.title_ru == "Наруто" and len(naruto.episodes()) == 1013
    assert fake_site.paths() == ["/naruuto/", *(f"/naruuto/{p}/" for p in NARUTO_SECTIONS)]


async def test_catalog_paging(fake_site: FakeTransport, make_client) -> None:
    page2 = (
        '<div class="all_anime_global" id="anime_fs_500"><a href="/last-one/"><div class="all_anime">'
        '<div class="aablock"><div class="aaname">Последнее</div><div class="aailines">12 серий</div></div>'
        '</div></a><span class="the_invis"><a href="/last-one/">смотреть</a></span></div>'
    )
    fake_site.routes["/anime/"] = fixture_text("catalog_page1.html")
    fake_site.routes["/anime/page-2/"] = page2
    client = make_client()
    items, nxt = await catalog.catalog_page(client, 2)
    assert [a.slug for a in items] == ["last-one"] and nxt is None
    assert items[0].title_en is None and items[0].poster_url == site.poster_url("last-one")
    everything = await catalog.catalog(client)
    assert len(everything) == 31
    assert fake_site.paths() == ["/anime/page-2/", "/anime/", "/anime/page-2/"]
    limited = await catalog.catalog(client, max_pages=1)
    assert len(limited) == 30


def test_models_helpers() -> None:
    anime = Anime(slug="a", title_ru="A", seasons=[Season(number=None, title=None, path=None, kind="arc")])
    assert anime.episodes() == [] and anime.films() == [] and anime.find_episode(1) is None


def test_watched_marks_from_a_logged_in_anime_page() -> None:
    page = logged_in_anime_page(fixture_text("anime_shingekii-no-kyojin.html"), {1, 2, 3})
    anime = catalog.parse_anime_page(page, "shingekii-no-kyojin")
    flagged = [(e.season, e.number) for e in anime.episodes() if e.watched]
    assert flagged == [(s, n) for s in (1, 2, 3, 4) for n in (1, 2, 3)]
    assert all(e.watched is None for e in anime.films())  # films are never flagged here
    anonymous = catalog.parse_anime_page(
        fixture_text("anime_shingekii-no-kyojin.html"), "shingekii-no-kyojin"
    )
    assert not any(e.watched for e in anonymous.episodes())


def test_my_list_flag_from_a_logged_in_catalogue() -> None:
    page = logged_in_catalog(fixture_text("catalog_page1.html"), {"shingekii-no-kyojin", "onepuunchman"})
    items = {a.slug: a.in_my_list for a in catalog.parse_catalog_items(page)}
    assert items["shingekii-no-kyojin"] is True and items["onepuunchman"] is True
    assert sum(1 for v in items.values() if v) == 2
    assert len(items) == 30  # the extra class does not break the block regex


async def test_my_list_walks_catalogue_pages(fake_site: FakeTransport, make_client) -> None:
    page1 = logged_in_catalog(fixture_text("catalog_page1.html"), {"shingekii-no-kyojin"})
    page2 = fixture_text("catalog_page1.html").replace("/anime/page-2/", "/anime/page-9/")
    fake_site.routes["/anime/"] = page1
    fake_site.routes["/anime/page-2/"] = logged_in_catalog(page2, {"onepuunchman"}).replace(
        'class="vnright" href="/anime/page-9/"', 'class="vnrightx" href="/"'
    )
    client = make_client()
    found = await catalog.my_list(client, max_pages=5)
    assert [a.slug for a in found] == ["shingekii-no-kyojin", "onepuunchman"]
    assert fake_site.paths() == ["/anime/", "/anime/page-2/"]  # stops when there is no next page
    assert await catalog.my_list(client, max_pages=0) == []


def test_parse_anime_details_one_piece() -> None:
    d = catalog.parse_anime_page(fixture_text("anime_oneepiece.html"), "oneepiece").details
    assert d is not None
    assert [(t.key, t.label) for t in d.genres] == [
        ("adventure", "приключения"),
        ("action", "боевик"),
        ("comedy", "комедия"),
        ("drama", "драма"),
        ("fantasy", "фэнтези"),
    ]
    assert [t.key for t in d.themes] == ["shonen", "superpower"]
    assert (d.years, d.year, d.original_title, d.age_rating) == ([1999], 1999, "One Piece", 16)
    assert (d.site_rating, d.site_votes, d.ongoing) == (8.7, 89569, True)
    # the hidden SEO words (<i>Чоппер </i>, <i>Нами </i> …) and the «обзор» link are gone, <b> text stays
    assert d.description.startswith("Бороздящие просторы Гранд-Лайна пираты уже отчаялись найти таинственное")
    assert "Монки Д. Луффи" in d.description and "Чоппер" not in d.description
    assert "обзор" not in d.description and "<" not in d.description
    assert d.description.count("\n") == 1  # two paragraphs (<br><br> collapses into one break)


def test_parse_anime_details_attack_on_titan_and_missing_block() -> None:
    d = catalog.parse_anime_page(
        fixture_text("anime_shingekii-no-kyojin.html"), "shingekii-no-kyojin"
    ).details
    assert d is not None and d.years == [2013, 2017, 2018, 2020] and d.year == 2013
    assert [t.key for t in d.themes] == ["military", "shonen", "superpower"]
    assert (d.age_rating, d.site_rating, d.site_votes, d.ongoing) == (18, 8.6, 144922, False)
    assert d.description.startswith("Загнанное в угол человечество") and "Микаса" not in d.description
    empty = catalog.parse_anime_details("<html>no facts here</html>")
    assert (empty.description, empty.genres, empty.years, empty.site_rating) == ("", [], [], None)
