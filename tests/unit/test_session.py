"""Pure state-machine tests: every edge, tick actions, resume rule."""

from __future__ import annotations

import pytest

from custom_components.jutsu_tv.core.models import Episode
from custom_components.jutsu_tv.playback.base import PositionInfo
from custom_components.jutsu_tv.tracker.session import (
    TRANSITIONS,
    IllegalTransition,
    Rules,
    Session,
    State,
    resume_start,
)

EP = Episode(id=1, anime_slug="onepiece", number=13, path="onepiece/episode-13.html", season=1)


def test_roll_resets_the_skip_flags() -> None:
    """The opening / ending skips are once per episode: the roll to the queued next episode starts afresh."""
    s = make(State.PLAYING)
    s.opening_done = s.ending_done = True
    s.skip_next_at = 1234.5
    previous = s.roll(
        Episode(id=2, anime_slug="onepiece", number=14, path="onepiece/episode-14.html"), "u2", 50.0
    )
    assert previous is EP and s.episode.id == 2
    assert not s.opening_done and not s.ending_done and s.skip_next_at is None and s.advanced == 1


def make(state: State = State.PLAYING, **kw) -> Session:
    s = Session(EP, "living_room", "http://x/stream/t", **kw)
    s.state = state
    return s


# --- transitions -------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "path",
    [
        [
            State.PREPARING,
            State.OPENING,
            State.PLAYING,
            State.PAUSED,
            State.PLAYING,
            State.STOPPED,
            State.IDLE,
        ],
        [State.PREPARING, State.FAILED, State.IDLE],
        [State.PREPARING, State.OPENING, State.OPENING_ALT, State.FAILED, State.IDLE],
        [
            State.PREPARING,
            State.OPENING,
            State.OPENING_ALT,
            State.PLAYING,
            State.ENDED,
            State.COUNTDOWN,
            State.IDLE,
        ],
        [State.PREPARING, State.OPENING, State.PLAYING, State.ENDED, State.IDLE],
        [State.PREPARING, State.OPENING, State.PLAYING, State.ENDED, State.COUNTDOWN, State.PREPARING],
        [State.PREPARING, State.OPENING, State.PLAYING, State.PREPARING],  # play(other) cancels current
        [State.PREPARING, State.OPENING, State.PLAYING, State.PAUSED, State.ENDED, State.IDLE],
    ],
)
def test_allowed_paths(path: list[State]) -> None:
    s = make(State.IDLE)
    for i, st in enumerate(path):
        s.transition(st, now=float(i))
    assert s.state is path[-1]
    assert s.history == [State.IDLE, *path[:-1]]


@pytest.mark.parametrize(
    ("frm", "to"),
    [
        (State.IDLE, State.PLAYING),
        (State.IDLE, State.OPENING),
        (State.PLAYING, State.IDLE),
        (State.PLAYING, State.COUNTDOWN),
        (State.PLAYING, State.OPENING),
        (State.COUNTDOWN, State.PLAYING),
        (State.ENDED, State.PLAYING),
        (State.STOPPED, State.PLAYING),
        (State.FAILED, State.PLAYING),
        (State.PAUSED, State.OPENING_ALT),
        (State.OPENING, State.PAUSED),
    ],
)
def test_illegal_transitions(frm: State, to: State) -> None:
    s = make(frm)
    with pytest.raises(IllegalTransition):
        s.transition(to, now=1.0)
    assert s.state is frm


def test_preparing_is_reachable_from_every_state() -> None:
    for st in State:
        assert make(st).can(State.PREPARING)


def test_transition_table_is_complete() -> None:
    assert set(TRANSITIONS) == set(State)


def test_entering_playing_records_start_and_save_time() -> None:
    s = make(State.OPENING)
    s.transition(State.PLAYING, now=42.0)
    assert s.started_at == 42.0 and s.last_save_at == 42.0
    assert s.active


# --- tick ----------------------------------------------------------------------------------------------------------


def test_tick_updates_position_and_saves_every_interval() -> None:
    r = Rules(save_interval_s=60)
    s = make(State.OPENING)
    s.transition(State.PLAYING, now=0.0)
    assert s.tick(PositionInfo(5, 600, "playing"), 5.0, r) == []
    assert s.position_s == 5 and s.duration_s == 600
    assert s.tick(PositionInfo(60, 600, "playing"), 60.0, r) == ["save"]
    s.mark_saved(60.0)
    assert s.tick(PositionInfo(100, 600, "playing"), 100.0, r) == []
    assert s.tick(PositionInfo(125, 600, "playing"), 125.0, r) == ["save"]


