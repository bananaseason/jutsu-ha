"""Robust AniList matching. One recorded-shape fixture per strategy (original title, fuzzy over synonyms, slug,
Russian title against synonyms, LLM pick), the year / episode verification, the stored decision (refresh by id, an LLM
pick kept, a NONE never kept), the budgets, the backfill with its back-off, the rematch and the lazy ratings."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator

import httpx
import pytest

from custom_components.jutsu_tv.artwork import ArtworkResolver, HttpProviders
from custom_components.jutsu_tv.artwork.anilist import LlmBudget, build_prompt, parse_answer
from custom_components.jutsu_tv.artwork.match import slug_title
from custom_components.jutsu_tv.artwork.models import AnimeMeta, Artwork
from custom_components.jutsu_tv.core.library import meta_fields
from custom_components.jutsu_tv.core.models import Anime, AnimeDetails, Home, NewEpisodeItem, QueueItem
from custom_components.jutsu_tv.core.service import Service
from custom_components.jutsu_tv.db.repo import Repo
from custom_components.jutsu_tv.fakes import FakeClock, FakeSite
from tests.unit.conftest import StepClock
from tests.unit.test_artwork import Api, Now, by_id, fixture, ok, status

EMPTY = {"data": {"Page": {"media": []}}}


class FakeLlm:
    """``async (prompt) -> text`` that records its prompts and answers from a script (the last answer repeats)."""

    def __init__(self, *answers: str) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []

    async def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]

    @property
    def calls(self) -> int:
        return len(self.prompts)


def searched(api: Api) -> list[str]:
    """The ``search`` variable of every AniList search request, in order (by-id requests are skipped)."""
    out = []
    for req in api.requests:
        if req.url.host == "graphql.anilist.co":
            variables = json.loads(req.content)["variables"]
            if "search" in variables:
                out.append(variables["search"])
    return out


@pytest.fixture
def api() -> Api:
    return Api()


@pytest.fixture
def now() -> Now:
    return Now()


@pytest.fixture
def providers(api: Api, step_clock: StepClock) -> HttpProviders:
    return HttpProviders(api.client(), per_minute=30, clock=step_clock, sleep=step_clock.sleep)


@pytest.fixture
async def store(now: Now) -> AsyncIterator[Repo]:
    repo = await Repo.open(":memory:", clock=now)
    yield repo
    await repo.close()


def resolver(store: Repo, providers: HttpProviders, now: Now, **kw) -> ArtworkResolver:
    return ArtworkResolver(store, providers=providers, now=now, **kw)


async def put(
    store: Repo, slug: str, ru: str, *, en: str = "", original: str | None = None, years=(), eps=None
):
    """Store an anime row (and its facts block) and return the row, as the library would hand it over."""
    details = AnimeDetails(original_title=original, years=list(years)) if original or years else None
    await store.upsert_anime(Anime(slug, ru, en or None, episode_count=eps, details=details))
    anime = await store.get_anime(slug, with_episodes=False)
    assert anime is not None
    return anime


# --- the strategies ---------------------------------------------------------------------------------------------


async def test_original_title_of_the_facts_block_is_searched_first(api, providers, store, now) -> None:
    anime = await put(
        store,
        "yozakura-san-chi",
        "Операция: Семейка Ёдзакура",
        original="Yozakura-san Chi no Daisakusen",
        years=[2024],
    )
    api.anilist = [ok(fixture("anilist_yozakura.json"))]
    art = await resolver(store, providers, now).resolve(anime)
    assert (art.source, art.strategy, art.meta.anilist_id, art.meta.rating) == (
        "anilist",
        "original",
        158898,
        7.4,
    )
    assert art.rating_source == "anilist" and art.banner_url.endswith("158898.jpg")
    assert searched(api) == [
        "Yozakura-san Chi no Daisakusen"
    ]  # one request: the Russian title was never needed
    stored = await store.get_anilist_match("yozakura-san-chi")
    assert (stored.anilist_id, stored.strategy) == (158898, "original") and stored.score >= 90


async def test_synonym_equal_to_the_original_title_matches_as_fuzzy(api, providers, store, now) -> None:
    anime = await put(store, "kono-subarashii", "Этот прекрасный мир", original="Konosuba")
    api.anilist = [ok(fixture("anilist_synonym_original.json"))]
    art = await resolver(store, providers, now).resolve(anime)
    assert (art.strategy, art.meta.anilist_id) == (
        "fuzzy",
        21202,
    )  # official titles say nothing like «Konosuba»


async def test_slug_words_are_searched_when_the_site_gave_no_original(api, providers, store, now) -> None:
    anime = await put(
        store, "yozakura-san-chi", "Операция: Семейка Ёдзакура"
    )  # title_en and facts both empty
    api.anilist = [ok(fixture("anilist_yozakura.json"))]
    art = await resolver(store, providers, now).resolve(anime)
    assert (art.strategy, art.meta.anilist_id) == ("slug", 158898)
    assert searched(api) == ["yozakura san chi"]
    assert slug_title("gray-man") == "gray man" and slug_title("ef") == "" and slug_title("12345") == ""


async def test_russian_only_title_matches_through_the_synonyms(api, providers, store, now) -> None:
    # an opaque slug and no original: the Russian title is all there is, and it is one of AniList's synonyms
    anime = await put(store, "mx", "Этот прекрасный мир")
    api.anilist = [ok(fixture("anilist_konosuba.json"))]
    art = await resolver(store, providers, now).resolve(anime)
    assert (art.source, art.strategy, art.meta.anilist_id) == ("anilist", "synonym", 21202)
    assert searched(api) == ["Этот прекрасный мир"]
    assert (await store.get_anilist_match("mx")).strategy == "synonym"


async def test_an_ambiguous_slug_is_settled_by_the_russian_title(api, providers, store, now) -> None:
    # "kono subarashii" fits the series and its spin-off equally well: the slug alone decides nothing
    anime = await put(store, "kono-subarashii", "Этот прекрасный мир")
    api.anilist = [ok(fixture("anilist_konosuba.json")), ok(fixture("anilist_konosuba.json"))]
    art = await resolver(store, providers, now).resolve(anime)
    assert (art.strategy, art.meta.anilist_id) == ("synonym", 21202)
    assert searched(api) == ["kono subarashii", "Этот прекрасный мир"]


async def test_the_llm_picks_among_the_candidates_already_fetched(api, providers, store, now) -> None:
    anime = await put(store, "kono-subarashii", "Совсем другое имя")
    llm = FakeLlm('{"answer": "21202"}')
    api.anilist = [ok(fixture("anilist_konosuba.json")), ok(fixture("anilist_konosuba.json"))]
    art = await resolver(store, providers, now, llm=llm).resolve(anime)
    assert (art.source, art.strategy, art.meta.anilist_id) == ("anilist", "llm", 21202)
    assert llm.calls == 1 and searched(api) == [
        "kono subarashii",
        "Совсем другое имя",
    ]  # the question cost no request
    prompt = llm.prompts[0]
    assert "id=21202" in prompt and "id=1 " in prompt and 'slug="kono-subarashii"' in prompt
    # kept forever: the next refresh asks AniList for the id and nobody asks the LLM
    api.anilist = [by_id(fixture("anilist_konosuba.json"))]
    again = await resolver(store, providers, now, llm=llm).resolve(anime, force=True)
    assert (again.strategy, again.meta.anilist_id) == ("cached", 21202) and llm.calls == 1
    assert (await store.get_anilist_match("kono-subarashii")).strategy == "llm"


async def test_without_an_llm_an_ambiguous_title_is_no_match_and_only_an_attempt_is_noted(
    api, providers, store, now
) -> None:
    anime = await put(store, "kono-subarashii", "Совсем другое имя")
    api.anilist = [ok(fixture("anilist_konosuba.json")), ok(fixture("anilist_konosuba.json"))]
    api.kitsu = [ok({"data": []})] * 3
    art = await resolver(store, providers, now).resolve(anime)
    assert art.source == "jutsu" and art.strategy is None
    row = await store.get_anilist_match("kono-subarashii")
    assert row.anilist_id is None and row.strategy is None and row.tried_at  # an attempt, not an answer


async def test_a_none_from_the_llm_is_not_remembered(api, providers, store, now) -> None:
    anime = await put(store, "mx", "Драгон Квест: Приключения Дая")
    llm = FakeLlm('{"answer": "NONE"}')
    api.anilist = [ok(fixture("anilist_dragon_quest.json"))] * 4
    api.kitsu = [ok({"data": []})] * 4
    rs = resolver(store, providers, now, llm=llm)
    assert (await rs.resolve(anime, force=True)).source == "jutsu" and llm.calls == 1
    assert (await store.get_anilist_match("mx")).anilist_id is None
    assert (
        await rs.resolve(anime, force=True)
    ).source == "jutsu" and llm.calls == 2  # asked again: NONE is no answer
    # an unusable answer, an error and a timeout are no answers either
    for bad in ("I do not know", ""):
        rs2 = resolver(store, providers, now, llm=FakeLlm(bad))
        api.anilist, api.kitsu = [ok(fixture("anilist_dragon_quest.json"))], [ok({"data": []})]
        assert (await rs2.resolve(anime, force=True)).source == "jutsu"
    assert (await store.get_anilist_match("mx")).anilist_id is None


async def test_an_llm_pick_must_pass_the_year_check(api, providers, store, now) -> None:
    anime = await put(store, "mx", "Драгон Квест: Приключения Дая", years=[2020, 2022])
    wrong = FakeLlm('{"answer": "6"}')  # the 1991 series
    api.anilist = [ok(fixture("anilist_dragon_quest.json"))]
    api.kitsu = [ok({"data": []})]
    assert (await resolver(store, providers, now, llm=wrong).resolve(anime)).source == "jutsu"
    assert "years=2020, 2022" in wrong.prompts[0]
    right = FakeLlm('```json\n{"answer": 114233}\n```')  # a bare number in a fenced block is fine too
    api.anilist = [ok(fixture("anilist_dragon_quest.json"))]
    art = await resolver(store, providers, now, llm=right).resolve(anime, force=True)
    assert (art.strategy, art.meta.anilist_id) == ("llm", 114233)


async def test_release_years_tell_two_remakes_apart(api, providers, store, now) -> None:
    anime = await put(
        store, "fruits-basket", "Корзинка фруктов", original="Fruits Basket", years=[2019, 2020, 2021]
    )
    api.anilist = [ok(fixture("anilist_fruits_basket.json"))]
    art = await resolver(store, providers, now).resolve(anime)
    assert art.meta.anilist_id == 105334  # rank 0 is the 2001 series, but 2001 is not among the site's years
    other = await put(
        store, "fruits-basket-2", "Корзинка фруктов 2", original="Fruits Basket"
    )  # no years known
    api.anilist = [ok(fixture("anilist_fruits_basket.json"))]
    assert (await resolver(store, providers, now).resolve(other)).meta.anilist_id == 105


async def test_a_franchise_listing_is_not_penalised_for_being_longer_than_one_season(
    api, providers, store, now
):
    # the site lists 4 seasons as one title (48 episodes); AniList's first season has 10: still the same show
    anime = await put(
        store,
        "kono-subarashii",
        "Этот прекрасный мир",
        original="Kono Subarashii Sekai ni Shukufuku wo!",
        eps=48,
    )
    api.anilist = [ok(fixture("anilist_konosuba.json"))]
    assert (await resolver(store, providers, now).resolve(anime)).meta.anilist_id == 21202


async def test_llm_budget_and_allow_llm(api, providers, store, now) -> None:
    llm = FakeLlm('{"answer": "NONE"}')
    rs = resolver(store, providers, now, llm=llm, llm_per_run=1)
    one, two = await put(store, "m1", "Один"), await put(store, "m2", "Два")
    api.anilist = [ok(fixture("anilist_dragon_quest.json"))] * 6
    api.kitsu = [ok({"data": []})] * 6
    await rs.resolve(one)
    await rs.resolve(two)
    assert llm.calls == 1 and rs.llm_budget.remaining == 0  # the second title got no question
    rs.new_run()
    await rs.resolve(two, force=True, allow_llm=False)
    assert llm.calls == 1  # the proxy / catalogue path never asks
    await rs.resolve(two, force=True)
    assert llm.calls == 2 and LlmBudget(0).take() is False


def test_llm_answer_parsing() -> None:
    ids = ["1482", "4"]
    assert parse_answer('{"answer": "1482"}', ids) == "1482"
    assert parse_answer('{"answer": 4}', ids) == "4"
    assert parse_answer('Thinking... <think>1482</think> {"answer": null}', ids) == "NONE"
    assert parse_answer("The best fit is 1482.", ids) == "1482"
    assert parse_answer("either 1482 or 4", ids) is None and parse_answer('{"answer": "999"}', ids) is None
    prompt = build_prompt(Anime("gray-man", "Ди Грэй-мен", episode_count=103), "D.Gray-man", [], [2006])
    assert 'ru="Ди Грэй-мен"' in prompt and 'original="D.Gray-man"' in prompt and "episodes=103" in prompt


# --- the stored decision ---------------------------------------------------------------------------------------


async def test_a_vanished_entry_is_matched_again(api, providers, store, now) -> None:
    anime = await put(
        store, "yozakura-san-chi", "Операция: Семейка Ёдзакура", original="Yozakura-san Chi no Daisakusen"
    )
    await store.set_anilist_match("yozakura-san-chi", 999, "llm", 90.0)
    api.anilist = [status(404), ok(fixture("anilist_yozakura.json"))]
    art = await resolver(store, providers, now).resolve(anime)
    assert (art.strategy, art.meta.anilist_id) == ("original", 158898)
    assert (await store.get_anilist_match("yozakura-san-chi")).anilist_id == 158898


async def test_rematch_forgets_the_stored_decision(api, providers, store, now) -> None:
    anime = await put(
        store, "yozakura-san-chi", "Операция: Семейка Ёдзакура", original="Yozakura-san Chi no Daisakusen"
    )
    await store.set_anilist_match("yozakura-san-chi", 2, "llm", 90.0)  # a wrong pick
    api.anilist = [ok(fixture("anilist_yozakura.json"))]
    art = await resolver(store, providers, now).resolve(anime, force=True, rematch=True)
    assert (art.strategy, art.meta.anilist_id) == ("original", 158898) and searched(api) != []


async def test_a_miss_never_replaces_a_real_row(api, providers, store, now) -> None:
    anime = await put(
        store, "yozakura-san-chi", "Операция: Семейка Ёдзакура", original="Yozakura-san Chi no Daisakusen"
    )
    rs = resolver(store, providers, now)
    api.anilist = [ok(fixture("anilist_yozakura.json"))]
    await rs.resolve(anime)
    await store.delete_anilist_match("yozakura-san-chi")
    api.anilist = [ok(EMPTY)] * 4
    api.kitsu = [ok({"data": []})] * 4
    art = await rs.resolve(anime, force=True)
    assert art.source == "anilist" and art.meta.anilist_id == 158898  # the old row stays
    assert (await store.get_artwork("yozakura-san-chi")).source == "anilist"


# --- the anime page is read once -------------------------------------------------------------------------------


async def test_the_anime_page_is_read_once_for_an_unknown_original_title(api, providers, store, now) -> None:
    anime = await put(store, "yozakura-san-chi", "Операция: Семейка Ёдзакура")
    pages: list[str] = []

    async def enrich(slug: str) -> Anime | None:
        pages.append(slug)
        await store.upsert_anime(
            Anime(
                slug,
                "Операция: Семейка Ёдзакура",
                details=AnimeDetails(original_title="Yozakura-san Chi no Daisakusen", years=[2024]),
            )
        )
        return await store.get_anime(slug, with_episodes=False)

    api.anilist = [ok(fixture("anilist_yozakura.json"))]
    rs = resolver(store, providers, now, enrich=enrich)
    art = await rs.resolve(anime)
    assert art.strategy == "original" and pages == ["yozakura-san-chi"]
    assert searched(api) == ["Yozakura-san Chi no Daisakusen"]
    await rs.resolve(
        anime, force=True
    )  # known now: the stored match is refreshed, the page is not read again
    assert pages == ["yozakura-san-chi"]


async def test_the_anime_page_is_read_for_its_years_when_the_facts_are_missing(
    api, providers, store, now
) -> None:
    """A catalogue row knows the original title but not the release years: the two «Fruits Basket» entries (2001,
    2019) cannot be told apart — the page is read for the years (``hunter-hunter`` went to the 1999 series)."""
    anime = await put(store, "fruits-basket", "Корзинка фруктов", en="Fruits Basket")
    pages: list[str] = []

    async def enrich(slug: str) -> Anime | None:
        pages.append(slug)
        await store.upsert_anime(
            Anime(
                slug, "Корзинка фруктов", details=AnimeDetails(original_title="Fruits Basket", years=[2019])
            )
        )
        return await store.get_anime(slug, with_episodes=False)

    api.anilist = [ok(fixture("anilist_fruits_basket.json"))]
    art = await resolver(store, providers, now, enrich=enrich).resolve(anime)
    assert pages == ["fruits-basket"] and art.meta.anilist_id == 105334


async def test_a_failed_page_read_is_not_cached_as_a_miss(api, providers, store, now) -> None:
    anime = await put(store, "mx", "Неизвестное")
    calls: list[str] = []

    async def broken(slug: str) -> Anime | None:
        calls.append(slug)
        raise RuntimeError("site down")

    api.anilist = [ok(EMPTY)] * 3
    api.kitsu = [ok({"data": []})] * 3
    rs = resolver(store, providers, now, enrich=broken)
    art = await rs.resolve(anime)
    assert (
        art.source == "jutsu" and await store.get_artwork("mx") is None
    )  # retried next time, not cached for 30 days
    await rs.resolve(anime)
    assert calls == ["mx"]  # but the dead page is asked for once per process


async def test_the_catalogue_row_keeps_its_original_title(store) -> None:
    await store.upsert_anime(Anime("black-bulet", "Черная пуля", "Black Bullet"))
    await store.upsert_anime(
        Anime("black-bulet", "Черная пуля")
    )  # a home / search block carries no English title
    assert (await store.get_anime("black-bulet", with_episodes=False)).title_en == "Black Bullet"
    await store.upsert_anime(Anime("black-bulet", "Черная пуля", "Black Bullet (TV)"))
    assert (await store.get_anime("black-bulet", with_episodes=False)).title_en == "Black Bullet (TV)"


# --- budgets, backfill, rematch, lazy ratings ------------------------------------------------------------------


@pytest.fixture
def svc(service: Service, api: Api):
    clock = StepClock()
    llm = FakeLlm('{"answer": "NONE"}')
    service.artwork = ArtworkResolver(
        service.repo,
        providers=HttpProviders(api.client(), per_minute=60, clock=clock, sleep=clock.sleep),
        llm=llm,
        llm_per_run=2,
    )
    service.test_llm = llm  # type: ignore[attr-defined]
    return service


async def test_the_backfill_respects_the_llm_budget_and_backs_off(
    svc: Service, api: Api, clock: FakeClock
) -> None:
    for slug, ru in (("m1", "Один"), ("m2", "Два"), ("m3", "Три")):
        await svc.repo.upsert_anime(Anime(slug, ru))
        await svc.repo.add_follow(slug)
    api.anilist = [ok(fixture("anilist_dragon_quest.json"))] * 12
    api.kitsu = [ok({"data": []})] * 12
    assert await svc.warm_ratings() == 3
    assert svc.test_llm.calls == 2  # three titles for the LLM, two questions per run
    assert svc.artwork.llm_budget.remaining == 0
    assert (
        await svc.warm_ratings() == 0
    )  # all three came up empty a moment ago: nothing to do until retry_days pass
    clock.now += 8 * 86400
    assert await svc.warm_ratings() == 3 and svc.test_llm.calls == 4  # a new run, a new budget
    assert svc.cfg.artwork.retry_days == 7 and svc.cfg.artwork.llm_per_run == 20


async def test_the_backfill_reads_the_front_page_first(svc: Service, api: Api, site: FakeSite) -> None:
    """At start the backfill runs before the watcher read the front page: it must read the page itself, or the
    queue titles without any progress row (the account's «На очереди») stay unrated until the nightly run."""
    await svc.repo.upsert_anime(Anime("summertime", "Летнее время"))
    site.home_page = Home(
        queue=[
            QueueItem("summertime", "summertime/episode-1.html", "Летнее время", "1 серия", None, 1, "", 0)
        ]
    )
    api.anilist = [ok(fixture("anilist_dragon_quest.json"))] * 4
    api.kitsu = [ok({"data": []})] * 4
    assert not svc._home.queue
    assert await svc.warm_ratings() == 1
    assert ("home", None) in site.calls and svc._home.queue


async def test_the_backfill_rates_new_episodes_and_reads_unknown_pages(
    svc: Service, api: Api, site: FakeSite
) -> None:
    """The «Новые серии» row is on the panel too; its titles are often unknown to the database (no catalogue row, no
    progress): the page is read and stored first, then the title is matched."""
    site.catalogue.append(
        Anime("yozakura-san-chi", "Операция: Семейка Ёдзакура", "Yozakura-san Chi no Daisakusen")
    )
    site.home_page = Home(
        new_episodes=[
            NewEpisodeItem(
                "yozakura-san-chi",
                "Операция: Семейка Ёдзакура",
                "14 серия",
                "yozakura-san-chi/episode-14.html",
            )
        ]
    )
    assert await svc.repo.get_anime("yozakura-san-chi", with_episodes=False) is None
    api.anilist = [ok(fixture("anilist_yozakura.json"))]
    assert await svc.warm_ratings() == 1
    assert ("anime", "yozakura-san-chi") in site.calls
    assert (await svc.repo.get_meta("yozakura-san-chi")).anilist_id == 158898


async def test_the_backfill_decides_an_old_match_once_more(svc: Service, api: Api) -> None:
    """An entry stored before ``anilist_match`` existed has no decision behind it (the old matcher took the newest
    season of a franchise: «Магическая битва» got the unreleased 4th season, no score) — matched again, once."""
    await svc.repo.upsert_anime(
        Anime("yozakura-san-chi", "Операция: Семейка Ёдзакура", "Yozakura-san Chi no Daisakusen")
    )
    await svc.repo.add_follow("yozakura-san-chi")
    await svc.repo.set_artwork(
        Artwork("yozakura-san-chi", "https://a/s2.jpg", None, "anilist", meta=AnimeMeta(anilist_id=209895))
    )
    assert await svc.repo.get_anilist_match("yozakura-san-chi") is None
    api.anilist = [ok(fixture("anilist_yozakura.json"))]
    assert await svc.warm_ratings() == 1
    meta = await svc.repo.get_meta("yozakura-san-chi")
    assert meta.anilist_id == 158898 and meta.rating is not None
    assert (await svc.repo.get_anilist_match("yozakura-san-chi")).strategy == "original"
    assert await svc.warm_ratings() == 0  # decided now: not searched again


async def test_the_backfill_limit_and_the_nightly_slot(svc: Service, api: Api, clock: FakeClock) -> None:
    for slug in ("m1", "m2", "m3"):
        await svc.repo.upsert_anime(Anime(slug, "Один"))
        await svc.repo.add_follow(slug)
    api.anilist = [ok(EMPTY)] * 12
    api.kitsu = [ok({"data": []})] * 12
    assert await svc.warm_ratings(limit=2) == 2
    assert await svc.warm_ratings(limit=2) == 1  # the third was not reached yet
    # one run per local day, from the library sync time on (the first run happened above, today)
    svc.cfg.library.sync_time = "00:00"
    assert await svc.ratings_due() is False
    clock.now += 86400
    assert await svc.ratings_due() is True


async def test_a_kitsu_only_rating_is_looked_up_on_anilist_again(svc: Service, api: Api) -> None:
    await svc.repo.upsert_anime(
        Anime("yozakura-san-chi", "Операция: Семейка Ёдзакура", "Yozakura-san Chi no Daisakusen")
    )
    await svc.repo.add_follow("yozakura-san-chi")
    await svc.repo.set_artwork(
        Artwork("yozakura-san-chi", "https://k/c.jpg", None, "kitsu", meta=AnimeMeta(average_score=80))
    )
    meta = await svc.repo.get_meta("yozakura-san-chi")
    assert meta.rating == 8.0 and meta.source == "kitsu" and meta_fields(meta)["rating_source"] == "kitsu"
    api.anilist = [ok(fixture("anilist_yozakura.json"))]
    assert await svc.warm_ratings() == 1
    meta = await svc.repo.get_meta("yozakura-san-chi")
    assert meta.anilist_id == 158898 and meta_fields(meta)["rating_source"] == "anilist"
    assert meta_fields(None)["rating_source"] is None and AnimeMeta().source is None


async def test_catalogue_cards_get_their_rating_lazily(svc: Service, api: Api) -> None:
    from custom_components.jutsu_tv.core.browse import CatalogCard

    cards = [
        CatalogCard(
            slug="yozakura-san-chi",
            title="Операция: Семейка Ёдзакура",
            title_en="Yozakura-san Chi no Daisakusen",
            poster_url="https://j/y.jpg",
            year=2024,
        ),
        CatalogCard(
            slug="mx", title="Этот прекрасный мир", title_en=None, poster_url="https://j/m.jpg", year=2016
        ),
    ]
    api.anilist = [ok(fixture("anilist_yozakura.json")), ok(fixture("anilist_konosuba.json"))]
    items = await svc._catalog_items(cards)
    by_slug = {i["slug"]: i for i in items}
    assert (
        by_slug["yozakura-san-chi"]["rating"] == 7.4
        and by_slug["yozakura-san-chi"]["rating_source"] == "anilist"
    )
    assert by_slug["mx"]["rating"] == 8.2
    before = len(api.requests)
    again = await svc._catalog_items(cards)
    assert len(api.requests) == before and again[0]["rating"] == 7.4  # tried once, cached afterwards
    assert svc.test_llm.calls == 0  # the grid never asks the LLM


async def test_lazy_ratings_cap_concurrency_and_late_results(svc: Service, api: Api) -> None:
    svc.cfg.artwork.lazy_max = 3
    running = peak = 0

    async def slow(request: httpx.Request) -> httpx.Response:
        nonlocal running, peak
        running += 1
        peak = max(peak, running)
        await asyncio.sleep(0.01)
        running -= 1
        return httpx.Response(200, json=fixture("anilist_yozakura.json"))

    svc.artwork.providers = HttpProviders(
        httpx.AsyncClient(transport=httpx.MockTransport(slow)), per_minute=0
    )
    svc.artwork.matcher.providers = svc.artwork.providers
    animes = [
        Anime(f"s{i}", "Операция: Семейка Ёдзакура", "Yozakura-san Chi no Daisakusen") for i in range(5)
    ]
    pending = await svc._lazy_ratings(animes)
    assert pending == []  # all three finished inside the wait
    assert peak <= 2  # LAZY_CONCURRENCY
    assert sum(1 for a in animes if a.slug in svc._rating_tried) == 3  # lazy_max
    assert await svc.repo.get_meta("s0") is not None and await svc.repo.get_meta("s4") is None
    await svc.artwork.close()


def test_rating_source_of_the_details_card() -> None:
    from custom_components.jutsu_tv.core.details import details_fields

    meta = AnimeMeta(anilist_id=158898, average_score=74)
    assert details_fields(None, None, meta)["rating_source"] == "anilist"
    page = AnimeDetails(site_rating=8.46)
    assert details_fields(None, page, AnimeMeta(average_score=80))["rating_source"] == "kitsu"
    card = details_fields(None, page, None)
    assert (card["rating"], card["rating_source"]) == (8.5, "jutsu")
    assert details_fields(None, None, None)["rating_source"] is None
