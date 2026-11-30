"""``media_player.jutsu_tv``: state, media attributes, features, commands, browsing and search."""

from __future__ import annotations

import asyncio

import pytest
from homeassistant.components.media_player import (
    BrowseError,
)
from homeassistant.components.media_player import (
    MediaPlayerEntityFeature as F,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from custom_components.jutsu_tv.const import DOMAIN
from custom_components.jutsu_tv.core.models import Reply

from .entity_fakes import FakeService, push, settle, setup_entry

ENTITY = "media_player.jutsu_tv"
PLAYING = {
    "slug": "onepiece",
    "anime": "One Piece",
    "poster": "http://ha.local:8123/poster/onepiece",
}
PLAYER = {
    "supported_features": 2,
    "media_title": "The Pirate King",
    "media_series_title": "One Piece",
    "media_artist": "1 season, episode 13",
    "media_season": "1",
    "media_episode": "13",
    "entity_picture": "http://ha.local:8123/poster/onepiece",
    "banner_https": "https://img.example/banner.jpg",
    "slug": "onepiece",
    "target": "bedroom",
    "media_duration": 1420,
    "media_position": 860,
    "media_position_updated_at": "2030-01-15T20:00:05+00:00",
}
BASE = F.PLAY | F.PAUSE | F.STOP | F.NEXT_TRACK | F.PREVIOUS_TRACK | F.SELECT_SOURCE
BASE |= F.PLAY_MEDIA | F.BROWSE_MEDIA | F.SEARCH_MEDIA


async def call(hass: HomeAssistant, service: str, **data) -> None:
    await hass.services.async_call("media_player", service, {"entity_id": ENTITY, **data}, blocking=True)


async def test_registry_entry(hass: HomeAssistant) -> None:
    await setup_entry(hass, ["media_player"])
    entry = er.async_get(hass).async_get(ENTITY)
    assert entry.unique_id == "user42_media_player"
    assert entry.has_entity_name
    assert hass.states.get(ENTITY).state == "off"


async def test_state_mapping(hass: HomeAssistant) -> None:
    _, runtime = await setup_entry(hass, ["media_player"])
    push(runtime, now_playing=("idle", {}))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "off"  # nothing to continue

    push(runtime, now_playing=("idle", PLAYING))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "idle"

    push(runtime, now_playing=("playing", PLAYING))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "playing"

    push(runtime, now_playing=("paused", PLAYING))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).state == "paused"


async def test_media_attributes_and_image(hass: HomeAssistant) -> None:
    _, runtime = await setup_entry(hass, ["media_player"])
    push(
        runtime,
        now_playing=("playing", PLAYING),
        player=("playing", PLAYER),
        settings={"target": "living_room"},
    )
    await hass.async_block_till_done()
    attrs = hass.states.get(ENTITY).attributes
    assert attrs["media_title"] == "The Pirate King" and attrs["media_series_title"] == "One Piece"
    assert attrs["media_season"] == "1" and attrs["media_episode"] == "13"
    assert attrs["media_duration"] == 1420
    assert attrs["media_position"] == 860
    assert attrs["media_position_updated_at"].isoformat().startswith("2030-01-15T20:00:05")
    assert attrs["media_content_id"] == "jutsu_tv://anime/onepiece"
    assert attrs["source"] == "Bedroom"  # the TV that plays, not the default one
    assert attrs["source_list"] == ["Living room", "Bedroom"]
    entity = hass.data["media_player"].get_entity(ENTITY)
    assert entity.media_image_url == "https://img.example/banner.jpg"
    assert entity.media_image_remotely_accessible is True

    # only the plain-http proxy URL: the frontend must fetch it through HA
    push(runtime, player=("playing", {**PLAYER, "banner_https": None}))
    await hass.async_block_till_done()
    assert entity.media_image_url == "http://ha.local:8123/poster/onepiece"
    assert entity.media_image_remotely_accessible is False


async def test_source_is_the_default_tv_when_idle(hass: HomeAssistant) -> None:
    _, runtime = await setup_entry(hass, ["media_player"])
    push(runtime, now_playing=("idle", PLAYING), player=("idle", PLAYER), settings={"target": "living_room"})
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).attributes["source"] == "Living room"


async def test_features_and_dynamic_seek(hass: HomeAssistant) -> None:
    _, runtime = await setup_entry(hass, ["media_player"])
    entity = hass.data["media_player"].get_entity(ENTITY)
    push(runtime, now_playing=("playing", PLAYING), player=("playing", {**PLAYER, "supported_features": 0}))
    await hass.async_block_till_done()
    assert entity.supported_features == BASE
    assert hass.states.get(ENTITY).attributes["supported_features"] == BASE

    push(runtime, player=("playing", PLAYER))
    await hass.async_block_till_done()
    assert hass.states.get(ENTITY).attributes["supported_features"] == BASE | F.SEEK


