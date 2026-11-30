"""Recommender: request parsing (LLM + keyword fallback), AniList candidates, jut.su mapping and its cache,
exclusions (watched, queue, hidden), the «почему» call. AniList pages are recorded-shape fixtures."""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import UTC, date, datetime, timedelta

import pytest

from custom_components.jutsu_tv.artwork import HttpProviders
from custom_components.jutsu_tv.artwork.match import normalize
from custom_components.jutsu_tv.artwork.models import Artwork
from custom_components.jutsu_tv.artwork.providers import parse_anilist
from custom_components.jutsu_tv.config import RecommendConfig, ResolverConfig
from custom_components.jutsu_tv.core import matching
from custom_components.jutsu_tv.core.models import Anime
from custom_components.jutsu_tv.core.recommend import (
    RecFilter,
    RecItem,
    Recommender,
    RecommendError,
    candidate_queries,
    card_text,
    default_why,
    fallback_filter,
    filter_candidates,
    merge_filters,
    parse_filter_answer,
    parse_why,
)
from custom_components.jutsu_tv.core.site import SiteError
from custom_components.jutsu_tv.db.repo import Repo
from custom_components.jutsu_tv.fakes import FakeSite
from custom_components.jutsu_tv.i18n import plural_form
from tests.unit.conftest import StepClock
from tests.unit.test_artwork import Api, fixture, ok, status

TODAY = date(2026, 10, 25)
NOW = datetime(2026, 10, 25, 12, 0, tzinfo=UTC)


def anime(slug: str, ru: str, en: str = "", **kw) -> Anime:
    return Anime(slug, ru, en, poster_url=f"https://example.invalid/{slug}.jpg", **kw)


# the jut.su side of the fixtures (Russian title + the original title the site lists, as on the real site);
# Slime and the Spider are not there
SITE = [
    anime(
        "rezero",
        "С нуля: Пособие по выживанию в альтернативном мире",
        "Re: Zero kara Hajimeru Isekai Seikatsu",
    ),
    anime("mushoku-tensei", "Реинкарнация безработного", "Mushoku Tensei: Isekai Ittara Honki Dasu"),
    anime("konosuba", "Этот прекрасный мир", "Kono Subarashii Sekai ni Shukufuku wo!"),
    anime("overlord", "Повелитель", "Overlord"),
    anime("tate-no-yuusha", "Восхождение героя щита", "Tate no Yuusha no Nariagari"),
    anime("isekai-quartet", "Исекай квартет", "Isekai Quartet"),
]


def jutsu_search(catalogue: list[Anime], query: str, limit: int = 8) -> list[Anime]:
    """jut.su's quick search as the real site behaves: a punctuation- and case-blind substring match over the Russian
    and the original title («Re Zero» finds «Re: Zero kara …», «Re:ZERO – Жизнь с нуля …» finds nothing)."""
    key = normalize(query)
    return [a for a in catalogue if key in normalize(a.title_ru) or key in normalize(a.title_en or "")][
        :limit
    ]


class FakeLlm:
    """Answers the filter prompt and the «почему» prompt; records both; can be told to fail."""

    def __init__(self, filter_answer: str | None = None, why_answer: str | None = None) -> None:
        self.filter_answer = filter_answer
        self.why_answer = why_answer
        self.prompts: list[str] = []
        self.fail = False

    async def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if self.fail:
            raise RuntimeError("llm down")
        if "Titles:" in prompt:
            return self.why_answer if self.why_answer is not None else "{}"
        return self.filter_answer if self.filter_answer is not None else "no json here"

    @property
    def filter_calls(self) -> int:
        return sum(1 for p in self.prompts if "Titles:" not in p)

    @property
    def why_calls(self) -> int:
        return sum(1 for p in self.prompts if "Titles:" in p)


ISEKAI_FILTER = json.dumps({"genres": [], "tags": ["isekai"], "min_score": 7.5, "exclude_watched": True})


@pytest.fixture
def api() -> Api:
    return Api()


def two_pages(api: Api, times: int = 1) -> None:
    for _ in range(times):
        api.anilist += [
            ok(fixture("anilist_discover_isekai.json")),
            ok(fixture("anilist_discover_isekai_p2.json")),
        ]


