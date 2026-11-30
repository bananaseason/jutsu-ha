"""Repository: every table, migrations, TTLs and the ordering rules the service relies on."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from custom_components.jutsu_tv.core.models import Episode, PlaybackSession, Source
from custom_components.jutsu_tv.db.repo import MIGRATIONS, Repo
from custom_components.jutsu_tv.fakes import FakeClock, demo_catalogue


async def test_open_file_creates_directories_and_migrates(tmp_path: Path) -> None:
    repo = await Repo.open(tmp_path / "deep" / "state.db")
    assert await repo.migrate() == len(MIGRATIONS)  # idempotent
    await repo.close()
    assert (tmp_path / "deep" / "state.db").exists()


async def test_migration_from_version_1_adds_artwork(tmp_path: Path) -> None:
    import aiosqlite

    from custom_components.jutsu_tv.artwork.models import Artwork

    path = tmp_path / "v1.db"
    async with aiosqlite.connect(path) as db:  # a database created by the first release
        await db.executescript(MIGRATIONS[0].read_text(encoding="utf-8"))
        await db.commit()
    repo = await Repo.open(path)
    assert await repo.migrate() == len(MIGRATIONS)
    art = await repo.set_artwork(Artwork("oneepiece", "https://c/1.jpg", "https://b/1.jpg", "anilist"))
    assert art.fetched_at and (await repo.get_artwork("oneepiece")) == art
    await repo.set_artwork(Artwork("oneepiece", "https://c/2.jpg", None, "kitsu"))
    got = await repo.get_artwork("oneepiece")
    assert got.cover_url == "https://c/2.jpg" and got.banner_url is None and got.source == "kitsu"
    assert await repo.get_artwork("nope") is None
    await repo.close()


async def test_migration_from_version_2_adds_title_alias(tmp_path: Path) -> None:
    import aiosqlite

    path = tmp_path / "v2.db"
    async with aiosqlite.connect(path) as db:  # a database from before the resolver, with data in it
        await db.executescript(MIGRATIONS[0].read_text(encoding="utf-8"))
        await db.executescript(MIGRATIONS[1].read_text(encoding="utf-8"))
        await db.execute("INSERT INTO setting(key, value) VALUES ('autoplay', 'true')")
        await db.commit()
        assert (await (await db.execute("PRAGMA user_version")).fetchone())[0] == 2
    repo = await Repo.open(path)
    assert await repo.migrate() == len(MIGRATIONS)
    assert await repo.get_setting("autoplay") is True  # existing data untouched
    assert await repo.get_alias("ван пис") is None
    await repo.set_alias("ван пис", "onepiece")
    await repo.set_alias("ван пис", "onepiece2", "user")  # replaces
    assert await repo.get_alias("ван пис") == "onepiece2"
    assert await repo.delete_alias("ван пис") and not await repo.delete_alias("ван пис")
    assert await repo.get_alias("ван пис") is None
    await repo.close()


async def test_migration_from_version_3_adds_anime_meta_and_keeps_artwork(tmp_path: Path) -> None:
    import aiosqlite

    from custom_components.jutsu_tv.artwork.models import AnimeMeta, Artwork

    path = tmp_path / "v3.db"
    async with aiosqlite.connect(path) as db:  # a database from before ratings, with an artwork row in it
        for migration in MIGRATIONS[:3]:
            await db.executescript(migration.read_text(encoding="utf-8"))
        await db.execute(
            "INSERT INTO artwork(slug, cover_url, banner_url, source, fetched_at) "
            "VALUES ('oneepiece', 'https://c/1.jpg', NULL, 'anilist', '2030-01-10T00:00:00+00:00')"
        )
        await db.commit()
    repo = await Repo.open(path)
    assert await repo.migrate() == len(MIGRATIONS) == 8
    old = await repo.get_artwork("oneepiece")
    assert old is not None and old.cover_url == "https://c/1.jpg" and old.meta is None  # no scores yet
    meta = AnimeMeta(
        anilist_id=21,
        average_score=88,
        mean_score=87,
        popularity=1000,
        genres=["Action", "Adventure"],
        tags=[{"name": "Shounen", "rank": 96}],
        episodes=None,
        season_year=1999,
        status="RELEASING",
        description="Pirates.",
    )
    await repo.set_artwork(Artwork("oneepiece", "https://c/2.jpg", None, "anilist", meta=meta))
    got = await repo.get_artwork("oneepiece")
    assert got is not None and got.meta is not None and got.meta.rating == 8.8 and got.meta.fetched_at
    assert got.meta.genres == ["Action", "Adventure"] and got.meta.tags == [{"name": "Shounen", "rank": 96}]
    assert (await repo.get_metas(["oneepiece", "nope"])).keys() == {"oneepiece"}
    assert await repo.get_anilist_slug(21) == (False, None, None)
    await repo.set_anilist_slug(21, "oneepiece")
    await repo.set_anilist_slug(99, None)  # looked for, not on jut.su
    assert (await repo.get_anilist_slug(21))[:2] == (True, "oneepiece")
    assert (await repo.get_anilist_slug(99))[:2] == (True, None)
    await repo.close()


async def test_player_ids_come_back_as_the_site_wrote_them(repo: Repo) -> None:
    """``pview_id`` / ``category`` are INTEGER columns: "685" is stored as 685, the Naruto hub's "n942" / "n" as text;
    both are read back as the site's strings (the progress queries send them as they are)."""
    frieren = demo_catalogue()[2]
    await repo.upsert_anime(frieren)
    first, second = (await repo.get_anime("frieren")).episodes()[:2]
    await repo.set_episode_site_ids(first.id, "685", "3")
    await repo.set_episode_site_ids(second.id, "n942", "n")
    a, b = await repo.get_episode(first.id), await repo.get_episode(second.id)
    assert (a.pview_id, a.category, b.pview_id, b.category) == ("685", "3", "n942", "n")


