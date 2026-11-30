"""Alternative titles: the ``anime_title`` store (migration 7), the matcher that finds an anime by them, the AniList
backfill, and AniList as the translator when the jut.su quick search finds nothing (core/alt_search.py)."""

from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path

import aiosqlite
import httpx
import pytest

from custom_components.jutsu_tv.artwork import ArtworkResolver, HttpProviders
from custom_components.jutsu_tv.artwork.models import Candidate
from custom_components.jutsu_tv.artwork.providers import TITLES_PER_PAGE, ProviderError, parse_anilist
from custom_components.jutsu_tv.artwork.resolver import TITLES_RETRY_S
from custom_components.jutsu_tv.artwork.titles import alt_titles, backfill_titles
from custom_components.jutsu_tv.config import Config, ResolverConfig
from custom_components.jutsu_tv.core import matching
from custom_components.jutsu_tv.core.alt_search import AltSearch, build_alt_search, relevance
from custom_components.jutsu_tv.core.matching import choose, match
from custom_components.jutsu_tv.core.models import Anime, AnimeDetails
from custom_components.jutsu_tv.core.recommend import candidate_queries
from custom_components.jutsu_tv.core.resolve import SRC_NONE, TitleResolver
from custom_components.jutsu_tv.core.service import Service
from custom_components.jutsu_tv.db.repo import MIGRATIONS, Repo
from custom_components.jutsu_tv.fakes import FakeSite
from tests.unit.test_anilist_match import FakeLlm, put
from tests.unit.test_artwork import Api, Now, fixture, ok, status

AOT, BNHA, FRIEREN, FMAB, SOLO = 16498, 21459, 154587, 5114, 151807


def entry(anilist_id: int) -> Candidate:
    """One entry of a recorded live answer of the batched titles query (tests/fixtures/artwork/anilist_titles_batch.json)."""
    return {int(c.id): c for c in parse_anilist(fixture("anilist_titles_batch.json"))}[anilist_id]


def cand(anilist_id: int, *titles: str, synonyms: tuple[str, ...] = (), fmt: str = "TV") -> Candidate:
    """A hit as the providers build it: the official titles first, then the synonyms."""
    return Candidate(
        "anilist", str(anilist_id), titles=[*titles, *synonyms], synonyms=list(synonyms), format=fmt
    )


@pytest.fixture
def api() -> Api:
    return Api()


@pytest.fixture
def now() -> Now:
    return Now()


@pytest.fixture
def providers(api: Api, step_clock) -> HttpProviders:
    return HttpProviders(api.client(), per_minute=30, clock=step_clock, sleep=step_clock.sleep)


# --- the store: migration 7, replace_titles, list_anime ---------------------------------------------------------------


async def test_migration_from_version_6_adds_the_title_tables(tmp_path: Path) -> None:
    path = tmp_path / "v6.db"
    async with aiosqlite.connect(path) as db:
        for migration in MIGRATIONS[:6]:
            await db.executescript(migration.read_text(encoding="utf-8"))
        await db.execute(
            "INSERT INTO anime(slug, title_ru, title_en, updated_at) VALUES ('naruuto', 'Наруто', 'Naruto', 'x')"
        )
        await db.commit()
    repo = await Repo.open(path)
    try:
        assert await repo.migrate() == len(MIGRATIONS) == 8
        assert [a.slug for a in await repo.list_anime()] == ["naruuto"]  # the catalogue survived
        assert (
            await repo.replace_titles("naruuto", "anilist", ["Naruto Story", "NARUTO -ナルト-"], ref=20) == 2
        )
        assert await repo.get_titles(["naruuto"]) == {"naruuto": ["Naruto Story", "NARUTO -ナルト-"]}
    finally:
        await repo.close()


async def test_replace_titles_normalises_dedupes_and_keeps_the_writers_order(repo: Repo) -> None:
    kept = await repo.replace_titles(
        "aot",
        "anilist",
        ["Attack on Titan", "attack  on  TITAN!", "Атака титанов", "ab", "  ", "", "SnK", "Atak Tytanów"],
    )
    assert kept == 4  # the duplicate (after normalising) and the titles of fewer than 3 letters are skipped
    assert await repo.get_titles(["aot", "other"]) == {
        "aot": ["Attack on Titan", "Атака титанов", "SnK", "Atak Tytanów"]
    }
    # the whole set of a source is replaced, not merged
    assert await repo.replace_titles("aot", "anilist", ["Shingeki no Kyojin"]) == 1
    assert await repo.get_titles(["aot"]) == {"aot": ["Shingeki no Kyojin"]}
    assert await repo.replace_titles("aot", "anilist", []) == 0  # «fetched, nothing to keep» is an answer too
    assert await repo.get_titles(["aot"]) == {}


