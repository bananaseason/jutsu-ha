"""Filling the on-demand entity states after a start: the catalogue filters, the last catalogue and search texts kept in
the settings (``ui.catalog_query`` / ``ui.search_query``), the open details card. ``Service.restore_ui_state`` runs in the
background at ``start()``; every step stands alone and the page cache answers where it can."""

from __future__ import annotations

import asyncio
import logging
from typing import Any

import pytest

from custom_components.jutsu_tv.core.service import Service
from custom_components.jutsu_tv.fakes import FakeClock, FakeNotifier, FakeSite, simple_match
from custom_components.jutsu_tv.tracker.loop import Tracker
from tests.unit.conftest import legacy_parse

QUERY = "sort=count"
SEARCH = "ван"
RESTORED = {"catalog_filters", "catalog_results", "search_results", "selected_anime"}


def pushed(notifier: FakeNotifier) -> dict[str, dict[str, Any]]:
    """The last payload per key over every push so far."""
    out: dict[str, dict[str, Any]] = {}
    for state in notifier.states:
        out.update(state.get("entities") or {})
    return out


def calls(site: FakeSite, name: str) -> list:
    return [c for c in site.calls if c[0] == name]


async def restored(svc: Service) -> None:
    """Wait for the background ``restore_ui_state`` task(s) ``start()`` spawned."""
    await asyncio.gather(*[t for t in svc._background if t.get_name() == "ui-restore"])


def forget(notifier: FakeNotifier) -> None:
    """What a reload does to the entities: nothing pushed before is there any more."""
    notifier.states.clear()


@pytest.fixture
async def ready(service: Service, notifier: FakeNotifier, site: FakeSite) -> Service:
    """A service with every on-demand state's source set: known filters, an open card, both texts kept."""
    await service.catalog_filters()
    await service.catalog_query(QUERY)
    await service.library_search(SEARCH)
    await service.select_anime("onepiece")
    forget(notifier)
    site.calls.clear()
    return service


# ----------------------------------------------------------------------------- the texts are kept
async def test_the_last_texts_are_kept_in_the_settings(ready: Service) -> None:
    get = ready.repo.get_setting
    assert await get("ui.catalog_query") == QUERY and await get("ui.search_query") == SEARCH
    await ready.library_search("")
    assert await get("ui.search_query") == ""  # clearing the field is remembered too
    assert await get("ui.recommend_query") is None
    await ready.recommend_api("комедия")  # no recommender configured: nothing typed is kept
    assert await get("ui.recommend_query") is None


# ----------------------------------------------------------------------------- the steps
async def test_the_restore_refills_every_on_demand_state(
    ready: Service, notifier: FakeNotifier, site: FakeSite, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO, logger="custom_components.jutsu_tv"):
        await ready.restore_ui_state("test")
    out = pushed(notifier)
    assert set(out) == RESTORED
    assert out["catalog_filters"]["attributes"]["genres"]
    assert out["catalog_results"]["attributes"]["query"] == QUERY and out["catalog_results"]["state"] > 0
    assert out["search_results"]["attributes"]["query"] == SEARCH and out["search_results"]["state"] == 1
    assert out["selected_anime"]["state"] == "onepiece"  # forced: the digest is unchanged since the last push
    line = next(r.getMessage() for r in caplog.records if "event=ui.restore " in r.getMessage())
    assert "reason=test" in line
    assert "pushed=catalog_filters,catalog_results,search_results,selected_anime" in line
    # filters came from memory and the results from the page cache; only jut.su's quick search is asked again
    assert calls(site, "catalog_filters") == [] and calls(site, "browse") == []


