"""the catalogue — the site's filter panel (genres, «Тип», years, orders), the ajax browse form, the compact
query string, words → filters."""

from __future__ import annotations

import pytest

from custom_components.jutsu_tv.core import browse
from custom_components.jutsu_tv.core.browse import CatalogFilters, CatalogQuery, FilterOption
from custom_components.jutsu_tv.jutsu import catalog, site
from custom_components.jutsu_tv.jutsu.client import ParseError
from tests.unit.conftest import FakeTransport, fixture_text

CATALOG = "catalog_page1.html"
BROWSE = "catalog_browse_action_comedy_2024_2025.html"


@pytest.fixture(scope="module")
def filters() -> CatalogFilters:
    return catalog.parse_filters(fixture_text(CATALOG))


# ----------------------------------------------------------------------------- the site's panel
def test_filters_are_read_from_the_panel(filters: CatalogFilters) -> None:
    assert [o.key for o in filters.genres][:4] == ["adventure", "action", "comedy", "everyday"]
    assert len(filters.genres) == 12 and len(filters.types) == 19 and len(filters.years) == 8
    assert filters.label("genre", "action") == "Боевик"
    assert filters.label("type", "mecha") == "Меха" and filters.label("type", "school") == "Школа"
    assert [(o.key, o.label) for o in filters.years][:4] == [
        ("ongoing", "Онгоинг"),
        ("2026", "2026"),
        ("2025", "2025"),
        ("2024", "2024"),
    ]
    assert filters.years[-1] == FilterOption("before2000", "до 2000")
    assert [o.key for o in filters.sorts] == [
        "rating",
        "name",
        "count",
        "date",
        "add",
    ]  # site's «default» = rating
    assert filters.sorts[0].label == "По рейтингу"


def test_filters_round_trip_and_sanitize(filters: CatalogFilters) -> None:
    assert CatalogFilters.from_dict(filters.as_dict()) == filters
    q = browse.parse_query("genre=action,nope;type=school;year=2024,1999;sort=bogus;page=3;q=ab")
    clean = filters.sanitize(q)
    assert clean.genres == ("action",) and clean.types == ("school",) and clean.years == ("2024",)
    assert clean.sort == "rating" and clean.page == 3 and clean.text == "ab"
    assert CatalogFilters().sanitize(q) == q  # nothing known: left alone


def test_parse_filters_fails_loudly_when_the_panel_is_gone() -> None:
    with pytest.raises(ParseError):
        catalog.parse_filters("<html><body>nothing here</body></html>")


