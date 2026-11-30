"""The anime page's progress lines: parsing, mirroring into ``progress``, the current episode and the DLNA metadata."""

from __future__ import annotations

import pytest

from custom_components.jutsu_tv.core.library import analyse, percent
from custom_components.jutsu_tv.core.models import Anime, Episode
from custom_components.jutsu_tv.db.repo import Repo
from custom_components.jutsu_tv.fakes import FakeClock, FakePlayer
from custom_components.jutsu_tv.jutsu import catalog, progress
from custom_components.jutsu_tv.playback.base import Target
from custom_components.jutsu_tv.playback.dlna import DlnaPlayer
from custom_components.jutsu_tv.tracker.loop import Tracker
from custom_components.jutsu_tv.tracker.session import Rules
from tests.unit.conftest import fixture_text
from tests.unit.test_players import FakeAV, FakeDevice
from tests.unit.test_tracker import Hooks

PAGE = "anime_progress_logged_in.html"
SLUG = "sample-romance"


def episodes() -> list[Episode]:
    seasons = catalog.parse_episode_list(fixture_text(PAGE), SLUG)
    assert len(seasons) == 1
    return seasons[0].episodes


async def stored(repo: Repo, eps: list[Episode]) -> list[Episode]:
    anime = Anime(SLUG, "Пример", seasons=catalog.parse_episode_list(fixture_text(PAGE), SLUG))
    await repo.upsert_anime(anime)
    return anime.episodes()


async def rows_of(repo: Repo):
    return (await repo.episodes_with_progress([SLUG]))[SLUG]


# --- the page ---------------------------------------------------------------------------------------------------------


def test_started_episodes_stay_in_the_list_with_their_progress() -> None:
    eps = episodes()
    assert [e.number for e in eps] == list(range(1, 14))  # a button with a progress line is still an episode
    assert [(e.number, e.watched, e.progress_pct) for e in eps[3:9]] == [
        (4, True, None),
        (5, True, None),
        (6, None, 62),
        (7, None, 10),
        (8, None, 13),
        (9, None, None),
    ]
    assert eps[5].label == "Пример 2 сезон 6 серия"  # the progress line is no part of the label


def test_a_progress_line_is_read_in_any_notation() -> None:
    def button(line: str) -> str:
        return (
            '<a href="/x/episode-1.html" class="short-btn green video the_hildi this_anime_was_watched"><i>X </i>1 серия'
            + line
            + "</a>"
        )

    html = "{start}Все серии</h1>{b}{end}"
    for line, expected in [
        ('<span class="a_dur_line"><span style="width: 62.4%; "></span></span>', 62),
        ('<span class="a_dur_line"><span style="width:7%"></span></span>', 7),
        ('<span class="a_dur_line"><span style="width: 150%; "></span></span>', 100),
    ]:
        page = html.format(
            start=catalog.site.EPISODE_LIST_START, end=catalog.site.EPISODE_LIST_END, b=button(line)
        )
        assert catalog.parse_episode_list(page, "x")[0].episodes[0].progress_pct == expected


# --- the library ------------------------------------------------------------------------------------------------------


async def test_progress_lines_are_mirrored_without_a_time_or_a_position(repo: Repo) -> None:
    eps = await stored(repo, episodes())
    mirrored = await repo.get_progress(eps[6].id)
    assert mirrored.site_pct == 10 and mirrored.position_s == 0 and not mirrored.watched
    assert not mirrored.time_known and mirrored.synced_at
    assert (await repo.get_progress(eps[0].id)).site_pct is None  # finished: the watched mark only
    assert await repo.get_progress(eps[8].id) is None  # untouched: no row at all
    row = next(r for r in await rows_of(repo) if r[0].id == eps[5].id)
    assert percent(*row) == 62


async def test_a_local_position_is_never_overwritten_by_the_page(repo: Repo) -> None:
    eps = await stored(repo, episodes())
    await repo.set_progress(eps[6].id, 300, 1400)  # e7 played here
    again = episodes()
    again[6].progress_pct = 55
    again[5].progress_pct = 70  # e6: only the page knew it, the page may move it
    await repo.upsert_episodes(SLUG, again)
    local = await repo.get_progress(eps[6].id)
    assert local.position_s == 300 and local.site_pct == 10 and local.time_known
    assert (await repo.get_progress(eps[5].id)).site_pct == 70


async def test_a_finished_episode_drops_its_progress_line(repo: Repo) -> None:
    eps = await stored(repo, episodes())
    await repo.mirror_site_watched([eps[5].id])
    done = await repo.get_progress(eps[5].id)
    assert done.watched and done.site_pct is None


async def test_the_furthest_started_episode_after_the_last_finished_one_is_current(repo: Repo) -> None:
    eps = await stored(repo, episodes())
    info = analyse(await rows_of(repo))
    assert info.current.id == eps[7].id and info.started and info.watching  # e6 62 %, e7 10 %, e8 13 % -> e8
    assert info.watched == 5 and info.last_watched_at is None  # the page carries no time
    assert info.current_progress.site_pct == 13


