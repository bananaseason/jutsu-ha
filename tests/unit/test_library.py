"""core/library.py: seasons/episodes payload, current episode rules, recent, watching, HA items, watched sync."""

from __future__ import annotations

import json

import pytest

from custom_components.jutsu_tv.core import library as lib_mod
from custom_components.jutsu_tv.core.library import Library, analyse, split_groups
from custom_components.jutsu_tv.core.site import LoginExpired
from custom_components.jutsu_tv.db.repo import Repo
from custom_components.jutsu_tv.fakes import FakeClock, FakeSite, demo_catalogue
from custom_components.jutsu_tv.i18n import t
from custom_components.jutsu_tv.jutsu import catalog
from tests.unit.conftest import fixture_text, logged_in_anime_page


def images(anime) -> dict:
    if anime is None:
        return {"poster": None, "banner": None}
    return {
        "poster": f"http://svc/poster/{anime.slug}",
        "banner": f"http://svc/artwork/{anime.slug}?kind=banner",
    }


@pytest.fixture
def lib(repo: Repo) -> Library:
    return Library(repo, images=images)


async def store(repo: Repo, slug: str):
    anime = next(a for a in demo_catalogue() if a.slug == slug)
    await repo.upsert_anime(anime)
    return anime


async def store_oneepiece(repo: Repo, watched: set[int] | None = None):
    page = logged_in_anime_page(fixture_text("anime_oneepiece.html"), watched)
    anime = catalog.parse_anime_page(page, "oneepiece")
    await repo.upsert_anime(anime)
    return anime


# --- seasons ------------------------------------------------------------------------------------------------------


async def test_seasons_numbered_with_marks_progress_and_current(repo: Repo, lib: Library) -> None:
    anime = await store(repo, "frieren")  # 2 seasons x 2 episodes
    s1 = anime.seasons[0]
    await repo.mark_watched(s1.episodes[0].id)
    await repo.set_progress(s1.episodes[1].id, 150, 600)
    seasons = await lib.seasons("frieren")
    assert [(g["key"], g["label"], g["kind"], g["season"], g["count"], g["watched"]) for g in seasons] == [
        ("1", "1 сезон", "season", 1, 2, 1),
        ("2", "2 сезон", "season", 2, 2, 0),
    ]
    first = seasons[0]["episodes"]
    assert first[0] == {
        "id": s1.episodes[0].id,
        "number": 1,
        "label": "1 серия",
        "watched": True,
        "progress_pct": 100,
        "current": False,
    }
    assert first[1]["progress_pct"] == 25 and first[1]["current"] and not first[1]["watched"]
    assert all(not e["current"] for e in seasons[1]["episodes"])
    only = await lib.seasons("frieren", group="2")
    assert [g["key"] for g in only] == ["2"]
    assert await lib.seasons("nope") == []


async def test_arcs_and_films_are_their_own_groups(repo: Repo, lib: Library) -> None:
    anime = await store_oneepiece(repo, set(range(1, 61)))
    seasons = await lib.seasons("oneepiece")
    assert len(seasons) == 51
    assert (seasons[0]["key"], seasons[0]["label"], seasons[0]["kind"], seasons[0]["count"]) == (
        "a0",
        "На заре приключений",
        "arc",
        3,
    )
    assert seasons[0]["watched"] == 3 and seasons[7]["label"] == "Апис" and seasons[7]["watched"] == 7
    films = seasons[-1]
    assert (films["key"], films["label"], films["kind"], films["count"], films["watched"]) == (
        "f",
        t("library.films"),
        "films",
        14,
        0,
    )
    assert films["episodes"][0]["label"] == "фильм 1"
    # episode 61 is the next after the last watched (60): the only "current" in the whole payload
    current = [e for g in seasons for e in g["episodes"] if e["current"]]
    assert [e["number"] for e in current] == [61]
    assert anime.episodes()[60].number == 61


