"""Table-driven parser tests: the chat command examples plus voice forms, numerals and edge cases."""

from __future__ import annotations

from functools import partial

import pytest

from custom_components.jutsu_tv.core import commands
from custom_components.jutsu_tv.core.commands import (
    Command,
    Rooms,
    fold_numbers,
    lone_play,
    normalize,
    number_word,
    split_spec,
)
from tests.unit.conftest import LEGACY_ROOMS

parse = partial(commands.parse, rooms=LEGACY_ROOMS)

C = Command

# (text, expected Command) — ``verb`` is checked only when the expectation sets it
UX_TABLE: list[tuple[str, Command]] = [
    # chat commands, row by row
    ("смотри ван пис", C(kind="play", query="ван пис", verb="смотри")),
    ("включи ван пис", C(kind="play", query="ван пис", verb="включи")),
    ("ван пис", C(kind="play", query="ван пис", verb=None)),
    ("смотри ван пис 15", C(kind="play", query="ван пис", episode=15, verb="смотри")),
    ("ван пис 2 сезон 3 серия", C(kind="play", query="ван пис", season=2, episode=3)),
    ("ван пис s2e3", C(kind="play", query="ван пис", season=2, episode=3)),
    ("продолжи", C(kind="continue", verb="продолжи")),
    ("дальше", C(kind="continue", verb="дальше")),
    ("продолжить", C(kind="continue", verb="продолжить")),
    ("следующая", C(kind="next", verb="следующая")),
    ("некст", C(kind="next", verb="некст")),
    ("следующая серия", C(kind="next", verb="следующая")),
    ("предыдущая", C(kind="prev", verb="предыдущая")),
    ("стоп", C(kind="stop", verb="стоп")),
    ("выключи", C(kind="stop", verb="выключи")),
    ("хватит", C(kind="stop", verb="хватит")),
    ("пауза", C(kind="pause", verb="пауза")),
    ("играй", C(kind="resume", verb="играй")),
    ("качество 720", C(kind="quality", quality=720, verb="качество")),
    ("1080", C(kind="quality", quality=1080)),
    ("480", C(kind="quality", quality=480)),
    ("что я смотрю", C(kind="watching", verb="что я смотрю")),
    ("что смотрю", C(kind="watching", verb="что смотрю")),
    ("новые серии", C(kind="new", verb="новые серии")),
    ("что нового", C(kind="new", verb="что нового")),
    ("следить за фрирен", C(kind="follow", query="фрирен", verb="следить за")),
    ("подпишись на фрирен", C(kind="follow", query="фрирен", verb="подпишись на")),
    ("не следить за фрирен", C(kind="unfollow", query="фрирен", verb="не следить за")),
    ("отпишись от фрирен", C(kind="unfollow", query="фрирен", verb="отпишись от")),
    ("за чем слежу", C(kind="following", verb="за чем слежу")),
    ("подписки", C(kind="following", verb="подписки")),
    ("найди ван пис", C(kind="search", query="ван пис", verb="найди")),
    ("есть ли ван пис", C(kind="search", query="ван пис", verb="есть ли")),
    ("смотри ван пис в спальне", C(kind="play", query="ван пис", target="bedroom", verb="смотри")),
    ("продолжи в гостиной", C(kind="continue", target="living_room", verb="продолжи")),
    ("в спальне", C(kind="continue", target="bedroom", verb="target")),
    ("автоплей выкл", C(kind="autoplay", on=False, verb="автоплей")),
    ("автоплей вкл", C(kind="autoplay", on=True, verb="автоплей")),
    ("статус", C(kind="status", verb="статус")),
    ("что с аниме", C(kind="status", verb="что с аниме")),
    ("помощь", C(kind="help", verb="помощь")),
    ("команды", C(kind="help", verb="команды")),
    ("2", C(kind="pick", number=2)),
    ("смотри 1", C(kind="pick", number=1, verb="смотри")),
    # §2 voice forms
    ("продолжи аниме", C(kind="continue", verb="продолжи")),
    ("стоп аниме", C(kind="stop", verb="стоп")),
    ("что нового в аниме", C(kind="new", verb="что нового")),
    ("залогинь аниме", C(kind="login", verb="залогинь")),
    # §11 / §6: things that are not ours
    ("выключи телек", C(kind="none")),
    ("выключи свет в коридоре", C(kind="none")),
    ("", C(kind="none")),
    ("   ", C(kind="none")),
    (
        "как дела",
        C(kind="play", query="как дела", verb=None),
    ),  # bare text: service decides by catalogue match
    # notification deep link
    ("/watch_onepiece_1130", C(kind="play", query="onepiece", episode=1130, verb="watch")),
    ("watch_onepiece_1130", C(kind="play", query="onepiece", episode=1130, verb="watch")),
]

