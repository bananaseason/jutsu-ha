"""Everyday home verbs («запусти», «включи», «поставь», «найди», «стоп» …) in a chat shared with an AI assistant
(«Запусти робот-пылесос» must not answer «Не нашёл … на jut.su»). A command word that also fits the home
takes the text only when the text itself says "anime" or the catalogue knows the title; otherwise ``Reply(False, "")``:
no site request, no LLM, no alias written."""

from __future__ import annotations

import logging
from functools import partial

import pytest

from custom_components.jutsu_tv.core import commands
from custom_components.jutsu_tv.core.commands import Command
from custom_components.jutsu_tv.core.matching import normalize
from custom_components.jutsu_tv.core.service import Service
from custom_components.jutsu_tv.fakes import FakeClock, FakeSite
from custom_components.jutsu_tv.i18n import t
from tests.unit.conftest import LEGACY_ROOMS

parse = partial(commands.parse, rooms=LEGACY_ROOMS)

# --- the parser -----------------------------------------------------------------------------------------------------

GENERIC_PLAY = [
    "включи ван пис",
    "запусти ван пис",
    "поставь ван пис",
    "покажи ван пис",
    "давай ван пис",
    "вруби ван пис",
    "play ван пис",
    "продолжи ван пис",
    "следующая ван пис",
]
SPECIFIC_PLAY = [
    "смотри ван пис",
    "смотреть ван пис",
    "посмотрим ван пис",
    "хочу посмотреть ван пис",
    "хочу смотреть ван пис",
    "watch ван пис",
    "включи аниме ван пис",
    "запусти ван пис 5 серия",
    "включи ван пис серию 5",
    "поставь ван пис 2 сезон",
    "включи ван пис s2e3",
    "включи ван пис 2x3",
    "запусти anime ван пис",
    "запусти ван пис с jut.su",
    "/watch_onepiece_5",
]


@pytest.mark.parametrize("text", GENERIC_PLAY)
def test_a_home_verb_is_generic(text: str) -> None:
    cmd = parse(text)
    assert cmd.kind == "play" and not cmd.specific


@pytest.mark.parametrize("text", SPECIFIC_PLAY)
def test_an_anime_verb_or_word_is_specific(text: str) -> None:
    cmd = parse(text)
    assert cmd.kind == "play" and cmd.specific


def test_a_bare_trailing_number_is_no_anime_word() -> None:
    cmd = parse("поставь будильник на 7")
    assert cmd.kind == "play" and cmd.query == "будильник на" and cmd.episode == 7 and not cmd.specific


def test_the_anime_word_is_seen_before_the_fillers_are_stripped() -> None:
    cmd = parse("включи аниме фрирен")
    assert cmd.query == "фрирен" and cmd.specific


@pytest.mark.parametrize(
    ("text", "specific"),
    [
        ("найди мой телефон", False),
        ("найди аниме про ниндзя", True),
        ("найди ван пис 5 серия", True),
        ("следи за погодой", False),
        ("следи за аниме ван пис", True),
        ("не следи за ван пис", False),
        ("не следи за аниме ван пис", True),
    ],
)
def test_search_and_follow_are_specific_with_an_anime_word(text: str, specific: bool) -> None:
    cmd = parse(text)
    assert cmd.kind in ("search", "follow", "unfollow") and cmd.specific is specific


@pytest.mark.parametrize(
    "text",
    [
        "останови пылесос",
        "стоп музыка",
        "хватит музыки",
        "выключи свет",
        "приостанови пылесос",
        "пауза музыка",
        "поставь на паузу музыку",
        "качество воздуха",
        "качество воздуха в спальне",
    ],
)
def test_home_phrases_are_not_ours(text: str) -> None:
    assert parse(text) == Command()


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("стоп", "stop"),
        ("останови", "stop"),
        ("останови серию", "stop"),
        ("стоп аниме", "stop"),
        ("хватит", "stop"),
        ("пауза", "pause"),
        ("поставь на паузу", "pause"),
        ("пауза пожалуйста", "pause"),
        ("приостанови", "pause"),
        ("качество", "quality"),
        ("качество 720", "quality"),
        ("720", "quality"),
        ("720p", "quality"),
        ("качество 999", "quality"),
    ],
)
def test_the_real_controls_stay(text: str, kind: str) -> None:
    assert parse(text).kind == kind


def test_a_lone_number_is_bare_an_explicit_pick_is_not() -> None:
    assert parse("22").bare and parse("2").bare
    for text in ("номер 2", "вариант 2", "включи 2", "смотри 2"):
        cmd = parse(text)
        assert cmd.kind == "pick" and cmd.number == 2 and not cmd.bare


@pytest.mark.parametrize("text", ["следующий трек", "продолжи уборку", "предыдущая песня"])
def test_next_prev_continue_with_a_text_are_generic_plays(text: str) -> None:
    cmd = parse(text)
    assert cmd.kind == "play" and not cmd.specific


@pytest.mark.parametrize(
    ("text", "kind"), [("следующая", "next"), ("продолжи", "continue"), ("дальше", "continue")]
)
def test_the_lone_words_are_as_before(text: str, kind: str) -> None:
    assert parse(text).kind == kind


