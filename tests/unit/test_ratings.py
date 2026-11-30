"""Ratings end to end: the service fetches AniList scores for library titles that have none and pushes them."""

from __future__ import annotations

import pytest

from custom_components.jutsu_tv.artwork import ArtworkResolver, HttpProviders
from custom_components.jutsu_tv.artwork.models import Artwork
from custom_components.jutsu_tv.core.service import Service
from custom_components.jutsu_tv.fakes import FakeNotifier
from tests.unit.conftest import StepClock
from tests.unit.test_artwork import Api, fixture, ok


@pytest.fixture
def api() -> Api:
    return Api()


async def test_warm_ratings_backfills_cached_rows_and_pushes_the_library(
    service: Service, api: Api, notifier: FakeNotifier
) -> None:
    clock = StepClock()
    service.artwork = ArtworkResolver(
        service.repo,
        providers=HttpProviders(api.client(), per_minute=60, clock=clock, sleep=clock.sleep),
    )
    # frieren was cached by an older release (fresh AniList row, no scores); naruto is a title nobody looked up
    for a in service.site.catalogue:
        await service.repo.upsert_anime(a)
    await service.repo.add_follow("frieren")
    await service.repo.add_follow("naruto")
    await service.repo.set_artwork(Artwork("frieren", "https://old/c.jpg", None, "anilist"))
    api.anilist = [ok(fixture("anilist_frieren.json")), ok({"data": {"Page": {"media": []}}})] + [
        ok({"data": {"Page": {"media": []}}})
    ] * 4
    api.kitsu = [ok({"data": []})] * 6

    looked_up = await service.warm_ratings()
    assert looked_up == 2  # both titles lacked scores
    meta = await service.repo.get_meta("frieren")
    assert meta is not None and meta.rating == 9.1 and "Fantasy" in meta.genres
    assert await service.repo.get_meta("naruto") is None  # AniList had nothing: no row, no fake zero
    before = api.count("graphql.anilist.co")
    assert await service.warm_ratings() == 0  # naruto is still unrated, but its miss is remembered for a week
    assert api.count("graphql.anilist.co") == before
    items = {i["slug"]: i for i in await service.library.items()}
    assert items["frieren"]["rating"] == 9.1 and items["naruto"]["rating"] is None
    await service.artwork.close()


async def test_warm_ratings_without_artwork_does_nothing(service: Service) -> None:
    service.artwork = None
    assert await service.warm_ratings() == 0
