"""Through the service: the account's jut.su home (queue / recommendations / new episodes) as the library's
source, the state payload, play by episode path, the Telegram lists and buttons, refresh triggers."""

from __future__ import annotations

import asyncio

import pytest

from custom_components.jutsu_tv.core.library import HA_NEW_EPISODES_MAX, HA_QUEUE_MAX, HA_RECOMMENDATIONS_MAX
from custom_components.jutsu_tv.core.models import AnimeCard, Home, NewEpisodeItem, QueueItem
from custom_components.jutsu_tv.core.service import HOME_REFRESH_S, Service
from custom_components.jutsu_tv.fakes import FakeClock, FakeNotifier, FakeSite
from custom_components.jutsu_tv.i18n import t
from tests.unit.test_library_service import datas, texts


def q(slug: str, title: str, path: str, label: str, pct: int = 0, **kw) -> QueueItem:
    season = int(path.split("season-")[1].split("/")[0]) if "season-" in path else None
    number = int(path.rsplit("episode-", 1)[1].removesuffix(".html"))
    return QueueItem(
        slug, path, title, label, season, number, f"https://example.invalid/{slug}.jpg", pct, **kw
    )


HOME = Home(
    queue=[
        q("sample-new", "Пример: Новинка", "sample-new/season-2/episode-4.html", "4 серия (2 сезон)", 0),
        q("naruto", "Наруто", "naruto/episode-2.html", "2 серия", 37, pview_id="777", category="8"),
        q("onepiece", "Ван Пис", "onepiece/episode-3.html", "3 серия", 11),
    ],
    recommendations=[
        AnimeCard("sample-rec", "Пример: Рекомендация", "https://example.invalid/rec.jpg", "Герой и мир"),
        AnimeCard("frieren", "Фрирен", "https://example.invalid/frieren.jpg"),
    ],
    new_episodes=[
        NewEpisodeItem(
            "frieren",
            "Фрирен",
            "1 серия (2 сезон)",
            "frieren/season-2/episode-1.html",
            "https://example.invalid/preview.jpg",
        ),
        NewEpisodeItem(
            "naruto", "Наруто", "3 серия", "naruto/episode-3.html", "https://example.invalid/p2.jpg"
        ),
    ],
)


async def with_home(service: Service, site: FakeSite, home: Home = HOME) -> Home:
    site.home_page = home
    return await service.refresh_home()


# --- the library reads the site's home ----------------------------------------------------------------------------------


async def test_watching_is_the_real_queue_in_site_order(service: Service, site: FakeSite) -> None:
    assert await service.library.watching() == []  # nothing yet: the old derivation has nothing either
    await with_home(service, site)
    items = await service.library.watching()
    assert [i["slug"] for i in items] == ["sample-new", "naruto", "onepiece"]
    first = items[0]
    assert first["source"] == "queue" and first["episode_path"] == "sample-new/season-2/episode-4.html"
    assert (first["season"], first["episode"], first["episode_label"]) == (2, 4, "4 серия (2 сезон)")
    assert first["poster"] == "http://127.0.0.1:8123/poster/sample-new" and first["episode_id"] is None
    assert items[1]["progress_pct"] == 37


async def test_watching_falls_back_to_the_derived_list_when_the_site_gave_nothing(
    service: Service, site: FakeSite
) -> None:
    await service.repo.upsert_anime(next(a for a in site.catalogue if a.slug == "naruto"))
    naruto = next(a for a in site.catalogue if a.slug == "naruto")
    await service.repo.mirror_site_watched([naruto.episodes()[0].id])
    await with_home(service, site, Home())
    items = await service.library.watching()
    assert [(i["slug"], i["source"]) for i in items] == [("naruto", "site")]


async def test_refresh_creates_minimal_rows_and_registers_posters(service: Service, site: FakeSite) -> None:
    assert await service.repo.get_anime("sample-new", with_episodes=False) is None
    await with_home(service, site)
    row = await service.repo.get_anime("sample-new", with_episodes=False)
    assert row is not None and row.title == "Пример: Новинка" and row.poster_url.endswith("sample-new.jpg")
    assert not await service.repo.list_episodes("sample-new")  # filled in on demand by anime(slug)
    assert service.proxy.image_url("sample-new") == "https://example.invalid/sample-new.jpg"
    assert service.proxy.image_url("sample-rec") == "https://example.invalid/rec.jpg"
    assert "sample-new" not in await service.repo.library_slugs()  # a queue entry is not "in the library"
    known = await service.repo.get_anime("naruto", with_episodes=False)
    assert known is None or known.title == "Наруто"  # existing rows are never overwritten
    service.proxy.register_artwork("sample-new", "https://anilist.invalid/cover.jpg", None)
    await service.refresh_home()
    assert (
        service.proxy.image_url("sample-new") == "https://anilist.invalid/cover.jpg"
    )  # a better cover stays


