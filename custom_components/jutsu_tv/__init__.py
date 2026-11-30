"""Jutsu TV: watch jut.su on your TVs from Home Assistant, with progress kept on jut.su."""

from __future__ import annotations

import shutil

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryError, ConfigEntryNotReady
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.typing import ConfigType

from .config import ConfigError
from .const import CONF_PASSWORD, CONF_USERNAME, DOMAIN, PLATFORMS, VERSION
from .entry_config import build_config, channel_subentries, internal_base_url, storage_dir
from .issues import async_delete_issues, async_update_issues
from .jutsu.client import AuthFailed, SiteError
from .log import event, get_logger
from .notify.channels import channels_from_subentries
from .notify.telegram import TelegramListener
from .panel import async_register_panel, async_register_static, async_unregister_panel
from .runtime import Runtime, async_verify_login, build_runtime, signature
from .services import async_register_services
from .views import async_register_views

__version__ = VERSION

type JutsuConfigEntry = ConfigEntry[Runtime]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Set up the parts shared by every account: the services, the views and the panel's static files."""
    async_register_services(hass)
    async_register_views(hass)
    await async_register_static(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: JutsuConfigEntry) -> bool:
    """Set up one jut.su account."""
    log = get_logger("setup")
    directory = storage_dir(hass, entry)
    await hass.async_add_executor_job(lambda: directory.mkdir(parents=True, exist_ok=True))
    base_url = internal_base_url(hass)
    try:
        cfg = build_config(hass, entry, directory, base_url)
    except ConfigError as err:
        raise ConfigEntryError(
            translation_domain=DOMAIN,
            translation_key="config_invalid",
            translation_placeholders={"error": str(err)},
        ) from err
    runtime = await build_runtime(hass, entry, cfg)
    try:
        await _verify_login(entry, runtime)
    except BaseException:
        await runtime.stop()
        raise
    entry.runtime_data = runtime
    runtime.on_reload = lambda: hass.config_entries.async_schedule_reload(entry.entry_id)
    runtime.service.on_auth_failed = lambda: entry.async_start_reauth(hass)
    await runtime.start()
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    await async_register_panel(hass, entry)
    entry.async_on_unload(
        TelegramListener(hass, entry, runtime.service, runtime.sender.channels).async_start()
    )
    async_update_issues(hass, entry, base_url)
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    event(log, "setup.done", entry=entry.entry_id, targets=len(cfg.targets))
    return True


async def _verify_login(entry: ConfigEntry, runtime: Runtime) -> None:
    username = str(entry.data.get(CONF_USERNAME) or "")
    password = str(entry.data.get(CONF_PASSWORD) or "")
    try:
        await async_verify_login(runtime.site, username, password)
    except AuthFailed as err:
        raise ConfigEntryAuthFailed(translation_domain=DOMAIN, translation_key="auth_failed") from err
    except SiteError as err:
        raise ConfigEntryNotReady(translation_domain=DOMAIN, translation_key="cannot_connect") from err


async def _async_options_updated(hass: HomeAssistant, entry: JutsuConfigEntry) -> None:
    """Apply a change of the entry: channels at once, everything else with a reload (after the episode ends)."""
    runtime = entry.runtime_data
    core, channels = signature(entry)
    applied_core, applied_channels = runtime.applied
    if channels != applied_channels:
        runtime.sender.update(channels_from_subentries(channel_subentries(entry)))
    runtime.applied = (applied_core, channels)
    if core == applied_core:
        async_update_issues(hass, entry, internal_base_url(hass))
        return
    if runtime.service.tracker.is_active():
        runtime.reload_pending = True
        event(get_logger("setup"), "reload.deferred", entry=entry.entry_id)
        return
    hass.config_entries.async_schedule_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: JutsuConfigEntry) -> bool:
    """Unload one account: the platforms first, then the runtime (it saves the position and stops the renderer)."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        async_unregister_panel(hass, entry)
        await entry.runtime_data.stop()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the account's database and cookies and its repair issues."""
    async_delete_issues(hass, entry)
    directory = storage_dir(hass, entry)
    await hass.async_add_executor_job(shutil.rmtree, directory, True)


__all__ = [
    "CONFIG_SCHEMA",
    "JutsuConfigEntry",
    "async_remove_entry",
    "async_setup",
    "async_setup_entry",
    "async_unload_entry",
]
