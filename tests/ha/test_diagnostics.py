"""Diagnostics carry health, hub sizes, the TVs and the session, without secrets."""

from __future__ import annotations

from types import SimpleNamespace

from homeassistant.core import HomeAssistant

from custom_components.jutsu_tv.diagnostics import async_get_config_entry_diagnostics

from .entity_fakes import FakeService, push, setup_entry


async def test_diagnostics_redacts_secrets(hass: HomeAssistant) -> None:
    service = FakeService()
    service.health_payload = {
        "ok": True,
        "version": "0.1.0",
        "last_error": "403 for https://video.example/signed/abc?sig=SECRET",
    }
    service.tracker = SimpleNamespace(
        session=SimpleNamespace(
            state="playing",
            target="living_room",
            player_name="dlna",
            quality=1080,
            position_s=61,
            duration_s=1400,
            fail_reason=None,
            url="https://video.example/signed/abc?sig=SECRET",
            episode=SimpleNamespace(id=7, anime_slug="onepiece"),
        )
    )
    entry, runtime = await setup_entry(hass, ["sensor"], service=service)
    push(runtime, library=("2", {"items": [{"slug": "a"}, {"slug": "b"}]}), now_playing=("playing", {}))

    data = await async_get_config_entry_diagnostics(hass, entry)

    assert data["entry"]["data"] == {"username": "**REDACTED**", "password": "**REDACTED**"}
    assert data["entry"]["title"] == "**REDACTED**"
    assert data["health"]["last_error"] == "403 for <url>"
    assert data["hub"]["keys"] == ["library", "now_playing"]
    assert set(data["hub"]["sizes"]) == {"library", "now_playing"}
    assert data["hub"]["sizes"]["library"] > data["hub"]["sizes"]["now_playing"]
    assert [t["key"] for t in data["targets"]] == ["living_room", "bedroom"]
    assert data["targets"][0]["method"] == "dlna"
    assert data["targets"][0]["dlna_location"] == "http://tv/d.xml"
    assert data["session"]["state"] == "playing"
    assert data["session"]["anime"] == "onepiece"
    assert "SECRET" not in repr(data)
    assert "secret" not in repr(data)


async def test_diagnostics_without_a_session(hass: HomeAssistant) -> None:
    entry, _ = await setup_entry(hass, ["sensor"])
    data = await async_get_config_entry_diagnostics(hass, entry)
    assert data["session"] is None
    assert data["hub"]["keys"] == []
