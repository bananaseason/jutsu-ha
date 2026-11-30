"""Playback session state machine, pure and clock-agnostic.

The :class:`Session` holds the state and position; :meth:`Session.transition` enforces the allowed edges and
:meth:`Session.tick` turns one player poll into a list of actions (``save``, ``watched``, ``ended`` ...).
The async driver that talks to the TV lives in :mod:`jutsu_tv.tracker.loop`.

States::

    IDLE -play-> PREPARING -ok-> OPENING -playing-> PLAYING -pause-> PAUSED -resume-> PLAYING
    PREPARING -timeout-> FAILED        OPENING -timeout-> OPENING_ALT -fail-> FAILED
    PLAYING -stop/TV off-> STOPPED     PLAYING -ended-> ENDED -next & autoplay-> COUNTDOWN -> PREPARING(next)
    ENDED -next & !autoplay-> IDLE     ENDED -no next-> IDLE      COUNTDOWN -stop-> IDLE
    any -play(other)-> PREPARING(other)
    PLAYING -TV advanced to the queued next (remote Next / natural end)-> PLAYING(next)   (``roll``)

Skipping (``Tracker`` with the user's «Пропускать опенинги / эндинги»): the episode's jut.su timecodes
(``Episode.intro_start_s / intro_end_s / outro_start_s``) are acted on once per kind and episode — the opening is
jumped over by a seek (or by opening the stream at its end), the ending finishes the episode like a natural end.
``Session.opening_done`` / ``ending_done`` record that and are reset by ``roll``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from urllib.parse import unquote

from ..config import TrackerConfig
from ..core.models import Episode
from ..playback.base import PositionInfo


class State(StrEnum):
    IDLE = "idle"
    PREPARING = "preparing"
    OPENING = "opening"
    OPENING_ALT = "opening_alt"
    PLAYING = "playing"
    PAUSED = "paused"
    STOPPED = "stopped"
    ENDED = "ended"
    COUNTDOWN = "countdown"
    FAILED = "failed"


ACTIVE_STATES = frozenset({State.PREPARING, State.OPENING, State.OPENING_ALT, State.PLAYING, State.PAUSED})
PROGRESS_STATES = frozenset({State.PLAYING, State.PAUSED})  # states with a meaningful position to save

TRANSITIONS: dict[State, frozenset[State]] = {
    State.IDLE: frozenset({State.PREPARING}),
    State.PREPARING: frozenset({State.OPENING, State.FAILED, State.IDLE}),
    State.OPENING: frozenset({State.PLAYING, State.OPENING_ALT, State.FAILED, State.IDLE}),
    State.OPENING_ALT: frozenset({State.PLAYING, State.FAILED, State.IDLE}),
    State.PLAYING: frozenset({State.PAUSED, State.STOPPED, State.ENDED, State.FAILED}),
    State.PAUSED: frozenset({State.PLAYING, State.STOPPED, State.ENDED, State.FAILED}),
    State.STOPPED: frozenset({State.IDLE}),
    State.ENDED: frozenset({State.COUNTDOWN, State.IDLE}),
    State.COUNTDOWN: frozenset({State.IDLE}),
    State.FAILED: frozenset({State.IDLE}),
}


class IllegalTransition(Exception):
    pass


@dataclass(slots=True)
class Rules:
    """The numbers the state machine needs; built from ``[tracker]`` + ``[playback]`` config."""

    poll_interval_s: float = 5
    save_interval_s: float = 60
    watched_ratio: float = 0.9
    end_margin_s: int = 3
    resume_min_s: int = 30
    resume_rewind_s: int = 5
    countdown_s: float = 0
    open_timeout_s: float = 25
    prepare_timeout_s: float = 20
    unknown_limit: int = 6  # consecutive polls without position before we assume the TV stopped
    next_grace_s: float = 15  # after the end with a queued next: how long the TV gets to switch by itself

    @classmethod
    def from_config(cls, tracker: TrackerConfig, *, open_timeout_s: float, prepare_timeout_s: float) -> Rules:
        return cls(
            poll_interval_s=tracker.poll_interval_s,
            save_interval_s=tracker.save_interval_s,
            watched_ratio=tracker.watched_ratio,
            end_margin_s=tracker.end_margin_s,
            next_grace_s=tracker.next_grace_s,
            resume_min_s=tracker.resume_min_s,
            resume_rewind_s=tracker.resume_rewind_s,
            countdown_s=tracker.autoplay_countdown_s,
            open_timeout_s=open_timeout_s,
            prepare_timeout_s=prepare_timeout_s,
        )


def resume_start(position_s: int | None, duration_s: int | None, rules: Rules) -> int:
    """Resume from ``pos - rewind`` only if ``resume_min < pos < watched_ratio * duration``."""
    pos = int(position_s or 0)
    if pos <= rules.resume_min_s:
        return 0
    if duration_s and pos >= rules.watched_ratio * duration_s:
        return 0
    return max(0, pos - rules.resume_rewind_s)


@dataclass(slots=True)
class Session:
    episode: Episode
    target: str
    url: str
    state: State = State.IDLE
    player_name: str = ""
    quality: int | None = None
    start_s: int = 0
    begin_s: int = 0  # where the TV opened this episode (0 after a roll): its own resume jump goes back here
    seek_honoured: bool = True
    position_s: int = 0
    duration_s: int | None = None
    started_at: float = 0.0
    updated_at: float = 0.0
    last_save_at: float | None = None
    unknown_polls: int = 0
    watched: bool = False
    fail_reason: str | None = None
    countdown_until: float | None = None
    next_episode: Episode | None = None
    next_url: str | None = None  # queued on the renderer (SetNextAVTransportURI); None = nothing queued
    next_quality: int | None = None  # quality of the queued stream (becomes ``quality`` on roll)
    end_seen_at: float | None = None  # natural end reached while a next is queued: waiting for the TV
    advanced: int = 0  # how many times the TV moved to the queued next within this session
    opening_done: bool = (
        False  # this episode's opening was skipped (or passed / refused): never skip it again
    )
    ending_done: bool = False  # this episode's ending was acted on: never again
    resume_undone: bool = False  # the TV's own resume jump at this episode's start was taken back: once
    skip_next_at: float | None = (
        None  # the ending skip told the TV to switch (``Next``) at this clock reading
    )
    tokens: dict[str, Episode] = field(default_factory=dict)  # stream tokens held for this session
    db_id: int = 0
    display_title: str | None = None  # «Anime — 6 серия», shown by the TV player (Cast metadata)
    poster_url: str | None = None  # artwork for the TV player's overlay
    history: list[State] = field(default_factory=list)

    # --- derived ----------------------------------------------------------------------------------------

    @property
    def active(self) -> bool:
        return self.state in ACTIVE_STATES

    @property
    def ratio(self) -> float:
        if not self.duration_s:
            return 0.0
        return min(1.0, self.position_s / self.duration_s)

    @property
    def progress_pct(self) -> int:
        return round(self.ratio * 100)

    # --- transitions ------------------------------------------------------------------------------------

    def can(self, to: State) -> bool:
        return to is State.PREPARING or to in TRANSITIONS[self.state]

    def transition(self, to: State, now: float) -> State:
        """Move to ``to``; ``PREPARING`` is reachable from anywhere ("play other cancels current")."""
        if not self.can(to):
            raise IllegalTransition(f"{self.state} -> {to}")
        previous = self.state
        self.history.append(previous)
        self.state = to
        self.updated_at = now
        if to is State.COUNTDOWN:
            self.countdown_until = None  # set by the driver with its own rules
        if to is State.PLAYING and previous in (State.OPENING, State.OPENING_ALT):
            self.started_at = now
            self.last_save_at = now
            self.unknown_polls = 0
        return previous

    def roll(self, episode: Episode, url: str, now: float, *, quality: int | None = None) -> Episode:
        """The renderer moved on to the queued next item: this session now tracks ``episode`` from 0.

        No state change (still PLAYING/PAUSED); the previous episode must have been finalised by the driver.
        Returns the previous episode.
        """
        previous = self.episode
        self.episode, self.url = episode, url
        self.start_s = self.begin_s = self.position_s = 0
        self.duration_s = episode.duration_s
        self.started_at = self.updated_at = self.last_save_at = now
        self.unknown_polls = 0
        self.watched = False
        self.seek_honoured = True
        self.next_episode = self.next_url = self.end_seen_at = None
        self.opening_done = self.ending_done = self.resume_undone = False
        self.skip_next_at = None
        self.advanced += 1
        if quality:
            self.quality = quality
        return previous

    def playing_uri(self, track_uri: str | None) -> str | None:
        """Classify a renderer-reported URI: ``"current"``, ``"next"`` or ``None`` (unknown / not ours)."""
        if not track_uri:
            return None
        uri = _norm_uri(track_uri)
        if uri == _norm_uri(self.url):
            return "current"
        if self.next_url is not None and uri == _norm_uri(self.next_url):
            return "next"
        return None

    # --- polling -------------------------------------------------------------------------------------------

    def tick(self, pos: PositionInfo | None, now: float, rules: Rules) -> list[str]:
        """Apply one poll result while PLAYING/PAUSED; returns the actions the driver must perform, in order.

        Actions: ``playing`` (resume detected), ``paused``, ``watched`` (mark on the site), ``save``
        (periodic progress save), ``ended`` (natural end), ``stopped`` (player idle / TV off before the end).
        The driver performs the state transitions; ``tick`` only reads and records.
        """
        if self.state not in PROGRESS_STATES:
            return []
        actions: list[str] = []
        if pos is None or pos.state == "unknown" and pos.duration_s is None:
            self.unknown_polls += 1
            if self.unknown_polls >= rules.unknown_limit:
                # the renderer is gone (TV turned off, off the network): a stop, never the episode's end — an "end"
                # here started autoplay, which woke the TV the user had just turned off
                self.unknown_polls = 0
                return ["stopped"]
            return []
        self.unknown_polls = 0
        if pos.duration_s:
            self.duration_s = pos.duration_s
        if pos.position_s > 0 or pos.state in ("playing", "paused"):
            self.position_s = max(0, int(pos.position_s))
        self.updated_at = now

        if pos.state == "stopped":
            return ["ended"] if self.reached_watched(rules) or self._at_end(rules) else ["stopped"]
        if pos.state == "paused" and self.state is State.PLAYING:
            actions.append("paused")
        elif pos.state == "playing" and self.state is State.PAUSED:
            actions.append("playing")

        if not self.watched and self.reached_watched(rules):
            self.watched = True
            actions.append("watched")
        if self._at_end(rules):
            actions.append("ended")
            return actions
        if self.last_save_at is None or now - self.last_save_at >= rules.save_interval_s:
            actions.append("save")
        return actions

    def reached_watched(self, rules: Rules) -> bool:
        return bool(self.duration_s) and self.ratio >= rules.watched_ratio

    def _at_end(self, rules: Rules) -> bool:
        return bool(self.duration_s) and self.position_s >= self.duration_s - rules.end_margin_s

    def mark_saved(self, now: float) -> None:
        self.last_save_at = now

    def snapshot(self) -> dict:
        """JSON-friendly view for ``/status`` and HA state push."""
        return {
            "state": str(self.state),
            "slug": self.episode.anime_slug,
            "episode_id": self.episode.id,
            "season": self.episode.season,
            "episode": self.episode.number,
            "target": self.target,
            "player": self.player_name,
            "quality": self.quality,
            "position_s": self.position_s,
            "duration_s": self.duration_s,
            "progress_pct": self.progress_pct,
            "watched": self.watched,
            "seek_honoured": self.seek_honoured,
            "fail_reason": self.fail_reason,
            "next_episode_id": self.next_episode.id if self.next_episode else None,
            "next_queued": self.next_url is not None,
        }


def _norm_uri(uri: str) -> str:
    """Renderers may re-encode the URI they were given; compare decoded, trimmed forms."""
    return unquote(uri.strip()).rstrip("/")
