"""HTTP views: the stream proxy and the image proxies, served by Home Assistant's own web server.

The TV (a DLNA renderer or a Chromecast) cannot send Home Assistant credentials, so the views are public; what
protects them is the unguessable token of a stream and the fact that posters are public artwork of anime the
account already stores (a poster slug is validated and never makes the integration fetch the site). Every request is
handed to the :class:`~.playback.proxy.StreamProxy` of the config entry named in the URL; an entry that is missing,
not loaded or without a running proxy answers 404.
"""

from __future__ import annotations

from typing import Any

from aiohttp import web
from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .playback.proxy import ARTWORK_PREFIX, POSTER_PREFIX, STREAM_PREFIX, is_slug

BASE_PATH = "/api/jutsu_tv/{entry_id}"
_REGISTERED = "jutsu_tv_views_registered"


def _proxy_of(hass: HomeAssistant, entry_id: str) -> Any:
    entry = hass.config_entries.async_get_entry(entry_id)
    if entry is None or entry.domain != DOMAIN or entry.state is not ConfigEntryState.LOADED:
        raise web.HTTPNotFound(text="unknown entry")
    runtime = getattr(entry, "runtime_data", None)
    proxy = getattr(runtime, "proxy", None)
    if proxy is None:
        raise web.HTTPNotFound(text="entry not running")
    return proxy


def _checked_slug(slug: str) -> str:
    """Public image routes take only well-formed slugs: the URL is decoded, so anything else is not a slug at all."""
    if not is_slug(slug):
        raise web.HTTPNotFound(text="unknown poster")
    return slug


class JutsuStreamView(HomeAssistantView):
    """``GET``/``HEAD`` of a registered stream; ``Range`` requests are passed through."""

    url = BASE_PATH + STREAM_PREFIX + "{token}"
    name = "api:jutsu_tv:stream"
    requires_auth = False

    async def get(self, request: web.Request, entry_id: str, token: str) -> web.StreamResponse:
        return await _proxy_of(request.app[KEY_HASS], entry_id).handle_stream(request)

    # HA registers only the methods a view defines, and a GET route does not answer HEAD by itself
    head = get


class JutsuPosterView(HomeAssistantView):
    """The portrait cover of an anime."""

    url = BASE_PATH + POSTER_PREFIX + "{slug}"
    name = "api:jutsu_tv:poster"
    requires_auth = False

    async def get(self, request: web.Request, entry_id: str, slug: str) -> web.StreamResponse:
        _checked_slug(slug)
        return await _proxy_of(request.app[KEY_HASS], entry_id).handle_poster(request)


class JutsuArtworkView(HomeAssistantView):
    """The wide banner (``?kind=banner``, the default) or the cover (``?kind=cover``) of an anime."""

    url = BASE_PATH + ARTWORK_PREFIX + "{slug}"
    name = "api:jutsu_tv:artwork"
    requires_auth = False

    async def get(self, request: web.Request, entry_id: str, slug: str) -> web.StreamResponse:
        _checked_slug(slug)
        return await _proxy_of(request.app[KEY_HASS], entry_id).handle_artwork(request)


def async_register_views(hass: HomeAssistant) -> None:
    """Register the views once per Home Assistant run (calling it again is harmless)."""
    if hass.data.get(_REGISTERED):
        return
    hass.data[_REGISTERED] = True
    for view in (JutsuStreamView, JutsuPosterView, JutsuArtworkView):
        hass.http.register_view(view())
