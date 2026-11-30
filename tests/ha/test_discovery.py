"""DLNA renderer discovery over Home Assistant's SSDP listener (the discovery list is faked)."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.service_info.ssdp import SsdpServiceInfo
from pytest_homeassistant.common import MockConfigEntry

from custom_components.jutsu_tv.playback.discovery import (
    RENDERER_ST,
    RendererInfo,
    async_location_for_udn,
    async_renderer_for_entity,
    dlna_device_factory,
)

TV_UDN = "uuid:11111111-2222-3333-4444-555555555555"
OTHER_UDN = "uuid:99999999-8888-7777-6666-000000000000"


def ssdp_info(host: str, port: int, udn: str, name: str) -> SsdpServiceInfo:
    return SsdpServiceInfo(
        ssdp_usn=f"{udn}::{RENDERER_ST}",
        ssdp_st=RENDERER_ST,
        ssdp_location=f"http://{host}:{port}/",
        ssdp_udn=udn,
        upnp={"friendlyName": name},
    )


DISCOVERED = [
    ssdp_info("192.0.2.50", 8060, OTHER_UDN, "Kitchen speaker"),
    ssdp_info("192.0.2.10", 1463, TV_UDN, "Living room TV"),
]


def entity_of(hass: HomeAssistant, domain: str, data: dict[str, Any], unique_id: str | None = None) -> str:
    entry = MockConfigEntry(domain=domain, data=data, unique_id=unique_id)
    entry.add_to_hass(hass)
    entity = er.async_get(hass).async_get_or_create(
        "media_player", domain, f"{domain}-uid", config_entry=entry, suggested_object_id=f"{domain}_tv"
    )
    return entity.entity_id


def fake_ssdp(items: list[SsdpServiceInfo]):
    return patch(
        "homeassistant.components.ssdp.async_get_discovery_info_by_st", AsyncMock(return_value=items)
    )


async def test_webostv_entity_is_matched_by_the_entry_host(hass: HomeAssistant) -> None:
    entity_id = entity_of(hass, "webostv", {"host": "192.0.2.10"})
    with fake_ssdp(DISCOVERED) as listing:
        info = await async_renderer_for_entity(hass, entity_id)
    assert info == RendererInfo(TV_UDN, "http://192.0.2.10:1463/", "Living room TV")
    assert listing.await_args.args[1] == RENDERER_ST


async def test_samsungtv_entity_is_matched_by_the_entry_host(hass: HomeAssistant) -> None:
    entity_id = entity_of(hass, "samsungtv", {"host": "192.0.2.50"})
    with fake_ssdp(DISCOVERED):
        info = await async_renderer_for_entity(hass, entity_id)
    assert info is not None and info.udn == OTHER_UDN


async def test_dlna_dmr_entity_is_matched_by_its_udn_when_the_address_moved(hass: HomeAssistant) -> None:
    entity_id = entity_of(hass, "dlna_dmr", {"url": "http://192.0.2.99:1066/"}, unique_id=TV_UDN)
    with fake_ssdp(DISCOVERED):
        info = await async_renderer_for_entity(hass, entity_id)
    assert info is not None and info.location == "http://192.0.2.10:1463/"


async def test_dlna_dmr_entity_falls_back_to_the_url_host(hass: HomeAssistant) -> None:
    entity_id = entity_of(hass, "dlna_dmr", {"url": "http://192.0.2.50:49152/desc.xml"}, unique_id="other")
    with fake_ssdp(DISCOVERED):
        info = await async_renderer_for_entity(hass, entity_id)
    assert info is not None and info.udn == OTHER_UDN


async def test_no_match_gives_none(hass: HomeAssistant) -> None:
    unseen = entity_of(hass, "webostv", {"host": "192.0.2.77"})
    with fake_ssdp(DISCOVERED):
        assert await async_renderer_for_entity(hass, unseen) is None
        assert await async_renderer_for_entity(hass, "media_player.not_registered") is None
    cast = entity_of(hass, "cast", {})  # an entry without a host or url
    with fake_ssdp(DISCOVERED):
        assert await async_renderer_for_entity(hass, cast) is None


async def test_location_for_udn_follows_the_renderer(hass: HomeAssistant) -> None:
    found = DISCOVERED[1]
    with patch(
        "homeassistant.components.ssdp.async_get_discovery_info_by_udn_st", AsyncMock(return_value=found)
    ) as lookup:
        assert await async_location_for_udn(hass, TV_UDN) == "http://192.0.2.10:1463/"
        assert await async_location_for_udn(hass, TV_UDN.removeprefix("uuid:")) == "http://192.0.2.10:1463/"
    assert lookup.await_args.args[1:] == (TV_UDN, RENDERER_ST)
    with patch(
        "homeassistant.components.ssdp.async_get_discovery_info_by_udn_st", AsyncMock(return_value=None)
    ):
        assert await async_location_for_udn(hass, TV_UDN) is None
    assert await async_location_for_udn(hass, "") is None


async def test_device_factory_describes_over_the_hass_session(hass: HomeAssistant) -> None:
    sentinel = object()
    with patch(
        "custom_components.jutsu_tv.playback.discovery.UpnpFactory.async_create_device",
        AsyncMock(return_value=sentinel),
    ) as create:
        factory = dlna_device_factory(hass)
        assert await factory("http://192.0.2.10:1463/") is sentinel
    create.assert_awaited_once_with("http://192.0.2.10:1463/")


async def test_a_dlna_dmr_renderer_added_by_url_works_without_ssdp(hass: HomeAssistant) -> None:
    """A renderer added to dlna_dmr by URL may never announce itself: the entry's URL is its location."""
    udn = "uuid:4a7e2c10-0000-4000-8000-000000000001"
    entity_id = entity_of(hass, "dlna_dmr", {"url": "http://192.0.2.70:58123/"}, unique_id=udn)
    with fake_ssdp([]):
        info = await async_renderer_for_entity(hass, entity_id)
    assert info is not None and info.location == "http://192.0.2.70:58123/" and info.udn == udn
    with patch(
        "homeassistant.components.ssdp.async_get_discovery_info_by_udn_st", AsyncMock(return_value=None)
    ):
        assert await async_location_for_udn(hass, udn) == "http://192.0.2.70:58123/"