async def test_filters_request_is_one_anonymous_get(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/anime/"] = fixture_text(CATALOG)
    found = await catalog.filters(make_client())
    assert len(found.genres) == 12
    assert [(r.method, r.url.path) for r in fake_site.requests] == [("GET", "/anime/")]


# ----------------------------------------------------------------------------- the browse form
def test_browse_path_mirrors_the_sites_script() -> None:
    assert site.browse_path([], [], "default") == "/anime/"
    assert site.browse_path(["action"], [], "rating") == "/anime/action/"
    assert (
        site.browse_path(["action", "comedy"], ["2024", "2015-2023"], "name")
        == "/anime/action-comedy/2024-and-2015-2023/order-by-name/"
    )
    assert site.browse_path([], ["ongoing"], "date") == "/anime/ongoing/order-by-date/"
    for bad in ("../x", "a b", "a/b", ""):
        with pytest.raises(ValueError, match="bad catalogue filter key"):
            site.browse_path([bad], [], "default")
    with pytest.raises(ValueError, match="bad catalogue order"):
        site.browse_path([], [], "x/y")


async def test_browse_posts_the_ajax_form(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/anime/action-comedy/2024-and-2025/order-by-name/"] = fixture_text(BROWSE)
    page = await catalog.browse(
        make_client(), genres=["action", "comedy"], years=["2024", "2025"], sort="name", page=1
    )
    request = fake_site.requests[0]
    assert (
        request.method == "POST" and request.url.path == "/anime/action-comedy/2024-and-2025/order-by-name/"
    )
    assert request.headers["X-Requested-With"] == "XMLHttpRequest"
    assert request.content == b"ajax_load=yes&start_from_page=1&show_search=&anime_of_user="
    assert len(page.items) == 23 and page.page == 1
    assert page.has_next is False  # fewer than 30: the site's own "last page" rule
    first = page.items[0]
    assert (first.slug, first.title, first.year, first.episodes_count) == (
        "mushoku-no-eiyuu",
        "Бесклассовый герой",
        2025,
        12,
    )


async def test_browse_types_share_the_genre_segment_and_text_goes_to_the_search_box(
    fake_site: FakeTransport, make_client
) -> None:
    fake_site.routes["/anime/school/"] = fixture_text("catalog_page1.html")
    page = await catalog.browse(make_client(), types=["school"], text="титаны", page=2)
    request = fake_site.requests[0]
    assert request.url.path == "/anime/school/"
    assert b"start_from_page=2" in request.content and b"show_search=%D1%82%D0%B8%D1%82" in request.content
    assert len(page.items) == 30 and page.has_next is True  # a full page: there may be another


async def test_browse_empty_answer(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/anime/sport/"] = site.SEARCH_EMPTY
    page = await catalog.browse(make_client(), genres=["sport"], page=7)
    assert page.items == [] and page.has_next is False and page.page == 7


async def test_the_site_adapter_passes_the_query_through(
    fake_site: FakeTransport, make_client, tmp_path
) -> None:
    from custom_components.jutsu_tv.core.site import JutsuSite

    fake_site.routes["/anime/"] = fixture_text(CATALOG)
    fake_site.routes["/anime/action/2024/order-by-date/"] = fixture_text(BROWSE)
    adapter = JutsuSite(make_client(), referer="r", user_agent="UA")
    assert len((await adapter.catalog_filters()).genres) == 12
    page = await adapter.browse(browse.parse_query("genre=action;year=2024;sort=date;page=1"))
    assert len(page.items) == 23
    assert [r.url.path for r in fake_site.requests] == ["/anime/", "/anime/action/2024/order-by-date/"]


def test_cards_carry_year_counts_and_kind() -> None:
    cards = catalog.parse_catalog_cards(fixture_text(CATALOG))
    aot = cards[0]
    assert (aot.slug, aot.year, aot.episodes_count, aot.films_count, aot.seasons_count) == (
        "shingekii-no-kyojin",
        2013,
        89,
        2,
        4,
    )
    assert (
        aot.kind == "tv" and aot.ongoing is False and aot.poster_url.endswith("anime_shingeki-no-kyojin.jpg")
    )
    onepiece = next(
        c
        for c in catalog.parse_catalog_cards(fixture_text("search_ajax_van_pis.html"))
        if c.slug == "oneepiece"
    )
    assert onepiece.ongoing is True and onepiece.year == 1999
    films_only = '<div class="all_anime_global" id="anime_fs_9"><a href="/x-film/"><div class="aaname">Фильм</div><div class="aailines">\n1 фильм\n</div><span class="the_invis">'
    (card,) = catalog.parse_catalog_cards(films_only)
    assert card.kind == "film" and card.episodes_count is None and card.year is None


# ----------------------------------------------------------------------------- the query string
def test_query_round_trip_and_defaults() -> None:
    q = browse.parse_query("genre=isekai,action;type=tv;year=2024;sort=rating")
    assert (q.genres, q.types, q.years, q.sort, q.page) == (
        ("isekai", "action"),
        ("tv",),
        ("2024",),
        "rating",
        1,
    )
    assert (
        q.canonical() == "genre=isekai,action;type=tv;year=2024"
    )  # the default order and page 1 are implicit
    assert browse.parse_query(q.canonical()) == q
    assert browse.parse_query("") == CatalogQuery() and CatalogQuery().canonical() == ""
    full = browse.parse_query("year=2015-2023;sort=name;page=3;q=ab;junk;x=y;genre=,,A, a ,B C")
    assert full.canonical() == "genre=a;year=2015-2023;sort=name;page=3;q=ab"
    assert browse.parse_query("page=zero").page == 1 and browse.parse_query("page=0").page == 1
    assert browse.clean_text("a;b=c   d" + "x" * 80).startswith("a b c d")
    assert CatalogQuery(genres=("a",)).filtered and not CatalogQuery(sort="name").filtered


TOGGLE_CASES = [
    ("", "genre", "action", "genre=action"),
    ("genre=action", "genre", "comedy", "genre=action,comedy"),
    ("genre=action,comedy", "genre", "action", "genre=comedy"),
    ("genre=action", "genre", "action", ""),
    ("genre=action;year=2024", "type", "mecha", "genre=action;type=mecha;year=2024"),
    ("type=mecha;year=2024", "year", "2024", "type=mecha"),
    ("year=2024", "year", "2015-2023", "year=2024,2015-2023"),
    ("genre=action", "sort", "name", "genre=action;sort=name"),
    ("genre=action;sort=name", "sort", "name", "genre=action"),  # tapping the active order clears it
    ("genre=action;sort=name", "sort", "count", "genre=action;sort=count"),
    ("genre=action;page=3", "genre", "comedy", "genre=action,comedy"),  # a new filter starts on page 1
    ("genre=action", "page", "2", "genre=action;page=2"),
    ("genre=action;page=2", "page", "1", "genre=action"),
    ("genre=action;page=2", "page", "x", "genre=action;page=2"),
    ("genre=action;sort=name;q=ab", "reset", "", ""),
    ("genre=action", "genre", "Bad Key", "genre=action"),
    ("genre=action", "nonsense", "x", "genre=action"),
]


@pytest.mark.parametrize(("query", "kind", "key", "expected"), TOGGLE_CASES)
def test_toggle(query: str, kind: str, key: str, expected: str) -> None:
    assert browse.toggle(query, kind, key) == expected


# ----------------------------------------------------------------------------- words → filters
@pytest.mark.parametrize(
    ("text", "canonical"),
    [
        ("исекай", "q=исекай"),
        ("2024 сериалы", "year=2024"),
        ("боевик", "genre=action"),
        ("боевики и комедии 2025", "genre=action,comedy;year=2025"),
        ("фентези", "genre=fantasy"),
        ("меха", "type=mecha"),
        ("школа 2018", "type=school;year=2015-2023"),
        ("до 2000", "year=before2000"),
        ("2005 аниме", "year=2000-2007"),
        ("онгоинг по алфавиту", "year=ongoing;sort=name"),
        ("фэнтези по количеству серий", "genre=fantasy;sort=count"),
        ("по дате добавления", "sort=add"),
        ("лучшие", ""),
        ("боевые искусства", "type=fighting"),
        ("action school", "genre=action;type=school"),
        ("", ""),
    ],
)
def test_resolve_words(filters: CatalogFilters, text: str, canonical: str) -> None:
    assert browse.resolve_words(text, filters).canonical() == canonical


def test_describe(filters: CatalogFilters) -> None:
    q = browse.parse_query("genre=action;type=school;year=2024;q=ab")
    assert browse.describe(q, filters) == "Боевик, Школа, 2024, «ab»"
