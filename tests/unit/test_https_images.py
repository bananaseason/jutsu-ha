"""every pushed anime carries ``poster_https`` / ``banner_https`` (the upstream artwork) for the "Anime" panel."""

from __future__ import annotations

from custom_components.jutsu_tv.artwork.models import Artwork
from custom_components.jutsu_tv.core.models import Anime
from custom_components.jutsu_tv.core.service import HTTPS_REFRESH_S, Service
from custom_components.jutsu_tv.fakes import FakeNotifier

COVER = "https://s4.anilist.co/file/anilistcdn/media/anime/cover/large/bx21.jpg"
BANNER = "https://s4.anilist.co/file/anilistcdn/media/anime/banner/21.jpg"
THUMB = "https://gen.jut.su/uploads/animethumbs/anime_naruto.jpg"


async def test_repo_image_urls_prefers_the_artwork_cache(service: Service) -> None:
    repo = service.repo
    await repo.upsert_anime(Anime(slug="op", title_ru="Ван Пис", poster_url=THUMB))
    await repo.upsert_anime(Anime(slug="nar", title_ru="Наруто", poster_url=THUMB))
    await repo.set_artwork(Artwork("op", COVER, BANNER, "anilist"))
    got = await repo.image_urls(["op", "nar", "nope", "op"])
    assert got["op"] == {"cover": COVER, "banner": BANNER}
    assert got["nar"] == {"cover": THUMB, "banner": None} and "nope" not in got


async def test_with_https_images_fills_attributes_and_lists(service: Service) -> None:
    repo = service.repo
    await repo.upsert_anime(Anime(slug="op", title_ru="Ван Пис", poster_url=THUMB))
    await repo.set_artwork(Artwork("op", COVER, BANNER, "anilist"))
    await repo.upsert_anime(Anime(slug="nar", title_ru="Наруто", poster_url="http://plain/x.jpg"))
    service.proxy.register_artwork("reg", "https://media.kitsu.app/p.jpg", None)
    payload = {
        "entities": {
            "now_playing": {
                "state": "playing",
                "attributes": {"slug": "op", "poster": "http://p"},
            },
            "library": {
                "state": 3,
                "attributes": {
                    "items": [{"slug": "op"}, {"slug": "nar"}],
                    "queue": [{"slug": "reg"}],
                    "recommendations": [],
                    "new_episodes": [{"slug": "unknown"}],
                },
            },
            "login": {"state": "on", "attributes": {"version": "1"}},
        },
        "settings": {"autoplay": True},
    }
    out = await service.with_https_images(payload)
    np = out["entities"]["now_playing"]["attributes"]
    assert (np["poster_https"], np["banner_https"]) == (COVER, BANNER) and np["poster"] == "http://p"
    lib = out["entities"]["library"]["attributes"]
    assert lib["items"][0]["poster_https"] == COVER
    assert "poster_https" not in lib["items"][1]  # a plain-http thumbnail is no use over HTTPS
    assert lib["queue"][0] == {
        "slug": "reg",
        "poster_https": "https://media.kitsu.app/p.jpg",
        "banner_https": "https://media.kitsu.app/p.jpg",  # no banner: the cover stands in
    }
    assert lib["new_episodes"][0] == {"slug": "unknown"}
    assert "poster_https" not in payload["entities"]["now_playing"]["attributes"]  # a copy
    assert out["settings"] == {"autoplay": True}


async def test_pushed_library_carries_https(service: Service, notifier: FakeNotifier) -> None:
    library = "library"
    await service.follow("onepiece")  # a followed anime is in the library
    items = await service.library.items()
    assert items, "the fake library is empty"
    slug = items[0]["slug"]
    await service.repo.set_artwork(Artwork(slug, COVER, BANNER, "anilist"))
    await service.push_library()
    lib = next(s["entities"][library] for s in reversed(notifier.states) if library in s.get("entities", {}))
    item = next(it for it in lib["attributes"]["items"] if it["slug"] == slug)
    assert (item["poster_https"], item["banner_https"]) == (COVER, BANNER)


async def test_playback_push_reads_only_what_was_looked_up(service: Service) -> None:
    await service.repo.upsert_anime(Anime(slug="op", title_ru="Ван Пис", poster_url=THUMB))
    await service.repo.set_artwork(Artwork("op", COVER, BANNER, "anilist"))
    now_playing = {"entities": {"now_playing": {"state": "playing", "attributes": {"slug": "op"}}}}
    cold = await service.with_https_images(now_playing, lookup=False)
    assert "poster_https" not in cold["entities"]["now_playing"]["attributes"]  # no DB on that path
    library = {"entities": {"library": {"attributes": {"items": [{"slug": "op"}]}}}}
    await service.with_https_images(library)  # a background push looks it up and remembers it
    warm = await service.with_https_images(now_playing, lookup=False)
    assert warm["entities"]["now_playing"]["attributes"]["poster_https"] == COVER
    # AniList artwork found later is picked up on the periodic refresh, not on every push
    await service.repo.set_artwork(Artwork("op", COVER + "?v2", BANNER, "anilist"))
    out = await service.with_https_images(library)
    assert out["entities"]["library"]["attributes"]["items"][0]["poster_https"] == COVER
    service._clock.advance(HTTPS_REFRESH_S + 1)
    out = await service.with_https_images(library)
    assert out["entities"]["library"]["attributes"]["items"][0]["poster_https"] == COVER + "?v2"


async def test_a_rematched_cover_is_pushed_at_once(service: Service) -> None:
    """A rematch to another AniList entry of the same title (a 1999 and a 2011 series) stores a new cover: the next
    push carries it, not the remembered one of the old entry until the ``HTTPS_REFRESH_S`` refresh."""
    await service.repo.upsert_anime(Anime(slug="op", title_ru="Ван Пис", poster_url=THUMB))
    await service.repo.set_artwork(Artwork("op", COVER, BANNER, "anilist"))
    library = {"entities": {"library": {"attributes": {"items": [{"slug": "op"}]}}}}
    await service.with_https_images(library)
    await service.repo.set_artwork(Artwork("op", COVER + "?v2", None, "anilist"))
    service._use_artwork("op", COVER + "?v2", None)
    item = (await service.with_https_images(library))["entities"]["library"]["attributes"]["items"][0]
    assert item["poster_https"] == COVER + "?v2" and item["banner_https"] == COVER + "?v2"
