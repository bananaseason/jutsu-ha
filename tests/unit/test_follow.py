from __future__ import annotations

import pytest

from custom_components.jutsu_tv.core.models import Anime
from custom_components.jutsu_tv.jutsu import catalog, follow
from custom_components.jutsu_tv.jutsu.client import ParseError
from tests.unit.conftest import FakeTransport, fixture_text


async def test_newest_episode_with_id(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/oneepiece/"] = fixture_text("anime_oneepiece.html")
    fake_site.routes["/oneepiece/episode-1180.html"] = fixture_text(
        "episode_oneepiece_1_anonymous.html"
    ).replace('pview_id = "685"', 'pview_id = "99999"')
    client = make_client(min_interval_s=0)
    newest = await follow.newest_episode(client, "oneepiece")
    assert newest.path == "oneepiece/episode-1180.html" and newest.number == 1180
    assert newest.pview_id == "99999" and newest.category == "3"
    assert fake_site.paths() == ["/oneepiece/", "/oneepiece/episode-1180.html"]
    listed = await follow.newest_episode(client, "oneepiece", with_id=False)
    assert listed.pview_id is None and len(fake_site.paths()) == 3


async def test_newest_episode_without_episodes(fake_site: FakeTransport, make_client) -> None:
    fake_site.routes["/x/"] = '<meta itemprop="name" content="X">' + catalog.site.EPISODE_LIST_START + "x"
    with pytest.raises(ParseError):
        await follow.newest_episode(make_client(min_interval_s=0), "x")


def test_pure_helpers() -> None:
    aot = catalog.parse_anime_page(fixture_text("anime_shingekii-no-kyojin.html"), "shingekii-no-kyojin")
    newest = follow.newest_in(aot)
    assert newest and newest.path == "shingekii-no-kyojin/season-4/episode-30.html"
    assert follow.newest_in(Anime(slug="e", title_ru="E")) is None
    after = follow.episodes_after(aot, "shingekii-no-kyojin/season-4/episode-28.html")
    assert [ep.number for ep in after] == [29, 30]
    assert follow.episodes_after(aot, None) == aot.episodes()
    assert follow.episodes_after(aot, "unknown/path") == aot.episodes()
    assert follow.episodes_after(aot, newest.path) == []
