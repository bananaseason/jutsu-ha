"""The integration loads as a custom integration with a valid manifest."""

from __future__ import annotations

import json
from pathlib import Path

from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration

from custom_components.jutsu_tv.const import DOMAIN, VERSION

MANIFEST = Path(__file__).resolve().parents[2] / "custom_components" / DOMAIN / "manifest.json"


async def test_integration_loads(hass: HomeAssistant) -> None:
    integration = await async_get_integration(hass, DOMAIN)
    assert integration.domain == DOMAIN
    assert integration.config_flow is True
    assert str(integration.version) == VERSION


def test_manifest_keys_are_sorted_after_domain_and_name() -> None:
    keys = list(json.loads(MANIFEST.read_text("utf-8")))
    assert keys[:2] == ["domain", "name"]
    assert keys[2:] == sorted(keys[2:])
