"""Telegram library flows through the service: «серии», callbacks (paging edits in place), play by episode id,
«недавнее» / «что я смотрю» keyboards, the watched-marks sync and the HA library sensors."""

from __future__ import annotations

import asyncio
from datetime import datetime
from types import SimpleNamespace

from custom_components.jutsu_tv.core.service import Service
from custom_components.jutsu_tv.fakes import FakeClock, FakeNotifier, FakeSite
from custom_components.jutsu_tv.i18n import t


def texts(keyboard):
    return [[b[0] for b in row] for row in keyboard]


def datas(keyboard):
    return [[b[1] for b in row] for row in keyboard]


def episode_of(site: FakeSite, slug: str, n: int, season: int | None = None):
    anime = next(a for a in site.catalogue if a.slug == slug)
    return next(e for e in anime.episodes() if e.number == n and e.season == season)


# --- «серии» ---------------------------------------------------------------------------------------------------------


async def test_episodes_command_offers_seasons_then_pages(service: Service) -> None:
    r = await service.command("серии фрирен", "c1", "telegram")
    assert r.ok and r.keyboard and not r.edit
    assert texts(r.keyboard) == [["1 сезон · 0/2", "2 сезон · 0/2"], ["ℹ подробнее"]]
    assert datas(r.keyboard) == [["lib:s:frieren:1", "lib:s:frieren:2"], ["lib:i:frieren"]]
    assert "Фрирен" in r.text and "сезон" in r.text


async def test_episodes_single_group_goes_straight_to_buttons(service: Service, site: FakeSite) -> None:
    ep = episode_of(site, "naruto", 1)
    await service.repo.upsert_anime(next(a for a in site.catalogue if a.slug == "naruto"))
    await service.repo.mark_watched(ep.id)
    r = await service.episodes("наруто", "c1")
    assert r.keyboard and texts(r.keyboard) == [["✓ 1", "▶ 2", "3"]]  # watched, current (next), plain
    assert datas(r.keyboard)[0][1] == f"play:{episode_of(site, 'naruto', 2).id}"
    assert "серии 1–3 из 3" in r.text and not r.edit


async def test_episodes_without_a_name_uses_the_current_anime(service: Service, clock: FakeClock) -> None:
    r = await service.command("серии", "c1", "telegram")
    assert not r.ok and r.text == t("library.no_anime")
    await clock.drive(service.play("наруто", episode=2))
    r = await service.command("серии", "c1", "telegram")
    assert r.ok and "Наруто" in r.text
    assert texts(r.keyboard)[0] == ["1", "▶ 2", "3"]  # the live episode is the current one
    unknown = await service.command("серии ничего такого", "c1", "telegram")
    assert not unknown.ok


async def test_episodes_voice_sends_the_keyboard_to_telegram(
    service: Service, notifier: FakeNotifier
) -> None:
    r = await service.command("серии наруто", "c1", "voice")
    assert r.text == t("voice.list_sent") and r.keyboard is None
    assert (
        "Наруто" in notifier.sent[-1]
        and notifier.keyboards[-1]
        and notifier.keyboards[-1][0][0][1].startswith("play:")
    )


# --- callbacks ---------------------------------------------------------------------------------------------------------


async def test_callback_group_and_paging_edit_in_place(service: Service, site: FakeSite) -> None:
    for a in site.catalogue:
        await service.repo.upsert_anime(a)
    r = await service.callback("lib:s:frieren:2", "c1", 55)
    assert r.ok and r.edit and "2 сезон" in r.text
    assert texts(r.keyboard)[0] == ["1", "2"]
    assert texts(r.keyboard)[-1] == [t("library.btn_groups")] and datas(r.keyboard)[-1] == ["lib:g:frieren:0"]
    back = await service.callback("lib:g:frieren:0", "c1", 55)
    assert back.edit and datas(back.keyboard)[0] == ["lib:s:frieren:1", "lib:s:frieren:2"]
    page = await service.callback("lib:p:frieren:1:0", "c1", 55)
    assert page.edit and "1 сезон" in page.text
    far = await service.callback(
        "lib:p:frieren:1:9", "c1", 55
    )  # a page past the end is clamped, not an error
    assert far.ok and far.edit and "серии 1–2 из 2" in far.text


async def test_callback_paging_through_a_long_group(service: Service, site: FakeSite) -> None:
    from custom_components.jutsu_tv.jutsu import catalog
    from tests.unit.conftest import fixture_text, logged_in_anime_page

    page = logged_in_anime_page(
        fixture_text("anime_shingekii-no-kyojin.html"),
        lambda path: "season-1/" in path and int(path.rsplit("-", 1)[1].split(".")[0]) <= 11,
    )
    await service.repo.upsert_anime(catalog.parse_anime_page(page, "shingekii-no-kyojin"))
    first = await service.callback("lib:s:shingekii-no-kyojin:1", "c1", 7)  # season 1: 25 episodes
    assert texts(first.keyboard)[0] == ["✓ 11", "▶ 12", "13", "14", "15"] and first.edit
    # 11 watched -> current = 12 -> the group opens on page 2 (episodes 11-20)
    assert "серии 11–20 из 25" in first.text and "▶ 12" in [b for row in texts(first.keyboard) for b in row]
    assert texts(first.keyboard)[-2] == ["◀ назад", "2/3", "ещё ▶"]
    nxt = await service.callback("lib:p:shingekii-no-kyojin:1:2", "c1", 7)
    assert "серии 21–25 из 25" in nxt.text
    assert texts(nxt.keyboard)[-2] == ["◀ назад", "3/3"] and texts(nxt.keyboard)[-1] == [
        t("library.btn_groups")
    ]
    picker = await service.callback("lib:g:shingekii-no-kyojin:0", "c1", 7)
    assert (
        "✓" not in picker.text and len(picker.keyboard) == 4
    )  # 4 seasons + films in rows of 2, «ℹ подробнее»