class Env:
    """A recommender wired to a fake site, an in-memory repo and scripted AniList pages."""

    def __init__(self, repo: Repo, api: Api, step_clock: StepClock, llm: FakeLlm | None) -> None:
        self.repo = repo
        self.api = api
        self.site = FakeSite(list(SITE))
        self.llm = llm
        self.queue: set[str] = set()
        self.adopted: list[str] = []
        self.search_calls: list[str] = []
        self.now = NOW
        providers = HttpProviders(api.client(), per_minute=600, clock=step_clock, sleep=step_clock.sleep)

        async def search(query: str) -> list[Anime]:
            self.search_calls.append(query)
            if self.site.down:
                raise SiteError("fake site down")
            return jutsu_search(self.site.catalogue, query)

        async def adopt(a: Anime, art: Artwork | None) -> None:
            self.adopted.append(a.slug)
            if await repo.get_anime(a.slug, with_episodes=False) is None:
                await repo.upsert_anime(a)

        self.rec = Recommender(
            repo,
            providers,
            matcher=matching.match,
            resolver_cfg=ResolverConfig(),
            cfg=RecommendConfig(),
            search=search,
            llm=llm,
            queue_slugs=lambda: self.queue,
            images=lambda a: {"poster": f"http://svc/poster/{a.slug}", "banner": None},
            adopt=adopt,
            today=lambda: TODAY,
            now=lambda: self.now,
        )


@pytest.fixture
async def env(repo: Repo, api: Api, step_clock: StepClock) -> Env:
    return Env(repo, api, step_clock, FakeLlm(ISEKAI_FILTER, None))


async def watch(repo: Repo, a: Anime) -> None:
    """The user watched the first episode of ``a`` (puts it into the library)."""
    from custom_components.jutsu_tv.core.models import Episode, Season

    a = Anime(
        a.slug,
        a.title_ru,
        a.title_en,
        seasons=[Season(None, episodes=[Episode(a.slug, 1, f"{a.slug}/episode-1.html")])],
    )
    await repo.upsert_anime(a)
    ep = (await repo.get_anime(a.slug)).episodes()[0]
    await repo.mark_watched(ep.id)


# --- the keyword reading ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "want"),
    [
        (
            "порекомендуй исекай с хорошим рейтингом, который я не смотрел",
            {"tags": ["Isekai"], "min_score": 7.5},
        ),
        ("посоветуй короткую комедию", {"genres": ["Comedy"], "max_episodes": 13}),
        ("что-нибудь новое про любовь", {"genres": ["Romance"], "year_from": 2024}),
        ("короткая комедия новая", {"genres": ["Comedy"], "max_episodes": 13, "year_from": 2024}),
        ("сёнэн боевик от 8", {"tags": ["Shounen"], "genres": ["Action"], "min_score": 8.0}),
        ("ужасы", {"genres": ["Horror"]}),
        ("драма 2019 года", {"genres": ["Drama"], "year_from": 2019, "year_to": 2019}),
        ("романтика и комедия после 2020", {"genres": ["Comedy", "Romance"], "year_from": 2020}),
        ("что-нибудь на вечер", {"max_episodes": 13}),
        ("шедевр про вампиров", {"tags": ["Vampire"], "min_score": 8.0}),
        ("киберпанк 90-х", {"tags": ["Cyberpunk"], "year_from": 1990, "year_to": 1999}),
        ("длинный сериал про пиратов", {"tags": ["Pirates"], "min_episodes": 24}),
        ("полнометражный фильм", {"min_episodes": 1, "max_episodes": 1}),
        (
            "уютное повседневное аниме на вечер",
            {"genres": ["Slice of Life"], "mood": ["cozy"], "max_episodes": 13},
        ),
    ],
)
def test_fallback_filter_reads_common_russian_words(text: str, want: dict) -> None:
    flt = fallback_filter(text, today=TODAY)
    for key, value in want.items():
        assert (
            sorted(getattr(flt, key)) == sorted(value)
            if isinstance(value, list)
            else getattr(flt, key) == value
        ), key
    assert flt.exclude_watched is True


def test_fallback_filter_edge_cases() -> None:
    assert fallback_filter("", today=TODAY).as_dict() == RecFilter().as_dict()
    assert fallback_filter("что посмотреть", today=TODAY).as_dict() == RecFilter().as_dict()
    assert fallback_filter("хочу пересмотреть что-нибудь смешное", today=TODAY).exclude_watched is False
    assert fallback_filter("от 3 серий", today=TODAY).min_score is None  # «3» is a count, not a rating
    assert fallback_filter("isekai action 8.5+", today=TODAY).min_score == 8.5
    assert fallback_filter("Isekai, Shounen", today=TODAY).tags == ["Isekai", "Shounen"]


