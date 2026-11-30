"""``media_player.jutsu_tv``: what plays now (or is next), its controls, the TV choice and the media browser."""

from __future__ import annotations

import logging
from collections.abc import Awaitable
from datetime import datetime
from typing import Any
from urllib.parse import unquote

from homeassistant.components.media_player import (
    BrowseError,
    BrowseMedia,
    MediaClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
    MediaType,
    SearchMedia,
    SearchMediaQuery,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .core.models import Reply
from .entity import JutsuEntity, check_reply
from .hub import SETTINGS_KEY

_LOGGER = logging.getLogger(__name__)

URI_SCHEME = "jutsu_tv://"
#: the player payload's ``supported_features`` bit that says the running player can jump to a position
PAYLOAD_SEEK = 2

FOLDER_QUEUE = "queue"
FOLDER_LIBRARY = "library"
FOLDER_RECOMMENDATIONS = "recommendations"
FOLDERS: dict[str, dict[str, str]] = {
    FOLDER_QUEUE: {"en": "Queue", "ru": "На очереди"},
    FOLDER_LIBRARY: {"en": "Library", "ru": "Библиотека"},
    FOLDER_RECOMMENDATIONS: {"en": "Recommendations", "ru": "Рекомендации"},
}
ROOT_TITLE = "Jutsu TV"

_TRANSPORT = (
    MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
)
_SUPPORTED = (
    MediaPlayerEntityFeature.PLAY
    | MediaPlayerEntityFeature.PAUSE
    | MediaPlayerEntityFeature.STOP
    | MediaPlayerEntityFeature.NEXT_TRACK
    | MediaPlayerEntityFeature.PREVIOUS_TRACK
    | MediaPlayerEntityFeature.SELECT_SOURCE
    | MediaPlayerEntityFeature.PLAY_MEDIA
    | MediaPlayerEntityFeature.BROWSE_MEDIA
    | MediaPlayerEntityFeature.SEARCH_MEDIA
)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    async_add_entities([JutsuMediaPlayer(entry)])


def _https(url: Any) -> str | None:
    return url if isinstance(url, str) and url.startswith("https://") else None


class JutsuMediaPlayer(JutsuEntity, MediaPlayerEntity):
    """The episode on the TV, or the one "Continue" would start."""

    _attr_name = None
    _attr_media_content_type = MediaType.TVSHOW
    hub_keys = ("now_playing", "player", "continue_watching", SETTINGS_KEY)

    def __init__(self, entry: ConfigEntry) -> None:
        super().__init__(entry, "media_player")

    # --- payloads ---------------------------------------------------------------------------------------------

    def _attrs(self, key: str) -> dict[str, Any]:
        item = self.hub.get(key)
        return item[1] if item else {}

    @property
    def _player(self) -> dict[str, Any]:
        return self._attrs("player")

    @property
    def state(self) -> MediaPlayerState:
        item = self.hub.get("now_playing")
        if item is None:
            return MediaPlayerState.OFF
        if item[0] == "playing":
            return MediaPlayerState.PLAYING
        if item[0] == "paused":
            return MediaPlayerState.PAUSED
        if item[1].get("slug") or item[1].get("anime") or self._player.get("media_title"):
            return MediaPlayerState.IDLE  # something to continue
        return MediaPlayerState.OFF

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        features = _SUPPORTED
        if self._player.get("via") == "app":  # the TV's Jutsu app plays it: watched from here, not driven
            return features & ~(_TRANSPORT | MediaPlayerEntityFeature.SEEK)
        if int(self._player.get("supported_features") or 0) & PAYLOAD_SEEK:
            features |= MediaPlayerEntityFeature.SEEK
        return features

    @property
    def media_title(self) -> str | None:
        return self._player.get("media_title") or None

    @property
    def media_series_title(self) -> str | None:
        return self._player.get("media_series_title") or None

    @property
    def media_season(self) -> str | None:
        return self._player.get("media_season") or None

    @property
    def media_episode(self) -> str | None:
        return self._player.get("media_episode") or None

    @property
    def media_content_id(self) -> str | None:
        slug = self._player.get("slug")
        return f"{URI_SCHEME}anime/{slug}" if slug else None

    @property
    def media_duration(self) -> int | None:
        value = self._player.get("media_duration")
        return int(value) if value else None

    @property
    def media_position(self) -> int | None:
        if self.media_duration is None:
            return None
        return int(self._player.get("media_position") or 0)

    @property
    def media_position_updated_at(self) -> datetime | None:
        value = self._player.get("media_position_updated_at")
        return dt_util.parse_datetime(value) if isinstance(value, str) else None

    @property
    def media_image_url(self) -> str | None:
        player, now = self._player, self._attrs("now_playing")
        for source in (player, now):
            url = (
                source.get("banner_https")
                or source.get("poster_https")
                or source.get("entity_picture")
                or source.get("poster")
            )
            if url:
                return url
        return None

    @property
    def media_image_remotely_accessible(self) -> bool:
        return _https(self.media_image_url) is not None

    @property
    def source_list(self) -> list[str]:
        return list(self.target_names.values())

    @property
    def source(self) -> str | None:
        names = self.target_names
        playing = self.hub.get("now_playing")
        key = self._player.get("target") if playing and playing[0] in ("playing", "paused") else None
        return names.get(str(key or self.hub.settings.get("target")))

    # --- commands ---------------------------------------------------------------------------------------------

    def _start_in_background(self, name: str, request: Awaitable[Reply]) -> None:
        """Run a start (it can take as long as waking the TV and opening the stream) as a background task of the
        entry and return at once: a service call that waits would be reported as failed when the client drops its
        connection meanwhile. The outcome shows on the ``start`` attribute of the now-playing sensor."""
        service = self.service

        async def run() -> None:
            try:
                await service.start_request(request)
            except Exception:
                _LOGGER.exception("media_player.%s failed", name)

        self._entry.async_create_background_task(self.hass, run(), f"{DOMAIN}.media_player.{name}")

    async def async_media_play(self) -> None:
        if self.state is MediaPlayerState.PLAYING:
            return  # already playing: re-starting would reopen the episode at the last saved position
        if self.state is MediaPlayerState.PAUSED:
            check_reply(await self.service.resume())
        else:
            self._start_in_background("play", self.service.continue_())

    async def async_media_pause(self) -> None:
        check_reply(await self.service.pause())

    async def async_media_stop(self) -> None:
        check_reply(await self.service.stop())

    async def async_media_next_track(self) -> None:
        self._start_in_background("next_track", self.service.next())

    async def async_media_previous_track(self) -> None:
        self._start_in_background("previous_track", self.service.prev())

    async def async_media_seek(self, position: float) -> None:
        check_reply(await self.service.seek(int(position)))

    async def async_select_source(self, source: str) -> None:
        key = next((k for k, name in self.target_names.items() if name == source), None)
        if key is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="unknown_tv",
                translation_placeholders={"tv": source, "known": ", ".join(self.source_list)},
            )
        if self.state in (MediaPlayerState.PLAYING, MediaPlayerState.PAUSED):
            self._start_in_background("select_source", self.service.switch_target(key))
        else:
            check_reply(await self.service.set_settings(target=key))

    async def async_play_media(self, media_type: MediaType | str, media_id: str, **kwargs: Any) -> None:
        """``jutsu_tv://episode/<id>``, ``jutsu_tv://path/<episode path>``, ``jutsu_tv://anime/<slug>`` or a title."""
        service = self.service
        media_id = unquote(media_id) if media_id.startswith(URI_SCHEME) else media_id
        if media_id.startswith(URI_SCHEME):
            kind, _, value = media_id.removeprefix(URI_SCHEME).partition("/")
            if kind == "episode" and value.isdigit():
                request = service.play_episode(int(value))
            elif kind == "path" and value:
                request = service.play_episode_path(value)
            elif kind == "anime" and value:
                request = service.play(value)
            else:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="cannot_play",
                    translation_placeholders={"media_id": media_id},
                )
        elif media_id.strip():
            request = service.play(media_id.strip())
        else:
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="nothing_to_play")
        self._start_in_background("play_media", request)

    # --- browsing ---------------------------------------------------------------------------------------------

    def _lang(self) -> str:
        return "ru" if str(self.hass.config.language).startswith("ru") else "en"

    def _folder_items(self, folder: str) -> list[dict[str, Any]]:
        library = self._attrs("library")
        if folder == FOLDER_QUEUE:
            return list(library.get("queue") or [])
        if folder == FOLDER_LIBRARY:
            return list(library.get("items") or [])
        items = library.get("recommendations") or self._attrs("recommendations").get("items") or []
        return list(items)

    @staticmethod
    def _item(item: dict[str, Any]) -> BrowseMedia | None:
        slug, path = item.get("slug"), item.get("episode_path")
        if path:
            content_id = f"{URI_SCHEME}path/{path}"
        elif slug:
            content_id = f"{URI_SCHEME}anime/{slug}"
        else:
            return None
        title = str(item.get("title") or slug or path)
        label = item.get("episode_label")
        return BrowseMedia(
            media_class=MediaClass.TV_SHOW,
            media_content_id=content_id,
            media_content_type=MediaType.TVSHOW,
            title=f"{title} · {label}" if label and path else title,
            can_play=True,
            can_expand=False,
            thumbnail=item.get("poster_https") or item.get("poster"),
        )

    def _folder(self, folder: str, *, expand: bool) -> BrowseMedia:
        children = None
        if expand:
            children = [m for m in map(self._item, self._folder_items(folder)) if m is not None]
        return BrowseMedia(
            media_class=MediaClass.DIRECTORY,
            media_content_id=f"{URI_SCHEME}{folder}",
            media_content_type=MediaType.TVSHOW,
            title=FOLDERS[folder][self._lang()],
            can_play=False,
            can_expand=True,
            children=children,
        )

    async def async_browse_media(
        self, media_content_type: MediaType | str | None = None, media_content_id: str | None = None
    ) -> BrowseMedia:
        folder = (media_content_id or "").removeprefix(URI_SCHEME).strip("/")
        if folder in ("", "root"):
            return BrowseMedia(
                media_class=MediaClass.DIRECTORY,
                media_content_id=f"{URI_SCHEME}root",
                media_content_type=MediaType.TVSHOW,
                title=ROOT_TITLE,
                can_play=False,
                can_expand=True,
                children=[self._folder(name, expand=False) for name in FOLDERS],
            )
        if folder not in FOLDERS:
            raise BrowseError(f"Unknown media folder {media_content_id!r}")
        return self._folder(folder, expand=True)

    async def async_search_media(self, query: SearchMediaQuery) -> SearchMedia:
        found = await self.service.library_search(query.search_query)
        items = [m for m in map(self._item, found.get("items") or []) if m is not None]
        return SearchMedia(result=items)
