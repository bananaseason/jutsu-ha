"""Recommendations through the service: «порекомендуй …» in Telegram with its buttons, the HTTP route, the dashboard
sensor, hiding, «ещё», the daily rebuild. AniList is mocked with recorded-shape pages, the LLM is a fake."""

from __future__ import annotations

import itertools
import json

import pytest

from custom_components.jutsu_tv.artwork import HttpProviders
from custom_components.jutsu_tv.core import commands, lists
from custom_components.jutsu_tv.core.models import Anime, Episode, Season
from custom_components.jutsu_tv.core.service import Service
from custom_components.jutsu_tv.fakes import FakeClock, FakeNotifier, FakeSite
from custom_components.jutsu_tv.i18n import t
from tests.unit.conftest import StepClock
from tests.unit.test_artwork import Api, fixture, ok
from tests.unit.test_library_service import datas, texts
from tests.unit.test_recommend import ISEKAI_FILTER, FakeLlm, jutsu_search

_ids = itertools.count(1000, 100)  # episode ids that never collide (hash() differs per run)


def show(slug: str, ru: str, en: str = "", episodes: int = 3) -> Anime:
    base = next(_ids)
    eps = [
        Episode(anime_slug=slug, number=i, path=f"{slug}/episode-{i}.html", id=base + i)
        for i in range(1, episodes + 1)
    ]
    return Anime(
        slug, ru, en, poster_url=f"https://example.invalid/{slug}.jpg", seasons=[Season(None, episodes=eps)]
    )


SITE = [
    show(
        "rezero",
        "С нуля: Пособие по выживанию в альтернативном мире",
        "Re: Zero kara Hajimeru Isekai Seikatsu",
    ),
    show("mushoku-tensei", "Реинкарнация безработного", "Mushoku Tensei: Isekai Ittara Honki Dasu"),
    show("konosuba", "Этот прекрасный мир", "Kono Subarashii Sekai ni Shukufuku wo!"),
    show("overlord", "Повелитель", "Overlord"),
    show("tate-no-yuusha", "Восхождение героя щита", "Tate no Yuusha no Nariagari"),
]
REQUEST = "порекомендуй исекай с хорошим рейтингом, который я не смотрел"


def pages(api: Api, times: int = 1) -> None:
    for _ in range(times):
        api.anilist += [
            ok(fixture("anilist_discover_isekai.json")),
            ok(fixture("anilist_discover_isekai_p2.json")),
        ]


@pytest.fixture
def api() -> Api:
    return Api()


@pytest.fixture
def llm() -> FakeLlm:
    return FakeLlm(
        ISEKAI_FILTER,
        json.dumps(
            {
                "rezero": "Петля смертей и душевные драмы.",
                "mushoku-tensei": "Взрослый герой начинает жизнь заново.",
                "konosuba": "Комедия про неудачливую партию.",
                "tate-no-yuusha": "Предательство и месть.",
                "overlord": "Игрок в роли властелина.",
            }
        ),
    )


@pytest.fixture
async def rec_service(service: Service, site: FakeSite, api: Api, llm: FakeLlm) -> Service:
    site.catalogue = list(SITE)

    async def search(query: str, *, limit: int = 10) -> list[Anime]:
        return jutsu_search(site.catalogue, query, limit)

    site.search = search  # type: ignore[method-assign]  # jut.su's punctuation-blind substring search
    step = StepClock()
    providers = HttpProviders(api.client(), per_minute=600, clock=step, sleep=step.sleep)
    service.parse = commands.parse  # the real grammar, not the test double
    flow = service.enable_recommendations(providers, llm)
    flow.schedule_refresh = lambda: None  # type: ignore[method-assign]  # the background rebuild has its own test
    service.cfg.recommend.limit = 2
    return service


# --- the grammar --------------------------------------------------------------------------------------------------------


