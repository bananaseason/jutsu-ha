"""Repair issues of one config entry: no TV yet, the stream address, TVs whose player is gone, channels whose bot is
gone."""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir

from .const import (
    CHANNEL_TELEGRAM_BOT,
    CONF_BOT_ENTRY_ID,
    CONF_CHANNEL_KIND,
    CONF_MEDIA_PLAYER,
    CONF_NAME,
    DOMAIN,
)
from .entry_config import channel_subentries, stream_base_url, target_subentries

ISSUE_NO_TV = "no_tv"
ISSUE_STREAM_URL_HTTPS = "stream_url_https"
ISSUE_TARGET_ENTITY_MISSING = "target_entity_missing"
ISSUE_TELEGRAM_BOT_MISSING = "telegram_bot_missing"
_PREFIXES = (ISSUE_NO_TV, ISSUE_STREAM_URL_HTTPS, ISSUE_TARGET_ENTITY_MISSING, ISSUE_TELEGRAM_BOT_MISSING)


def _issue_id(kind: str, entry: ConfigEntry, subentry_id: str = "") -> str:
    return "_".join(part for part in (kind, entry.entry_id, subentry_id) if part)


def _sync(
    hass: HomeAssistant, issue_id: str, active: bool, translation_key: str, **placeholders: str
) -> None:
    if active:
        ir.async_create_issue(
            hass,
            DOMAIN,
            issue_id,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=translation_key,
            translation_placeholders=placeholders or None,
        )
    else:
        ir.async_delete_issue(hass, DOMAIN, issue_id)


def _entity_known(hass: HomeAssistant, entity_id: str) -> bool:
    return hass.states.get(entity_id) is not None or er.async_get(hass).async_get(entity_id) is not None


def async_update_issues(hass: HomeAssistant, entry: ConfigEntry, base_url: str) -> None:
    """Create the issues that apply to ``entry`` now and clear those that no longer do."""
    # Nothing can play until a TV is added: point the new user at the integration page, clear it with the first TV.
    _sync(hass, _issue_id(ISSUE_NO_TV, entry), not target_subentries(entry), ISSUE_NO_TV)
    # A TV refuses https (some LG renderers answer error 716), so a computed https-only address needs an override.
    https_only = not stream_base_url(entry) and base_url.lower().startswith("https://")
    _sync(hass, _issue_id(ISSUE_STREAM_URL_HTTPS, entry), https_only, ISSUE_STREAM_URL_HTTPS, url=base_url)
    for sub in target_subentries(entry):
        entity_id = str(sub.data.get(CONF_MEDIA_PLAYER) or "")
        missing = bool(entity_id) and not _entity_known(hass, entity_id)
        _sync(
            hass,
            _issue_id(ISSUE_TARGET_ENTITY_MISSING, entry, sub.subentry_id),
            missing,
            ISSUE_TARGET_ENTITY_MISSING,
            target=str(sub.data.get(CONF_NAME) or sub.title),
            entity_id=entity_id,
        )
    for sub in channel_subentries(entry):
        bot_id = str(sub.data.get(CONF_BOT_ENTRY_ID) or "")
        telegram = sub.data.get(CONF_CHANNEL_KIND) == CHANNEL_TELEGRAM_BOT
        missing = telegram and hass.config_entries.async_get_entry(bot_id) is None
        _sync(
            hass,
            _issue_id(ISSUE_TELEGRAM_BOT_MISSING, entry, sub.subentry_id),
            missing,
            ISSUE_TELEGRAM_BOT_MISSING,
            channel=sub.title,
        )
    _drop_stale(hass, entry)


def _issue_ids_of(hass: HomeAssistant, entry: ConfigEntry) -> list[str]:
    return [
        issue_id
        for domain, issue_id in ir.async_get(hass).issues
        if domain == DOMAIN and issue_id.startswith(_PREFIXES) and entry.entry_id in issue_id
    ]


def _drop_stale(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Issues of subentries that were deleted."""
    live = {_issue_id(ISSUE_NO_TV, entry), _issue_id(ISSUE_STREAM_URL_HTTPS, entry)}
    live |= {_issue_id(ISSUE_TARGET_ENTITY_MISSING, entry, s.subentry_id) for s in target_subentries(entry)}
    live |= {_issue_id(ISSUE_TELEGRAM_BOT_MISSING, entry, s.subentry_id) for s in channel_subentries(entry)}
    for issue_id in _issue_ids_of(hass, entry):
        if issue_id not in live:
            ir.async_delete_issue(hass, DOMAIN, issue_id)


def async_delete_issues(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Remove every issue of ``entry`` (the entry is being removed)."""
    for issue_id in _issue_ids_of(hass, entry):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
