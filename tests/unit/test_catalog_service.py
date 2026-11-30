"""The catalogue through the service — filters once a day, one site request per query and hour, local marks,
the sensors and the Telegram pages."""

from __future__ import annotations

import pytest

from custom_components.jutsu_tv.core import commands
from custom_components.jutsu_tv.core.browse import CatalogCard, CatalogFilters, FilterOption, parse_query
from custom_components.jutsu_tv.core.lists import parse_callback
from custom_components.jutsu_tv.core.models import Anime
from custom_components.jutsu_tv.core.service import Service
from custom_components.jutsu_tv.fakes import FakeClock, FakeNotifier, FakeSite
from custom_components.jutsu_tv.i18n import t

FILTERS_ENTITY = "catalog_filters"
RESULTS_ENTITY = "catalog_results"


def texts(keyboard):
    return [[b[0] for b in row] for row in keyboard]


def datas(keyboard):
    return [[b[1] for b in row] for row in keyboard]


def calls(site: FakeSite, name: str) -> list:
    return [c for c in site.calls if c[0] == name]


@pytest.fixture
def crowded(site: FakeSite) -> FakeSite:
    """Twelve more titles on top of the demo three, A-Z: «Аниме 01» … «Аниме 12»; the even ones are action."""
    for i in range(1, 13):
        slug = f"filler-{i:02d}"
        site.catalogue.append(
            Anime(slug, f"Аниме {i:02d}", f"Filler {i}", poster_url=f"https://x.invalid/{slug}.jpg")
        )
        site.tags[slug] = {"action", "2024"} if i % 2 == 0 else {"comedy", "2015-2023"}
        site.years[slug] = 2024 if i % 2 == 0 else 2018
    site.tags["onepiece"] = {"adventure", "action"}
    site.years["onepiece"] = 1999
    return site


# ----------------------------------------------------------------------------- filters
async def test_filters_are_read_once_a_day_and_pushed(
    service: Service, site: FakeSite, notifier: FakeNotifier, clock: FakeClock
) -> None:
    assert service.catalog_filters_due()
    first = await service.catalog_filters()
    assert [o.key for o in first.genres][:2] == ["adventure", "action"]
    pushed = notifier.states[-1]["entities"][FILTERS_ENTITY]
    assert pushed["state"] == 4 + 2 + 4
    assert pushed["attributes"]["genres"][1] == {"key": "action", "label": "Боевик"}
    assert pushed["attributes"]["sorts"][0] == {"key": "rating", "label": "По рейтингу"}
    await service.catalog_filters()
    assert len(calls(site, "catalog_filters")) == 1 and not service.catalog_filters_due()
    clock.now += 86400 - 100  # a pass that comes a few minutes early still refreshes
    assert service.catalog_filters_due()
    clock.now += 100
    await service.catalog_filters()
    assert len(calls(site, "catalog_filters")) == 2


async def test_a_restart_within_the_day_reuses_the_stored_filters(service: Service, site: FakeSite) -> None:
    await service.catalog_filters()
    service._cat_filters = service._cat_filters_at = None  # what a restart forgets
    again = await service.catalog_filters()
    assert again == site.filters and len(calls(site, "catalog_filters")) == 1


async def test_stale_filters_cover_a_site_error(service: Service, site: FakeSite, clock: FakeClock) -> None:
    await service.catalog_filters()
    clock.now += 2 * 86400
    site.down = True
    stale = await service.catalog_filters()
    assert stale == site.filters and service.last_error and "fake site down" in service.last_error
    await service.catalog_filters()
    assert len(calls(site, "catalog_filters")) == 2  # the failed read counts; not asked again for a while
    # nothing stored and the site down: the error reaches the caller
    service._cat_filters = service._cat_filters_at = None
    await service.repo.set_setting("catalog.filters", None)
    with pytest.raises(Exception, match="fake site down"):
        await service.catalog_filters()


