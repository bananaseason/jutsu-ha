"""Diagnostics download: runtime health, what the hub holds, the TVs and the tracker session, secrets redacted."""

from __future__ import annotations

import re
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import CONF_CHAT_ID, CONF_PASSWORD, CONF_USERNAME

TO_REDACT = {
    CONF_USERNAME,
    CONF_PASSWORD,
    CONF_CHAT_ID,
    "title",  # the config entry title is the (masked) login
    "cookies",
    "cookie",
    "dle_user_id",
    "dle_password",
    "dle_login_hash",
    "the_login_hash",
    "login_hash",
    "token",
    "access_token",
    "api_key",
    "url",
    "stream_url",
    "signed_url",
    "next_url",
}

_URL = re.compile(r"https?://\S+")


def _scrub(value: Any) -> Any:
    """Free text (last error, reasons) may quote a signed video URL: keep the sentence, drop the address."""
    if isinstance(value, str):
        return _URL.sub("<url>", value)
    if isinstance(value, dict):
        return {k: _scrub(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_scrub(v) for v in value]
    return value


def _target(target: Any) -> dict[str, Any]:
    return {
        "key": getattr(target, "key", None),
        "name": getattr(target, "name", None),
        "default": getattr(target, "default", None),
        "method": getattr(target, "method", None),
        "media_player": getattr(target, "media_player", None),
        "dlna_location": getattr(target, "dlna_location", None),
    }


def _session(service: Any) -> dict[str, Any] | None:
    session = getattr(getattr(service, "tracker", None), "session", None)
    if session is None:
        return None
    episode = getattr(session, "episode", None)
    return {
        "state": str(getattr(session, "state", "")),
        "target": getattr(session, "target", None),
        "player": getattr(session, "player_name", None),
        "quality": getattr(session, "quality", None),
        "position_s": getattr(session, "position_s", None),
        "duration_s": getattr(session, "duration_s", None),
        "fail_reason": getattr(session, "fail_reason", None),
        "episode_id": getattr(episode, "id", None),
        "anime": getattr(episode, "anime_slug", None),
    }


async def async_get_config_entry_diagnostics(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    runtime = entry.runtime_data
    hub = runtime.hub
    return async_redact_data(
        {
            "entry": {
                "title": entry.title,
                "unique_id": entry.unique_id,
                "data": dict(entry.data),
                "options": dict(entry.options),
            },
            "health": _scrub(runtime.service.health()),
            "hub": {"keys": hub.keys(), "sizes": hub.sizes(), "settings": dict(hub.settings)},
            "targets": [_target(t) for t in runtime.cfg.targets],
            "session": _scrub(_session(runtime.service)),
        },
        TO_REDACT,
    )