EXTRA_TABLE: list[tuple[str, Command]] = [
    ("Смотри, Ван Пис!", C(kind="play", query="ван пис", verb="смотри")),
    ("СМОТРИ ВАН ПИС", C(kind="play", query="ван пис", verb="смотри")),
    ("смотри аниме ван пис", C(kind="play", query="ван пис", verb="смотри")),
    ("хочу посмотреть ван пис", C(kind="play", query="ван пис", verb="хочу посмотреть")),
    ("давай ван пис", C(kind="play", query="ван пис", verb="давай")),
    ("продолжи ван пис", C(kind="play", query="ван пис", verb="продолжи")),
    ("смотри ван пис 2 сезон", C(kind="play", query="ван пис", season=2, verb="смотри")),
    ("ван пис сезон 2 серия 3", C(kind="play", query="ван пис", season=2, episode=3)),
    ("ван пис серия 5", C(kind="play", query="ван пис", episode=5)),
    ("ван пис 5 серия", C(kind="play", query="ван пис", episode=5)),
    ("ван пис 2 15", C(kind="play", query="ван пис", season=2, episode=15)),
    ("ван пис 2x15", C(kind="play", query="ван пис", season=2, episode=15)),
    ("ван пис s02e03", C(kind="play", query="ван пис", season=2, episode=3)),
    ("ван пис s2", C(kind="play", query="ван пис", season=2)),
    ("ван пис e7", C(kind="play", query="ван пис", episode=7)),
    ("ван пис третий сезон пятая серия", C(kind="play", query="ван пис", season=3, episode=5)),
    ("смотри наруто сто тридцать пятая серия", C(kind="play", query="наруто", episode=135, verb="смотри")),
    ("наруто тысяча сто тридцатая серия", C(kind="play", query="наруто", episode=1130)),
    ("наруто вторую серию", C(kind="play", query="наруто", episode=2)),
    ("наруто двадцать первая серия", C(kind="play", query="наруто", episode=21)),
    ("смотри ван пис с начала", C(kind="play", query="ван пис", episode=1, verb="смотри")),
    ("смотри ван пис с 5 серии", C(kind="play", query="ван пис", episode=5, verb="смотри")),
    ("ван пис в 720p", C(kind="play", query="ван пис", quality=720)),
    ("ван пис в 720", C(kind="play", query="ван пис", quality=720)),
    ("ван пис 720p", C(kind="play", query="ван пис", quality=720)),
    ("смотри ван пис качество 480", C(kind="play", query="ван пис", quality=480, verb="смотри")),
    ("ван пис 15 в спальне", C(kind="play", query="ван пис", episode=15, target="bedroom")),
    ("ван пис на спальне", C(kind="play", query="ван пис", target="bedroom")),
    ("в гостиной", C(kind="continue", target="living_room", verb="target")),
    ("в зале", C(kind="continue", target="living_room", verb="target")),
    ("следующая в спальне", C(kind="next", target="bedroom")),
    ("смотри 15", C(kind="pick", number=15, verb="смотри")),
    ("смотри 720", C(kind="play", query="720", verb="смотри")),  # not a pick (> 99) — service may still match
    ("номер 3", C(kind="pick", number=3, verb="номер")),
    ("вариант 2", C(kind="pick", number=2, verb="вариант")),
    ("второй", C(kind="pick", number=2)),
    ("100", C(kind="play", query="100", verb=None)),  # outside the pick range
    ("720p", C(kind="quality", quality=720)),
    ("качество 720p", C(kind="quality", quality=720, verb="качество")),
    ("качество", C(kind="quality", quality=None, verb="качество")),
    ("качество 999", C(kind="quality", quality=None, verb="качество")),
    ("включи", C(kind="continue", verb="включи")),
    ("смотри", C(kind="continue", verb="смотри")),
    ("смотри аниме", C(kind="continue", verb="смотри")),
    ("продолжи просмотр", C(kind="continue", verb="продолжи")),
    ("продолжи аниме в спальне", C(kind="continue", target="bedroom", verb="продолжи")),
    ("следующую серию", C(kind="next")),
    ("следующий эпизод", C(kind="next")),
    ("следующая серия ван пис", C(kind="play", query="ван пис", verb="следующая")),
    ("следующая ван пис", C(kind="play", query="ван пис", verb="следующая")),
    ("предыдущая серия наруто", C(kind="play", query="наруто", verb="предыдущая")),
    ("следующ", C(kind="next", verb="следующ")),
    ("предыдущую серию", C(kind="prev")),
    ("назад", C(kind="prev", verb="назад")),
    ("выключи аниме", C(kind="stop", verb="выключи")),
    ("выключи видео", C(kind="stop", verb="выключи")),
    ("останови", C(kind="stop", verb="останови")),
    ("стоп ван пис", C()),  # not ours: «стоп музыка» belongs to another assistant
    # a queue phrase that does not close the text is no request, and «на очереди» at the end is a statement: bare text
    # (the service plays it only when it is nothing but a known title, else the AI assistant gets it)
    ("что на очереди", C(kind="play", query="что на очереди", verb=None)),
    ("фрирен на очереди", C(kind="play", query="фрирен на очереди", verb=None)),
    ("кто последний в очередь к врачу", C(kind="play", query="кто последний в очередь к врачу", verb=None)),
    (
        "добаь фрирен",
        C(kind="play", query="добаь фрирен", verb=None),
    ),  # a mistyped verb counts only with the phrase
    ("очередь в поликлинике", C(kind="play", query="очередь в поликлинике", verb=None)),
    # «на телевизоре в гостиной» is the room (the AI assistant words the choice so), not a title
    ("на телевизоре в гостиной", C(kind="continue", target="living_room", verb="target")),
    ("включи на телевизоре в спальне", C(kind="continue", target="bedroom", verb="включи")),
    (
        "смотри ван пис на телевизоре в спальне",
        C(kind="play", query="ван пис", target="bedroom", verb="смотри"),
    ),
    ("поставь на паузу", C(kind="pause", verb="поставь на паузу")),
    ("сними с паузы", C(kind="resume", verb="сними с паузы")),
    ("play", C(kind="resume", verb="play")),
    ("play naruto", C(kind="play", query="naruto", verb="play")),
    ("играй ван пис", C(kind="play", query="играй ван пис", verb=None)),
    ("что мы смотрим", C(kind="watching")),
    ("продолжить просмотр", C(kind="watching", verb="продолжить просмотр")),
    ("серии", C(kind="episodes", verb="серии")),
    ("серии ван пис", C(kind="episodes", query="ван пис", verb="серии")),
    ("список серий наруто", C(kind="episodes", query="наруто", verb="список серий")),
    ("эпизоды аниме фрирен", C(kind="episodes", query="фрирен")),
    ("серии ван пис в спальне", C(kind="episodes", query="ван пис", target="bedroom")),
    ("недавнее", C(kind="recent", verb="недавнее")),
    ("что недавно", C(kind="recent", verb="что недавно")),
    ("история", C(kind="recent", verb="история")),
    ("новые серии ван пис", C(kind="new")),  # still the new-episodes list, not the episode list
    ("новинки", C(kind="new")),
    ("что новенького", C(kind="new")),
    ("следи за наруто", C(kind="follow", query="наруто")),
    ("следить за аниме фрирен", C(kind="follow", query="фрирен")),
    ("подписаться на фрирен", C(kind="follow", query="фрирен")),
    ("следить за", C(kind="follow", query=None)),
    ("не следи за наруто", C(kind="unfollow", query="наруто")),
    ("перестань следить за наруто", C(kind="unfollow", query="наруто")),
    ("отписаться от фрирен", C(kind="unfollow", query="фрирен")),
    ("за чем я слежу", C(kind="following")),
    ("мои подписки", C(kind="following")),
    ("слежу", C(kind="following", verb="слежу")),
    ("найди наруто", C(kind="search", query="наруто")),
    ("есть наруто", C(kind="search", query="наруто", verb="есть")),
    ("есть ли у тебя наруто", C(kind="search", query="наруто")),
    ("поищи ван пис", C(kind="search", query="ван пис")),
    ("найди", C(kind="search", query=None)),
    ("автоплей", C(kind="autoplay", on=None)),
    ("автоплей включи", C(kind="autoplay", on=True)),
    ("выключи автоплей", C(kind="autoplay", on=False)),
    ("включи автоплей", C(kind="autoplay", on=True)),
    ("autoplay off", C(kind="autoplay", on=False)),
    ("статус аниме", C(kind="status")),
    ("помощь по аниме", C(kind="help")),
    ("/help", C(kind="help")),
    ("/start", C(kind="help")),
    ("залогинься", C(kind="login")),
    ("войди на jut.su", C(kind="login")),
    ("ёжик в тумане", C(kind="play", query="ежик в тумане", verb=None)),
    ("смотри ван пис пожалуйста", C(kind="play", query="ван пис", verb="смотри")),
    ("покажи мне ван пис", C(kind="play", query="ван пис", verb="покажи")),
    ("ван пис 2 сезон в 1080", C(kind="play", query="ван пис", season=2, quality=1080)),
    ("атака титанов 4 сезон 28", C(kind="play", query="атака титанов", season=4, episode=28)),
    ("пять три", C(kind="play", query="5 3", verb=None)),  # two separate numbers, not 8
]