# ----------------------------------------------------------------------------- browse
async def test_browse_filters_the_site_and_caches_for_an_hour(
    service: Service, crowded: FakeSite, clock: FakeClock
) -> None:
    result = await service.catalog_browse(parse_query("genre=action;year=2024"))
    assert result["query"] == "genre=action;year=2024" and result["page"] == 1
    assert [i["title"] for i in result["items"]] == [f"Аниме {n:02d}" for n in (2, 4, 6, 8, 10, 12)]
    first = result["items"][0]
    assert first["year"] == 2024 and first["blurb"] == "2024" and first["known"] is False
    assert first["poster"].endswith("/poster/filler-02") and service.proxy.image_url("filler-02")
    assert (first["seasons"], first["current"], first["watching"], first["following"]) == (
        [],
        None,
        False,
        False,
    )
    await service.catalog_browse(parse_query("genre=action;year=2024"))
    assert len(calls(crowded, "browse")) == 1
    clock.now += 3599
    await service.catalog_browse(parse_query("genre=action;year=2024"))
    assert len(calls(crowded, "browse")) == 1
    clock.now += 2
    await service.catalog_browse(parse_query("genre=action;year=2024"))
    assert len(calls(crowded, "browse")) == 2
    # unknown keys are dropped before the site is asked; the same selection shares the cache entry
    again = await service.catalog_browse(parse_query("genre=action,nope;year=2024;sort=bogus"))
    assert again["query"] == "genre=action;year=2024" and len(calls(crowded, "browse")) == 2