async def test_anime_and_episodes_roundtrip(repo: Repo) -> None:
    frieren = demo_catalogue()[2]
    await repo.upsert_anime(frieren)
    got = await repo.get_anime("frieren")
    assert got is not None and got.title == frieren.title_ru and got.aliases == frieren.aliases
    assert [s.number for s in got.seasons] == [1, 2] and len(got.episodes()) == 4
    assert got.episode_count == 4 and got.updated_at
    assert (await repo.find_episode("frieren", 2, 1)).season == 2
    assert (await repo.find_episode("frieren", None, 2)).season == 1  # first season wins without a season
    assert await repo.find_episode("frieren", 9, 1) is None
    assert await repo.get_anime("nope") is None
    assert [a.slug for a in await repo.list_anime()] == ["frieren"]
    frieren.title_ru = "Фрирен (новое)"
    await repo.upsert_anime(frieren)
    assert (await repo.get_anime("frieren", with_episodes=False)).title_ru == "Фрирен (новое)"
    ep = got.episodes()[0]
    await repo.set_episode_duration(ep.id, 1440)
    assert (await repo.get_episode(ep.id)).duration_s == 1440
    await repo.upsert_episodes(
        "frieren", [Episode("frieren", 1, ep.path, season=1, id=ep.id)]
    )  # keeps duration
    assert (await repo.get_episode(ep.id)).duration_s == 1440


async def test_sources_cache(repo: Repo) -> None:
    anime = demo_catalogue()[1]
    await repo.upsert_anime(anime)
    ep = anime.episodes()[0]
    await repo.cache_sources([Source(720, "u720", episode_id=ep.id), Source(1080, "u1080", episode_id=ep.id)])
    got = await repo.get_sources(ep.id)
    assert [s.quality for s in got] == [1080, 720] and got[0].fetched_at
    await repo.cache_sources([Source(1080, "u1080-new", episode_id=ep.id, expires_at="2030-01-01")])
    assert (await repo.get_sources(ep.id))[0].url == "u1080-new"
    await repo.clear_sources(ep.id)
    assert await repo.get_sources(ep.id) == []


async def test_progress_and_continue_watching(repo: Repo, clock: FakeClock) -> None:
    op, naruto = demo_catalogue()[0], demo_catalogue()[1]
    await repo.upsert_anime(op)
    await repo.upsert_anime(naruto)
    e1, e2 = op.episodes()[0], op.episodes()[1]
    n1 = naruto.episodes()[0]
    assert await repo.get_progress(e1.id) is None
    p = await repo.set_progress(e1.id, 100, 600)
    assert p.position_s == 100 and not p.watched and p.synced_at is None and p.ratio == 100 / 600
    clock.advance(60)
    await repo.set_progress(n1.id, 50, None)
    clock.advance(60)
    await repo.set_progress(e2.id, 30, 600, synced=True)
    assert (await repo.get_progress(e2.id)).synced_at is not None
    items = await repo.continue_watching()
    assert [(i.anime.slug, i.episode.number) for i in items] == [
        ("onepiece", 2),
        ("naruto", 1),
    ]  # one per anime
    assert (await repo.last_progress("onepiece")).episode_id == e2.id
    await repo.mark_watched(e2.id, synced=True)
    assert (await repo.get_progress(e2.id)).watched
    items = await repo.continue_watching()
    assert [(i.anime.slug, i.episode.number) for i in items] == [("naruto", 1), ("onepiece", 1)]
    assert len(await repo.continue_watching(limit=1)) == 1
    await repo.set_progress(e1.id, 200, None)  # keeps duration and watched flag
    p = await repo.get_progress(e1.id)
    assert p.duration_s == 600 and not p.watched
    assert set(await repo.list_progress("onepiece")) == {e1.id, e2.id}
    assert await repo.last_progress("frieren") is None


