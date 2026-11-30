"""New-episode watcher, quiet hours and the digest; every message is sent with its notification kind."""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from types import SimpleNamespace
from typing import Any

import pytest

from custom_components.jutsu_tv.const import KINDS
from custom_components.jutsu_tv.i18n import t
from custom_components.jutsu_tv.notify.quiet_hours import QuietHours, is_digest_due
from custom_components.jutsu_tv.notify.watcher import (
    KIND_DIGEST,
    KIND_DIGEST_MESSAGE,
    KIND_INSTANT,
    KIND_NEW_EPISODE,
    KIND_QUEUED,
    FollowEntry,
    QueuedNotification,
    check_new_episodes,
    run_watcher,
    send_digest,
)

QUIET = QuietHours.parse(["00:00", "08:00"])
DAY = datetime(2026, 10, 24, 12, 0, tzinfo=UTC)
NIGHT = datetime(2026, 10, 24, 2, 30, tzinfo=UTC)


class FakeRepo:
    def __init__(self, follows: list[FollowEntry]) -> None:
        self._follows = {f.slug: f for f in follows}
        self.notifications: dict[int, dict[str, Any]] = {}
        self.episodes: dict[int, Any] = {}

    async def follows(self) -> list[FollowEntry]:
        return list(self._follows.values())

    async def notification_exists(self, episode_id: int) -> bool:
        return episode_id in self.notifications

    async def add_notification(self, episode_id: int, *, kind: str, sent_at: datetime | None) -> None:
        self.notifications[episode_id] = {"kind": kind, "sent_at": sent_at}

    async def set_last_seen(self, slug: str, episode_id: int) -> None:
        self._follows[slug].last_seen_episode_id = episode_id

    async def queued_notifications(self) -> list[QueuedNotification]:
        out = []
        for ep_id, row in self.notifications.items():
            if row["kind"] == KIND_QUEUED:
                ep = self.episodes[ep_id]
                out.append(QueuedNotification(ep_id, ep.anime_slug, ep.title, ep.number, ep.season))
        return out

    async def mark_sent(self, episode_ids: list[int], *, sent_at: datetime, kind: str) -> None:
        for ep_id in episode_ids:
            self.notifications[ep_id].update({"kind": kind, "sent_at": sent_at})


class FakeNotifier:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self.kinds: list[str] = []

    async def send(self, text: str, *, kind: str = "reply") -> None:
        self.sent.append(text)
        self.kinds.append(kind)


def ep(ep_id: int, slug: str, number: int, season: int | None = None, title: str = "") -> Any:
    return SimpleNamespace(id=ep_id, anime_slug=slug, number=number, season=season, title=title)


def newest_from(table: dict[str, Any]):
    async def newest(client: Any, slug: str) -> Any:
        value = table[slug]
        if isinstance(value, Exception):
            raise value
        return value

    return newest


# ----------------------------------------------------------------------------- quiet hours
def test_quiet_hours_window():
    assert QUIET.contains(NIGHT) and not QUIET.contains(DAY)
    assert QUIET.contains(datetime(2026, 10, 24, 0, 0, tzinfo=UTC))
    assert not QUIET.contains(datetime(2026, 10, 24, 8, 0, tzinfo=UTC))
    assert QUIET.end_after(NIGHT) == datetime(2026, 10, 24, 8, 0, tzinfo=UTC)
    assert QUIET.end_after(DAY) == datetime(2026, 10, 25, 8, 0, tzinfo=UTC)
    wrap = QuietHours.parse(["23:00", "07:00"])
    assert wrap.contains(datetime(2026, 1, 1, 23, 30, tzinfo=UTC)) and wrap.contains(
        datetime(2026, 1, 2, 6, 59, tzinfo=UTC)
    )
    assert not wrap.contains(datetime(2026, 1, 1, 12, 0, tzinfo=UTC))
    assert QuietHours.parse(None) is None and QuietHours.parse(["08:00", "08:00"]) is None


def test_digest_due():
    eight = time(8, 0)
    assert is_digest_due(datetime(2026, 10, 24, 8, 0), eight, None)
    assert not is_digest_due(datetime(2026, 10, 24, 7, 59), eight, None)
    assert not is_digest_due(datetime(2026, 10, 24, 9, 0), eight, date(2026, 10, 24))
    assert is_digest_due(datetime(2026, 10, 25, 8, 1), eight, date(2026, 10, 24))