async def test_two_triggers_at_once_restore_once(
    ready: Service, notifier: FakeNotifier, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = ready.restore_catalog_filters

    async def slow_filters() -> bool:
        await asyncio.sleep(0)  # the first restore is still running when the second trigger arrives
        return await real()

    monkeypatch.setattr(ready, "restore_catalog_filters", slow_filters)
    await asyncio.gather(ready.restore_ui_state(), ready.restore_ui_state())
    filters = [s for s in notifier.states if "catalog_filters" in s["entities"]]
    assert len(filters) == 1


async def test_empty_texts_are_skipped(
    ready: Service, notifier: FakeNotifier, site: FakeSite, caplog: pytest.LogCaptureFixture
) -> None:
    await ready.repo.set_setting("ui.catalog_query", "  ")
    await ready.repo.set_setting("ui.search_query", "")
    with caplog.at_level(logging.INFO, logger="custom_components.jutsu_tv"):
        await ready.restore_ui_state("test")
    out = pushed(notifier)
    assert "catalog_results" not in out and "search_results" not in out
    assert "catalog_filters" in out and "selected_anime" in out
    assert calls(site, "browse") == [] and calls(site, "search") == []
    assert "skipped=catalog_results,search_results" in caplog.text


async def test_a_failing_step_does_not_stop_the_others(
    ready: Service, notifier: FakeNotifier, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    async def boom(_text: str) -> Any:
        raise RuntimeError("search exploded")

    monkeypatch.setattr(ready, "catalog_query", boom)
    with caplog.at_level(logging.INFO, logger="custom_components.jutsu_tv"):
        await ready.restore_ui_state("test")
    out = pushed(notifier)
    assert {"catalog_filters", "search_results", "selected_anime"} <= set(
        out
    ) and "catalog_results" not in out
    assert "failed=catalog_results" in caplog.text and ready._restoring is False


async def test_filters_are_pushed_from_memory_or_the_store_never_from_the_site(
    ready: Service, notifier: FakeNotifier, site: FakeSite
) -> None:
    await ready.restore_ui_state("test")  # cached in memory
    assert "catalog_filters" in pushed(notifier) and calls(site, "catalog_filters") == []
    forget(notifier)
    ready._cat_filters = ready._cat_filters_at = None  # a restart: only the stored copy is left
    await ready.restore_ui_state("test")
    assert "catalog_filters" in pushed(notifier) and calls(site, "catalog_filters") == []
    forget(notifier)
    ready._cat_filters = ready._cat_filters_at = None
    await ready.repo.set_setting(
        "catalog.filters", None
    )  # nothing known at all: the watcher's read pushes them
    await ready.repo.set_setting(
        "ui.catalog_query", ""
    )  # (the results step would read the filters it browses with)
    await ready.restore_ui_state("test")
    assert "catalog_filters" not in pushed(notifier) and calls(site, "catalog_filters") == []


async def test_results_come_from_the_page_cache_until_it_is_stale(
    ready: Service, notifier: FakeNotifier, site: FakeSite, clock: FakeClock
) -> None:
    await ready.restore_ui_state("test")
    assert calls(site, "browse") == []  # browsed a moment ago for the same text
    clock.now += 3601
    await ready.restore_ui_state("test")
    assert len(calls(site, "browse")) == 1  # the one site request an expired page costs


async def test_a_closed_card_is_not_pushed(ready: Service, notifier: FakeNotifier) -> None:
    await ready.select_anime("")
    forget(notifier)
    await ready.restore_ui_state("test")
    assert "selected_anime" not in pushed(notifier)


# ----------------------------------------------------------------------------- at start
async def test_start_restores_the_states_from_the_settings(
    cfg, repo, targets, site, proxy, clock, wall, caplog: pytest.LogCaptureFixture
) -> None:
    """A reload: the stored filters, the open card and the kept texts are pushed again."""
    onepiece = next(a for a in site.catalogue if a.slug == "onepiece")
    await repo.upsert_anime(onepiece)
    await repo.set_setting("library.selected", "onepiece")
    await repo.set_setting("catalog.filters", {"at": wall().timestamp(), "filters": site.filters.as_dict()})
    await repo.set_setting("ui.catalog_query", QUERY)
    await repo.set_setting("ui.search_query", SEARCH)
    notifier = FakeNotifier()
    svc = Service(
        cfg, repo, None, targets, notifier, site=site, proxy=proxy, parser=legacy_parse,
        matcher=simple_match, clock=clock, wall_clock=wall,
    )  # fmt: skip
    svc.tracker = Tracker(svc.rules, svc, clock=clock, sleep=clock.sleep)
    with caplog.at_level(logging.INFO, logger="custom_components.jutsu_tv"):
        await svc.start()
        await restored(svc)
    try:
        out = pushed(notifier)
        assert out["catalog_filters"]["attributes"]["genres"]
        assert out["catalog_results"]["attributes"]["query"] == QUERY
        assert out["search_results"]["attributes"]["query"] == SEARCH
        assert out["selected_anime"]["state"] == "onepiece"
        assert "reason=start" in caplog.text
        assert calls(site, "catalog_filters") == []  # the stored copy covers it
    finally:
        await svc.shutdown()


async def test_the_restore_does_not_run_on_the_playback_path(ready: Service, notifier: FakeNotifier) -> None:
    await ready.push_state()  # a push never triggers a restore: nothing is created behind the entities' back
    assert not [t for t in ready._background if t.get_name() == "ui-restore"]
    assert not RESTORED & set(pushed(notifier))