def test_command_grammar_for_recommendations() -> None:
    cmd = commands.parse(REQUEST)
    assert cmd.kind == "recommend" and cmd.query == "исекай с хорошим рейтингом который я не смотрел"
    assert (
        commands.parse("что посмотреть").kind == "recommend"
        and commands.parse("что посмотреть").query is None
    )
    assert commands.parse("Что посмотреть короткое?").query == "короткое"
    assert commands.parse("посоветуй что-нибудь смешное").query == "смешное"
    assert commands.parse("порекомендуй").query is None
    assert commands.parse("рекомендации").kind == "recommend"
    assert commands.parse("/recommend isekai").kind == "recommend"
    # neighbours keep their meaning
    assert commands.parse("что я смотрю").kind == "watching" and commands.parse("что нового").kind == "new"
    assert commands.parse("смотри ван пис").kind == "play"
    assert lists.parse_callback("rec:play:rezero").kind == "rec_play"
    assert lists.parse_callback("rec:hide:rezero").slug == "rezero"
    assert lists.parse_callback("rec:more").kind == "rec_more"
    assert lists.parse_callback("rec:nope:x") is None and lists.parse_callback("rec:play:") is None


# --- Telegram -----------------------------------------------------------------------------------------------------------


async def test_recommend_command_sends_cards_with_buttons(
    rec_service: Service, api: Api, llm: FakeLlm
) -> None:
    pages(api)
    r = await rec_service.command(REQUEST, "c1", "telegram")
    assert r.ok and not r.edit and r.data["list"] is True
    assert "исекай с хорошим рейтингом" in r.text.splitlines()[0]
    assert "1. С нуля: Пособие по выживанию в альтернативном мире ★ 8.6 · 2020 · 25 серий" in r.text
    assert "Петля смертей и душевные драмы." in r.text and "★ 8.3 · 2021 · 11 серий" in r.text
    assert datas(r.keyboard) == [
        ["rec:play:rezero", "rec:info:rezero", "rec:hide:rezero"],
        ["rec:play:mushoku-tensei", "rec:info:mushoku-tensei", "rec:hide:mushoku-tensei"],
        ["rec:more"],
    ]
    assert texts(r.keyboard)[0][1:] == ["ℹ", "скрыть"] and texts(r.keyboard)[-1] == ["ещё"]
    assert texts(r.keyboard)[0][0].startswith("▶ С нуля: Пособие")
    assert [i["slug"] for i in r.data["items"]] == ["rezero", "mushoku-tensei"]
    assert llm.filter_calls == 1 and llm.why_calls == 1
    # the picks are first-class citizens now: ratings in the cache, posters served by the proxy
    assert (await rec_service.repo.get_meta("rezero")).rating == 8.6
    assert rec_service.proxy.image_url("rezero") is not None
    for row in r.keyboard:
        for text, data in row:
            assert len(data.encode()) <= lists.MAX_DATA_BYTES and text


async def test_bare_command_uses_the_default_request(rec_service: Service, api: Api, llm: FakeLlm) -> None:
    pages(api)
    r = await rec_service.command("что посмотреть", "c1", "telegram")
    assert r.ok and r.text.startswith(t("recommend.header_default"))
    assert "что посмотреть" in llm.prompts[0]


async def test_play_button_starts_episode_one(rec_service: Service, api: Api, clock: FakeClock) -> None:
    pages(api)
    await rec_service.command(REQUEST, "c1", "telegram")
    r = await clock.drive(rec_service.callback("rec:play:rezero", "c1", 7))
    assert r.ok and not r.edit and r.toast
    session = rec_service.tracker.session
    assert session is not None and session.episode.anime_slug == "rezero" and session.episode.number == 1
    # an anime the catalogue never played is fetched on the way: it has episodes now
    assert await rec_service.repo.list_episodes("rezero")


