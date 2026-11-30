"""The ``player`` state payload, ``position_updated_at``, «продолжи» on a paused episode, and the panel's episode
browser (``select_anime`` → the ``selected_anime`` state)."""

from __future__ import annotations

from datetime import datetime

from custom_components.jutsu_tv.core.service import Service, selected_payload
from custom_components.jutsu_tv.fakes import FakeClock, FakeNotifier, FakeSite
from custom_components.jutsu_tv.tracker.session import State

PLAYER = "player"
SELECTED = "selected_anime"


def last_entity(notifier: FakeNotifier, entity: str) -> dict:
    return next(s["entities"][entity] for s in reversed(notifier.states) if entity in s.get("entities", {}))


async def test_player_entity_off_playing_paused_idle(
    service: Service, clock: FakeClock, notifier: FakeNotifier
) -> None:
    assert last_entity(notifier, PLAYER) == {"state": "off", "attributes": {"supported_features": 0}}
    await clock.drive(service.play("onepiece"))
    clock.advance(30)
    await service.push_state()
    player = last_entity(notifier, PLAYER)
    attrs = player["attributes"]
    ep = service.tracker.session.episode
    # Home Assistant's TV-show fields: the episode (its title, else its label), the show, season and number
    assert player["state"] == "playing" and attrs["media_series_title"] == "Ван Пис"
    assert attrs["media_title"] == (ep.title or service.ep_label(ep))
    assert attrs["media_episode"] == str(ep.number) and attrs["media_artist"] == service.ep_label(ep)
    # SEEK (2) while the running player can jump: the media player's progress bar becomes draggable
    assert attrs["media_content_type"] == "tvshow" and attrs["supported_features"] == 2
    np = last_entity(notifier, "now_playing")["attributes"]
    assert np["position_updated_at"] == attrs.get("media_position_updated_at", np["position_updated_at"])
    # the poll time is on the monotonic clock: the ISO time is that poll, not "now"
    polled = datetime.fromisoformat(np["position_updated_at"])
    assert polled <= service._wall()
    r = await service.pause()
    assert r.ok and last_entity(notifier, PLAYER)["state"] == "paused"
    # «продолжи» / the media player's ▶ on a paused episode resumes it in place (no reopen)
    dlna = service.targets["living_room"].players[0]
    opens = [c for c in dlna.calls if c[0] == "open"]
    r = await clock.drive(service.continue_())
    assert r.ok and service.tracker.state is State.PLAYING
    assert [c for c in dlna.calls if c[0] == "open"] == opens and ("resume", None) in dlna.calls
    await service.stop()
    await service.push_state()
    idle = last_entity(notifier, PLAYER)
    assert idle["state"] == "idle" and idle["attributes"]["media_series_title"] == "Ван Пис"
    np = last_entity(notifier, "now_playing")
    assert np["state"] == "idle" and np["attributes"]["anime"] == "Ван Пис"
    assert "position_updated_at" in np["attributes"]


def test_selected_payload_is_compact() -> None:
    view = {
        "slug": "onepiece", "title": "Ван Пис", "poster": "p", "banner": "b", "following": True, "count": 3,
        "watched": 1, "current": {"episode_id": 2, "episode_label": "2 серия", "progress_pct": 40},
        "seasons": [
            {"key": "a0", "label": "Ист Блю", "kind": "arc", "episodes": [
                {"id": 1, "number": 1, "label": "1 серия", "watched": True, "progress_pct": 100, "current": False},
                {"id": 2, "number": 2, "label": "2 серия", "watched": False, "progress_pct": 40, "current": True},
            ]},
            {"key": "f", "label": "Фильмы", "kind": "films", "episodes": [
                {"id": 9, "number": 1, "label": "фильм 1", "watched": False, "progress_pct": 0, "current": False},
            ]},
        ],
    }  # fmt: skip
    out = selected_payload(view)
    assert out["state"] == "onepiece"
    seasons = out["attributes"]["seasons"]
    assert seasons[0]["episodes"] == [
        {"id": 1, "number": 1, "watched": True},
        {"id": 2, "number": 2, "current": True, "progress_pct": 40},
    ]
    assert seasons[1]["episodes"] == [{"id": 9, "number": 1, "label": "фильм 1"}]
    assert out["attributes"]["title"] == "Ван Пис" and out["attributes"]["current"]["episode_id"] == 2
    assert selected_payload(None) == {"state": "", "attributes": {"slug": "", "seasons": []}}


async def test_select_anime_pushes_the_episode_browser(
    service: Service, notifier: FakeNotifier, site: FakeSite, clock: FakeClock
) -> None:
    r = await service.select_anime("frieren")  # not stored yet: fetched from the site once
    assert r == {"ok": True, "slug": "frieren"}
    sel = last_entity(notifier, SELECTED)
    assert sel["state"] == "frieren" and [s["label"] for s in sel["attributes"]["seasons"]] == [
        "1 сезон",
        "2 сезон",
    ]
    assert await service.repo.get_setting("library.selected") == "frieren"
    assert "frieren" in await service.repo.get_sync_state()  # first open reads the page once (marks, arcs)
    assert (await service.select_anime("Bad Slug!")) == {
        "ok": False,
        "slug": "Bad Slug!",
        "error": "bad slug",
    }
    # the library push re-sends the browser only when its episodes changed
    pushes = sum(SELECTED in s.get("entities", {}) for s in notifier.states)
    await service.push_library()
    assert sum(SELECTED in s.get("entities", {}) for s in notifier.states) == pushes
    anime = next(a for a in site.catalogue if a.slug == "frieren")
    await service.repo.mark_watched(anime.episodes()[0].id)
    await service.push_library()
    sel = last_entity(notifier, SELECTED)
    assert sel["attributes"]["seasons"][0]["episodes"][0].get("watched") is True
    # close
    assert await service.select_anime("") == {"ok": True, "slug": ""}
    assert last_entity(notifier, SELECTED)["state"] == "" and service._selected_slug is None


async def test_a_card_that_cannot_be_opened_says_so(service: Service, notifier: FakeNotifier) -> None:
    """The panel opens the sheet at once and waits for its slug in the sensor; when the page cannot be read (the
    /naruuto/ hub before its parser, a site error) the sensor carries the slug and an error line, or the sheet
    shows «Загружаю карточку…» forever. The card selected before is closed, so no library push restores it."""
    await service.select_anime("frieren")
    assert (await service.select_anime("no-such-anime"))["ok"] is False
    sel = last_entity(notifier, SELECTED)
    assert sel["state"] == "no-such-anime" and sel["attributes"]["error"].startswith("Не получилось открыть")
    assert service._selected_slug is None and await service.repo.get_setting("library.selected") == ""
    await service.push_library()
    assert last_entity(notifier, SELECTED)["state"] == "no-such-anime"


async def test_selected_slug_survives_a_restart(service: Service, repo, notifier) -> None:
    await service.select_anime("naruto")
    service._selected_slug = None
    await service.start()
    assert service._selected_slug == "naruto"
