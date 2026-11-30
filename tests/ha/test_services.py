"""The ``jutsu_tv.*`` services: fields, background vs. response, account selection and validation errors."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from pytest_homeassistant.common import MockConfigEntry

from custom_components.jutsu_tv import services
from custom_components.jutsu_tv.const import DOMAIN
from custom_components.jutsu_tv.core.models import Reply
from custom_components.jutsu_tv.core.service import SETTING_QUALITY

PKG = Path(__file__).resolve().parents[2] / "custom_components" / "jutsu_tv"
SRC = Path(__file__).resolve().parents[2] / "translations_src"


class FakeRepo:
    def __init__(self) -> None:
        self.settings: dict[str, Any] = {}

    async def set_setting(self, key: str, value: Any) -> None:
        self.settings[key] = value

    async def get_anime(self, slug: str, *, with_episodes: bool = True) -> Any:
        return SimpleNamespace(slug=slug, title=f"Title of {slug}")


class FakeService:
    """The parts of the runtime's ``Service`` the services call; every call is recorded in ``calls``."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []
        self.targets = {"living_room": object(), "bedroom": object()}
        self.target_specs = [
            SimpleNamespace(key="living_room", name="Living room"),
            SimpleNamespace(key="bedroom", name="Bedroom TV"),
        ]
        self.repo = FakeRepo()
        self.gate: asyncio.Event | None = None  # when set, ``play`` waits for it (a start that takes a while)
        self.boom = False

    def _note(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((name, args, kwargs))

    def last(self, name: str) -> tuple[tuple[Any, ...], dict[str, Any]]:
        return next((a, k) for n, a, k in reversed(self.calls) if n == name)

    def names(self) -> list[str]:
        return [n for n, _, _ in self.calls]

    async def start_request(self, request: Any) -> Reply:
        self._note("start_request")
        return await request

    async def _started(self, name: str, *args: Any, **kwargs: Any) -> Reply:
        self._note(name, *args, **kwargs)
        if self.gate is not None:
            await self.gate.wait()
        if self.boom:
            raise RuntimeError("boom")
        return Reply(True, f"{name} ok", data={"episode": {"slug": "frieren"}, "not_found": True})

    async def play(self, *args: Any, **kwargs: Any) -> Reply:
        return await self._started("play", *args, **kwargs)

    async def play_episode(self, *args: Any, **kwargs: Any) -> Reply:
        return await self._started("play_episode", *args, **kwargs)

    async def play_episode_path(self, *args: Any, **kwargs: Any) -> Reply:
        return await self._started("play_episode_path", *args, **kwargs)

    async def continue_(self, **kwargs: Any) -> Reply:
        return await self._started("continue_", **kwargs)

    async def command(self, text: str, chat_id: str, source: str) -> Reply:
        self._note("command", text, chat_id, source)
        return Reply(True, "done", keyboard=[[["A", "a"]]], data={"sent_to_telegram": True})

    async def switch_target(self, target: str) -> Reply:
        self._note("switch_target", target)
        return Reply(True, "moved")

    async def set_settings(self, **kwargs: Any) -> Reply:
        self._note("set_settings", **kwargs)
        return Reply(True, "saved", data={"settings": {"quality": kwargs.get("quality")}})

    async def _resolve_local(self, query: str) -> Any:
        self._note("_resolve_local", query)
        return SimpleNamespace(slug="sousou-no-frieren") if query == "Frieren" else None

    async def follow(self, query: str) -> Reply:
        self._note("follow", query)
        return Reply(True, "following")

    async def unfollow(self, query: str) -> Reply:
        self._note("unfollow", query)
        return Reply(True, "not following")

    async def recommend_api(self, text: str, limit: int | None = None) -> dict[str, Any]:
        self._note("recommend_api", text, limit)
        return {"ok": True, "query": text, "items": [{"slug": "frieren"}]}

    async def library_search(self, query: str) -> dict[str, Any]:
        self._note("library_search", query)
        return {"q": query, "items": [{"slug": "frieren"}]}

    async def select_anime(self, slug: str, episode_path: str | None = None) -> dict[str, Any]:
        self._note("select_anime", slug, episode_path)
        return {"ok": True, "slug": slug}

    async def catalog_query(self, text: str) -> dict[str, Any]:
        self._note("catalog_query", text)
        return {"query": text, "page": 1, "has_next": False, "items": [], "q": text}

    async def library_anime(self, slug: str, group: str | None = None) -> dict[str, Any] | None:
        self._note("library_anime", slug, group)
        return None if slug == "unknown" else {"slug": slug, "seasons": [{"key": "s1", "episodes": []}]}

    async def sync_anime(self, query: str) -> Reply:
        self._note("sync_anime", query)
        return Reply(True, "one", data={"synced": [{"slug": query}]})

    async def sync_library(self) -> Reply:
        self._note("sync_library")
        return Reply(True, "all", data={"synced": []})

    async def rematch_artwork(self, slug: str) -> dict[str, Any]:
        self._note("rematch_artwork", slug)
        return {"ok": True, "slug": slug, "matched": True}

    async def resolve(self, query: str, *, use_cache: bool = True) -> Reply:
        self._note("resolve", query, use_cache=use_cache)
        return Reply(True, "", data={"strategy": "alias", "slug": "frieren"})


def add_entry(hass: HomeAssistant, title: str = "Account", *, loaded: bool = True) -> tuple[Any, FakeService]:
    entry = MockConfigEntry(domain=DOMAIN, title=title, unique_id=title.lower())
    entry.add_to_hass(hass)
    svc = FakeService()
    entry.runtime_data = SimpleNamespace(service=svc)
    entry.mock_state(hass, ConfigEntryState.LOADED if loaded else ConfigEntryState.SETUP_ERROR)
    return entry, svc


@pytest.fixture
def one(hass: HomeAssistant) -> FakeService:
    services.async_register_services(hass)
    return add_entry(hass)[1]


async def call(hass: HomeAssistant, name: str, data: dict[str, Any] | None = None, *, response: bool = True):
    return await hass.services.async_call(DOMAIN, name, data or {}, blocking=True, return_response=response)


async def settle(hass: HomeAssistant) -> None:
    await hass.async_block_till_done(wait_background_tasks=True)


def test_the_runtime_service_has_every_method_the_services_call() -> None:
    from custom_components.jutsu_tv.core.service import Service

    called = {
        "command",
        "play",
        "play_episode",
        "play_episode_path",
        "continue_",
        "start_request",
        "switch_target",
        "set_settings",
        "_resolve_local",
        "follow",
        "unfollow",
        "recommend_api",
        "library_search",
        "select_anime",
        "catalog_query",
        "library_anime",
        "sync_anime",
        "sync_library",
        "rematch_artwork",
        "resolve",
    }
    assert {name for name in called if not hasattr(Service, name)} == set()


# --- registration and the files that describe the services ----------------------------------------------------


EXPECTED = {
    "command",
    "play",
    "continue",
    "switch_target",
    "set_quality",
    "follow",
    "unfollow",
    "recommend",
    "search",
    "select_anime",
    "browse_catalog",
    "get_anime",
    "sync_library",
    "rematch_artwork",
    "resolve",
}


async def test_every_service_is_registered_with_the_right_response_mode(hass: HomeAssistant) -> None:
    services.async_register_services(hass)
    assert set(hass.services.async_services()[DOMAIN]) == EXPECTED
    only = {"get_anime", "resolve"}
    for name in EXPECTED:
        want = SupportsResponse.ONLY if name in only else SupportsResponse.OPTIONAL
        assert hass.services.supports_response(DOMAIN, name) is want, name


def test_services_yaml_describes_exactly_the_registered_services_and_fields() -> None:
    described = yaml.safe_load((PKG / "services.yaml").read_text("utf-8"))
    assert set(described) == EXPECTED
    for name, schema in services.SCHEMAS.items():
        fields = {str(key) for key in schema.schema}
        assert set(described[name]["fields"]) == fields, name
        for field, spec in described[name]["fields"].items():
            assert "selector" in spec, (name, field)


@pytest.mark.parametrize("lang", ["en", "ru"])
def test_translations_cover_services_fields_and_exceptions(lang: str) -> None:
    data = json.loads((SRC / f"services.{lang}.json").read_text("utf-8"))
    for name, schema in services.SCHEMAS.items():
        text = data["services"][name]
        assert text["name"] and text["description"], name
        assert set(text["fields"]) == {str(key) for key in schema.schema}, name
    used = set(re.findall(r'_invalid\(\s*"(\w+)"', (PKG / "services.py").read_text("utf-8")))
    for module in ("media_player.py", "select.py"):
        used |= set(re.findall(r'translation_key="(\w+)"', (PKG / module).read_text("utf-8")))
    assert used and used <= set(data["exceptions"])
    assert set(data["exceptions"]) <= used, "a message nobody raises"


# --- command ----------------------------------------------------------------------------------------------------


async def test_command_answers_with_the_reply_and_defaults_to_voice(
    hass: HomeAssistant, one: FakeService
) -> None:
    result = await call(hass, "command", {"text": " watch Frieren "})
    assert result == {
        "ok": True,
        "reply": "done",
        "handled": True,
        "keyboard": [[["A", "a"]]],
        "sent_to_telegram": True,
    }
    assert one.last("command")[0] == ("watch Frieren", "", "voice")
    await call(hass, "command", {"text": "stop", "source": "telegram", "chat_id": "42"})
    assert one.last("command")[0] == ("stop", "42", "telegram")


async def test_command_without_a_response_runs_in_the_background(
    hass: HomeAssistant, one: FakeService
) -> None:
    assert await call(hass, "command", {"text": "stop"}, response=False) is None
    await settle(hass)
    assert one.names() == ["command"]


async def test_an_unknown_command_source_is_refused(hass: HomeAssistant, one: FakeService) -> None:
    with pytest.raises(Exception, match="source"):
        await call(hass, "command", {"text": "stop", "source": "carrier pigeon"})


# --- play and continue ------------------------------------------------------------------------------------------


async def test_play_by_anime_passes_season_episode_quality_and_tv(
    hass: HomeAssistant, one: FakeService
) -> None:
    result = await call(
        hass, "play", {"anime": "Frieren", "season": 2, "episode": 5, "quality": "720", "target": "bedroom"}
    )
    assert result == {
        "ok": True,
        "reply": "play ok",
        "episode": {"slug": "frieren"},
    }  # the runtime's marker is gone
    assert one.last("play") == (("Frieren", 2, 5, 720, "bedroom"), {"from_start": False})
    assert one.names() == ["start_request", "play"]  # a refused start is told on the now-playing sensor too
    await call(hass, "play", {"anime": "Хоримия", "season": 2, "episode": 6, "from_start": True})
    assert one.last("play") == (("Хоримия", 2, 6, None, None), {"from_start": True})  # «…сначала» by voice


async def test_play_by_episode_id_and_path(hass: HomeAssistant, one: FakeService) -> None:
    await call(hass, "play", {"episode_id": 4217, "from_start": True, "target": "living_room"})
    assert one.last("play_episode") == (
        (4217,),
        {"target": "living_room", "quality": None, "from_start": True},
    )
    await call(hass, "play", {"episode_path": "frieren/episode-3.html"})
    assert one.last("play_episode_path") == (
        ("frieren/episode-3.html",),
        {"target": None, "quality": None, "from_start": False},
    )


@pytest.mark.parametrize("unset", ["", "None", "null", None])
async def test_a_target_that_a_template_left_unset_means_the_tv_in_use(
    hass: HomeAssistant, one: FakeService, unset: str | None
) -> None:
    await call(hass, "play", {"anime": "Frieren", "target": unset})
    assert one.last("play")[0][4] is None
    await call(hass, "continue", {"target": unset})
    assert one.last("continue_") == ((), {"target": None})


async def test_play_without_a_response_returns_at_once_and_finishes_in_the_background(
    hass: HomeAssistant, one: FakeService
) -> None:
    one.gate = asyncio.Event()
    assert await call(hass, "play", {"anime": "Frieren"}, response=False) is None  # not blocked by the start
    assert one.names() == ["start_request", "play"]
    one.gate.set()
    await settle(hass)


async def test_a_failing_background_start_is_logged_not_raised(
    hass: HomeAssistant, one: FakeService, caplog: pytest.LogCaptureFixture
) -> None:
    one.boom = True
    assert await call(hass, "play", {"anime": "Frieren"}, response=False) is None
    await settle(hass)
    assert "jutsu_tv.play failed" in caplog.text


@pytest.mark.parametrize(
    ("data", "key"),
    [
        ({}, "play_one_of"),
        ({"anime": "Frieren", "episode_id": 3}, "play_one_of"),
        ({"episode_id": 3, "episode_path": "a/episode-1.html"}, "play_one_of"),
        ({"episode_id": 3, "episode": 2}, "play_numbers_need_anime"),
        ({"episode_path": "a/episode-1.html", "season": 2}, "play_numbers_need_anime"),
        ({"anime": "Frieren", "quality": 144}, "invalid_quality"),
        ({"anime": "Frieren", "target": "garage"}, "unknown_target"),
    ],
)
async def test_play_refuses_what_the_caller_got_wrong(
    hass: HomeAssistant, one: FakeService, data: dict[str, Any], key: str
) -> None:
    for response in (True, False):
        with pytest.raises(ServiceValidationError) as raised:
            await call(hass, "play", data, response=response)
        assert raised.value.translation_domain == DOMAIN
        assert raised.value.translation_key == key
    assert one.calls == []  # nothing was started


async def test_unknown_target_names_the_known_ones(hass: HomeAssistant, one: FakeService) -> None:
    with pytest.raises(ServiceValidationError) as raised:
        await call(hass, "continue", {"target": "garage"})
    assert raised.value.translation_placeholders == {"target": "garage", "known": "Living room, Bedroom TV"}


@pytest.mark.parametrize(
    ("given", "key"),
    [
        ("Living room", "living_room"),
        ("  living ROOM ", "living_room"),
        ("living_room", "living_room"),
        ("Living_Room", "living_room"),
        ("bedroom tv", "bedroom"),
        ("bedroom", "bedroom"),
    ],
)
async def test_a_target_is_named_by_its_name_or_its_key(
    hass: HomeAssistant, one: FakeService, given: str, key: str
) -> None:
    await call(hass, "continue", {"target": given})
    assert one.last("continue_") == ((), {"target": key})
    await call(hass, "switch_target", {"target": given})
    assert one.last("switch_target")[0] == (key,)


async def test_continue(hass: HomeAssistant, one: FakeService) -> None:
    result = await call(hass, "continue", {"target": "bedroom"})
    assert result["reply"] == "continue_ ok"
    assert one.last("continue_") == ((), {"target": "bedroom"})
    assert one.names() == ["start_request", "continue_"]
    await call(hass, "continue", response=False)
    await settle(hass)
    assert one.names().count("continue_") == 2


# --- switch_target, set_quality, follow ---------------------------------------------------------------------------


async def test_switch_target(hass: HomeAssistant, one: FakeService) -> None:
    assert (await call(hass, "switch_target", {"target": "bedroom"}))["reply"] == "moved"
    assert one.last("switch_target")[0] == ("bedroom",)
    with pytest.raises(ServiceValidationError) as raised:
        await call(hass, "switch_target", {"target": "garage"})
    assert raised.value.translation_key == "unknown_target"


async def test_set_quality_for_the_last_anime_waits_even_without_a_response(
    hass: HomeAssistant, one: FakeService
) -> None:
    assert await call(hass, "set_quality", {"quality": 720}, response=False) is None
    assert one.last("set_settings") == ((), {"quality": 720})  # done when the call returns


async def test_set_quality_for_a_named_anime(hass: HomeAssistant, one: FakeService) -> None:
    result = await call(hass, "set_quality", {"quality": "480", "anime": "Frieren"})
    assert result["ok"] is True
    assert one.repo.settings == {SETTING_QUALITY + "sousou-no-frieren": 480}
    result = await call(hass, "set_quality", {"quality": 480, "anime": "Not A Slug!"})
    assert result["ok"] is False
    assert "Not A Slug!" in result["reply"]
    await call(
        hass, "set_quality", {"quality": 360, "anime": "some-slug"}
    )  # a slug the catalogue does not know
    assert one.repo.settings[SETTING_QUALITY + "some-slug"] == 360


async def test_set_quality_refuses_a_quality_that_does_not_exist(
    hass: HomeAssistant, one: FakeService
) -> None:
    with pytest.raises(ServiceValidationError) as raised:
        await call(hass, "set_quality", {"quality": 999})
    assert raised.value.translation_key == "invalid_quality"
    assert raised.value.translation_placeholders["known"] == "1080, 720, 480, 360"


@pytest.mark.parametrize(("name", "method"), [("follow", "follow"), ("unfollow", "unfollow")])
async def test_follow_and_unfollow_wait_for_the_work(
    hass: HomeAssistant, one: FakeService, name: str, method: str
) -> None:
    assert await call(hass, name, {"anime": "Frieren"}, response=False) is None
    assert one.last(method)[0] == ("Frieren",)
    assert (await call(hass, name, {"anime": " Frieren "}))["ok"] is True
    with pytest.raises(ServiceValidationError) as raised:
        await call(hass, name, {"anime": "  "})
    assert raised.value.translation_key == "anime_required"


# --- recommend, search, select, catalogue -------------------------------------------------------------------------


async def test_recommend(hass: HomeAssistant, one: FakeService) -> None:
    result = await call(hass, "recommend", {"text": " a cosy comedy ", "limit": 5})
    assert result["items"] == [{"slug": "frieren"}]
    assert one.last("recommend_api")[0] == ("a cosy comedy", 5)
    await call(hass, "recommend")
    assert one.last("recommend_api")[0] == ("", None)
    for bad in (0, 21):
        with pytest.raises(ServiceValidationError) as raised:
            await call(hass, "recommend", {"limit": bad})
        assert raised.value.translation_key == "limit_range"
        assert raised.value.translation_placeholders == {"maximum": "20"}


async def test_search_select_and_browse_run_in_the_background_without_a_response(
    hass: HomeAssistant, one: FakeService
) -> None:
    assert await call(hass, "search", {"query": "one piece"}, response=False) is None
    assert (
        await call(
            hass, "select_anime", {"slug": "frieren", "episode_path": "a/episode-1.html"}, response=False
        )
        is None
    )
    assert await call(hass, "select_anime", {"slug": ""}, response=False) is None  # closes the card
    assert await call(hass, "browse_catalog", {"query": "genre=action;page=2"}, response=False) is None
    await settle(hass)
    assert one.names() == ["library_search", "select_anime", "select_anime", "catalog_query"]
    assert one.calls[0][1] == ("one piece",)
    assert one.calls[1][1] == ("frieren", "a/episode-1.html")
    assert one.calls[2][1] == ("", None)
    assert one.calls[3][1] == ("genre=action;page=2",)


async def test_search_select_and_browse_answer_with_a_response(hass: HomeAssistant, one: FakeService) -> None:
    assert await call(hass, "search", {"query": "one piece"}) == {
        "ok": True,
        "q": "one piece",
        "items": [{"slug": "frieren"}],
    }
    assert await call(hass, "select_anime", {"slug": "frieren"}) == {"ok": True, "slug": "frieren"}
    page = await call(hass, "browse_catalog", {"query": "sort=rating"})
    assert page["ok"] is True and page["page"] == 1
    assert (await call(hass, "browse_catalog"))["query"] == ""


async def test_an_empty_search_clears_it(hass: HomeAssistant, one: FakeService) -> None:
    """The panel's ✕ sends an empty text: the search (and the text kept for a restart) is cleared, not refused."""
    await call(hass, "search", {"query": "   "})
    assert ("library_search", ("",)) in [(c[0], c[1]) for c in one.calls]


# --- get_anime, sync, rematch, resolve --------------------------------------------------------------------------


async def test_get_anime_only_answers_with_a_response(hass: HomeAssistant, one: FakeService) -> None:
    result = await call(hass, "get_anime", {"slug": "frieren", "season": "s1"})
    assert result["ok"] is True and result["seasons"][0]["key"] == "s1"
    assert one.last("library_anime")[0] == ("frieren", "s1")
    missing = await call(hass, "get_anime", {"slug": "unknown"})
    assert missing["ok"] is False and missing["slug"] == "unknown" and "unknown" in missing["reply"]
    with pytest.raises(ServiceValidationError):
        await call(hass, "get_anime", {"slug": "frieren"}, response=False)  # HA: this service only answers


async def test_sync_library_one_anime_or_all(hass: HomeAssistant, one: FakeService) -> None:
    assert (await call(hass, "sync_library"))["reply"] == "all"
    assert (await call(hass, "sync_library", {"anime": "Frieren"}))["synced"] == [{"slug": "Frieren"}]
    assert await call(hass, "sync_library", response=False) is None
    await settle(hass)
    assert one.names() == ["sync_library", "sync_anime", "sync_library"]


async def test_rematch_artwork_waits(hass: HomeAssistant, one: FakeService) -> None:
    assert await call(hass, "rematch_artwork", {"slug": "frieren"}, response=False) is None
    assert one.last("rematch_artwork")[0] == ("frieren",)
    assert await call(hass, "rematch_artwork", {"slug": " frieren "}) == {
        "ok": True,
        "slug": "frieren",
        "matched": True,
    }
    with pytest.raises(ServiceValidationError) as raised:
        await call(hass, "rematch_artwork", {"slug": " "})
    assert raised.value.translation_key == "slug_required"


async def test_resolve_answers_with_the_resolution_and_the_query(
    hass: HomeAssistant, one: FakeService
) -> None:
    result = await call(hass, "resolve", {"query": "frieren", "use_cache": False})
    assert result == {"ok": True, "reply": "", "strategy": "alias", "slug": "frieren", "query": "frieren"}
    assert one.last("resolve") == (("frieren",), {"use_cache": False})
    await call(hass, "resolve", {"query": "frieren"})
    assert one.last("resolve")[1] == {"use_cache": True}


# --- which account -----------------------------------------------------------------------------------------------


async def test_no_loaded_account(hass: HomeAssistant) -> None:
    services.async_register_services(hass)
    with pytest.raises(ServiceValidationError) as raised:
        await call(hass, "continue")
    assert raised.value.translation_key == "no_entry"
    add_entry(hass, "Broken", loaded=False)
    with pytest.raises(ServiceValidationError) as raised:
        await call(hass, "continue")
    assert raised.value.translation_key == "no_entry"  # only loaded accounts count


async def test_several_accounts_need_config_entry_id(hass: HomeAssistant) -> None:
    services.async_register_services(hass)
    first, first_svc = add_entry(hass, "First")
    second, second_svc = add_entry(hass, "Second")
    with pytest.raises(ServiceValidationError) as raised:
        await call(hass, "continue")
    assert raised.value.translation_key == "several_entries"
    await call(hass, "continue", {"config_entry_id": second.entry_id})
    assert first_svc.calls == [] and second_svc.names() == ["start_request", "continue_"]
    await call(hass, "search", {"query": "x", "config_entry_id": first.entry_id})
    assert first_svc.names() == ["library_search"]


async def test_a_second_account_that_is_not_loaded_does_not_get_in_the_way(hass: HomeAssistant) -> None:
    services.async_register_services(hass)
    _, svc = add_entry(hass, "First")
    add_entry(hass, "Second", loaded=False)
    await call(hass, "continue")
    assert svc.names() == ["start_request", "continue_"]


async def test_unknown_or_unloaded_config_entry_id(hass: HomeAssistant) -> None:
    services.async_register_services(hass)
    add_entry(hass, "First")
    broken, _ = add_entry(hass, "Broken", loaded=False)
    foreign = MockConfigEntry(domain="other", title="Other")
    foreign.add_to_hass(hass)
    for entry_id, key in (("nope", "entry_not_found"), (foreign.entry_id, "entry_not_found")):
        with pytest.raises(ServiceValidationError) as raised:
            await call(hass, "continue", {"config_entry_id": entry_id})
        assert raised.value.translation_key == key
    with pytest.raises(ServiceValidationError) as raised:
        await call(hass, "continue", {"config_entry_id": broken.entry_id})
    assert raised.value.translation_key == "entry_not_loaded"
    assert raised.value.translation_placeholders == {"entry": "Broken"}
