"""The ``target`` subentry flow: "Add TV" and its reconfigure.

One form asks for the TV's name, the words that pick it in a command, its media player entity, the playback method
and (in two collapsed sections) the power / start options and the DLNA overrides. For a webOS TV a second step asks
for the LG options. The DLNA renderer is found through Home Assistant's SSDP listener by the host of the media
player's integration, so the user never types an address.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Final

import probatio
from homeassistant.config_entries import SOURCE_RECONFIGURE, ConfigSubentryFlow, SubentryFlowResult
from homeassistant.data_entry_flow import section
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from homeassistant.util import slugify

from .config import methods_for
from .const import (
    CONF_BEFORE_START_SCRIPT,
    CONF_DEFAULT,
    CONF_DLNA_LOCATION,
    CONF_DLNA_UDN,
    CONF_IN_PHRASE,
    CONF_KEY,
    CONF_LG_APP,
    CONF_LG_HOME_APP,
    CONF_LG_LEAVE_BROWSER,
    CONF_MEDIA_PLAYER,
    CONF_METHOD,
    CONF_NAME,
    CONF_POWER_ENTITY,
    CONF_TURN_ON,
    CONF_WORDS,
    METHOD_AUTO,
    METHOD_DLNA,
    METHOD_WEBOS_BROWSER,
    METHODS,
    SUBENTRY_TARGET,
)
from .entry_config import platform_of, target_subentries, used_words
from .playback.discovery import async_renderer_for_entity

SUBENTRY_TYPE: Final = SUBENTRY_TARGET

SECTION_POWER: Final = "power"
SECTION_ADVANCED: Final = "advanced"
WEBOS_PLATFORM: Final = "webostv"
POWER_DOMAINS: Final = ["remote", "media_player", "switch", "binary_sensor"]
_SECTION_FIELDS: Final = {
    SECTION_POWER: (CONF_POWER_ENTITY, CONF_TURN_ON, CONF_BEFORE_START_SCRIPT),
    SECTION_ADVANCED: (CONF_DLNA_UDN, CONF_DLNA_LOCATION),
}


def _text(*, multiple: bool = False, kind: TextSelectorType = TextSelectorType.TEXT) -> TextSelector:
    return TextSelector(TextSelectorConfig(type=kind, multiple=multiple))


def _schema() -> probatio.Schema:
    return probatio.Schema(
        {
            probatio.Required(CONF_NAME): _text(),
            probatio.Optional(CONF_IN_PHRASE): _text(),
            probatio.Optional(CONF_WORDS): _text(multiple=True),
            probatio.Required(CONF_MEDIA_PLAYER): EntitySelector(EntitySelectorConfig(domain="media_player")),
            probatio.Required(CONF_METHOD, default=METHOD_AUTO): SelectSelector(
                SelectSelectorConfig(
                    options=list(METHODS), mode=SelectSelectorMode.DROPDOWN, translation_key="target_method"
                )
            ),
            probatio.Required(CONF_DEFAULT, default=False): BooleanSelector(),
            probatio.Required(SECTION_POWER): section(
                probatio.Schema(
                    {
                        probatio.Optional(CONF_POWER_ENTITY): EntitySelector(
                            EntitySelectorConfig(domain=POWER_DOMAINS)
                        ),
                        probatio.Required(CONF_TURN_ON, default=True): BooleanSelector(),
                        probatio.Optional(CONF_BEFORE_START_SCRIPT): EntitySelector(
                            EntitySelectorConfig(domain="script")
                        ),
                    }
                ),
                {"collapsed": True},
            ),
            probatio.Required(SECTION_ADVANCED): section(
                probatio.Schema(
                    {
                        probatio.Optional(CONF_DLNA_UDN): _text(),
                        probatio.Optional(CONF_DLNA_LOCATION): _text(kind=TextSelectorType.URL),
                    }
                ),
                {"collapsed": True},
            ),
        }
    )


def _lg_schema() -> probatio.Schema:
    return probatio.Schema(
        {
            probatio.Required(CONF_LG_APP, default=True): BooleanSelector(),
            probatio.Required(CONF_LG_LEAVE_BROWSER, default=True): BooleanSelector(),
            probatio.Optional(CONF_LG_HOME_APP): _text(),
        }
    )


def _flatten(user_input: Mapping[str, Any]) -> dict[str, Any]:
    """Pull the section values up to the top level; empty optional values become ``""``."""
    flat: dict[str, Any] = {}
    for key, value in user_input.items():
        if key in _SECTION_FIELDS and isinstance(value, Mapping):
            flat.update(value)
        else:
            flat[key] = value
    for key in (
        CONF_IN_PHRASE,
        CONF_POWER_ENTITY,
        CONF_BEFORE_START_SCRIPT,
        CONF_DLNA_UDN,
        CONF_DLNA_LOCATION,
    ):
        flat[key] = str(flat.get(key) or "").strip()
    flat[CONF_WORDS] = [w for w in (str(x).strip() for x in flat.get(CONF_WORDS) or []) if w]
    flat[CONF_NAME] = str(flat.get(CONF_NAME) or "").strip()
    return flat


def _nest(data: Mapping[str, Any]) -> dict[str, Any]:
    """Stored (flat) data as the form's values (sections nested)."""
    values: dict[str, Any] = {
        k: v for k, v in data.items() if not any(k in f for f in _SECTION_FIELDS.values())
    }
    for name, keys in _SECTION_FIELDS.items():
        values[name] = {k: data[k] for k in keys if k in data}
    return values


