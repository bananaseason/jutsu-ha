"""Artwork: provider parsers on recorded JSON, the matcher, rate limiting / 429 retries, the SQLite cache TTL."""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from custom_components.jutsu_tv.artwork import (
    ArtworkResolver,
    HttpProviders,
    ProviderError,
    RateLimiter,
    best_match,
    queries,
)
from custom_components.jutsu_tv.artwork.match import normalize, score
from custom_components.jutsu_tv.artwork.models import AnimeMeta, Artwork, Candidate
from custom_components.jutsu_tv.artwork.providers import (
    ANILIST_URL,
    KITSU_URL,
    DiscoverQuery,
    clean_description,
    discover_request,
    parse_anilist,
    parse_kitsu,
)
from custom_components.jutsu_tv.core.models import Anime
from custom_components.jutsu_tv.db.repo import Repo
from tests.unit.conftest import StepClock

FIXTURES = Path(__file__).parent / "fixtures" / "artwork"


def fixture(name: str) -> dict:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def one_piece(**kw) -> Anime:
    base = {
        "slug": "oneepiece",
        "title_ru": "Ван Пис",
        "title_en": "One Piece",
        "poster_url": "https://gen.jut.su/uploads/animethumbs/anime_onepiece.jpg",
        "episode_count": 1130,
        "aliases": ["ванпис"],
    }
    base.update(kw)
    return Anime(**base)


# --- parsers + matcher ---------------------------------------------------------------------------------------


def test_parse_anilist_fixture() -> None:
    cands = parse_anilist(fixture("anilist_one_piece.json"))
    assert [c.id for c in cands] == ["21", "141902", "106355"]
    top = cands[0]
    assert top.source == "anilist" and top.rank == 0 and top.episodes is None and top.year == 1999
    assert "Ван Пис" in top.titles and top.cover_url.endswith("bx21-YCDoj1EkAxFn.jpg")
    assert top.banner_url.endswith("21-wf37VakJmZqs.jpg") and top.format == "TV"
    assert cands[2].banner_url is None and cands[2].cover_url.endswith("stampede.jpg")
    assert parse_anilist({}) == [] and parse_anilist({"data": {"Page": {"media": None}}}) == []


def test_parse_anilist_meta_scores_genres_tags_description() -> None:
    top = parse_anilist(fixture("anilist_frieren.json"))[0]
    meta = top.meta
    assert meta is not None and meta.anilist_id == 154587 and meta.rating == 9.1
    assert (meta.average_score, meta.mean_score, meta.popularity) == (91, 90, 412345)
    assert (
        meta.genres == ["Adventure", "Drama", "Fantasy"] and meta.episodes == 28 and meta.season_year == 2023
    )
    assert meta.status == "FINISHED"
    assert meta.tag_names() == ["Elf", "Travel", "Female Protagonist"]  # spoiler tag dropped, best rank first
    assert meta.tag_names(min_rank=85) == ["Elf"]
    assert "<br>" not in meta.description and meta.description.startswith("The demon king has been defeated")
    onep = parse_anilist(fixture("anilist_one_piece.json"))
    assert onep[0].meta.rating == 8.8 and onep[1].meta.rating is None  # old shape: no scores at all
    assert onep[1].meta.genres == [] and onep[1].meta.description == ""


def test_meta_rating_falls_back_to_mean_score_and_descriptions_are_short() -> None:
    assert AnimeMeta(average_score=None, mean_score=74).rating == 7.4
    assert AnimeMeta().rating is None
    long = "слово " * 200
    cut = clean_description(long)
    assert len(cut) <= 321 and cut.endswith("…") and "  " not in cut
    assert clean_description("a<br/>b <i>c</i>") == "a b c" and clean_description(None) == ""