async def test_browse_marks_what_the_account_knows(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    naruto = next(a for a in site.catalogue if a.slug == "naruto")
    await service.repo.upsert_anime(naruto)
    await service.repo.mark_watched(naruto.episodes()[0].id)
    await service.repo.add_follow("naruto")
    items = (await service.catalog_browse(parse_query("")))["items"]
    by_slug = {i["slug"]: i for i in items}
    assert by_slug["naruto"]["known"] and by_slug["naruto"]["following"] and by_slug["naruto"]["watching"]
    assert by_slug["naruto"]["seasons"] == [{"label": "Серии", "count": 3, "watched": 1}]
    assert by_slug["naruto"]["current"]["episode_label"] == "2 серия"
    assert not by_slug["onepiece"]["known"] and by_slug["onepiece"]["seasons"] == []


async def test_blurb_lines() -> None:
    from custom_components.jutsu_tv.core.catalog_service import _blurb

    assert (
        _blurb(CatalogCard("a", "A", year=2013, episodes_count=89, ongoing=True))
        == "2013 · 89 серий · онгоинг"
    )
    assert _blurb(CatalogCard("a", "A", films_count=2, kind="film")) == "2 фильм."
    assert _blurb(CatalogCard("a", "A")) == ""


# ----------------------------------------------------------------------------- HA push
async def test_query_pushes_the_results_sensor(
    service: Service, crowded: FakeSite, notifier: FakeNotifier
) -> None:
    result = await service.catalog_query("genre=comedy;year=2015-2023;page=1;sort=count")
    assert result["q"] == "genre=comedy;year=2015-2023;page=1;sort=count" and len(result["items"]) == 6
    payload = notifier.states[-1]["entities"][RESULTS_ENTITY]
    assert payload["state"] == 6
    attrs = payload["attributes"]
    assert attrs["query"] == "genre=comedy;year=2015-2023;page=1;sort=count"  # echoed exactly as HA sent it
    assert (attrs["page"], attrs["has_next"]) == (1, False) and "error" not in attrs
    tile = attrs["items"][0]
    assert set(tile) <= {
        "slug",
        "title",
        "poster",
        "blurb",
        "rating",
        "following",
        "seasons",
        "current",
        "watching",
        "poster_https",  # the upstream artwork for the panel over HTTPS (Service.with_https_images)
        "banner_https",
    }
    assert tile["title"] == "Аниме 01" and tile["blurb"] == "2018"
    assert tile["rating"] is None  # no AniList row for it: no ★ badge


async def test_catalogue_tiles_carry_the_anilist_rating(service: Service, crowded: FakeSite) -> None:
    from custom_components.jutsu_tv.artwork.models import AnimeMeta

    first = (await service.catalog_browse(parse_query("genre=comedy;year=2015-2023;sort=count")))["items"][0]
    await service.repo.set_meta(first["slug"], AnimeMeta(anilist_id=1, average_score=87, genres=["Comedy"]))
    service._cat_cache.clear()
    again = (await service.catalog_browse(parse_query("genre=comedy;year=2015-2023;sort=count")))["items"][0]
    assert again["slug"] == first["slug"] and again["rating"] == 8.7 and again["genres"] == ["Comedy"]


async def test_query_survives_a_site_error(
    service: Service, crowded: FakeSite, notifier: FakeNotifier
) -> None:
    await service.catalog_filters()
    crowded.down = True
    result = await service.catalog_query("genre=action")
    assert result["error"] and result["items"] == []
    attrs = notifier.states[-1]["entities"][RESULTS_ENTITY]["attributes"]
    assert attrs["error"] is True and attrs["items"] == [] and attrs["query"] == "genre=action"


async def test_a_long_page_is_cut_to_the_attribute_budget(
    service: Service, site: FakeSite, notifier: FakeNotifier
) -> None:
    for i in range(30):
        site.catalogue.append(
            Anime(f"long-{i:02d}", f"Очень длинное название номер {i} " * 6, poster_url="https://x/y.jpg")
        )
    await service.catalog_query("")
    attrs = notifier.states[-1]["entities"][RESULTS_ENTITY]["attributes"]
    assert 0 < len(attrs["items"]) <= 30


# ----------------------------------------------------------------------------- Telegram
def test_commands_parse() -> None:
    parse = commands.parse
    assert (parse("каталог исекай").kind, parse("каталог исекай").query) == ("catalog", "исекай")
    assert (parse("Каталог 2024 сериалы").kind, parse("Каталог 2024 сериалы").query) == (
        "catalog",
        "2024 сериалы",
    )
    assert (parse("каталог аниме").kind, parse("каталог аниме").query) == ("catalog", None)
    assert parse("жанры").kind == "genres" and parse("категории").kind == "genres"
    assert (parse("жанр боевик").kind, parse("жанр боевик").query) == ("catalog", "боевик")
    assert parse("catalogue action").query == "action"
    assert parse("смотри каталог").kind == "play"  # an anime named «каталог» is still playable


async def test_catalog_command_pages_of_five(service: Service, crowded: FakeSite) -> None:
    service.parse = commands.parse
    r = await service.command("каталог боевик 2024", "c1", "telegram")
    assert r.ok and r.data["list"] and not r.edit
    lines = r.text.splitlines()
    assert lines[0] == "Каталог: Боевик, 2024 · По рейтингу · стр. 1"
    assert lines[1] == "1. Аниме 02 — 2024" and len(lines) == 6  # five titles
    assert texts(r.keyboard)[0] == ["▶ Аниме 02", "ℹ подробнее"]
    assert datas(r.keyboard)[0] == ["cat:w:filler-02", "cat:i:filler-02"]
    nav = r.keyboard[-1]
    assert [b[0] for b in nav] == ["стр. 1", "ещё ▶"] and nav[0][1] == "cat:n"
    qid = nav[1][1].split(":")[2]
    assert nav[1][1] == f"cat:p:{qid}:1"
    assert all(len(b[1].encode()) <= 64 for row in r.keyboard for b in row)

    second = await service.callback(nav[1][1], "c1", 77)
    assert (
        second.ok and second.edit and second.text.startswith("Каталог: Боевик, 2024 · По рейтингу · стр. 2")
    )
    assert second.text.splitlines()[1] == "6. Аниме 12 — 2024"
    assert [b[0] for b in second.keyboard[-1]] == ["◀ назад", "стр. 2"]  # the last page: no «ещё»
    back = await service.callback(second.keyboard[-1][0][1], "c1", 77)
    assert back.text == r.text and back.edit
    assert len(calls(crowded, "browse")) == 1  # all three views came from one site page


async def test_catalog_command_pages_across_site_pages(service: Service, site: FakeSite) -> None:
    for i in range(40):
        site.catalogue.append(Anime(f"many-{i:02d}", f"Много {i:02d}", poster_url="https://x/y.jpg"))
    r = await service.catalog_command("", "c1")
    assert "всё аниме" in r.text.splitlines()[0]
    for index in range(1, 7):  # 5 titles a message: 30 per site page = 6 messages, then the next site page
        assert r.keyboard[-1][-1][0] == "ещё ▶"
        qid = r.keyboard[-1][-1][1].split(":")[2]
        r = await service.callback(f"cat:p:{qid}:{index}", "c1", 1)
    assert r.text.splitlines()[1].startswith("31. ") and len(calls(site, "browse")) == 2
    assert calls(site, "browse")[-1][1] == "page=2"


async def test_catalog_free_text_and_empty(service: Service, crowded: FakeSite) -> None:
    r = await service.catalog_command(
        "аниме 05", "c1"
    )  # «аниме» is filler, «05» goes to the site's search box
    assert (
        "«05»" in r.text.splitlines()[0]
        and r.text.splitlines()[1] == "1. Аниме 05 — 2018"
        and len(r.text.splitlines()) == 2
    )
    none = await service.catalog_command("меха 2025", "c1")
    assert not none.ok and none.text == t("catalog.empty", what="Меха, 2025") and none.keyboard is None


async def test_genres_command_lists_buttons_that_open_a_selection(
    service: Service, crowded: FakeSite
) -> None:
    r = await service.genres_command()
    assert r.ok and r.text == t("catalog.genres_header")
    assert texts(r.keyboard)[0] == ["Приключения", "Боевик", "Комедия"]
    assert datas(r.keyboard)[1] == ["cat:g:fantasy", "cat:g:mecha", "cat:g:school"]  # genres, then themes
    opened = await service.callback("cat:g:action", "c1", 5)
    assert opened.ok and not opened.edit and opened.text.splitlines()[0].startswith("Каталог: Боевик")
    theme = await service.callback("cat:g:school", "c1", 5)
    assert not theme.ok  # nothing tagged «школа» in this catalogue
    assert (await service.callback("cat:g:2024", "c1", 5)).text == t("library.expired")  # not a genre button


async def test_catalog_buttons_watch_and_details(
    service: Service, crowded: FakeSite, clock: FakeClock, players
) -> None:
    watch = await clock.drive(service.callback("cat:w:onepiece", "c1", 9))
    assert watch.ok and "Ван Пис" in watch.text and watch.toast == watch.text
    assert service.tracker.session.episode.anime_slug == "onepiece"
    info = await service.callback("cat:i:naruto", "c1", 9)  # «ℹ подробнее» = the details card
    assert info.ok and not info.edit and info.text.startswith("Наруто (Naruto)\n3 серии")
    assert datas(info.keyboard) == [["lib:w:naruto"], ["lib:1:naruto", "lib:g:naruto:0"]]
    crowded.down = True
    for kind in ("cat:i:unknown-one",):
        down = await service.callback(kind, "c1", 9)
        assert not down.ok and down.toast == down.text == t("error.site_down")


async def test_stale_and_foreign_catalog_buttons(service: Service, crowded: FakeSite) -> None:
    stale = await service.callback("cat:p:deadbeef:1", "c1", 1)
    assert not stale.ok and stale.text == t("library.expired") and stale.toast == t("library.expired")
    noop = await service.callback("cat:n", "c1", 1)
    assert noop.handled and noop.ok and noop.text == ""
    for bad in ("cat:", "cat:x:y", "cat:p:abc", "cat:p:abc:x", "cat:w:"):
        assert not (await service.callback(bad, "c1", 1)).handled, bad
    assert parse_callback("cat:i:naruto").kind == "cat_info"
    assert parse_callback("cat:g:fantasy").key == "fantasy"


async def test_voice_catalogue_goes_to_telegram(
    service: Service, crowded: FakeSite, notifier: FakeNotifier
) -> None:
    service.parse = commands.parse
    r = await service.command("каталог комедия", "c1", "voice")
    assert r.text == t("voice.list_sent") and notifier.keyboards[-1] and "Каталог" in notifier.sent[-1]
    assert notifier.sent_kinds[-1] == "voice_replies" and notifier.chat_ids[-1] is None


async def test_query_ids_survive_a_restart(service: Service, crowded: FakeSite) -> None:
    r = await service.catalog_command("комедия", "c1")
    data = r.keyboard[-1][-1][1]
    service._cat_queries = None  # what a restart forgets; the ids live in a setting
    assert (await service.callback(data, "c1", 3)).ok


# ----------------------------------------------------------------------------- routes


def test_filter_sanitize_keeps_unknown_sorts_out() -> None:
    f = CatalogFilters(sorts=[FilterOption("rating", "r"), FilterOption("name", "n")])
    assert (
        f.sanitize(
            __import__("custom_components.jutsu_tv.core.browse", fromlist=["x"]).parse_query("sort=name")
        ).sort
        == "name"
    )