async def test_sources_are_replaced_independently_and_read_together(repo: Repo) -> None:
    await repo.replace_titles("aot", "anilist", ["Attack on Titan", "Shingeki no Kyojin"], ref=1)
    await repo.replace_titles("aot", "jutsu", ["Shingeki no Kyojin", "Shingeki"])  # one title in both sources
    assert (await repo.get_titles(["aot"]))["aot"] == ["Attack on Titan", "Shingeki no Kyojin", "Shingeki"]
    await repo.replace_titles("aot", "anilist", ["AoT Reloaded"], ref=1)  # jutsu's copy of the clash survives
    assert (await repo.get_titles(["aot"]))["aot"] == ["AoT Reloaded", "Shingeki no Kyojin", "Shingeki"]


async def test_get_titles_for_many_slugs(repo: Repo) -> None:
    for i in range(620):  # more than one 500-slug chunk
        await repo.replace_titles(f"s{i}", "anilist", [f"Title number {i}"])
    got = await repo.get_titles([f"s{i}" for i in range(620)] + ["s1"])
    assert len(got) == 620 and got["s619"] == ["Title number 619"]


async def test_list_anime_carries_the_alternative_titles_as_aliases(repo: Repo) -> None:
    await repo.upsert_anime(
        Anime("shingekii-no-kyojin", "Атака титанов", "Shingeki no Kyojin", aliases=["аот"])
    )
    await repo.upsert_anime(Anime("bleeach", "Блич", "Bleach"))
    await repo.upsert_anime(Anime("bleach-sennen", "Блич: Тысячелетняя война", "Bleach: Sennen Kessen-hen"))
    await repo.replace_titles(
        "shingekii-no-kyojin",
        "anilist",
        ["Attack on Titan", "Shingeki no Kyojin", "Атака  титанов", "аот", "SnK"],
        ref=AOT,
    )
    await repo.replace_titles(
        "bleach-sennen", "anilist", ["Bleach: Thousand-Year Blood War", "BLEACH"], ref=2
    )
    by_slug = {a.slug: a for a in await repo.list_anime()}
    # the row's own aliases come first; a stored title that is the Russian / English title or already an alias is dropped
    assert by_slug["shingekii-no-kyojin"].aliases == ["аот", "Attack on Titan", "SnK"]
    # «BLEACH» is the own title of another entry: the sequel's synonym must not make «bleach» ambiguous
    assert by_slug["bleach-sennen"].aliases == ["Bleach: Thousand-Year Blood War"]
    assert by_slug["bleeach"].aliases == []
    # get_anime() stays plain: the artwork matcher builds its AniList queries from the aliases of the row
    assert (await repo.get_anime("shingekii-no-kyojin")).aliases == ["аот"]


async def test_a_catalogue_upsert_does_not_wipe_the_stored_titles(repo: Repo) -> None:
    await repo.upsert_anime(Anime("naruuto", "Наруто", "Naruto"))
    await repo.replace_titles("naruuto", "anilist", ["Naruto Uzumaki Story"], ref=20)
    await repo.upsert_anime(
        Anime("naruuto", "Наруто", "Naruto", aliases=[])
    )  # what every catalogue sync does
    assert (await repo.list_anime())[0].aliases == ["Naruto Uzumaki Story"]


async def test_the_original_title_of_the_facts_block_is_a_jutsu_title(repo: Repo) -> None:
    def page(original: str | None) -> Anime:
        return Anime(
            "aot", "Атака титанов", "Shingeki no Kyojin", details=AnimeDetails(original_title=original)
        )

    await repo.upsert_anime(page("Shingeki no Kyojin: Original"))
    assert (await repo.get_titles(["aot"]))["aot"] == ["Shingeki no Kyojin: Original"]
    assert (await repo.list_anime())[0].aliases == ["Shingeki no Kyojin: Original"]
    await repo.upsert_anime(
        Anime("aot", "Атака титанов", "Shingeki no Kyojin")
    )  # a catalogue row: no facts block
    assert (await repo.get_titles(["aot"]))["aot"] == ["Shingeki no Kyojin: Original"]
    await repo.upsert_anime(page("Shingeki no Kyojin 2"))  # the page changed
    assert (await repo.get_titles(["aot"]))["aot"] == ["Shingeki no Kyojin 2"]
    await repo.upsert_anime(page(None))
    assert await repo.get_titles(["aot"]) == {}  # the page lists none any more


async def test_forgetting_a_match_forgets_its_titles(repo: Repo) -> None:
    await repo.set_anilist_match("aot", AOT, "original", 100.0)
    await repo.replace_titles("aot", "anilist", ["Attack on Titan"], ref=AOT)
    await repo.replace_titles("aot", "jutsu", ["Shingeki no Kyojin"])
    assert await repo.delete_anilist_match("aot")
    assert (await repo.get_titles(["aot"]))["aot"] == ["Shingeki no Kyojin"]  # only the AniList ones went
    assert await repo.anilist_titles_due() == []  # no match, nothing to fetch