def _check(text: str, expected: Command) -> None:
    got = parse(text)
    assert got.kind == expected.kind, f"{text!r}: kind {got.kind} != {expected.kind} ({got})"
    for field in ("query", "season", "episode", "quality", "number", "target", "on"):
        assert getattr(got, field) == getattr(expected, field), f"{text!r}: {field} {got} != {expected}"
    if expected.verb is not None or expected.kind == "play":
        assert got.verb == expected.verb, f"{text!r}: verb {got.verb!r} != {expected.verb!r}"


@pytest.mark.parametrize(("text", "expected"), UX_TABLE, ids=[t or "<empty>" for t, _ in UX_TABLE])
def test_ux_examples(text: str, expected: Command) -> None:
    _check(text, expected)


@pytest.mark.parametrize(("text", "expected"), EXTRA_TABLE, ids=[t for t, _ in EXTRA_TABLE])
def test_extra_examples(text: str, expected: Command) -> None:
    _check(text, expected)


def test_parse_is_deterministic_and_pure() -> None:
    assert parse("смотри ван пис 15") == parse("смотри ван пис 15")
    assert parse("Стоп.") == C(kind="stop", verb="стоп")


def test_normalize() -> None:
    assert normalize("  Смотри, Ван-Пис!!  ") == "смотри ван пис"
    assert normalize("Ёж ёж") == "еж еж"
    assert normalize("s2e3 / 720p") == "s2e3 720p"