# ----------------------------------------------------------------------------- watcher
async def test_baseline_then_instant_notification():
    repo = FakeRepo([FollowEntry("onepiece", "Ван Пис", None)])
    notifier = FakeNotifier()
    table = {"onepiece": ep(1129, "onepiece", 1129)}
    found = await check_new_episodes(
        None, repo, notifier, now=DAY, newest_episode=newest_from(table), lang="ru"
    )
    assert found == [] and notifier.sent == [] and repo._follows["onepiece"].last_seen_episode_id == 1129
    table["onepiece"] = ep(1130, "onepiece", 1130)
    found = await check_new_episodes(
        None, repo, notifier, now=DAY, quiet_hours=QUIET, newest_episode=newest_from(table), lang="ru"
    )
    assert [e.id for e in found] == [1130]
    assert notifier.sent == [t("notify.new_episode", "ru", title="Ван Пис", slug="onepiece", episode=1130)]
    assert "/watch_onepiece_1130" in notifier.sent[0] and notifier.kinds == ["new_episode"]
    assert repo.notifications[1130]["kind"] == KIND_INSTANT
    # same episode again: nothing new, nothing sent
    found = await check_new_episodes(None, repo, notifier, now=DAY, newest_episode=newest_from(table))
    assert found == [] and len(notifier.sent) == 1


async def test_dedup_and_notify_off_and_errors():
    repo = FakeRepo(
        [FollowEntry("a", "A", 1), FollowEntry("b", "B", 1, notify=False), FollowEntry("c", "C", 1)]
    )
    repo.notifications[2] = {
        "kind": KIND_INSTANT,
        "sent_at": DAY,
    }  # already notified (e.g. by a previous run)
    notifier = FakeNotifier()
    table = {"a": ep(2, "a", 2), "b": ep(3, "b", 3), "c": RuntimeError("site down")}
    found = await check_new_episodes(None, repo, notifier, now=DAY, newest_episode=newest_from(table))
    assert sorted(e.id for e in found) == [2, 3]
    assert notifier.sent == []
    assert repo._follows["a"].last_seen_episode_id == 2 and repo._follows["b"].last_seen_episode_id == 3
    assert repo._follows["c"].last_seen_episode_id == 1


async def test_quiet_hours_queue_and_digest():
    repo = FakeRepo([FollowEntry("frieren", "Фрирен", 10), FollowEntry("naruto", "Наруто", 100)])
    notifier = FakeNotifier()
    table = {
        "frieren": ep(11, "frieren", 7, season=2, title="Фрирен"),
        "naruto": ep(101, "naruto", 49, title="Наруто"),
    }
    repo.episodes = {11: table["frieren"], 101: table["naruto"]}
    await check_new_episodes(
        None, repo, notifier, now=NIGHT, quiet_hours=QUIET, newest_episode=newest_from(table), lang="ru"
    )
    assert notifier.sent == []
    assert {k: v["kind"] for k, v in repo.notifications.items()} == {11: KIND_QUEUED, 101: KIND_QUEUED}
    assert await send_digest(repo, notifier, now=datetime(2026, 10, 24, 8, 0, tzinfo=UTC), lang="ru") == 2
    assert len(notifier.sent) == 1 and notifier.kinds == ["digest"]
    text = notifier.sent[0]
    assert text.startswith(t("notify.digest_header", "ru"))
    assert "/watch_frieren_7" in text and "/watch_naruto_49" in text and "1. Фрирен" in text
    assert all(v["kind"] == KIND_DIGEST for v in repo.notifications.values())
    assert await send_digest(repo, notifier, now=DAY) == 0


async def test_season_message_en():
    repo = FakeRepo([FollowEntry("frieren", "Frieren", 10)])
    notifier = FakeNotifier()
    table = {"frieren": ep(11, "frieren", 7, season=2)}
    await check_new_episodes(None, repo, notifier, now=DAY, newest_episode=newest_from(table), lang="en")
    assert notifier.sent == [
        t("notify.new_episode_season", "en", title="Frieren", slug="frieren", season=2, episode=7)
    ]


