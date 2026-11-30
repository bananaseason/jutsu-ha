"""Buttons: sign in again and sync the library."""

from __future__ import annotations

from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Any

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import JutsuEntity


@dataclass(frozen=True, kw_only=True)
class JutsuButtonDescription(ButtonEntityDescription):
    """``press``: the service coroutine a press starts."""

    press: Callable[[Any], Coroutine[Any, Any, Any]]


BUTTONS: tuple[JutsuButtonDescription, ...] = (
    JutsuButtonDescription(key="relogin", translation_key="relogin", press=lambda service: service.relogin()),
    JutsuButtonDescription(
        key="sync_library", translation_key="sync_library", press=lambda service: service.sync_library()
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities(JutsuButton(entry, description) for description in BUTTONS)


class JutsuButton(JutsuEntity, ButtonEntity):
    """Both actions take a while (a login, a pass over the whole library), so they run in the background."""

    entity_description: JutsuButtonDescription

    def __init__(self, entry: ConfigEntry, description: JutsuButtonDescription) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description

    async def async_press(self) -> None:
        self.spawn(self.entity_description.press(self.service), f"jutsu_tv {self.entity_description.key}")