async def test_play_button_resumes_a_started_episode(
    rec_service: Service, api: Api, clock: FakeClock
) -> None:
    pages(api)
    await rec_service.command(REQUEST, "c1", "telegram")
    await clock.drive(rec_service.callback("rec:play:rezero", "c1", 7))
    await clock.run(70)
    await rec_service.stop()
    again = await clock.drive(rec_service.callback("rec:play:rezero", "c1", 7))
    assert again.ok and rec_service.tracker.session.episode.number == 1


async def test_hide_button_removes_the_card_and_remembers(rec_service: Service, api: Api) -> None:
    pages(api)
    await rec_service.command(REQUEST, "c1", "telegram")
    r = await rec_service.callback("rec:hide:rezero", "c1", 7)
    assert r.ok and r.edit and r.toast == t("recommend.toast_hidden")
    assert datas(r.keyboard) == [
        ["rec:play:mushoku-tensei", "rec:info:mushoku-tensei", "rec:hide:mushoku-tensei"],
        ["rec:more"],
    ]
    assert "С нуля" not in r.text and "1. Реинкарнация безработного" in r.text  # renumbered
    assert await rec_service.recs.recommender.hidden() == ["rezero"]
    last = await rec_service.callback("rec:hide:mushoku-tensei", "c1", 7)
    assert (
        last.edit
        and last.text == t("recommend.hidden", title="Реинкарнация безработного")
        and not last.keyboard
    )
    # never suggested again
    pages(api)
    again = await rec_service.command(REQUEST, "c1", "telegram")
    slugs = [i["slug"] for i in again.data["items"]]
    assert "rezero" not in slugs and "mushoku-tensei" not in slugs


async def test_more_button_sends_the_next_picks_without_repeats(rec_service: Service, api: Api) -> None:
    pages(api, 2)
    first = await rec_service.command(REQUEST, "c1", "telegram")
    more = await rec_service.callback("rec:more", "c1", 7)
    assert more.ok and not more.edit  # a new message: the cards above stay usable
    shown = [i["slug"] for i in first.data["items"]]
    nxt = [i["slug"] for i in more.data["items"]]
    assert not set(shown) & set(nxt) and nxt  # never the same title twice
    assert datas(more.keyboard)[-1] == ["rec:more"]
    state = await rec_service.repo.get_setting("recommend.chat:c1")
    assert state["shown"] == [*shown, *nxt] and state["filter"]["tags"] == ["Isekai"]
    assert rec_service.recs.recommender.llm.filter_calls == 1  # the parsed filter is reused, not asked again


async def test_more_runs_dry_and_stale_buttons_expire(rec_service: Service, api: Api) -> None:
    expired = await rec_service.callback("rec:more", "nobody", 1)
    assert not expired.ok and expired.toast == t("library.expired")
    pages(api, 6)
    await rec_service.command(REQUEST, "c1", "telegram")
    rec_service.cfg.recommend.limit = 10
    await rec_service.callback("rec:more", "c1", 1)
    dry = await rec_service.callback("rec:more", "c1", 1)
    assert not dry.ok and dry.toast == t("recommend.more_empty")
    # a day later the buttons are stale
    state = await rec_service.repo.get_setting("recommend.chat:c1")
    state["at"] = "2020-01-01T00:00:00+00:00"
    await rec_service.repo.set_setting("recommend.chat:c1", state)
    assert (await rec_service.callback("rec:more", "c1", 1)).toast == t("library.expired")


async def test_nothing_to_recommend_and_anilist_down(rec_service: Service, api: Api) -> None:
    from tests.unit.test_artwork import status

    api.anilist = [status(500)]
    down = await rec_service.command("порекомендуй комедию", "c1", "telegram")
    assert not down.ok and down.text == t("recommend.unavailable")
    api.anilist = [ok({"data": {"Page": {"pageInfo": {"hasNextPage": False}, "media": []}}})]
    empty = await rec_service.command("порекомендуй комедию", "c1", "telegram")
    assert not empty.ok and empty.text == t("recommend.empty")