# --- the service ----------------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def real_parser(service: Service) -> None:
    service.parse = parse


@pytest.fixture
def no_resolver(service: Service) -> list[str]:
    """A home text must never reach the resolver (the only place that asks an LLM and writes ``title_alias``)."""
    reached: list[str] = []

    async def boom(query: str, **kwargs):
        reached.append(query)
        raise AssertionError(f"the resolver was asked about {query!r}")

    service.resolver.resolve = boom  # type: ignore[method-assign]
    return reached


class Records(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)

    def text(self) -> str:
        return "\n".join(r.getMessage() for r in self.records)


@pytest.fixture
def logs(service: Service) -> Records:
    handler = Records()
    handler.setLevel(logging.DEBUG)
    service.log.addHandler(handler)
    service.log.setLevel(logging.DEBUG)
    return handler


async def know(service: Service, clock: FakeClock, query: str = "ван пис") -> None:
    """Fill the local catalogue the way an earlier command with a site hit does."""
    await clock.drive(service.search(query, "seed"))


async def ask(service: Service, clock: FakeClock, text: str, chat: str = "c1"):
    return await clock.drive(service.command(text, chat, "telegram"))


async def test_the_robot_vacuum_is_the_assistants(
    service: Service, site: FakeSite, clock: FakeClock, no_resolver: list[str], logs: Records
) -> None:
    r = await ask(service, clock, "Запусти робот-пылесос")
    assert not r.handled and r.text == ""
    assert site.calls == [] and no_resolver == []  # no site request, no LLM
    assert await service.repo.get_alias(normalize("робот пылесос")) is None
    assert "event=command.not_ours" in logs.text() and "kind=play" in logs.text()


@pytest.mark.parametrize(
    "text",
    [
        "поставь будильник на 7",
        "включи свет на кухне",
        "покажи погоду",
        "давай включим свет",
        "включи музыку в спальне",
        "следующий трек",
        "продолжи уборку",
        "предыдущая песня",
        "останови пылесос",
        "стоп музыка",
        "приостанови пылесос",
        "пауза музыка",
        "качество воздуха",
    ],
)
async def test_home_texts_cost_nothing(
    service: Service, site: FakeSite, clock: FakeClock, no_resolver: list[str], text: str
) -> None:
    r = await ask(service, clock, text)
    assert not r.handled and r.text == ""
    assert site.calls == [] and no_resolver == [] and service.tracker.session is None


@pytest.mark.parametrize(
    "text",
    ["включи ван пис", "запусти ван пис", "включи ван пис в спальне", "включи ван пнс", "поставь Ван Пис"],
)
async def test_a_known_title_plays_under_a_home_verb(
    service: Service, site: FakeSite, clock: FakeClock, players, text: str
) -> None:
    await know(service, clock)
    site.calls.clear()
    r = await ask(service, clock, text)
    assert r.handled and r.ok and r.text.startswith("▶️ Ван Пис, 1 серия")
    assert ("search", "ван пис") not in site.calls


async def test_a_known_title_with_an_episode_plays_it(service: Service, clock: FakeClock, players) -> None:
    await know(service, clock)
    r = await ask(service, clock, "включи ван пис 5 серия")
    assert r.handled and r.ok and r.text.startswith("▶️ Ван Пис, 5 серия")


async def test_a_known_slug_plays(service: Service, clock: FakeClock, players) -> None:
    await know(service, clock)
    r = await ask(service, clock, "запусти onepiece")
    assert r.handled and r.ok and r.text.startswith("▶️ Ван Пис")


@pytest.mark.parametrize(
    "text", ["включи аниме ничего такого", "смотри ничего такого", "watch ничего такого"]
)
async def test_an_anime_verb_or_word_keeps_the_resolver_and_not_found(
    service: Service, site: FakeSite, clock: FakeClock, text: str
) -> None:
    r = await ask(service, clock, text)
    assert r.handled and not r.ok and r.text == t("error.not_found", query="ничего такого")
    assert ("search", "ничего такого") in site.calls


async def test_a_search_that_finds_nothing_is_the_assistants(
    service: Service, site: FakeSite, clock: FakeClock, logs: Records
) -> None:
    r = await ask(service, clock, "найди мой телефон")
    assert not r.handled and r.text == "" and ("search", "мой телефон") in site.calls
    assert "event=command.not_ours" in logs.text() and "kind=search" in logs.text()


async def test_a_search_with_the_word_anime_says_not_found(service: Service, clock: FakeClock) -> None:
    r = await ask(service, clock, "найди аниме мой телефон")
    assert r.handled and not r.ok and r.text == t("search.empty", query="мой телефон")


async def test_a_search_that_finds_something_lists_it(service: Service, clock: FakeClock) -> None:
    r = await ask(service, clock, "найди ван пис")
    assert r.handled and r.data["list"] and r.text.startswith("Нашёл: 1. Ван Пис")