@pytest.mark.parametrize(
    ("word", "value"),
    [
        ("13", 13), ("пять", 5), ("две", 2), ("пятая", 5), ("пятую", 5), ("первый", 1), ("третья", 3), ("третью", 3),
        ("двадцатая", 20), ("сороковая", 40), ("сотая", 100), ("тысячная", 1000), ("двухсотая", 200),
        ("серия", None), ("пятка", None), ("", None),
    ],
)  # fmt: skip
def test_number_word(word: str, value: int | None) -> None:
    assert number_word(word) == value


@pytest.mark.parametrize(
    ("tokens", "folded"),
    [
        (["сто", "тридцать", "пятая"], ["135"]),
        (["тысяча", "сто", "тридцатая"], ["1130"]),
        (["две", "тысячи", "пять"], ["2005"]),
        (["двадцать", "первая", "серия"], ["21", "серия"]),
        (["пять", "три"], ["5", "3"]),
        (["двадцать", "пять"], ["25"]),
        (["десять", "пять"], ["10", "5"]),
        (["сто", "двадцать", "тысяча"], ["120000"]),
        (["тысяча", "тысяча"], ["1000", "1000"]),
        (["5", "три"], ["5", "3"]),
        (["ван", "пис", "15"], ["ван", "пис", "15"]),
        ([], []),
    ],
)
def test_fold_numbers(tokens: list[str], folded: list[str]) -> None:
    assert fold_numbers(tokens) == folded


def test_split_spec_plain_numbers_without_a_name_stay_in_the_query() -> None:
    spec = split_spec("15")
    assert spec.query == "15" and spec.episode is None
    spec = split_spec("ван пис 2 15 7")  # at most two trailing numbers are read
    assert (spec.query, spec.season, spec.episode) == ("ван пис 2", 15, 7)
    spec = split_spec("ван пис 3 сезон 15")
    assert (spec.season, spec.episode) == (3, 15)


