"""Config flow of Jutsu TV: sign in to jut.su, sign in again, change the account, options and the subentries.

The account is checked with a real login through :mod:`~.jutsu.auth` (a throw-away cookie folder, so a failed attempt
leaves nothing behind). The jut.su user id (the ``dle_user_id`` cookie) is the entry's unique id: one entry per
account, and a different account is refused in the re-authentication and reconfigure flows.
"""

from __future__ import annotations

import logging
import shutil
import tempfile
from collections.abc import Mapping
from functools import partial
from pathlib import Path
from typing import Any

import probatio
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import section
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
    TimeSelector,
)

from . import runtime
from .config import JutsuConfig, RecommendConfig
from .const import (
    CONF_AUTOPLAY_COUNTDOWN,
    CONF_CHECK_INTERVAL,
    CONF_CONVERSATION_AGENT,
    CONF_DEFAULT_QUALITY,
    CONF_DEFAULT_QUERY,
    CONF_LOCALE,
    CONF_PANEL_TITLE,
    CONF_PANEL_URL_PATH,
    CONF_PASSWORD,
    CONF_QUIET_END,
    CONF_QUIET_START,
    CONF_RECOMMENDATIONS,
    CONF_SHOW_PANEL,
    CONF_STREAM_BASE_URL,
    CONF_SYNC_TIME,
    CONF_USERNAME,
    DEFAULT_PANEL_TITLES,
    DEFAULT_PANEL_URL_PATH,
    DEFAULT_QUALITY,
    DOMAIN,
    LOCALES,
    QUALITIES,
    SUBENTRY_CHANNEL,
    SUBENTRY_TARGET,
)
from .entry_config import get_option, hhmm, locale_of
from .flow_channel import ChannelSubentryFlow
from .flow_target import TargetSubentryFlow
from .jutsu import auth, site
from .jutsu.client import AuthFailed, SiteError

_LOGGER = logging.getLogger(__name__)

SECTION_GENERAL = "general"
SECTION_PLAYBACK = "playback"
SECTION_NOTIFICATIONS = "notifications"
SECTION_LIBRARY = "library"
SECTION_AI = "ai"

DEFAULT_COUNTDOWN_S = 0
DEFAULT_CHECK_INTERVAL_MIN = 30
DEFAULT_QUIET_START = "00:00"
DEFAULT_QUIET_END = "08:00"
DEFAULT_SYNC_TIME = "04:00"
DEFAULT_QUERY = RecommendConfig().default_query


