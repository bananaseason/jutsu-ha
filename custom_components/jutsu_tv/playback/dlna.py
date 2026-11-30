"""DlnaPlayer: UPnP AVTransport control of a DLNA media renderer (the preferred path for LG webOS TVs).

Sequence: ``Stop`` -> ``SetAVTransportURI`` (DIDL-Lite, http-get video/mp4) -> ``Play``; ``GetPositionInfo`` gives
RelTime/TrackDuration and ``Seek`` (REL_TIME) works. Some renderers refuse https URLs (UPnP error 716) and stay wedged
while a browser app is in front, so ``before_open`` runs first. TV-side playlist: ``SetNextAVTransportURI`` queues the
next item, the remote's Next (and the natural end) switch to it, and ``GetPositionInfo.TrackURI`` /
``GetMediaInfo.NextURI`` tell which is which.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import Awaitable, Callable
from typing import Any, Protocol
from xml.sax.saxutils import escape

from ..playback.base import PlayerError, PlayerState, PositionInfo

log = logging.getLogger(__name__)

AVTRANSPORT = "urn:schemas-upnp-org:service:AVTransport:1"
TRANSPORT_STATES: dict[str, PlayerState] = {
    "PLAYING": "playing",
    "PAUSED_PLAYBACK": "paused",
    "STOPPED": "stopped",
    "NO_MEDIA_PRESENT": "stopped",
    "TRANSITIONING": "unknown",
}


class AvTransportLike(Protocol):
    """The subset of async_upnp_client's UpnpService we use (fakes in tests implement it)."""

    def action(self, name: str) -> Any: ...


DeviceFactory = Callable[[str], Awaitable[Any]]
Hook = Callable[[], Awaitable[None]]
Locator = Callable[[], Awaitable[str | None]]  # the renderer's current description URL, None when unknown


# Some LG webOS renderers remember a position per DIDL title and jump there on their own seconds after an item
# starts (after `Next` too), over the start they were given: an episode watched before opens near its end. Every item
# therefore gets a title the TV has never seen: the readable title plus a per-play mark of zero-width characters
# (invisible on screen).
PLAY_MARK_BITS = 16
PLAY_MARK_CHARS = ("\u200b", "\u200c")  # zero-width space / zero-width non-joiner = bit 0 / 1


def play_title(title: str, mark: int) -> str:
    """``title`` with ``mark`` (lowest ``PLAY_MARK_BITS`` bits) appended as invisible characters."""
    return title + "".join(PLAY_MARK_CHARS[(mark >> i) & 1] for i in range(PLAY_MARK_BITS))


DLNA_PROTOCOL_INFO = (
    "http-get:*:{mime}:DLNA.ORG_OP=01;DLNA.ORG_CI=0;DLNA.ORG_FLAGS=01700000000000000000000000000000"
)


def build_didl(
    url: str, title: str, mime: str = "video/mp4", *, size: int | None = None, duration_s: int | None = None
) -> str:
    """DIDL-Lite for SetAVTransportURI.

    Some LG webOS renderers only honour ``Seek`` (and the remote's trick play) when the ``res`` carries the DLNA
    profile flags (byte-range seek, ``DLNA.ORG_OP=01``) plus ``size``/``duration``; with a bare
    ``http-get:*:video/mp4:*`` they accept Seek and silently ignore it.
    """
    attrs = f'protocolInfo="{DLNA_PROTOCOL_INFO.format(mime=mime)}"'
    if size:
        attrs += f' size="{int(size)}"'
    if duration_s:
        attrs += f' duration="{fmt_hms(int(duration_s))}.000"'
    return (
        '<DIDL-Lite xmlns="urn:schemas-upnp-org:metadata-1-0/DIDL-Lite/" '
        'xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:upnp="urn:schemas-upnp-org:metadata-1-0/upnp/" '
        'xmlns:dlna="urn:schemas-dlna-org:metadata-1-0/">'
        '<item id="1" parentID="0" restricted="1">'
        f"<dc:title>{escape(title)}</dc:title><upnp:class>object.item.videoItem.movie</upnp:class>"
        f"<res {attrs}>{escape(url)}</res></item></DIDL-Lite>"
    )


