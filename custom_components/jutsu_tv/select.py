"""Select: the TV an episode starts on when none is named."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .entity import JutsuEntity, check_reply
from .hub import SETTINGS_KEY


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([DefaultTvSelect(entry)])


class DefaultTvSelect(JutsuEntity, SelectEntity):
    """Options are the names of the configured TVs."""

    _attr_translation_key = "default_tv"
    hub_keys = (SETTINGS_KEY,)

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "default_tv")

    @property
    def options(self) -> list[str]:
        return list(self.target_names.values())

    @property
    def current_option(self) -> str | None:
        return self.target_names.get(str(self.hub.settings.get("target")))

    async def async_select_option(self, option: str) -> None:
        for key, name in self.target_names.items():
            if name == option:
                check_reply(await self.service.set_settings(target=key))
                return
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_tv",
            translation_placeholders={"tv": option, "known": ", ".join(self.options)},
        )