async def test_anonymous_page_keeps_the_previous_copy(service: Service, site: FakeSite) -> None:
    await with_home(service, site)
    site.logged_in = False
    assert (await service.refresh_home()).queue[0].slug == "sample-new"
    assert len(service.home.queue) == 3


async def test_a_logged_in_empty_queue_replaces_the_copy(service: Service, site: FakeSite) -> None:
    await with_home(service, site)
    await with_home(service, site, Home(recommendations=HOME.recommendations))
    assert service.home.queue == [] and len(service.home.recommendations) == 2


async def test_home_due_every_30_minutes(service: Service, site: FakeSite, clock: FakeClock) -> None:
    assert service.home_due()  # never read
    await with_home(service, site)
    assert not service.home_due()
    clock.now += HOME_REFRESH_S - 61
    assert not service.home_due()
    clock.now += 2
    assert service.home_due()
    service.login_required = True
    assert not service.home_due()


async def test_site_error_keeps_the_copy(service: Service, site: FakeSite) -> None:
    await with_home(service, site)
    site.down = True
    assert len((await service.refresh_home()).queue) == 3 and service.last_error


# --- HA payload ------------------------------------------------------------------------------------------------------------


async def test_library_sensor_carries_queue_recommendations_new_episodes(
    service: Service, site: FakeSite, notifier: FakeNotifier
) -> None:
    await with_home(service, site)
    await service.repo.add_follow("naruto")
    notifier.states.clear()
    await service.push_library()
    attrs = notifier.states[-1]["entities"]["library"]["attributes"]
    queue = attrs["queue"]
    assert [i["slug"] for i in queue] == ["sample-new", "naruto", "onepiece"]
    assert set(queue[0]) >= {
        "slug", "title", "title_en", "poster", "banner", "seasons", "current", "watching", "following",
        "last_watched_at", "episode_label", "episode_path", "progress_pct",
    }  # fmt: skip
    assert queue[1]["current"] == {"episode_label": "2 серия", "progress_pct": 37}
    assert queue[1]["following"] is True and queue[0]["following"] is False
    assert queue[0]["episode_label"] == "4 серия (2 сезон)" and queue[0]["progress_pct"] == 0
    recs = attrs["recommendations"]
    assert [(r["slug"], r["blurb"]) for r in recs] == [("sample-rec", "Герой и мир"), ("frieren", "")]
    assert recs[0]["poster"].endswith("/poster/sample-rec")
    new = attrs["new_episodes"]
    assert [(n["slug"], n["episode_path"]) for n in new] == [
        ("frieren", "frieren/season-2/episode-1.html"),
        ("naruto", "naruto/episode-3.html"),
    ]
    assert new[0]["episode_label"] == "1 серия (2 сезон)" and new[0]["poster"].endswith("/poster/frieren")


async def test_payload_blocks_are_capped(service: Service, site: FakeSite) -> None:
    many = Home(
        queue=[q(f"a{i}", f"A{i}", f"a{i}/episode-1.html", "1 серия") for i in range(HA_QUEUE_MAX + 15)],
        recommendations=[AnimeCard(f"r{i}", f"R{i}") for i in range(HA_RECOMMENDATIONS_MAX + 5)],
        new_episodes=[
            NewEpisodeItem(f"n{i}", f"N{i}", "1 серия", f"n{i}/episode-1.html")
            for i in range(HA_NEW_EPISODES_MAX + 5)
        ],
    )
    await with_home(service, site, many)
    assert len(await service.library.queue_items()) == HA_QUEUE_MAX
    assert len(await service.library.recommendation_items()) == HA_RECOMMENDATIONS_MAX
    assert len(await service.library.new_episode_items()) == HA_NEW_EPISODES_MAX


# --- routes ------------------------------------------------------------------------------------------------------------------