def test_tick_marks_watched_once_at_ratio() -> None:
    r = Rules(watched_ratio=0.9)
    s = make(State.PLAYING, last_save_at=0.0, duration_s=600)
    assert "watched" not in s.tick(PositionInfo(539, 600, "playing"), 1.0, r)
    assert s.tick(PositionInfo(540, 600, "playing"), 2.0, r) == ["watched"]
    assert s.watched
    assert "watched" not in s.tick(PositionInfo(545, 600, "playing"), 3.0, r)


def test_tick_ended_at_duration_minus_margin() -> None:
    r = Rules(end_margin_s=3)
    s = make(State.PLAYING, last_save_at=0.0, watched=True)
    assert s.tick(PositionInfo(596, 600, "playing"), 1.0, r) == []
    assert s.tick(PositionInfo(597, 600, "playing"), 2.0, r) == ["ended"]


def test_tick_ended_when_player_idle_after_watched_ratio() -> None:
    r = Rules()
    s = make(State.PLAYING, last_save_at=0.0, duration_s=600, position_s=560, watched=True)
    assert s.tick(PositionInfo(0, None, "stopped"), 1.0, r) == ["ended"]


def test_tick_stopped_when_player_idle_before_watched_ratio() -> None:
    r = Rules()
    s = make(State.PLAYING, last_save_at=0.0, duration_s=600, position_s=100)
    assert s.tick(PositionInfo(0, None, "stopped"), 1.0, r) == ["stopped"]
    assert s.position_s == 100  # a zero from a stopped player does not clobber the position


def test_tick_pause_and_resume_detection() -> None:
    r = Rules()
    s = make(State.PLAYING, last_save_at=0.0, duration_s=600)
    assert s.tick(PositionInfo(50, 600, "paused"), 1.0, r) == ["paused"]
    s.state = State.PAUSED
    assert s.tick(PositionInfo(50, 600, "paused"), 2.0, r) == []
    assert s.tick(PositionInfo(51, 600, "playing"), 3.0, r) == ["playing"]


def test_tick_unknown_polls_tv_off() -> None:
    r = Rules(unknown_limit=3)
    s = make(State.PLAYING, last_save_at=0.0, duration_s=600, position_s=100)
    assert s.tick(None, 1.0, r) == []
    assert s.tick(None, 2.0, r) == []
    assert s.tick(None, 3.0, r) == ["stopped"]
    s2 = make(State.PLAYING, last_save_at=0.0, duration_s=600, position_s=590, watched=True)
    for i in range(2):
        assert s2.tick(None, float(i), r) == []
    assert s2.tick(None, 3.0, r) == [
        "stopped"
    ]  # gone past «watched» is still a stop, not the end (no autoplay)


def test_tick_ignored_outside_playing_states() -> None:
    for st in (State.IDLE, State.PREPARING, State.OPENING, State.ENDED, State.COUNTDOWN, State.STOPPED):
        assert make(st).tick(PositionInfo(10, 100, "playing"), 1.0, Rules()) == []


def test_snapshot_and_progress() -> None:
    s = make(State.PLAYING, position_s=300, duration_s=600, quality=720, player_name="dlna")
    assert s.progress_pct == 50
    snap = s.snapshot()
    assert snap["state"] == "playing" and snap["slug"] == "onepiece" and snap["episode"] == 13
    assert snap["quality"] == 720 and snap["player"] == "dlna" and snap["next_episode_id"] is None


# --- resume rule ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("pos", "dur", "expected"),
    [
        (0, 600, 0),
        (30, 600, 0),  # not > 30 s
        (31, 600, 26),  # pos - 5
        (100, 600, 95),
        (539, 600, 534),  # < 90 %
        (540, 600, 0),  # >= 90 % -> from start
        (100, None, 95),  # unknown duration: only the lower bound applies
        (3, None, 0),
    ],
)
def test_resume_start(pos: int, dur: int | None, expected: int) -> None:
    assert resume_start(pos, dur, Rules()) == expected
