"""The library page's search field — local catalogue + jut.su quick search pushed into
the search results sensor."""

from __future__ import annotations

from custom_components.jutsu_tv.core.service import Service
from custom_components.jutsu_tv.fakes import FakeNotifier, FakeSite


async def test_search_pushes_local_matches_then_site_matches(
    service: Service, site: FakeSite, notifier: FakeNotifier
) -> None:
    entity = "search_results"
    await service.repo.upsert_anime(next(a for a in site.catalogue if a.slug == "onepiece"))
    await service.repo.add_follow("onepiece")
    result = await service.library_search("  ван  ПИС ")
    assert result["q"] == "ван ПИС"
    assert [(i["slug"], i["source"]) for i in result["items"]] == [("onepiece", "local")]
    assert result["items"][0]["following"] is True and result["items"][0]["poster"].endswith(
        "/poster/onepiece"
    )
    payload = notifier.states[-1]["entities"][entity]
    assert payload["state"] == 1 and payload["attributes"]["query"] == "ван ПИС"
    assert ("search", "ван ПИС") in site.calls  # jut.su's quick search is asked as well

    result = await service.library_search("наруто")  # not in the catalogue yet: the site answers
    assert [(i["slug"], i["source"]) for i in result["items"]] == [("naruto", "site")]
    assert await service.repo.get_anime("naruto", with_episodes=False) is not None  # kept, like /search does
    assert service.proxy.image_url("naruto") == "https://example.invalid/naruto.jpg"
    again = await service.library_search("наруто")
    assert [(i["slug"], i["source"]) for i in again["items"]] == [("naruto", "local")]  # now a local match


async def test_search_dedupes_and_survives_site_errors(service: Service, site: FakeSite) -> None:
    for a in site.catalogue:
        await service.repo.upsert_anime(a)
    both = await service.library_search("ван")
    assert [i["slug"] for i in both["items"]] == ["onepiece"]  # a local and a site hit count once
    site.down = True
    degraded = await service.library_search("фрирен")
    assert [(i["slug"], i["source"]) for i in degraded["items"]] == [("frieren", "local")]


async def test_short_or_empty_query_clears_the_results(
    service: Service, notifier: FakeNotifier, site: FakeSite
) -> None:
    entity = "search_results"
    for q in ("", " ", "в"):
        result = await service.library_search(q)
        assert result["items"] == []
        assert notifier.states[-1]["entities"][entity]["attributes"]["items"] == []
    assert not any(c[0] == "search" for c in site.calls)
    assert await service.repo.get_setting("ui.search_query") == "в"  # the last text is kept for a restart
