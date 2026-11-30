"""Tracker driver tests with fake players, fake preparer and a virtual clock: every transition of section 4."""

from __future__ import annotations

import asyncio

import pytest

from custom_components.jutsu_tv.core.models import Episode
from custom_components.jutsu_tv.fakes import FakeClock, FakePlayer, FakePreparer
from custom_components.jutsu_tv.playback.base import PositionInfo, Target
from custom_components.jutsu_tv.tracker.loop import NextStream, Tracker
from custom_components.jutsu_tv.tracker.session import Rules, Session, State

EP13 = Episode(id=13, anime_slug="onepiece", number=13, path="onepiece/episode-13.html")
EP14 = Episode(id=14, anime_slug="onepiece", number=14, path="onepiece/episode-14.html")
EP15 = Episode(id=15, anime_slug="onepiece", number=15, path="onepiece/episode-15.html")


def next_url(ep: Episode) -> str:
    return f"http://x/stream/next-{ep.id}"


class Hooks:
    def __init__(
        self,
        *,
        autoplay: bool = True,
        next_ep: Episode | None = EP14,
        chain: dict[int, Episode] | None = None,
        streams: bool = True,
        skip_opening: bool = False,
        skip_ending: bool = False,
    ) -> None:
        self.autoplay = autoplay
        self.skip_opening = skip_opening  # attributes: a test flips them mid-episode like the user's toggles
        self.skip_ending = skip_ending
        self.next_ep = next_ep
        self.chain = chain  # episode id -> next episode (None = use next_ep for everything)
        self.streams = streams  # False: next_stream cannot resolve (site down / expired)
        self.saved: list[tuple[int, int, int | None]] = []
        self.watched: list[int] = []
        self.events: list[tuple[str, str]] = []
        self.played_next: list[tuple[int, str]] = []
        self.streamed: list[int] = []
        self.tracker: Tracker | None = None
        self.next_target: Target | None = None

    def autoplay_enabled(self) -> bool:
        return self.autoplay

    def skip_opening_enabled(self) -> bool:
        return self.skip_opening

    def skip_ending_enabled(self) -> bool:
        return self.skip_ending

    async def next_episode(self, ep: Episode) -> Episode | None:
        if self.chain is not None:
            return self.chain.get(ep.id)
        return self.next_ep

    async def next_stream(self, session: Session, ep: Episode) -> NextStream | None:
        self.streamed.append(ep.id)
        if not self.streams:
            return None
        session.tokens[f"tok-{ep.id}"] = ep
        return NextStream(next_url(ep), duration_s=None, title=f"ep {ep.number}", quality=720)

    async def save_progress(self, ep: Episode, position_s: int, duration_s: int | None) -> None:
        self.saved.append((ep.id, position_s, duration_s))

    async def mark_watched(self, ep: Episode) -> None:
        self.watched.append(ep.id)

    async def on_transition(self, session: Session, event: str) -> None:
        self.events.append((str(session.state), event))

    async def play_next(self, ep: Episode, target: str) -> None:
        self.played_next.append((ep.id, target))
        if self.tracker and self.next_target:
            await self.tracker.play(ep, self.next_target, "http://x/next")


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def rules() -> Rules:
    return Rules(
        poll_interval_s=5, save_interval_s=60, countdown_s=15, open_timeout_s=25, prepare_timeout_s=20
    )


def make_target(
    clock: FakeClock,
    *,
    primary: FakePlayer | None = None,
    alt: FakePlayer | None = None,
    preparer: FakePreparer | None = None,
) -> Target:
    players = [primary or FakePlayer("dlna", clock=clock)]
    if alt is not None:
        players.append(alt)
    return Target("living_room", players, preparer or FakePreparer())


def make_tracker(clock: FakeClock, rules: Rules, hooks: Hooks) -> Tracker:
    return Tracker(rules, hooks, clock=clock, sleep=clock.sleep)


# --- happy path ------------------------------------------------------------------------------------------------