async def test_titles_are_due_while_they_do_not_belong_to_the_matched_entry(repo: Repo) -> None:
    await repo.set_anilist_match("aot", AOT, "original", 100.0)
    await repo.note_anilist_attempt("unmatched")  # only an attempt: nothing to fetch
    assert await repo.anilist_titles_due() == [("aot", AOT)]
    await repo.replace_titles("aot", "jutsu", ["Shingeki no Kyojin"])  # another source does not count
    assert await repo.anilist_titles_due() == [("aot", AOT)]
    await repo.replace_titles("aot", "anilist", ["Attack on Titan"], ref=AOT)
    assert await repo.anilist_titles_due() == []
    await repo.set_anilist_match(
        "aot", 99, "llm", 90.0
    )  # rematched: the stored titles describe another entry
    assert await repo.anilist_titles_due() == [("aot", 99)]


async def test_find_slug_by_anilist(repo: Repo) -> None:
    assert await repo.find_slug_by_anilist(AOT) is None
    await repo.set_anilist_slug(AOT, "shingekii-no-kyojin")  # the recommender's mapping
    await repo.set_anilist_slug(7, None)  # «not on jut.su»
    assert await repo.find_slug_by_anilist(AOT) == "shingekii-no-kyojin"
    assert await repo.find_slug_by_anilist(7) is None
    await repo.set_anilist_match("aot", AOT, "original", 100.0)  # a stored decision wins
    assert await repo.find_slug_by_anilist(AOT) == "aot"


# --- what to keep of an AniList entry ----------------------------------------------------------------------------------


def test_alt_titles_keep_what_can_be_typed_and_the_most_useful_first() -> None:
    assert alt_titles(entry(AOT)) == [
        "Attack on Titan",
        "Shingeki no Kyojin",
        "Атака титанов",
        "SnK",
        "AoT",
        "Ataque a los Titanes",
        "Ataque dos Titãs",
        "L'Attacco dei Giganti",
        "L’Attaque des Titans",
        "Ataque de Titãs",
        "Atak Tytanów",
        "Đại Chiến Titan",
        "進撃の巨人",
    ]  # Hebrew / Chinese / Arabic / Thai / Persian synonyms are gone; the native title stays, last
    frieren = alt_titles(entry(FRIEREN))
    assert frieren[:3] == [
        "Frieren: Beyond Journey’s End",
        "Sousou no Frieren",
        "Фрирен, провожающая в последний путь",
    ]
    assert "葬送のフリーレン" in frieren and "فريرن: ما وراء نهاية الرحلة" not in frieren
    assert alt_titles(cand(1, "Romaji", "English", "日本語")) == ["English", "Romaji", "日本語"]
    assert alt_titles(Candidate("anilist", "2")) == []


# --- the matcher -----------------------------------------------------------------------------------------------------


def aliased(slug: str, ru: str, en: str, entry_id: int | None = None, *extra: str) -> Anime:
    """A catalogue row as ``Repo.list_anime`` hands it over: the stored AniList titles in ``aliases``."""
    own = {matching.normalize(ru), matching.normalize(en)}
    titles = [*(alt_titles(entry(entry_id)) if entry_id else []), *extra]
    return Anime(slug, ru, en, aliases=[t for t in titles if matching.normalize(t) not in own])


CATALOGUE = [
    aliased("shingekii-no-kyojin", "Атака титанов", "Shingeki no Kyojin", AOT),
    aliased("boku-hero-academia", "Моя геройская академия", "Boku no Hero Academia", BNHA),
    aliased("sousou-no-frieren", "Провожающая в последний путь Фрирен", "Sousou no Frieren", FRIEREN),
    aliased("fullmeetal-alchemist", "Стальной алхимик", "Fullmetal Alchemist", FMAB),
    aliased("naruuto", "Наруто", "Naruto"),
    aliased("onepuunchman", "Ванпанчмен", "One Punch Man", None, "OPM", "Wanpanman"),
    aliased("free", "Вольный стиль!", "Free!"),
]


def found_slugs(query: str, catalogue: list[Anime] | None = None) -> list[tuple[str, float]]:
    return [(m.anime.slug, m.score) for m in match(query, CATALOGUE if catalogue is None else catalogue)]


