"""WebosLaunchPlayer: ``webostv.command system.launcher/open`` + media_player state polling.

The LG browser opens an mp4 in a small inline player that reports no position and cannot seek, so this player is the
fallback behind DLNA; ``supports_seek = False``. Also hosts ``leave_browser()``, which takes the browser off the
screen by opening a named app (the TV's own player before a DLNA start, a home app after the browser player stops)
without ever leaving the TV with no app in front.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from ..ha.bridge import HaError, HassBridge
from ..playback.base import NOT_READY_STATES, PlayerError, PositionInfo

log = logging.getLogger(__name__)

OPEN_URL_COMMAND = "system.launcher/open"


BROWSER_APP = "com.webos.app.browser"
LAUNCH_COMMAND = "system.launcher/launch"
CLOSE_COMMAND = "system.launcher/close"
DEFAULT_HOME_APP = ""  # the app opened after the browser player stops (empty: the TV's own player app)
PLAYER_APP = "com.webos.app.photovideo"  # Photo & Video: the TV's own player, the one DLNA plays in


async def leave_browser(
    ha: HassBridge,
    entity_id: str,
    *,
    front_app: str = PLAYER_APP,
    settle_s: float = 1.0,
    sleep=asyncio.sleep,
) -> None:
    """With the LG browser in front: open ``front_app`` straight away, then close the browser; nothing otherwise.

    The browser holds the DLNA renderer, so before a DLNA start it goes and the TV's own player (Photo & Video) is
    opened in its place; any other app in front (a home screen, a streaming app, an HDMI input) is left alone, the
    DLNA start brings Photo & Video to the front by itself. The named app (the TV's own player when none) is launched
    before the browser is closed,
    so the TV is never left with no app in front: webOS would then fall back to the last input, and selecting an HDMI
    input can wake CEC-connected devices that take the picture back a few seconds into the DLNA start. For the same
    reason this never sends EXIT.
    Silent when the TV is off; every step's failure is logged and skipped.
    """
    st = await ha.get_state(entity_id)
    if st is None or st.get("state") in NOT_READY_STATES:
        return
    if st.get("attributes", {}).get("app_id") != BROWSER_APP:
        return
    # with no app named the TV's own player takes the screen: closing the browser alone would leave nothing in front
    steps = [(LAUNCH_COMMAND, front_app or PLAYER_APP), (CLOSE_COMMAND, BROWSER_APP)]
    for command, app in steps:
        try:
            await ha.call_service(
                "webostv", "command", {"entity_id": entity_id, "command": command, "payload": {"id": app}}
            )
            log.info("event=webos_leave_browser command=%s app=%s", command, app)
        except HaError as exc:
            log.info("event=webos_leave_browser_failed command=%s app=%s err=%s", command, app, exc)
        await sleep(settle_s)


class WebosLaunchPlayer:
    name = "webos"
    supports_seek = False
    supports_next_uri = (
        False  # no playlist API on this path: the tracker's countdown handles the next episode
    )

    def __init__(
        self,
        ha: HassBridge,
        entity_id: str,
        *,
        assume_playing_after_open: bool = True,
        home_app: str = DEFAULT_HOME_APP,
    ) -> None:
        self._ha = ha
        self.entity_id = entity_id
        self._home_app = home_app
        self._assume_playing = assume_playing_after_open
        self._opened = False

    async def open(self, url: str, start_s: int = 0) -> None:
        if start_s:
            log.info("event=webos_no_seek start_s=%s", start_s)
        try:
            await self._ha.call_service(
                "webostv",
                "command",
                {"entity_id": self.entity_id, "command": OPEN_URL_COMMAND, "payload": {"target": url}},
            )
        except HaError as exc:
            raise PlayerError(f"webostv launcher/open failed: {exc}") from exc
        self._opened = True

    async def seek(self, position_s: int) -> None:
        raise PlayerError("the LG browser player cannot seek")

    async def set_next(
        self, url: str, *, size: int | None = None, duration_s: int | None = None, title: str = ""
    ) -> None:
        log.info("event=%s_next_unsupported url=%s", self.name, url)

    async def clear_next(self) -> None:
        return None

    async def skip_to_next(self) -> None:
        raise PlayerError("the LG browser player has no playlist")

    async def pause(self) -> None:
        await self._media("media_pause")

    async def resume(self) -> None:
        await self._media("media_play")

    async def stop(self) -> None:
        self._opened = False
        try:
            await self._media("media_stop")
        except PlayerError as exc:
            log.info("event=webos_stop_ignored err=%s", exc)
        # not EXIT: it leaves no app in front and the TV falls back to its last input (see leave_browser)
        await leave_browser(self._ha, self.entity_id, front_app=self._home_app)

    async def position(self) -> PositionInfo | None:
        """Position from the media_player attributes when webOS exposes one; otherwise only the state.

        The browser player reports no position. Returning ``None`` every poll would make the tracker
        declare the session stopped after a few unknown polls, so while the TV is on after a successful open
        we answer ``PositionInfo(0, None, "playing")`` (no progress, but the session lives until the TV goes
        off or the user stops it).
        """
        st = await self._ha.get_state(self.entity_id)
        if st is None:
            return None
        attrs: dict[str, Any] = st.get("attributes", {})
        state = _map_state(str(st.get("state")))
        pos = attrs.get("media_position")
        if pos is None:
            if state == "stopped":
                self._opened = False
                return PositionInfo(0, None, "stopped")
            if not self._opened:
                return None
            return PositionInfo(0, None, "playing" if self._assume_playing else "unknown")
        dur = attrs.get("media_duration")
        return PositionInfo(int(pos), int(dur) if dur is not None else None, state)

    async def is_playing(self) -> bool:
        state = await self._ha.state_of(self.entity_id)
        if state == "playing":
            return True
        if state in NOT_READY_STATES:
            self._opened = False
            return False
        return self._opened and self._assume_playing

    async def _media(self, service: str) -> None:
        try:
            await self._ha.call_service("media_player", service, {"entity_id": self.entity_id})
        except HaError as exc:
            raise PlayerError(f"media_player.{service} failed: {exc}") from exc


def _map_state(state: str) -> str:
    if state == "playing":
        return "playing"
    if state == "paused":
        return "paused"
    if state in NOT_READY_STATES or state == "idle":
        return "stopped"
    return "unknown"