# --- «добавь <аниме>»: into the site's «На очереди» --------------------------------------------------------------------
# (text, expected, marker): "" = no queue marker next to the title (the service decides: local / asks / the AI assistant),
# "generic" = «в очередь» & co (also fits «запиши меня в очередь к врачу»), "specific" = a marker that names the anime
# queue («в «На очереди»», «аниме» after the verb, «в список аниме / просмотра», a slash)
QUEUE_ADD_TABLE: list[tuple[str, Command, str]] = [
    # generic markers
    ("добавь фрирен в очередь", C(kind="queue_add", query="фрирен", verb="добавь"), "generic"),
    ("добавить фрирен в очередь", C(kind="queue_add", query="фрирен", verb="добавить"), "generic"),
    ("добавь фрирен на очередь", C(kind="queue_add", query="фрирен"), "generic"),
    ("добавь фрирен в мою очередь", C(kind="queue_add", query="фрирен"), "generic"),
    ("добавь фрирен в очередь просмотра", C(kind="queue_add", query="фрирен"), "generic"),
    ("добавь в очередь фрирен", C(kind="queue_add", query="фрирен"), "generic"),
    ("добавь ван пис пожалуйста в очередь", C(kind="queue_add", query="ван пис"), "generic"),
    ("добавь-ка себе наруто в очередь", C(kind="queue_add", query="наруто"), "generic"),
    ("поставь фрирен в очередь", C(kind="queue_add", query="фрирен", verb="поставь"), "generic"),
    ("поставь в очередь фрирен", C(kind="queue_add", query="фрирен", verb="поставь"), "generic"),
    (
        "поставь аниме фрирен в очередь пожалуйста",
        C(kind="queue_add", query="фрирен", verb="поставь"),
        "generic",
    ),
    ("закинь фрирен в очередь", C(kind="queue_add", query="фрирен", verb="закинь"), "generic"),
    ("запиши фрирен в очередь", C(kind="queue_add", query="фрирен", verb="запиши"), "generic"),
    ("в очередь фрирен", C(kind="queue_add", query="фрирен", verb="в очередь"), "generic"),
    ("на очередь фрирен", C(kind="queue_add", query="фрирен", verb="на очередь"), "generic"),
    ("в мою очередь фрирен", C(kind="queue_add", query="фрирен", verb="в мою очередь"), "generic"),
    (
        "в очередь просмотра фрирен",
        C(kind="queue_add", query="фрирен", verb="в очередь просмотра"),
        "generic",
    ),
    ("add frieren to queue", C(kind="queue_add", query="frieren"), "generic"),
    ("add to queue frieren", C(kind="queue_add", query="frieren"), "generic"),
    ("add one piece to my queue", C(kind="queue_add", query="one piece"), "generic"),
    ("добавь ван пис в очередь s2e3", C(kind="queue_add", query="ван пис", season=2, episode=3), "generic"),
    ("добавь в очередь ван пис 15 серия", C(kind="queue_add", query="ван пис", episode=15), "generic"),
    ("поставь ван пис 5 серия в очередь", C(kind="queue_add", query="ван пис", episode=5), "generic"),
    # anime-specific markers
    ("добавь фрирен в «На очереди»", C(kind="queue_add", query="фрирен"), "specific"),
    ("добавь фрирен на очереди", C(kind="queue_add", query="фрирен"), "specific"),
    ("добавь фрирен в раздел «На очереди»", C(kind="queue_add", query="фрирен"), "specific"),
    ("добавь в «На очереди» фрирен", C(kind="queue_add", query="фрирен"), "specific"),
    ("добавь фрирен в список аниме", C(kind="queue_add", query="фрирен"), "specific"),
    ("добавь фрирен в мой список аниме", C(kind="queue_add", query="фрирен"), "specific"),
    ("добавь фрирен в мои аниме", C(kind="queue_add", query="фрирен"), "specific"),
    ("добавь фрирен в список просмотра", C(kind="queue_add", query="фрирен"), "specific"),
    ("добавь фрирен в мой список просмотра", C(kind="queue_add", query="фрирен"), "specific"),
    ("добавь атаку титанов в мой список просмотра", C(kind="queue_add", query="атаку титанов"), "specific"),
    ("добавь в мой список просмотра атаку титанов", C(kind="queue_add", query="атаку титанов"), "specific"),
    ("добавь аниме ван пис", C(kind="queue_add", query="ван пис", verb="добавь"), "specific"),
    ("Добавь аниме Фрирен!", C(kind="queue_add", query="фрирен"), "specific"),
    ("/add frieren", C(kind="queue_add", query="frieren", verb="add"), "specific"),
    ("/queue frieren", C(kind="queue_add", query="frieren", verb="queue"), "specific"),
    ("/добавь фрирен", C(kind="queue_add", query="фрирен", verb="добавь"), "specific"),
    ("/add@my_bot frieren", C(kind="queue_add", query="frieren", verb="add"), "specific"),
    # NOT marked: the service decides
    ("добавь фрирен", C(kind="queue_add", query="фрирен", verb="добавь"), ""),
    ("Добавь Фрирен!", C(kind="queue_add", query="фрирен", verb="добавь"), ""),
    ("добавить фрирен", C(kind="queue_add", query="фрирен", verb="добавить"), ""),
    (
        "добавь фрирен аниме",
        C(kind="queue_add", query="фрирен"),
        "",
    ),  # «аниме» must stand right after the verb
    ("добавь ван пис пожалуйста", C(kind="queue_add", query="ван пис"), ""),
    ("add frieren", C(kind="queue_add", query="frieren", verb="add"), ""),
    ("queue frieren", C(kind="queue_add", query="frieren", verb="queue"), ""),
    ("добавь яйца", C(kind="queue_add", query="яйца"), ""),
    # plain «в список» is no marker (it is dropped from the title, nothing more)
    ("добавь фрирен в список", C(kind="queue_add", query="фрирен"), ""),
    ("добавь фрирен в мой список", C(kind="queue_add", query="фрирен"), ""),
    ("добавь в список ван пис", C(kind="queue_add", query="ван пис"), ""),
    # a season / episode / quality spec is dropped: jut.su queues the whole anime from its first episode
    ("добавь ван пис 2 сезон 3 серия", C(kind="queue_add", query="ван пис", season=2, episode=3), ""),
    ("добавь ван пис в 720p", C(kind="queue_add", query="ван пис", quality=None), ""),
    # a bare number: item N of a pending list (the service checks), else a title
    ("добавь 2", C(kind="queue_add", query="2", number=2, verb="добавь"), ""),
    ("добавь второй", C(kind="queue_add", query="2", number=2), ""),
    ("добавь 86", C(kind="queue_add", query="86", number=86), ""),
    ("добавь 100", C(kind="queue_add", query="100", number=None), ""),  # outside the pick range
    ("добавь на краю", C(kind="queue_add", query="на краю"), ""),
    # the phrase at the END is the marker too, whatever stands in front: no verb, a play word, a mistyped «добавь».
    # Without a real add verb it is generic whatever the phrase («<title> в очередь» must not start the TV)
    ("хоримия в очередь", C(kind="queue_add", query="хоримия", verb="в очередь"), "generic"),
    (
        "благоухающий цветок расцветает с достоинством в очередь",
        C(kind="queue_add", query="благоухающий цветок расцветает с достоинством", verb="в очередь"),
        "generic",
    ),
    (
        "добаь благоухающий цветок расцветает с достоинством в очередь",
        C(kind="queue_add", query="благоухающий цветок расцветает с достоинством", verb="добавь"),
        "generic",
    ),
    ("дабавь фрирен в очередь", C(kind="queue_add", query="фрирен", verb="добавь"), "generic"),
    ("добваь фрирен в очередь", C(kind="queue_add", query="фрирен", verb="добавь"), "generic"),
    ("добаь аниме фрирен в очередь", C(kind="queue_add", query="фрирен", verb="добавь"), "specific"),
    ("фрирен в очередь пожалуйста", C(kind="queue_add", query="фрирен", verb="в очередь"), "generic"),
    ("фрирен в мою очередь", C(kind="queue_add", query="фрирен", verb="в мою очередь"), "generic"),
    ("фрирен в мои аниме", C(kind="queue_add", query="фрирен", verb="в мои аниме"), "generic"),
    ("фрирен в «На очереди»", C(kind="queue_add", query="фрирен", verb="в на очереди"), "generic"),
    ("давай фрирен в очередь", C(kind="queue_add", query="фрирен", verb="в очередь"), "generic"),
    ("включи фрирен в очередь", C(kind="queue_add", query="фрирен", verb="в очередь"), "generic"),
    ("ван пис 5 серия в очередь", C(kind="queue_add", query="ван пис", episode=5), "generic"),
    ("frieren to my queue", C(kind="queue_add", query="frieren", verb="to my queue"), "generic"),
    ("добавть фрирен в очередь", C(kind="queue_add", query="фрирен", verb="добавь"), "generic"),
    ("доавить фрирен в очередь", C(kind="queue_add", query="фрирен", verb="добавить"), "generic"),
    # «на jut.su» (the AI assistant's wording of the choice) is no part of the title
    ("фрирен в очередь на jut.su", C(kind="queue_add", query="фрирен", verb="в очередь"), "generic"),
    ("добавь фрирен в очередь на jut.su", C(kind="queue_add", query="фрирен", verb="добавь"), "generic"),
    ("в очередь на jut.su", C(kind="queue_add", query=None, verb="в очередь"), "generic"),
    ("очередь", C(kind="queue_add", query=None, verb="очередь"), "generic"),
    # nothing to add: the service answers a hint
    ("добавь", C(kind="queue_add", query=None, verb="добавь"), ""),
    ("добавь в очередь", C(kind="queue_add", query=None), "generic"),
    ("добавь аниме", C(kind="queue_add", query=None), "specific"),
    ("поставь в очередь", C(kind="queue_add", query=None), "generic"),
    ("в очередь", C(kind="queue_add", query=None), "generic"),
    ("/add", C(kind="queue_add", query=None, verb="add"), "specific"),
    ("add", C(kind="queue_add", query=None, verb="add"), ""),
    ("queue", C(kind="queue_add", query=None, verb="queue"), ""),
    ("добавь 3 серию", C(kind="queue_add", query=None, episode=3), ""),
]