@pytest.mark.parametrize(
    ("query", "slug"),
    [
        ("attack on titan", "shingekii-no-kyojin"),
        ("Attack on Titan", "shingekii-no-kyojin"),
        ("атака титанов", "shingekii-no-kyojin"),
        ("my hero academia", "boku-hero-academia"),
        ("моя геройская академия", "boku-hero-academia"),
        ("fullmetal alchemist brotherhood", "fullmeetal-alchemist"),
        ("стальной алхимик братство", "fullmeetal-alchemist"),
        ("frieren beyond journey's end", "sousou-no-frieren"),
        ("фрирен провожающая в последний путь", "sousou-no-frieren"),
        (
            "atak tytanów",
            "shingekii-no-kyojin",
        ),  # any language AniList lists, as long as it is Latin / Cyrillic
        ("進撃の巨人", "shingekii-no-kyojin"),  # the native title
        ("shingeki no kyojin", "shingekii-no-kyojin"),
        ("attak on titan", "shingekii-no-kyojin"),  # a typo still finds it
    ],
)
def test_an_anime_is_found_by_every_name_anilist_knows(query: str, slug: str) -> None:
    found = found_slugs(query)
    assert found and found[0][0] == slug, found[:3]
    assert choose(match(query, CATALOGUE))[0] == "pick"


@pytest.mark.parametrize(
    ("query", "slug"),
    [
        ("aot", "shingekii-no-kyojin"),
        ("AoT", "shingekii-no-kyojin"),
        ("a o t", "shingekii-no-kyojin"),
        ("SnK", "shingekii-no-kyojin"),
        ("fmab", "fullmeetal-alchemist"),
        ("BNHA", "boku-hero-academia"),
        ("opm", "onepuunchman"),
    ],
)
def test_a_short_alias_is_found_when_the_query_is_exactly_it(query: str, slug: str) -> None:
    assert found_slugs(query) == [(slug, 1.0)]


@pytest.mark.parametrize("query", ["aoc", "ao", "aots", "snq", "fmx", "bnh", "opn", "aot2"])
def test_a_short_alias_gets_no_fuzzy_credit(query: str) -> None:
    """«AoT» scores 0.66 against «aoc» as a plain string: abbreviations are matched exactly or not at all."""
    assert found_slugs(query) == []


def test_an_alias_of_fewer_than_three_letters_is_never_used() -> None:
    anime = Anime("x1", "Какое-то аниме", "Some Anime", aliases=["ab", "ё", "  ", "W.A.", "Some Other Name"])
    norms = [norm for norm, _ in matching.candidates(anime)]
    assert "ab" not in norms and "wa" not in norms and "some other name" in norms
    assert found_slugs("ab", [anime]) == [] and found_slugs("w a", [anime]) == []


def test_a_weakly_similar_alias_is_not_a_plausible_match() -> None:
    """Real titles are found by a half-remembered name, the noisier aliases need a closer one (ALIAS_MIN_SCORE)."""
    koi = Anime("koi-uso", "Любовь и ложь", "Koi to Uso", aliases=["Love Lies"])
    assert found_slugs("solo leveling", [koi]) == []  # 0.60 as a plain string
    assert found_slugs("love lies", [koi]) == [("koi-uso", 1.0)]
    assert found_slugs("love lie", [koi])[0][0] == "koi-uso"  # a typo is fine
    assert found_slugs("solo leveling", [Anime("x", "Любовь и ложь", "Love Lies")]) == [
        ("x", 0.6)
    ]  # a title: 0.6


def test_prepared_candidates_are_cached_but_follow_an_edited_row() -> None:
    anime = Anime("a", "Ван Пис", "One Piece", aliases=["OPJ", "Wan Pisu"])
    first = matching.candidates(anime)
    assert matching.candidates(anime) == first and ("wan pisu", 1.0) in first and ("opj", 1.0) in first
    anime.aliases.append("Straw Hat Pirates")  # the aliases are part of the cache key
    assert ("straw hat pirates", 1.0) in matching.candidates(anime)
    assert found_slugs("wan pisu", [anime]) == [("a", 1.0)] and found_slugs("opj", [anime]) == [("a", 1.0)]


def test_an_alias_two_entries_share_is_ambiguous() -> None:
    a = Anime("a", "Атака", "Attack A", aliases=["Shared Name"])
    b = Anime("b", "Нападение", "Attack B", aliases=["Shared Name"])
    assert choose(match("shared name", [a, b]))[0] == "ask"


async def test_matching_over_the_stored_titles_end_to_end(repo: Repo) -> None:
    """Repo → list_anime → match → TitleResolver: «attack on titan» and «AoT» are sure matches, junk is not."""
    for slug, ru, en, entry_id in (
        ("shingekii-no-kyojin", "Атака титанов", "Shingeki no Kyojin", AOT),
        ("boku-hero-academia", "Моя геройская академия", "Boku no Hero Academia", BNHA),
        ("free", "Вольный стиль!", "Free!", None),
    ):
        await repo.upsert_anime(Anime(slug, ru, en))
        if entry_id:
            await repo.replace_titles(slug, "anilist", alt_titles(entry(entry_id)), ref=entry_id)
    resolver = TitleResolver(repo, matching.match, ResolverConfig(), llm=None)
    for query, slug in (
        ("attack on titan", "shingekii-no-kyojin"),
        ("AoT", "shingekii-no-kyojin"),
        ("my hero academia", "boku-hero-academia"),
        ("моя геройская академия", "boku-hero-academia"),
    ):
        res = await resolver.resolve(query)
        assert (res.slug, res.source) == (slug, "sure"), query
    assert (await resolver.resolve("solo leveling")).slug is None


