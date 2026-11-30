"""Async driver of the playback state machine: prepares the TV, opens the stream (alternate player once),
polls the player every ``poll_interval_s``, saves progress every ``save_interval_s`` and on every transition out
of PLAYING/PAUSED, marks watched at ``watched_ratio``, runs the autoplay countdown.

TV-side playlist: when the player ``supports_next_uri`` and autoplay is on, the next episode is queued on
the renderer right after PLAYING (``player.set_next``). Every poll compares ``PositionInfo.track_uri`` with the
queued URL: a match means the TV advanced (remote Next or natural end) → the previous episode is finalised,
the session ``roll``s to the next episode and the following one is queued. A natural end with a queued next
waits ``next_grace_s`` for the TV before falling back to the countdown flow, so autoplay never runs twice.

Skipping (user settings «Пропускать опенинги / эндинги», read live through the hooks): the episode's jut.su
timecodes are acted on once per kind and episode (``Session.opening_done`` / ``ending_done``, reset by ``roll``).
An opening that contains the start position is skipped by opening the stream at its end; one that comes later
(a cold open first) is seeked over while PLAYING — the poll sleep is shortened to land at its start, not up to a
poll interval late. The ending finishes the episode like a natural end: ``mark_watched`` (the end mark), then the
queued next item is switched to at once (DLNA ``Next``) or the ENDED flow runs (autoplay countdown / ask / no next).

Autoplay never powers a TV on (``_tv_on``): before the countdown and before its start the target's preparer is asked
whether HA reports the TV on; off → IDLE (``autoplay.tv_off``). A renderer that stops answering is a stop, not an end.

Time comes from an injectable ``clock`` (monotonic seconds) and ``sleep`` so tests run instantly.
Decisions that need the catalogue (next episode, autoplay flag, messages, stream URLs) are delegated to
:class:`TrackerHooks`, implemented by :class:`jutsu_tv.core.service.Service`.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from ..core.models import Episode
from ..log import event, get_logger
from ..playback.base import Player, PositionInfo, Target, TargetError
from ..tracker.session import Rules, Session, State

Clock = Callable[[], float]
Sleep = Callable[[float], Awaitable[None]]
REWIND_MIN_S = 30  # position jumps back this far to ~0 without a URI change = the remote's Previous button


@dataclass(slots=True)
class NextStream:
    """What the service minted for the queued-next episode (a fresh stream token, resolved just now)."""

    url: str
    duration_s: int | None = None
    title: str = ""
    quality: int | None = None


JUMP_S = (
    15  # a poll this far from the extrapolated position = a seek on the TV: push the new position at once
)
SEEK_END_MARGIN_S = 5
TV_RESUME_WINDOW_S = (
    20  # the LG's own resume jump comes within seconds of the start or of the switch to the next item
)
SKIP_LEFT_MIN_S = 3  # an opening with less than this left is not worth a seek
SKIP_WAIT_MIN_S = 1.0  # the TV reports whole seconds: closing in on a timecode, poll no more often than this


class SeekUnsupported(Exception):
    """The player of the running session cannot seek (the LG browser launch)."""


class TrackerHooks(Protocol):
    def autoplay_enabled(self) -> bool: ...
    def skip_opening_enabled(self) -> bool:
        """«Пропускать опенинги» — read at every poll, so a toggle mid-episode applies at once."""
        ...

    def skip_ending_enabled(self) -> bool: ...
    async def next_episode(self, ep: Episode) -> Episode | None: ...
    async def next_stream(self, session: Session, ep: Episode) -> NextStream | None:
        """Resolve ``ep``'s sources *now* and mint its stream URL for ``session``; None = cannot (site error)."""
        ...

    async def save_progress(self, ep: Episode, position_s: int, duration_s: int | None) -> None: ...
    async def mark_watched(self, ep: Episode) -> None: ...
    async def on_transition(self, session: Session, event: str) -> None: ...
    async def play_next(self, ep: Episode, target: str) -> None: ...