async def test_run_watcher_loop_flushes_digest_after_quiet_hours(fake_sleep):
    repo = FakeRepo([FollowEntry("a", "A", 1)])
    notifier = FakeNotifier()
    table = {"a": ep(2, "a", 2, title="A")}
    repo.episodes = {2: table["a"]}
    clock = iter([NIGHT, datetime(2026, 10, 24, 8, 5, tzinfo=UTC)])
    await run_watcher(
        None,
        repo,
        notifier,
        interval_s=1800,
        quiet_hours=QUIET,
        now=lambda: next(clock),
        sleep=fake_sleep,
        newest_episode=newest_from(table),
        max_iterations=2,
    )
    assert len(notifier.sent) == 1 and "/watch_a_2" in notifier.sent[0]
    assert fake_sleep.calls == [1800, 1800]


async def test_run_watcher_survives_errors(fake_sleep):
    class BrokenRepo(FakeRepo):
        async def follows(self):
            raise RuntimeError("db locked")

    await run_watcher(
        None,
        BrokenRepo([]),
        FakeNotifier(),
        interval_s=5,
        quiet_hours=None,
        now=lambda: DAY,
        sleep=fake_sleep,
        max_iterations=1,
    )
    assert fake_sleep.calls == [5]


# ----------------------------------------------------------------------------- HaNotifier
def test_the_watcher_kinds_are_known_notification_kinds():
    assert KIND_NEW_EPISODE in KINDS and KIND_DIGEST_MESSAGE in KINDS


@pytest.mark.parametrize("lang", ["ru", "en"])
def test_locale_has_all_notify_keys(lang):
    for key in (
        "notify.new_episode",
        "notify.new_episode_season",
        "notify.digest_header",
        "notify.digest_line",
        "notify.playback_started",
        "notify.playback_failed",
    ):
        assert t(key, lang) != key


class FailingNotifier(FakeNotifier):
    """A channel layer that wanted the message and could not deliver it."""

    def __init__(self) -> None:
        super().__init__()
        self.fail = True

    async def send(self, text: str, *, kind: str = "reply") -> None:
        if self.fail:
            raise RuntimeError("every channel failed")
        await super().send(text, kind=kind)


async def test_a_new_episode_that_was_not_delivered_is_retried_on_the_next_pass():
    repo = FakeRepo([FollowEntry("onepiece", "Ван Пис", 1129)])
    notifier = FailingNotifier()
    table = {"onepiece": ep(1130, "onepiece", 1130)}
    found = await check_new_episodes(None, repo, notifier, now=DAY, newest_episode=newest_from(table))
    assert found == [] and repo.notifications == {}
    assert repo._follows["onepiece"].last_seen_episode_id == 1129
    notifier.fail = False
    found = await check_new_episodes(None, repo, notifier, now=DAY, newest_episode=newest_from(table))
    assert [e.id for e in found] == [1130] and len(notifier.sent) == 1
    assert repo.notifications[1130]["kind"] == KIND_INSTANT


async def test_a_message_no_channel_wants_counts_as_dealt_with():
    class NobodyWants(FakeNotifier):
        async def send(self, text: str, *, kind: str = "reply") -> int:
            return 0

    repo = FakeRepo([FollowEntry("onepiece", "Ван Пис", 1129)])
    table = {"onepiece": ep(1130, "onepiece", 1130)}
    await check_new_episodes(None, repo, NobodyWants(), now=DAY, newest_episode=newest_from(table))
    assert repo.notifications[1130]["kind"] == KIND_INSTANT
    assert repo._follows["onepiece"].last_seen_episode_id == 1130


async def test_a_digest_that_was_not_delivered_stays_queued():
    repo = FakeRepo([FollowEntry("onepiece", "Ван Пис", 1129)])
    repo.episodes[1130] = ep(1130, "onepiece", 1130, title="Ван Пис")
    repo.notifications[1130] = {"kind": KIND_QUEUED, "sent_at": None}
    notifier = FailingNotifier()
    assert await send_digest(repo, notifier, now=DAY) == 0
    assert repo.notifications[1130]["kind"] == KIND_QUEUED
    notifier.fail = False
    assert await send_digest(repo, notifier, now=DAY) == 1
    assert repo.notifications[1130]["kind"] == KIND_DIGEST