async def test_groups_without_stored_arcs_fall_back_to_one_group(repo: Repo) -> None:
    anime = await store(repo, "onepiece")
    rows = (await repo.episodes_with_progress(["onepiece"]))["onepiece"]
    groups = split_groups(rows, [])
    assert [(g.key, g.label, g.count) for g in groups] == [("a", t("library.episodes"), 5)]
    assert anime.episodes()[0].id == rows[0][0].id


# --- current episode ---------------------------------------------------------------------------------------------------


async def rows_of(repo: Repo, slug: str):
    return (await repo.episodes_with_progress([slug]))[slug]


async def test_current_rules(repo: Repo, clock: FakeClock) -> None:
    anime = await store(repo, "onepiece")
    eps = anime.episodes()
    assert analyse(await rows_of(repo, "onepiece")).current is None  # never started
    await repo.mark_watched(eps[0].id)
    clock.now += 10
    await repo.mark_watched(eps[1].id)
    info = analyse(await rows_of(repo, "onepiece"))
    assert info.current.id == eps[2].id and info.watching and info.watched == 2 and info.total == 5
    clock.now += 10
    await repo.set_progress(eps[3].id, 100, 600)  # the newest activity is an unfinished episode
    assert analyse(await rows_of(repo, "onepiece")).current.id == eps[3].id
    clock.now += 10
    await repo.mark_watched(eps[3].id)  # finished later: back to "after the last watched"
    assert analyse(await rows_of(repo, "onepiece")).current.id == eps[4].id
    live = analyse(await rows_of(repo, "onepiece"), live_episode_id=eps[0].id)
    assert live.current.id == eps[0].id  # the live session wins
    await repo.mark_watched(eps[4].id)
    caught_up = analyse(await rows_of(repo, "onepiece"))
    assert (
        caught_up.current is None and not caught_up.watching and caught_up.watched == 4
    )  # the hole at episode 3 is not "current"


async def test_skipped_episodes_in_the_middle_are_not_current(repo: Repo) -> None:
    anime = await store(repo, "onepiece")
    eps = anime.episodes()
    await repo.mirror_site_watched([eps[0].id, eps[2].id, eps[3].id])  # a hole at episode 2
    info = analyse(await rows_of(repo, "onepiece"))
    assert info.current.id == eps[4].id and info.last_watched_at is None  # site marks carry no time


# --- recent ---------------------------------------------------------------------------------------------------------------


async def test_recent_items_and_resume_target(repo: Repo, lib: Library, clock: FakeClock) -> None:
    one = await store(repo, "onepiece")
    naruto = await store(repo, "naruto")
    await repo.mirror_site_watched([one.episodes()[0].id])
    await repo.set_progress(one.episodes()[1].id, 300, 600)
    clock.now += 60
    await repo.set_progress(naruto.episodes()[2].id, 0, 600, watched=True)  # the last naruto episode
    items = await lib.recent(10)
    assert [i["slug"] for i in items] == ["naruto", "onepiece"]
    n, o = items
    assert n["watched"] and n["progress_pct"] == 100 and n["episode_label"] == "3 серия"
    assert n["resume_episode_id"] == naruto.episodes()[2].id  # nothing after it: stays on the same episode
    assert o["progress_pct"] == 50 and not o["watched"] and o["resume_episode_id"] == one.episodes()[1].id
    assert o["position_s"] == 300 and o["poster"].endswith("/poster/onepiece") and o["watched_at"]
    clock.now += 60
    await repo.mark_watched(one.episodes()[1].id)
    again = (await lib.recent(10))[0]
    assert again["slug"] == "onepiece"  # the mark moved it to the top, resume = the next episode
    assert again["resume_episode_id"] == one.episodes()[2].id
    await repo.set_progress(one.episodes()[2].id, 30, 600)
    assert len(await lib.recent(10, per_anime=False)) == 3
    assert len(await lib.recent(10)) == 2


# --- watching ---------------------------------------------------------------------------------------------------------------


