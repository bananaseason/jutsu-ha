"""Switches: autoplay and the skipping of openings and endings."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity, SwitchEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import JutsuEntity, check_reply
from .hub import SETTINGS_KEY

#: entity key → the name of the setting in the hub and in ``Service.set_settings``
SWITCHES: dict[str, str] = {
    "autoplay": "autoplay",
    "skip_openings": "skip_opening",
    "skip_endings": "skip_ending",
}


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities(JutsuSwitch(entry, key, setting) for key, setting in SWITCHES.items())


class JutsuSwitch(JutsuEntity, SwitchEntity):
    """A boolean setting of the service."""

    hub_keys = (SETTINGS_KEY,)

    def __init__(self, entry: ConfigEntry, key: str, setting: str) -> None:
        super().__init__(entry, key)
        self.entity_description = SwitchEntityDescription(key=key, translation_key=key)
        self._setting = setting

    @property
    def is_on(self) -> bool | None:
        value = self.hub.settings.get(self._setting)
        return None if value is None else bool(value)

    async def async_turn_on(self, **kwargs: Any) -> None:
        check_reply(await self.service.set_settings(**{self._setting: True}))

    async def async_turn_off(self, **kwargs: Any) -> None:
        check_reply(await self.service.set_settings(**{self._setting: False}))
