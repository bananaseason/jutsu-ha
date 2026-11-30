"""The ``jutsu_tv.*`` services: everything the panel, automations, scripts and voice assistants can ask of the integration.

Every service takes an optional ``config_entry_id`` (the jut.su account); left out, it is the only loaded entry.
Services that start work (``command``, ``play``, ``continue``, ...) are registered with ``SupportsResponse.OPTIONAL``:

* called **without** ``return_response`` they hand the work to a background task of the config entry and return at
  once (what a panel or the phone app needs: a start that waits for a TV must not hold the call open; what became of
  it shows on the now-playing sensor);
* called **with** ``return_response`` they wait for the work and answer with its reply (``{"ok": ..., "reply": ...}``).

A few services always wait (``follow``, ``set_quality``, ``rematch_artwork``, ``get_anime``, ``resolve``): they are
short, and their answer is the point. A request the caller got wrong (no such TV, a quality that does not exist, two
ways to name the episode) raises ``ServiceValidationError`` with a translated message; a start that is refused for
another reason (the site is down, nothing found) is a reply with ``ok: false``.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Awaitable, Callable, Coroutine, Mapping
from typing import TYPE_CHECKING, Any

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, ServiceCall, SupportsResponse, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN, QUALITIES
from .core.models import Reply
from .core.service import SETTING_QUALITY
from .i18n import t

if TYPE_CHECKING:
    from .core.service import Service

_LOGGER = logging.getLogger(__name__)

ATTR_CONFIG_ENTRY_ID = "config_entry_id"

SERVICE_COMMAND = "command"
SERVICE_PLAY = "play"
SERVICE_CONTINUE = "continue"
SERVICE_SWITCH_TARGET = "switch_target"
SERVICE_SET_QUALITY = "set_quality"
SERVICE_FOLLOW = "follow"
SERVICE_UNFOLLOW = "unfollow"
SERVICE_RECOMMEND = "recommend"
SERVICE_SEARCH = "search"
SERVICE_SELECT_ANIME = "select_anime"
SERVICE_BROWSE_CATALOG = "browse_catalog"
SERVICE_GET_ANIME = "get_anime"
SERVICE_SYNC_LIBRARY = "sync_library"
SERVICE_REMATCH_ARTWORK = "rematch_artwork"
SERVICE_RESOLVE = "resolve"

COMMAND_SOURCES = ("voice", "dashboard", "telegram")
RECOMMEND_LIMIT_MAX = 20
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")
_UNSET_WORDS = frozenset({"", "none", "null"})  # what a template renders for a field that has no value

_ENTRY = {vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string}
_TARGET = vol.Any(None, cv.string)

SCHEMAS: dict[str, vol.Schema] = {
    SERVICE_COMMAND: vol.Schema(
        {
            **_ENTRY,
            vol.Required("text"): cv.string,
            vol.Optional("source", default="voice"): vol.In(COMMAND_SOURCES),
            vol.Optional("chat_id"): vol.Any(None, cv.string),
        }
    ),
    SERVICE_PLAY: vol.Schema(
        {
            **_ENTRY,
            vol.Optional("anime"): vol.Any(None, cv.string),
            vol.Optional("episode_id"): vol.Any(None, vol.Coerce(int)),
            vol.Optional("episode_path"): vol.Any(None, cv.string),
            vol.Optional("season"): vol.Any(None, cv.positive_int),
            vol.Optional("episode"): vol.Any(None, cv.positive_int),
            vol.Optional("quality"): vol.Any(None, vol.Coerce(int)),
            vol.Optional("target"): _TARGET,
            vol.Optional("from_start", default=False): cv.boolean,
        }
    ),
    SERVICE_CONTINUE: vol.Schema({**_ENTRY, vol.Optional("target"): _TARGET}),
    SERVICE_SWITCH_TARGET: vol.Schema({**_ENTRY, vol.Required("target"): cv.string}),
    SERVICE_SET_QUALITY: vol.Schema(
        {**_ENTRY, vol.Required("quality"): vol.Coerce(int), vol.Optional("anime"): vol.Any(None, cv.string)}
    ),
    SERVICE_FOLLOW: vol.Schema({**_ENTRY, vol.Required("anime"): cv.string}),
    SERVICE_UNFOLLOW: vol.Schema({**_ENTRY, vol.Required("anime"): cv.string}),
    SERVICE_RECOMMEND: vol.Schema(
        {
            **_ENTRY,
            vol.Optional("text", default=""): cv.string,
            vol.Optional("limit"): vol.Any(None, vol.Coerce(int)),
        }
    ),
    SERVICE_SEARCH: vol.Schema({**_ENTRY, vol.Required("query"): cv.string}),
    SERVICE_SELECT_ANIME: vol.Schema(
        {
            **_ENTRY,
            vol.Required("slug"): cv.string,
            vol.Optional("episode_path"): vol.Any(None, cv.string),
        }
    ),
    SERVICE_BROWSE_CATALOG: vol.Schema({**_ENTRY, vol.Optional("query", default=""): cv.string}),
    SERVICE_GET_ANIME: vol.Schema(
        {**_ENTRY, vol.Required("slug"): cv.string, vol.Optional("season"): vol.Any(None, cv.string)}
    ),
    SERVICE_SYNC_LIBRARY: vol.Schema({**_ENTRY, vol.Optional("anime"): vol.Any(None, cv.string)}),
    SERVICE_REMATCH_ARTWORK: vol.Schema({**_ENTRY, vol.Required("slug"): cv.string}),
    SERVICE_RESOLVE: vol.Schema(
        {**_ENTRY, vol.Required("query"): cv.string, vol.Optional("use_cache", default=True): cv.boolean}
    ),
}


# --- helpers ----------------------------------------------------------------------------------------------------


def _invalid(key: str, **placeholders: str) -> ServiceValidationError:
    return ServiceValidationError(
        translation_domain=DOMAIN, translation_key=key, translation_placeholders=placeholders or None
    )


def _entry_for(hass: HomeAssistant, call: ServiceCall) -> ConfigEntry:
    """The config entry a call is for: the one it names, else the only loaded one."""
    entry_id = call.data.get(ATTR_CONFIG_ENTRY_ID)
    if entry_id:
        entry = hass.config_entries.async_get_entry(entry_id)
        if entry is None or entry.domain != DOMAIN:
            raise _invalid("entry_not_found", entry_id=entry_id)
        if entry.state is not ConfigEntryState.LOADED:
            raise _invalid("entry_not_loaded", entry=entry.title)
        return entry
    loaded = hass.config_entries.async_loaded_entries(DOMAIN)
    if not loaded:
        raise _invalid("no_entry")
    if len(loaded) > 1:
        raise _invalid("several_entries")
    return loaded[0]


def _text(value: Any) -> str | None:
    """A text field: stripped, ``None`` when empty."""
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _tv_names(service: Service) -> dict[str, str]:
    """TV key -> display name of every TV the account can play on."""
    names = {spec.key: spec.name for spec in service.target_specs}
    return {key: names.get(key) or key for key in service.targets}


def resolve_target(service: Service, text: str) -> str:
    """The key of the TV a caller named, by its name as the integration shows it or by its key (case-insensitive).

    The single place where a ``target`` field is understood; raises a translated error that lists the names."""
    names = _tv_names(service)
    wanted = text.strip().casefold()
    for key in names:
        if key.casefold() == wanted:
            return key
    for key, name in names.items():
        if name.strip().casefold() == wanted:
            return key
    raise _invalid("unknown_target", target=text.strip(), known=", ".join(names.values()) or "-")


def _optional_target(service: Service, value: Any) -> str | None:
    """The key of the TV the caller named (``None`` = the TV in use)."""
    text = _text(value)
    if text is None or text.lower() in _UNSET_WORDS:
        return None
    return resolve_target(service, text)


def _check_quality(value: int) -> int:
    if value not in QUALITIES:
        raise _invalid("invalid_quality", quality=str(value), known=", ".join(str(q) for q in QUALITIES))
    return value


def reply_dict(reply: Reply, **extra: Any) -> dict[str, Any]:
    """The answer of a service that ends in a :class:`Reply`: ``{"ok", "reply", ...the reply's data}``."""
    data = {k: v for k, v in reply.data.items() if k != "not_found"}  # the runtime's own marker (not_ours)
    return {"ok": reply.ok, "reply": reply.text, **data, **extra}


def _command_dict(reply: Reply) -> dict[str, Any]:
    body: dict[str, Any] = {"ok": reply.ok, "reply": reply.text, "handled": reply.handled}
    if reply.keyboard:
        body["keyboard"] = reply.keyboard  # rows of [text, callback_data]
    if reply.data.get("sent_to_telegram"):
        body["sent_to_telegram"] = True  # the answer of a voice command was put into Telegram by the runtime
    return body


async def _logged(call: ServiceCall, work: Coroutine[Any, Any, Any]) -> None:
    """A background run: nobody awaits it, so a failure is logged instead of lost."""
    try:
        await work
    except Exception:
        _LOGGER.exception("jutsu_tv.%s failed", call.service)


async def _dispatch(
    hass: HomeAssistant,
    entry: ConfigEntry,
    call: ServiceCall,
    work: Callable[[], Awaitable[Any]],
    *,
    wait: bool = False,
) -> Any:
    """Run ``work``: awaited (and its result returned) when the caller asked for a response or the service always
    waits; else started as a background task of the entry and the call returns at once."""
    if wait or call.return_response:
        return await work()
    entry.async_create_background_task(hass, _logged(call, work()), f"{DOMAIN}.{call.service}")
    return None


# --- handlers ---------------------------------------------------------------------------------------------------
# Each handler validates first (raising ServiceValidationError), then hands a zero-argument coroutine factory to
# `_dispatch`; the coroutine is created only when it will run.


def _service_of(entry: ConfigEntry) -> Service:
    return entry.runtime_data.service


async def _handle_command(hass: HomeAssistant, entry: ConfigEntry, call: ServiceCall) -> Any:
    svc = _service_of(entry)
    text = _text(call.data["text"])
    if text is None:
        raise _invalid("text_required")
    chat_id = _text(call.data.get("chat_id")) or ""

    async def work() -> dict[str, Any]:
        return _command_dict(await svc.command(text, chat_id, call.data["source"]))

    return await _dispatch(hass, entry, call, work)


async def _handle_play(hass: HomeAssistant, entry: ConfigEntry, call: ServiceCall) -> Any:
    svc = _service_of(entry)
    data = call.data
    anime, path, episode_id = (
        _text(data.get("anime")),
        _text(data.get("episode_path")),
        data.get("episode_id"),
    )
    if sum(value is not None for value in (anime, path, episode_id)) != 1:
        raise _invalid("play_one_of")
    season, episode = data.get("season"), data.get("episode")
    if (season is not None or episode is not None) and anime is None:
        raise _invalid("play_numbers_need_anime")
    from_start = bool(data.get("from_start"))
    if from_start and episode_id is None:
        raise _invalid("play_from_start_needs_episode_id")
    quality = None if data.get("quality") is None else _check_quality(data["quality"])
    target = _optional_target(svc, data.get("target"))

    async def work() -> dict[str, Any]:
        # `start_request`: a start refused before the tracker began is also told on the now-playing sensor
        if episode_id is not None:
            start = svc.play_episode(episode_id, target=target, quality=quality, from_start=from_start)
        elif path is not None:
            start = svc.play_episode_path(path, target=target, quality=quality)
        else:
            start = svc.play(anime, season, episode, quality, target)
        return reply_dict(await svc.start_request(start))

    return await _dispatch(hass, entry, call, work)


async def _handle_continue(hass: HomeAssistant, entry: ConfigEntry, call: ServiceCall) -> Any:
    svc = _service_of(entry)
    target = _optional_target(svc, call.data.get("target"))

    async def work() -> dict[str, Any]:
        return reply_dict(await svc.start_request(svc.continue_(target=target)))

    return await _dispatch(hass, entry, call, work)


async def _handle_switch_target(hass: HomeAssistant, entry: ConfigEntry, call: ServiceCall) -> Any:
    svc = _service_of(entry)
    target = resolve_target(svc, call.data["target"])

    async def work() -> dict[str, Any]:
        return reply_dict(await svc.switch_target(target))

    return await _dispatch(hass, entry, call, work)


async def _handle_set_quality(hass: HomeAssistant, entry: ConfigEntry, call: ServiceCall) -> Any:
    svc = _service_of(entry)
    quality = _check_quality(call.data["quality"])
    anime = _text(call.data.get("anime"))

    async def work() -> dict[str, Any]:
        if anime is None:  # the anime played last
            return reply_dict(await svc.set_settings(quality=quality))
        found = await svc._resolve_local(anime)  # the runtime's own title lookup: no network
        slug = found.slug if found is not None else anime if SLUG_RE.fullmatch(anime) else None
        if slug is None:
            return {"ok": False, "reply": t("error.not_found", query=anime)}
        await svc.repo.set_setting(SETTING_QUALITY + slug, quality)
        stored = await svc.repo.get_anime(slug, with_episodes=False)
        return {
            "ok": True,
            "reply": t("quality.saved", quality=quality, title=stored.title if stored else slug),
        }

    return await _dispatch(hass, entry, call, work, wait=True)


async def _handle_follow(hass: HomeAssistant, entry: ConfigEntry, call: ServiceCall, *, follow: bool) -> Any:
    svc = _service_of(entry)
    anime = _text(call.data["anime"])
    if anime is None:
        raise _invalid("anime_required")

    async def work() -> dict[str, Any]:
        return reply_dict(await (svc.follow(anime) if follow else svc.unfollow(anime)))

    return await _dispatch(hass, entry, call, work, wait=True)


async def _handle_recommend(hass: HomeAssistant, entry: ConfigEntry, call: ServiceCall) -> Any:
    svc = _service_of(entry)
    text = call.data["text"].strip()
    limit = call.data.get("limit")
    if limit is not None and not 1 <= limit <= RECOMMEND_LIMIT_MAX:
        raise _invalid("limit_range", maximum=str(RECOMMEND_LIMIT_MAX))

    async def work() -> dict[str, Any]:
        return await svc.recommend_api(text, limit)

    return await _dispatch(hass, entry, call, work)


async def _handle_search(hass: HomeAssistant, entry: ConfigEntry, call: ServiceCall) -> Any:
    svc = _service_of(entry)
    query = _text(call.data["query"]) or ""  # an empty text clears the search (the panel's ✕)

    async def work() -> dict[str, Any]:
        return {"ok": True, **await svc.library_search(query)}

    return await _dispatch(hass, entry, call, work)


async def _handle_select_anime(hass: HomeAssistant, entry: ConfigEntry, call: ServiceCall) -> Any:
    svc = _service_of(entry)
    slug = call.data["slug"].strip()  # empty = close the details card
    episode_path = _text(call.data.get("episode_path"))

    async def work() -> dict[str, Any]:
        return await svc.select_anime(slug, episode_path)

    return await _dispatch(hass, entry, call, work)


async def _handle_browse_catalog(hass: HomeAssistant, entry: ConfigEntry, call: ServiceCall) -> Any:
    svc = _service_of(entry)
    query = call.data["query"].strip()

    async def work() -> dict[str, Any]:
        result = await svc.catalog_query(query)
        return {"ok": not result.get("error"), **result}

    return await _dispatch(hass, entry, call, work)


async def _handle_get_anime(hass: HomeAssistant, entry: ConfigEntry, call: ServiceCall) -> Any:
    svc = _service_of(entry)
    slug = call.data["slug"].strip()
    if not slug:
        raise _invalid("slug_required")
    view = await svc.library_anime(slug, _text(call.data.get("season")))
    if view is None:
        return {"ok": False, "reply": t("error.not_found", query=slug), "slug": slug}
    return {"ok": True, **view}


async def _handle_sync_library(hass: HomeAssistant, entry: ConfigEntry, call: ServiceCall) -> Any:
    svc = _service_of(entry)
    anime = _text(call.data.get("anime"))

    async def work() -> dict[str, Any]:
        return reply_dict(await (svc.sync_anime(anime) if anime else svc.sync_library()))

    return await _dispatch(hass, entry, call, work)


async def _handle_rematch_artwork(hass: HomeAssistant, entry: ConfigEntry, call: ServiceCall) -> Any:
    svc = _service_of(entry)
    slug = call.data["slug"].strip()
    if not slug:
        raise _invalid("slug_required")

    async def work() -> dict[str, Any]:
        return await svc.rematch_artwork(slug)

    return await _dispatch(hass, entry, call, work, wait=True)


async def _handle_resolve(hass: HomeAssistant, entry: ConfigEntry, call: ServiceCall) -> Any:
    svc = _service_of(entry)
    query = _text(call.data["query"])
    if query is None:
        raise _invalid("query_required")
    return reply_dict(await svc.resolve(query, use_cache=call.data["use_cache"]), query=query)


# --- registration -----------------------------------------------------------------------------------------------

Handler = Callable[[HomeAssistant, ConfigEntry, ServiceCall], Awaitable[Any]]

HANDLERS: dict[str, tuple[Handler, SupportsResponse]] = {
    SERVICE_COMMAND: (_handle_command, SupportsResponse.OPTIONAL),
    SERVICE_PLAY: (_handle_play, SupportsResponse.OPTIONAL),
    SERVICE_CONTINUE: (_handle_continue, SupportsResponse.OPTIONAL),
    SERVICE_SWITCH_TARGET: (_handle_switch_target, SupportsResponse.OPTIONAL),
    SERVICE_SET_QUALITY: (_handle_set_quality, SupportsResponse.OPTIONAL),
    SERVICE_FOLLOW: (lambda h, e, c: _handle_follow(h, e, c, follow=True), SupportsResponse.OPTIONAL),
    SERVICE_UNFOLLOW: (lambda h, e, c: _handle_follow(h, e, c, follow=False), SupportsResponse.OPTIONAL),
    SERVICE_RECOMMEND: (_handle_recommend, SupportsResponse.OPTIONAL),
    SERVICE_SEARCH: (_handle_search, SupportsResponse.OPTIONAL),
    SERVICE_SELECT_ANIME: (_handle_select_anime, SupportsResponse.OPTIONAL),
    SERVICE_BROWSE_CATALOG: (_handle_browse_catalog, SupportsResponse.OPTIONAL),
    SERVICE_GET_ANIME: (_handle_get_anime, SupportsResponse.ONLY),
    SERVICE_SYNC_LIBRARY: (_handle_sync_library, SupportsResponse.OPTIONAL),
    SERVICE_REMATCH_ARTWORK: (_handle_rematch_artwork, SupportsResponse.OPTIONAL),
    SERVICE_RESOLVE: (_handle_resolve, SupportsResponse.ONLY),
}


def _register(hass: HomeAssistant, name: str, handler: Handler, supports: SupportsResponse) -> None:
    async def service_call(call: ServiceCall) -> Mapping[str, Any] | None:
        return await handler(hass, _entry_for(hass, call), call)

    hass.services.async_register(DOMAIN, name, service_call, schema=SCHEMAS[name], supports_response=supports)


@callback
def async_register_services(hass: HomeAssistant) -> None:
    """Register every ``jutsu_tv.*`` service (once, from ``async_setup``; the entry is chosen per call)."""
    for name, (handler, supports) in HANDLERS.items():
        _register(hass, name, handler, supports)