# --- the LLM filter -----------------------------------------------------------------------------------------------------


def test_parse_filter_answer_is_tolerant_and_validated() -> None:
    answer = """<think>hmm</think>Sure! ```json
    {"genres": ["comedy", "Nonsense"], "tags": ["Isekai", "Time Loop", "Made Up Tag"], "min_score": 75,
     "year_from": 2024, "year_to": 2020, "min_episodes": 12, "max_episodes": 6, "mood": ["cozy"],
     "exclude_watched": false}
    ``` hope it helps"""
    flt = parse_filter_answer(answer)
    assert flt is not None
    assert flt.genres == ["Comedy"] and flt.tags == [
        "Isekai",
        "Time Loop",
    ]  # unknown names dropped, case fixed
    assert flt.min_score == 7.5  # AniList's 0..100 scale is converted
    assert (flt.year_from, flt.year_to) == (2020, 2024)  # swapped back into order
    assert flt.min_episodes is None and flt.max_episodes == 6  # contradictory pair: the maximum wins
    assert flt.mood == ["cozy"] and flt.exclude_watched is False
    swapped = parse_filter_answer('{"genres": ["Isekai"], "tags": ["Comedy"]}')
    assert swapped is not None and swapped.tags == ["Isekai"] and swapped.genres == ["Comedy"]
    assert parse_filter_answer("no json") is None and parse_filter_answer("[1, 2]") is None
    assert parse_filter_answer("{broken") is None


def test_merge_keeps_what_the_llm_said_and_fills_the_rest() -> None:
    llm = RecFilter(tags=["Isekai"], min_score=None, max_episodes=12)
    keyword = fallback_filter("исекай с хорошим рейтингом короткий", today=TODAY)
    merged = merge_filters(llm, keyword)
    assert merged.tags == ["Isekai"] and merged.min_score == 7.5 and merged.max_episodes == 12
    assert (
        merge_filters(
            RecFilter(exclude_watched=True), fallback_filter("пересмотреть", today=TODAY)
        ).exclude_watched
        is False
    )


async def test_parse_request_one_llm_call_then_fallbacks(env: Env) -> None:
    flt, from_llm = await env.rec.parse_request("порекомендуй исекай с хорошим рейтингом")
    assert from_llm and flt.tags == ["Isekai"] and flt.min_score == 7.5 and env.llm.filter_calls == 1
    prompt = env.llm.prompts[0]
    assert "porekomenduy" not in prompt and "исекай с хорошим рейтингом" in prompt and "since 2024" in prompt
    env.llm.fail = True  # LLM down: the keyword reading carries on
    flt, from_llm = await env.rec.parse_request("посоветуй короткую комедию")
    assert not from_llm and flt.genres == ["Comedy"] and flt.max_episodes == 13
    env.llm.fail = False
    env.llm.filter_answer = "I think you should watch something fun"  # nonsense
    flt, from_llm = await env.rec.parse_request("ужасы")
    assert not from_llm and flt.genres == ["Horror"]
    env.rec.llm = None
    assert (await env.rec.parse_request("ужасы"))[1] is False


# --- candidates ---------------------------------------------------------------------------------------------------------


def test_filter_candidates_applies_every_part_of_the_filter() -> None:
    cands = parse_anilist(fixture("anilist_discover_isekai.json")) + parse_anilist(
        fixture("anilist_discover_isekai_p2.json")
    )
    strong = filter_candidates(cands, RecFilter(tags=["Isekai"], min_score=7.5))
    assert [c.id for c in strong] == ["108632", "21355", "108465", "30831", "101280", "29803", "99263"]
    both = filter_candidates(cands, RecFilter(tags=["Isekai"], genres=["Comedy"]))
    assert [c.id for c in both][:3] == ["30831", "101280", "21202"]  # every wanted genre/tag first ...
    assert "108632" in [c.id for c in both][3:]  # ... then the ones that match only some of them
    short = filter_candidates(cands, RecFilter(max_episodes=12))
    assert {c.id for c in short} == {"108465", "30831", "21202"}
    recent = filter_candidates(cands, RecFilter(year_from=2020, year_to=2021))
    assert {c.id for c in recent} == {"108632", "108465", "97940"}
    assert filter_candidates(cands, RecFilter(genres=["Horror"])) == []
    assert asdict(RecFilter(tags=["Isekai"], genres=["Comedy", "Fantasy"], min_score=7.5, year_from=2023, max_episodes=13).discover_query()) == {
        "genres": ["Comedy"], "tags": ["Isekai"], "min_score": 74, "start_after": 2022, "start_before": None,
        "min_episodes": None, "max_episodes": 13, "formats": [],
    }  # fmt: skip


