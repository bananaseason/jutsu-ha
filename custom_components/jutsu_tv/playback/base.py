"""Player and TargetPreparer protocols, PositionInfo, Target, TargetError: the contract between the tracker and the TVs.

The players (DLNA, Chromecast, webOS browser, plain ``play_media``) and the target preparer implement these; the
tracker only uses these.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

PlayerState = Literal["playing", "paused", "stopped", "unknown"]
NOT_READY_STATES = ("off", "unavailable", "unknown")  # HA media_player states meaning "TV not usable"


class TargetError(Exception):
    """The TV did not become ready in time (it did not switch on)."""


class PlayerError(Exception):
    """The player could not open or control the stream (the caller may try the alternative Player)."""


@dataclass(slots=True)
class PositionInfo:
    position_s: int
    duration_s: int | None = None
    state: PlayerState = "unknown"
    track_uri: str | None = None  # the URI the renderer is playing now (DLNA ``TrackURI``); None when unknown


@runtime_checkable
class Player(Protocol):
    name: str
    supports_seek: bool  # DLNA True, Chromecast True, webOS browser launch False
    supports_next_uri: bool  # DLNA True (SetNextAVTransportURI), webOS browser / cast False

    async def open(self, url: str, start_s: int = 0) -> None:
        """Open ``url`` on the TV; ``start_s`` is honoured only if ``supports_seek``."""
        ...

    async def set_next(
        self, url: str, *, size: int | None = None, duration_s: int | None = None, title: str = ""
    ) -> None:
        """Queue ``url`` as the item the renderer plays after the current one (TV-side playlist).

        Only meaningful when ``supports_next_uri``; the others are no-ops. The tracker then detects the
        switch through :attr:`PositionInfo.track_uri`.
        """
        ...

    async def clear_next(self) -> None: ...

    async def skip_to_next(self) -> None:
        """Switch to the item queued with :meth:`set_next` right now (DLNA ``Next``); the ending
        skip uses it. Raises :class:`PlayerError` where ``supports_next_uri`` is False."""
        ...

    async def seek(self, position_s: int) -> None: ...
    async def pause(self) -> None: ...
    async def resume(self) -> None: ...
    async def stop(self) -> None: ...
    async def position(self) -> PositionInfo | None: ...
    async def is_playing(self) -> bool: ...


@runtime_checkable
class TargetPreparer(Protocol):
    async def prepare(self) -> None:
        """Switch the TV on when needed, run the target's before-start script and wait until the TV entity is
        usable. Raises TargetError."""
        ...

    async def tv_on(self) -> bool:
        """Whether Home Assistant reports the TV on right now, without waking it (False when it cannot tell): autoplay
        starts the next episode only on a TV that is on, it never powers one on. Read from the target's power entity,
        which for a Chromecast is not the cast entity (that one is `off` whenever no cast app runs)."""
        ...


@dataclass(slots=True, frozen=True)
class AppStatus:
    """What the TV app says it plays (its ``/status``): the episode it is on and where, after any switch made in the
    app itself (autoplay, «next episode»)."""

    state: str  # playing | paused | buffering
    path: str = ""  # episode page, "<anime>/<season>/<episode>.html"
    slug: str = ""
    anime_title: str = ""
    title: str = ""  # the episode's own title
    season: int | None = None
    episode: int | None = None
    position_s: float = 0.0  # at the moment the app answered
    duration_s: float = 0.0
    quality: int | None = None


@runtime_checkable
class AppLauncher(Protocol):
    """A jut.su app on the TV that plays an episode by itself and writes its progress to the site (LG webOS)."""

    name: str

    async def installed(self) -> bool: ...

    def can_start_over(self) -> bool:
        """Whether the app (as ``installed()`` found it) can start an episode at 0:00."""
        ...

    async def play(self, path: str, *, slug: str = "", title: str = "", from_start: bool = False) -> None:
        """Open the episode page ``path`` in the app, at 0:00 with ``from_start``. Raises :class:`PlayerError`."""
        ...

    async def in_front(self) -> bool:
        """Whether the TV is on with the app in the foreground."""
        ...

    async def status(self) -> AppStatus | None:
        """What the app plays now; None when it plays nothing or cannot be asked."""
        ...


@dataclass(slots=True)
class Target:
    name: str  # the target key
    players: list[Player] = field(default_factory=list)
    preparer: TargetPreparer | None = None
    app: AppLauncher | None = (
        None  # the TV's own jut.su app: preferred over the players while it is installed
    )

    def player_named(self, name: str) -> Player | None:
        for p in self.players:
            if p.name == name:
                return p
        return None
