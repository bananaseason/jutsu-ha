"""The sidebar panel: the integration's own web component, served from ``frontend/``.

``async_register_static`` publishes the frontend folder once (from ``async_setup``). ``async_register_panel`` adds the
sidebar panel of one config entry through ``panel_custom`` and hands it a small config: the entity id of every entity
the panel reads, the TVs, the language. The panel never guesses an entity id and never names a script or helper, so a
renamed entity only needs the panel registered again, which happens by itself when the entity registry changes.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util.hass_dict import HassKey

from .const import (
    CONF_DEFAULT,
    CONF_KEY,
    CONF_LOCALE,
    CONF_NAME,
    CONF_PANEL_TITLE,
    CONF_PANEL_URL_PATH,
    CONF_SHOW_PANEL,
    DEFAULT_PANEL_TITLES,
    DEFAULT_PANEL_URL_PATH,
    DOMAIN,
    LOCALES,
    SUBENTRY_TARGET,
    VERSION,
)

_LOGGER = logging.getLogger(__name__)

STATIC_URL = "/jutsu_tv_static"
MODULE_FILE = "jutsu-tv-panel.js"
WEBCOMPONENT = "jutsu-tv-panel"
SIDEBAR_ICON = "mdi:television-play"
FRONTEND_DIR = Path(__file__).parent / "frontend"

# Panel config key -> (platform, unique-id keys it may have; the first one that exists wins). The unique id of an
# entity is ``<account id>_<key>``.
PANEL_ENTITIES: dict[str, tuple[str, tuple[str, ...]]] = {
    "now_playing": ("sensor", ("now_playing",)),
    "library": ("sensor", ("library",)),
    "recent": ("sensor", ("recent",)),
    "recommendations": ("sensor", ("recommendations",)),
    "selected_anime": ("sensor", ("selected_anime",)),
    "search_results": ("sensor", ("search_results",)),
    "catalog_results": ("sensor", ("catalog_results",)),
    "catalog_filters": ("sensor", ("catalog_filters",)),
    "login": ("binary_sensor", ("login",)),
    "player": ("media_player", ("player", "media_player")),
    "autoplay": ("switch", ("autoplay",)),
    "skip_opening": ("switch", ("skip_opening", "skip_openings")),
    "skip_ending": ("switch", ("skip_ending", "skip_endings")),
    "default_tv": ("select", ("default_tv",)),
    "relogin": ("button", ("relogin",)),
    "sync_library": ("button", ("sync_library",)),
}

_STATIC_DONE: HassKey[bool] = HassKey(f"{DOMAIN}_static_registered")
_PANELS: HassKey[dict[str, str]] = HassKey(f"{DOMAIN}_panels")  # entry id -> registered url path
_CONFIGS: HassKey[dict[str, dict[str, Any]]] = HassKey(
    f"{DOMAIN}_panel_configs"
)  # entry id -> registered config


async def async_register_static(hass: HomeAssistant) -> None:
    """Serve ``frontend/`` under ``/jutsu_tv_static`` (once per Home Assistant run)."""
    if hass.data.get(_STATIC_DONE):
        return
    await hass.http.async_register_static_paths(
        [StaticPathConfig(STATIC_URL, str(FRONTEND_DIR), cache_headers=False)]
    )
    hass.data[_STATIC_DONE] = True


def _option(entry: ConfigEntry, key: str, default: Any) -> Any:
    """An option by key, whether the options flow keeps it flat or inside a section."""
    options: Mapping[str, Any] = entry.options
    if key in options:
        return options[key]
    for value in options.values():
        if isinstance(value, Mapping) and key in value:
            return value[key]
    return default


def _language(hass: HomeAssistant, entry: ConfigEntry) -> str:
    lang = str(_option(entry, CONF_LOCALE, "") or hass.config.language or "").lower()[:2]
    return lang if lang in LOCALES else "en"


def _targets(entry: ConfigEntry) -> tuple[list[dict[str, str]], str]:
    """The entry's TVs as ``[{key, name}]`` and the key of the default one."""
    targets: list[dict[str, str]] = []
    default = ""
    for subentry in entry.subentries.values():
        if subentry.subentry_type != SUBENTRY_TARGET:
            continue
        key = str(subentry.data.get(CONF_KEY) or subentry.unique_id or subentry.subentry_id)
        targets.append({"key": key, "name": str(subentry.data.get(CONF_NAME) or subentry.title or key)})
        if subentry.data.get(CONF_DEFAULT) and not default:
            default = key
    return targets, default or (targets[0]["key"] if targets else "")