async def test_callback_unknown_and_stale(service: Service) -> None:
    assert not (await service.callback("other:data")).handled
    assert not (await service.callback("")).handled
    noop = await service.callback("lib:n", "c1", 1)
    assert noop.handled and noop.text == "" and not noop.edit
    stale = await service.callback("lib:s:gone:1", "c1", 1)
    assert not stale.ok and stale.text == t("library.expired") and stale.toast == t("library.expired")
    assert not stale.edit


async def test_callback_play_starts_the_episode_on_the_current_target(
    service: Service, clock: FakeClock, site: FakeSite, players
) -> None:
    await service.set_settings(target="bedroom")
    ep = episode_of(site, "naruto", 3)
    await service.repo.upsert_anime(next(a for a in site.catalogue if a.slug == "naruto"))
    r = await clock.drive(service.callback(f"play:{ep.id}", "c1", 9))
    assert r.ok and not r.edit and r.keyboard is None
    assert r.text == t("play.episode", title="Наруто", episode="3 серия")
    assert r.toast == t("library.toast_play", episode="3 серия")
    assert players["cast"].url is not None and service.tracker.session.episode.number == 3
    assert service.tracker.session.target == "bedroom"


async def test_play_resumes_an_unfinished_episode_and_errors(
    service: Service, clock: FakeClock, site: FakeSite, players
) -> None:
    ep = episode_of(site, "onepiece", 2)
    await service.repo.upsert_anime(next(a for a in site.catalogue if a.slug == "onepiece"))
    await service.repo.set_progress(ep.id, 200, 600)
    r = await clock.drive(service.play_episode(ep.id))
    assert r.ok and "03:15" in r.text and service.tracker.session.start_s == 195
    await service.stop()
    gone = await clock.drive(service.play_episode(987654))
    assert not gone.ok and gone.text == t("library.episode_missing")
    bad = await clock.drive(service.play_episode(ep.id, target="attic"))
    assert not bad.ok and "attic" in bad.text
    site.gated.add(ep.id)
    gated = await clock.drive(service.callback(f"play:{ep.id}", "c1", 1))
    assert not gated.ok and gated.toast == gated.text == t("error.gated")


# --- recent / watching keyboards --------------------------------------------------------------------------------------------


async def test_recent_command_lists_with_resume_buttons(
    service: Service, clock: FakeClock, site: FakeSite
) -> None:
    assert (await service.command("недавнее", "c1", "telegram")).text == t("recent.empty")
    await clock.drive(service.play("onepiece"))
    await clock.run(70)
    await service.stop()
    await clock.drive(service.play("naruto", episode=2))
    await clock.run(70)
    await service.stop()
    r = await service.command("недавнее", "c1", "telegram")
    assert (
        r.ok
        and r.text.startswith(t("recent.header") + "Наруто — 2 серия (")
        and "Ван Пис — 1 серия (" in r.text
    )
    assert texts(r.keyboard) == [["▶ продолжить: Наруто"], ["▶ продолжить: Ван Пис"]]
    assert datas(r.keyboard)[0] == [f"play:{episode_of(site, 'naruto', 2).id}"]
    assert r.data["list"]


async def test_watching_has_buttons_and_includes_site_only_titles(
    service: Service, clock: FakeClock, site: FakeSite
) -> None:
    await service.repo.upsert_anime(next(a for a in site.catalogue if a.slug == "naruto"))
    await service.repo.mirror_site_watched([episode_of(site, "naruto", 1).id])
    await clock.drive(service.play("onepiece"))
    await clock.run(70)
    await service.stop()
    r = await service.watching("c1")
    assert r.text.startswith("1. Ван Пис — 1 серия (") and "2. Наруто — 2 серия" in r.text
    assert texts(r.keyboard) == [["▶ Ван Пис · 1 серия"], ["▶ Наруто · 2 серия"]]
    picked = await clock.drive(service.pick(2, "c1"))  # the number works for the site-only title as well
    assert picked.ok and service.tracker.session.episode.anime_slug == "naruto"


# --- sync ---------------------------------------------------------------------------------------------------------------------