# --- the resolver keeps the local candidates when the site finds nothing ------------------------------------------------


async def test_local_candidates_stay_for_the_list_when_the_search_finds_nothing(
    repo: Repo, cfg: Config
) -> None:
    await repo.upsert_anime(Anime("kime", "Клинок, рассекающий демонов", "Kimetsu no Yaiba"))
    await repo.upsert_anime(Anime("re-monster", "Реинкарнация монстра", "Re:Monster"))
    await repo.replace_titles("kime", "anilist", ["Demon Slayer: Kimetsu no Yaiba"], ref=1)

    async def nothing(q: str) -> list[Anime]:
        return []

    res = await TitleResolver(repo, matching.match, cfg.resolver, llm=None).resolve(
        "demon slayer", search=nothing
    )
    assert res.slug is None and res.source == SRC_NONE
    assert [a.slug for a in res.candidates][:2] == [
        "kime",
        "re-monster",
    ]  # the numbered list, not «not found»
    # …but not after the LLM said that none of them is it
    llm = FakeLlm('{"slug": "NONE"}')
    res = await TitleResolver(repo, matching.match, cfg.resolver, llm=llm).resolve(
        "demon slayer", search=nothing
    )
    assert res.slug is None and res.candidates == [] and llm.calls == 1


# --- the backfill ------------------------------------------------------------------------------------------------------


class Fetch:
    """``HttpProviders.anilist_titles`` stand-in: answers from ``known``, records the id lists asked for."""

    def __init__(self, known: dict[int, Candidate], *, fail_on_call: int | None = None) -> None:
        self.known = known
        self.fail_on_call = fail_on_call
        self.calls: list[list[int]] = []

    async def __call__(self, ids: list[int]) -> dict[int, Candidate]:
        self.calls.append(list(ids))
        if self.fail_on_call == len(self.calls):
            raise ProviderError("anilist: status 503")
        return {i: self.known[i] for i in ids if i in self.known}


async def matched(repo: Repo, n: int, *, first: int = 1000) -> dict[int, Candidate]:
    known = {}
    for i in range(n):
        await repo.set_anilist_match(f"slug-{i}", first + i, "original", 100.0)
        known[first + i] = cand(first + i, f"Romaji {i}", f"English {i}", synonyms=(f"Synonym {i}",))
    return known


async def test_the_backfill_fetches_in_batches_and_is_done_once(repo: Repo) -> None:
    fetch = Fetch(await matched(repo, 120))
    assert await backfill_titles(repo, fetch) == (120, True)
    assert [len(c) for c in fetch.calls] == [50, 50, 20]  # ≈ 12 requests for 558 matches
    assert (await repo.get_titles(["slug-7"]))["slug-7"] == ["English 7", "Romaji 7", "Synonym 7"]
    assert await repo.anilist_titles_due() == []
    assert await backfill_titles(repo, fetch) == (0, True)
    assert len(fetch.calls) == 3  # a finished backfill sends nothing


async def test_a_failed_batch_keeps_the_earlier_ones_and_the_rest_stays_due(repo: Repo) -> None:
    known = await matched(repo, 120)
    assert await backfill_titles(repo, Fetch(known, fail_on_call=2)) == (50, False)
    assert len(await repo.anilist_titles_due()) == 70
    retry = Fetch(known)
    assert await backfill_titles(repo, retry) == (70, True)
    assert [len(c) for c in retry.calls] == [50, 20]  # the 50 that were stored are not asked for again


async def test_an_entry_anilist_does_not_know_is_recorded_not_retried(repo: Repo) -> None:
    known = await matched(repo, 3)
    del known[1001]  # deleted / merged on AniList
    fetch = Fetch(known)
    assert await backfill_titles(repo, fetch) == (3, True)
    assert await repo.get_titles(["slug-1"]) == {}
    assert await repo.anilist_titles_due() == []
    await backfill_titles(repo, fetch)
    assert len(fetch.calls) == 1


async def test_slugs_sharing_an_entry_cost_one_lookup_and_a_changed_match_is_fetched_again(
    repo: Repo,
) -> None:
    await repo.set_anilist_match("a", 7, "original", 100.0)
    await repo.set_anilist_match("b", 7, "slug", 90.0)
    fetch = Fetch({7: cand(7, "Seven", "Seven EN"), 8: cand(8, "Eight", "Eight EN")})
    assert await backfill_titles(repo, fetch) == (2, True) and fetch.calls == [[7]]
    await repo.set_anilist_match("b", 8, "llm", 90.0)
    assert await backfill_titles(repo, fetch) == (1, True) and fetch.calls[-1] == [8]
    assert await repo.get_titles(["a", "b"]) == {"a": ["Seven EN", "Seven"], "b": ["Eight EN", "Eight"]}