def _entities(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, str]:
    registry = er.async_get(hass)
    found: dict[str, str] = {}
    for name, (platform, keys) in PANEL_ENTITIES.items():
        for key in keys:
            entity_id = registry.async_get_entity_id(platform, DOMAIN, f"{entry.unique_id}_{key}")
            if entity_id:
                found[name] = entity_id
                break
    return found


def build_panel_config(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    """What the panel gets as ``panel.config``."""
    targets, default = _targets(entry)
    return {
        "entry_id": entry.entry_id,
        "lang": _language(hass, entry),
        "version": VERSION,
        "entities": _entities(hass, entry),
        "targets": targets,
        "default_target": default,
    }


async def _register(hass: HomeAssistant, entry: ConfigEntry) -> None:
    if entry.state not in (ConfigEntryState.LOADED, ConfigEntryState.SETUP_IN_PROGRESS):
        return  # a refresh that ran after the entry went away must not bring its panel back
    panels = hass.data.setdefault(_PANELS, {})
    configs = hass.data.setdefault(_CONFIGS, {})
    url_path = str(_option(entry, CONF_PANEL_URL_PATH, DEFAULT_PANEL_URL_PATH) or DEFAULT_PANEL_URL_PATH)
    holder = next((e for e, path in panels.items() if path == url_path and e != entry.entry_id), None)
    if holder is not None or (
        url_path not in panels.values() and frontend.async_panel_exists(hass, url_path)
    ):
        _LOGGER.warning(
            "The sidebar path %r is already used by another panel; set a different panel path in the "
            "options of %s",
            url_path,
            entry.title,
        )
        return
    _drop(hass, entry.entry_id)
    config = build_panel_config(hass, entry)
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=url_path,
        webcomponent_name=WEBCOMPONENT,
        sidebar_title=str(_option(entry, CONF_PANEL_TITLE, "") or DEFAULT_PANEL_TITLES[config["lang"]]),
        sidebar_icon=SIDEBAR_ICON,
        module_url=f"{STATIC_URL}/{MODULE_FILE}?v={VERSION}",
        config=config,
        require_admin=False,
        handle_safe_area=True,
    )
    panels[entry.entry_id] = url_path
    configs[entry.entry_id] = config


def _drop(hass: HomeAssistant, entry_id: str) -> None:
    url_path = hass.data.get(_PANELS, {}).pop(entry_id, None)
    hass.data.get(_CONFIGS, {}).pop(entry_id, None)
    if url_path is not None:
        frontend.async_remove_panel(hass, url_path, warn_if_unknown=False)


async def async_register_panel(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Add the sidebar panel of ``entry`` (nothing when the option ``show_panel`` is off).

    The panel is registered again when one of the entry's entities is renamed or added, so its config always names
    live entity ids; that listener goes away with the entry."""
    if not _option(entry, CONF_SHOW_PANEL, True):
        _drop(hass, entry.entry_id)
        return
    await _register(hass, entry)

    @callback
    def registry_changed(event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        known = hass.data.get(_CONFIGS, {}).get(entry.entry_id)
        if known is None:
            return
        ids = {event.data["entity_id"], event.data.get("old_entity_id")}
        if not (ids & set(known["entities"].values()) or _is_new_entity_of(hass, entry, event)):
            return
        if build_panel_config(hass, entry) != known:
            entry.async_create_task(hass, _register(hass, entry), f"{DOMAIN} panel refresh")

    entry.async_on_unload(hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, registry_changed))


def _is_new_entity_of(
    hass: HomeAssistant, entry: ConfigEntry, event: Event[er.EventEntityRegistryUpdatedData]
) -> bool:
    """A newly created entity of this entry (not in the panel config yet)."""
    if event.data["action"] != "create":
        return False
    item = er.async_get(hass).async_get(event.data["entity_id"])
    return item is not None and item.config_entry_id == entry.entry_id


@callback
def async_unregister_panel(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove the sidebar panel of ``entry`` (unload, or ``show_panel`` turned off)."""
    _drop(hass, entry.entry_id)