async def test_follows_and_notifications(repo: Repo) -> None:
    op = demo_catalogue()[0]
    await repo.upsert_anime(op)
    assert await repo.add_follow("onepiece", last_seen_episode_id=op.episodes()[2].id)
    assert not await repo.add_follow("onepiece")
    f = await repo.get_follow("onepiece")
    assert f is not None and f.last_seen_episode_id == op.episodes()[2].id and f.notify
    await repo.set_last_seen("onepiece", op.episodes()[3].id)
    assert (await repo.get_follow("onepiece")).last_seen_episode_id == op.episodes()[3].id
    assert [x.anime_slug for x in await repo.list_follows()] == ["onepiece"]
    ep5 = op.episodes()[4]
    assert await repo.add_notification(ep5.id)
    assert not await repo.add_notification(ep5.id)  # dedup
    new = await repo.new_episodes()
    assert len(new) == 1 and new[0][1].id == ep5.id and new[0][0].slug == "onepiece"
    await repo.mark_watched(ep5.id)
    assert await repo.new_episodes() == []
    assert await repo.remove_follow("onepiece") and not await repo.remove_follow("onepiece")


async def test_pending_lists_expire(repo: Repo, clock: FakeClock) -> None:
    assert await repo.get_pending("c", ttl_s=600) is None
    await repo.set_pending("c", "pick", [{"slug": "a"}])
    await repo.set_pending("c", "pick", [{"slug": "b"}])  # replaces
    assert await repo.get_pending("c", ttl_s=600) == ("pick", [{"slug": "b"}])
    clock.advance(601)
    assert await repo.get_pending("c", ttl_s=600) is None
    await repo.set_pending("c", "pick", [{"slug": "b"}])
    await repo.clear_pending("c")
    assert await repo.get_pending("c", ttl_s=600) is None


async def test_settings_are_json(repo: Repo) -> None:
    assert await repo.get_setting("autoplay", True) is True
    await repo.set_setting("autoplay", False)
    await repo.set_setting("quality:onepiece", 720)
    await repo.set_setting("obj", {"a": [1, "ё"]})
    assert await repo.get_setting("autoplay") is False
    assert await repo.get_setting("quality:onepiece") == 720
    assert await repo.get_setting("obj") == {"a": [1, "ё"]}


async def test_sessions(repo: Repo) -> None:
    assert await repo.last_session() is None
    s = PlaybackSession(0, 42, "living_room", "dlna", "", "playing", 10, 600)
    sid = await repo.save_session(s)
    assert sid == s.id == 1 and (await repo.last_session()).started_at
    s.state, s.last_position_s = "stopped", 300
    assert await repo.save_session(s) == 1
    last = await repo.last_session()
    assert last.state == "stopped" and last.last_position_s == 300 and last.duration_s == 600
    s2 = PlaybackSession(0, 43, "bedroom", "cast", "2026-01-01T00:00:00+00:00", "playing")
    assert await repo.save_session(s2) == 2
    assert (await repo.last_session()).episode_id == 43


def test_iso_helper() -> None:
    from custom_components.jutsu_tv.db.repo import iso

    assert iso(datetime(2026, 1, 2, 3, 4, 5, 678, tzinfo=UTC)) == "2026-01-02T03:04:05+00:00"
    assert iso(datetime(2026, 1, 2, tzinfo=UTC) + timedelta(seconds=1)).endswith("00:00:01+00:00")


# --- watched sync, recent, library reads -------------------------------------------------------------------


async def test_site_watched_marks_mirror_without_inventing_time_or_overwriting_position(
    repo: Repo, clock: FakeClock
) -> None:
    anime = demo_catalogue()[0]  # onepiece, 5 episodes
    await repo.upsert_anime(anime)
    eps = anime.episodes()
    await repo.set_progress(eps[2].id, 300, 600)  # watched locally, mid-way
    for e in eps[:4]:
        e.watched = True  # the logged-in anime page flags four episodes
    await repo.upsert_episodes("onepiece", anime.episodes())
    assert [(await repo.get_progress(e.id)).watched for e in eps[:4]] == [True, True, False, True]
    mirrored = await repo.get_progress(eps[0].id)
    assert mirrored.position_s == 0 and not mirrored.time_known and mirrored.synced_at
    local = await repo.get_progress(eps[2].id)
    assert local.position_s == 300 and not local.watched and local.time_known  # the newer local position wins
    assert await repo.mirror_site_watched([eps[0].id, eps[1].id]) == 0  # idempotent
    assert await repo.mirror_site_watched([eps[4].id]) == 1


