"""Targets: the TVs an episode can be sent to, built from the configured target specs.

``build_targets`` turns every :class:`~custom_components.jutsu_tv.config.TargetConfig` into a :class:`Target`: its
players in order of preference (DLNA, Chromecast, the webOS browser, plain ``play_media``), a preparer that
switches the TV on, runs the target's optional "before start" script and waits for the TV entity, and on an LG the
Jutsu app (:func:`app_for`), which the service prefers while the TV has it installed.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable, Iterable
from typing import Any, Protocol

from homeassistant.helpers.httpx_client import get_async_client

from ..config import TargetConfig
from ..const import METHOD_CAST, METHOD_DLNA, METHOD_PLAY_MEDIA, METHOD_WEBOS_BROWSER
from ..playback.base import NOT_READY_STATES, Player, Target, TargetError
from ..playback.cast import CastPlayer
from ..playback.discovery import tv_host
from ..playback.dlna import DlnaPlayer
from ..playback.play_media import PlayMediaPlayer
from ..playback.webos import WebosLaunchPlayer, leave_browser
from ..playback.webos_app import WebosApp

log = logging.getLogger(__name__)

TV_STATE_TIMEOUT_S = 5.0
SCRIPT_GRACE_S = 10.0
TURN_ON_DOMAINS = ("media_player", "remote", "switch")
WEBOS_PLATFORM = "webostv"


class Bridge(Protocol):
    """The part of the Home Assistant bridge the targets use."""

    async def get_state(self, entity_id: str) -> dict[str, Any] | None: ...

    async def call_service(
        self, domain: str, service: str, data: dict[str, Any] | None = None, *, return_response: bool = False
    ) -> Any: ...

    async def wait_for_state(
        self,
        entity_id: str,
        predicate: Callable[[dict[str, Any] | None], bool],
        *,
        timeout_s: float,
        poll_s: float = 1.0,
        sleep: Callable[[float], Any] = asyncio.sleep,
    ) -> dict[str, Any] | None: ...


def _object_id(entity_id: str) -> str:
    return entity_id.split(".", 1)[-1]


class HaTarget:
    """TargetPreparer: switches the TV on, runs the "before start" script and waits until the TV entity is usable.

    ``tv_on()`` reads the power entity (the TV entity unless configured: a Chromecast entity reads ``off`` whenever no
    cast app runs, whether the TV is on or not). With a power entity of its own that entity says the TV is usable, so
    the wait is on it. For the cast method the cast entity is always turned on (that launches the receiver, which is
    what makes a cast entity leave ``off``) before the wait.
    """

    def __init__(
        self,
        bridge: Bridge,
        *,
        name: str,
        tv_entity: str,
        power_entity: str = "",
        turn_on: bool = True,
        script_entity: str = "",
        cast: bool = False,
        timeout_s: float = 20.0,
        poll_s: float = 1.0,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._ha = bridge
        self.name = name
        self.tv_entity = tv_entity
        self.power_entity = power_entity or tv_entity  # what says the TV is on (a cast entity does not)
        self.turn_on = turn_on
        self.script_entity = script_entity
        self.cast = cast
        self.timeout_s = timeout_s
        self._poll_s = poll_s
        self._sleep = sleep

    async def prepare(self) -> None:
        switched: str | None = None
        if self.turn_on and not await self.tv_on():
            await self._switch_on()
            switched = self.power_entity
        if self.turn_on and self.cast and switched != self.tv_entity:
            await self._turn_on(
                self.tv_entity
            )  # launches the cast receiver: the entity reads ``off`` without one
        if self.script_entity:
            await self._run_script()
        wait_on = self.power_entity if self.power_entity != self.tv_entity else self.tv_entity
        st = await self._ha.wait_for_state(
            wait_on,
            lambda s: s is not None and s.get("state") not in NOT_READY_STATES,
            timeout_s=self.timeout_s,
            poll_s=self._poll_s,
            sleep=self._sleep,
        )
        if st is None:
            raise TargetError(f"{wait_on} did not come on within {self.timeout_s:.0f} s")
        log.info("event=target_ready target=%s tv=%s state=%s", self.name, wait_on, st.get("state"))

    async def _switch_on(self) -> None:
        await self._turn_on(self.power_entity)

    async def _turn_on(self, entity_id: str) -> None:
        domain = entity_id.split(".", 1)[0]
        if domain not in TURN_ON_DOMAINS:
            return
        try:
            await asyncio.wait_for(
                self._ha.call_service(domain, "turn_on", {"entity_id": entity_id}),
                timeout=self.timeout_s,
            )
        except TimeoutError:
            log.warning("event=target_turn_on_timeout target=%s entity=%s", self.name, entity_id)
        except Exception as exc:  # noqa: BLE001 - the wait below decides whether the TV came on
            log.warning("event=target_turn_on_failed target=%s entity=%s error=%r", self.name, entity_id, exc)

    async def _run_script(self) -> None:
        try:
            await asyncio.wait_for(
                self._ha.call_service(
                    "script",
                    _object_id(self.script_entity),
                    {"target": self.name, "media_player": self.tv_entity},
                ),
                timeout=self.timeout_s + SCRIPT_GRACE_S,
            )
        except TimeoutError as exc:
            raise TargetError("before-start script timed out") from exc
        except Exception as exc:
            raise TargetError(f"before-start script failed: {exc}") from exc

    async def tv_on(self) -> bool:
        try:
            st = await asyncio.wait_for(self._ha.get_state(self.power_entity), timeout=TV_STATE_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - Home Assistant down or slow: not known to be on
            log.warning(
                "event=tv_state_failed target=%s power=%s error=%r", self.name, self.power_entity, exc
            )
            return False
        return st is not None and st.get("state") not in NOT_READY_STATES


class RendererFound(Protocol):
    udn: str
    location: str


Discover = Callable[
    [str], Awaitable[RendererFound | None]
]  # media_player entity id -> the UPnP renderer behind it


async def _discover_renderer(
    discover: Discover, spec: TargetConfig, learned: Callable[[str, str], None] | None
) -> str | None:
    """Description URL of the renderer behind the target's entity; its device name is remembered for later starts."""
    info = await discover(spec.media_player)
    if info is None:
        return None
    if learned is not None and info.udn:
        try:
            learned(spec.key, info.udn)
        except Exception as exc:  # noqa: BLE001 - not remembering the name must not fail the start
            log.warning("event=dlna_udn_not_stored target=%s error=%r", spec.key, exc)
    return info.location or None


