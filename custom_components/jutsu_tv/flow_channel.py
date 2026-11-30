"""The ``channel`` subentry flow: "Add notification channel" and its reconfigure.

Steps: pick the kind of channel, then its destination (a Telegram chat of Home Assistant's Telegram bot integration, a
``notify`` entity or a legacy ``notify`` service), then the notification kinds the channel receives. The same
destination steps and the kinds step run again when a channel is reconfigured.
"""

from __future__ import annotations

from typing import Any, Final

import probatio
from homeassistant.config_entries import (
    SOURCE_RECONFIGURE,
    ConfigEntry,
    ConfigSubentryFlow,
    SubentryFlowResult,
)
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    BooleanSelector,
    ConfigEntrySelector,
    ConfigEntrySelectorConfig,
    EntitySelector,
    EntitySelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)

from .const import (
    CHANNEL_KINDS,
    CHANNEL_NOTIFY_ENTITY,
    CHANNEL_NOTIFY_SERVICE,
    CHANNEL_TELEGRAM_BOT,
    CONF_BOT_ENTRY_ID,
    CONF_CHANNEL_KIND,
    CONF_CHAT_ID,
    CONF_COMMANDS,
    CONF_ENTITY_ID,
    CONF_KINDS,
    CONF_NAME,
    CONF_SERVICE,
    DOMAIN,
    KINDS,
    SUBENTRY_CHANNEL,
)
from .notify.channels import (
    TELEGRAM_ONLY_KINDS,
    connected_message,
    default_kinds,
    legacy_service_name,
)
from .notify.telegram import BOT_CHAT_SUBENTRY, BOT_DOMAIN, TelegramChannel

SUBENTRY_TYPE: Final = SUBENTRY_CHANNEL

DEFAULT_TELEGRAM_NAME: Final = "telegram"  # the suggested channel names, per language of the UI
DEFAULT_NOTIFY_NAME: Final = "phone"
_DEFAULT_NAMES: Final = {
    DEFAULT_TELEGRAM_NAME: {"en": "Telegram", "ru": "Телеграм"},
    DEFAULT_NOTIFY_NAME: {"en": "Phone", "ru": "Телефон"},
}


def _required(key: str, default: Any) -> probatio.Required:
    return probatio.Required(key, default=default) if default not in ("", None) else probatio.Required(key)


