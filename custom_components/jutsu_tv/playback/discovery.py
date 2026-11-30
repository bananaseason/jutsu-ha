"""DLNA renderer discovery on top of Home Assistant's SSDP listener.

HA keeps a live view of every UPnP device on the network, so a renderer whose address or port moved (some TVs pick
a new description port after every restart) is found again by its UDN without a search of our own.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

from async_upnp_client.aiohttp import AiohttpSessionRequester
from async_upnp_client.client_factory import UpnpFactory
from homeassistant.components import ssdp
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .dlna import DeviceFactory

log = logging.getLogger(__name__)

RENDERER_ST = "urn:schemas-upnp-org:device:MediaRenderer:1"
FRIENDLY_NAME = "friendlyName"
HOST_KEY = "host"  # webostv / samsungtv / braviatv config entries
URL_KEY = "url"  # dlna_dmr config entries (the renderer's description URL)


@dataclass(frozen=True, slots=True)
class RendererInfo:
    udn: str  # "uuid:..." as SSDP reports it
    location: str  # the device description URL
    friendly_name: str


def _bare_udn(udn: str) -> str:
    return udn.removeprefix("uuid:").lower()


def _host_of(url: str | None) -> str:
    return (urlsplit(url or "").hostname or "").lower()


def _entry_identity(hass: HomeAssistant, entity_id: str) -> tuple[str, str]:
    """(host, UDN) the entity's config entry knows about; either may be empty."""
    entity = er.async_get(hass).async_get(entity_id)
    if entity is None or not entity.config_entry_id:
        return "", ""
    entry = hass.config_entries.async_get_entry(entity.config_entry_id)
    if entry is None:
        return "", ""
    host = str(entry.data.get(HOST_KEY) or "").lower() or _host_of(entry.data.get(URL_KEY))
    udn = _bare_udn(entry.unique_id or "") if entry.domain == "dlna_dmr" else ""
    return host, udn


def tv_host(hass: HomeAssistant, entity_id: str) -> str:
    """The address the TV's own integration (``webostv`` …) has for a ``media_player``; empty when it has none."""
    return _entry_identity(hass, entity_id)[0]


def _info(item: Any) -> RendererInfo | None:
    location = item.ssdp_location
    udn = item.ssdp_udn
    if not location or not udn:
        return None
    return RendererInfo(
        udn=str(udn), location=str(location), friendly_name=str(item.upnp.get(FRIENDLY_NAME, ""))
    )


async def async_renderer_for_entity(hass: HomeAssistant, entity_id: str) -> RendererInfo | None:
    """The UPnP media renderer behind a ``media_player`` entity, matched by its config entry's host (or, for
    ``dlna_dmr``, its UDN); None when the entity has no such device or SSDP has not seen it."""
    host, udn = _entry_identity(hass, entity_id)
    if not host and not udn:
        return None
    for item in await ssdp.async_get_discovery_info_by_st(hass, RENDERER_ST):
        info = _info(item)
        if info is None:
            continue
        if (udn and _bare_udn(info.udn) == udn) or (host and _host_of(info.location) == host):
            return info
    return _dlna_dmr_entry_info(hass, entity_id)


def _dlna_dmr_entry_info(hass: HomeAssistant, entity_id: str) -> RendererInfo | None:
    """A renderer added to ``dlna_dmr`` by URL may never announce itself over SSDP: its entry's URL is the location."""
    entity = er.async_get(hass).async_get(entity_id)
    entry = (
        hass.config_entries.async_get_entry(entity.config_entry_id)
        if entity is not None and entity.config_entry_id
        else None
    )
    if entry is None or entry.domain != "dlna_dmr" or not entry.data.get(URL_KEY) or not entry.unique_id:
        return None
    return RendererInfo(
        udn=f"uuid:{_bare_udn(entry.unique_id)}", location=str(entry.data[URL_KEY]), friendly_name=entry.title
    )


async def async_location_for_udn(hass: HomeAssistant, udn: str) -> str | None:
    """The renderer's current description URL, or None when SSDP does not know it right now."""
    if not udn:
        return None
    if not udn.startswith("uuid:"):
        udn = f"uuid:{udn}"
    item = await ssdp.async_get_discovery_info_by_udn_st(hass, udn, RENDERER_ST)
    if item is not None and item.ssdp_location:
        return str(item.ssdp_location)
    for entry in hass.config_entries.async_entries("dlna_dmr"):
        if entry.unique_id and _bare_udn(entry.unique_id) == _bare_udn(udn) and entry.data.get(URL_KEY):
            return str(entry.data[URL_KEY])
    return None


def dlna_device_factory(hass: HomeAssistant) -> DeviceFactory:
    """``async (description_url) -> UpnpDevice`` over Home Assistant's HTTP session (TVs serve plain http)."""
    requester = AiohttpSessionRequester(async_get_clientsession(hass, verify_ssl=False), with_sleep=True)
    factory = UpnpFactory(requester, non_strict=True)

    async def create(description_url: str) -> Any:
        return await factory.async_create_device(description_url)

    return create
