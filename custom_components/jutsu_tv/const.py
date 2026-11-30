"""Constants shared by the integration and its runtime."""

from __future__ import annotations

from typing import Final

DOMAIN: Final = "jutsu_tv"
NAME: Final = "Jutsu TV"
VERSION: Final = "0.2.1"

PLATFORMS: Final = ("binary_sensor", "button", "media_player", "select", "sensor", "switch")

SUBENTRY_TARGET: Final = "target"
SUBENTRY_CHANNEL: Final = "channel"

EVENT_UNHANDLED_TEXT: Final = "jutsu_tv_unhandled_text"

# --- config entry data ----------------------------------------------------------------------------------------------
CONF_USERNAME: Final = "username"
CONF_PASSWORD: Final = "password"

# --- options (sections in the options flow) -------------------------------------------------------------------------
CONF_LOCALE: Final = "locale"
CONF_DEFAULT_QUALITY: Final = "default_quality"
CONF_SHOW_PANEL: Final = "show_panel"
CONF_PANEL_URL_PATH: Final = "panel_url_path"
CONF_PANEL_TITLE: Final = "panel_title"
CONF_AUTOPLAY_COUNTDOWN: Final = "autoplay_countdown_s"
CONF_STREAM_BASE_URL: Final = "stream_base_url"
CONF_QUIET_START: Final = "quiet_start"
CONF_QUIET_END: Final = "quiet_end"
CONF_CHECK_INTERVAL: Final = "check_interval_min"
CONF_SYNC_TIME: Final = "sync_time"
CONF_CONVERSATION_AGENT: Final = "conversation_agent"
CONF_RECOMMENDATIONS: Final = "recommendations"
CONF_DEFAULT_QUERY: Final = "default_query"

DEFAULT_PANEL_URL_PATH: Final = "jutsu-tv"
DEFAULT_PANEL_TITLES: Final = {"ru": "Аниме", "en": "Anime"}  # the sidebar title per language
DEFAULT_QUALITY: Final = 1080
QUALITIES: Final = (1080, 720, 480, 360)
LOCALES: Final = ("ru", "en")

# --- target subentry ------------------------------------------------------------------------------------------------
CONF_KEY: Final = "key"
CONF_NAME: Final = "name"
CONF_IN_PHRASE: Final = "in_phrase"
CONF_WORDS: Final = "words"
CONF_MEDIA_PLAYER: Final = "media_player"
CONF_METHOD: Final = "method"
CONF_DLNA_UDN: Final = "dlna_udn"
CONF_DLNA_LOCATION: Final = "dlna_location"
CONF_POWER_ENTITY: Final = "power_entity"
CONF_TURN_ON: Final = "turn_on"
CONF_BEFORE_START_SCRIPT: Final = "before_start_script"
CONF_LG_LEAVE_BROWSER: Final = "lg_leave_browser"
CONF_LG_HOME_APP: Final = "lg_home_app"
CONF_LG_APP: Final = "lg_app"
CONF_DEFAULT: Final = "default"

METHOD_AUTO: Final = "auto"
METHOD_DLNA: Final = "dlna"
METHOD_CAST: Final = "cast"
METHOD_WEBOS_BROWSER: Final = "webos_browser"
METHOD_PLAY_MEDIA: Final = "play_media"
METHODS: Final = (METHOD_AUTO, METHOD_DLNA, METHOD_CAST, METHOD_WEBOS_BROWSER, METHOD_PLAY_MEDIA)

# --- channel subentry -----------------------------------------------------------------------------------------------
CONF_CHANNEL_KIND: Final = "kind"
CONF_BOT_ENTRY_ID: Final = "bot_entry_id"
CONF_CHAT_ID: Final = "chat_id"
CONF_COMMANDS: Final = "commands"
CONF_ENTITY_ID: Final = "entity_id"
CONF_SERVICE: Final = "service"
CONF_KINDS: Final = "kinds"

CHANNEL_TELEGRAM_BOT: Final = "telegram_bot"
CHANNEL_NOTIFY_ENTITY: Final = "notify_entity"
CHANNEL_NOTIFY_SERVICE: Final = "notify_service"
CHANNEL_KINDS: Final = (CHANNEL_TELEGRAM_BOT, CHANNEL_NOTIFY_ENTITY, CHANNEL_NOTIFY_SERVICE)

# Notification kinds a channel can subscribe to (``Notifier.send(..., kind=...)``); value = on by default.
KINDS: Final[dict[str, bool]] = {
    "new_episode": True,
    "digest": True,
    "login": True,
    "next_up": True,
    "series_end": True,
    "autoplay_failed": True,
    "voice_replies": True,
    "playback_started": False,
    "playback_failed": False,
}


def signal(entry_id: str, key: str) -> str:
    """Dispatcher signal of one hub key of one config entry."""
    return f"{DOMAIN}_{entry_id}_{key}"