class TargetSubentryFlow(ConfigSubentryFlow):
    """Add or reconfigure one TV."""

    def __init__(self) -> None:
        super().__init__()
        self._data: dict[str, Any] = {}

    # ------------------------------------------------------------------------------------------------- steps
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        return await self._async_step_tv("user", user_input)

    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if not self._data:
            self._data = dict(self._get_reconfigure_subentry().data)
        return await self._async_step_tv("reconfigure", user_input)

    async def _async_step_tv(self, step_id: str, user_input: dict[str, Any] | None) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        values = _nest(self._data) if self._data else {CONF_DEFAULT: not self._existing()}
        if user_input is not None:
            values = user_input
            flat = _flatten(user_input)
            error = await self._validate(flat, placeholders)
            if error is not None:
                if error == "already_configured":
                    return self.async_abort(reason=error)
                errors["base"] = error
            else:
                self._data = {**self._data, **flat}
                if self._wants_lg_step(flat):
                    return await self.async_step_lg()
                return self._finish()
        schema = self.add_suggested_values_to_schema(_schema(), values)
        return self.async_show_form(
            step_id=step_id, data_schema=schema, errors=errors, description_placeholders=placeholders
        )

    async def async_step_lg(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        if user_input is not None:
            self._data[CONF_LG_APP] = bool(user_input.get(CONF_LG_APP, True))
            self._data[CONF_LG_LEAVE_BROWSER] = bool(user_input[CONF_LG_LEAVE_BROWSER])
            self._data[CONF_LG_HOME_APP] = str(user_input.get(CONF_LG_HOME_APP) or "").strip()
            return self._finish()
        schema = self.add_suggested_values_to_schema(
            _lg_schema(),
            {
                CONF_LG_APP: self._data.get(CONF_LG_APP, True),
                CONF_LG_LEAVE_BROWSER: self._data.get(CONF_LG_LEAVE_BROWSER, True),
                CONF_LG_HOME_APP: self._data.get(CONF_LG_HOME_APP, ""),
            },
        )
        return self.async_show_form(step_id="lg", data_schema=schema)

    # ------------------------------------------------------------------------------------------ validation
    async def _validate(self, flat: dict[str, Any], placeholders: dict[str, str]) -> str | None:
        """The error key to show (or ``already_configured`` to abort), or ``None`` when the form is fine.
        Learns the DLNA renderer's name as a side effect."""
        own = self._own_id()
        entity_id = str(flat[CONF_MEDIA_PLAYER])
        if not flat[CONF_NAME]:
            return "name_required"
        if any(
            sub.data.get(CONF_MEDIA_PLAYER) == entity_id and sub.subentry_id != own
            for sub in target_subentries(self._get_entry())
        ):
            return "media_player_in_use" if own else "already_configured"
        taken = used_words(self._get_entry().subentries.values(), skip=own)
        for word in flat[CONF_WORDS]:
            if word.lower() in taken:
                placeholders.update(word=word, tv=taken[word.lower()])
                return "room_in_use"
        script = flat[CONF_BEFORE_START_SCRIPT]
        if script and not self._entity_exists(script):
            return "script_not_found"
        platform = platform_of(self.hass, entity_id)
        method = flat[CONF_METHOD]
        if method == METHOD_WEBOS_BROWSER and platform != WEBOS_PLATFORM:
            return "not_webostv"
        if METHOD_DLNA in methods_for(platform, method):
            return await self._learn_renderer(flat, entity_id, explicit=method == METHOD_DLNA)
        flat[CONF_DLNA_UDN] = ""
        return None

    async def _learn_renderer(self, flat: dict[str, Any], entity_id: str, *, explicit: bool) -> str | None:
        """Fill the renderer's UDN from SSDP unless the user gave one (or a location, which needs no discovery)."""
        if flat[CONF_DLNA_UDN] or flat[CONF_DLNA_LOCATION]:
            return None
        info = await async_renderer_for_entity(self.hass, entity_id)
        if info is not None:
            flat[CONF_DLNA_UDN] = info.udn
            return None
        known = str(self._data.get(CONF_DLNA_UDN) or "")
        if known and self._data.get(CONF_MEDIA_PLAYER) == entity_id:
            flat[CONF_DLNA_UDN] = known  # reconfigured while the TV is off: keep what was learnt
            return None
        return "no_dlna_renderer" if explicit else None

    def _entity_exists(self, entity_id: str) -> bool:
        return (
            self.hass.states.get(entity_id) is not None
            or er.async_get(self.hass).async_get(entity_id) is not None
        )

    # ------------------------------------------------------------------------------------------------ finish
    def _wants_lg_step(self, flat: Mapping[str, Any]) -> bool:
        platform = platform_of(self.hass, str(flat[CONF_MEDIA_PLAYER]))
        return platform == WEBOS_PLATFORM and bool(
            {METHOD_DLNA, METHOD_WEBOS_BROWSER} & set(methods_for(platform, flat[CONF_METHOD]))
        )

    def _finish(self) -> SubentryFlowResult:
        entry = self._get_entry()
        data = dict(self._data)
        if not self._wants_lg_step(data):  # a method change dropped the LG options
            data.pop(CONF_LG_APP, None)
            data.pop(CONF_LG_LEAVE_BROWSER, None)
            data.pop(CONF_LG_HOME_APP, None)
        reconfiguring = self.source == SOURCE_RECONFIGURE
        if not self._existing(exclude_own=True):
            data[CONF_DEFAULT] = True  # the first TV is the default
        elif data[CONF_DEFAULT]:
            for sub in target_subentries(entry):
                if sub.subentry_id != self._own_id() and sub.data.get(CONF_DEFAULT):
                    self.hass.config_entries.async_update_subentry(
                        entry, sub, data={**sub.data, CONF_DEFAULT: False}
                    )
        if reconfiguring:
            subentry = self._get_reconfigure_subentry()
            return self.async_update_and_abort(entry, subentry, title=data[CONF_NAME], data=data)
        key = self._new_key(data[CONF_NAME])
        data[CONF_KEY] = key
        return self.async_create_entry(title=data[CONF_NAME], data=data, unique_id=key)

    # ------------------------------------------------------------------------------------------------ helpers
    def _own_id(self) -> str | None:
        return self.context.get("subentry_id") if self.source == SOURCE_RECONFIGURE else None

    def _existing(self, *, exclude_own: bool = False) -> bool:
        own = self._own_id() if exclude_own else None
        return any(sub.subentry_id != own for sub in target_subentries(self._get_entry()))

    def _new_key(self, name: str) -> str:
        """A lowercase slug of the name that no other TV uses (a TV's key never changes afterwards)."""
        base = slugify(name) or "tv"
        taken = {str(sub.data.get(CONF_KEY) or sub.unique_id) for sub in target_subentries(self._get_entry())}
        key, n = base, 1
        while key in taken:
            n += 1
            key = f"{base}_{n}"
        return key


__all__ = ["SUBENTRY_TYPE", "TargetSubentryFlow"]
