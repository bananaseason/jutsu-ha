"""In-process Home Assistant adapter: the state machine and the service registry behind a small async API.

The players, the title resolver and the notifier talk to Home Assistant through this object, so they never import
``homeassistant`` themselves and tests can swap in a fake with the same methods.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any

import voluptuous as vol
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

log = logging.getLogger(__name__)

NOT_READY = ("off", "unavailable", "unknown")


class HaError(Exception):
    """A service call failed (unknown service, invalid data, the integration refused it)."""


class HassBridge:
    def __init__(self, hass: HomeAssistant) -> None:
        self.hass = hass

    # ----------------------------------------------------------------- states
    async def get_state(self, entity_id: str) -> dict[str, Any] | None:
        state = self.hass.states.get(entity_id)
        return None if state is None else state.as_dict()

    async def get_states(self) -> list[dict[str, Any]]:
        return [state.as_dict() for state in self.hass.states.async_all()]

    async def state_of(self, entity_id: str) -> str:
        state = self.hass.states.get(entity_id)
        return "unknown" if state is None else str(state.state)

    # ----------------------------------------------------------------- services
    async def call_service(
        self,
        domain: str,
        service: str,
        data: dict[str, Any] | None = None,
        *,
        return_response: bool = False,
    ) -> Any:
        """Run a service and wait for it. With ``return_response`` the reply is ``{"service_response": ...}``."""
        log.debug("event=ha_call service=%s.%s", domain, service)
        try:
            response = await self.hass.services.async_call(
                domain, service, dict(data or {}), blocking=True, return_response=return_response
            )
        except (HomeAssistantError, vol.Invalid) as exc:  # ServiceNotFound is a HomeAssistantError
            raise HaError(f"{domain}.{service} failed: {exc}") from exc
        return {"service_response": response} if return_response else None

    async def wait_for_state(
        self,
        entity_id: str,
        predicate: Callable[[dict[str, Any] | None], bool],
        *,
        timeout_s: float,
        poll_s: float = 1.0,
        sleep: Callable[[float], Any] = asyncio.sleep,
        clock: Callable[[], float] | None = None,
    ) -> dict[str, Any] | None:
        """Poll ``entity_id`` until ``predicate(state_dict)`` is true; the state dict, or None on timeout."""
        clock = clock or self.hass.loop.time
        deadline = clock() + timeout_s
        while True:
            state = await self.get_state(entity_id)
            if predicate(state):
                return state
            if clock() >= deadline:
                return None
            await sleep(poll_s)
