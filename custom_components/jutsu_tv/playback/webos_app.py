"""WebosApp: hands an episode to the Jutsu app on an LG webOS TV instead of streaming it from Home Assistant.

The app (``com.github.kleinpimmel.jutsu``) takes webOS launch parameters on a cold start and while it runs:
``{"action": "play", "path": "<anime>/<season>/<episode>.html", "slug": …, "title": …}`` plays that episode with the
account signed in on the TV, resumes from the site's saved position and writes the progress back to jut.su itself.
So a start through the app has no stream, no player to drive and no tracker: the integration only launches it and
watches the TV's foreground app to know when the viewing is over.

Everything goes through the LG webOS TV integration's ``webostv.command``; the TV has to be on.
"""

from __future__ import annotations

import logging
from typing import Any

from ..ha.bridge import HaError, HassBridge
from ..playback.base import NOT_READY_STATES, PlayerError

log = logging.getLogger(__name__)

APP_ID = "com.github.kleinpimmel.jutsu"
LAUNCH_COMMAND = "system.launcher/launch"
LIST_COMMAND = "com.webos.applicationManager/listLaunchPoints"


def _launch_point_ids(reply: Any) -> set[str]:
    """The app ids in a ``listLaunchPoints`` reply, wherever the service response nests them."""
    ids: set[str] = set()
    stack = [reply]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            points = node.get("launchPoints")
            if isinstance(points, list):
                ids.update(str(p.get("id")) for p in points if isinstance(p, dict) and p.get("id"))
            stack.extend(v for k, v in node.items() if k != "launchPoints")
        elif isinstance(node, list):
            stack.extend(node)
    return ids


class WebosApp:
    """The Jutsu app on one LG TV (``entity_id`` = the TV's ``webostv`` media player)."""

    name = "webos_app"

    def __init__(self, ha: HassBridge, entity_id: str, *, app_id: str = APP_ID) -> None:
        self._ha = ha
        self.entity_id = entity_id
        self.app_id = app_id

    async def installed(self) -> bool:
        """Whether the TV has the app: it is in front, or the TV lists it among its launch points. False when the TV
        cannot be asked (off, the webOS integration refused the command)."""
        if await self.in_front():
            return True
        try:
            reply = await self._ha.call_service(
                "webostv",
                "command",
                {"entity_id": self.entity_id, "command": LIST_COMMAND},
                return_response=True,
            )
        except HaError as exc:
            log.info("event=webos_app.list_failed entity=%s error=%s", self.entity_id, exc)
            return False
        found = self.app_id in _launch_point_ids(reply)
        log.info("event=webos_app.installed entity=%s app=%s found=%s", self.entity_id, self.app_id, found)
        return found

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