def test_films_are_only_asked_for_when_the_request_is_a_film() -> None:
    assert RecFilter(tags=["Isekai"]).discover_query().formats == []  # series (the provider's default)
    assert RecFilter(min_episodes=1, max_episodes=1).discover_query().formats == ["MOVIE", "OVA"]
    assert fallback_filter("полнометражный фильм", today=TODAY).discover_query().formats == ["MOVIE", "OVA"]


def test_candidate_queries_are_the_short_romaji_title_then_a_russian_synonym() -> None:
    cands = parse_anilist(fixture("anilist_discover_isekai.json"))
    # the romaji title first (the site lists every show's original title), shortened: the site's search is a
    # punctuation-blind substring match, so «Re Zero kara» finds «Re: Zero kara …»; then a Russian synonym
    assert candidate_queries(cands[1]) == ["Re Zero kara", "Жизнь с нуля"]
    assert candidate_queries(cands[0]) == [
        "Re Zero kara",
        "Жизнь с нуля",
    ]  # «… 2nd Season» searches the same strings
    assert candidate_queries(cands[3]) == ["Kono Subarashii", "Коносуба"]
    assert candidate_queries(cands[4]) == ["Tensei shitara", "О моём перерождении"]
    assert (
        candidate_queries(parse_anilist(fixture("anilist_discover_isekai_p2.json"))[0])[0] == "Tate no Yuusha"
    )
    spider = parse_anilist(fixture("anilist_discover_isekai_p2.json"))[2]
    assert (
        candidate_queries(spider)[0] == "Kumo desu"
    )  # no Russian synonym: the English title is the second try
    from custom_components.jutsu_tv.core.recommend import short_query, strip_season

    assert [
        short_query(t)
        for t in ("ONE PIECE", "Overlord III", "Sousou no Frieren", "Mushoku Tensei III: Isekai")
    ] == [
        "ONE PIECE",
        "Overlord",
        "Sousou no Frieren",
        "Mushoku Tensei",
    ]
    assert (
        short_query("Re:ZERO – Жизнь с нуля в альтернативном мире 3") == "Жизнь с нуля"
    )  # Latin bits of a Russian title go
    assert strip_season("Mushoku Tensei: Part 2") == "Mushoku Tensei"
    assert strip_season("Attack on Titan Season 3") == "Attack on Titan"
    assert strip_season("Fate/Zero") == "Fate/Zero" and strip_season("Overlord III") == "Overlord"
    assert strip_season("K") == "K" and strip_season("86") == "86"  # a title that is only a number stays


# --- the whole pipeline -------------------------------------------------------------------------------------------------


async def test_recommend_maps_to_jutsu_drops_what_is_seen_and_caches_the_mapping(env: Env) -> None:
    two_pages(env.api)
    await watch(env.repo, SITE[2])  # konosuba: watched
    env.queue = {"mushoku-tensei"}  # in «На очереди»
    await env.rec.hide("overlord")  # «скрыть»
    env.llm.why_answer = json.dumps(
        {"rezero": "Петля смертей и душевные драмы.", "tate-no-yuusha": "Герой, которого предали."}
    )
    rec = await env.rec.recommend("порекомендуй исекай с хорошим рейтингом, который я не смотрел", limit=5)
    assert [i.slug for i in rec.items] == ["rezero", "tate-no-yuusha"]
    top = rec.items[0]
    assert (
        top.rating == 8.6 and top.year == 2020 and top.episodes == 25
    )  # the best-rated entry of the franchise
    assert top.genres[:2] == ["Drama", "Fantasy"] and top.poster == "http://svc/poster/rezero"
    assert top.why == "Петля смертей и душевные драмы." and rec.items[1].why == "Герой, которого предали."
    assert rec.llm_filter and rec.candidates == 7 and env.llm.filter_calls == 1 and env.llm.why_calls == 1
    assert env.api.count("graphql.anilist.co") == 2  # two pages, nothing else from AniList
    # what was unknown is remembered, positive and negative
    assert (await env.repo.get_anilist_slug(21355))[:2] == (True, "rezero")
    assert (await env.repo.get_anilist_slug(101280))[:2] == (True, None)  # Slime: not on jut.su
    assert (await env.repo.get_anilist_slug(108632))[:2] == (True, "rezero")
    # scores and the cover of the picks are in the cache now: tiles show «★ 8.6»
    meta = await env.repo.get_meta("rezero")
    assert meta is not None and meta.rating == 8.6 and "rezero" in env.adopted
    art = await env.repo.get_artwork("rezero")
    assert art is not None and art.source == "anilist" and art.cover_url.endswith("bx108632-x.jpg")
    # the second run needs no jut.su search at all
    searched = len(env.search_calls)
    two_pages(env.api)
    again = await env.rec.recommend("порекомендуй исекай с хорошим рейтингом", limit=5)
    assert [i.slug for i in again.items] == ["rezero", "tate-no-yuusha"] and len(env.search_calls) == searched


