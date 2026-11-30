"""«Пропускать опенинги / эндинги»: the tracker acts on jut.su's per-episode timecodes (virtual clock, fake players).

The opening is skipped by opening the stream at its end (a start inside it) or by a seek while PLAYING (a cold open
first: the poll sleep is shortened so the seek lands at the opening's start, not up to a poll late); the ending
finishes the episode like a natural end — the end mark, then the queued next item at once (DLNA ``Next``) or the ENDED
flow (countdown / ask). One skip per kind and episode, never while PAUSED, flags reset by the TV-side roll."""

from __future__ import annotations

import logging

import pytest

from custom_components.jutsu_tv.core.models import Episode
from custom_components.jutsu_tv.fakes import FakeClock, FakePlayer
from custom_components.jutsu_tv.playback.base import PositionInfo
from custom_components.jutsu_tv.tracker.session import Rules, State
from tests.unit.test_tracker import Hooks, make_target, make_tracker, next_url

DURATION = 1384


def bleach(
    n: int,
    *,
    intro: tuple[int, int] | None = (0, 102),
    outro: int | None = 1308,
    duration: int | None = DURATION,
) -> Episode:
    """Bleach 1 as the live page reports it: the opening right at the start (0 … 102 s), the ending from 1308 s."""
    return Episode(
        id=n,
        anime_slug="bleach",
        number=n,
        path=f"bleach/episode-{n}.html",
        duration_s=duration,
        intro_start_s=intro[0] if intro else None,
        intro_end_s=intro[1] if intro else None,
        outro_start_s=outro,
    )


class LogPlayer(FakePlayer):
    """A fake player that notes where the playback was when it was seeked / stopped / told ``Next``."""

    def __init__(self, *args, **kw) -> None:
        super().__init__(*args, **kw)
        self.at: list[tuple[str, int]] = []
        self.when: list[float] = []  # the clock at each of them

    async def open(self, url: str, start_s: int = 0) -> None:
        self.opened_at = self._clock()
        await super().open(url, start_s)

    def _note(self, what: str) -> None:
        self.at.append((what, self._pos()))
        self.when.append(self._clock())

    async def seek(self, position_s: int) -> None:
        self._note("seek")
        await super().seek(position_s)

    async def stop(self) -> None:
        self._note("stop")
        await super().stop()

    async def skip_to_next(self) -> None:
        self._note("next")
        await super().skip_to_next()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def rules() -> Rules:
    return Rules(
        poll_interval_s=5, save_interval_s=60, countdown_s=15, open_timeout_s=25, prepare_timeout_s=20
    )


def seeks(player: FakePlayer) -> list:
    return [c[1] for c in player.calls if c[0] == "seek"]


def player_for(clock: FakeClock, **kw) -> LogPlayer:
    kw.setdefault("duration_s", DURATION)
    return LogPlayer("dlna", clock=clock, **kw)


def playlist_player(clock: FakeClock, **kw) -> LogPlayer:
    return player_for(clock, supports_next_uri=True, **kw)


# --- the opening at the start of the episode ------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start_s", "skip", "expected"),
    [
        (0, True, 102),  # the usual: fresh episode, the opening starts at 0
        (50, True, 102),  # resumed inside it
        (101, True, 102),
        (102, True, 102),  # exactly at its end: nothing to skip
        (300, True, 300),  # resumed past it
        (0, False, 0),  # the toggle is off: as before
        (50, False, 50),
    ],
)
async def test_start_inside_the_opening_opens_the_stream_at_its_end(
    clock: FakeClock, rules: Rules, start_s: int, skip: bool, expected: int
) -> None:
    hooks = Hooks(skip_opening=skip)
    tr = make_tracker(clock, rules, hooks)
    player = player_for(clock)
    s = await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u", start_s=start_s))
    assert player.calls[0] == ("open", ("u", expected))  # one open, no extra seek
    skipped = skip and start_s < 102
    assert seeks(player) == [] and s.opening_done is skipped and s.start_s == start_s
    assert s.state is State.PLAYING and s.seek_honoured
    await clock.run(40)  # the polls find nothing to skip any more
    assert seeks(player) == [] and tr.state is State.PLAYING
    await tr.shutdown()