# --- play by episode path ---------------------------------------------------------------------------------------------


async def test_play_episode_path_loads_an_unknown_anime(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    assert await service.repo.get_anime("frieren") is None
    reply = await clock.drive(service.play_episode_path("frieren/season-2/episode-1.html"))
    assert reply.ok and service.tracker.session.episode.path == "frieren/season-2/episode-1.html"
    assert reply.data["toast"].startswith("▶")
    assert ("anime", "frieren") in site.calls and await service.repo.list_episodes("frieren")


async def test_play_episode_path_for_a_minimal_catalogue_row(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    await with_home(service, site, Home(queue=[q("naruto", "Наруто", "naruto/episode-2.html", "2 серия")]))
    # the queue created a minimal row (title + poster, no episode list); playing an exact episode fills it in
    assert not await service.repo.list_episodes("naruto")
    reply = await clock.drive(service.play_episode_path("/naruto/episode-3.html"))
    assert reply.ok and (service.tracker.session.episode.number, service.tracker.session.episode.season) == (
        3,
        None,
    )


async def test_play_episode_path_resumes_the_site_position(
    service: Service, site: FakeSite, clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = site.sources

    async def sources(ep):  # a logged-in episode page carries ``episode_logged_start``
        ep.resume_s, ep.duration_s = 300, 1400
        return await real(ep)

    monkeypatch.setattr(site, "sources", sources)
    reply = await clock.drive(service.play_episode_path("naruto/episode-2.html"))
    assert reply.ok and 0 < service.tracker.session.start_s <= 300


async def test_play_episode_path_unlisted_episode_is_created_from_the_path(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    reply = await clock.drive(service.play_episode_path("naruto/episode-9.html"))  # newer than the site list
    assert reply.ok and service.tracker.session.episode.number == 9
    assert (await service.repo.get_episode_by_path("naruto/episode-9.html")) is not None


async def test_play_episode_path_errors(service: Service, site: FakeSite, clock: FakeClock) -> None:
    assert not (await service.play_episode_path("../etc/passwd")).ok
    assert not (await service.play_episode_path("naruto/episode-2.html", target="attic")).ok
    site.down = True
    down = await service.play_episode_path("frieren/episode-1.html")
    assert not down.ok and down.text == t("error.site_down")


# --- Telegram ---------------------------------------------------------------------------------------------------------------------


async def test_watching_command_lists_the_queue_with_three_buttons_each(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    site.home_page = HOME
    r = await service.command("что я смотрю", "c1", "telegram")
    assert r.ok and r.text.startswith("1. Пример: Новинка — 4 серия (2 сезон)  2. Наруто — 2 серия (37%)")
    assert texts(r.keyboard) == [
        ["▶ Пример: Новинка · 4 серия (2 сезон)"], ["✓ просмотрено", "скрыть", "ℹ"],
        ["▶ Наруто · 2 серия"], ["✓ просмотрено", "скрыть", "ℹ"],
        ["▶ Ван Пис · 3 серия"], ["✓ просмотрено", "скрыть", "ℹ"],
    ]  # fmt: skip
    assert datas(r.keyboard)[:2] == [
        ["home:p:sample-new"],
        ["home:w:sample-new", "home:d:sample-new", "lib:i:sample-new"],
    ]
    picked = await clock.drive(service.pick(2, "c1"))  # the number plays that exact episode
    assert picked.ok and service.tracker.session.episode.path == "naruto/episode-2.html"


async def test_queue_buttons_play_watch_hide(service: Service, site: FakeSite, clock: FakeClock) -> None:
    await with_home(service, site)
    play = await clock.drive(service.callback("home:p:naruto", "c1"))
    assert (
        play.ok
        and play.toast.startswith("▶")
        and service.tracker.session.episode.path == "naruto/episode-2.html"
    )
    await service.stop()

    done = await service.callback("home:w:naruto", "c1", 55)
    assert done.ok and done.edit and done.toast == t("watching.done_watched", title="Наруто")
    assert site.next_actions == [("naruto/episode-2.html", "watched")]
    assert "Наруто" not in done.text and "Ван Пис" in done.text  # the list is re-rendered without the entry
    assert [r[0][1] for r in done.keyboard if r[0][1].startswith("home:p:")] == [
        "home:p:sample-new",
        "home:p:onepiece",
    ]

    hidden = await service.callback("home:d:onepiece", "c1", 55)
    assert hidden.ok and hidden.edit and hidden.toast == t("watching.done_hidden", title="Ван Пис")
    assert site.next_actions[-1] == ("onepiece/episode-3.html", "dontshow")
    assert [i.slug for i in service.home.queue] == ["sample-new"]


async def test_queue_action_uses_the_widgets_ids(service: Service, site: FakeSite) -> None:
    seen = []
    real = site.next_action

    async def spy(ep, action):
        seen.append((ep.pview_id, ep.category, ep.number, ep.season))
        await real(ep, action)

    site.next_action = spy  # type: ignore[method-assign]
    await with_home(service, site)
    await service.callback("home:d:naruto", "c1")
    assert seen == [("777", "8", 2, None)]


async def test_queue_buttons_stale_and_errors(service: Service, site: FakeSite) -> None:
    await with_home(service, site)
    stale = await service.callback("home:w:gone", "c1")
    assert not stale.ok and stale.toast == t("library.expired")
    assert not (await service.callback("home:n:gone", "c1")).ok
    site.logged_in = False
    failed = await service.callback("home:d:naruto", "c1")
    assert not failed.ok and failed.toast and not failed.edit
    assert [i.slug for i in service.home.queue] == ["sample-new", "naruto", "onepiece"]
    other = await service.callback("home:x:naruto", "c1")
    assert not other.handled


async def test_new_episodes_lists_the_sites_block(service: Service, site: FakeSite, clock: FakeClock) -> None:
    site.home_page = HOME
    r = await service.command("новые серии", "c1", "telegram")
    assert r.ok and "1. Фрирен — 1 серия (2 сезон)" in r.text and "2. Наруто — 3 серия" in r.text
    assert datas(r.keyboard) == [["home:n:frieren"], ["home:n:naruto"]]
    play = await clock.drive(service.callback("home:n:naruto", "c1"))
    assert play.ok and service.tracker.session.episode.path == "naruto/episode-3.html"
    site.home_page = Home()
    service._home_at = None
    again = await service.new_episodes("c1")  # the block is gone: the followed-anime notifications remain
    assert again.text == t("new.empty") and not again.keyboard


# --- refresh triggers --------------------------------------------------------------------------------------------------------------


async def test_playback_stop_and_advance_refresh_the_home(
    service: Service, site: FakeSite, clock: FakeClock
) -> None:
    service.home_after_play_delay_s = 0
    await with_home(service, site, Home())
    await clock.drive(service.play("onepiece"))
    await clock.run(70)
    before = sum(1 for c in site.calls if c[0] == "home")
    site.home_page = Home(queue=[HOME.queue[1]])
    await service.stop()
    for _ in range(50):
        await asyncio.sleep(0.01)
        await clock.run(0)
        if [i.slug for i in service.home.queue] == ["naruto"]:
            break
    assert sum(1 for c in site.calls if c[0] == "home") > before
    assert [i.slug for i in service.home.queue] == [
        "naruto"
    ]  # the queue moved without waiting for the heartbeat


async def test_home_blocks_carry_rating_and_genres_from_the_cache(service: Service, site: FakeSite) -> None:
    from custom_components.jutsu_tv.artwork.models import AnimeMeta

    await with_home(service, site)
    await service.repo.set_meta(
        "naruto", AnimeMeta(anilist_id=20, average_score=83, genres=["Action", "Comedy"])
    )
    await service.repo.set_meta("frieren", AnimeMeta(anilist_id=1, average_score=91, genres=["Fantasy"]))
    queue = {i["slug"]: i for i in await service.library.queue_items()}
    assert queue["naruto"]["rating"] == 8.3 and queue["naruto"]["genres"] == ["Action", "Comedy"]
    assert queue["onepiece"]["rating"] is None and queue["onepiece"]["genres"] == []
    recs = {i["slug"]: i for i in await service.library.recommendation_items()}
    assert recs["frieren"]["rating"] == 9.1 and recs["sample-rec"]["rating"] is None
    new = {i["slug"]: i for i in await service.library.new_episode_items()}
    assert new["frieren"]["rating"] == 9.1 and new["naruto"]["rating"] == 8.3
    watching = await service.library.watching()
    assert next(i for i in watching if i["slug"] == "naruto")["rating"] == 8.3
