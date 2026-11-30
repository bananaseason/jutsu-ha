"""LLM-assisted title resolution - pipeline, cache, failure fallbacks, transports, service integration."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from typing import Any

import pytest

from custom_components.jutsu_tv.config import Config
from custom_components.jutsu_tv.core import matching
from custom_components.jutsu_tv.core.models import Anime
from custom_components.jutsu_tv.core.resolve import (
    NONE,
    ChainLlm,
    HaAgentLlm,
    OpenAiLlm,
    TitleResolver,
    build_llm,
    build_prompt,
    parse_pick,
    speech_of,
)
from custom_components.jutsu_tv.core.service import Service
from custom_components.jutsu_tv.db.repo import Repo
from custom_components.jutsu_tv.fakes import FakeClock, FakeSite, demo_catalogue
from custom_components.jutsu_tv.ha.bridge import HaError
from tests.unit.conftest import FakeHa


def catalogue() -> list[Anime]:
    return [
        Anime("naruto", "Наруто", "Naruto", aliases=["Naruto"], episode_count=220),
        Anime("naruto-shippuden", "Наруто: Ураганные хроники", "Naruto: Shippuuden", episode_count=500),
        Anime(
            "boruto", "Боруто: Новое поколение Наруто", "Boruto: Naruto Next Generations", episode_count=293
        ),
        Anime(
            "shingeki", "Атака титанов", "Attack on Titan", aliases=["Shingeki no Kyojin"], episode_count=25
        ),
        Anime("shingeki-2", "Атака титанов 2", "Attack on Titan Season 2", episode_count=12),
        Anime("jjk", "Магическая битва", "Jujutsu Kaisen", aliases=["Jujutsu Kaisen"], episode_count=24),
    ]


class FakeLlm:
    """``async (prompt) -> text``: answers in order (the last one repeats); an exception instance is raised."""

    def __init__(self, *answers: str | BaseException, delay_s: float = 0) -> None:
        self.answers = list(answers)
        self.prompts: list[str] = []
        self.delay_s = delay_s

    async def __call__(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if self.delay_s:
            await asyncio.sleep(self.delay_s)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer


@pytest.fixture
async def filled(repo: Repo) -> Repo:
    for a in catalogue():
        await repo.upsert_anime(a)
    return repo


def make(repo: Repo, cfg: Config, llm: FakeLlm | None, **overrides: Any) -> TitleResolver:
    rcfg = dataclasses.replace(cfg.resolver, **overrides)
    return TitleResolver(repo, matching.match, rcfg, llm=llm)


# --- local pipeline -----------------------------------------------------------------------------------------------


async def test_sure_match_skips_llm(filled: Repo, cfg: Config) -> None:
    llm = FakeLlm('{"slug": "boruto"}')
    resolver = make(filled, cfg, llm)
    exact = await resolver.resolve("Наруто")  # exact title; «Наруто: Ураганные…» is also close, still sure
    assert exact.slug == "naruto" and exact.source == "sure" and not exact.llm_used
    ahead = await resolver.resolve("наруто шиппуден")  # 0.94, 15 points ahead of the runner-up
    assert ahead.slug == "naruto-shippuden" and ahead.source == "sure"
    assert (await resolver.resolve("naruto")).slug == "naruto"  # by the English title
    assert llm.prompts == []
    assert await filled.get_alias("наруто") is None  # sure matches are not cached


async def test_a_misheard_title_reaches_the_llm(repo: Repo, cfg: Config) -> None:
    """«Хоримия» heard as «Харими Наджуцу»: the whole query finds nothing, its words give the LLM a candidate."""
    await repo.upsert_anime(Anime("horimiya", "Хоримия", "Horimiya", episode_count=13))
    for a in catalogue():
        await repo.upsert_anime(a)
    llm = FakeLlm('{"slug": "horimiya"}')
    res = await make(repo, cfg, llm).resolve("Харими Наджуцу")
    assert res.slug == "horimiya" and res.source == "llm"
    assert "speech recognition" in llm.prompts[0] and "slug=horimiya" in llm.prompts[0]


async def test_slug_is_resolved_directly(filled: Repo, cfg: Config) -> None:
    llm = FakeLlm("NONE")
    res = await make(filled, cfg, llm).resolve("shingeki-2")
    assert res.slug == "shingeki-2" and res.source == "slug" and llm.prompts == []


async def test_ambiguous_llm_picks_then_cached(filled: Repo, cfg: Config) -> None:
    llm = FakeLlm('```json\n{"slug": "shingeki"}\n```')
    resolver = make(filled, cfg, llm)
    res = await resolver.resolve("титаны")
    assert res.slug == "shingeki" and res.source == "llm" and res.llm_used and 0 < res.confidence < 1
    assert len(llm.prompts) == 1
    prompt = llm.prompts[0]
    assert '"титаны"' in prompt and "NONE" in prompt and "JSON" in prompt
    assert "slug=shingeki | ru: Атака титанов | en: Attack on Titan" in prompt
    assert "also known as: Shingeki no Kyojin" in prompt and "episodes: 25" in prompt
    assert await filled.get_alias("титаны") == "shingeki"

    again = await resolver.resolve("Титаны!")  # same normalised query: instant, no second question
    assert again.slug == "shingeki" and again.source == "alias" and again.confidence == 1.0
    assert len(llm.prompts) == 1


async def test_cache_can_be_skipped_and_stale_alias_is_dropped(filled: Repo, cfg: Config) -> None:
    llm = FakeLlm('{"slug": "shingeki-2"}')
    resolver = make(filled, cfg, llm)
    await filled.set_alias("титаны", "shingeki")
    assert (await resolver.resolve("титаны")).slug == "shingeki"
    assert llm.prompts == []
    assert (await resolver.resolve("титаны", use_cache=False)).slug == "shingeki-2"  # re-asked, overwritten
    assert await filled.get_alias("титаны") == "shingeki-2"
    await filled.set_alias("колдовство", "vanished")
    res = await resolver.resolve("колдовство")
    assert res.source != "alias" and await filled.get_alias("колдовство") is None


async def test_llm_none_gives_the_list(filled: Repo, cfg: Config) -> None:
    llm = FakeLlm('{"slug": "NONE"}')
    res = await make(filled, cfg, llm).resolve("титаны")
    assert res.slug is None and res.source == "llm_none" and res.llm_used
    assert [a.slug for a in res.candidates][:2] == ["shingeki", "shingeki-2"]
    assert await filled.get_alias("титаны") is None  # NONE is not remembered


async def test_llm_timeout_falls_back(filled: Repo, cfg: Config, caplog: pytest.LogCaptureFixture) -> None:
    llm = FakeLlm('{"slug": "shingeki"}', delay_s=5)
    resolver = make(filled, cfg, llm, timeout_s=0.05)
    with caplog.at_level(logging.INFO, logger="custom_components.jutsu_tv"):
        res = await resolver.resolve("титаны")
    assert res.slug is None and res.candidates and res.llm_used
    assert await filled.get_alias("титаны") is None
    assert "event=resolve.llm" in caplog.text and "picked=error:TimeoutError" in caplog.text


@pytest.mark.parametrize(
    "answer",
    [RuntimeError("HA down"), HaError("500"), "I think it is Attack on Titan.", '{"slug": "made-up"}'],
)
async def test_llm_failure_or_nonsense_falls_back(filled: Repo, cfg: Config, answer: Any) -> None:
    res = await make(filled, cfg, FakeLlm(answer)).resolve("титаны")
    assert res.slug is None and res.candidates and await filled.get_alias("титаны") is None


async def test_failure_keeps_the_legacy_strong_pick(filled: Repo, cfg: Config) -> None:
    """0.83 vs 0.65: not "sure" (< 92), so the LLM is asked; when it fails the old rule (>= 0.85) does not pick."""
    res = await make(filled, cfg, FakeLlm(RuntimeError("x"))).resolve("нарута")
    assert res.slug is None and res.candidates[0].slug == "naruto"
    # a score the old rule accepted (>= 0.85, 0.15 ahead) but the new one does not (< 0.92) is still picked on failure
    resolver = make(filled, cfg, FakeLlm(RuntimeError("x")), sure_threshold=99)
    res = await resolver.resolve("наруто шиппуден")
    assert res.slug == "naruto-shippuden" and res.source == "legacy"


async def test_disabled_or_no_llm_is_the_old_behaviour(filled: Repo, cfg: Config) -> None:
    llm = FakeLlm('{"slug": "shingeki"}')
    off = make(filled, cfg, llm, enabled=False)
    res = await off.resolve("титаны")
    assert res.slug is None and llm.prompts == [] and await filled.get_alias("титаны") is None
    assert (await off.resolve("наруто шиппуден")).slug == "naruto-shippuden"  # strong match, as before
    plain = make(filled, cfg, None)
    assert (await plain.resolve("титаны")).slug is None


async def test_top_n_limits_the_prompt(filled: Repo, cfg: Config) -> None:
    llm = FakeLlm("NONE")
    await make(filled, cfg, llm, top_n=2).resolve("титаны")
    assert llm.prompts[0].count("slug=") == 2


# --- the site search path -----------------------------------------------------------------------------------------


async def test_empty_catalogue_uses_site_search_and_the_same_chooser(repo: Repo, cfg: Config) -> None:
    found = [catalogue()[0], catalogue()[1], catalogue()[2]]
    searches: list[str] = []

    async def search(q: str) -> list[Anime]:
        searches.append(q)
        for a in found:
            await repo.upsert_anime(a)
        return found

    llm = FakeLlm('{"slug": "boruto"}')
    resolver = make(repo, cfg, llm)
    res = await resolver.resolve("сын наруто", search=search)
    assert res.slug == "boruto" and res.source == "llm" and searches == ["сын наруто"]
    assert "slug=naruto-shippuden" in llm.prompts[0]
    again = await resolver.resolve("сын наруто", search=search)
    assert again.source == "alias" and searches == ["сын наруто"] and len(llm.prompts) == 1


async def test_site_results_one_hit_and_nothing(repo: Repo, cfg: Config) -> None:
    llm = FakeLlm("NONE")
    resolver = make(repo, cfg, llm)

    async def one(q: str) -> list[Anime]:
        return [catalogue()[3]]

    async def zero(q: str) -> list[Anime]:
        return []

    res = await resolver.resolve("zzz", search=one)
    assert res.slug == "shingeki" and res.source == "single"
    res = await resolver.resolve("zzz", search=zero)
    assert res.slug is None and res.candidates == []
    assert llm.prompts == []


async def test_search_is_skipped_when_the_catalogue_decides(filled: Repo, cfg: Config) -> None:
    async def search(q: str) -> list[Anime]:  # pragma: no cover - must not run
        raise AssertionError("site search must not run")

    llm = FakeLlm('{"slug": "jjk"}')
    resolver = make(filled, cfg, llm)
    assert (await resolver.resolve("магическая битва", search=search)).slug == "jjk"  # sure
    assert (
        await resolver.resolve("колдовская битва", search=search)
    ).slug == "jjk"  # LLM over local candidates
    assert len(llm.prompts) == 1


async def test_llm_none_locally_still_tries_the_site(filled: Repo, cfg: Config) -> None:
    async def search(q: str) -> list[Anime]:
        return [Anime("x1", "Титаны на Марсе"), Anime("x2", "Титаны Земли")]

    llm = FakeLlm("NONE", '{"slug": "x2"}')
    res = await make(filled, cfg, llm).resolve("титаны", search=search)
    assert res.slug == "x2" and len(llm.prompts) == 2 and "slug=x1" in llm.prompts[1]


# --- answer parsing -----------------------------------------------------------------------------------------------

SLUGS = ["onepiece", "onepiece-film", "naruto"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ('{"slug": "onepiece"}', "onepiece"),
        ('```json\n{"slug": "naruto"}\n```', "naruto"),
        ('Sure! {"slug": "OnePiece-Film"} hope that helps', "onepiece-film"),
        ('<think>maybe {"slug": "naruto"}</think>{"slug": "onepiece"}', "onepiece"),
        ('{"answer": "naruto"}', "naruto"),
        ('{"slug": "NONE"}', NONE),
        ('{"slug": null}', NONE),
        ("NONE", NONE),
        ("none.", NONE),
        ("onepiece", "onepiece"),
        ('"naruto"', "naruto"),
        (
            "The user means onepiece-film.",
            "onepiece-film",
        ),  # one slug mentioned: onepiece alone must not match
        ('{"slug": "bleach"}', None),  # not among the candidates
        ("onepiece or naruto, hard to say", None),
        ("", None),
        ("{not json", None),
    ],
)
def test_parse_pick(text: str, expected: str | None) -> None:
    assert parse_pick(text, SLUGS) == expected


def test_prompt_is_english_with_data_in_the_users_language() -> None:
    prompt = build_prompt("колдовская битва", [catalogue()[5]])
    assert prompt.startswith("You are a catalogue lookup helper") and "колдовская битва" in prompt
    assert "ru: Магическая битва | en: Jujutsu Kaisen" in prompt


# --- transports ---------------------------------------------------------------------------------------------------


def speech_reply(text: str) -> dict[str, Any]:
    return {"changed_states": [], "service_response": {"response": {"speech": {"plain": {"speech": text}}}}}


async def test_ha_agent_transport() -> None:
    ha = FakeHa()
    ha.service_hook = lambda d, s, data: (
        speech_reply('{"slug": "jjk"}') if (d, s) == ("conversation", "process") else None
    )
    llm = HaAgentLlm(ha, "conversation.assist_agent")
    assert await llm("which one?") == '{"slug": "jjk"}'
    [(domain, service, data)] = ha.calls
    assert (domain, service) == ("conversation", "process")
    assert data["agent_id"] == "conversation.assist_agent" and data["text"] == "which one?"
    assert "conversation_id" not in data  # every question is a fresh conversation


def test_speech_of_shapes() -> None:
    inner = {"response": {"speech": {"plain": {"speech": "hi"}}}}
    assert speech_of(inner) == "hi" and speech_of({"service_response": inner}) == "hi"
    for bad in ({}, [], {"response": {}}, speech_reply("  ")):
        with pytest.raises(ValueError):
            speech_of(bad)


async def test_openai_transport() -> None:
    seen: list[tuple[str, dict[str, Any], float]] = []

    async def post(url: str, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        seen.append((url, payload, timeout_s))
        return {"choices": [{"message": {"content": '{"slug": "naruto"}'}}]}

    llm = OpenAiLlm("http://llm.test:11435/v1/chat/completions", "model-x", timeout_s=3, post=post)
    assert await llm("q") == '{"slug": "naruto"}'
    url, payload, timeout_s = seen[0]
    assert url.endswith("/v1/chat/completions") and payload["model"] == "model-x" and timeout_s == 3
    assert payload["messages"] == [{"role": "user", "content": "q"}] and "Authorization" not in str(payload)

    async def broken(url: str, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        return {"error": "model not found"}

    with pytest.raises(ValueError):
        await OpenAiLlm("http://x", "m", post=broken)("q")


async def test_build_llm_chains_ha_then_direct(cfg: Config) -> None:
    cfg.resolver.agent_id = "conversation.test_agent"  # no agent is configured by default
    ha = FakeHa()

    def boom(domain: str, service: str, data: dict) -> Any:
        raise HaError("agent not found")

    ha.service_hook = boom

    async def post(url: str, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
        return {"choices": [{"message": {"content": "NONE"}}]}

    rcfg = dataclasses.replace(
        cfg.resolver, llm_url="http://llm.test:11435/v1/chat/completions", llm_model="m"
    )
    llm = build_llm(rcfg, ha, post=post)
    assert isinstance(llm, ChainLlm) and await llm("q") == "NONE"  # HA failed, the direct endpoint answered
    assert len(ha.calls) == 1

    assert isinstance(build_llm(cfg.resolver, ha), HaAgentLlm)
    assert isinstance(build_llm(rcfg, None, post=post), OpenAiLlm)  # --fake-tv: no HA, direct only
    assert build_llm(cfg.resolver, None) is None  # nothing configured
    assert build_llm(dataclasses.replace(rcfg, enabled=False), ha) is None
    assert build_llm(dataclasses.replace(cfg.resolver, agent_id=""), ha) is None

    both_fail = build_llm(rcfg, ha, post=_failing_post)
    with pytest.raises(RuntimeError, match="down"):
        await both_fail("q")  # type: ignore[misc]


async def _failing_post(url: str, payload: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    raise RuntimeError("down")


# --- service integration ------------------------------------------------------------------------------------------


def two_films(site: FakeSite) -> None:
    extra = demo_catalogue()[0]
    extra.slug, extra.title_ru, extra.aliases = "onepiece-film", "Ван Пис: фильмы", []
    site.catalogue.append(extra)


async def test_service_llm_pick_plays_and_is_cached(
    clock: FakeClock, service: Service, site: FakeSite, repo: Repo
) -> None:
    two_films(site)
    llm = FakeLlm('{"slug": "onepiece-film"}')
    service.resolver.llm = llm
    r = await clock.drive(service.play("ван"))
    assert r.ok and "Ван Пис: фильмы" in r.text and len(llm.prompts) == 1
    assert await repo.get_alias("ван") == "onepiece-film"
    await clock.drive(service.stop())
    r = await clock.drive(service.play("ван"))  # cached: no second question, no site search
    assert r.ok and "Ван Пис: фильмы" in r.text and len(llm.prompts) == 1
    assert [c for c in site.calls if c[0] == "search"] == [("search", "ван")]


async def test_service_llm_none_or_failure_shows_the_list(
    clock: FakeClock, service: Service, site: FakeSite
) -> None:
    two_films(site)
    for answer in ("NONE", RuntimeError("HA down")):
        service.resolver.llm = FakeLlm(answer)
        r = await clock.drive(service.play("ван", chat_id="c1"))
        assert r.text.startswith("Что именно? 1. Ван Пис  2. Ван Пис: фильмы") and r.data["list"]
    r = await clock.drive(service.pick(2, "c1"))
    assert r.ok and "Ван Пис: фильмы" in r.text


async def test_service_sure_match_never_asks(clock: FakeClock, service: Service) -> None:
    llm = FakeLlm("NONE")
    service.resolver.llm = llm
    r = await clock.drive(service.play("ван пис"))
    assert r.ok and llm.prompts == []