async def test_recommend_stops_looking_once_it_has_enough(env: Env) -> None:
    two_pages(env.api)
    rec = await env.rec.recommend("исекай", limit=1)
    assert [i.slug for i in rec.items] == ["rezero"]
    assert len(env.search_calls) == 1  # the first candidate resolved; the other 8 were never looked up
    assert (await env.repo.get_anilist_slug(101280)) == (False, None, None)


async def test_exclude_watched_false_and_explicit_exclusions(env: Env) -> None:
    two_pages(env.api, 2)
    await watch(env.repo, SITE[2])
    env.queue = {"mushoku-tensei"}
    keep = await env.rec.recommend(
        "хочу пересмотреть исекай",
        limit=10,
        flt=RecFilter(tags=["Isekai"], min_score=7.5, exclude_watched=False),
    )
    assert {"konosuba", "mushoku-tensei"} <= {i.slug for i in keep.items}
    more = await env.rec.recommend(
        "исекай", limit=10, exclude=["rezero", "tate-no-yuusha"], flt=RecFilter(tags=["Isekai"])
    )
    assert "rezero" not in {i.slug for i in more.items} and "tate-no-yuusha" not in {
        i.slug for i in more.items
    }
    assert "isekai-quartet" in {i.slug for i in more.items}  # no minimum score asked: the 7.4 is fine


async def test_hide_and_unhide_are_remembered(env: Env) -> None:
    assert await env.rec.hide("rezero") and not await env.rec.hide("rezero")
    assert await env.rec.hidden() == ["rezero"]
    two_pages(env.api)
    rec = await env.rec.recommend("исекай", limit=3)
    assert "rezero" not in {i.slug for i in rec.items}
    assert (
        await env.rec.unhide("rezero") and not await env.rec.unhide("rezero") and await env.rec.hidden() == []
    )


async def test_site_failure_stops_the_lookups_and_is_not_cached_as_a_miss(env: Env) -> None:
    two_pages(env.api)
    env.site.down = True
    rec = await env.rec.recommend("исекай", limit=3)
    assert rec.items == []  # nothing could be mapped
    assert len(env.search_calls) == 1  # the first failure ended the lookups for this run
    assert (await env.repo.get_anilist_slug(108632)) == (False, None, None)  # not a «not on jut.su»


async def test_lookup_budget_is_spent_then_the_rest_waits(env: Env) -> None:
    env.rec.cfg = RecommendConfig(max_site_lookups=1)
    two_pages(env.api)
    rec = await env.rec.recommend("исекай", limit=5)
    assert len(env.search_calls) == 1 and rec.lookups == 1
    assert (await env.repo.get_anilist_slug(101280)) == (
        False,
        None,
        None,
    )  # never reached: asked again next time


async def test_negative_cache_expires(env: Env) -> None:
    await env.repo.set_anilist_slug(101280, None)
    two_pages(env.api)
    await env.rec.recommend("исекай", limit=9, flt=RecFilter(tags=["Isekai"]))
    assert not any(
        q.startswith("Tensei shitara") for q in env.search_calls
    )  # fresh «not on jut.su»: not searched
    env.now += timedelta(days=31)
    two_pages(env.api)
    await env.rec.recommend("исекай", limit=9, flt=RecFilter(tags=["Isekai"]))
    assert any(q.startswith("Tensei shitara") for q in env.search_calls)  # stale: looked up again