async def test_the_titles_query_asks_for_up_to_fifty_ids_in_one_request(
    api: Api, providers: HttpProviders
) -> None:
    api.anilist = [ok(fixture("anilist_titles_batch.json"))]
    found = await providers.anilist_titles([*range(100, 175), 100])
    [request] = api.requests
    sent = json.loads(request.content)
    assert (
        sent["variables"]["ids"] == list(range(100, 150)) and sent["variables"]["perPage"] == TITLES_PER_PAGE
    )
    assert (
        "id_in: $ids" in sent["query"] and "synonyms" in sent["query"] and "coverImage" not in sent["query"]
    )
    assert set(found) == {AOT, BNHA, FRIEREN, FMAB, SOLO}
    assert "Attack on Titan" in found[AOT].titles and "Атака титанов" in found[AOT].synonyms
    assert await providers.anilist_titles([]) == {} and len(api.requests) == 1


async def test_the_resolver_backfill_goes_through_the_providers_and_is_cheap_when_done(
    api: Api, providers: HttpProviders, repo: Repo, now: Now
) -> None:
    await repo.set_anilist_match("shingekii-no-kyojin", AOT, "original", 100.0)
    await repo.set_anilist_match("boku-hero-academia", BNHA, "original", 100.0)
    art = ArtworkResolver(repo, providers=providers, now=now)
    api.anilist = [ok(fixture("anilist_titles_batch.json"))]
    assert await art.backfill_titles() == 2
    assert api.count("graphql.anilist.co") == 1
    assert "Attack on Titan" in (await repo.get_titles(["shingekii-no-kyojin"]))["shingekii-no-kyojin"]
    assert "Моя геройская академия" in (await repo.get_titles(["boku-hero-academia"]))["boku-hero-academia"]
    assert await art.backfill_titles() == 0 and api.count("graphql.anilist.co") == 1


async def test_a_failed_resolver_backfill_waits_before_the_next_try(
    api: Api, providers: HttpProviders, repo: Repo, now: Now
) -> None:
    await repo.set_anilist_match("shingekii-no-kyojin", AOT, "original", 100.0)
    art = ArtworkResolver(repo, providers=providers, now=now)
    api.anilist = [status(503)]
    assert await art.backfill_titles() == 0 and api.count("graphql.anilist.co") == 1
    assert (
        await art.backfill_titles() == 0 and api.count("graphql.anilist.co") == 1
    )  # not on every watcher pass
    now.value += timedelta(seconds=TITLES_RETRY_S + 1)
    api.anilist = [ok(fixture("anilist_titles_batch.json"))]
    assert await art.backfill_titles() == 1 and api.count("graphql.anilist.co") == 2


async def test_a_store_without_title_tables_is_left_alone(
    api: Api, providers: HttpProviders, now: Now
) -> None:
    class Bare:  # an ArtworkStore of a test: none of the anime_title methods
        async def get_artwork(self, slug: str) -> None:
            return None

    art = ArtworkResolver(Bare(), providers=providers, now=now)  # type: ignore[arg-type]
    assert await art.backfill_titles() == 0 and api.requests == []
    await art._store_titles("x", cand(1, "Romaji", "English"))  # no AttributeError


# --- the matcher stores the titles of every entry it accepts or refreshes ------------------------------------------------


async def test_accepting_and_refreshing_an_entry_stores_its_titles(
    api: Api, providers: HttpProviders, repo: Repo, now: Now
) -> None:
    anime = await put(
        repo,
        "yozakura-san-chi",
        "Операция: Семейка Ёдзакура",
        original="Yozakura-san Chi no Daisakusen",
        years=[2024],
    )
    api.anilist = [ok(fixture("anilist_yozakura.json"))]
    resolver = ArtworkResolver(repo, providers=providers, now=now)
    art = await resolver.resolve(anime)
    assert art.meta.anilist_id == 158898
    assert (await repo.get_titles(["yozakura-san-chi"]))["yozakura-san-chi"] == [
        "Mission: Yozakura Family",
        "Yozakura-san Chi no Daisakusen",
        "Операция: Семейка Ёдзакура",
        "Operation: Yozakura Family",
        "夜桜さんちの大作戦",
    ]
    assert await repo.anilist_titles_due() == []  # stored with the decision: nothing left to backfill
    # a refresh by id replaces them with what AniList says now
    media = fixture("anilist_yozakura.json")["data"]["Page"]["media"][0]
    media = {**media, "synonyms": ["Operation: Yozakura Family", "Yozakura Family"]}
    api.anilist = [lambda _req: httpx.Response(200, json={"data": {"Media": media}})]
    again = await resolver.resolve(anime, force=True)
    assert again.strategy == "cached"
    titles = (await repo.get_titles(["yozakura-san-chi"]))["yozakura-san-chi"]
    assert "Yozakura Family" in titles and "Операция: Семейка Ёдзакура" not in titles


