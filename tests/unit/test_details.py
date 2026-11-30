"""The details card: one tap on a tile opens the anime's card — full titles, «★ 8.7 · 2024 · 24 серии ·
Онгоинг», genres, the jut.su description — before anything plays; Telegram «ℹ подробнее» sends the same facts."""

from __future__ import annotations

from custom_components.jutsu_tv.artwork.models import AnimeMeta
from custom_components.jutsu_tv.core.details import details_fields, details_text, facts_line
from custom_components.jutsu_tv.core.models import Anime, AnimeDetails, Home, QueueItem, Tag
from custom_components.jutsu_tv.core.service import Service
from custom_components.jutsu_tv.fakes import FakeClock, FakeNotifier, FakeSite
from custom_components.jutsu_tv.i18n import t

SELECTED = "selected_anime"


def last_entity(notifier: FakeNotifier, entity: str) -> dict:
    return next(s["entities"][entity] for s in reversed(notifier.states) if entity in s.get("entities", {}))


def datas(keyboard):
    return [[b[1] for b in row] for row in keyboard]


def page_reads(site: FakeSite, slug: str) -> int:
    return sum(1 for c in site.calls if c == ("anime", slug))


# --- pure facts -------------------------------------------------------------------------------------------------------
def test_jutsu_text_wins_anilist_fills_the_gaps() -> None:
    anime = Anime("x", "Икс", "X", episode_count=24)
    page = AnimeDetails(
        description="Русское описание.",
        genres=[Tag("action", "боевик")],
        themes=[Tag("school", "школа")],
        years=[2024],
        original_title="Ekkusu",
        age_rating=16,
        site_rating=8.2,
        ongoing=True,
    )
    meta = AnimeMeta(
        average_score=87, genres=["Action"], season_year=2023, status="FINISHED", description="EN."
    )
    f = details_fields(anime, page, meta)
    assert (f["rating"], f["year"], f["episodes_count"], f["status"]) == (8.7, 2024, 24, "ongoing")
    assert f["genres"] == ["Боевик", "Школа"] and f["description"] == "Русское описание."
    assert (f["description_lang"], f["title_orig"], f["age_rating"]) == ("ru", "Ekkusu", "16+")
    assert f["facts"] == "★ 8.7 · 2024 · 24 серии · Онгоинг"
    # the page was never read: AniList's English facts; no AniList score: the site's own rating
    only_meta = details_fields(Anime("x", "Икс"), None, meta)
    assert (only_meta["genres"], only_meta["description"], only_meta["description_lang"]) == (
        ["Action"],
        "EN.",
        "en",
    )
    assert (only_meta["status"], only_meta["year"], only_meta["rating"]) == ("finished", 2023, 8.7)
    assert details_fields(anime, page, None)["rating"] == 8.2
    assert details_fields(None, None, None)["facts"] == ""
    assert facts_line({"episodes_count": 1, "status": "finished"}) == "1 серия · Завершён"
    assert facts_line({"rating": 9, "episodes_count": 1180}) == "★ 9.0 · 1180 серий"


def test_long_descriptions_are_cut_on_a_word() -> None:
    page = AnimeDetails(description="слово " * 400)
    text = details_fields(None, page, None)["description"]
    assert len(text) <= 1500 and text.endswith("слово…")
    view = {"slug": "x", "title": "Икс", "description": "длинно " * 200, "count": 3, "watched": 1}
    msg = details_text(view)
    assert msg.splitlines()[0] == "Икс" and "Просмотрено 1 из 3" in msg and len(msg) < 800


# --- dashboard: POST /library/select ---------------------------------------------------------------------------------
async def test_select_pushes_the_card_with_one_page_read(
    service: Service, notifier: FakeNotifier, site: FakeSite
) -> None:
    r = await service.select_anime("onepiece")  # never stored: the page is read once (episodes, marks, facts)
    assert r == {"ok": True, "slug": "onepiece"} and page_reads(site, "onepiece") == 1
    attrs = last_entity(notifier, SELECTED)["attributes"]
    assert (
        attrs["title"] == "Ван Пис"
        and attrs["title_en"] == "One Piece"
        and attrs["title_orig"] == "One Piece"
    )
    assert attrs["facts"] == "★ 8.7 · 1999 · 5 серий · Онгоинг"
    assert (attrs["rating"], attrs["year"], attrs["episodes_count"], attrs["status"]) == (
        8.7,
        1999,
        5,
        "ongoing",
    )
    assert attrs["genres"] == ["Приключения", "Боевик", "Комедия", "Сёнен"] and attrs["age_rating"] == "16+"
    assert attrs["description"].startswith("Монки Д. Луффи") and attrs["description_lang"] == "ru"
    assert attrs["first_episode_id"] == attrs["seasons"][0]["episodes"][0]["id"]
    assert attrs["resume"] is None  # never started: «▶» starts it
    assert "onepiece" in await service.repo.get_sync_state()
    await service.select_anime("onepiece")  # fresh facts: no second read
    assert page_reads(site, "onepiece") == 1