def test_discover_request_includes_only_the_filters_that_are_set() -> None:
    plain = discover_request(DiscoverQuery())
    assert "genre_in" not in plain["query"] and "tag_in" not in plain["query"]
    assert (
        "sort: [SCORE_DESC, POPULARITY_DESC]" in plain["query"]
        and 'genre_not_in: ["Hentai"]' in plain["query"]
    )
    assert plain["variables"]["page"] == 1 and plain["variables"]["perPage"] == 25
    full = discover_request(DiscoverQuery(["Comedy"], ["Isekai"], 75, 2023, 2024, 1, 13), page=2)
    assert full["variables"] == {
        "page": 2,
        "perPage": 25,
        "formats": ["TV", "TV_SHORT", "ONA"],
        "genres": ["Comedy"],
        "tags": ["Isekai"],
        "minScore": 75,
        "after": 20230000,
        "before": 20241232,
        "epsMin": 0,
        "epsMax": 14,
    }
    for arg in ("genre_in: $genres", "tag_in: $tags", "averageScore_greater: $minScore",
                "startDate_greater: $after", "startDate_lesser: $before", "episodes_greater: $epsMin",
                "episodes_lesser: $epsMax"):  # fmt: skip
        assert arg in full["query"]
    assert "averageScore" in full["query"] and "tags { name rank isMediaSpoiler }" in full["query"]


def test_parse_kitsu_fixture() -> None:
    cands = parse_kitsu(fixture("kitsu_one_piece.json"))
    assert [c.id for c in cands] == ["12", "44120"]
    top = cands[0]
    assert top.source == "kitsu" and top.year == 1999 and top.episodes is None and top.format == "TV"
    assert top.cover_url.endswith("poster_images/12/original.png")
    assert top.banner_url.endswith("cover_images/12/original.png")
    assert "ワンピース" in top.titles and "OP" in top.titles
    assert cands[1].banner_url is None and cands[1].episodes == 1
    assert parse_kitsu({}) == []


def test_normalize_and_queries() -> None:
    assert normalize("  ONE PIECE: Film — Red!  ") == "one piece film red"
    assert normalize("Ёлки") == normalize("елки")
    anime = one_piece(aliases=["ванпис", "one piece", "ONE  PIECE", ""])
    assert queries(anime) == ["One Piece", "Ван Пис", "ванпис"]
    assert queries(Anime(slug="x", title_ru="Наруто")) == ["Наруто"]


def test_best_match_prefers_the_series_over_its_films() -> None:
    cands = parse_anilist(fixture("anilist_one_piece.json"))
    match = best_match(one_piece(), cands)
    assert match is not None
    cand, s = match
    assert cand.id == "21" and s >= 95
    # the films would also score high on title alone; the episode count and rank keep them below
    film = next(c for c in cands if c.id == "141902")
    assert score(one_piece(), film) < score(one_piece(), cand)


def test_best_match_uses_russian_synonyms_when_no_english_title() -> None:
    cands = parse_anilist(fixture("anilist_one_piece.json"))
    anime = one_piece(title_en=None, aliases=[])
    match = best_match(anime, cands)
    assert match is not None and match[0].id == "21"


def test_best_match_rejects_unrelated_and_coverless() -> None:
    cands = parse_anilist(fixture("anilist_one_piece.json"))
    naruto = Anime(slug="naruto", title_ru="Наруто", title_en="Naruto", episode_count=220)
    assert best_match(naruto, cands) is None
    no_cover = [Candidate("anilist", "1", titles=["One Piece"], cover_url=None)]
    assert best_match(one_piece(), no_cover) is None
    assert best_match(one_piece(), []) is None


def test_best_match_frieren_english_title_differs_from_romaji() -> None:
    cands = parse_anilist(fixture("anilist_frieren.json"))
    anime = Anime(
        slug="frieren",
        title_ru="Провожающая в последний путь Фрирен",
        title_en="Sousou no Frieren",
        episode_count=28,
    )
    match = best_match(anime, cands)
    assert match is not None and match[0].id == "154587" and match[1] >= 95


# --- HTTP providers: rate limit + retries ------------------------------------------------------------------------


