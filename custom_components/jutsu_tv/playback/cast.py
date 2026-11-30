"""CastPlayer: a Chromecast / Google TV (or any ``media_player`` that plays a URL) via ``media_player.play_media``.

``play_media`` (video/mp4), ``media_seek`` and ``media_position`` do the work. The cast integration reports
``media_position`` together with ``media_position_updated_at``; while playing we extrapolate from that timestamp so
the tracker gets a live position between state updates. With ``cast_extra=False`` the call carries no Chromecast
``extra`` (title, thumbnail, stream type): the generic path for players that only take a URL and a content type.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from ..ha.bridge import HaError, HassBridge
from ..playback.base import NOT_READY_STATES, PlayerError, PlayerState, PositionInfo

log = logging.getLogger(__name__)

CONTENT_TYPE = "video/mp4"
STATE_MAP: dict[str, PlayerState] = {"playing": "playing", "paused": "paused", "idle": "stopped"}


class CastPlayer:
    name = "cast"
    supports_seek = True
    supports_next_uri = (
        False  # no playlist API on this path: the tracker's countdown handles the next episode
    )

    def __init__(
        self,
        ha: HassBridge,
        entity_id: str,
        *,
        cast_extra: bool = True,
        play_wait_s: float = 15.0,
        poll_s: float = 1.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        now: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._ha = ha
        self.entity_id = entity_id
        self._cast_extra = cast_extra
        self._play_wait_s = play_wait_s
        self._poll_s = poll_s
        self._sleep = sleep
        self._now = now

    media_title: str | None = (
        None  # set by the tracker before open(): shown by the receiver instead of the app name
    )
    media_image: str | None = None  # poster URL for the receiver overlay

    async def open(self, url: str, start_s: int = 0) -> None:
        data: dict[str, Any] = {"media_content_id": url, "media_content_type": CONTENT_TYPE}
        if self._cast_extra:
            data["extra"] = self._extra()
        await self._call("play_media", data)
        if start_s > 0:
            if not await self._wait_playing():
                raise PlayerError("cast: not playing after play_media")
            await self.seek(start_s)

    def _extra(self) -> dict[str, Any]:
        extra: dict[str, Any] = {}
        if self.media_title:
            extra["title"] = self.media_title
            extra["metadata"] = {"metadataType": 0, "title": self.media_title}
        if self.media_image:
            extra["thumb"] = self.media_image
            extra.setdefault("metadata", {"metadataType": 0})["images"] = [{"url": self.media_image}]
        extra["stream_type"] = "BUFFERED"  # seekable in the receiver UI; LIVE would hide the progress bar
        return extra

    async def _wait_playing(self) -> bool:
        waited = 0.0
        while waited <= self._play_wait_s:
            if await self.is_playing():
                return True
            await self._sleep(self._poll_s)
            waited += self._poll_s
        return False

    async def seek(self, position_s: int) -> None:
        await self._call("media_seek", {"seek_position": int(position_s)})

    async def set_next(
        self, url: str, *, size: int | None = None, duration_s: int | None = None, title: str = ""
    ) -> None:
        log.info("event=%s_next_unsupported url=%s", self.name, url)

    async def clear_next(self) -> None:
        return None

    async def skip_to_next(self) -> None:
        raise PlayerError("cast: no playlist, nothing queued to switch to")

    async def pause(self) -> None:
        await self._call("media_pause")

    async def resume(self) -> None:
        await self._call("media_play")

    async def stop(self) -> None:
        await self._call("media_stop")

    async def position(self) -> PositionInfo | None:
        st = await self._ha.get_state(self.entity_id)
        if st is None:
            return None
        attrs: dict[str, Any] = st.get("attributes", {})
        pos = attrs.get("media_position")
        if pos is None:
            return None
        state = _map_state(str(st.get("state")))
        pos = float(pos)
        updated = attrs.get("media_position_updated_at")
        if state == "playing" and updated:
            try:
                stamp = updated if isinstance(updated, datetime) else datetime.fromisoformat(str(updated))
                delta = (self._now() - stamp).total_seconds()
                pos += max(0.0, delta)
            except ValueError:
                pass
        dur = attrs.get("media_duration")
        return PositionInfo(int(pos), int(float(dur)) if dur is not None else None, state)

    async def is_playing(self) -> bool:
        return await self._ha.state_of(self.entity_id) == "playing"

    async def _call(self, service: str, data: dict[str, Any] | None = None) -> None:
        payload = {"entity_id": self.entity_id, **(data or {})}
        try:
            await self._ha.call_service("media_player", service, payload)
        except HaError as exc:
            raise PlayerError(f"media_player.{service} failed: {exc}") from exc


def _map_state(state: str) -> PlayerState:
    if state in STATE_MAP:
        return STATE_MAP[state]
    if state in NOT_READY_STATES:
        return "stopped"
    return "unknown"
