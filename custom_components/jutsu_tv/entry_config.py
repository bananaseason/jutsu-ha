"""Turn a config entry into the runtime's :class:`~.config.Config`.

The options flow keeps the options in sections (``general``, ``playback`` ...); older or hand-edited entries may keep
them flat, so every lookup accepts both. Paths are computed (one folder per entry under ``.storage``), the stream
address is the user's option or Home Assistant's internal URL, and every ``target`` subentry becomes a
:class:`~.config.TargetConfig` whose platform comes from the entity registry.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import network
from homeassistant.helpers.storage import STORAGE_DIR

from .config import Config, TargetConfig, from_dict
from .const import (
    CONF_AUTOPLAY_COUNTDOWN,
    CONF_BEFORE_START_SCRIPT,
    CONF_CHECK_INTERVAL,
    CONF_CONVERSATION_AGENT,
    CONF_DEFAULT,
    CONF_DEFAULT_QUALITY,
    CONF_DEFAULT_QUERY,
    CONF_DLNA_LOCATION,
    CONF_DLNA_UDN,
    CONF_IN_PHRASE,
    CONF_KEY,
    CONF_LG_APP,
    CONF_LG_HOME_APP,
    CONF_LG_LEAVE_BROWSER,
    CONF_LOCALE,
    CONF_MEDIA_PLAYER,
    CONF_METHOD,
    CONF_NAME,
    CONF_POWER_ENTITY,
    CONF_QUIET_END,
    CONF_QUIET_START,
    CONF_RECOMMENDATIONS,
    CONF_STREAM_BASE_URL,
    CONF_SYNC_TIME,
    CONF_TURN_ON,
    CONF_WORDS,
    DEFAULT_QUALITY,
    DOMAIN,
    LOCALES,
    METHOD_AUTO,
    QUALITIES,
    SUBENTRY_CHANNEL,
    SUBENTRY_TARGET,
)

_LOGGER = logging.getLogger(__name__)

FALLBACK_BASE_URL = "http://127.0.0.1:8123"
DB_FILE = "state.db"
_HHMM = re.compile(r"(\d{1,2}):(\d{2})")


def storage_dir(hass: HomeAssistant, entry: ConfigEntry) -> Path:
    """The folder that holds the database and the cookie file of one entry."""
    return Path(hass.config.path(STORAGE_DIR, DOMAIN, entry.entry_id))


def get_option(options: Mapping[str, Any], key: str, default: Any = None) -> Any:
    """An option by key, whether it is stored flat or inside a section."""
    if key in options:
        return options[key]
    for value in options.values():
        if isinstance(value, Mapping) and key in value:
            return value[key]
    return default


def internal_base_url(hass: HomeAssistant) -> str:
    """The address a TV on the local network uses to reach Home Assistant (no trailing slash)."""
    try:
        return network.get_url(hass, allow_external=False, allow_cloud=False, prefer_external=False).rstrip(
            "/"
        )
    except network.NoURLAvailableError:
        _LOGGER.warning(
            "event=config.no_internal_url fallback=%s hint=set_the_stream_address_in_the_options",
            FALLBACK_BASE_URL,
        )
        return FALLBACK_BASE_URL


def stream_base_url(entry: ConfigEntry) -> str:
    """The stream address from the options, without a trailing slash; empty when unset."""
    return str(get_option(entry.options, CONF_STREAM_BASE_URL, "") or "").strip().rstrip("/")


def public_url(entry: ConfigEntry, base_url: str) -> str:
    """Base of the stream and artwork URLs a TV fetches (the views of this entry)."""
    return f"{stream_base_url(entry) or base_url.rstrip('/')}/api/{DOMAIN}/{entry.entry_id}"


def hhmm(value: Any, default: str) -> str:
    """``"7:5"``-style or ``"07:05:00"`` time text as ``HH:MM``; ``default`` when it is not a time."""
    match = _HHMM.match(str(value or ""))
    if match is None:
        return default
    hours, minutes = int(match.group(1)), int(match.group(2))
    return f"{hours:02d}:{minutes:02d}" if hours < 24 and minutes < 60 else default


def locale_of(hass: HomeAssistant, options: Mapping[str, Any]) -> str:
    """Language of replies and notifications: the option, else Home Assistant's language, else English."""
    lang = str(get_option(options, CONF_LOCALE, "") or hass.config.language or "").lower()[:2]
    return lang if lang in LOCALES else "en"


def platform_of(hass: HomeAssistant, entity_id: str) -> str:
    """The integration an entity belongs to (``webostv``, ``cast`` ...); empty when the registry does not know it."""
    entry = er.async_get(hass).async_get(entity_id)
    return entry.platform if entry is not None else ""


def target_subentries(entry: ConfigEntry) -> list[ConfigSubentry]:
    return [s for s in entry.subentries.values() if s.subentry_type == SUBENTRY_TARGET]


def channel_subentries(entry: ConfigEntry) -> list[ConfigSubentry]:
    return [s for s in entry.subentries.values() if s.subentry_type == SUBENTRY_CHANNEL]


def _words(value: Any) -> list[str]:
    if isinstance(value, str):
        value = value.split(",")
    return [w for w in (str(item).strip() for item in (value or [])) if w]


