"""Binary sensor: whether the jut.su session is signed in."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import JutsuEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([LoginBinarySensor(entry)])


class LoginBinarySensor(JutsuEntity, BinarySensorEntity):
    """On while the account is signed in to jut.su."""

    _attr_translation_key = "login"
    hub_keys = ("login",)

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "login")

    @property
    def is_on(self) -> bool | None:
        item = self.hub.get("login")
        return None if item is None else item[0] == "on"