async def test_watching_merges_local_and_site_lists(repo: Repo, lib: Library, clock: FakeClock) -> None:
    one = await store(repo, "onepiece")
    naruto = await store(repo, "naruto")
    done = await store(repo, "frieren")
    await repo.mirror_site_watched([e.id for e in naruto.episodes()[:2]])  # started on the site only
    for e in done.episodes():
        await repo.mirror_site_watched([e.id])  # finished: not "watching"
    await repo.set_progress(one.episodes()[0].id, 200, 600)  # local in-progress
    clock.now += 5
    items = await lib.watching(10)
    assert [(i["slug"], i["source"]) for i in items] == [("onepiece", "local"), ("naruto", "site")]
    assert items[0]["position_s"] == 200 and items[0]["progress_pct"] == 33
    assert items[1]["episode_id"] == naruto.episodes()[2].id and items[1]["progress_pct"] == 0
    site_only = await lib.site_watching_list()
    assert [i["slug"] for i in site_only] == ["onepiece", "naruto"] or {i["slug"] for i in site_only} >= {
        "naruto"
    }
    assert len(await lib.watching(1)) == 1


# --- HA payload --------------------------------------------------------------------------------------------------------------


async def test_items_recent_and_anime_view_carry_rating_and_genres(repo: Repo, lib: Library) -> None:
    from custom_components.jutsu_tv.artwork.models import AnimeMeta

    frieren = await store(repo, "frieren")
    await store(repo, "naruto")
    await repo.add_follow("naruto")
    await repo.set_progress(frieren.episodes()[0].id, 120, 600)
    await repo.set_meta(
        "frieren",
        AnimeMeta(
            anilist_id=1, average_score=91, genres=["Adventure", "Drama", "Fantasy", "Comedy", "Action"]
        ),
    )
    await repo.set_meta("naruto", AnimeMeta(anilist_id=2, average_score=None, mean_score=None))
    items = {i["slug"]: i for i in await lib.items()}
    assert items["frieren"]["rating"] == 9.1 and items["frieren"]["genres"] == [
        "Adventure",
        "Drama",
        "Fantasy",
        "Comedy",
    ]  # at most four genres
    assert items["naruto"]["rating"] is None and items["naruto"]["genres"] == []  # unrated is not 0
    recent = await lib.recent()
    assert recent[0]["slug"] == "frieren" and recent[0]["rating"] == 9.1
    view = await lib.anime_view("frieren")
    # the card prefers the jut.su page's Russian genres (genres, then themes) over AniList's English ones
    assert view["rating"] == 9.1 and view["genres"][0] == "Приключения"


async def test_items_shape_sorting_and_compact_groups(repo: Repo, lib: Library, clock: FakeClock) -> None:
    await store_oneepiece(repo, set(range(1, 11)))
    frieren = await store(repo, "frieren")
    naruto = await store(repo, "naruto")
    await repo.add_follow("naruto")
    await repo.set_progress(frieren.episodes()[0].id, 120, 600)
    items = await lib.items()
    assert [i["slug"] for i in items] == [
        "frieren",
        "oneepiece",
        "naruto",
    ]  # watching (newest first), then the rest
    fr, op, nr = items
    assert set(fr) == {
        "slug",
        "title",
        "title_en",
        "poster",
        "banner",
        "rating",
        "rating_source",
        "genres",
        "seasons",
        "current",
        "watching",
        "following",
        "last_watched_at",
    }
    assert fr["rating"] is None and fr["genres"] == []  # nothing from AniList yet
    assert fr["seasons"] == [
        {"label": "1 сезон", "count": 2, "watched": 0},
        {"label": "2 сезон", "count": 2, "watched": 0},
    ]
    assert fr["current"] == {"episode_label": "1 сезон, 1 серия", "progress_pct": 20} and fr["watching"]
    assert fr["following"] is False and fr["last_watched_at"] and fr["title_en"] == "Frieren"
    assert op["seasons"] == [
        {"label": t("library.episodes"), "count": 1180, "watched": 10},  # all 50 arcs as one group
        {"label": t("library.films"), "count": 14, "watched": 0},
    ]
    assert op["current"] == {"episode_label": "11 серия", "progress_pct": 0} and op["last_watched_at"] is None
    assert nr["following"] is True and nr["current"] is None and not nr["watching"]
    assert naruto.slug == "naruto"
    assert fr["poster"] == "http://svc/poster/frieren"