async def test_queue_tile_card_continues_that_exact_episode(
    service: Service, notifier: FakeNotifier, site: FakeSite
) -> None:
    path = "naruto/episode-2.html"
    service._home = Home(queue=[QueueItem("naruto", path, "Наруто", "2 серия", progress_pct=37)])
    await service.select_anime("naruto", path)
    attrs = last_entity(notifier, SELECTED)["attributes"]
    assert attrs["resume"] == {"episode_path": path, "episode_label": "2 серия"}
    assert await service.repo.get_setting("library.selected_path") == path
    # a path of another anime (or garbage) is ignored; the current episode is the fallback
    await service.select_anime("onepiece", "naruto/episode-2.html")
    assert last_entity(notifier, SELECTED)["attributes"]["resume"] is None
    await service.select_anime("naruto", "../../etc/passwd")
    assert service._selected_path is None
    # the path survives a restart and the background re-push keeps it
    await service.select_anime("naruto", path)
    service._selected_path = None
    await service.start()
    await service.push_library()
    assert last_entity(notifier, SELECTED)["attributes"]["resume"]["episode_path"] == path


async def test_week_old_facts_are_read_again(
    service: Service, notifier: FakeNotifier, site: FakeSite, clock: FakeClock
) -> None:
    await service.select_anime("frieren")
    assert page_reads(site, "frieren") == 1
    clock.advance(8 * 86400)
    await service.select_anime("frieren")
    assert page_reads(site, "frieren") == 2
    site.down = True  # the site being down never breaks the card: the stored facts are pushed
    clock.advance(8 * 86400)
    assert (await service.select_anime("frieren"))["ok"] is True
    assert last_entity(notifier, SELECTED)["attributes"]["facts"].startswith("★ 9.1 · 2023 · 4 серии")


# --- Telegram «ℹ подробнее» ------------------------------------------------------------------------------------------
async def test_info_callbacks_send_the_card_with_play_buttons(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    for data in ("lib:i:onepiece", "cat:i:onepiece", "rec:info:onepiece"):
        r = await service.callback(data, "c1", 5)
        assert r.ok and not r.edit and r.data["list"] is True, data
        lines = r.text.splitlines()
        assert lines[0] == "Ван Пис (One Piece)" and lines[1] == "★ 8.7 · 1999 · 5 серий · Онгоинг · 16+"
        assert lines[2] == "Жанры: приключения, боевик, комедия, сёнен"
        assert "Монки Д. Луффи" in r.text and "Просмотрено 0 из 5" in r.text
        assert datas(r.keyboard) == [["lib:w:onepiece"], ["lib:1:onepiece", "lib:g:onepiece:0"]]
    first = next(a for a in site.catalogue if a.slug == "onepiece").episodes()[0]
    await service.repo.set_progress(first.id, 600, 1400)  # episode 1 half watched
    card = await service.callback("lib:i:onepiece", "c1", 5)
    assert card.keyboard[0][0][0] == "▶ продолжить · 1 серия"
    resumed = await clock.drive(service.callback("lib:w:onepiece", "c1", 5))
    assert resumed.ok and resumed.toast and service.tracker.session.episode.id == first.id
    player = service.targets["living_room"].players[0]
    opens = [c for c in player.calls if c[0] == "open"]
    assert opens[-1][1][1] > 0  # «продолжить» resumes at the saved position
    await service.stop()
    again = await clock.drive(service.callback("lib:1:onepiece", "c1", 5))
    assert again.ok and service.tracker.session.episode.id == first.id
    assert [c for c in player.calls if c[0] == "open"][-1][1][1] == 0  # «с начала»: 0:00, not the saved 10:00


async def test_info_for_an_unknown_anime_reads_the_site_or_says_it_is_down(
    service: Service, site: FakeSite
) -> None:
    site.down = True
    r = await service.callback("lib:i:frieren", "c1", 5)
    assert not r.ok and r.toast == r.text == t("error.site_down")
    assert (await service.callback("lib:i:", "c1", 5)).handled is False  # malformed: not ours
    for data in ("lib:i:../etc", "lib:w:a/b", "lib:1:Bad Slug"):  # only slugs reach the site
        r = await service.callback(data, "c1", 5)
        assert not r.ok and r.text == t("library.expired"), data


# --- HTTP ------------------------------------------------------------------------------------------------------------
