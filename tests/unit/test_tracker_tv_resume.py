"""The LG's own resume: it jumps to the spot it remembers for a DIDL title right after the start (and after ``Next``),
over the start it was given. A rewatched episode opened at its ending, the ending skip moved on, the next one jumped to
its ending too (s1e12 → s2e1 → s2e2 within 46 s). The tracker takes that jump back."""

from __future__ import annotations

import pytest

from custom_components.jutsu_tv.fakes import FakeClock
from custom_components.jutsu_tv.tracker.session import Rules, State
from tests.unit.test_tracker import Hooks, make_target, make_tracker, next_url
from tests.unit.test_tracker_skip import LogPlayer, bleach, seeks

DURATION = 1384


class ResumingPlayer(LogPlayer):
    """A renderer that, like the LG, jumps to a remembered position a few seconds after an item starts playing."""

    resumes_by_title = True

    def __init__(self, *args, remembered: dict[str, int] | None = None, delay_s: float = 4, **kw) -> None:
        kw.setdefault("duration_s", DURATION)
        kw.setdefault("supports_next_uri", True)
        super().__init__(*args, **kw)
        self.remembered = dict(remembered or {})
        self.delay_s = delay_s
        self._jump: tuple[float, int] | None = None

    def _arm(self) -> None:
        if self.url in self.remembered:
            self._jump = (self._clock() + self.delay_s, self.remembered[self.url])

    async def open(self, url: str, start_s: int = 0) -> None:
        await super().open(url, start_s)
        self._arm()

    def press_next(self) -> bool:
        switched = super().press_next()
        if switched:
            self._arm()
        return switched

    def _pos(self) -> int:
        if self._jump is not None and self._clock() >= self._jump[0]:
            (at, to), self._jump = self._jump, None
            self._base, self._t0 = to, at
        return super()._pos()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def rules() -> Rules:
    return Rules(
        poll_interval_s=5, save_interval_s=60, countdown_s=15, open_timeout_s=25, prepare_timeout_s=20
    )


@pytest.mark.parametrize(("skip_opening", "begin"), [(False, 0), (True, 102)])
async def test_a_rewatched_episode_is_taken_back_from_the_ending_the_tv_remembers(
    clock: FakeClock, rules: Rules, skip_opening: bool, begin: int
) -> None:
    hooks = Hooks(chain={1: bleach(2)}, skip_opening=skip_opening, skip_ending=True)
    tr = make_tracker(clock, rules, hooks)
    player = ResumingPlayer("dlna", clock=clock, remembered={"u": 1309})  # past the ending's start (1308)
    s = await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u"))
    await clock.run(60)
    assert seeks(player) == [begin]  # back to where it was opened (the opening's end with the skip on)
    assert [c for c in player.calls if c[0] == "next"] == [] and s.episode.id == 1 and not s.ending_done
    assert hooks.watched == [] and all(pos < 1000 for _, pos, _ in hooks.saved)
    assert s.state is State.PLAYING and begin + 50 <= s.position_s <= begin + 65
    await tr.shutdown()


async def test_the_next_episode_after_the_ending_skip_does_not_cascade(
    clock: FakeClock, rules: Rules
) -> None:
    hooks = Hooks(chain={1: bleach(2), 2: bleach(3)}, skip_ending=True)
    tr = make_tracker(clock, rules, hooks)
    hooks.tracker = tr
    player = ResumingPlayer("dlna", clock=clock, remembered={next_url(bleach(2)): 1336})
    s = await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u", start_s=1290))
    await clock.run(60)
    assert [c for c in player.calls if c[0] == "next"] == [("next", None)]  # episode 1's ending only
    assert s.episode.id == 2 and s.advanced == 1 and not s.ending_done and seeks(player) == [0]
    assert hooks.watched == [1] and s.position_s < 60
    await tr.shutdown()


async def test_a_resume_the_tracker_asked_for_is_kept(clock: FakeClock, rules: Rules) -> None:
    tr = make_tracker(clock, rules, Hooks())
    player = ResumingPlayer("dlna", clock=clock, remembered={"u": 500})  # the TV lands where we opened it
    s = await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u", start_s=500))
    await clock.run(40)
    assert seeks(player) == [] and 530 <= s.position_s <= 545
    await tr.shutdown()


async def test_a_seek_after_the_window_and_a_second_jump_are_the_owners(
    clock: FakeClock, rules: Rules
) -> None:
    tr = make_tracker(clock, rules, Hooks())
    player = ResumingPlayer("dlna", clock=clock, remembered={"u": 900})
    s = await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u"))
    await clock.run(10)
    assert seeks(player) == [0] and s.resume_undone
    await player.seek(700)  # the remote, still inside the window: the user's own jump
    await clock.run(10)
    assert seeks(player) == [0, 700] and s.position_s >= 700
    await tr.shutdown()

    tr = make_tracker(clock, rules, Hooks())
    player = ResumingPlayer("dlna", clock=clock)
    s = await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u"))
    await clock.run(30)
    await player.seek(800)  # past the window
    await clock.run(10)
    assert seeks(player) == [800] and s.position_s >= 800 and not s.resume_undone
    await tr.shutdown()


async def test_players_that_do_not_resume_on_their_own_are_left_alone(clock: FakeClock, rules: Rules) -> None:
    tr = make_tracker(clock, rules, Hooks())
    player = LogPlayer("cast", clock=clock, duration_s=DURATION)
    s = await clock.drive(tr.play(bleach(1), make_target(clock, primary=player), "u"))
    await clock.run(2)
    await player.seek(900)  # a jump right at the start on a player without the LG's habit
    await clock.run(10)
    assert seeks(player) == [900] and s.position_s >= 900
    await tr.shutdown()
