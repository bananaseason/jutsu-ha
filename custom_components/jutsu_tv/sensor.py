"""Sensors: the library and playback state the service pushes to the hub."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import SensorEntity, SensorEntityDescription
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import MATCH_ALL, EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .entity import JutsuEntity
from .hub import FOLLOWING_KEY


@dataclass(frozen=True, kw_only=True)
class JutsuSensorDescription(SensorEntityDescription):
    """``counts``: the state is a number (how many items the attributes hold)."""

    counts: bool = True


SENSORS: tuple[JutsuSensorDescription, ...] = (
    JutsuSensorDescription(key="now_playing", translation_key="now_playing", counts=False),
    JutsuSensorDescription(key="continue_watching", translation_key="continue_watching"),
    JutsuSensorDescription(key="new_episodes", translation_key="new_episodes"),
    JutsuSensorDescription(key=FOLLOWING_KEY, translation_key="following"),
    JutsuSensorDescription(key="library", translation_key="library"),
    JutsuSensorDescription(key="recent", translation_key="recent"),
    JutsuSensorDescription(key="recommendations", translation_key="recommendations"),
    # what the sidebar panel shows (the open card, search and catalog results): diagnostic, off the device's main list
    JutsuSensorDescription(
        key="selected_anime",
        translation_key="selected_anime",
        counts=False,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    JutsuSensorDescription(
        key="search_results", translation_key="search_results", entity_category=EntityCategory.DIAGNOSTIC
    ),
    JutsuSensorDescription(
        key="catalog_results", translation_key="catalog_results", entity_category=EntityCategory.DIAGNOSTIC
    ),
    JutsuSensorDescription(
        key="catalog_filters",
        translation_key="catalog_filters",
        counts=False,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities(JutsuSensor(entry, description) for description in SENSORS)


class JutsuSensor(JutsuEntity, SensorEntity):
    """One hub key as a sensor. The attributes (lists of anime, episodes, results) are large and change often, so
    none of them goes to the recorder."""

    entity_description: JutsuSensorDescription
    _unrecorded_attributes = frozenset({MATCH_ALL})

    def __init__(self, entry: ConfigEntry, description: JutsuSensorDescription) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description
        self.hub_keys = (description.key,)

    def _item(self) -> tuple[str, dict[str, Any]] | None:
        if self.entity_description.key == FOLLOWING_KEY:
            following = self.hub.following
            return str(len(following)), {"items": following}
        return self.hub.get(self.entity_description.key)

    @property
    def native_value(self) -> str | int | None:
        item = self._item()
        if item is None:
            return None
        state = item[0]
        if self.entity_description.counts and state.lstrip("-").isdigit():
            return int(state)
        return state

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        item = self._item()
        return item[1] if item else None