async def test_play_reaches_playing_and_polls(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    player = FakePlayer("dlna", clock=clock, duration_s=600)
    target = make_target(clock, primary=player)
    s = await clock.drive(tr.play(EP13, target, "http://x/stream/t", start_s=95, quality=1080))
    assert s.state is State.PLAYING and s.player_name == "dlna" and s.seek_honoured
    assert player.calls[0] == ("open", ("http://x/stream/t", 95))
    assert [e for _, e in hooks.events] == ["preparing", "opening", "playing"]
    assert tr.is_active()
    await tr.shutdown()


async def test_progress_saved_every_60s_and_watched_at_90pct(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(next_ep=None)
    tr = make_tracker(clock, rules, hooks)
    player = FakePlayer("dlna", clock=clock, duration_s=600)
    await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u"))
    await clock.run(65)
    assert len(hooks.saved) == 1 and hooks.saved[0][0] == 13 and 60 <= hooks.saved[0][1] <= 70
    assert hooks.watched == []
    await clock.run(480)  # 545 s
    assert hooks.watched == [13]
    assert len(hooks.saved) >= 9
    await tr.shutdown()


async def test_natural_end_with_autoplay_countdown_then_next(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(autoplay=True)
    tr = make_tracker(clock, rules, hooks)
    hooks.tracker = tr
    player = FakePlayer("dlna", clock=clock, duration_s=100)
    target = make_target(clock, primary=player)
    hooks.next_target = target
    await clock.drive(tr.play(EP13, target, "u"))
    await clock.run(100)
    assert tr.state is State.COUNTDOWN
    assert ("countdown", "countdown") in hooks.events
    assert hooks.watched == [13]
    assert hooks.saved[-1][1] == 100  # saved on the ENDED transition with the full duration
    assert ("stop", None) in player.calls
    await clock.run(20)  # countdown 15 s elapses, next episode opens
    assert hooks.played_next == [(14, "living_room")]
    assert tr.state is State.PLAYING and tr.session is not None and tr.session.episode.id == 14
    await tr.shutdown()


async def test_zero_countdown_starts_the_next_episode_at_once(clock: FakeClock, rules: Rules) -> None:
    rules.countdown_s = 0
    hooks = Hooks(autoplay=True)
    tr = make_tracker(clock, rules, hooks)
    hooks.tracker = tr
    player = FakePlayer("dlna", clock=clock, duration_s=100)
    target = make_target(clock, primary=player)
    hooks.next_target = target
    await clock.drive(tr.play(EP13, target, "u"))
    await clock.run(100)
    await clock.run(8)  # the end + less than the old 15 s countdown: the next episode is already on
    assert hooks.played_next == [(14, "living_room")]
    assert tr.state is State.PLAYING and tr.session is not None and tr.session.episode.id == 14
    await tr.shutdown()


async def test_zero_countdown_tv_off_at_the_end_does_not_autoplay(clock: FakeClock, rules: Rules) -> None:
    rules.countdown_s = 0
    hooks = Hooks(autoplay=True)
    tr = make_tracker(clock, rules, hooks)
    preparer = FakePreparer()
    player = FakePlayer("dlna", clock=clock, duration_s=100)
    await clock.drive(tr.play(EP13, make_target(clock, primary=player, preparer=preparer), "u"))
    preparer.on = False  # the user turned the TV off
    await clock.run(100)
    await clock.run(30)
    assert tr.state is State.IDLE and hooks.played_next == []


async def test_countdown_cancelled_by_stop(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(autoplay=True)
    tr = make_tracker(clock, rules, hooks)
    player = FakePlayer("dlna", clock=clock, duration_s=100)
    await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u"))
    await clock.run(100)
    assert tr.state is State.COUNTDOWN
    s = await tr.stop()
    assert s is not None and s.state is State.IDLE and s.history[-1] is State.COUNTDOWN
    assert hooks.events[-1] == ("idle", "countdown_cancelled")
    await clock.run(30)
    assert hooks.played_next == []


async def test_stop_during_the_end_flow_cancels_the_countdown(clock: FakeClock, rules: Rules) -> None:
    """A stop arriving while the end flow awaits the site neither raises nor lets the next episode autoplay."""
    gate = asyncio.Event()

    class SlowEnd(Hooks):
        async def next_episode(self, ep: Episode) -> Episode | None:
            if tr.state is State.ENDED:
                await gate.wait()  # the library answers late
            return await super().next_episode(ep)

    hooks = SlowEnd(autoplay=True)
    tr = make_tracker(clock, rules, hooks)
    hooks.tracker = tr
    player = FakePlayer("dlna", clock=clock, duration_s=100)
    await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u"))
    await clock.run(100)  # the end is seen, the end flow waits on the site
    stopping = asyncio.ensure_future(tr.stop())
    await clock.run(1)
    gate.set()
    await clock.run(1)
    s = await stopping
    assert s is not None and s.state is State.IDLE and s.history[-1] is State.COUNTDOWN
    assert tr.state is State.IDLE
    await clock.run(60)
    assert hooks.played_next == []


async def test_end_with_autoplay_off_asks(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(autoplay=False)
    tr = make_tracker(clock, rules, hooks)
    player = FakePlayer("dlna", clock=clock, duration_s=100)
    await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u"))
    await clock.run(100)
    assert tr.state is State.IDLE
    assert hooks.events[-1] == ("idle", "ended_ask")
    assert tr.session is not None and tr.session.next_episode is EP14


async def test_end_without_next_goes_idle(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(next_ep=None)
    tr = make_tracker(clock, rules, hooks)
    player = FakePlayer("dlna", clock=clock, duration_s=100)
    await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u"))
    await clock.run(100)
    assert tr.state is State.IDLE
    assert hooks.events[-1] == ("idle", "no_next")


# --- pause / resume / stop ---------------------------------------------------------------------------------------


async def test_pause_resume_stop_save_on_each_transition(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    player = FakePlayer("dlna", clock=clock, duration_s=600)
    await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u"))
    await clock.run(20)
    assert await tr.pause() is not None
    assert tr.state is State.PAUSED and ("pause", None) in player.calls
    assert 20 <= hooks.saved[-1][1] <= 22  # saved on pause
    assert await tr.pause() is None  # already paused
    await clock.run(20)  # time passes, player is paused -> position stays
    assert await tr.resume() is not None
    assert tr.state is State.PLAYING and hooks.events[-1] == ("playing", "resumed")
    await clock.run(10)
    s = await tr.stop()
    assert s is not None and s.state is State.IDLE
    assert [e for _, e in hooks.events[-2:]] == ["stopped", "idle"]
    assert ("stop", None) in player.calls
    assert hooks.saved[-1][1] == s.position_s and 30 <= s.position_s <= 32
    assert await tr.stop() is None  # nothing to stop
    assert await tr.resume() is None


async def test_player_reported_pause_and_resume(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    player = FakePlayer("dlna", clock=clock, duration_s=600)
    await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u"))
    player.manual = PositionInfo(40, 600, "paused")  # the user paused with the TV remote
    await clock.run(5)
    assert tr.state is State.PAUSED
    player.manual = PositionInfo(41, 600, "playing")
    await clock.run(5)
    assert tr.state is State.PLAYING


async def test_tv_off_stops_session(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    player = FakePlayer("dlna", clock=clock, duration_s=600)
    await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u"))
    await clock.run(10)
    player.position_error = True  # TV went away
    await clock.run(5 * rules.unknown_limit)
    assert tr.state is State.IDLE
    assert ("stopped", "stopped") in hooks.events
    assert hooks.saved[-1][1] >= 10


# --- failures -----------------------------------------------------------------------------------------------------


async def test_prepare_timeout_fails_with_tv_reason(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    target = make_target(clock, preparer=FakePreparer(hang=True))
    s = await clock.drive(tr.play(EP13, target, "u"))
    assert s.state is State.IDLE and s.fail_reason == "tv"
    assert [e for _, e in hooks.events] == ["preparing", "failed"]
    assert clock.now - 1000.0 >= rules.prepare_timeout_s


async def test_prepare_error_fails_with_tv_reason(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    s = await clock.drive(tr.play(EP13, make_target(clock, preparer=FakePreparer(fail=True)), "u"))
    assert s.fail_reason == "tv" and not tr.is_active()


async def test_open_failure_uses_alternate_player_once(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    primary = FakePlayer("dlna", clock=clock, fail_open=True)
    alt = FakePlayer("webos", clock=clock, supports_seek=False)
    s = await clock.drive(tr.play(EP13, make_target(clock, primary=primary, alt=alt), "u", start_s=120))
    assert s.state is State.PLAYING and s.player_name == "webos"
    assert not s.seek_honoured  # webOS cannot seek: started from 0
    assert alt.calls[0] == ("open", ("u", 0))
    assert [e for _, e in hooks.events] == ["preparing", "opening", "opening_alt", "playing"]
    await tr.shutdown()


async def test_open_timeout_then_alt_never_plays_fails(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    primary = FakePlayer("dlna", clock=clock, hang_open=True)
    alt = FakePlayer("webos", clock=clock, never_plays=True)
    s = await clock.drive(tr.play(EP13, make_target(clock, primary=primary, alt=alt), "u"))
    assert s.state is State.IDLE and s.fail_reason == "player"
    assert [e for _, e in hooks.events] == ["preparing", "opening", "opening_alt", "failed"]
    assert clock.now - 1000.0 >= 2 * rules.open_timeout_s


async def test_preferred_player_goes_first(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    dlna = FakePlayer("dlna", clock=clock)
    webos = FakePlayer("webos", clock=clock, supports_seek=False)
    s = await clock.drive(
        tr.play(EP13, make_target(clock, primary=dlna, alt=webos), "u", player_name="webos")
    )
    assert s.player_name == "webos" and dlna.calls == []
    await tr.shutdown()


async def test_target_without_players_fails(clock: FakeClock, rules: Rules) -> None:
    tr = make_tracker(clock, rules, Hooks())
    s = await clock.drive(tr.play(EP13, Target("living_room", [], FakePreparer()), "u"))
    assert s.fail_reason == "player"


# --- replace while playing ----------------------------------------------------------------------------------------


async def test_play_other_cancels_current_and_saves(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    p1 = FakePlayer("dlna", clock=clock, duration_s=600)
    t1 = make_target(clock, primary=p1)
    first = await clock.drive(tr.play(EP13, t1, "u1"))
    await clock.run(15)
    p2 = FakePlayer("cast", clock=clock)
    second = await clock.drive(tr.play(EP14, Target("bedroom", [p2], FakePreparer()), "u2"))
    assert first.state is State.IDLE and first.history[-2:] == [State.PLAYING, State.STOPPED]
    assert ("stop", None) in p1.calls
    assert any(ep == 13 and pos >= 10 for ep, pos, _ in hooks.saved)
    assert ("idle", "cancelled") in hooks.events
    assert second.state is State.PLAYING and tr.session is second
    await tr.shutdown()


async def test_shutdown_saves_position(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    player = FakePlayer("dlna", clock=clock, duration_s=600)
    await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u"))
    clock.advance(42)
    await tr.shutdown()
    ep, pos, dur = hooks.saved[-1]
    assert ep == 13 and dur == 600 and 42 <= pos <= 43
    assert ("stop", None) not in player.calls  # the TV keeps playing


async def test_current_position_refreshes_from_player(clock: FakeClock, rules: Rules) -> None:
    tr = make_tracker(clock, rules, Hooks())
    assert await tr.current_position() == 0
    player = FakePlayer("dlna", clock=clock, duration_s=600)
    await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u", start_s=50))
    clock.advance(7)
    assert 57 <= await tr.current_position() <= 58
    await tr.shutdown()


# --- TV-side playlist: SetNextAVTransportURI on the LG ------------------------------------------------------


def playlist_player(clock: FakeClock, **kw) -> FakePlayer:
    kw.setdefault("duration_s", 600)
    return FakePlayer("dlna", clock=clock, supports_next_uri=True, **kw)


async def test_next_queued_after_playing(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    player = playlist_player(clock)
    s = await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u", tokens={"tok-13": EP13}))
    assert s.state is State.PLAYING
    await clock.run(0)  # the poll task queues the next item before its first sleep
    assert ("set_next", next_url(EP14)) in player.calls and player.next_url == next_url(EP14)
    assert hooks.streamed == [14] and s.next_episode is EP14 and s.next_url == next_url(EP14)
    assert set(s.tokens) == {"tok-13", "tok-14"} and s.snapshot()["next_queued"]
    await tr.shutdown()


@pytest.mark.parametrize(
    ("kw", "why"),
    [
        ({"autoplay": False}, "autoplay off: the LG just stops at the end, the ask flow stays"),
        ({"next_ep": None}, "last episode: nothing to queue"),
        ({"streams": False}, "the next episode's source could not be resolved"),
    ],
)
async def test_next_not_queued(clock: FakeClock, rules: Rules, kw: dict, why: str) -> None:
    hooks = Hooks(**kw)
    tr = make_tracker(clock, rules, hooks)
    player = playlist_player(clock, duration_s=100)
    s = await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u"))
    await clock.run(0)
    assert not [c for c in player.calls if c[0] == "set_next"], why
    assert s.next_url is None
    await clock.run(100)  # the end flow is unchanged
    expected = "ended_ask" if not hooks.autoplay else ("no_next" if hooks.next_ep is None else "countdown")
    assert hooks.events[-1][1] == expected
    await tr.shutdown()


async def test_player_without_next_uri_is_left_alone(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    player = FakePlayer("cast", clock=clock)  # supports_next_uri False
    await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u"))
    await clock.run(10)
    assert hooks.streamed == [] and not [c for c in player.calls if c[0] == "set_next"]
    await tr.shutdown()


async def test_remote_next_rolls_session_and_queues_following(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(chain={13: EP14, 14: EP15})
    tr = make_tracker(clock, rules, hooks)
    player = playlist_player(clock)
    s = await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u", tokens={"tok-13": EP13}))
    await clock.run(30)
    assert player.press_next()  # the remote's Next button: the LG switches to the queued URI
    await clock.run(5)  # the next poll sees TrackURI == next
    assert tr.session is s and s.state is State.PLAYING and s.episode is EP14
    assert s.url == next_url(EP14) and s.advanced == 1 and s.quality == 720
    assert 0 <= s.position_s <= 6 and s.start_s == 0
    assert hooks.saved[-1][0] == 13 and 30 <= hooks.saved[-1][1] <= 36  # progress of 13 saved, not watched
    assert hooks.watched == []
    assert ("playing", "advanced") in hooks.events and hooks.played_next == []
    assert hooks.streamed == [14, 15] and player.next_url == next_url(EP15)  # the following one is queued
    assert s.next_episode is EP15 and s.next_url == next_url(EP15)
    await clock.run(60)
    assert hooks.saved[-1][0] == 14  # periodic saves now go to episode 14
    await tr.shutdown()


async def test_natural_end_tv_advances_without_double_autoplay(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks(chain={13: EP14, 14: EP15})
    tr = make_tracker(clock, rules, hooks)
    hooks.tracker = tr
    player = playlist_player(clock, duration_s=100, auto_advance=True)
    target = make_target(clock, primary=player)
    hooks.next_target = target
    s = await clock.drive(tr.play(EP13, target, "u"))
    await clock.run(105)
    assert tr.session is s and s.episode is EP14 and s.state is State.PLAYING
    assert hooks.watched == [13] and hooks.saved[-1][0] == 13 and hooks.saved[-1][1] == 100
    assert hooks.played_next == [] and ("stop", None) not in player.calls
    assert not any(st in ("countdown", "ended") for st, _ in hooks.events)
    assert player.next_url == next_url(EP15)
    await clock.run(100)  # the second episode ends and the TV advances again
    assert s.episode is EP15 and s.advanced == 2 and hooks.watched == [13, 14]
    await tr.shutdown()


async def test_end_without_tv_switch_falls_back_to_countdown(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    player = playlist_player(clock, duration_s=100)  # next queued but the renderer never switches
    s = await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u"))
    await clock.run(100)
    assert s.state is State.PLAYING and s.end_seen_at is not None  # end seen, waiting for the TV
    assert s.next_url is not None
    await clock.run(rules.next_grace_s)
    assert s.state is State.COUNTDOWN and ("clear_next", None) in player.calls and s.next_url is None
    assert hooks.watched == [13] and ("stop", None) in player.calls
    await clock.run(20)
    assert hooks.played_next == [(14, "living_room")]


async def test_set_next_failure_keeps_countdown_flow(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    player = playlist_player(clock, duration_s=100, fail_set_next=True)
    s = await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u"))
    await clock.run(100)
    assert s.next_url is None and s.state is State.COUNTDOWN


async def test_remote_previous_restarts_item_session_kept(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    player = playlist_player(clock)
    s = await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u"))
    await clock.run(60)
    player.press_previous()  # the LG restarts the current item; the URI does not change
    await clock.run(5)
    assert tr.session is s and s.episode is EP13 and s.state is State.PLAYING and s.position_s <= 6
    assert s.advanced == 0 and player.next_url == next_url(EP14)
    await tr.shutdown()


async def test_stop_and_replace_clear_queued_next(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    p1 = playlist_player(clock)
    await clock.drive(tr.play(EP13, make_target(clock, primary=p1), "u"))
    await clock.run(10)
    s = await tr.stop()
    assert s is not None and s.state is State.IDLE
    assert p1.calls.index(("clear_next", None)) < p1.calls.index(("stop", None)) and p1.next_url is None
    p2 = playlist_player(clock)
    first = await clock.drive(tr.play(EP13, make_target(clock, primary=p2), "u"))
    await clock.run(10)
    assert p2.next_url == next_url(EP14)
    await clock.drive(tr.play(EP15, make_target(clock, primary=p2), "u2"))  # play other
    assert first.state is State.IDLE and ("clear_next", None) in p2.calls
    await tr.shutdown()


async def test_foreign_track_uri_is_ignored(clock: FakeClock, rules: Rules) -> None:
    hooks = Hooks()
    tr = make_tracker(clock, rules, hooks)
    player = playlist_player(clock)
    s = await clock.drive(tr.play(EP13, make_target(clock, primary=player), "u"))
    player.track_uri = "http://x/stream/something-else"  # the user started another item on the TV
    await clock.run(10)
    assert s.episode is EP13 and s.advanced == 0 and s.state is State.PLAYING
    await tr.shutdown()
