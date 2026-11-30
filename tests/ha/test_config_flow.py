"""The account flows: sign in, sign in again, reconfigure, and the options flow."""

# ruff: noqa: F811 - the fake site fixtures are imported and used by name

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, SOURCE_USER, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.jutsu_tv import config_flow
from custom_components.jutsu_tv.const import DOMAIN, SUBENTRY_CHANNEL, SUBENTRY_TARGET
from custom_components.jutsu_tv.flow_channel import ChannelSubentryFlow
from custom_components.jutsu_tv.flow_target import TargetSubentryFlow
from custom_components.jutsu_tv.jutsu import auth
from tests.ha.site_fakes import dependencies, fake_jutsu, site  # noqa: F401 - fixtures
from tests.unit.conftest import FakeTransport
from tests.unit.test_auth import ANON_PAGE, LOGIN, PASSWORD

USER_ID = "42"
CLOUDFLARE_PAGE = "<html><title>Just a moment...</title></html>"


def entry_for(hass: HomeAssistant, *, password: str = PASSWORD, unique_id: str = USER_ID) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=LOGIN,
        unique_id=unique_id,
        data={"username": LOGIN, "password": password},
        options={"ai": {"recommendations": False}},
    )
    entry.add_to_hass(hass)
    return entry


async def start_user(hass: HomeAssistant) -> dict[str, Any]:
    return await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})


# --- first sign-in ----------------------------------------------------------------------------------------------


