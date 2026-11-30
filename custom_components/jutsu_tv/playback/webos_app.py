"""WebosApp: hands an episode to the Jutsu app on an LG webOS TV instead of streaming it from Home Assistant.

The app (``com.github.kleinpimmel.jutsu``) takes webOS launch parameters on a cold start and while it runs:
``{"action": "play", "path": "<anime>/<season>/<episode>.html", "slug": …, "title": …}`` plays that episode with the
account signed in on the TV, resumes from the site's saved position and writes the progress back to jut.su itself.
So a start through the app has no stream, no player to drive and no tracker: the integration only launches it and
watches the TV's foreground app to know when the viewing is over.

Everything goes through the LG webOS TV integration's ``webostv.command``; the TV has to be on. The app is used from
version 0.1.1 on: 0.1.0 did not come to the front when it was relaunched while running in the background.

From 0.3.0 on the app also says what it plays: ``GET http://<TV>:47801/status`` (read-only, no auth) answers
``{"app": "jutsu-webos", "state": "playing" | "paused" | "buffering" | "idle", "path", "slug", "animeTitle", "title",
"season", "episode", "positionS", "durationS", "quality", "updatedAt"}``, the position extrapolated to the moment of
the answer; ``idle`` when it plays nothing (or reported nothing for 45 s). An older app does not answer there.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import httpx

from ..ha.bridge import HaError, HassBridge
from ..playback.base import NOT_READY_STATES, AppStatus, PlayerError

log = logging.getLogger(__name__)

APP_ID = "com.github.kleinpimmel.jutsu"
MIN_VERSION = (0, 1, 1)
# the first app that takes ``fromStart`` (start at 0:00, not at the site's position)
FROM_START_VERSION = (0, 3, 1)
LAUNCH_COMMAND = "system.launcher/launch"
APP_INFO_COMMAND = "com.webos.applicationManager/getAppInfo"
STATUS_PORT = 47801
STATUS_TIMEOUT_S = 5.0
APP_NAME = "jutsu-webos"  # the ``app`` field of its ``/status``
STATUS_STATES = ("playing", "paused", "buffering")


def _app_version(reply: Any, app_id: str) -> str | None:
    """``appInfo.version`` of ``app_id`` in a ``getAppInfo`` reply, wherever the service response nests it."""
    stack = [reply]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            info = node.get("appInfo")
            if isinstance(info, dict) and info.get("id") == app_id and info.get("version"):
                return str(info["version"])
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return None


def _int(value: Any) -> int | None:
    try:
        return int(value) if value is not None and value != "" else None
    except TypeError, ValueError:
        return None


def _float(value: Any) -> float:
    try:
        return max(0.0, float(value or 0))
    except TypeError, ValueError:
        return 0.0


def parse_status(data: Any) -> AppStatus | None:
    """An :class:`AppStatus` out of the app's ``/status`` body; None for ``idle`` or anything that is not the app."""
    if not isinstance(data, dict) or data.get("app") != APP_NAME:
        return None
    state = str(data.get("state") or "")
    if state not in STATUS_STATES:
        return None
    return AppStatus(
        state=state,
        path=str(data.get("path") or "").lstrip("/"),
        slug=str(data.get("slug") or ""),
        anime_title=str(data.get("animeTitle") or ""),
        title=str(data.get("title") or ""),
        season=_int(data.get("season")),
        episode=_int(data.get("episode")),
        position_s=_float(data.get("positionS")),
        duration_s=_float(data.get("durationS")),
        quality=_int(data.get("quality")),
    )


def version_tuple(version: str) -> tuple[int, ...]:
    """``"0.1.1"`` → ``(0, 1, 1)``; a part that is not a number counts as 0."""
    return tuple(int(part) if part.isdigit() else 0 for part in version.strip().split("."))


class WebosApp:
    """The Jutsu app on one LG TV (``entity_id`` = the TV's ``webostv`` media player)."""

    name = "webos_app"

    def __init__(
        self,
        ha: HassBridge,
        entity_id: str,
        *,
        app_id: str = APP_ID,
        host: Callable[[], str] | None = None,
        http: httpx.AsyncClient | None = None,
    ) -> None:
        self._ha = ha
        self.entity_id = entity_id
        self.app_id = app_id
        # the TV's address as its webOS config entry knows it (read on every call: it may move)
        self._host = host
        self._http = http
        self.version: tuple[int, ...] | None = None  # of the app, as the last ``installed()`` found it

    async def installed(self) -> bool:
        """Whether the TV has the app in a usable version (``getAppInfo``: the TV answers with an error for an app it
        does not have). False when the TV cannot be asked (off, the webOS integration refused the command)."""
        try:
            reply = await self._ha.call_service(
                "webostv",
                "command",
                {"entity_id": self.entity_id, "command": APP_INFO_COMMAND, "payload": {"id": self.app_id}},
                return_response=True,
            )
        except HaError as exc:
            log.info("event=webos_app.absent entity=%s app=%s error=%s", self.entity_id, self.app_id, exc)
            return False
        version = _app_version(reply, self.app_id)
        self.version = version_tuple(version) if version is not None else None
        usable = self.version is not None and self.version >= MIN_VERSION
        log.info(
            "event=webos_app.installed entity=%s app=%s version=%s usable=%s",
            self.entity_id,
            self.app_id,
            version,
            usable,
        )
        return usable

    def can_start_over(self) -> bool:
        """Whether the app found by the last ``installed()`` can start an episode at 0:00 (``fromStart``)."""
        return self.version is not None and self.version >= FROM_START_VERSION

    async def play(self, path: str, *, slug: str = "", title: str = "", from_start: bool = False) -> None:
        """Launch the app on the episode page ``path`` (at 0:00 with ``from_start``, else where the site left off).
        Raises :class:`PlayerError` when the TV refused."""
        params: dict[str, Any] = {"action": "play", "path": path}
        if from_start:
            params["fromStart"] = True
        if slug:
            params["slug"] = slug
        if title:
            params["title"] = title
        try:
            await self._ha.call_service(
                "webostv",
                "command",
                {
                    "entity_id": self.entity_id,
                    "command": LAUNCH_COMMAND,
                    "payload": {"id": self.app_id, "params": params},
                },
            )
        except HaError as exc:
            raise PlayerError(f"the TV did not launch {self.app_id}: {exc}") from exc
        log.info("event=webos_app.launched entity=%s path=%s", self.entity_id, path)

    async def in_front(self) -> bool:
        """Whether the TV is on with the app in the foreground (the webOS media player's ``app_id``)."""
        st = await self._ha.get_state(self.entity_id)
        if st is None or st.get("state") in NOT_READY_STATES:
            return False
        return (st.get("attributes") or {}).get("app_id") == self.app_id

    async def status(self) -> AppStatus | None:
        """What the app plays (its ``/status`` on the TV); None when it plays nothing or does not answer (the TV off,
        an app older than 0.3.0)."""
        host = self._host() if self._host is not None else ""
        if not host or self._http is None:
            return None
        url = f"http://{host}:{STATUS_PORT}/status"
        try:
            response = await self._http.get(url, timeout=STATUS_TIMEOUT_S)
            response.raise_for_status()
            data = response.json()
        except (httpx.HTTPError, ValueError) as exc:
            log.debug("event=webos_app.status_failed entity=%s error=%r", self.entity_id, exc)
            return None
        return parse_status(data)