async def test_follow_and_unfollow_of_an_unknown_text_are_the_assistants(
    service: Service, clock: FakeClock
) -> None:
    for text in ("следи за погодой", "не следи за погодой"):
        r = await ask(service, clock, text)
        assert not r.handled and r.text == "", text
    r = await ask(service, clock, "не следи за аниме погодой")
    assert r.handled and r.text == t("error.not_found", query="погодой")


async def test_stop_and_pause_with_nothing_else_still_work(service: Service, clock: FakeClock) -> None:
    assert (await ask(service, clock, "стоп")).text == t("stop.nothing")
    assert (await ask(service, clock, "останови серию")).text == t("stop.nothing")
    assert (await ask(service, clock, "поставь на паузу")).text == t("pause.nothing")
    assert (await ask(service, clock, "пауза")).text == t("pause.nothing")


async def test_stop_a_vacuum_does_not_stop_the_episode(service: Service, clock: FakeClock, players) -> None:
    await clock.drive(service.play("onepiece"))
    assert service.tracker.is_active()
    for text in ("останови пылесос", "стоп музыка", "приостанови пылесос", "пауза музыка"):
        r = await ask(service, clock, text)
        assert not r.handled, text
    assert service.tracker.is_active()
    r = await ask(service, clock, "стоп")
    assert r.handled and not service.tracker.is_active()


async def test_quality_commands(service: Service, clock: FakeClock) -> None:
    assert (await ask(service, clock, "качество воздуха")).handled is False
    assert (await ask(service, clock, "качество 720")).handled is True


# --- a lone room phrase ---------------------------------------------------------------------------------------------


async def test_a_lone_room_phrase_with_nothing_to_move_is_the_assistants(
    service: Service, clock: FakeClock, logs: Records
) -> None:
    r = await ask(service, clock, "в спальне")
    assert not r.handled and r.text == ""
    assert "event=command.not_ours" in logs.text()


async def test_a_lone_room_phrase_does_not_move_the_running_episode(
    service: Service, clock: FakeClock, players
) -> None:
    """Watching in the living room, «Где включить свет?» → «в спальне»: the episode stays where it is."""
    await clock.drive(service.play("onepiece", target="living_room"))
    await clock.run(40)
    r = await ask(service, clock, "в спальне")
    assert not r.handled and r.text == ""
    assert service.tracker.session.target == "living_room" and not players["cast"].url


async def test_a_verb_with_a_room_moves_the_running_episode(
    service: Service, clock: FakeClock, players
) -> None:
    await clock.drive(service.play("onepiece", target="living_room"))
    await clock.run(40)
    r = await ask(service, clock, "продолжи в спальне")
    assert r.handled and r.ok and "спальне" in r.text and players["cast"].url


async def test_a_lone_room_phrase_answers_a_title_left_to_the_assistant(
    service: Service, clock: FakeClock, players
) -> None:
    r = await ask(service, clock, "наруто")
    assert not r.handled  # a bare title: the assistant asks «где включить?»
    r = await ask(service, clock, "в спальне")
    assert r.handled and r.ok and r.text.startswith("▶️ Наруто") and players["cast"].url


async def test_a_home_verb_text_is_not_remembered_for_the_short_answer(
    service: Service, clock: FakeClock, players, site: FakeSite
) -> None:
    """«включи наруто» (not in the catalogue, the site knows it) is the assistant's, and so is «в спальне» after it:
    a remembered «включи свет» would send «свет» through the full resolver on the room answer."""
    assert not (await ask(service, clock, "включи наруто")).handled
    r = await ask(service, clock, "в спальне")
    assert not r.handled and r.text == ""
    assert not players["cast"].url and site.calls == []


async def test_a_room_answer_to_a_home_question_is_the_assistants(service: Service, clock: FakeClock) -> None:
    assert not (await ask(service, clock, "включи свет")).handled
    assert not (await ask(service, clock, "в спальне")).handled  # «где?» answered: the assistant's


# --- a bare number --------------------------------------------------------------------------------------------------


async def test_a_bare_number_with_no_list_is_the_assistants(service: Service, clock: FakeClock) -> None:
    r = await ask(service, clock, "22")
    assert not r.handled and r.text == ""


async def test_a_bare_number_outside_the_list_is_the_assistants(service: Service, clock: FakeClock) -> None:
    await ask(service, clock, "найди ван пис")
    r = await ask(service, clock, "22")
    assert not r.handled
    assert await service.repo.get_pending("c1", ttl_s=600) is not None  # the list is still there


async def test_a_bare_number_picks_from_the_list(service: Service, clock: FakeClock, players) -> None:
    await ask(service, clock, "найди ван пис")
    r = await ask(service, clock, "1")
    assert r.handled and r.ok and r.text.startswith("▶️ Ван Пис")


@pytest.mark.parametrize("text", ["номер 2", "включи 2", "смотри 2", "вариант 2"])
async def test_an_explicit_pick_without_a_list_answers_as_before(
    service: Service, clock: FakeClock, text: str
) -> None:
    r = await ask(service, clock, text)
    assert r.handled and r.text == t("pick.expired")
