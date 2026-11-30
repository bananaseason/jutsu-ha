"""A fake jut.su site for the integration tests: the client factory is replaced, so nothing touches the network."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.loader import async_get_integration
from homeassistant.setup import async_setup_component
from pytest_homeassistant.common import mock_component

from custom_components.jutsu_tv import runtime
from custom_components.jutsu_tv.const import DOMAIN
from custom_components.jutsu_tv.jutsu.client import JutsuClient
from tests.unit.conftest import FakeTransport
from tests.unit.test_auth import dle_site


async def no_sleep(_seconds: float) -> None:
    return None


@pytest.fixture
def site() -> FakeTransport:
    """A DataLife Engine front page: anonymous until the form is posted with the test login and password."""
    fake = FakeTransport()
    dle_site(fake)
    return fake


@pytest.fixture(autouse=True)
def fake_jutsu(monkeypatch: pytest.MonkeyPatch, site: FakeTransport) -> Iterator[None]:
    """Every jut.su client of the integration talks to the fake site; AniList is never asked."""

    def create(profile_dir: Path, *, user_agent: str, min_interval_s: float) -> JutsuClient:
        return JutsuClient(
            profile_dir, user_agent=user_agent, min_interval_s=0, transport=site.transport(), sleep=no_sleep
        )

    real_artwork = runtime._build_artwork

    def offline_artwork(cfg: Any, repo: Any, site_: Any, llm: Any = None) -> Any:
        cfg.artwork.provider_order = ["jutsu"]
        return real_artwork(cfg, repo, site_, llm)

    monkeypatch.setattr(runtime, "create_client", create)
    monkeypatch.setattr(runtime, "_build_artwork", offline_artwork)
    yield


@pytest.fixture(autouse=True)
async def dependencies(hass: HomeAssistant, tmp_path: Path) -> None:
    """The HTTP server is real; the frontend, the custom panel and SSDP are not needed for what is tested here.
    The entry's folder is created under a temporary configuration directory."""
    await async_get_integration(hass, DOMAIN)  # found in the repo, before the directory moves
    hass.config.config_dir = str(tmp_path)
    assert await async_setup_component(hass, "http", {})
    for component in ("frontend", "panel_custom", "ssdp"):
        mock_component(hass, component)
