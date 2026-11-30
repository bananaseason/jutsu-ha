"""Setup, unload, remove and reload of a config entry against a fake jut.su site."""

# ruff: noqa: F811 - the fake site fixtures are imported and used by name
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from homeassistant.components.frontend import DATA_PANELS
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry, ConfigSubentryData
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from pytest_homeassistant.common import MockConfigEntry

from custom_components.jutsu_tv import runtime
from custom_components.jutsu_tv.const import DOMAIN
from custom_components.jutsu_tv.core.credentials import Credentials
from custom_components.jutsu_tv.tracker.loop import Tracker
from tests.ha.site_fakes import dependencies, fake_jutsu, site  # noqa: F401 - fixtures
from tests.unit.conftest import FakeTransport
from tests.unit.test_auth import LOGIN, PASSWORD

USER_ID = "42"


def target(
    key: str = "living_room", entity_id: str = "media_player.tv", default: bool = True
) -> ConfigSubentryData:
    return ConfigSubentryData(
        data={
            "key": key,
            "name": "Living room",
            "media_player": entity_id,
            "default": default,
            "words": ["living room"],
        },
        subentry_type="target",
        title="Living room",
        unique_id=key,
    )


def make_entry(
    hass: HomeAssistant,
    *,
    password: str = PASSWORD,
    options: dict[str, Any] | None = None,
    subentries: list[ConfigSubentryData] | None = None,
) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=LOGIN,
        unique_id=USER_ID,
        data={"username": LOGIN, "password": password},
        options={"ai": {"recommendations": False}, **(options or {})},
        subentries_data=subentries or [],
    )
    entry.add_to_hass(hass)
    return entry


async def setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    if entry.state is ConfigEntryState.NOT_LOADED:
        await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def registered_panel(hass: HomeAssistant, url_path: str = "jutsu-tv") -> Any:
    return hass.data.get(DATA_PANELS, {}).get(url_path)


class FakePlayer:
    """The renderer that is playing when the entry is unloaded."""

    def __init__(self, *, hang: bool = False) -> None:
        self.hang = hang
        self.stopped = False

    async def stop(self) -> None:
        if self.hang:
            await asyncio.sleep(3600)
        self.stopped = True


@pytest.fixture
def playing(monkeypatch: pytest.MonkeyPatch) -> Callable[..., Any]:
    """Make the tracker report an episode in progress, on a fake player (``playing(False)`` ends it)."""
    state: dict[str, Any] = {"active": False, "player": None}
    monkeypatch.setattr(Tracker, "is_active", lambda self: state["active"])
    monkeypatch.setattr(Tracker, "player", property(lambda self: state["player"]))

    def control(active: bool = True, player: FakePlayer | None = None) -> FakePlayer | None:
        state["active"] = active
        state["player"] = player
        return player

    return control


# --- setup and unload -------------------------------------------------------------------------------------------


async def test_setup_registers_the_shared_parts_and_starts_the_runtime(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    entry = make_entry(hass, subentries=[target()])
    hass.states.async_set("media_player.tv", "idle")
    await setup(hass, entry)

    assert entry.state is ConfigEntryState.LOADED
    rt = entry.runtime_data
    assert [t.key for t in rt.cfg.targets] == ["living_room"]
    assert list(rt.targets) == ["living_room"]
    assert rt.cfg.service.public_url.endswith(f"/api/{DOMAIN}/{entry.entry_id}")
    # the database and the cookies live in a folder of their own
    folder = Path(hass.config.path(".storage", DOMAIN, entry.entry_id))
    assert (folder / "state.db").is_file() and (folder / "cookies.json").is_file()
    # services, views and the panel are there
    assert hass.services.has_service(DOMAIN, "play") and hass.services.has_service(DOMAIN, "command")
    assert registered_panel(hass) is not None
    assert hass.states.get("sensor.jutsu_tv_now_playing") is not None
    assert hass.states.get("binary_sensor.jutsu_tv_sign_in").state == "on"
    assert hass.states.get("media_player.jutsu_tv") is not None
    # two background loops run for the entry, and the stream proxy answers for it
    assert len(rt.tasks) == 2 and not any(task.done() for task in rt.tasks)
    assert rt.proxy is not None and rt.hub.get("now_playing") is not None
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_setup_signs_in_with_the_stored_password_when_the_session_is_anonymous(
    hass: HomeAssistant, site: FakeTransport
) -> None:
    entry = make_entry(hass)
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert [r.method for r in site.requests if r.url.path == "/"].count("POST") == 1
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_rejected_password_starts_the_reauth_flow(hass: HomeAssistant) -> None:
    entry = make_entry(hass, password="wrong")
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == ["reauth"]
    assert not hass.states.get("sensor.jutsu_tv_now_playing")


async def test_an_unreachable_site_is_retried(hass: HomeAssistant, site: FakeTransport) -> None:
    site.routes["/"] = (503, "down")
    entry = make_entry(hass)
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)