# not regressed: «поставь» without a queue phrase still plays, the other verbs keep their kinds
QUEUE_ADD_NOT_OURS: list[tuple[str, Command]] = [
    ("поставь ван пис", C(kind="play", query="ван пис", verb="поставь")),
    ("поставь ван пис 3 серия", C(kind="play", query="ван пис", episode=3, verb="поставь")),
    ("поставь ван пис в спальне", C(kind="play", query="ван пис", target="bedroom", verb="поставь")),
    (
        "поставь фрирен в список",
        C(kind="play", query="фрирен в список", verb="поставь"),
    ),  # no marker, so it plays
    ("поставь на паузу", C(kind="pause", verb="поставь на паузу")),
    ("поставь", C(kind="continue", verb="поставь")),
    ("поставь музыку", C(kind="play", query="музыку", verb="поставь")),
    ("следить за фрирен", C(kind="follow", query="фрирен")),
    ("что я смотрю", C(kind="watching")),
    ("за чем слежу", C(kind="following")),
]

# the AI assistant's business without any marker: a home / assistant word, or a room
QUEUE_ADD_HOME: list[str] = [
    "добавь молоко в список покупок",
    "добавь встречу в календарь",
    "добавь в список дел позвонить маме",
    "add milk to the shopping list",
    "добавь звук",
    "добавь звук в гостиной",
    "добавь громкость",
    "добавь громкости",
    "добавь свет",
    "добавь свет в спальне",
    "добавь яркость",
    "добавь тепла",
    "добавь температуру",
    "добавь кондиционер",
    "добавь таймер на 5 минут",
    "добавь будильник на семь",
    "добавь напоминание",
    "добавь задачу",
    "добавь заметку",
    "добавь событие",
    "добавь контакт",
    "добавь музыку",
    "добавь плейлист",
    "добавь в корзину молоко",
    "add volume",
    # no marker and a room: the room belongs to another assistant
    "добавь фрирен в спальне",
    "добавь ван пис в гостиной",
]