class Tracker:
    def __init__(
        self,
        rules: Rules,
        hooks: TrackerHooks,
        *,
        clock: Clock = time.monotonic,
        sleep: Sleep = asyncio.sleep,
        log: logging.Logger | None = None,
    ) -> None:
        self.rules = rules
        self.hooks = hooks
        self._clock = clock
        self._sleep = sleep
        self.log = log or get_logger("tracker")
        self.session: Session | None = None
        self._player: Player | None = None
        self._target: Target | None = None
        self._poll_task: asyncio.Task | None = None
        self._countdown_task: asyncio.Task | None = None
        self._lock = asyncio.Lock()

    # --- queries ----------------------------------------------------------------------------------------

    @property
    def state(self) -> State:
        return self.session.state if self.session else State.IDLE

    @property
    def player(self) -> Player | None:
        return self._player

    def is_active(self) -> bool:
        return self.session is not None and (self.session.active or self.session.state is State.COUNTDOWN)

    # --- commands ---------------------------------------------------------------------------------------

    async def play(
        self,
        episode: Episode,
        target: Target,
        url: str,
        *,
        start_s: int = 0,
        quality: int | None = None,
        player_name: str | None = None,
        tokens: dict[str, Episode] | None = None,
        display_title: str | None = None,
        poster_url: str | None = None,
    ) -> Session:
        """Run PREPARING → OPENING → PLAYING (or FAILED) and return the session; polling continues in background.

        ``tokens`` are the stream tokens the service minted for this session (released by it when the
        session ends); the tracker only carries them.
        """
        async with self._lock:
            now = self._clock()
            await self._cancel_current(now)
            session = Session(
                episode=episode,
                target=target.name,
                url=url,
                quality=quality,
                start_s=start_s,
                duration_s=episode.duration_s,
                started_at=now,
                tokens=dict(tokens or {}),
                display_title=display_title,
                poster_url=poster_url,
            )
            session.transition(State.PREPARING, now)
            self.session, self._target = session, target
            await self.hooks.on_transition(session, "preparing")
            event(
                self.log, "play.preparing", slug=episode.anime_slug, episode=episode.code, target=target.name
            )

            if not await self._prepare(target):
                return await self._fail(session, "tv")

            players = self._ordered_players(target, player_name)
            if not players:
                return await self._fail(session, "player")
            session.transition(State.OPENING, self._clock())
            await self.hooks.on_transition(session, "opening")
            for index, player in enumerate(players[:2]):
                if index == 1:
                    session.transition(State.OPENING_ALT, self._clock())
                    await self.hooks.on_transition(session, "opening_alt")
                if await self._open(player, session):
                    self._player = player
                    session.player_name = player.name
                    session.seek_honoured = player.supports_seek or start_s == 0
                    session.transition(State.PLAYING, self._clock())
                    await self.hooks.on_transition(session, "playing")
                    event(
                        self.log,
                        "play.playing",
                        slug=episode.anime_slug,
                        episode=episode.code,
                        player=player.name,
                    )
                    self._poll_task = asyncio.create_task(self._poll_loop(session, player))
                    return session
            return await self._fail(session, "player")

    async def pause(self) -> Session | None:
        s = self.session
        if s is None or s.state is not State.PLAYING or self._player is None:
            return None
        await self._player.pause()
        await self._to(s, State.PAUSED, "paused")
        return s

    async def resume(self) -> Session | None:
        s = self.session
        if s is None or s.state is not State.PAUSED or self._player is None:
            return None
        await self._player.resume()
        s.transition(State.PLAYING, self._clock())
        await self.hooks.on_transition(s, "resumed")
        return s

    async def seek(self, position_s: int, *, relative: bool = False) -> Session | None:
        """Jump to ``position_s`` (or by it, ``relative``) in the running episode: DLNA ``Seek`` / cast
        ``media_seek``. None when nothing plays; :class:`SeekUnsupported` for a player that cannot (webOS browser).
        The target is clamped to ``0 … duration − 5 s`` so a seek never ends the episode by itself."""
        s = self.session
        player = self._player
        if s is None or s.state not in (State.PLAYING, State.PAUSED) or player is None:
            return None
        if not player.supports_seek:
            raise SeekUnsupported(player.name)
        if relative:
            await self._refresh_position(s)
        await self._seek_to(s, player, s.position_s + position_s if relative else position_s)
        return s

    async def _seek_to(self, s: Session, player: Player, wanted: int, *, skip: str | None = None) -> int:
        """The jump behind :meth:`seek` and the opening skip: clamp to ``0 … duration − 5 s``, seek the player, record
        the position and push it to HA. ``skip`` names the kind of skip (logged as ``play.skip``, else ``play.seek``)."""
        upper = max(0, s.duration_s - SEEK_END_MARGIN_S) if s.duration_s else None
        wanted = max(0, min(int(wanted), upper) if upper is not None else int(wanted))
        before = s.position_s
        await player.seek(wanted)
        s.position_s = wanted
        s.updated_at = self._clock()
        s.end_seen_at = None
        if skip:
            event(
                self.log,
                "play.skip",
                kind=skip,
                slug=s.episode.anime_slug,
                episode=s.episode.code,
                at=before,
                to=wanted,
            )
        else:
            event(self.log, "play.seek", slug=s.episode.anime_slug, episode=s.episode.code, to=wanted)
        await self.hooks.on_transition(s, "seeked")
        return wanted

    async def stop(self) -> Session | None:
        """«стоп»: save position, stop the TV player, or cancel a running countdown. Returns the final session."""
        async with self._lock:
            s = self.session
            if s is None:
                return None
            if s.state in (State.ENDED, State.COUNTDOWN):
                return await self._stop_after_end(s)
            if s.state not in (State.PLAYING, State.PAUSED):
                return None
            await self._refresh_position(s)
            await self._stop_poll()
            if s.state not in (State.PLAYING, State.PAUSED):  # the episode ended while the position was read
                return await self._stop_after_end(s)
            await self._clear_next(s)
            await self._stop_player()
            if s.state not in (State.PLAYING, State.PAUSED):
                return await self._stop_after_end(s)
            await self._to(s, State.STOPPED, "stopped")
            s.transition(State.IDLE, self._clock())
            await self.hooks.on_transition(s, "idle")
            return s

    async def _stop_after_end(self, s: Session) -> Session | None:
        """A stop that finds the episode already over: cancel the countdown (so nothing autoplays) and go idle."""
        await self._cancel_countdown()
        if not s.can(State.IDLE):
            return None
        s.transition(State.IDLE, self._clock())
        await self.hooks.on_transition(s, "countdown_cancelled")
        return s

    async def current_position(self) -> int:
        s = self.session
        if s is None:
            return 0
        if s.state in (State.PLAYING, State.PAUSED):
            await self._refresh_position(s)
        return s.position_s

    async def shutdown(self) -> None:
        """Graceful shutdown: save position and stop the background tasks (the TV keeps playing)."""
        await self._cancel_countdown()
        await self._stop_poll()
        s = self.session
        if s and s.state in (State.PLAYING, State.PAUSED):
            await self._refresh_position(s)
            await self._save(s)

    # --- internals: prepare / open ----------------------------------------------------------------------------

    async def _prepare(self, target: Target) -> bool:
        if target.preparer is None:
            return True
        try:
            return await self._with_timeout(target.preparer.prepare(), self.rules.prepare_timeout_s)
        except TargetError as e:
            event(self.log, "prepare.failed", level=logging.WARNING, target=target.name, error=str(e))
            return False
        except Exception as e:  # noqa: BLE001 - HA/network errors are not fatal for the service
            event(self.log, "prepare.error", level=logging.ERROR, target=target.name, error=repr(e))
            return False

    def _open_at(self, session: Session, player: Player) -> tuple[int, bool]:
        """Where the stream is opened and whether that skips the opening: a player that cannot seek starts from 0;
        with «Пропускать опенинги» a start inside the episode's opening becomes the end of the opening."""
        if not player.supports_seek:
            return 0, False
        start, ep = session.start_s, session.episode
        if (
            ep.intro_start_s is not None
            and ep.intro_end_s is not None
            and ep.intro_start_s <= start < ep.intro_end_s
            and self.hooks.skip_opening_enabled()
        ):
            return ep.intro_end_s, True
        return start, False

    async def _open(self, player: Player, session: Session) -> bool:
        try:
            refresh = getattr(player, "refresh_capabilities", None)
            if refresh is not None:  # a player that learns from its device whether it can seek
                await refresh()
        except Exception as e:  # noqa: BLE001 - the open below decides
            event(
                self.log, "player.capabilities_failed", level=logging.INFO, player=player.name, error=repr(e)
            )
        start, skipping = self._open_at(session, player)
        try:
            if hasattr(
                player, "media_duration_s"
            ):  # DLNA metadata: some renderers seek only with duration/size
                player.media_duration_s = session.duration_s or session.episode.duration_s
            if hasattr(player, "media_title"):  # readable title; DLNA adds a per-play mark (dlna.play_title)
                ep = session.episode
                label = f"S{ep.season}E{ep.number}" if getattr(ep, "season", None) else f"E{ep.number}"
                player.media_title = session.display_title or (
                    f"{getattr(ep, 'anime_title', None) or ep.anime_slug} {label}"
                )
            if hasattr(player, "media_image"):
                player.media_image = session.poster_url
            if not await self._with_timeout(player.open(session.url, start), self.rules.open_timeout_s):
                event(self.log, "open.timeout", level=logging.WARNING, player=player.name)
                return False
            t0 = self._clock()
            while self._clock() - t0 < self.rules.open_timeout_s:
                if await player.is_playing():
                    session.begin_s = session.position_s = start
                    if skipping:
                        session.opening_done = True
                        event(
                            self.log,
                            "play.skip",
                            kind="opening",
                            slug=session.episode.anime_slug,
                            episode=session.episode.code,
                            at=session.start_s,
                            to=start,
                            when="open",
                        )
                    return True
                await self._sleep(min(1.0, self.rules.poll_interval_s))
            event(self.log, "open.not_playing", level=logging.WARNING, player=player.name)
            return False
        except Exception as e:  # noqa: BLE001
            event(self.log, "open.failed", level=logging.WARNING, player=player.name, error=repr(e))
            return False

    async def _with_timeout(self, aw: Awaitable[None], timeout_s: float) -> bool:
        """Await ``aw`` under the injectable clock; False on timeout, re-raises its exception."""
        task = asyncio.ensure_future(aw)
        t0 = self._clock()
        try:
            while not task.done():
                if self._clock() - t0 >= timeout_s:
                    task.cancel()
                    with contextlib.suppress(asyncio.CancelledError, Exception):
                        await task
                    return False
                await self._sleep(min(1.0, self.rules.poll_interval_s))
            task.result()
            return True
        finally:
            if not task.done():
                task.cancel()

    @staticmethod
    def _ordered_players(target: Target, preferred: str | None) -> list[Player]:
        players = list(target.players)
        if preferred:
            players.sort(key=lambda p: 0 if p.name == preferred else 1)
        return players

    async def _fail(self, session: Session, reason: str) -> Session:
        session.fail_reason = reason
        session.transition(State.FAILED, self._clock())
        await self.hooks.on_transition(session, "failed")
        event(self.log, "play.failed", level=logging.WARNING, reason=reason, slug=session.episode.anime_slug)
        session.transition(State.IDLE, self._clock())
        return session

    # --- internals: polling -----------------------------------------------------------------------------------

    async def _poll_loop(self, session: Session, player: Player) -> None:
        try:
            await self._arm_next(session, player)
            while session.state in (State.PLAYING, State.PAUSED):
                await self._sleep(self._poll_delay(session, player))
                if self.session is not session or session.state not in (State.PLAYING, State.PAUSED):
                    return
                try:
                    pos = await player.position()
                except Exception as e:  # noqa: BLE001
                    event(self.log, "poll.error", level=logging.WARNING, error=repr(e))
                    pos = None
                async with self._lock:
                    # state changes run under the tracker lock, so a stop or a new play never interleaves with the
                    # end flow; the poll that waited for the lock re-checks that the session is still its own
                    if self.session is not session or session.state not in (State.PLAYING, State.PAUSED):
                        return
                    now = self._clock()
                    expected = session.position_s + (
                        now - session.updated_at
                        if session.state is State.PLAYING and session.updated_at
                        else 0
                    )
                    rolled = False
                    if pos is not None:
                        if session.playing_uri(pos.track_uri) == "next":
                            await self._advance(session, player, now)
                            rolled = True
                        else:
                            self._note_rewind(session, pos)
                    if (
                        not rolled
                        and session.skip_next_at is not None
                        and now - session.skip_next_at >= self.rules.next_grace_s
                    ):  # the ending skip told the TV to switch and it did not: the countdown flow takes over
                        event(
                            self.log, "end.tv_did_not_advance", slug=session.episode.anime_slug, skip="ending"
                        )
                        await self._clear_next(session)
                        await self._ended(session)
                        return
                    if pos is not None and await self._undo_tv_resume(session, player, pos, now):
                        continue  # the TV is back at the episode's start: this poll's position is not the episode's
                    if not await self._apply(session, player, session.tick(pos, now, self.rules), now):
                        return
                    if (
                        not rolled
                        and pos is not None
                        and session.state in (State.PLAYING, State.PAUSED)
                        and abs(session.position_s - expected) > JUMP_S
                    ):
                        # seeked on the TV itself (remote, cast app): HA's progress bar must not keep extrapolating
                        await self.hooks.on_transition(session, "jumped")
                    if not await self._skip_markers(session, player, pos, now):
                        return
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 - keep the service alive, surface in logs
            event(self.log, "poll.crashed", level=logging.ERROR, error=repr(e))
            session.fail_reason = "tracker"
            if session.can(State.FAILED):
                session.transition(State.FAILED, self._clock())
                await self.hooks.on_transition(session, "failed")
                session.transition(State.IDLE, self._clock())

    async def _apply(self, session: Session, player: Player, actions: list[str], now: float) -> bool:
        """Perform the tick's actions; False when the poll loop must end (the session left PLAYING/PAUSED)."""
        for action in actions:
            if action == "save":
                await self._save(session)
            elif action == "watched":
                await self.hooks.mark_watched(session.episode)
                event(self.log, "progress.watched", slug=session.episode.anime_slug, ep=session.episode.code)
            elif action == "paused":
                await self._to(session, State.PAUSED, "paused")
            elif action == "playing":
                session.transition(State.PLAYING, now)
                await self.hooks.on_transition(session, "resumed")
            elif action == "ended":
                if session.next_url is not None and not self._grace_over(session, now):
                    return True  # the TV should switch to the queued item by itself; keep polling
                if session.next_url is not None:
                    event(self.log, "end.tv_did_not_advance", slug=session.episode.anime_slug)
                    await self._clear_next(session)
                await self._ended(session)
                return False
            elif action == "stopped":
                await self._clear_next(session)
                await self._to(session, State.STOPPED, "stopped")
                session.transition(State.IDLE, self._clock())
                await self.hooks.on_transition(session, "idle")
                return False
        return True

    def _grace_over(self, session: Session, now: float) -> bool:
        """Natural end with a queued next: give the renderer ``next_grace_s`` to switch on its own."""
        if session.end_seen_at is None:
            session.end_seen_at = now
            event(self.log, "end.waiting_tv", slug=session.episode.anime_slug, ep=session.episode.code)
            return False
        return now - session.end_seen_at >= self.rules.next_grace_s

    async def _undo_tv_resume(self, session: Session, player: Player, pos: PositionInfo, now: float) -> bool:
        """The LG resumes an item it played before at the spot it remembers for the DIDL title, over the start it was
        given: an episode watched to its ending opens at the ending, the ending skip moves on to the next one, which
        jumps to its ending too. A jump ahead within ``TV_RESUME_WINDOW_S`` of the episode's start is that jump, not the
        user: seek back to where the episode was opened, once, before progress, «watched» or a skip act on it.
        True = the poll was spent on the seek."""
        if (
            session.resume_undone
            or not getattr(player, "resumes_by_title", False)
            or session.state is not State.PLAYING
            or pos.state != "playing"
            or now - session.started_at > TV_RESUME_WINDOW_S
            or pos.position_s - (session.begin_s + (now - session.started_at)) <= JUMP_S
        ):
            return False
        session.resume_undone = True
        ep = session.episode
        event(
            self.log,
            "play.tv_resume_undone",
            slug=ep.anime_slug,
            episode=ep.code,
            tv_at=pos.position_s,
            to=session.begin_s,
        )
        try:
            await self._seek_to(session, player, session.begin_s)
        except Exception as e:  # noqa: BLE001 - a refused seek must not fail the playback
            event(
                self.log, "play.tv_resume_undo_failed", level=logging.WARNING, episode=ep.code, error=repr(e)
            )
            return False
        return True

    def _note_rewind(self, session: Session, pos: PositionInfo) -> None:
        """The remote's Previous restarts the current item on the LG: nothing to do, just log it."""
        if pos.position_s < 5 and session.position_s >= REWIND_MIN_S and pos.state in ("playing", "paused"):
            event(
                self.log,
                "play.rewound",
                source="tv",
                slug=session.episode.anime_slug,
                ep=session.episode.code,
            )

    # --- internals: skipping the opening / the ending ---------------------------------------------------------

    def _pending_marks(self, session: Session, player: Player) -> list[int]:
        """Positions (s) of the timecodes that would still act: the opening's start (a seek can be done), the
        ending's start. Empty when the user's toggles are off, the page had none, or they are used up."""
        ep, marks = session.episode, []
        if (
            not session.opening_done
            and ep.intro_start_s is not None
            and ep.intro_end_s is not None
            and player.supports_seek
            and self.hooks.skip_opening_enabled()
        ):
            marks.append(ep.intro_start_s)
        if not session.ending_done and ep.outro_start_s is not None and self.hooks.skip_ending_enabled():
            marks.append(ep.outro_start_s)
        return marks

    def _poll_delay(self, session: Session, player: Player) -> float:
        """The sleep before the next poll: ``poll_interval_s``, shortened so a skip lands at its timecode (±1 s, the
        TV's resolution) instead of up to a whole interval late — the position is extrapolated from the last poll."""
        base = self.rules.poll_interval_s
        if session.state is not State.PLAYING:
            return base
        if session.skip_next_at is not None:  # told the TV to switch: look for it soon
            return min(base, SKIP_WAIT_MIN_S)
        expected = session.position_s + max(0.0, self._clock() - session.updated_at)
        ahead = [m - expected for m in self._pending_marks(session, player) if m > expected]
        if not ahead or min(ahead) >= base:
            return base
        return min(base, max(min(ahead), SKIP_WAIT_MIN_S))

    async def _skip_markers(
        self, session: Session, player: Player, pos: PositionInfo | None, now: float
    ) -> bool:
        """Act on the episode's timecodes after a poll; False when the poll loop must end (the episode was finished).
        Never while PAUSED (nor with a poll that did not say "playing")."""
        if pos is None or pos.state != "playing" or session.state is not State.PLAYING:
            return True
        ep = session.episode
        if (
            not session.opening_done
            and ep.intro_start_s is not None
            and ep.intro_end_s is not None
            and self.hooks.skip_opening_enabled()
        ):
            await self._skip_opening(session, player, ep.intro_start_s, ep.intro_end_s)
        if (
            not session.ending_done
            and ep.outro_start_s is not None
            and session.state is State.PLAYING
            and session.position_s >= ep.outro_start_s
            and self.hooks.skip_ending_enabled()
        ):
            return await self._skip_ending(session, player, now)
        return True

    async def _skip_opening(self, session: Session, player: Player, start_s: int, end_s: int) -> None:
        position = session.position_s
        if position < start_s:
            return  # not there yet (a cold open): ``_poll_delay`` aims the next poll at its start
        session.opening_done = True  # one try per episode: a seek back into it is the user's choice
        if position >= end_s - SKIP_LEFT_MIN_S:
            return  # resumed past it, seeked beyond it, or hardly anything left
        ep = session.episode
        if not player.supports_seek:  # the webOS browser launch: no seeking, so no skipping mid-episode
            event(
                self.log,
                "play.skip_unsupported",
                kind="opening",
                slug=ep.anime_slug,
                episode=ep.code,
                player=player.name,
            )
            return
        try:
            await self._seek_to(session, player, end_s, skip="opening")
        except Exception as e:  # noqa: BLE001 - a refused seek must not fail the playback
            event(
                self.log,
                "play.skip_failed",
                level=logging.WARNING,
                kind="opening",
                episode=ep.code,
                error=repr(e),
            )

    async def _skip_ending(self, session: Session, player: Player, now: float) -> bool:
        """The ending starts: finish the episode as a natural end would (the end mark first). With the next episode
        queued on the renderer it is switched to at once; else the ENDED flow runs (countdown / ask / no next).
        False = the poll loop ends (ENDED); True = waiting for the TV to switch."""
        session.ending_done = True
        ep = session.episode
        event(
            self.log, "play.skip", kind="ending", slug=ep.anime_slug, episode=ep.code, at=session.position_s
        )
        if session.next_url is not None and getattr(player, "supports_next_uri", False):
            await self._mark_finished(session)
            try:
                await player.skip_to_next()
            except Exception as e:  # noqa: BLE001 - the countdown flow still starts the next episode
                event(
                    self.log,
                    "play.skip_failed",
                    level=logging.WARNING,
                    kind="ending",
                    episode=ep.code,
                    error=repr(e),
                )
            else:
                session.skip_next_at = now  # the next poll sees the TV on the queued URI, ``_advance`` rolls
                return True
        await self._clear_next(session)
        await self._ended(session)
        return False

    async def _mark_finished(self, session: Session) -> None:
        """The episode is over (natural end, ending skip, TV advanced): full position, the end mark once."""
        if session.duration_s:
            session.position_s = session.duration_s
        if not session.watched:
            session.watched = True
            await self.hooks.mark_watched(session.episode)
            event(self.log, "progress.watched", slug=session.episode.anime_slug, ep=session.episode.code)

    # --- internals: TV-side playlist --------------------------------------------------------------------------

    async def _arm_next(self, session: Session, player: Player) -> None:
        """Queue the next episode on the renderer (autoplay on, player supports it, a next exists)."""
        if not getattr(player, "supports_next_uri", False) or not self.hooks.autoplay_enabled():
            return
        try:
            next_ep = await self.hooks.next_episode(session.episode)
            session.next_episode = next_ep
            if next_ep is None:
                return
            stream = await self.hooks.next_stream(session, next_ep)
            if stream is None:
                event(self.log, "next.unavailable", level=logging.WARNING, episode=next_ep.code)
                return
            await player.set_next(
                stream.url, duration_s=stream.duration_s or next_ep.duration_s, title=stream.title
            )
        except Exception as e:  # noqa: BLE001 - the countdown flow still handles the end
            event(self.log, "next.set_failed", level=logging.WARNING, error=repr(e))
            return
        session.next_url = stream.url
        if stream.quality:
            session.next_quality = stream.quality
        event(self.log, "play.next_set", slug=next_ep.anime_slug, episode=next_ep.code, player=player.name)

    async def _advance(self, session: Session, player: Player, now: float) -> None:
        """The renderer is playing the queued item: finalise the previous episode and roll the session."""
        next_ep, next_url = session.next_episode, session.next_url
        assert next_ep is not None and next_url is not None
        if (
            session.end_seen_at is not None
            or session.skip_next_at is not None
            or session.reached_watched(self.rules)
        ):
            await self._mark_finished(session)
        await self._save(session)
        previous = session.roll(next_ep, next_url, now, quality=session.next_quality)
        if session.state is State.PAUSED:  # the TV only switches while playing
            session.transition(State.PLAYING, now)
        event(
            self.log,
            "play.advanced",
            source="tv",
            slug=next_ep.anime_slug,
            previous=previous.code,
            episode=next_ep.code,
        )
        await self.hooks.on_transition(session, "advanced")
        await self._arm_next(session, player)

    async def _clear_next(self, session: Session) -> None:
        """Drop the queued item on the renderer (stop, cancel, fallback) so it cannot auto-advance later."""
        if session.next_url is None:
            return
        session.next_url = None
        if self._player is None:
            return
        try:
            await self._player.clear_next()
        except Exception as e:  # noqa: BLE001
            event(self.log, "next.clear_failed", level=logging.WARNING, error=repr(e))

    async def _ended(self, session: Session) -> None:
        await self._mark_finished(session)
        await self._to(session, State.ENDED, "ended")
        await self._stop_player()
        next_ep = await self.hooks.next_episode(session.episode)
        session.next_episode = next_ep
        now = self._clock()
        if next_ep is None:
            session.transition(State.IDLE, now)
            await self.hooks.on_transition(session, "no_next")
            return
        if self.hooks.autoplay_enabled():
            if not await self._tv_on(session):
                return
            session.transition(State.COUNTDOWN, now)
            session.countdown_until = now + self.rules.countdown_s
            await self.hooks.on_transition(session, "countdown")
            self._countdown_task = asyncio.create_task(self._countdown(session, next_ep))
            return
        session.transition(State.IDLE, now)
        await self.hooks.on_transition(session, "ended_ask")

    async def _countdown(self, session: Session, next_ep: Episode) -> None:
        await self._sleep(self.rules.countdown_s)
        if self.session is not session or session.state is not State.COUNTDOWN:
            return
        self._countdown_task = None
        if not await self._tv_on(session):  # turned off during the countdown
            return
        event(self.log, "autoplay.next", slug=next_ep.anime_slug, episode=next_ep.code)
        try:
            await self.hooks.play_next(next_ep, session.target)
        except Exception as e:  # noqa: BLE001
            event(self.log, "autoplay.failed", level=logging.ERROR, error=repr(e))
            if session.state is State.COUNTDOWN:
                session.transition(State.IDLE, self._clock())
                await self.hooks.on_transition(session, "idle")

    async def _tv_on(self, session: Session) -> bool:
        """Autoplay never powers a TV on: its start runs the prepare script, which wakes a TV that is off. A TV the
        user turned off (or that is not known to be on) ends the session here, quietly — no countdown, no message.
        False = the session went IDLE."""
        preparer = self._target.preparer if self._target is not None else None
        if preparer is None or await preparer.tv_on():
            return True
        event(self.log, "autoplay.tv_off", slug=session.episode.anime_slug, target=session.target)
        session.transition(State.IDLE, self._clock())
        await self.hooks.on_transition(session, "idle")
        return False

    # --- internals: helpers -----------------------------------------------------------------------------------

    async def _to(self, session: Session, state: State, name: str) -> None:
        """Transition that leaves PLAYING/PAUSED: saves progress first (every transition saves)."""
        if session.state in (State.PLAYING, State.PAUSED):
            await self._save(session)
        session.transition(state, self._clock())
        await self.hooks.on_transition(session, name)

    async def _save(self, session: Session) -> None:
        await self.hooks.save_progress(session.episode, session.position_s, session.duration_s)
        session.mark_saved(self._clock())

    async def _refresh_position(self, session: Session) -> None:
        if self._player is None:
            return
        try:
            pos = await self._player.position()
        except Exception:  # noqa: BLE001
            return
        if pos is not None and (pos.position_s > 0 or pos.state in ("playing", "paused")):
            session.position_s = int(pos.position_s)
            if pos.duration_s:
                session.duration_s = pos.duration_s

    async def _stop_player(self) -> None:
        if self._player is None:
            return
        try:
            await self._player.stop()
        except Exception as e:  # noqa: BLE001
            event(self.log, "player.stop_failed", level=logging.WARNING, error=repr(e))

    async def _stop_poll(self) -> None:
        task, self._poll_task = self._poll_task, None
        if task and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def _cancel_countdown(self) -> None:
        task, self._countdown_task = self._countdown_task, None
        if task and task is not asyncio.current_task():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task

    async def _cancel_current(self, now: float) -> None:
        s = self.session
        if s is None:
            return
        await self._cancel_countdown()
        await self._stop_poll()
        if s.state in (State.PLAYING, State.PAUSED):
            await self._refresh_position(s)
            await self._save(s)
            await self._clear_next(s)
            await self._stop_player()
            if s.can(State.STOPPED):  # the state may have moved on while the player stopped
                s.transition(State.STOPPED, now)
            event(self.log, "play.replaced", slug=s.episode.anime_slug, episode=s.episode.code)
        if s.state is not State.IDLE:
            if s.can(State.IDLE):
                s.transition(State.IDLE, now)
            await self.hooks.on_transition(s, "cancelled")
        self._player = None