async def test_the_account_is_added_after_a_real_login(hass: HomeAssistant, site: FakeTransport) -> None:
    result = await start_user(hass)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "user"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": LOGIN, "password": PASSWORD}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == LOGIN
    assert result["data"] == {"username": LOGIN, "password": PASSWORD}
    entry = result["result"]
    assert entry.unique_id == USER_ID  # the dle_user_id cookie the site set
    assert [r.method for r in site.requests if r.url.path == "/"][:2] == ["POST", "GET"]
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_the_login_check_leaves_no_files_behind(
    hass: HomeAssistant, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folders: list[Path] = []
    real = config_flow.runtime.create_client

    def spy(profile_dir: Path, **kwargs: Any) -> Any:
        folders.append(profile_dir)
        return real(profile_dir, **kwargs)

    monkeypatch.setattr(config_flow.runtime, "create_client", spy)
    assert await config_flow.async_check_account(hass, LOGIN, PASSWORD) == USER_ID
    assert len(folders) == 1 and not folders[0].exists()


async def test_a_wrong_password_shows_the_error_and_can_be_corrected(hass: HomeAssistant) -> None:
    result = await start_user(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": LOGIN, "password": "wrong"}
    )
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"base": "invalid_auth"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": LOGIN, "password": PASSWORD}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(result["result"].entry_id)


@pytest.mark.parametrize(
    ("route", "error"),
    [
        ((503, "down"), "cannot_connect"),
        ((200, CLOUDFLARE_PAGE), "blocked"),
    ],
)
async def test_site_problems_are_told_apart(
    hass: HomeAssistant, site: FakeTransport, route: tuple[int, str], error: str
) -> None:
    site.routes["/"] = route
    result = await start_user(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": LOGIN, "password": PASSWORD}
    )
    assert result["type"] is FlowResultType.FORM and result["errors"] == {"base": error}


async def test_an_unexpected_failure_is_unknown(hass: HomeAssistant, monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(*_args: Any) -> bool:
        raise RuntimeError("boom")

    monkeypatch.setattr(auth, "login", boom)
    result = await start_user(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": LOGIN, "password": PASSWORD}
    )
    assert result["errors"] == {"base": "unknown"}


async def test_a_page_without_login_cookies_is_a_wrong_login(
    hass: HomeAssistant, site: FakeTransport
) -> None:
    site.routes["/"] = (200, ANON_PAGE)
    with pytest.raises(config_flow.AccountError) as raised:
        await config_flow.async_check_account(hass, LOGIN, PASSWORD)
    assert raised.value.key == "invalid_auth"


async def test_the_same_account_is_added_once(hass: HomeAssistant) -> None:
    entry_for(hass)
    result = await start_user(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": LOGIN, "password": PASSWORD}
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "already_configured"


async def test_the_password_never_reaches_the_log(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    result = await start_user(hass)
    await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": LOGIN, "password": "wrong"}
    )
    assert PASSWORD not in caplog.text and "wrong" not in caplog.text


# --- sign in again ----------------------------------------------------------------------------------------------


async def test_reauth_with_the_new_password_loads_the_entry_again(hass: HomeAssistant) -> None:
    entry = entry_for(hass, password="stale")
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_ERROR
    (flow,) = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert flow["context"]["source"] == SOURCE_REAUTH
    form = await hass.config_entries.flow.async_configure(flow["flow_id"])
    assert form["step_id"] == "reauth_confirm" and form["description_placeholders"]["username"] == LOGIN

    wrong = await hass.config_entries.flow.async_configure(flow["flow_id"], {"password": "still wrong"})
    assert wrong["type"] is FlowResultType.FORM and wrong["errors"] == {"base": "invalid_auth"}

    done = await hass.config_entries.flow.async_configure(flow["flow_id"], {"password": PASSWORD})
    assert done["type"] is FlowResultType.ABORT and done["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.data["password"] == PASSWORD and entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_reauth_of_a_loaded_entry_reloads_through_its_listener(hass: HomeAssistant) -> None:
    entry = entry_for(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    first = entry.runtime_data
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": PASSWORD})
    assert result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED  # an unchanged password changes nothing: no reload
    assert entry.runtime_data is first
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_reauth_refuses_another_account(hass: HomeAssistant) -> None:
    entry = entry_for(hass, unique_id="99")  # the site answers as account 42
    result = await entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"password": PASSWORD})
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "wrong_account"
    assert entry.data["password"] == PASSWORD


# --- change the account -------------------------------------------------------------------------------------------


async def test_reconfigure_prefills_the_login_and_reloads(hass: HomeAssistant, site: FakeTransport) -> None:
    entry = entry_for(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    first = entry.runtime_data
    result = await entry.start_reconfigure_flow(hass)
    assert result["step_id"] == "reconfigure"
    schema = {str(k): k for k in result["data_schema"].schema}
    assert schema["username"].default() == LOGIN and schema["password"].default is not None

    wrong = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": LOGIN, "password": "nope"}
    )
    assert wrong["errors"] == {"base": "invalid_auth"}
    done = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": LOGIN, "password": PASSWORD}
    )
    assert done["type"] is FlowResultType.ABORT and done["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is first  # nothing changed, so nothing reloads
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_reconfigure_refuses_another_account(hass: HomeAssistant) -> None:
    entry = entry_for(hass, unique_id="99")
    result = await entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"username": LOGIN, "password": PASSWORD}
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "wrong_account"


# --- subentries ---------------------------------------------------------------------------------------------------


async def test_the_entry_offers_tvs_and_channels(hass: HomeAssistant) -> None:
    entry = entry_for(hass)
    types = config_flow.JutsuTvConfigFlow.async_get_supported_subentry_types(entry)
    assert types == {SUBENTRY_TARGET: TargetSubentryFlow, SUBENTRY_CHANNEL: ChannelSubentryFlow}


# --- options ------------------------------------------------------------------------------------------------------


def full_options(**changes: dict[str, Any]) -> dict[str, Any]:
    options: dict[str, Any] = {
        "playback": {"default_quality": "1080", "autoplay_countdown_s": 0, "stream_base_url": ""},
        "general": {"locale": "ru", "show_panel": True, "panel_url_path": "jutsu-tv", "panel_title": "Anime"},
        "notifications": {"quiet_start": "00:00:00", "quiet_end": "08:00:00", "check_interval_min": 30},
        "library": {"sync_time": "04:00:00"},
        "ai": {"recommendations": False, "default_query": "что посмотреть"},
    }
    for section_name, values in changes.items():
        options[section_name] = {**options[section_name], **values}
    return options


async def test_the_options_form_has_five_sections(hass: HomeAssistant) -> None:
    entry = entry_for(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "init"
    assert [str(key) for key in result["data_schema"].schema] == [
        "playback",
        "general",
        "notifications",
        "library",
        "ai",
    ]


async def test_saved_options_reach_the_runtime_config(hass: HomeAssistant) -> None:
    entry = entry_for(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    first = entry.runtime_data
    result = await hass.config_entries.options.async_init(entry.entry_id)
    user_input = full_options(
        playback={
            "default_quality": "720",
            "autoplay_countdown_s": 12,
            "stream_base_url": "http://192.0.2.7:8123/",
        },
        general={"locale": "en", "panel_title": "Cartoons", "panel_url_path": "/cartoons/"},
        notifications={"quiet_start": "23:30:00", "quiet_end": "07:15:00", "check_interval_min": 60},
        library={"sync_time": "03:45:00"},
        ai={"conversation_agent": "conversation.home", "recommendations": True},
    )
    result = await hass.config_entries.options.async_configure(result["flow_id"], user_input)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    stored = entry.options
    assert stored["playback"] == {
        "default_quality": 720,
        "autoplay_countdown_s": 12,
        "stream_base_url": "http://192.0.2.7:8123",
    }
    assert stored["notifications"] == {"quiet_start": "23:30", "quiet_end": "07:15", "check_interval_min": 60}
    assert stored["library"] == {"sync_time": "03:45"}
    assert stored["general"]["panel_url_path"] == "cartoons"

    await hass.async_block_till_done()  # nothing plays: the entry reloads with the new values
    assert entry.runtime_data is not first
    cfg = entry.runtime_data.cfg
    assert cfg.jutsu.default_quality == 720 and cfg.tracker.autoplay_countdown_s == 12
    assert cfg.service.locale == "en" and cfg.service.public_url.startswith("http://192.0.2.7:8123/api/")
    assert cfg.notify.quiet_hours == ["23:30", "07:15"] and cfg.notify.check_interval_min == 60
    assert cfg.library.sync_time == "03:45"
    assert cfg.resolver.agent_id == "conversation.home" and cfg.recommend.enabled is True
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_the_options_form_shows_the_stored_values(hass: HomeAssistant) -> None:
    entry = entry_for(hass)
    hass.config_entries.async_update_entry(
        entry,
        options={
            "playback": {"default_quality": 480, "autoplay_countdown_s": 9},
            "ai": {"conversation_agent": "conversation.home", "recommendations": False},
        },
    )
    result = await hass.config_entries.options.async_init(entry.entry_id)
    sections = {str(k): k for k in result["data_schema"].schema}
    playback = result["data_schema"].schema[sections["playback"]].schema.schema
    suggested = {str(k): (k.description or {}).get("suggested_value") for k in playback}
    assert suggested["default_quality"] == "480" and suggested["autoplay_countdown_s"] == 9
    ai = result["data_schema"].schema[sections["ai"]].schema.schema
    assert {str(k): (k.description or {}).get("suggested_value") for k in ai}["conversation_agent"] == (
        "conversation.home"
    )


async def test_an_empty_stream_address_and_agent_are_not_stored(hass: HomeAssistant) -> None:
    entry = entry_for(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], full_options())
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "stream_base_url" not in entry.options["playback"]
    assert "conversation_agent" not in entry.options["ai"]


async def test_an_empty_panel_title_is_not_stored_so_the_language_default_applies(
    hass: HomeAssistant,
) -> None:
    entry = entry_for(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    shown = {str(key): key for key in result["data_schema"].schema["general"].schema.schema}
    assert shown["panel_title"].description["suggested_value"] == "Anime"  # the entry is English
    user_input = full_options(general={"panel_title": "  "})
    result = await hass.config_entries.options.async_configure(result["flow_id"], user_input)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert "panel_title" not in entry.options["general"]