# a home / assistant word WITH a marker: still a queue_add, but ``home_words`` makes the service add only a title the
# local catalogue decides («добавь песнь ночных сов в очередь»), else the AI assistant gets it («поставь песню в очередь»)
QUEUE_ADD_HOME_MARKED: list[tuple[str, str]] = [
    ("добавь песнь ночных сов в очередь", "песнь ночных сов"),
    ("добавь чистый звук в очередь", "чистый звук"),
    ("добавь песню в очередь", "песню"),
    ("поставь песню в очередь", "песню"),
    ("поставь музыку в очередь", "музыку"),
    ("добавь трек в очередь", "трек"),
    ("песню в очередь", "песню"),
    ("add song to queue", "song"),
    ("/add milk to the shopping list", "milk to the shopping list"),
    ("добавь аниме звук", "звук"),
]


def _marker_of(got: Command) -> str:
    return ("specific" if got.specific else "generic") if got.marked else ""


@pytest.mark.parametrize(
    ("text", "expected", "marker"), QUEUE_ADD_TABLE, ids=[f"{t}|{m or '-'}" for t, _, m in QUEUE_ADD_TABLE]
)
def test_queue_add_phrases(text: str, expected: Command, marker: str) -> None:
    _check(text, expected)
    got = parse(text)
    assert _marker_of(got) == marker, f"{text!r}: marker {_marker_of(got)!r} != {marker!r}"
    assert not got.home_words, text


@pytest.mark.parametrize(("text", "expected"), QUEUE_ADD_NOT_OURS, ids=[t for t, _ in QUEUE_ADD_NOT_OURS])
def test_queue_add_does_not_swallow_other_commands(text: str, expected: Command) -> None:
    _check(text, expected)


@pytest.mark.parametrize("text", QUEUE_ADD_HOME)
def test_queue_add_leaves_the_home_to_the_assistant(text: str) -> None:
    assert parse(text).kind == "none", text


@pytest.mark.parametrize(("text", "query"), QUEUE_ADD_HOME_MARKED, ids=[t for t, _ in QUEUE_ADD_HOME_MARKED])
def test_a_home_word_with_a_marker_is_flagged_not_dropped(text: str, query: str) -> None:
    got = parse(text)
    assert (got.kind, got.query, got.marked, got.home_words) == ("queue_add", query, True, True), text


@pytest.mark.parametrize(
    ("title", "query"),
    [
        ("Наруто", "наруто"),
        ("One Piece", "one piece"),
        ("Frieren: Beyond Journey's End", "frieren beyond journey s end"),
        ("Re:Zero", "re zero"),
        ("свет в окне", "свет в окне"),  # a home word in a title: the anime marker ignores it
        ("Стоп Мотор", "стоп мотор"),
        ("Магическая битва 2 сезон", "магическая битва"),
    ],
)
def test_the_voice_script_text_is_an_anime_specific_add(title: str, query: str) -> None:
    """``jutsu_queue_add`` sends «добавь аниме {{ anime }}»: whatever the title, it is the specific form."""
    got = parse(f"добавь аниме {title}")
    assert (got.kind, got.query, got.marked, got.specific) == ("queue_add", query, True, True)


def test_a_room_with_a_marker_still_queues() -> None:
    got = parse("добавь фрирен в очередь в спальне")
    assert (got.kind, got.query, got.marked) == ("queue_add", "фрирен", True)


def test_a_view_word_never_stays_in_the_query() -> None:
    for text in (
        "добавь атаку титанов в мой список просмотра",
        "добавь атаку титанов в список просмотра",
        "добавь атаку титанов в очередь просмотра",
        "добавь в очередь просмотра атаку титанов",
        "в очередь просмотра атаку титанов",
    ):
        assert parse(text).query == "атаку титанов", text