async def test_sync_anime_and_library(service: Service, site: FakeSite, clock: FakeClock) -> None:
    site.watched.update(e.id for e in next(a for a in site.catalogue if a.slug == "onepiece").episodes()[:3])
    one = await service.sync_anime("onepiece")
    assert one.ok and one.text == t("sync.one", title="Ван Пис", watched=3, total=5, marked=3)
    assert one.data["synced"] == [{"slug": "onepiece", "ok": True, "marked": 0 + 3, "watched": 3, "total": 5}]
    assert not (await service.sync_anime("???")).ok
    site.my_list_slugs = {"naruto"}
    site.watched.add(episode_of(site, "naruto", 1).id)
    await service.repo.add_follow("onepiece")
    r = await service.sync_library()
    assert r.ok and r.text == t("sync.all", count=2, marked=1)
    assert {s["slug"] for s in r.data["synced"]} == {"onepiece", "naruto"}
    assert ("my_list", service.cfg.library.mylist_pages) in site.calls
    assert await service.repo.get_setting("library.last_sync")
    assert (await service.sync_library(max_anime=0)).text == t("sync.nothing")


async def test_sync_is_skipped_while_login_is_required_and_stops_on_expiry(
    service: Service, site: FakeSite
) -> None:
    service.login_required = True
    assert (await service.sync_anime("naruto")).text == t("sync.login")
    assert (await service.sync_library()).text == t("sync.login")
    assert not await service.library_sync_due()
    service.login_required = False
    await service.repo.upsert_anime(next(a for a in site.catalogue if a.slug == "naruto"))
    await service.repo.add_follow("naruto")
    site.logged_in = False
    r = await service.sync_library()
    assert not r.ok  # LoginExpired -> the usual login-required reply
    site.logged_in = True
    site.down = True
    service.login_required = False
    r = await service.sync_library()
    assert r.ok and r.data["synced"][0]["ok"] is False  # one dead page does not abort the run


async def test_sync_due_once_per_local_day(service: Service) -> None:
    service.cfg.library.sync_time = "00:00"
    assert await service.library_sync_due()
    await service.sync_library()
    assert not await service.library_sync_due()  # done today
    await service.repo.set_setting("library.last_sync", "2000-01-01")
    assert await service.library_sync_due()  # a new day
    service._wall = lambda: datetime(2026, 10, 24, 3, 59).astimezone()  # local time, before the sync time
    service.cfg.library.sync_time = "04:00"
    assert not await service.library_sync_due()
    service._wall = lambda: datetime(2026, 10, 24, 4, 1).astimezone()
    assert await service.library_sync_due()


# --- entity states ---------------------------------------------------------------------------------------------------------------------


async def test_library_sensors_are_pushed_in_the_background(
    service: Service, clock: FakeClock, notifier: FakeNotifier, site: FakeSite
) -> None:
    ents = SimpleNamespace(library="library", recent="recent", now_playing="now_playing")
    service._library_task.cancel()  # the one queued by start() sleeps the default second
    await asyncio.sleep(0)
    service.library_push_delay_s = 0
    await clock.drive(service.play("onepiece"))
    await clock.run(70)
    await service.stop()
    for _ in range(40):
        await asyncio.sleep(0.01)
        if any(ents.library in s.get("entities", {}) for s in notifier.states):
            break
    pushes = [s for s in notifier.states if ents.library in s.get("entities", {})]
    assert pushes, "the library sensor was never pushed"
    lib = pushes[-1]["entities"][ents.library]
    assert lib["state"] == 1 and lib["attributes"]["items"][0]["slug"] == "onepiece"
    assert set(lib["attributes"]) == {"items", "queue", "recommendations", "new_episodes"}
    assert lib["attributes"]["queue"] == [] and "settings" not in pushes[-1]
    rec = pushes[-1]["entities"][ents.recent]
    assert rec["state"] == 1
    assert set(rec["attributes"]["items"][0]) == {
        "slug",
        "title",
        "poster",
        "rating",
        "episode_label",
        "progress_pct",
        "watched_at",
        "poster_https",  # the panel's HTTPS artwork (Service.with_https_images)
        "banner_https",
    }
    main = next(s for s in notifier.states if ents.now_playing in s.get("entities", {}))
    assert ents.library not in main["entities"]  # the playback push stays small and fast


# --- «★ 8.7» in the Telegram lists ------------------------------------------------------------------------------------------


async def test_telegram_lists_show_the_rating_when_known(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    from custom_components.jutsu_tv.artwork.models import AnimeMeta

    await clock.drive(service.play("наруто", episode=2))
    await clock.run(70)
    await service.stop()
    await service.repo.set_meta("naruto", AnimeMeta(anilist_id=20, average_score=83, genres=["Action"]))
    recent = await service.command("недавнее", "c1", "telegram")
    assert "Наруто" in recent.text and "★ 8.3" in recent.text
    watching = await service.command("что я смотрю", "c1", "telegram")
    assert "★ 8.3" in watching.text
    found = await service.command("найди наруто", "c1", "telegram")
    assert "★ 8.3" in found.text and found.data["items"][0]["rating"] == 8.3
    await service.repo.set_meta("naruto", AnimeMeta(anilist_id=20))  # unrated: no star, no "0.0"
    again = await service.command("недавнее", "c1", "telegram")
    assert "★" not in again.text