async def test_lookalike_titles_are_not_mapped_but_a_franchise_page_is(env: Env) -> None:
    # the site's search for «Tensei shitara» also lists a different show and a spin-off with similar titles
    env.site.catalogue = [
        anime("tensei-ken", "Моё перерождение в меч", "Tensei shitara Ken Deshita"),
        anime("tensura-nikki", "Дневник слизи-попаданца", "Tensura Nikki: Tensei shitara Slime Datta Ken"),
    ]
    two_pages(env.api)
    flt = RecFilter(tags=["Isekai"], min_score=7.5)
    rec = await env.rec.recommend("исекай", limit=10, flt=flt)
    assert {"tensei-ken", "tensura-nikki"}.isdisjoint(i.slug for i in rec.items)  # similar is not the same
    assert (await env.repo.get_anilist_slug(101280))[:2] == (True, None)
    # the real page turns up; it lists every season (72 episodes, more than any single AniList entry has)
    real = anime(
        "slime-datta-ken", "О моём перерождении в слизь", "Tensei shitara Slime Datta Ken", episode_count=72
    )
    env.site.catalogue.append(real)
    env.now += timedelta(days=31)  # the «not on jut.su» answer is stale
    two_pages(env.api)
    rec = await env.rec.recommend("исекай", limit=10, flt=flt)
    slime = next(i for i in rec.items if i.slug == "slime-datta-ken")
    assert slime.rating == 8.0 and (await env.repo.get_anilist_slug(101280))[:2] == (True, "slime-datta-ken")
    assert "tensei-ken" not in {i.slug for i in rec.items}


async def test_a_wrong_title_on_the_site_is_not_accepted(env: Env) -> None:
    # the site's quick search answers with some other show for every title: nothing is verified, nothing is picked
    async def wrong(_query: str) -> list[Anime]:
        return [anime("naruto", "Наруто", "Naruto")]

    env.rec.titles._search = wrong  # type: ignore[attr-defined]
    env.rec._search = wrong
    two_pages(env.api)
    rec = await env.rec.recommend("исекай", limit=10, flt=RecFilter(tags=["Isekai"]))
    assert rec.items == []


async def test_anilist_failure_raises_recommend_error(env: Env) -> None:
    env.api.anilist = [status(500)]
    with pytest.raises(RecommendError):
        await env.rec.recommend("исекай")


async def test_default_request_and_failing_llm_leave_a_plain_reason(env: Env) -> None:
    two_pages(env.api)
    env.llm.fail = True
    rec = await env.rec.recommend("   ", limit=2)
    assert rec.request == "что посмотреть" and not rec.llm_filter
    assert (
        rec.items and rec.items[0].why == default_why(rec.items[0]) and rec.items[0].why.startswith("Жанры: ")
    )


# --- «почему» and card text ---------------------------------------------------------------------------------------------


def test_parse_why_ignores_unknown_slugs_and_clips_long_lines() -> None:
    text = (
        '```json\n{"rezero": "  «Отличная петля». ", "ghost": "x", "tate": 5, "overlord": "'
        + "я" * 300
        + '"}\n```'
    )
    out = parse_why(text, ["rezero", "overlord", "tate"])
    assert out["rezero"] == "Отличная петля»." or out["rezero"].startswith("Отличная петля")
    assert (
        set(out) == {"rezero", "overlord"} and len(out["overlord"]) == 140 and out["overlord"].endswith("…")
    )
    assert parse_why("not json", ["a"]) == {} and parse_why('{"a": ""}', ["a"]) == {}


def test_card_text_and_plural_forms() -> None:
    item = RecItem(
        "rezero", "Re: Жизнь с нуля в другом мире", rating=8.6, year=2020, episodes=25, why="Петля смертей."
    )
    assert card_text(1, item) == "1. Re: Жизнь с нуля в другом мире ★ 8.6 · 2020 · 25 серий\nПетля смертей."
    bare = RecItem("x", "Икс")
    assert card_text(2, bare).rstrip() == "2. Икс"
    assert [plural_form(n, "ru") for n in (1, 2, 5, 11, 12, 21, 24, 100, 101)] == [
        "one", "few", "many", "many", "many", "one", "few", "many", "one"
    ]  # fmt: skip
    assert card_text(1, RecItem("a", "A", episodes=1)).endswith("1 серия")
    assert card_text(1, RecItem("a", "A", episodes=24)).endswith("24 серии")
    assert plural_form(1, "en") == "one" and plural_form(2, "en") == "many"