async def test_items_are_capped_by_count_and_by_attribute_budget(repo: Repo, lib: Library) -> None:
    for slug in ("onepiece", "naruto", "frieren"):
        await store(repo, slug)
        await repo.add_follow(slug)
    assert len(await lib.items(limit=2)) == 2
    full = await lib.items()
    one_item = len(json.dumps(full[:1], ensure_ascii=False))
    trimmed = await lib.items(budget=one_item + 5)
    assert len(trimmed) == 1 and trimmed[0]["slug"] == full[0]["slug"]
    assert await lib.items(budget=1) == []
    assert lib_mod.HA_ITEMS_MAX == 60 and lib_mod.HA_ATTR_BUDGET < 16384


async def test_anime_view_header(repo: Repo, lib: Library) -> None:
    anime = await store(repo, "naruto")
    await repo.mark_watched(anime.episodes()[0].id)
    await repo.add_follow("naruto")
    view = await lib.anime_view("naruto")
    assert view["slug"] == "naruto" and view["following"] and view["watching"]
    assert view["count"] == 3 and view["watched"] == 1
    assert view["current"] == {
        "episode_label": "2 серия",
        "progress_pct": 0,
        "episode_id": anime.episodes()[1].id,
    }
    assert view["seasons"][0]["episodes"][1]["current"]
    assert await lib.anime_view("ghost") is None


# --- sync ---------------------------------------------------------------------------------------------------------------------


async def test_sync_anime_mirrors_marks_and_keeps_local_positions(repo: Repo, lib: Library) -> None:
    site = FakeSite()
    one = next(a for a in site.catalogue if a.slug == "onepiece")
    eps = one.episodes()
    site.watched.update({eps[0].id, eps[1].id, eps[2].id})
    await repo.upsert_anime(one)
    await repo.set_progress(eps[2].id, 400, 600)  # re-watched locally: newer than the site mark
    result = await lib.sync_anime(site, "onepiece")
    assert (result.slug, result.ok, result.marked, result.total) == ("onepiece", True, 2, 5)
    assert (await repo.get_progress(eps[0].id)).watched and (await repo.get_progress(eps[1].id)).watched
    kept = await repo.get_progress(eps[2].id)
    assert not kept.watched and kept.position_s == 400
    assert "onepiece" in await repo.get_sync_state()
    assert (await lib.sync_anime(site, "onepiece")).marked == 0  # nothing new the second time
    site.logged_in = False
    with pytest.raises(LoginExpired):
        await lib.sync_anime(FakeLoggedOut(), "onepiece")


class FakeLoggedOut:
    async def anime(self, slug: str):
        raise LoginExpired("anonymous")


async def test_refresh_mylist_and_sync_candidates_order(repo: Repo, lib: Library, clock: FakeClock) -> None:
    site = FakeSite()
    site.my_list_slugs = {"naruto", "frieren"}
    assert await lib.refresh_mylist(site, 0) == []
    assert sorted(await lib.refresh_mylist(site, 3)) == ["frieren", "naruto"]
    assert await repo.get_mylist() == ["frieren", "naruto"]
    assert ("my_list", 3) in site.calls
    one = await store(repo, "onepiece")
    await repo.add_follow("onepiece")
    await repo.set_progress(one.episodes()[0].id, 100, 600)
    # followed first, then the rest of "my anime" ordered by the oldest sync
    await repo.mark_synced("naruto")
    assert await lib.sync_candidates(10) == ["onepiece", "frieren", "naruto"]
    assert await lib.sync_candidates(1) == ["onepiece"]
    assert await lib.sync_candidates(0) == []
