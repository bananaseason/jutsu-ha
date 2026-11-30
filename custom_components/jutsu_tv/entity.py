"""Base class of the integration's entities: device, unique id and hub subscriptions."""

from __future__ import annotations

from collections.abc import Coroutine
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, NAME, signal
from .hub import StateHub

if TYPE_CHECKING:
    from .core.models import Reply


class JutsuEntity(Entity):
    """An entity of one jut.su account; reads the :class:`StateHub` and follows its signals."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    #: hub keys (``StateHub`` keys, ``"settings"`` or ``"following"``) whose change refreshes the entity
    hub_keys: tuple[str, ...] = ()

    def __init__(self, entry: ConfigEntry, key: str) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.unique_id}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(entry.unique_id))},
            name=NAME,
            manufacturer="jut.su",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def runtime(self) -> Any:
        return self._entry.runtime_data

    @property
    def service(self) -> Any:
        return self._entry.runtime_data.service

    @property
    def hub(self) -> StateHub:
        return self._entry.runtime_data.hub

    @property
    def target_names(self) -> dict[str, str]:
        """TV key → display name, in the order the TVs were added."""
        return {t.key: t.name for t in self._entry.runtime_data.cfg.targets}

    async def async_added_to_hass(self) -> None:
        for key in self.hub_keys:
            self.async_on_remove(
                async_dispatcher_connect(self.hass, signal(self._entry.entry_id, key), self._hub_changed)
            )

    @callback
    def _hub_changed(self) -> None:
        self.async_write_ha_state()

    def spawn(self, coro: Coroutine[Any, Any, Any], name: str) -> None:
        """Run ``coro`` as a background task of the config entry (cancelled on unload)."""
        self._entry.async_create_background_task(self.hass, coro, name)


def check_reply(reply: Reply | None) -> None:
    """Turn a refused service reply into the error the user sees."""
    if reply is not None and not reply.ok:
        raise HomeAssistantError(reply.text)
