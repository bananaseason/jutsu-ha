"""WebosApp: hands an episode to the Jutsu app on an LG webOS TV instead of streaming it from Home Assistant.

The app (``com.github.kleinpimmel.jutsu``) takes webOS launch parameters on a cold start and while it runs:
``{"action": "play", "path": "<anime>/<season>/<episode>.html", "slug": …, "title": …}`` plays that episode with the
account signed in on the TV, resumes from the site's saved position and writes the progress back to jut.su itself.
So a start through the app has no stream, no player to drive and no tracker: the integration only launches it and
watches the TV's foreground app to know when the viewing is over.

Everything goes through the LG webOS TV integration's ``webostv.command``; the TV has to be on. The app is used from
version 0.1.1 on: 0.1.0 did not come to the front when it was relaunched while running in the background.
"""

from __future__ import annotations

import logging
from typing import Any

from ..ha.bridge import HaError, HassBridge
from ..playback.base import NOT_READY_STATES, PlayerError

log = logging.getLogger(__name__)

APP_ID = "com.github.kleinpimmel.jutsu"
MIN_VERSION = (0, 1, 1)
LAUNCH_COMMAND = "system.launcher/launch"
APP_INFO_COMMAND = "com.webos.applicationManager/getAppInfo"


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


def version_tuple(version: str) -> tuple[int, ...]:
    """``"0.1.1"`` → ``(0, 1, 1)``; a part that is not a number counts as 0."""
    return tuple(int(part) if part.isdigit() else 0 for part in version.strip().split("."))


class WebosApp:
    """The Jutsu app on one LG TV (``entity_id`` = the TV's ``webostv`` media player)."""

    name = "webos_app"

    def __init__(self, ha: HassBridge, entity_id: str, *, app_id: str = APP_ID) -> None:
        self._ha = ha
        self.entity_id = entity_id
        self.app_id = app_id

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
        usable = version is not None and version_tuple(version) >= MIN_VERSION
        log.info(
            "event=webos_app.installed entity=%s app=%s version=%s usable=%s",
            self.entity_id,
            self.app_id,
            version,
            usable,
        )
        return usable

    async def play(self, path: str, *, slug: str = "", title: str = "") -> None:
        """Launch the app on the episode page ``path``. Raises :class:`PlayerError` when the TV refused."""
        params: dict[str, Any] = {"action": "play", "path": path}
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