class ChannelSubentryFlow(ConfigSubentryFlow):
    """Add or reconfigure one notification channel."""

    def __init__(self) -> None:
        super().__init__()
        self._data: dict[str, Any] = {}
        self._title = ""
        self._unique_id: str | None = None

    def _default_name(self, key: str) -> str:
        """The suggested name of a channel, in the language of the Home Assistant UI."""
        return _DEFAULT_NAMES[key]["ru" if self.hass.config.language.lower().startswith("ru") else "en"]

    # ------------------------------------------------------------------------------------------------ add
    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            kind = user_input[CONF_CHANNEL_KIND]
            if kind == CHANNEL_TELEGRAM_BOT and not self._bots():
                errors["base"] = "no_telegram_bot"
            else:
                self._data = {CONF_CHANNEL_KIND: kind}
                return await self._destination_step(kind)
        schema = probatio.Schema(
            {
                probatio.Required(CONF_CHANNEL_KIND, default=CHANNEL_TELEGRAM_BOT): SelectSelector(
                    SelectSelectorConfig(
                        options=list(CHANNEL_KINDS),
                        mode=SelectSelectorMode.LIST,
                        translation_key="channel_kind",
                    )
                )
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)

    # ------------------------------------------------------------------------------------------ reconfigure
    async def async_step_reconfigure(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        subentry = self._get_reconfigure_subentry()
        self._data = dict(subentry.data)
        self._title = subentry.title
        return await self._destination_step(str(self._data.get(CONF_CHANNEL_KIND)))

    async def _destination_step(self, kind: str) -> SubentryFlowResult:
        if kind == CHANNEL_TELEGRAM_BOT:
            return await self.async_step_telegram_bot()
        if kind == CHANNEL_NOTIFY_ENTITY:
            return await self.async_step_notify_entity()
        if kind == CHANNEL_NOTIFY_SERVICE:
            return await self.async_step_notify_service()
        return self.async_abort(reason="unknown_channel")

    # ---------------------------------------------------------------------------------------------- telegram
    async def async_step_telegram_bot(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        """Which bot. Skipped when there is one bot, or when a channel is reconfigured (its bot stays)."""
        bots = self._bots()
        if user_input is None:
            known = self._data.get(CONF_BOT_ENTRY_ID)
            if known and any(bot.entry_id == known for bot in bots):
                return await self.async_step_telegram_chat()
            if len(bots) == 1:
                self._data[CONF_BOT_ENTRY_ID] = bots[0].entry_id
                return await self.async_step_telegram_chat()
            if not bots:
                return self.async_abort(reason="no_telegram_bot")
        else:
            self._data[CONF_BOT_ENTRY_ID] = user_input[CONF_BOT_ENTRY_ID]
            return await self.async_step_telegram_chat()
        schema = probatio.Schema(
            {
                probatio.Required(CONF_BOT_ENTRY_ID): ConfigEntrySelector(
                    ConfigEntrySelectorConfig(integration=BOT_DOMAIN)
                )
            }
        )
        return self.async_show_form(step_id="telegram_bot", data_schema=schema)

    async def async_step_telegram_chat(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        bot = self.hass.config_entries.async_get_entry(str(self._data.get(CONF_BOT_ENTRY_ID)))
        if bot is None or bot.domain != BOT_DOMAIN:
            return self.async_abort(reason="no_telegram_bot")
        chats = {
            str(sub.data["chat_id"]): sub.title
            for sub in bot.subentries.values()
            if sub.subentry_type == BOT_CHAT_SUBENTRY and "chat_id" in sub.data
        }
        errors: dict[str, str] = {}
        placeholders: dict[str, str] = {}
        values: dict[str, Any] = {
            CONF_NAME: self._title or self._default_name(DEFAULT_TELEGRAM_NAME),
            CONF_CHAT_ID: self._data.get(CONF_CHAT_ID) or next(iter(chats), ""),
            CONF_COMMANDS: self._data.get(CONF_COMMANDS, True),
        }
        if user_input is not None:
            values = {**values, **user_input}
            chat_id = str(user_input[CONF_CHAT_ID]).strip()
            values[CONF_CHAT_ID] = chat_id
            unique_id = f"{CHANNEL_TELEGRAM_BOT}:{bot.entry_id}:{chat_id}"
            if chat_id not in chats:
                errors[CONF_CHAT_ID] = "chat_not_allowed"
            elif self._in_use(unique_id):
                errors[CONF_CHAT_ID] = "chat_in_use"
            elif self._used_by_other_entry(unique_id):
                errors[CONF_CHAT_ID] = "chat_used_elsewhere"
            elif chat_id != self._data.get(CONF_CHAT_ID):
                try:
                    await TelegramChannel(self.hass, bot.entry_id, chat_id).send(
                        connected_message(self.hass.config.language)
                    )
                except Exception as err:  # noqa: BLE001 - whatever the bot says is shown to the user
                    errors[CONF_CHAT_ID] = "chat_unreachable"
                    placeholders["error"] = str(err)
            if not errors:
                self._title = str(user_input[CONF_NAME]).strip() or self._default_name(DEFAULT_TELEGRAM_NAME)
                self._data.update({CONF_CHAT_ID: chat_id, CONF_COMMANDS: bool(user_input[CONF_COMMANDS])})
                self._unique_id = unique_id
                return await self.async_step_kinds()
        schema = probatio.Schema(
            {
                probatio.Required(CONF_NAME, default=values[CONF_NAME]): TextSelector(),
                probatio.Required(CONF_CHAT_ID, default=values[CONF_CHAT_ID]): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            SelectOptionDict(value=chat, label=f"{title} ({chat})")
                            for chat, title in chats.items()
                        ],
                        custom_value=True,
                        mode=SelectSelectorMode.DROPDOWN,
                    )
                ),
                probatio.Required(CONF_COMMANDS, default=values[CONF_COMMANDS]): BooleanSelector(),
            }
        )
        return self.async_show_form(
            step_id="telegram_chat",
            data_schema=schema,
            errors=errors,
            description_placeholders=placeholders,
        )

    # ------------------------------------------------------------------------------------------------ notify
    async def async_step_notify_entity(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        values: dict[str, Any] = {
            CONF_NAME: self._title or self._default_name(DEFAULT_NOTIFY_NAME),
            CONF_ENTITY_ID: self._data.get(CONF_ENTITY_ID, ""),
        }
        if user_input is not None:
            values = {**values, **user_input}
            entity_id = str(user_input[CONF_ENTITY_ID])
            unique_id = f"{CHANNEL_NOTIFY_ENTITY}:{entity_id}"
            known = er.async_get(self.hass).async_get(entity_id) or self.hass.states.get(entity_id)
            if known is None:
                errors[CONF_ENTITY_ID] = "notify_target_missing"
            elif self._in_use(unique_id):
                errors[CONF_ENTITY_ID] = "channel_in_use"
            else:
                self._title = str(user_input[CONF_NAME]).strip() or self._default_name(DEFAULT_NOTIFY_NAME)
                self._data[CONF_ENTITY_ID] = entity_id
                self._unique_id = unique_id
                return await self.async_step_kinds()
        schema = probatio.Schema(
            {
                probatio.Required(CONF_NAME, default=values[CONF_NAME]): TextSelector(),
                _required(CONF_ENTITY_ID, values[CONF_ENTITY_ID]): EntitySelector(
                    EntitySelectorConfig(domain="notify")
                ),
            }
        )
        return self.async_show_form(step_id="notify_entity", data_schema=schema, errors=errors)

    async def async_step_notify_service(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        errors: dict[str, str] = {}
        values: dict[str, Any] = {
            CONF_NAME: self._title or self._default_name(DEFAULT_NOTIFY_NAME),
            CONF_SERVICE: self._data.get(CONF_SERVICE, ""),
        }
        if user_input is not None:
            values = {**values, **user_input}
            service = legacy_service_name(str(user_input[CONF_SERVICE]))
            unique_id = f"{CHANNEL_NOTIFY_SERVICE}:{service}"
            if not service or not self.hass.services.has_service("notify", service):
                errors[CONF_SERVICE] = "notify_target_missing"
            elif self._in_use(unique_id):
                errors[CONF_SERVICE] = "channel_in_use"
            else:
                self._title = str(user_input[CONF_NAME]).strip() or self._default_name(DEFAULT_NOTIFY_NAME)
                self._data[CONF_SERVICE] = service
                self._unique_id = unique_id
                return await self.async_step_kinds()
        schema = probatio.Schema(
            {
                probatio.Required(CONF_NAME, default=values[CONF_NAME]): TextSelector(),
                _required(CONF_SERVICE, values[CONF_SERVICE]): TextSelector(),
            }
        )
        return self.async_show_form(step_id="notify_service", data_schema=schema, errors=errors)

    # ------------------------------------------------------------------------------------------------- kinds
    async def async_step_kinds(self, user_input: dict[str, Any] | None = None) -> SubentryFlowResult:
        telegram = self._data.get(CONF_CHANNEL_KIND) == CHANNEL_TELEGRAM_BOT
        options = [kind for kind in KINDS if telegram or kind not in TELEGRAM_ONLY_KINDS]
        if user_input is not None:
            chosen = set(user_input[CONF_KINDS])
            data = {**self._data, CONF_KINDS: [kind for kind in options if kind in chosen]}
            if self.source == SOURCE_RECONFIGURE:
                return self.async_update_and_abort(
                    self._get_entry(),
                    self._get_reconfigure_subentry(),
                    title=self._title,
                    unique_id=self._unique_id,
                    data=data,
                )
            return self.async_create_entry(title=self._title, data=data, unique_id=self._unique_id)
        current = self._data.get(CONF_KINDS)
        selected = [kind for kind in options if kind in (default_kinds() if current is None else current)]
        schema = probatio.Schema(
            {
                probatio.Required(CONF_KINDS, default=selected): SelectSelector(
                    SelectSelectorConfig(
                        options=options,
                        multiple=True,
                        mode=SelectSelectorMode.LIST,
                        translation_key="channel_kinds",
                    )
                )
            }
        )
        return self.async_show_form(step_id="kinds", data_schema=schema)

    # ----------------------------------------------------------------------------------------------- helpers
    def _bots(self) -> list[ConfigEntry]:
        return self.hass.config_entries.async_entries(BOT_DOMAIN)

    def _used_by_other_entry(self, unique_id: str) -> bool:
        """The chat already belongs to a channel of another Jutsu TV entry (both would answer every message)."""
        own_entry = self._get_entry().entry_id
        return any(
            sub.unique_id == unique_id
            for entry in self.hass.config_entries.async_entries(DOMAIN)
            if entry.entry_id != own_entry
            for sub in entry.subentries.values()
        )

    def _in_use(self, unique_id: str) -> bool:
        own = self.context.get("subentry_id") if self.source == SOURCE_RECONFIGURE else None
        return any(
            sub.unique_id == unique_id and sub.subentry_id != own
            for sub in self._get_entry().subentries.values()
        )


__all__ = ["SUBENTRY_TYPE", "ChannelSubentryFlow"]