# --- AniList as the translator for the site's search ------------------------------------------------------------------


def jutsu(slug: str, ru: str, en: str) -> Anime:
    return Anime(slug, ru, en)


class Wiring:
    """The callables of an AltSearch, scripted: AniList hits, known mappings, the site's answers; records the calls."""

    def __init__(
        self,
        hits: list[Candidate],
        *,
        known: dict[int, Anime] | None = None,
        site: dict[str, list[Anime]] | None = None,
    ) -> None:
        self.hits, self.known, self.site = hits, known or {}, site or {}
        self.anilist_calls: list[str] = []
        self.site_calls: list[str] = []

    async def anilist(self, query: str) -> list[Candidate]:
        self.anilist_calls.append(query)
        return self.hits

    async def known_slug(self, anilist_id: int) -> str | None:
        return self.known[anilist_id].slug if anilist_id in self.known else None

    async def load(self, slug: str) -> Anime | None:
        return next((a for a in self.known.values() if a.slug == slug), None)

    async def site_search(self, query: str) -> list[Anime]:
        self.site_calls.append(query)
        return self.site.get(query, [])

    def alt(self, **kw: float) -> AltSearch:
        return AltSearch(self.anilist, self.known_slug, self.load, self.site_search, **kw)


AOT_ANIME = jutsu("shingekii-no-kyojin", "Атака титанов", "Shingeki no Kyojin")
BNHA_ANIME = jutsu("boku-hero-academia", "Моя геройская академия", "Boku no Hero Academia")
SOLO_ANIME = jutsu("solo-leveling", "Поднятие уровня в одиночку", "Ore dake Level Up na Ken")


def test_relevance_is_the_matchers_own_score_over_every_title_of_a_hit() -> None:
    assert relevance("attack on titan", entry(AOT)) == 1.0
    assert relevance("aot", entry(AOT)) == 1.0 and relevance("aoc", entry(AOT)) == 0.0
    assert relevance("зелёный слоник", entry(AOT)) == 0.0
    assert relevance("solo leveling", entry(SOLO)) == 1.0


async def test_a_known_mapping_needs_no_site_request() -> None:
    w = Wiring([entry(BNHA)], known={BNHA: BNHA_ANIME})
    assert await w.alt()("my hero academia") == [BNHA_ANIME]
    assert w.anilist_calls == ["my hero academia"] and w.site_calls == []


async def test_an_unknown_hit_is_searched_on_the_site_by_its_romaji_and_verified() -> None:
    queries = candidate_queries(entry(SOLO))
    assert queries[0] == "Ore dake"  # the distinctive start of the romaji title, as the recommender does it
    w = Wiring([entry(SOLO)], site={queries[0]: [SOLO_ANIME]})
    assert await w.alt()("solo leveling") == [SOLO_ANIME]
    assert w.site_calls == queries[:1]  # found with the first query: the second is not sent


async def test_a_site_answer_that_is_not_the_hit_is_not_taken() -> None:
    """The quick search is a substring match: «Ore dake» also finds namesakes and spin-offs."""
    other = jutsu("ore-dake-ga", "Только я", "Ore dake ga Inai Machi")
    queries = candidate_queries(entry(SOLO))
    w = Wiring([entry(SOLO)], site={q: [other] for q in queries})
    assert await w.alt()("solo leveling") == []
    assert w.site_calls == queries


async def test_seasons_of_one_franchise_are_one_lookup_and_one_result() -> None:
    hits = [
        cand(110640, "Shingeki no Kyotou", "Attack on Skytree", synonyms=("SnK", "AoT"), fmt="SPECIAL"),
        cand(
            99634,
            "Shingeki no Kyojin: LOST GIRLS",
            "Attack on Titan: Lost Girls",
            synonyms=("AoT",),
            fmt="OVA",
        ),
        entry(AOT),
        cand(20958, "Shingeki no Kyojin Season 2", "Attack on Titan Season 2", synonyms=("SnK 2",)),
        cand(110277, "Shingeki no Kyojin: The Final Season", "Attack on Titan Final Season"),
    ]
    w = Wiring(hits, site={"Shingeki no Kyojin": [AOT_ANIME]})
    assert await w.alt()("attack on titan") == [AOT_ANIME]
    # the series go before the specials and OVAs, the three of them share one request
    assert w.site_calls == ["Shingeki no Kyojin"]


async def test_hits_that_do_not_resemble_the_query_are_ignored() -> None:
    junk = cand(1, "Koi to Uso", "Love and Lies", synonyms=("Love Lies",))
    w = Wiring([junk, entry(SOLO)])
    assert await w.alt()("solo leveling") == []  # the junk is no candidate; the real hit is not on the site
    assert w.site_calls == candidate_queries(entry(SOLO))