async def test_an_invalid_configuration_is_an_error_of_the_entry(hass: HomeAssistant) -> None:
    entry = make_entry(hass, options={"playback": {"default_quality": 1080, "autoplay_countdown_s": -5}})
    await setup(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert "autoplay_countdown_s" in (entry.error_reason_translation_placeholders or {}).get("error", "")


async def test_unload_stops_the_loops_and_takes_the_panel_away(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    await setup(hass, entry)
    rt = entry.runtime_data
    tasks = list(rt.tasks)
    assert registered_panel(hass) is not None
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert registered_panel(hass) is None
    assert rt.tasks == [] and all(task.done() for task in tasks)
    with pytest.raises(ValueError, match="no active connection"):
        await rt.repo.get_setting("x")


async def test_unload_saves_the_position_then_stops_the_renderer(
    hass: HomeAssistant, playing: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = make_entry(hass)
    await setup(hass, entry)
    order: list[str] = []
    player = FakePlayer()
    original_stop = player.stop

    async def stop() -> None:
        order.append("stop")
        await original_stop()

    player.stop = stop  # type: ignore[method-assign]
    shutdown = Tracker.shutdown

    async def saving(self: Tracker) -> None:
        order.append("save")
        await shutdown(self)

    monkeypatch.setattr(Tracker, "shutdown", saving)
    playing(True, player)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert player.stopped and order == ["save", "stop"]


async def test_a_renderer_that_does_not_answer_cannot_block_the_unload(
    hass: HomeAssistant, playing: Callable[..., Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime, "PLAYER_STOP_TIMEOUT_S", 0.05)
    entry = make_entry(hass)
    await setup(hass, entry)
    playing(True, FakePlayer(hang=True))
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED


async def test_remove_deletes_the_storage_folder(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    await setup(hass, entry)
    folder = Path(hass.config.path(".storage", DOMAIN, entry.entry_id))
    assert folder.is_dir()
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not folder.exists()
    assert hass.config_entries.async_get_entry(entry.entry_id) is None


# --- changes while running ----------------------------------------------------------------------------------------


async def test_a_change_of_the_options_reloads_when_nothing_plays(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    await setup(hass, entry)
    first = entry.runtime_data
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "general": {"panel_title": "Cartoons"}}
    )
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is not first and first.tasks == []
    assert registered_panel(hass).sidebar_title == "Cartoons"
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_the_reload_waits_until_the_episode_ends(
    hass: HomeAssistant, playing: Callable[..., Any], caplog: pytest.LogCaptureFixture
) -> None:
    entry = make_entry(hass)
    await setup(hass, entry)
    first = entry.runtime_data
    playing(True, FakePlayer())
    with caplog.at_level(logging.INFO):
        hass.config_entries.async_update_entry(
            entry, options={**entry.options, "playback": {"autoplay_countdown_s": 5}}
        )
        await hass.async_block_till_done()
    assert entry.runtime_data is first and first.reload_pending
    assert "event=reload.deferred" in caplog.text
    # several changes while it plays still make one pending reload
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "playback": {"autoplay_countdown_s": 7}}
    )
    await hass.async_block_till_done()
    assert entry.runtime_data is first

    playing(False)
    first.service.on_idle()  # the hook the service calls when a transition left nothing playing
    await hass.async_block_till_done()
    assert entry.runtime_data is not first and not first.reload_pending
    assert entry.runtime_data.cfg.tracker.autoplay_countdown_s == 7
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_the_idle_hook_does_nothing_without_a_pending_reload(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    await setup(hass, entry)
    first = entry.runtime_data
    first.service.on_idle()
    await hass.async_block_till_done()
    assert entry.runtime_data is first
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_channels_are_applied_without_a_reload(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    await setup(hass, entry)
    first = entry.runtime_data
    assert first.sender.channels == []
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data={"kind": "notify_service", "service": "mobile_app_phone", "kinds": ["new_episode"]},
            subentry_type="channel",
            title="Phone",
            unique_id="notify_service:mobile_app_phone",
        ),
    )
    await hass.async_block_till_done()
    assert entry.runtime_data is first and not first.reload_pending
    assert [c.name for c in first.sender.channels] == ["Phone"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_new_tv_reloads_the_entry(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    await setup(hass, entry)
    first = entry.runtime_data
    hass.states.async_set("media_player.tv", "idle")
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=target()["data"], subentry_type="target", title="Living room", unique_id="living_room"
        ),
    )
    await hass.async_block_till_done()
    assert entry.runtime_data is not first and list(entry.runtime_data.targets) == ["living_room"]
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_saving_the_credentials_does_not_reload_the_entry(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    await setup(hass, entry)
    first = entry.runtime_data
    await first.service.credentials.save(Credentials(LOGIN, "another"))
    await hass.async_block_till_done()
    assert entry.data["password"] == "another"
    assert entry.runtime_data is first and not first.reload_pending
    assert await first.service.credentials.load() == Credentials(LOGIN, "another")
    await first.service.credentials.clear()
    assert "password" not in entry.data and await first.service.credentials.load() is None
    await hass.async_block_till_done()
    assert entry.runtime_data is first
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_login_the_site_rejects_asks_for_a_new_password(
    hass: HomeAssistant, site: FakeTransport
) -> None:
    entry = make_entry(hass)
    await setup(hass, entry)
    assert not hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    await entry.runtime_data.service._auth_failed()
    await hass.async_block_till_done()
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [f["context"]["source"] for f in flows] == ["reauth"]
    assert entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(entry.entry_id)


# --- repairs ----------------------------------------------------------------------------------------------------


def issue_ids(hass: HomeAssistant) -> set[str]:
    return {issue_id for domain, issue_id in ir.async_get(hass).issues if domain == DOMAIN}


async def test_an_https_only_address_raises_the_stream_repair(hass: HomeAssistant) -> None:
    hass.config.internal_url = "https://ha.example.com"
    entry = make_entry(hass)
    await setup(hass, entry)
    assert issue_ids(hass) == {f"stream_url_https_{entry.entry_id}", f"no_tv_{entry.entry_id}"}
    assert (
        entry.runtime_data.cfg.service.public_url == f"https://ha.example.com/api/{DOMAIN}/{entry.entry_id}"
    )
    # the user's own address clears it
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, "playback": {"stream_base_url": "http://192.0.2.10:8123"}}
    )
    await hass.async_block_till_done()
    assert issue_ids(hass) == {f"no_tv_{entry.entry_id}"}
    assert (
        entry.runtime_data.cfg.service.public_url == f"http://192.0.2.10:8123/api/{DOMAIN}/{entry.entry_id}"
    )
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_plain_http_address_raises_nothing(hass: HomeAssistant) -> None:
    hass.config.internal_url = "http://192.0.2.5:8123"
    entry = make_entry(hass, subentries=[target(entity_id="media_player.tv")])
    hass.states.async_set("media_player.tv", "idle")
    await setup(hass, entry)
    assert issue_ids(hass) == set()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_an_account_without_a_tv_asks_for_one_until_it_gets_one(hass: HomeAssistant) -> None:
    entry = make_entry(hass)
    await setup(hass, entry)
    assert issue_ids(hass) == {f"no_tv_{entry.entry_id}"}
    issue = ir.async_get(hass).async_get_issue(DOMAIN, f"no_tv_{entry.entry_id}")
    assert issue.translation_key == "no_tv" and not issue.is_fixable
    hass.states.async_set("media_player.tv", "idle")
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(**target()),
    )
    await hass.async_block_till_done()
    assert issue_ids(hass) == set()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_tv_whose_player_is_gone_is_a_repair(hass: HomeAssistant) -> None:
    entry = make_entry(hass, subentries=[target(entity_id="media_player.gone")])
    await setup(hass, entry)
    (subentry_id,) = entry.subentries
    assert issue_ids(hass) == {f"target_entity_missing_{entry.entry_id}_{subentry_id}"}
    issue = ir.async_get(hass).async_get_issue(DOMAIN, next(iter(issue_ids(hass))))
    assert issue.translation_placeholders == {"target": "Living room", "entity_id": "media_player.gone"}
    # the player comes back, the entry is reloaded, the repair goes
    hass.states.async_set("media_player.gone", "idle")
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert issue_ids(hass) == set()
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_a_channel_whose_bot_is_gone_is_a_repair(hass: HomeAssistant) -> None:
    channel = ConfigSubentryData(
        data={"kind": "telegram_bot", "bot_entry_id": "gone", "chat_id": "1", "kinds": ["login"]},
        subentry_type="channel",
        title="Family chat",
        unique_id="telegram_bot:gone:1",
    )
    entry = make_entry(hass, subentries=[channel])
    await setup(hass, entry)
    (subentry_id,) = entry.subentries
    assert issue_ids(hass) == {
        f"telegram_bot_missing_{entry.entry_id}_{subentry_id}",
        f"no_tv_{entry.entry_id}",
    }
    hass.config_entries.async_remove_subentry(entry, subentry_id)
    await hass.async_block_till_done()
    assert issue_ids(hass) == {f"no_tv_{entry.entry_id}"}
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_removing_the_entry_clears_its_repairs(hass: HomeAssistant) -> None:
    hass.config.internal_url = "https://ha.example.com"
    entry = make_entry(hass, subentries=[target(entity_id="media_player.gone")])
    await setup(hass, entry)
    assert len(issue_ids(hass)) == 2
    assert await hass.config_entries.async_remove(entry.entry_id)
    assert issue_ids(hass) == set()


async def test_two_accounts_keep_their_own_folders_and_runtimes(hass: HomeAssistant) -> None:
    first = make_entry(hass)
    second = MockConfigEntry(
        domain=DOMAIN,
        title="other",
        unique_id="43",
        data={"username": LOGIN, "password": PASSWORD},
        options={"ai": {"recommendations": False}},
    )
    second.add_to_hass(hass)
    await setup(hass, first)
    await setup(hass, second)
    assert first.runtime_data.cfg.service.db_file != second.runtime_data.cfg.service.db_file
    assert first.runtime_data.hub is not second.runtime_data.hub
    assert await hass.config_entries.async_unload(first.entry_id)
    assert second.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.jutsu_tv_now_playing_2") is not None
    assert await hass.config_entries.async_unload(second.entry_id)