async def test_recent_progress_skips_site_marks_and_dedupes_per_anime(repo: Repo, clock: FakeClock) -> None:
    one, naruto = demo_catalogue()[0], demo_catalogue()[1]
    await repo.upsert_anime(one)
    await repo.upsert_anime(naruto)
    await repo.mirror_site_watched([one.episodes()[4].id])  # no watch time: never "recent"
    await repo.set_progress(one.episodes()[0].id, 100, 600)
    clock.now += 60
    await repo.set_progress(naruto.episodes()[0].id, 0, 600, watched=True)
    clock.now += 60
    await repo.set_progress(one.episodes()[1].id, 50, 600)
    rows = await repo.recent_progress(10)
    assert [(e.anime_slug, e.number) for e, _ in rows] == [("onepiece", 2), ("naruto", 1)]
    every = await repo.recent_progress(10, per_anime=False)
    assert len(every) == 3 and all(p.time_known for _, p in every)
    assert len(await repo.recent_progress(1)) == 1


async def test_library_slugs_bulk_reads_and_arcs(repo: Repo) -> None:
    from custom_components.jutsu_tv.jutsu import catalog
    from tests.unit.conftest import fixture_text

    arcs = catalog.parse_anime_page(fixture_text("anime_oneepiece.html"), "oneepiece")
    await repo.upsert_anime(arcs)
    stored = await repo.get_arcs("oneepiece")
    assert stored[0] == {"title": "На заре приключений", "from": 1, "to": 3} and len(stored) == 50
    naruto = demo_catalogue()[1]
    await repo.upsert_anime(naruto)
    assert await repo.get_arcs("naruto") == []
    assert await repo.library_slugs() == []
    await repo.add_follow("naruto")
    await repo.set_mylist(["oneepiece", "ghost"])  # unknown slugs are ignored
    assert await repo.library_slugs() == ["naruto", "oneepiece"]
    bulk = await repo.episodes_with_progress(["naruto", "oneepiece", "none"])
    assert len(bulk["naruto"]) == 3 and len(bulk["oneepiece"]) == 1180 + 14 and bulk["none"] == []
    assert bulk["oneepiece"][-1][0].kind == "film"
    assert await repo.get_sync_state() == {}
    await repo.mark_synced("naruto")
    assert set(await repo.get_sync_state()) == {"naruto"}


async def test_migration_from_version_4_adds_anime_details(tmp_path: Path) -> None:
    import aiosqlite

    from custom_components.jutsu_tv.core.models import AnimeDetails, Tag

    path = tmp_path / "v4.db"
    async with aiosqlite.connect(path) as db:  # a database from before the details card, with an anime in it
        for migration in MIGRATIONS[:4]:
            await db.executescript(migration.read_text(encoding="utf-8"))
        await db.execute(
            "INSERT INTO anime(slug, title_ru, title_en, poster_url, kind, aliases, episode_count, updated_at) "
            "VALUES ('oneepiece', 'Ван Пис', 'One Piece', '', 'tv', '[]', 1180, '2030-01-10T00:00:00+00:00')"
        )
        await db.commit()
    repo = await Repo.open(path)
    assert await repo.migrate() == len(MIGRATIONS) == 8
    assert await repo.get_details("oneepiece") is None  # nothing until the page is read again
    anime = await repo.get_anime("oneepiece", with_episodes=False)
    assert anime is not None
    anime.details = AnimeDetails(
        description="Пираты.\nВторой абзац.",
        genres=[Tag("action", "боевик")],
        themes=[Tag("shonen", "сёнен")],
        years=[1999],
        original_title="One Piece",
        age_rating=16,
        site_rating=8.7,
        site_votes=89569,
        ongoing=True,
    )
    await repo.upsert_anime(anime)
    got = await repo.get_details("oneepiece")
    assert got is not None and got.fetched_at
    assert (got.description, got.genres, got.themes, got.year) == (
        "Пираты.\nВторой абзац.",
        [Tag("action", "боевик")],
        [Tag("shonen", "сёнен")],
        1999,
    )
    assert (got.original_title, got.age_rating, got.site_rating, got.site_votes, got.ongoing) == (
        "One Piece",
        16,
        8.7,
        89569,
        True,
    )
    anime.details = None  # a catalogue / home row (no page read) never clears the facts
    await repo.upsert_anime(anime)
    assert (await repo.get_details("oneepiece")) is not None
    await repo.close()