def players_for(
    spec: TargetConfig,
    bridge: Bridge,
    *,
    device_factory: Any = None,
    locate: Callable[[str], Awaitable[str | None]] | None = None,
    discover: Discover | None = None,
    learned: Callable[[str, str], None] | None = None,
) -> list[Player]:
    """The players of one target in order of preference, one per method of ``spec.methods``.

    A DLNA target without a learnt device name finds its renderer through ``discover(entity_id)`` when an episode
    starts and hands the name it learns to ``learned(target key, udn)``."""
    players: list[Player] = []
    for method in spec.methods:
        if method == METHOD_DLNA:
            hook = None
            if METHOD_WEBOS_BROWSER in spec.methods and spec.lg_leave_browser:
                hook = functools.partial(leave_browser, bridge, spec.media_player)
            udn = spec.dlna_udn
            locator = functools.partial(locate, udn) if locate is not None and udn else None
            if locator is None and discover is not None and not spec.dlna_location:
                locator = functools.partial(_discover_renderer, discover, spec, learned)
            players.append(
                DlnaPlayer(
                    spec.dlna_location or None,
                    locate=locator,
                    device_factory=device_factory,
                    before_open=hook,
                )
            )
        elif method == METHOD_WEBOS_BROWSER:
            players.append(WebosLaunchPlayer(bridge, spec.media_player, home_app=spec.lg_home_app))
        elif method == METHOD_CAST:
            players.append(CastPlayer(bridge, spec.media_player))
        elif method == METHOD_PLAY_MEDIA:
            players.append(PlayMediaPlayer(bridge, spec.media_player))
    return players


def build_targets(
    specs: Iterable[TargetConfig],
    bridge: Bridge,
    *,
    device_factory: Any = None,
    locate: Callable[[str], Awaitable[str | None]] | None = None,
    discover: Discover | None = None,
    learned: Callable[[str, str], None] | None = None,
    timeout_s: float = 20.0,
) -> dict[str, Target]:
    """``{key: Target}`` for the configured TVs.

    ``locate(udn)`` finds the current description URL of a DLNA renderer by its UPnP device name (the renderer's port
    and address move); ``device_factory`` builds the UPnP device objects (the DLNA player's default when None).
    ``discover`` / ``learned`` serve a DLNA target that has no device name yet: see :func:`players_for`.
    """
    targets: dict[str, Target] = {}
    for spec in specs:
        preparer = HaTarget(
            bridge,
            name=spec.key,
            tv_entity=spec.media_player,
            power_entity=spec.power_entity,
            turn_on=spec.turn_on,
            script_entity=spec.before_start_script,
            cast=METHOD_CAST in spec.methods,
            timeout_s=timeout_s,
        )
        players = players_for(
            spec, bridge, device_factory=device_factory, locate=locate, discover=discover, learned=learned
        )
        targets[spec.key] = Target(
            name=spec.key, players=players, preparer=preparer, app=app_for(spec, bridge)
        )
    return targets


def app_for(spec: TargetConfig, bridge: Bridge) -> WebosApp | None:
    """The Jutsu app of an LG target that streams through DLNA or the TV's browser, unless the option is off.

    A webOS TV set to another method (cast, a plain ``play_media``) keeps it: that choice is the user's."""
    if not spec.lg_app or spec.platform != WEBOS_PLATFORM:
        return None
    if not {METHOD_DLNA, METHOD_WEBOS_BROWSER} & set(spec.methods):
        return None
    hass = getattr(bridge, "hass", None)
    if hass is None:  # no Home Assistant behind the bridge (tests): the app cannot be asked what it plays
        return WebosApp(bridge, spec.media_player)
    return WebosApp(
        bridge,
        spec.media_player,
        host=functools.partial(tv_host, hass, spec.media_player),
        http=get_async_client(hass),
    )
