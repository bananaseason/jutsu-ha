"""A TV the user turned off stays off: autoplay never powers it on. The TV was turned off right after
an episode's «watched» mark, the renderer left the network minutes later, the tracker took that for the episode's end,
and autoplay's start (the prepare script's WoL) turned the TV back on in the middle of the night with the next episode."""

from __future__ import annotations

import pytest

from custom_components.jutsu_tv.fakes import FakeClock, FakePlayer, FakePreparer
from custom_components.jutsu_tv.playback.base import PositionInfo
from custom_components.jutsu_tv.tracker.session import Rules, State
from tests.unit.test_tracker import EP13, Hooks, make_target, make_tracker


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def rules() -> Rules:
    return Rules(
        poll_interval_s=5, save_interval_s=60, countdown_s=15, open_timeout_s=25, prepare_timeout_s=20
    )


async def test_a_tv_gone_after_watched_is_a_stop_not_an_end(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    player = FakePlayer("dlna", clock=clock, duration_s=600)
    preparer = FakePreparer()
    s = await clock.drive(
        tr.play(EP13, make_target(clock, primary=player, preparer=preparer), "u", start_s=545)
    )
    await clock.run(10)
    assert hooks.watched == [EP13.id]  # past the watched ratio
    player.position_error = True  # the TV turned off and left the network
    await clock.run(5 * rules.unknown_limit + 30)
    assert s.state is State.IDLE and ("stopped", "stopped") in hooks.events
    assert not any(e in ("ended", "countdown") for _, e in hooks.events)
    assert (
        hooks.played_next == [] and preparer.calls == 1
    )  # only the start's own prepare: nothing woke the TV
    await tr.shutdown()


async def test_a_natural_end_on_a_tv_that_is_off_does_not_autoplay(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    player = FakePlayer("dlna", clock=clock, duration_s=600)
    preparer = FakePreparer()
    s = await clock.drive(
        tr.play(EP13, make_target(clock, primary=player, preparer=preparer), "u", start_s=580)
    )
    preparer.on = (
        False  # turned off with the remote as the episode ends: the renderer still answers "stopped"
    )
    player.manual = PositionInfo(0, 600, "stopped")
    await clock.run(60)
    assert hooks.watched == [EP13.id] and ("ended", "ended") in hooks.events
    assert s.state is State.IDLE and ("idle", "idle") in hooks.events
    assert not any(e == "countdown" for _, e in hooks.events)  # no countdown message to the phone either
    assert hooks.played_next == [] and preparer.calls == 1
    await tr.shutdown()


async def test_a_tv_turned_off_during_the_countdown_is_not_woken(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    player = FakePlayer("dlna", clock=clock, duration_s=600)
    preparer = FakePreparer()
    s = await clock.drive(
        tr.play(EP13, make_target(clock, primary=player, preparer=preparer), "u", start_s=580)
    )
    player.manual = PositionInfo(0, 600, "stopped")
    await clock.run(10)
    assert s.state is State.COUNTDOWN
    preparer.on = False  # the user saw «next in 15 s» and turned the TV off
    await clock.run(30)
    assert s.state is State.IDLE and hooks.played_next == [] and preparer.calls == 1
    await tr.shutdown()


async def test_autoplay_still_runs_on_a_tv_that_is_on(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    player = FakePlayer("dlna", clock=clock, duration_s=600)
    await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u", start_s=580))
    player.manual = PositionInfo(0, 600, "stopped")
    await clock.run(40)
    assert ("countdown", "countdown") in hooks.events and hooks.played_next == [(14, "living_room")]
    await tr.shutdown()