def target_from_subentry(hass: HomeAssistant, subentry: ConfigSubentry) -> dict[str, Any]:
    """The ``targets`` item (a plain dict for :func:`~.config.from_dict`) of one ``target`` subentry."""
    data = subentry.data
    media_player = str(data.get(CONF_MEDIA_PLAYER) or "")
    item: dict[str, Any] = {
        "key": str(data.get(CONF_KEY) or subentry.unique_id or subentry.subentry_id),
        "name": str(data.get(CONF_NAME) or subentry.title),
        "media_player": media_player,
        "in_phrase": str(data.get(CONF_IN_PHRASE) or ""),
        "words": _words(data.get(CONF_WORDS)),
        "method": str(data.get(CONF_METHOD) or METHOD_AUTO),
        "platform": platform_of(hass, media_player),
        "dlna_udn": str(data.get(CONF_DLNA_UDN) or ""),
        "dlna_location": str(data.get(CONF_DLNA_LOCATION) or ""),
        "power_entity": str(data.get(CONF_POWER_ENTITY) or ""),
        "turn_on": bool(data.get(CONF_TURN_ON, True)),
        "before_start_script": str(data.get(CONF_BEFORE_START_SCRIPT) or ""),
        "lg_leave_browser": bool(data.get(CONF_LG_LEAVE_BROWSER, True)),
        "lg_home_app": str(data.get(CONF_LG_HOME_APP) or ""),
        "lg_app": bool(data.get(CONF_LG_APP, True)),
        "default": bool(data.get(CONF_DEFAULT, False)),
    }
    return item


def targets_from_entry(hass: HomeAssistant, entry: ConfigEntry) -> list[dict[str, Any]]:
    return [target_from_subentry(hass, s) for s in target_subentries(entry)]


def _number(value: Any, default: float) -> float:
    try:
        return float(value)
    except TypeError, ValueError:
        return default


def build_config(hass: HomeAssistant, entry: ConfigEntry, storage: Path, base_url: str) -> Config:
    """The validated runtime configuration of ``entry`` (raises :class:`~.config.ConfigError` when it is invalid)."""
    options = entry.options

    def opt(key: str, default: Any = None) -> Any:
        return get_option(options, key, default)

    quality = int(_number(opt(CONF_DEFAULT_QUALITY, DEFAULT_QUALITY), DEFAULT_QUALITY))
    data: dict[str, Any] = {
        "service": {
            "public_url": public_url(entry, base_url),
            "locale": locale_of(hass, options),
            "db_file": str(storage / DB_FILE),
        },
        "jutsu": {
            "profile_dir": str(storage),
            "default_quality": quality if quality in QUALITIES else DEFAULT_QUALITY,
        },
        "targets": targets_from_entry(hass, entry),
    }
    countdown = opt(CONF_AUTOPLAY_COUNTDOWN)
    if countdown is not None:
        data["tracker"] = {"autoplay_countdown_s": _number(countdown, 0.0)}
    notify: dict[str, Any] = {}
    quiet_start, quiet_end = opt(CONF_QUIET_START), opt(CONF_QUIET_END)
    if quiet_start is not None or quiet_end is not None:
        notify["quiet_hours"] = [hhmm(quiet_start, "00:00"), hhmm(quiet_end, "08:00")]
    if opt(CONF_CHECK_INTERVAL) is not None:
        notify["check_interval_min"] = int(_number(opt(CONF_CHECK_INTERVAL), 30))
    if notify:
        data["notify"] = notify
    if opt(CONF_SYNC_TIME) is not None:
        data["library"] = {"sync_time": hhmm(opt(CONF_SYNC_TIME), "04:00")}
    agent = str(opt(CONF_CONVERSATION_AGENT, "") or "")
    data["resolver"] = {"agent_id": agent}
    recommend: dict[str, Any] = {}
    if opt(CONF_RECOMMENDATIONS) is not None:
        recommend["enabled"] = bool(opt(CONF_RECOMMENDATIONS))
    query = str(opt(CONF_DEFAULT_QUERY, "") or "").strip()
    if query:
        recommend["default_query"] = query
    if recommend:
        data["recommend"] = recommend
    return from_dict(data)


def used_words(subentries: Iterable[ConfigSubentry], *, skip: str | None = None) -> dict[str, str]:
    """Command word (lowercase) -> TV name, over the TV subentries except ``skip`` (a subentry id)."""
    owners: dict[str, str] = {}
    for sub in subentries:
        if sub.subentry_type != SUBENTRY_TARGET or sub.subentry_id == skip:
            continue
        for word in _words(sub.data.get(CONF_WORDS)):
            owners.setdefault(word.lower(), str(sub.data.get(CONF_NAME) or sub.title))
    return owners


__all__ = [
    "TargetConfig",
    "build_config",
    "channel_subentries",
    "get_option",
    "hhmm",
    "internal_base_url",
    "locale_of",
    "platform_of",
    "public_url",
    "storage_dir",
    "stream_base_url",
    "target_from_subentry",
    "target_subentries",
    "targets_from_entry",
    "used_words",
]