async def test_the_site_requests_of_one_command_are_capped() -> None:
    hits = [
        cand(i, f"{word} Series", "Common Query")
        for i, word in enumerate(["Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot"])
    ]
    w = Wiring(hits)
    assert await w.alt(max_hits=6, max_site_requests=3)("common query") == []
    assert w.site_calls == ["Alpha Series", "Common Query", "Bravo Series"]


async def test_nothing_raises() -> None:
    async def down(query: str) -> list[Candidate]:
        raise ProviderError("anilist: status 503")

    async def slow(query: str) -> list[Candidate]:
        await asyncio.sleep(5)
        return []

    w = Wiring([entry(AOT)])
    assert await AltSearch(down, w.known_slug, w.load, w.site_search)("attack on titan") == []
    assert await AltSearch(slow, w.known_slug, w.load, w.site_search, timeout_s=0.01)("attack on titan") == []
    assert (
        await w.alt()("ab") == [] and await w.alt()("   ") == [] and w.anilist_calls == []
    )  # too short to ask

    async def site_down(query: str) -> list[Anime]:
        raise RuntimeError("site down")

    keeps = Wiring([entry(AOT), entry(BNHA)], known={BNHA: BNHA_ANIME})
    found = await AltSearch(keeps.anilist, keeps.known_slug, keeps.load, site_down, min_relevance=0.0)("aot")
    assert found == [BNHA_ANIME]  # what needs no site request is kept when the site goes down


async def test_build_alt_search_wires_the_repo_and_the_providers(
    api: Api, providers: HttpProviders, repo: Repo
) -> None:
    await repo.upsert_anime(AOT_ANIME)
    await repo.set_anilist_match("shingekii-no-kyojin", AOT, "original", 100.0)
    media = {
        "id": AOT,
        "format": "TV",
        "title": {"romaji": "Shingeki no Kyojin", "english": "Attack on Titan", "native": "進撃の巨人"},
        "synonyms": ["SnK"],
    }
    api.anilist = [ok({"data": {"Page": {"media": [media]}}})]
    searched: list[str] = []

    async def site_search(query: str, *, limit: int = 10) -> list[Anime]:
        searched.append(query)
        return []

    found = await build_alt_search(repo, providers, site_search)("attack on titan")
    assert [a.slug for a in found] == ["shingekii-no-kyojin"] and searched == []  # the stored match answers
    assert api.count("graphql.anilist.co") == 1


# --- the service ---------------------------------------------------------------------------------------------------------


async def test_the_site_candidates_ask_anilist_only_when_the_quick_search_found_nothing(
    service: Service, site: FakeSite
) -> None:
    frieren = site.catalogue[2]
    asked: list[str] = []

    async def alt(query: str) -> list[Anime]:
        asked.append(query)
        return [frieren]

    service.alt_search = alt
    res = await service.resolve("the funeral of the elf")  # nothing local, the quick search finds nothing
    assert asked == ["the funeral of the elf"]
    assert res.data["slug"] == "frieren" and res.data["source"] == "single"
    assert await service.repo.get_anime("frieren", with_episodes=False) is not None  # kept like a site result
    asked.clear()
    assert [a.slug for a in await service._site_candidates("фрирен")] == [
        "frieren"
    ]  # the site knows this one
    assert asked == []


async def test_without_alt_search_nothing_changes(service: Service) -> None:
    assert service.alt_search is None
    assert await service._site_candidates("attack on titan") == []


# --- wiring ---------------------------------------------------------------------------------------------------------------


def test_the_library_search_looks_into_alternative_titles_from_four_characters_and_ranks_them_last() -> None:
    catalogue = [
        Anime(
            "shingekii-no-kyojin", "Атака титанов", "Shingeki no Kyojin", aliases=["Attack on Titan", "AoT"]
        ),
        Anime("opera", "Опера", "Opera Story"),
        Anime("zeta", "Зета", "Zeta", aliases=["Opening Song Quest"]),
    ]
    local = Service._local_matches
    assert [a.slug for a in local(catalogue, "attack")] == ["shingekii-no-kyojin"]  # found by an AniList name
    assert (
        local(catalogue, "aot") == []
    )  # three characters: titles only (an alias would match half the catalogue)
    assert [a.slug for a in local(catalogue, "op")] == ["opera"]
    assert [a.slug for a in local(catalogue, "open")] == ["zeta"]
    mixed = [Anime("aaa", "Ааа", "Aaa", aliases=["Opening"]), Anime("zzz", "Яяя", "Opening Zzz")]
    assert [a.slug for a in local(mixed, "opening")] == ["zzz", "aaa"]  # a title hit before an alias-only hit