class Api:
    """httpx.MockTransport for both APIs; scripted responses per provider, records requests."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.anilist: list[Callable[[httpx.Request], httpx.Response]] = []
        self.kitsu: list[Callable[[httpx.Request], httpx.Response]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        queue = self.anilist if request.url.host == "graphql.anilist.co" else self.kitsu
        if not queue:
            return httpx.Response(404, json={"error": "unscripted"})
        step = queue.pop(0)
        return step(request)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self.handler))

    def count(self, host: str) -> int:
        return sum(1 for r in self.requests if r.url.host == host)


def ok(payload: dict) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _req: httpx.Response(200, json=payload)


def by_id(payload: dict, index: int = 0) -> Callable[[httpx.Request], httpx.Response]:
    """The answer to ``Media(id: ...)``: one entry of a recorded ``Page.media`` list."""
    media = payload["data"]["Page"]["media"][index]
    return lambda _req: httpx.Response(200, json={"data": {"Media": media}})


def status(code: int, **headers: str) -> Callable[[httpx.Request], httpx.Response]:
    return lambda _req: httpx.Response(code, headers=headers, json={})


@pytest.fixture
def api() -> Api:
    return Api()


@pytest.fixture
def providers(api: Api, step_clock: StepClock) -> HttpProviders:
    return HttpProviders(api.client(), per_minute=30, clock=step_clock, sleep=step_clock.sleep)


async def test_rate_limiter_spaces_requests(step_clock: StepClock) -> None:
    limiter = RateLimiter(30, clock=step_clock, sleep=step_clock.sleep)
    await limiter.wait()
    assert step_clock.sleeps == []
    await limiter.wait()
    assert step_clock.sleeps == [2.0]  # 60 / 30
    step_clock.now += 10
    await limiter.wait()
    assert step_clock.sleeps == [2.0]  # enough time passed, no sleep
    assert RateLimiter(0).interval == 0.0


async def test_anilist_request_shape_and_retry_on_429(api: Api, providers: HttpProviders, step_clock) -> None:
    api.anilist = [status(429, **{"Retry-After": "3"}), ok(fixture("anilist_one_piece.json"))]
    cands = await providers.anilist("One Piece")
    assert [c.id for c in cands][:1] == ["21"]
    assert api.count("graphql.anilist.co") == 2 and 3.0 in step_clock.sleeps
    body = json.loads(api.requests[0].content)
    assert body["variables"] == {"search": "One Piece", "perPage": 8} and "media(search:" in body["query"]
    assert api.requests[0].method == "POST"


async def test_discover_pages_are_rate_limited_and_stop_when_the_last_page_is_reached(
    api: Api, providers: HttpProviders, step_clock
) -> None:
    api.anilist = [
        ok(fixture("anilist_discover_isekai.json")),
        ok(fixture("anilist_discover_isekai_p2.json")),
    ]
    cands = await providers.discover(DiscoverQuery(tags=["Isekai"], min_score=70))
    assert len(cands) == 9 and [c.rank for c in cands] == list(range(9))  # ranks run over both pages
    assert cands[0].id == "108632" and cands[0].meta.rating == 8.6 and cands[8].id == "97940"
    assert api.count("graphql.anilist.co") == 2 and step_clock.sleeps == [2.0]  # 30 requests/min
    pages = [json.loads(r.content)["variables"]["page"] for r in api.requests]
    assert pages == [1, 2]
    # a single-page answer does not ask for more; a failing second page keeps the first
    api.anilist = [ok(fixture("anilist_discover_isekai_p2.json"))]
    assert len(await providers.discover(DiscoverQuery())) == 3 and api.count("graphql.anilist.co") == 3
    api.anilist = [ok(fixture("anilist_discover_isekai.json")), status(500)]
    assert len(await providers.discover(DiscoverQuery())) == 6
    api.anilist = [status(500)]
    with pytest.raises(ProviderError):
        await providers.discover(DiscoverQuery())


async def test_anilist_gives_up_after_retries_and_errors(api: Api, providers: HttpProviders) -> None:
    api.anilist = [status(429), status(429), status(429)]
    with pytest.raises(ProviderError, match="rate limited"):
        await providers.anilist("x")
    api.anilist = [status(500)]
    with pytest.raises(ProviderError, match="status 500"):
        await providers.anilist("x")
    api.anilist = [lambda _r: httpx.Response(200, content=b"not json")]
    with pytest.raises(ProviderError, match="invalid JSON"):
        await providers.anilist("x")

    def boom(_r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    api.anilist = [boom]
    with pytest.raises(ProviderError, match="ConnectError"):
        await providers.anilist("x")
    with pytest.raises(ProviderError, match="unknown artwork provider"):
        await providers.fetch("imdb", "x")


async def test_kitsu_request_shape(api: Api, providers: HttpProviders) -> None:
    api.kitsu = [ok(fixture("kitsu_one_piece.json"))]
    cands = await providers.kitsu("One Piece")
    assert cands[0].id == "12"
    req = api.requests[0]
    assert req.method == "GET" and req.url.host == "kitsu.io" and req.url.path == "/api/edge/anime"
    assert req.url.params["filter[text]"] == "One Piece" and req.url.params["page[limit]"] == "8"
    assert req.headers["Accept"] == "application/vnd.api+json"
    assert ANILIST_URL.startswith("https://") and KITSU_URL.startswith("https://")


async def test_providers_own_client_lifecycle() -> None:
    p = HttpProviders()
    client = p.client()
    assert client is p.client() and not client.is_closed
    await p.close()
    assert client.is_closed


# --- resolver + cache ----------------------------------------------------------------------------------------------


class Now:
    def __init__(self) -> None:
        self.value = datetime(2030, 1, 15, 12, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.value


@pytest.fixture
def now() -> Now:
    return Now()


@pytest.fixture
async def store(now: Now):
    repo = await Repo.open(":memory:", clock=now)
    yield repo
    await repo.close()


def make_resolver(store: Repo, providers: HttpProviders, now: Now, **kw) -> ArtworkResolver:
    kw.setdefault("cache_days", 30)
    return ArtworkResolver(store, providers=providers, now=now, **kw)


async def test_resolver_anilist_then_cache_then_ttl(api: Api, providers, store, now) -> None:
    api.anilist = [ok(fixture("anilist_one_piece.json")), by_id(fixture("anilist_one_piece.json"))]
    resolver = make_resolver(store, providers, now)
    art = await resolver.resolve(one_piece())
    assert art.source == "anilist" and art.banner_url.endswith("21-wf37VakJmZqs.jpg")
    assert art.hero_url == art.banner_url and art.fetched_at == "2030-01-15T12:00:00+00:00"
    assert api.count("graphql.anilist.co") == 1
    again = await resolver.resolve(one_piece())
    assert again == art and api.count("graphql.anilist.co") == 1  # cache hit
    assert (await store.get_artwork("oneepiece")).cover_url == art.cover_url
    now.value += timedelta(days=31)
    refreshed = await resolver.resolve(one_piece())  # the stored match is refreshed by id, no new search
    assert refreshed.fetched_at.startswith("2030-02-15") and api.count("graphql.anilist.co") == 2
    assert refreshed.strategy == "cached" and refreshed.meta.anilist_id == 21
    await resolver.close()


async def test_resolver_falls_back_to_kitsu_then_jutsu(api: Api, providers, store, now) -> None:
    api.anilist = [status(503), status(503)]
    api.kitsu = [ok(fixture("kitsu_one_piece.json"))]
    resolver = make_resolver(store, providers, now)
    art = await resolver.resolve(one_piece())
    assert art.source == "kitsu" and art.cover_url.endswith("poster_images/12/original.png")
    assert art.banner_url.endswith("cover_images/12/original.png")
    # nothing matches anywhere (no provider error) -> jut.su thumbnail, cached as a miss
    api.anilist = [ok({"data": {"Page": {"media": []}}}), ok({"data": {"Page": {"media": []}}})]
    api.kitsu = [ok({"data": []}), ok({"data": []})]
    naruto = Anime(slug="naruto", title_ru="Наруто", title_en="Naruto", poster_url="https://j/naruto.jpg")
    art = await resolver.resolve(naruto)
    assert art.source == "jutsu" and art.cover_url == "https://j/naruto.jpg" and art.banner_url is None
    assert (await store.get_artwork("naruto")).source == "jutsu"
    assert api.count("graphql.anilist.co") == 3 and api.count("kitsu.io") == 3  # 2 queries each for the miss


async def test_resolver_errors_everywhere_returns_uncached_fallback_or_stale(api, providers, store, now):
    api.anilist = [status(500), status(500)]
    api.kitsu = [status(500), status(500)]
    resolver = make_resolver(store, providers, now)
    art = await resolver.resolve(one_piece())
    assert art.source == "jutsu" and art.fetched_at is None
    assert await store.get_artwork("oneepiece") is None  # not cached: retried next time
    stale = await store.set_artwork(
        Artwork("oneepiece", "https://old/cover.jpg", "https://old/b.jpg", "anilist")
    )
    now.value += timedelta(days=40)
    api.anilist = [status(500), status(500)]
    api.kitsu = [status(500), status(500)]
    art = await resolver.resolve(one_piece())
    assert art == stale  # stale beats the thumbnail while the providers are down


async def test_resolver_provider_order_and_force(api: Api, providers, store, now) -> None:
    resolver = make_resolver(store, providers, now, provider_order=["jutsu", "anilist"])
    art = await resolver.resolve(one_piece())
    assert art.source == "jutsu" and api.requests == [] and art.fetched_at  # cached: a deliberate choice
    api.kitsu = [ok(fixture("kitsu_one_piece.json"))]
    resolver = make_resolver(store, providers, now, provider_order=["kitsu"])
    assert (await resolver.resolve(one_piece())).source == "jutsu"  # fresh cache wins
    assert (await resolver.resolve(one_piece(), force=True)).source == "kitsu"
    api.anilist = [status(500)]
    now.value += timedelta(days=31)
    resolver = make_resolver(store, providers, now, provider_order=["anilist", "jutsu"])
    art = await resolver.resolve(one_piece())
    assert art.source == "kitsu" and art.fetched_at.startswith("2030-01-15")  # stale row kept after an error
    assert ArtworkResolver(store, providers=providers, provider_order=[]).order == (
        "anilist",
        "kitsu",
        "jutsu",
    )


async def test_resolve_slug_uses_cache_then_lookup(api: Api, providers, store, now) -> None:
    looked: list[str] = []

    async def lookup(slug: str) -> Anime | None:
        looked.append(slug)
        return one_piece() if slug == "oneepiece" else None

    api.anilist = [ok(fixture("anilist_one_piece.json"))]
    resolver = make_resolver(store, providers, now, lookup=lookup)
    assert await resolver.resolve_slug("nope") is None and looked == ["nope"]
    art = await resolver.resolve_slug("oneepiece")
    assert art is not None and art.source == "anilist" and looked == ["nope", "oneepiece"]
    assert (await resolver.resolve_slug("oneepiece")) == art and looked == ["nope", "oneepiece"]  # cache

    async def broken(slug: str) -> Anime | None:
        raise RuntimeError("site down")

    resolver = make_resolver(store, providers, now, lookup=broken)
    now.value += timedelta(days=60)
    assert (await resolver.resolve_slug("oneepiece")) == art  # stale row still served
    assert await ArtworkResolver(store, providers=providers, now=now).resolve_slug("other") is None


def test_is_fresh_edge_cases(store, now) -> None:
    resolver = ArtworkResolver(store, providers=HttpProviders(), now=now, cache_days=1)
    assert not resolver.is_fresh(Artwork("a", "c", fetched_at=None))
    assert not resolver.is_fresh(Artwork("a", "c", fetched_at="garbage"))
    assert resolver.is_fresh(Artwork("a", "c", fetched_at="2030-01-15T11:00:00"))  # naive = UTC
    assert not resolver.is_fresh(Artwork("a", "c", fetched_at="2030-01-14T11:00:00+00:00"))


# --- ratings in the cache -------------------------------------------------------------------------------------------


async def test_resolver_stores_scores_with_the_artwork_row(api: Api, providers, store, now) -> None:
    api.anilist = [ok(fixture("anilist_one_piece.json"))]
    resolver = make_resolver(store, providers, now)
    art = await resolver.resolve(one_piece())
    assert art.meta is not None and art.meta.rating == 8.8
    stored = await store.get_meta("oneepiece")
    assert stored is not None and stored.genres[:2] == ["Action", "Adventure"] and stored.anilist_id == 21
    assert stored.fetched_at == "2030-01-15T12:00:00+00:00"
    assert api.count("graphql.anilist.co") == 1  # the scores came with the pictures: no extra request


async def test_fresh_anilist_row_without_scores_is_searched_once_more(
    api: Api, providers, store, now
) -> None:
    # a row cached before migration 4: fresh, from AniList, but no anime_meta
    await store.set_artwork(Artwork("oneepiece", "https://old/c.jpg", "https://old/b.jpg", "anilist"))
    api.anilist = [ok(fixture("anilist_one_piece.json")), ok(fixture("anilist_one_piece.json"))]
    resolver = make_resolver(store, providers, now)
    art = await resolver.resolve(one_piece())
    assert art.meta is not None and art.meta.rating == 8.8 and api.count("graphql.anilist.co") == 1
    again = await resolver.resolve(one_piece())
    assert again.meta is not None and api.count("graphql.anilist.co") == 1  # backfilled: cache hit now
    # AniList down: tried once per process, the old row is served and the API is not hammered
    await store.set_artwork(Artwork("naruto", "https://old/n.jpg", None, "anilist"))
    api.anilist = [status(500)]
    naruto = Anime(slug="naruto", title_ru="Наруто", title_en="Naruto", episode_count=220)
    first = await resolver.resolve(naruto)
    assert first.cover_url == "https://old/n.jpg" and first.meta is None
    before = api.count("graphql.anilist.co")
    await resolver.resolve(naruto)
    assert api.count("graphql.anilist.co") == before


async def test_kitsu_rating_is_kept_as_the_score_and_never_replaces_anilists_meta(
    api: Api, providers, store, now
) -> None:
    top = parse_kitsu(fixture("kitsu_one_piece.json"))[0]
    assert top.meta is not None and top.meta.rating == 8.3 and top.meta.popularity == 91123
    assert top.meta.status == "RELEASING" and top.meta.season_year == 1999 and top.meta.genres == []
    assert top.meta.description.startswith("Gol D. Roger was known")
    assert parse_kitsu(fixture("kitsu_one_piece.json"))[1].meta is None  # no rating at Kitsu: no score
    # AniList is down: the Kitsu match carries its rating to the cache
    api.anilist = [status(503), status(503)]
    api.kitsu = [ok(fixture("kitsu_one_piece.json"))]
    resolver = make_resolver(store, providers, now)
    art = await resolver.resolve(one_piece())
    assert art.source == "kitsu" and (await store.get_meta("oneepiece")).rating == 8.3
    # later AniList answers: its richer entry replaces the Kitsu one ...
    api.anilist = [ok(fixture("anilist_one_piece.json"))]
    await resolver.resolve(one_piece(), force=True)
    assert (await store.get_meta("oneepiece")).genres[:1] == ["Action"]
    # ... and a Kitsu fallback on the next refresh does not wipe the genres again
    api.anilist = [status(503), status(503)]
    api.kitsu = [ok(fixture("kitsu_one_piece.json"))]
    await resolver.resolve(one_piece(), force=True)
    kept = await store.get_meta("oneepiece")
    assert kept.anilist_id == 21 and kept.genres[:1] == ["Action"] and kept.rating == 8.8


async def test_fresh_kitsu_row_without_a_rating_is_searched_once_more(
    api: Api, providers, store, now
) -> None:
    await store.set_artwork(Artwork("oneepiece", "https://old/c.jpg", None, "kitsu"))
    api.anilist = [status(503), status(503)]
    api.kitsu = [ok(fixture("kitsu_one_piece.json"))]
    resolver = make_resolver(store, providers, now)
    art = await resolver.resolve(one_piece())
    assert art.meta is not None and art.meta.rating == 8.3
    assert api.count("kitsu.io") == 1


async def test_resolve_slug_stored_only_never_uses_the_site_lookup(api: Api, providers, store, now) -> None:
    site_asked: list[str] = []

    async def site_lookup(slug: str) -> Anime | None:
        site_asked.append(slug)
        return None

    async def stored(slug: str) -> Anime | None:
        return None  # the database has never seen it

    resolver = make_resolver(store, providers, now, lookup=site_lookup, stored=stored)
    assert await resolver.resolve_slug("nobody", stored_only=True) is None
    assert site_asked == []
    await resolver.resolve_slug("nobody")  # the authenticated paths still read the site
    assert site_asked == ["nobody"]