async def test_a_cold_open_start_before_the_opening_is_left_alone(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(skip_opening=True)
    tr = make_tracker(clock, rules, hooks)
    player = player_for(clock)
    s = await clock.drive(
        tr.play(bleach(1, intro=(44, 125)), make_target(clock, primary=player), "u", start_s=30)
    )
    assert player.calls[0] == ("open", ("u", 30)) and not s.opening_done  # the seek comes when it starts
    await tr.shutdown()


async def test_no_timecodes_means_no_change(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(skip_opening=True, skip_ending=True)
    tr = make_tracker(clock, rules, hooks)
    player = player_for(clock)
    s = await clock.drive(
        tr.play(bleach(1, intro=None, outro=None), make_target(clock, primary=player), "u", start_s=40)
    )
    assert player.calls[0] == ("open", ("u", 40))
    await clock.run(30)
    assert seeks(player) == [] and s.state is State.PLAYING and not s.opening_done and not s.ending_done
    assert set(clock.sleeps) <= {1.0, 5}  # the poll interval is never shortened
    await tr.shutdown()


# --- the opening later in the episode (cold open first) -------------------------------------------------------------


async def test_cold_open_the_seek_lands_at_the_start_of_the_opening(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(skip_opening=True)
    tr = make_tracker(clock, rules, hooks)
    player = player_for(clock)
    episode = bleach(1, intro=(42, 125))  # a cold open, then the opening (One Piece 1000: 44 / 125)
    s = await clock.drive(tr.play(episode, make_target(clock, primary=player), "u"))
    await clock.run(60)
    assert seeks(player) == [125] and s.opening_done
    ((_, landed),) = [a for a in player.at if a[0] == "seek"]
    # the polls are at 6, 11 … 41 s: the sleep after the 41 was cut to 1 s (a plain 5 s poll would seek at 46)
    assert 42 <= landed <= 43
    assert ("playing", "seeked") in hooks.events  # HA's progress bar gets the new position like for a seek
    assert s.position_s >= 125 and s.state is State.PLAYING
    await tr.shutdown()


async def test_opening_inside_the_first_poll_interval_is_not_overshot(clock: FakeClock, rules: Rules) -> None:
    """The opening starts 3 s in: the first sleep is 3 s, not 5."""
    hooks = Hooks(skip_opening=True)
    tr = make_tracker(clock, rules, hooks)
    player = player_for(clock)
    await clock.drive(tr.play(bleach(1, intro=(3, 90)), make_target(clock, primary=player), "u"))
    await clock.run(10)
    ((_, landed),) = [a for a in player.at if a[0] == "seek"]
    assert 3 <= landed <= 4 and seeks(player) == [90]
    await tr.shutdown()


async def test_a_seek_back_into_the_opening_is_not_skipped_again(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(skip_opening=True)
    tr = make_tracker(clock, rules, hooks)
    player = player_for(clock)
    s = await clock.drive(tr.play(bleach(1, intro=(42, 125)), make_target(clock, primary=player), "u"))
    await clock.run(60)
    assert seeks(player) == [125]
    await tr.seek(50)  # the user rewinds into the opening
    await clock.run(40)
    assert seeks(player) == [125, 50] and s.state is State.PLAYING and s.position_s > 60
    await tr.shutdown()


async def test_resumed_past_the_opening_a_rewind_into_it_is_not_skipped(
    clock: FakeClock, rules: Rules
) -> None:
    hooks = Hooks(skip_opening=True)
    tr = make_tracker(clock, rules, hooks)
    player = player_for(clock)
    await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u", start_s=500))
    await clock.run(6)  # the first poll sees that the opening is behind
    await tr.seek(20)
    await clock.run(40)
    assert seeks(player) == [20]
    await tr.shutdown()


async def test_toggle_mid_episode_applies_at_once_and_never_while_paused(
    clock: FakeClock, rules: Rules
) -> None:
    hooks = Hooks(skip_opening=False)
    tr = make_tracker(clock, rules, hooks)
    player = player_for(clock)
    await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u"))
    await clock.run(20)  # inside the opening, the toggle is off
    assert seeks(player) == []
    await tr.pause()
    hooks.skip_opening = True  # the user turns it on while the episode is paused
    await clock.run(30)
    assert seeks(player) == [] and tr.state is State.PAUSED
    await tr.resume()
    await clock.run(5)
    assert seeks(player) == [102] and tr.state is State.PLAYING  # the first poll after the resume
    await tr.shutdown()


async def test_toggle_off_mid_episode_stops_the_skipping(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(skip_opening=True)
    tr = make_tracker(clock, rules, hooks)
    player = player_for(clock)
    await clock.drive(tr.play(bleach(1, intro=(42, 125)), make_target(clock, primary=player), "u"))
    await clock.run(30)
    hooks.skip_opening = False  # before the opening starts
    await clock.run(60)
    assert seeks(player) == []
    await tr.shutdown()


async def test_a_player_that_cannot_seek_never_skips_mid_episode(
    clock: FakeClock, rules: Rules, caplog: pytest.LogCaptureFixture
) -> None:
    hooks = Hooks(skip_opening=True)
    tr = make_tracker(clock, rules, hooks)
    player = LogPlayer("webos", clock=clock, supports_seek=False, duration_s=DURATION)
    with caplog.at_level(logging.INFO):
        s = await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u", start_s=50))
        assert player.calls[0] == ("open", ("u", 0))  # started from 0: it cannot seek, so it cannot skip
        await clock.run(30)
    assert seeks(player) == [] and s.state is State.PLAYING and s.opening_done
    notes = [r.getMessage() for r in caplog.records if "play.skip_unsupported" in r.getMessage()]
    assert len(notes) == 1 and "kind=opening" in notes[0]  # once
    await tr.shutdown()


async def test_a_refused_seek_is_logged_and_playback_goes_on(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(skip_opening=True)
    tr = make_tracker(clock, rules, hooks)
    player = player_for(clock)
    s = await clock.drive(tr.play(bleach(1, intro=(42, 125)), make_target(clock, primary=player), "u"))

    async def refuse(position_s: int) -> None:
        raise RuntimeError("renderer said 701")

    player.seek = refuse  # type: ignore[method-assign]
    await clock.run(60)
    assert s.state is State.PLAYING and s.opening_done and tr.is_active()  # no failed session, no retry
    await tr.shutdown()


# --- the ending -----------------------------------------------------------------------------------------------------


async def test_ending_without_autoplay_finishes_like_a_natural_end(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(autoplay=False, skip_ending=True)
    tr = make_tracker(clock, rules, hooks)
    player = player_for(clock)
    await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u", start_s=1290))
    await clock.run(30)
    assert tr.state is State.IDLE and hooks.events[-1] == ("idle", "ended_ask")
    assert hooks.watched == [1] and hooks.saved[-1] == (1, DURATION, DURATION)  # the end mark, full position
    ((_, stopped),) = [a for a in player.at if a[0] == "stop"]
    assert 1308 <= stopped <= 1309  # the precise sleep: not up to 5 s late
    assert tr.session is not None and tr.session.next_episode is not None
    assert hooks.played_next == [] and seeks(player) == []  # no seek needed
    await clock.run(60)
    assert hooks.played_next == []


async def test_ending_without_a_next_episode_goes_idle(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(next_ep=None, skip_ending=True)
    tr = make_tracker(clock, rules, hooks)
    player = player_for(clock)
    await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u", start_s=1290))
    await clock.run(30)
    assert tr.state is State.IDLE and hooks.events[-1] == ("idle", "no_next") and hooks.watched == [1]


async def test_ending_with_autoplay_and_no_tv_playlist_runs_the_countdown(
    clock: FakeClock, rules: Rules
) -> None:
    """The Chromecast has no playlist: the existing ENDED → countdown → next flow, started at the ending."""
    hooks = Hooks(autoplay=True, skip_ending=True, next_ep=bleach(2))
    tr = make_tracker(clock, rules, hooks)
    hooks.tracker = tr
    player = LogPlayer("cast", clock=clock, duration_s=DURATION)
    target = make_target(clock, primary=player)
    hooks.next_target = target
    await clock.drive(tr.play(bleach(1), target, "u", start_s=1290))
    await clock.run(30)
    assert tr.state is State.COUNTDOWN and ("countdown", "countdown") in hooks.events
    assert hooks.watched == [1] and ("stop", None) in player.calls
    await clock.run(20)
    assert hooks.played_next == [(2, "living_room")] and tr.session.episode.id == 2  # type: ignore[union-attr]
    await tr.shutdown()


async def test_ending_with_the_next_queued_switches_the_tv_at_once(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(chain={1: bleach(2), 2: bleach(3)}, skip_ending=True)
    tr = make_tracker(clock, rules, hooks)
    hooks.tracker = tr
    player = playlist_player(clock)
    s = await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u", start_s=1290))
    await clock.run(30)
    assert [c for c in player.calls if c[0] == "next"] == [("next", None)]
    ((_, pressed),) = [a for a in player.at if a[0] == "next"]
    assert 1308 <= pressed <= 1309  # at the ending's start, not at its end
    assert tr.session is s and s.state is State.PLAYING and s.episode.id == 2 and s.advanced == 1
    assert hooks.watched == [1] and hooks.saved[-1][0] == 1 and (1, DURATION, DURATION) in hooks.saved
    assert ("stop", None) not in player.calls and hooks.played_next == []  # no stop, no countdown
    assert not any(st in ("countdown", "ended") for st, _ in hooks.events)
    assert s.url == next_url(bleach(2)) and player.url == s.url
    assert player.next_url == next_url(bleach(3))  # the one after it is queued again
    await tr.shutdown()


async def test_roll_resets_the_flags_and_uses_the_next_episodes_timecodes(
    clock: FakeClock, rules: Rules
) -> None:
    """Episode 1: opened past its opening, ending skipped. Episode 2 (rolled to by the TV) has its own timecodes."""
    ep1, ep2, ep3 = bleach(1), bleach(2, intro=(10, 60), outro=1000), bleach(3)
    hooks = Hooks(chain={1: ep2, 2: ep3}, skip_opening=True, skip_ending=True)
    tr = make_tracker(clock, rules, hooks)
    player = playlist_player(clock)
    s = await clock.drive(tr.play(ep1, make_target(clock, primary=player), "u"))
    assert s.opening_done and not s.ending_done  # opened at 102
    assert player.calls[0] == ("open", (s.url, 102))
    await clock.run(1290 - 102 + 25)  # the ending of episode 1 starts at 1308
    assert s.episode is ep2 and s.advanced == 1 and hooks.watched == [1]
    assert not s.opening_done and not s.ending_done and s.position_s < 10  # both flags reset by the roll
    await clock.run(20)  # episode 2: the opening is 10 … 60 s, not episode 1's 0 … 102
    assert seeks(player) == [60] and s.opening_done and not s.ending_done
    ((_, landed),) = [a for a in player.at if a[0] == "seek"]
    assert 10 <= landed <= 11
    await clock.run(960)  # episode 2's ending starts at 1000: the TV goes on to episode 3
    assert s.episode is ep3 and s.advanced == 2 and hooks.watched == [1, 2]
    assert [a[0] for a in player.at].count("next") == 2
    assert seeks(player) == [60, 102] and s.opening_done  # episode 3's opening (0 … 102) skipped at once
    await tr.shutdown()


async def test_ending_when_the_tv_refuses_next_falls_back_to_the_countdown(
    clock: FakeClock, rules: Rules
) -> None:
    hooks = Hooks(skip_ending=True)
    tr = make_tracker(clock, rules, hooks)
    player = playlist_player(clock, fail_skip_next=True)
    s = await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u", start_s=1290))
    await clock.run(30)
    assert s.state is State.COUNTDOWN and hooks.watched == [1]
    assert ("clear_next", None) in player.calls and ("stop", None) in player.calls
    await clock.run(20)
    assert hooks.played_next == [(14, "living_room")]


async def test_ending_when_the_tv_stays_on_the_item_waits_the_grace_then_falls_back(
    clock: FakeClock, rules: Rules
) -> None:
    hooks = Hooks(skip_ending=True)
    tr = make_tracker(clock, rules, hooks)
    player = playlist_player(clock, ignore_next=True)  # answers Next and plays on
    s = await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u", start_s=1290))
    await clock.run(25)
    assert s.state is State.PLAYING and s.skip_next_at is not None and hooks.watched == [1]
    await tr.seek(1300)  # the user goes back into the ending: never skipped twice
    await clock.run(5)
    assert [c for c in player.calls if c[0] == "next"] == [("next", None)] and s.state is State.PLAYING
    await clock.run(rules.next_grace_s)
    assert s.state is State.COUNTDOWN and ("clear_next", None) in player.calls and s.next_url is None
    assert [c for c in player.calls if c[0] == "next"] == [("next", None)]


async def test_ending_is_not_skipped_while_paused(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(autoplay=False)
    tr = make_tracker(clock, rules, hooks)
    player = player_for(clock)
    await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u", start_s=1320))
    await clock.run(7)  # inside the ending, the toggle is off
    await tr.pause()
    hooks.skip_ending = True
    await clock.run(30)
    assert tr.state is State.PAUSED and ("stop", None) not in player.calls
    await tr.resume()
    await clock.run(5)
    assert tr.state is State.IDLE and hooks.events[-1] == ("idle", "ended_ask") and hooks.watched == [1]


async def test_a_player_that_cannot_seek_still_finishes_the_episode_at_the_ending(
    clock: FakeClock, rules: Rules
) -> None:
    hooks = Hooks(autoplay=False, skip_ending=True)
    tr = make_tracker(clock, rules, hooks)
    player = LogPlayer("webos", clock=clock, supports_seek=False, duration_s=DURATION)
    await clock.drive(tr.play(bleach(1, intro=None), make_target(clock, primary=player), "u"))
    await clock.run(1320)
    assert tr.state is State.IDLE and hooks.events[-1] == ("idle", "ended_ask") and hooks.watched == [1]
    assert seeks(player) == []  # no seeking involved
    ((_, stopped),) = [a for a in player.at if a[0] == "stop"]
    assert 1308 <= stopped <= 1309


async def test_skip_opening_and_ending_in_one_episode(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(autoplay=False, skip_opening=True, skip_ending=True)
    tr = make_tracker(clock, rules, hooks)
    player = player_for(clock)
    s = await clock.drive(tr.play(bleach(1, intro=(42, 125)), make_target(clock, primary=player), "u"))
    await clock.run(1300)
    assert seeks(player) == [125] and s.state is State.IDLE and hooks.watched == [1]
    assert hooks.events[-1] == ("idle", "ended_ask")
    # the seek jumped over 83 s of the episode: the ending (1308 s of video) came 83 s sooner than without it
    assert abs((player.when[-1] - player.opened_at) - (1308 - 83)) <= 2


# --- toggles off / nothing to act on: exactly as before ------------------------------------------------------------


async def test_toggles_off_leave_the_episode_alone(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()  # both skips off (the default)
    tr = make_tracker(clock, rules, hooks)
    player = playlist_player(clock, auto_advance=True)
    s = await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u", start_s=1250))
    assert player.calls[0] == ("open", (s.url, 1250))
    await clock.run(160)  # through the ending and the natural end: the TV switches by itself
    assert seeks(player) == [] and [c for c in player.calls if c[0] == "next"] == []
    assert hooks.watched == [1] and s.advanced == 1 and not s.opening_done and not s.ending_done
    assert set(clock.sleeps) <= {1.0, 5}
    await tr.shutdown()


async def test_a_page_without_timecodes_leaves_the_episode_alone(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(autoplay=False, skip_opening=True, skip_ending=True)
    tr = make_tracker(clock, rules, hooks)
    player = player_for(clock)
    await clock.drive(tr.play(bleach(1, intro=None, outro=None), make_target(clock, primary=player), "u"))
    await clock.run(1500)
    ((_, stopped),) = [a for a in player.at if a[0] == "stop"]
    assert stopped >= DURATION - 3 and seeks(player) == []  # the natural end, as today
    assert hooks.events[-1] == ("idle", "ended_ask")


async def test_snapshot_and_unknown_positions_do_not_trip_the_skip(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(skip_opening=True, skip_ending=True)
    tr = make_tracker(clock, rules, hooks)
    player = player_for(clock)
    s = await clock.drive(tr.play(bleach(1, intro=(42, 125)), make_target(clock, primary=player), "u"))
    player.manual = PositionInfo(60, DURATION, "unknown")  # the renderer says nothing useful
    await clock.run(20)
    assert seeks(player) == [] and s.state is State.PLAYING
    player.manual = PositionInfo(60, DURATION, "paused")  # ... or that it is paused
    await clock.run(20)
    assert seeks(player) == [] and s.state is State.PAUSED
    await tr.shutdown()