async def test_transport_commands(hass: HomeAssistant) -> None:
    service = FakeService()
    entry, runtime = await setup_entry(hass, ["media_player"], service=service)
    push(runtime, now_playing=("playing", PLAYING), player=("playing", PLAYER))
    await hass.async_block_till_done()

    await call(hass, "media_pause")
    await call(hass, "media_stop")
    await call(hass, "media_next_track")
    await call(hass, "media_previous_track")
    await call(hass, "media_seek", seek_position=95.0)
    await call(hass, "media_play")  # already playing: nothing to do, in particular no restart
    await settle(hass, entry)
    assert service.names() == ["pause", "stop", "next", "prev", "seek"]
    assert service.calls[4][1] == (95,)


async def test_play_resumes_a_paused_episode_and_continues_when_idle(hass: HomeAssistant) -> None:
    service = FakeService()
    entry, runtime = await setup_entry(hass, ["media_player"], service=service)
    push(runtime, now_playing=("paused", PLAYING))
    await hass.async_block_till_done()
    await call(hass, "media_play")
    push(runtime, now_playing=("idle", PLAYING))
    await hass.async_block_till_done()
    await call(hass, "media_play")
    await settle(hass, entry)
    assert service.names() == ["resume", "continue_"]


async def test_select_source(hass: HomeAssistant) -> None:
    service = FakeService()
    entry, runtime = await setup_entry(hass, ["media_player"], service=service)
    push(runtime, now_playing=("idle", PLAYING))
    await hass.async_block_till_done()
    await call(hass, "select_source", source="Bedroom")  # nothing plays: the default TV changes

    push(runtime, now_playing=("playing", PLAYING), player=("playing", PLAYER))
    await hass.async_block_till_done()
    await call(hass, "select_source", source="Living room")  # playing: the episode moves
    await settle(hass, entry)
    assert service.calls == [
        ("set_settings", (), {"target": "bedroom"}),
        ("switch_target", ("living_room",), {}),
    ]

    with pytest.raises(ServiceValidationError):
        entity = hass.data["media_player"].get_entity(ENTITY)
        await entity.async_select_source("Kitchen")


@pytest.mark.parametrize(
    ("media_id", "call_name", "args"),
    [
        ("jutsu_tv://episode/1177", "play_episode", (1177,)),
        ("jutsu_tv://path/onepiece/episode-3.html", "play_episode_path", ("onepiece/episode-3.html",)),
        ("jutsu_tv://anime/onepiece", "play", ("onepiece",)),
        ("One Piece", "play", ("One Piece",)),
    ],
)
async def test_play_media(hass: HomeAssistant, media_id: str, call_name: str, args: tuple) -> None:
    service = FakeService()
    entry, _ = await setup_entry(hass, ["media_player"], service=service)
    await call(hass, "play_media", media_content_type="tvshow", media_content_id=media_id)
    await settle(hass, entry)
    assert service.calls == [(call_name, args, {})]


@pytest.mark.parametrize("media_id", ["jutsu_tv://episode/abc", "jutsu_tv://bogus/1", " "])
async def test_play_media_rejects_what_it_cannot_play(hass: HomeAssistant, media_id: str) -> None:
    await setup_entry(hass, ["media_player"])
    entity = hass.data["media_player"].get_entity(ENTITY)
    with pytest.raises(ServiceValidationError):
        await entity.async_play_media("tvshow", media_id)


async def test_a_refused_start_does_not_fail_the_call(hass: HomeAssistant) -> None:
    """The call returns at once; the outcome is the runtime's to tell on the now-playing sensor."""
    service = FakeService()
    service.reply = Reply(True, "Nothing found for x.", ok=False)
    entry, _ = await setup_entry(hass, ["media_player"], service=service)
    await call(hass, "play_media", media_content_type="tvshow", media_content_id="x")
    await settle(hass, entry)
    assert service.names() == ["play"]


class SlowService(FakeService):
    """A service whose starts wait until the test lets them go (waking a TV takes tens of seconds)."""

    def __init__(self) -> None:
        super().__init__()
        self.release = asyncio.Event()
        self.started = 0

    async def start_request(self, request):
        self.started += 1
        await self.release.wait()
        return await request


@pytest.mark.parametrize(
    ("service_name", "data"),
    [
        ("media_next_track", {}),
        ("media_previous_track", {}),
        ("media_play", {}),
        ("play_media", {"media_content_type": "tvshow", "media_content_id": "One Piece"}),
        ("select_source", {"source": "Living room"}),
    ],
)
async def test_starts_return_at_once_and_finish_in_the_background(
    hass: HomeAssistant, service_name: str, data: dict
) -> None:
    service = SlowService()
    entry, runtime = await setup_entry(hass, ["media_player"], service=service)
    playing = service_name != "media_play"
    push(
        runtime,
        now_playing=("playing" if playing else "idle", PLAYING),
        player=("playing", PLAYER),
    )
    await hass.async_block_till_done()
    await asyncio.wait_for(call(hass, service_name, **data), timeout=2)  # does not wait for the start
    await asyncio.sleep(0)
    assert service.started == 1
    assert service.calls == []  # still running
    service.release.set()
    await settle(hass, entry)
    assert len(service.calls) == 1