async def test_voice_sends_the_list_to_telegram(
    rec_service: Service, api: Api, notifier: FakeNotifier
) -> None:
    pages(api)
    r = await rec_service.command(REQUEST, "c1", "voice")
    assert r.text == t("voice.list_sent") and notifier.keyboards[-1]
    assert "★ 8.6" in notifier.sent[-1] and notifier.sent_kinds[-1] == "voice_replies"


async def test_disabled_service_answers_politely(service: Service) -> None:
    service.parse = commands.parse
    assert service.recs is None
    r = await service.command("порекомендуй комедию", "c1", "telegram")
    assert r.handled and not r.ok and r.text == t("recommend.disabled")
    assert (await service.callback("rec:more", "c1", 1)).toast == t("recommend.disabled")
    assert (await service.recommend_api("комедия"))["ok"] is False and not await service.recommend_due()


# --- the recommendations row ----------------------------------------------------------------------------------------------


async def test_row_is_stored_pushed_and_survives_in_every_library_push(
    rec_service: Service, api: Api, notifier: FakeNotifier
) -> None:
    assert await rec_service.recommend_due() and await rec_service.recs.sensor() is None
    pages(api)
    body = await rec_service.recommend_api("исекай с хорошим рейтингом")
    assert body["ok"] and body["query"] == "исекай с хорошим рейтингом" and body["filter"]["min_score"] == 7.5
    top = body["items"][0]
    assert top["slug"] == "rezero" and top["rating"] == 8.6 and top["blurb"] == top["why"]
    assert (
        top["poster"].endswith("/poster/rezero")
        and top["genres"][:1] == ["Drama"]
        and top["following"] is False
    )
    assert not await rec_service.recommend_due()  # fresh
    await rec_service.push_library()
    push = next(s for s in reversed(notifier.states) if "recommendations" in s.get("entities", {}))
    row = push["entities"]["recommendations"]
    assert row["state"] == len(body["items"]) and row["attributes"]["query"] == "исекай с хорошим рейтингом"
    assert row["attributes"]["items"][0]["slug"] == "rezero"
    notifier.states.clear()
    await rec_service.push_library()  # the heartbeat pushes it again (a reload must not lose it)
    assert any("recommendations" in s.get("entities", {}) for s in notifier.states)


async def test_a_typed_request_is_kept_for_the_next_start(rec_service: Service, api: Api) -> None:
    pages(api)
    assert await rec_service.repo.get_setting("ui.recommend_query") is None
    await rec_service.recommend_api("  исекай   с хорошим рейтингом ")
    assert await rec_service.repo.get_setting("ui.recommend_query") == "исекай с хорошим рейтингом"
    pages(api)
    await rec_service.recommend_api("")  # the default request is not a typed one
    assert await rec_service.repo.get_setting("ui.recommend_query") == "исекай с хорошим рейтингом"


async def test_row_goes_stale_after_a_day_and_hide_drops_the_tile(
    rec_service: Service, api: Api, wall, clock: FakeClock
) -> None:
    pages(api)
    await rec_service.recommend_api("")
    stored = await rec_service.repo.get_setting("recommend.ha")
    assert stored["query"] == "что посмотреть" and stored["items"]
    clock.now += 25 * 3600  # the wall clock follows the fake one
    assert await rec_service.recommend_due()
    await rec_service.recs._drop_from_row("rezero")
    assert "rezero" not in {i["slug"] for i in (await rec_service.repo.get_setting("recommend.ha"))["items"]}


async def test_bot_recommendation_rebuilds_the_row_with_the_default_request(
    rec_service: Service, api: Api, llm: FakeLlm
) -> None:
    pages(api, 2)
    del rec_service.recs.schedule_refresh  # back to the real one
    await rec_service.command(REQUEST, "c1", "telegram")
    await rec_service.recs._task  # the background rebuild after the bot's recommendation
    stored = await rec_service.repo.get_setting("recommend.ha")
    assert stored["query"] == "что посмотреть" and stored["items"]
