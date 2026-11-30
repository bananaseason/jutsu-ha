"""Fixtures of the Home Assistant tests (``hass``, ``MockConfigEntry``) for the jutsu_tv integration."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load ``custom_components/jutsu_tv`` from the repo in every HA test."""
