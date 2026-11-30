"""PlayMediaPlayer: any ``media_player`` that plays a URL through ``media_player.play_media``.

Unlike a Chromecast, such an entity promises nothing beyond playing the URL: it may lack the SEEK feature and may
report no ``media_position`` at all. So seeking is attempted only when the entity's ``supported_features`` has SEEK
(otherwise the episode starts at 0 and ``supports_seek`` says so), and while the entity is playing without a
position the session stays alive with a position estimated from the time that passed.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from ..ha.bridge import HassBridge
from .base import PlayerError, PositionInfo
from .cast import CastPlayer, _map_state

log = logging.getLogger(__name__)

FEATURE_SEEK = 2  # MediaPlayerEntityFeature.SEEK


class PlayMediaPlayer(CastPlayer):
    name = "play_media"

    def __init__(
        self,
        ha: HassBridge,
        entity_id: str,
        *,
        play_wait_s: float = 15.0,
        poll_s: float = 1.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        super().__init__(
            ha, entity_id, cast_extra=False, play_wait_s=play_wait_s, poll_s=poll_s, sleep=sleep, now=now
        )
        self._monotonic = monotonic
        self._base_s = 0.0  # position estimate: where the episode was at ``_since``
        self._since: float | None = None  # when the estimate last started running (None: not running)
        self._opened = False

    async def refresh_capabilities(self) -> None:
        """Read whether the entity can seek (the tracker asks before it decides where to start)."""
        st = await self._ha.get_state(self.entity_id)
        features = (st or {}).get("attributes", {}).get("supported_features") or 0
        try:
            self.supports_seek = bool(int(features) & FEATURE_SEEK)
        except TypeError, ValueError:
            self.supports_seek = False

    async def open(self, url: str, start_s: int = 0) -> None:
        await self.refresh_capabilities()
        if start_s > 0 and not self.supports_seek:
            log.info("event=play_media_no_seek entity=%s start_s=%s", self.entity_id, start_s)
            start_s = 0
        await super().open(url, start_s)
        self._opened = True
        self._base_s, self._since = float(start_s), None

    async def seek(self, position_s: int) -> None:
        if not self.supports_seek:
            raise PlayerError("play_media: the player cannot seek")
        await super().seek(position_s)
        self._base_s, self._since = float(position_s), None

    async def position(self) -> PositionInfo | None:
        st = await self._ha.get_state(self.entity_id)
        if st is None:
            return None
        if st.get("attributes", {}).get("media_position") is not None:
            return await super().position()
        state = _map_state(str(st.get("state")))
        if not self._opened:
            return None
        now = self._monotonic()
        if state == "playing":
            if self._since is None:
                self._since = now
            pos = self._base_s + (now - self._since)
        else:
            if self._since is not None:
                self._base_s += now - self._since
                self._since = None
            pos = self._base_s
            if state == "stopped":
                self._opened = False
        return PositionInfo(int(pos), None, state)