class AccountError(Exception):
    """The account check failed; ``key`` is the flow error to show."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key


async def async_check_account(hass: HomeAssistant, username: str, password: str) -> str:
    """Sign in to jut.su with the credentials and return the account's id (its ``dle_user_id`` cookie).

    Raises :class:`AccountError` with the flow error key: ``invalid_auth``, ``cannot_connect``, ``blocked`` or
    ``unknown``."""
    folder = Path(await hass.async_add_executor_job(partial(tempfile.mkdtemp, prefix="jutsu_tv_login_")))
    defaults = JutsuConfig()
    try:
        client = await hass.async_add_executor_job(
            partial(
                runtime.create_client,
                folder,
                user_agent=defaults.user_agent,
                min_interval_s=defaults.min_interval_s,
            )
        )
        try:
            await auth.login(client, username, password)
            user_id = client.cookies().get(site.COOKIE_USER_ID)
        finally:
            await client.aclose()
    except AuthFailed as err:
        raise AccountError("invalid_auth") from err
    except SiteError as err:
        raise AccountError("blocked" if "cloudflare" in str(err).lower() else "cannot_connect") from err
    except Exception as err:
        _LOGGER.exception("Unexpected error while signing in to jut.su")
        raise AccountError("unknown") from err
    finally:
        await hass.async_add_executor_job(partial(shutil.rmtree, folder, ignore_errors=True))
    if not user_id:
        raise AccountError("invalid_auth")
    return user_id


def _password_selector() -> TextSelector:
    return TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password"))


def _account_schema(username: str = "") -> probatio.Schema:
    return probatio.Schema(
        {
            probatio.Required(CONF_USERNAME, default=username): TextSelector(
                TextSelectorConfig(type=TextSelectorType.TEXT, autocomplete="username")
            ),
            probatio.Required(CONF_PASSWORD): _password_selector(),
        }
    )


class JutsuTvConfigFlow(ConfigFlow, domain=DOMAIN):
    """Sign in with a jut.su account."""

    VERSION = 1
    MINOR_VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return JutsuTvOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        return {SUBENTRY_TARGET: TargetSubentryFlow, SUBENTRY_CHANNEL: ChannelSubentryFlow}

    # --- first sign-in --------------------------------------------------------------------------------------------
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        username = ""
        if user_input is not None:
            username = str(user_input[CONF_USERNAME]).strip()
            try:
                user_id = await async_check_account(self.hass, username, user_input[CONF_PASSWORD])
            except AccountError as err:
                errors["base"] = err.key
            else:
                await self.async_set_unique_id(user_id)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(
                    title=username,
                    data={CONF_USERNAME: username, CONF_PASSWORD: user_input[CONF_PASSWORD]},
                )
        return self.async_show_form(step_id="user", data_schema=_account_schema(username), errors=errors)

    # --- sign in again --------------------------------------------------------------------------------------------
    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reauth_entry()
        username = str(entry.data.get(CONF_USERNAME) or "")
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                user_id = await async_check_account(self.hass, username, user_input[CONF_PASSWORD])
            except AccountError as err:
                errors["base"] = err.key
            else:
                await self.async_set_unique_id(user_id)
                self._abort_if_unique_id_mismatch(reason="wrong_account")
                return self._finish(entry, {CONF_PASSWORD: user_input[CONF_PASSWORD]})
        schema = probatio.Schema({probatio.Required(CONF_PASSWORD): _password_selector()})
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=schema,
            errors=errors,
            description_placeholders={"username": username},
        )

    # --- change the account ---------------------------------------------------------------------------------------
    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self._get_reconfigure_entry()
        username = str(entry.data.get(CONF_USERNAME) or "")
        errors: dict[str, str] = {}
        if user_input is not None:
            username = str(user_input[CONF_USERNAME]).strip()
            try:
                user_id = await async_check_account(self.hass, username, user_input[CONF_PASSWORD])
            except AccountError as err:
                errors["base"] = err.key
            else:
                await self.async_set_unique_id(user_id)
                self._abort_if_unique_id_mismatch(reason="wrong_account")
                return self._finish(
                    entry, {CONF_USERNAME: username, CONF_PASSWORD: user_input[CONF_PASSWORD]}
                )
        return self.async_show_form(
            step_id="reconfigure", data_schema=_account_schema(username), errors=errors
        )

    def _finish(self, entry: ConfigEntry, updates: dict[str, Any]) -> ConfigFlowResult:
        """Store the new credentials. A running entry reloads through its update listener; an entry whose setup
        failed (no listener yet) is reloaded here."""
        title = updates.get(CONF_USERNAME, entry.title)
        if entry.update_listeners:
            return self.async_update_and_abort(entry, title=title, data_updates=updates)
        return self.async_update_reload_and_abort(entry, title=title, data_updates=updates)


# --- options ------------------------------------------------------------------------------------------------------------


def _quality_options() -> list[SelectOptionDict]:
    return [SelectOptionDict(value=str(q), label=f"{q}p") for q in QUALITIES]


def _locale_options() -> list[SelectOptionDict]:
    names = {"ru": "Русский", "en": "English"}
    return [SelectOptionDict(value=code, label=names[code]) for code in LOCALES]


def _text() -> TextSelector:
    return TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT))


def options_schema() -> probatio.Schema:
    """The options form: five sections (only the playback one starts open)."""
    return probatio.Schema(
        {
            probatio.Required(SECTION_PLAYBACK): section(
                probatio.Schema(
                    {
                        probatio.Required(CONF_DEFAULT_QUALITY, default=str(DEFAULT_QUALITY)): SelectSelector(
                            SelectSelectorConfig(options=_quality_options(), mode=SelectSelectorMode.DROPDOWN)
                        ),
                        probatio.Required(
                            CONF_AUTOPLAY_COUNTDOWN, default=DEFAULT_COUNTDOWN_S
                        ): NumberSelector(
                            NumberSelectorConfig(
                                min=0, max=60, step=1, unit_of_measurement="s", mode=NumberSelectorMode.BOX
                            )
                        ),
                        probatio.Optional(CONF_STREAM_BASE_URL): TextSelector(
                            TextSelectorConfig(type=TextSelectorType.URL)
                        ),
                    }
                ),
                {"collapsed": False},
            ),
            probatio.Required(SECTION_GENERAL): section(
                probatio.Schema(
                    {
                        probatio.Required(CONF_LOCALE, default="en"): SelectSelector(
                            SelectSelectorConfig(options=_locale_options(), mode=SelectSelectorMode.DROPDOWN)
                        ),
                        probatio.Required(CONF_SHOW_PANEL, default=True): BooleanSelector(),
                        probatio.Required(CONF_PANEL_URL_PATH, default=DEFAULT_PANEL_URL_PATH): _text(),
                        probatio.Optional(CONF_PANEL_TITLE): _text(),
                    }
                ),
                {"collapsed": True},
            ),
            probatio.Required(SECTION_NOTIFICATIONS): section(
                probatio.Schema(
                    {
                        probatio.Required(CONF_QUIET_START, default=DEFAULT_QUIET_START): TimeSelector(),
                        probatio.Required(CONF_QUIET_END, default=DEFAULT_QUIET_END): TimeSelector(),
                        probatio.Required(
                            CONF_CHECK_INTERVAL, default=DEFAULT_CHECK_INTERVAL_MIN
                        ): NumberSelector(
                            NumberSelectorConfig(
                                min=15,
                                max=240,
                                step=5,
                                unit_of_measurement="min",
                                mode=NumberSelectorMode.BOX,
                            )
                        ),
                    }
                ),
                {"collapsed": True},
            ),
            probatio.Required(SECTION_LIBRARY): section(
                probatio.Schema(
                    {probatio.Required(CONF_SYNC_TIME, default=DEFAULT_SYNC_TIME): TimeSelector()}
                ),
                {"collapsed": True},
            ),
            probatio.Required(SECTION_AI): section(
                probatio.Schema(
                    {
                        probatio.Optional(CONF_CONVERSATION_AGENT): EntitySelector(
                            EntitySelectorConfig(domain="conversation")
                        ),
                        probatio.Required(CONF_RECOMMENDATIONS, default=True): BooleanSelector(),
                        probatio.Required(CONF_DEFAULT_QUERY, default=DEFAULT_QUERY): _text(),
                    }
                ),
                {"collapsed": True},
            ),
        }
    )


def _normalise(user_input: Mapping[str, Any]) -> dict[str, Any]:
    """What is stored: the sections as they were filled in, with numbers as numbers and times as ``HH:MM``."""
    data: dict[str, Any] = {name: dict(values) for name, values in user_input.items()}
    playback = data[SECTION_PLAYBACK]
    playback[CONF_DEFAULT_QUALITY] = int(playback[CONF_DEFAULT_QUALITY])
    playback[CONF_AUTOPLAY_COUNTDOWN] = int(playback[CONF_AUTOPLAY_COUNTDOWN])
    if not str(playback.get(CONF_STREAM_BASE_URL) or "").strip():
        playback.pop(CONF_STREAM_BASE_URL, None)
    else:
        playback[CONF_STREAM_BASE_URL] = str(playback[CONF_STREAM_BASE_URL]).strip().rstrip("/")
    notifications = data[SECTION_NOTIFICATIONS]
    notifications[CONF_QUIET_START] = hhmm(notifications[CONF_QUIET_START], DEFAULT_QUIET_START)
    notifications[CONF_QUIET_END] = hhmm(notifications[CONF_QUIET_END], DEFAULT_QUIET_END)
    notifications[CONF_CHECK_INTERVAL] = int(notifications[CONF_CHECK_INTERVAL])
    data[SECTION_LIBRARY][CONF_SYNC_TIME] = hhmm(data[SECTION_LIBRARY][CONF_SYNC_TIME], DEFAULT_SYNC_TIME)
    if not data[SECTION_AI].get(CONF_CONVERSATION_AGENT):
        data[SECTION_AI].pop(CONF_CONVERSATION_AGENT, None)
    if not str(data[SECTION_GENERAL].get(CONF_PANEL_TITLE) or "").strip():
        data[SECTION_GENERAL].pop(CONF_PANEL_TITLE, None)  # empty: the title of the language
    data[SECTION_GENERAL][CONF_PANEL_URL_PATH] = (
        str(data[SECTION_GENERAL][CONF_PANEL_URL_PATH]).strip().strip("/") or DEFAULT_PANEL_URL_PATH
    )
    return data


class JutsuTvOptionsFlow(OptionsFlow):
    """The account's settings. Saving reloads the entry (after the episode that is playing ends)."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(data=_normalise(user_input))
        options = self.config_entry.options

        def current(key: str, default: Any) -> Any:
            return get_option(options, key, default)

        suggested = {
            SECTION_PLAYBACK: {
                CONF_DEFAULT_QUALITY: str(current(CONF_DEFAULT_QUALITY, DEFAULT_QUALITY)),
                CONF_AUTOPLAY_COUNTDOWN: current(CONF_AUTOPLAY_COUNTDOWN, DEFAULT_COUNTDOWN_S),
                CONF_STREAM_BASE_URL: current(CONF_STREAM_BASE_URL, ""),
            },
            SECTION_GENERAL: {
                CONF_LOCALE: locale_of(self.hass, options),
                CONF_SHOW_PANEL: current(CONF_SHOW_PANEL, True),
                CONF_PANEL_URL_PATH: current(CONF_PANEL_URL_PATH, DEFAULT_PANEL_URL_PATH),
                CONF_PANEL_TITLE: current(
                    CONF_PANEL_TITLE, DEFAULT_PANEL_TITLES[locale_of(self.hass, options)]
                ),
            },
            SECTION_NOTIFICATIONS: {
                CONF_QUIET_START: current(CONF_QUIET_START, DEFAULT_QUIET_START),
                CONF_QUIET_END: current(CONF_QUIET_END, DEFAULT_QUIET_END),
                CONF_CHECK_INTERVAL: current(CONF_CHECK_INTERVAL, DEFAULT_CHECK_INTERVAL_MIN),
            },
            SECTION_LIBRARY: {CONF_SYNC_TIME: current(CONF_SYNC_TIME, DEFAULT_SYNC_TIME)},
            SECTION_AI: {
                CONF_CONVERSATION_AGENT: current(CONF_CONVERSATION_AGENT, ""),
                CONF_RECOMMENDATIONS: current(CONF_RECOMMENDATIONS, True),
                CONF_DEFAULT_QUERY: current(CONF_DEFAULT_QUERY, DEFAULT_QUERY),
            },
        }
        schema = self.add_suggested_values_to_schema(options_schema(), suggested)
        return self.async_show_form(step_id="init", data_schema=schema)