async def test_a_start_is_cancelled_when_the_entry_unloads(hass: HomeAssistant) -> None:
    service = SlowService()
    entry, runtime = await setup_entry(hass, ["media_player"], service=service)
    push(runtime, now_playing=("playing", PLAYING), player=("playing", PLAYER))
    await hass.async_block_till_done()
    await call(hass, "media_next_track")
    await asyncio.sleep(0)
    (task,) = entry._background_tasks
    await entry._async_process_on_unload(hass)
    assert task.cancelled()


async def test_validation_errors_are_translatable(hass: HomeAssistant) -> None:
    await setup_entry(hass, ["media_player", "select"])
    entity = hass.data["media_player"].get_entity(ENTITY)
    for coro, key in (
        (entity.async_select_source("Kitchen"), "unknown_tv"),
        (entity.async_play_media("tvshow", "jutsu_tv://bogus/1"), "cannot_play"),
        (entity.async_play_media("tvshow", " "), "nothing_to_play"),
        (
            hass.data["select"].get_entity("select.jutsu_tv_default_tv").async_select_option("Kitchen"),
            "unknown_tv",
        ),
    ):
        with pytest.raises(ServiceValidationError) as raised:
            await coro
        assert raised.value.translation_domain == DOMAIN
        assert raised.value.translation_key == key


async def test_browse_media(hass: HomeAssistant) -> None:
    _, runtime = await setup_entry(hass, ["media_player"])
    push(
        runtime,
        library=(
            "2",
            {
                "queue": [
                    {"slug": "a", "title": "A", "episode_path": "a/episode-1.html", "episode_label": "ep 1"},
                ],
                "items": [
                    {"slug": "a", "title": "A", "poster_https": "https://img/a.jpg"},
                    {"title": "no slug"},
                ],
                "recommendations": [{"slug": "c", "title": "C"}],
            },
        ),
    )
    entity = hass.data["media_player"].get_entity(ENTITY)

    root = await entity.async_browse_media()
    assert [c.title for c in root.children] == ["Queue", "Library", "Recommendations"]
    assert all(c.can_expand and not c.can_play for c in root.children)

    queue = await entity.async_browse_media("tvshow", "jutsu_tv://queue")
    assert [(c.title, c.media_content_id, c.can_play) for c in queue.children] == [
        ("A · ep 1", "jutsu_tv://path/a/episode-1.html", True)
    ]
    library = await entity.async_browse_media("tvshow", "jutsu_tv://library")
    assert [(c.media_content_id, c.thumbnail) for c in library.children] == [
        ("jutsu_tv://anime/a", "https://img/a.jpg")
    ]
    recs = await entity.async_browse_media("tvshow", "jutsu_tv://recommendations")
    assert [c.media_content_id for c in recs.children] == ["jutsu_tv://anime/c"]

    with pytest.raises(BrowseError):
        await entity.async_browse_media("tvshow", "jutsu_tv://nowhere")


async def test_browse_titles_follow_the_language(hass: HomeAssistant) -> None:
    await setup_entry(hass, ["media_player"])
    hass.config.language = "ru"
    root = await hass.data["media_player"].get_entity(ENTITY).async_browse_media()
    assert [c.title for c in root.children] == ["На очереди", "Библиотека", "Рекомендации"]


async def test_search_media(hass: HomeAssistant) -> None:
    service = FakeService()
    service.search_items = [
        {"slug": "naruto", "title": "Naruto", "poster": "http://p/n"},
        {"title": "broken"},
    ]
    await setup_entry(hass, ["media_player"], service=service)
    result = await hass.services.async_call(
        "media_player",
        "search_media",
        {"entity_id": ENTITY, "search_query": "naru"},
        blocking=True,
        return_response=True,
    )
    assert service.calls == [("library_search", ("naru",), {})]
    items = result[ENTITY].result
    assert [(i.title, i.media_content_id) for i in items] == [("Naruto", "jutsu_tv://anime/naruto")]


async def test_an_episode_in_the_tv_app_is_shown_not_driven(hass: HomeAssistant) -> None:
    """The TV's Jutsu app plays it: state and position come from the app, the transport buttons are gone."""
    _, runtime = await setup_entry(hass, ["media_player"])
    push(runtime, now_playing=("playing", PLAYING), player=("playing", {**PLAYER, "via": "app"}))
    await hass.async_block_till_done()
    st = hass.states.get(ENTITY)
    features = F(st.attributes["supported_features"])
    assert st.state == "playing" and st.attributes["media_position"] == 860
    assert not features & (F.PAUSE | F.STOP | F.NEXT_TRACK | F.PREVIOUS_TRACK | F.SEEK)
    assert features & F.PLAY_MEDIA and features & F.BROWSE_MEDIA