async def test_finished_episodes_alone_continue_with_the_next_one(repo: Repo) -> None:
    eps = await stored(repo, episodes())
    for e in eps[5:8]:
        await repo._db.execute("DELETE FROM progress WHERE episode_id = ?", (e.id,))
    await repo._db.commit()
    assert analyse(await rows_of(repo)).current.id == eps[5].id  # e1-e5 finished, nothing started -> e6


async def test_started_episodes_before_the_last_finished_one_are_not_current(repo: Repo) -> None:
    eps = await stored(repo, episodes())
    await repo.mirror_site_watched([eps[8].id])  # e9 finished later: the lines of e6-e8 are history
    assert analyse(await rows_of(repo)).current.id == eps[9].id


async def test_an_anime_with_progress_lines_only_is_started(repo: Repo) -> None:
    eps = await stored(repo, episodes())
    for e in eps[:5]:
        await repo._db.execute("DELETE FROM progress WHERE episode_id = ?", (e.id,))
    await repo._db.commit()
    info = analyse(await rows_of(repo))
    assert info.started and info.watched == 0 and info.current.id == eps[7].id


async def test_a_time_known_activity_beats_the_page(repo: Repo) -> None:
    eps = await stored(repo, episodes())
    await repo.set_progress(eps[5].id, 400, 1400)  # e6 played here, newest
    info = analyse(await rows_of(repo))
    assert info.current.id == eps[5].id and info.current_progress.position_s == 400


async def test_the_site_queue_names_the_episode_without_local_activity(repo: Repo) -> None:
    """The account's «На очереди» says where the site's own player continues: that wins over the page's lines."""
    eps = await stored(repo, episodes())
    info = analyse(await rows_of(repo), queue_path=eps[6].path)  # the queue: e7
    assert info.current.id == eps[6].id and info.current_progress.site_pct == 10
    assert (
        analyse(await rows_of(repo), queue_path="other/episode-1.html").current.id == eps[7].id
    )  # unknown path


async def test_local_activity_beats_the_site_queue(repo: Repo) -> None:
    eps = await stored(repo, episodes())
    await repo.set_progress(eps[5].id, 400, 1400)
    assert analyse(await rows_of(repo), queue_path=eps[6].path).current.id == eps[5].id


async def test_a_finished_queue_episode_is_not_current(repo: Repo) -> None:
    eps = await stored(repo, episodes())
    assert analyse(await rows_of(repo), queue_path=eps[2].path).current.id == eps[7].id  # e3 is finished


# --- the site adapter's resume point ----------------------------------------------------------------------------------


def test_resume_point_takes_the_furthest_started_episode() -> None:
    eps = episodes()
    assert progress.choose_candidate(eps, {}) is eps[7]  # e8
    assert progress.choose_candidate(eps[:5] + eps[8:], {}) is eps[8]  # finished e1-e5, nothing started: e9
    assert progress.choose_candidate(eps, {"1": 5}) is eps[7]  # no known id: a cookie names nothing
    eps[6].pview_id = "707"
    assert progress.choose_candidate(eps, {"707": 120}) is eps[6]  # a saved position wins


# --- DLNA metadata ----------------------------------------------------------------------------------------------------


async def test_dlna_start_and_queued_next_carry_duration_and_size(
    clock: FakeClock, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The episode page's duration reaches the DIDL of the started episode and of the queued next one."""

    async def head(self: DlnaPlayer, url: str) -> int | None:
        return 123_456_789

    monkeypatch.setattr(DlnaPlayer, "_content_length", head)
    av = FakeAV()

    async def factory(url: str) -> FakeDevice:
        return FakeDevice(av)

    player = DlnaPlayer("http://tv:1066/", device_factory=factory, sleep=clock.sleep)
    first = Episode(id=13, anime_slug="x", number=13, path="x/episode-13.html", duration_s=1420)
    second = Episode(id=14, anime_slug="x", number=14, path="x/episode-14.html", duration_s=1500)
    hooks = Hooks(next_ep=second)
    tracker = Tracker(
        Rules(poll_interval_s=5, save_interval_s=60, countdown_s=15, open_timeout_s=25, prepare_timeout_s=20),
        hooks,
        clock=clock,
        sleep=clock.sleep,
    )
    session = await clock.drive(
        tracker.play(first, Target("tv", [player, FakePlayer("alt", clock=clock)]), "http://h/s/1")
    )
    assert session.duration_s == 1420
    await clock.run(10)
    metas = {name: kw.get("CurrentURIMetaData") or kw.get("NextURIMetaData") for name, kw in av.calls}
    assert (
        'duration="0:23:40.000"' in metas["SetAVTransportURI"]
        and 'size="123456789"' in metas["SetAVTransportURI"]
    )
    assert 'duration="0:25:00.000"' in metas["SetNextAVTransportURI"]
    assert 'size="123456789"' in metas["SetNextAVTransportURI"]
    await tracker.shutdown()