@pytest.mark.parametrize(
    ("text", "number", "force_play"),
    [
        # a bare number follows the kind of the list
        ("2", 2, False),
        ("второй", 2, False),
        ("номер 3", 3, False),
        ("вариант два", 2, False),
        # only explicit play verbs force a play
        ("смотри 2", 2, True),
        ("смотреть 2", 2, True),
        ("включи 2", 2, True),
        ("включай 2", 2, True),
        ("включить 2", 2, True),
        ("запусти 2", 2, True),
        ("запускай 2", 2, True),
        ("вруби 2", 2, True),
        ("врубай 2", 2, True),
        ("хочу посмотреть 4", 4, True),
        ("хочу смотреть 4", 4, True),
        ("посмотрим 4", 4, True),
        ("play 2", 2, True),
        ("watch 2", 2, True),
        # these follow the list (after «Что именно добавить?» they add)
        ("давай 3", 3, False),
        ("покажи 2", 2, False),
        ("поставь 2", 2, False),
    ],
)
def test_pick_numbers_remember_whether_a_play_verb_said_them(
    text: str, number: int, force_play: bool
) -> None:
    got = parse(text)
    assert (got.kind, got.number, got.force_play) == ("pick", number, force_play), text


@pytest.mark.parametrize(
    "text", ["включи", "смотреть", "давай", "в спальне", "включи в гостиной", "гостиная"]
)
def test_lone_play_words(text: str) -> None:
    assert lone_play(parse(text)), text


@pytest.mark.parametrize(
    "text",
    ["продолжи", "дальше", "включи 3 серию", "включи ван пис", "ван пис", "стоп", "в очередь", "следующая"],
)
def test_not_lone_play_words(text: str) -> None:
    assert not lone_play(parse(text)), text


# --- rooms from the configured targets ------------------------------------------------------------------------------


def rooms(*specs: tuple[str, list[str]]) -> Rooms:
    return Rooms(specs)


KITCHEN = ("kitchen", ["кухне", "kitchen"])
STUDY = ("study", ["кабинете", "рабочем кабинете", "study"])


@pytest.mark.parametrize(
    ("text", "key", "query"),
    [
        ("смотри ван пис на кухне", "kitchen", "ван пис"),
        ("смотри ван пис в кухне", "kitchen", "ван пис"),
        ("смотри ван пис на кухню", "kitchen", "ван пис"),  # the stem takes the other case endings
        ("смотри ван пис в кабинете", "study", "ван пис"),
        ("смотри ван пис в кабинет", "study", "ван пис"),
        (
            "смотри ван пис в рабочем кабинете",
            "study",
            "ван пис",
        ),  # only the last word of a phrase is stemmed
        ("смотри ван пис in the kitchen", "kitchen", "ван пис"),
        ("play ван пис on the study", "study", "ван пис"),
        ("смотри ван пис на телевизоре в кабинете", "study", "ван пис"),  # the assistant's own wording
        ("в кабинете смотри ван пис", "study", "ван пис"),
        ("СМОТРИ Ван Пис на Кухне", "kitchen", "ван пис"),
    ],
)
def test_rooms_name_the_configured_tv(text: str, key: str, query: str) -> None:
    cmd = commands.parse(text, rooms=rooms(KITCHEN, STUDY))
    assert cmd.kind == "play" and cmd.target == key and cmd.query == query


def test_the_first_room_phrase_in_the_text_wins_and_unknown_words_are_a_title() -> None:
    both = rooms(KITCHEN, STUDY)
    assert commands.parse("смотри ван пис в кабинете на кухне", rooms=both).target == "study"
    assert commands.parse("смотри ван пис в гостиной", rooms=both).target is None
    assert commands.parse("смотри ван пис в гостиной", rooms=both).query == "ван пис в гостиной"


def test_without_rooms_a_room_word_is_part_of_the_text() -> None:
    cmd = commands.parse("смотри ван пис в спальне")
    assert cmd.target is None and cmd.query == "ван пис в спальне"
    assert commands.parse("смотри ван пис в спальне", rooms=Rooms()).target is None
    assert Rooms().find("в спальне") is None


def test_rooms_from_targets_use_the_words_or_the_name() -> None:
    from types import SimpleNamespace

    specs = [
        SimpleNamespace(key="a", name="Спальня", words=[]),
        SimpleNamespace(key="b", name="Hall", words=["холле", "hall"]),
        SimpleNamespace(key="c", name="No words", words=[" ", "!"]),  # nothing usable: never matches
    ]
    found = Rooms.from_targets(specs)
    assert found.find("в спальне") is not None and found.find("в спальне")[0] == "a"
    assert found.find("в холле")[0] == "b" and found.find("on the hall")[0] == "b"
    assert found.find("no words") is None


def test_a_lone_room_continues_on_that_tv() -> None:
    cmd = commands.parse("на кухне", rooms=rooms(KITCHEN))
    assert cmd.kind == "continue" and cmd.target == "kitchen" and cmd.verb == "target" and lone_play(cmd)
    cmd = commands.parse("включи на кухне", rooms=rooms(KITCHEN))
    assert cmd.kind == "continue" and cmd.target == "kitchen" and lone_play(cmd)


def test_other_command_kinds_carry_the_room_too() -> None:
    r = rooms(KITCHEN)
    assert commands.parse("следующая на кухне", rooms=r).target == "kitchen"
    assert commands.parse("добавь ван пис в очередь на кухне", rooms=r).kind == "queue_add"