def parse_hms(value: str | None) -> int | None:
    """'0:01:23' / '00:01:23.500' -> 83; 'NOT_IMPLEMENTED' / '' -> None."""
    if not value:
        return None
    parts = value.strip().split(":")
    if len(parts) != 3:
        return None
    try:
        h, m = int(parts[0]), int(parts[1])
        s = int(float(parts[2]))
    except ValueError:
        return None
    return h * 3600 + m * 60 + s


def fmt_hms(seconds: int) -> str:
    seconds = max(0, int(seconds))
    return f"{seconds // 3600}:{seconds % 3600 // 60:02d}:{seconds % 60:02d}"


async def default_device_factory(description_url: str, *, timeout_s: int = 10) -> Any:
    """Describe a renderer over a plain aiohttp requester (the integration passes HA's own session instead)."""
    from async_upnp_client.aiohttp import AiohttpRequester
    from async_upnp_client.client_factory import UpnpFactory

    requester = AiohttpRequester(timeout=timeout_s)
    return await UpnpFactory(requester, non_strict=True).async_create_device(description_url)


class DlnaPlayer:
    name = "dlna"
    supports_seek = True
    supports_next_uri = True

    def __init__(
        self,
        description_url: str | None,
        *,
        locate: Locator | None = None,
        device_factory: DeviceFactory | None = None,
        before_open: Hook | None = None,
        title: str = "jutsu-tv",
        play_wait_s: float = 10.0,
        poll_s: float = 0.5,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.description_url = description_url or None
        self._locate = locate
        self._factory = device_factory or default_device_factory
        self._before_open = before_open
        self._title = title
        self._play_wait_s = play_wait_s
        self._poll_s = poll_s
        self._sleep = sleep
        self._av: AvTransportLike | None = None
        self._mark = secrets.randbits(PLAY_MARK_BITS)  # random: a restart does not repeat titles

    def _title_for_play(self, title: str) -> str:
        """A DIDL title the TV has never seen (no remembered position to jump to): one new mark per item."""
        self._mark = (self._mark + 1) % (1 << PLAY_MARK_BITS)
        return play_title(title, self._mark)

    # ----------------------------------------------------------------- transport
    async def _transport(self) -> AvTransportLike:
        if self._av is not None:
            return self._av
        if not self.description_url:
            self.description_url = await self._relocate()
            if not self.description_url:
                raise PlayerError("DLNA: no description URL and the renderer was not found")
        try:
            self._av = await self._describe(self.description_url)
        except PlayerError:
            # A renderer's port (and sometimes its address) moves, e.g. after a TV restart: a location that stopped
            # answering is looked up again once before the target falls back to another player.
            moved = await self._relocate()
            if not moved or moved == self.description_url:
                raise
            log.info("event=dlna_renderer_moved old=%s new=%s", self.description_url, moved)
            self.description_url = moved
            self._av = await self._describe(moved)
        return self._av

    async def _describe(self, url: str) -> AvTransportLike:
        try:
            device = await self._factory(url)
            return device.service(AVTRANSPORT)
        except PlayerError:
            raise
        except Exception as exc:
            raise PlayerError(f"DLNA renderer unreachable at {url}: {exc}") from exc

    async def _relocate(self) -> str | None:
        if self._locate is None:
            return None
        try:
            return await self._locate()
        except Exception as exc:  # noqa: BLE001 - the unreachable error stands when the lookup fails too
            log.info("event=dlna_locate_failed err=%s", exc)
            return None

    async def _call(self, action: str, **kw: Any) -> Any:
        av = await self._transport()
        try:
            return await av.action(action).async_call(InstanceID=0, **kw)
        except Exception as exc:
            self._av = None  # re-describe on the next call
            raise PlayerError(f"DLNA {action} failed: {exc}") from exc

    # ----------------------------------------------------------------- Player
    async def open(self, url: str, start_s: int = 0) -> None:
        if url.lower().startswith("https://"):
            raise PlayerError("DLNA renderer refuses https URLs (UPnP 716); serve http via the stream proxy")
        if self._before_open is not None:
            await self._before_open()
        try:
            await self._call("Stop")
        except PlayerError as exc:  # nothing loaded yet -> 701, harmless
            log.info("event=dlna_stop_ignored err=%s", exc)
        size = await self._content_length(url)
        title = self._title_for_play(self.media_title or self._title)
        meta = build_didl(url, title, size=size, duration_s=self.media_duration_s)
        await self._call("SetAVTransportURI", CurrentURI=url, CurrentURIMetaData=meta)
        await self._call("Play", Speed="1")
        if start_s > 0:
            if not await self._wait_playing():
                raise PlayerError("DLNA: not PLAYING after Play")
            await self.seek(start_s)

    async def _wait_playing(self) -> bool:
        waited = 0.0
        while waited <= self._play_wait_s:
            state = await self._state()
            if state == "playing":
                return True
            await self._sleep(self._poll_s)
            waited += self._poll_s
        return False

    media_duration_s: int | None = None  # set by the caller before open() when known (improves seeking)
    media_title: str | None = None  # readable episode title; sent with a new invisible mark (play_title)
    # A renderer may jump to a position it remembers for a DIDL title it saw before; with the per-play mark it never
    # sees one again, and the tracker still takes such a jump back (``Tracker._undo_tv_resume``) should one come.
    resumes_by_title = True

    async def _content_length(self, url: str) -> int | None:
        """HEAD the (stream proxy) URL for Content-Length; None on any failure, never fatal."""
        try:
            import aiohttp

            timeout = aiohttp.ClientTimeout(total=5)
            async with (
                aiohttp.ClientSession(timeout=timeout) as session,
                session.head(url, allow_redirects=True) as resp,
            ):
                value = resp.headers.get("Content-Length")
                return int(value) if value and value.isdigit() else None
        except Exception as exc:  # noqa: BLE001 - metadata is best effort
            log.info("event=dlna_head_failed err=%s", exc)
            return None

    async def seek(self, position_s: int) -> None:
        await self._call("Seek", Unit="REL_TIME", Target=fmt_hms(position_s))

    async def set_next(
        self, url: str, *, size: int | None = None, duration_s: int | None = None, title: str = ""
    ) -> None:
        """``SetNextAVTransportURI`` with the same DIDL (DLNA flags, size, duration) as ``open``."""
        if url.lower().startswith("https://"):
            raise PlayerError("DLNA renderer refuses https URLs (UPnP 716); serve http via the stream proxy")
        if size is None:
            size = await self._content_length(url)
        meta = build_didl(url, self._title_for_play(title or self._title), size=size, duration_s=duration_s)
        await self._call("SetNextAVTransportURI", NextURI=url, NextURIMetaData=meta)

    async def clear_next(self) -> None:
        await self._call("SetNextAVTransportURI", NextURI="", NextURIMetaData="")

    async def skip_to_next(self) -> None:
        """The AVTransport ``Next`` action: the renderer switches to the item queued by ``set_next`` at once."""
        await self._call("Next")

    async def next_uri(self) -> str | None:
        """``GetMediaInfo.NextURI`` (diagnostics; the tracker relies on ``position().track_uri``)."""
        info = await self._call("GetMediaInfo")
        return str(info.get("NextURI") or "") or None

    async def pause(self) -> None:
        await self._call("Pause")

    async def resume(self) -> None:
        await self._call("Play", Speed="1")

    async def stop(self) -> None:
        await self._call("Stop")

    async def _state(self) -> PlayerState:
        info = await self._call("GetTransportInfo")
        return TRANSPORT_STATES.get(str(info.get("CurrentTransportState", "")), "unknown")

    async def position(self) -> PositionInfo | None:
        try:
            state = await self._state()
            info = await self._call("GetPositionInfo")
        except PlayerError as exc:
            log.info("event=dlna_position_failed err=%s", exc)
            return None
        pos = parse_hms(info.get("RelTime"))
        if pos is None:
            return None
        track = str(info.get("TrackURI") or "").strip() or None
        return PositionInfo(pos, parse_hms(info.get("TrackDuration")), state, track_uri=track)

    async def is_playing(self) -> bool:
        try:
            return await self._state() == "playing"
        except PlayerError:
            return False
