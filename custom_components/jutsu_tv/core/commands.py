"""parse(text, rooms) -> Command for the Russian grammar of the chat commands; deterministic, no network.

The parser only recognises *shapes*; it never knows the catalogue. Text with no command word becomes
``kind="play"`` with ``verb=None`` so the service can fall through to the AI assistant when the name matches
nothing (anything that is not a command and mentions no known anime falls through). The TVs a command can name
(«в спальне») come from the configured targets, compiled into a :class:`Rooms`.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from itertools import pairwise
from typing import Literal, Protocol

from rapidfuzz.distance import DamerauLevenshtein

Kind = Literal[
    "play",
    "continue",
    "next",
    "prev",
    "stop",
    "pause",
    "resume",
    "quality",
    "watching",
    "recent",
    "episodes",
    "new",
    "catalog",
    "genres",
    "follow",
    "unfollow",
    "queue_add",
    "following",
    "search",
    "status",
    "help",
    "login",
    "pick",
    "autoplay",
    "seek",
    "recommend",
    "none",
]


@dataclass(slots=True)
class Command:
    kind: Kind = "none"
    query: str | None = None
    season: int | None = None
    episode: int | None = None
    quality: int | None = None
    number: int | None = None
    target: str | None = None  # key of the TV the command names («в спальне»); None = last / default
    on: bool | None = None  # for kind="autoplay": «вкл» / «выкл»
    verb: str | None = None  # the command word that was matched; None for a bare anime name
    relative: bool = (
        False  # for kind="seek": ``number`` is a delta in seconds (negative = back), else a position
    )
    marked: bool = (
        False  # for kind="queue_add": a queue marker stood next to the title (see ``parse_queue_add``)
    )
    specific: bool = (
        False  # queue_add: an anime-specific marker («в «На очереди»», «аниме», a slash …), not «в очередь».
        # play / search / follow / unfollow: the text itself says "anime" (an anime-only verb such as «смотри», an anime
        # word, a deep link), so the full resolver and «Не нашёл» are the service's; otherwise the verb is a generic home
        # one («запусти», «включи», «найди») and unknown text goes to the AI assistant (``say_anime``)
    )
    home_words: bool = (
        False  # ... and the text has a home / assistant word (only a generic marker is restricted by it)
    )
    force_play: bool = (
        False  # for kind="pick": «смотри 2» plays whatever the list was made for («добавь …» lists)
    )
    bare: bool = (
        False  # for kind="pick": a lone number («2»), not «номер 2» / «включи 2»: it may be for the assistant
    )


QUALITIES = (1080, 720, 480, 360)
MAX_PICK = 99

# --- normalisation ------------------------------------------------------------------------------------------------
_RE_DEEPLINK = re.compile(r"^/?watch_([a-z0-9-]+)_(\d+)\s*$", re.IGNORECASE)
_RE_JUNK = re.compile(r"[^\w\s+]", re.UNICODE)
_RE_WS = re.compile(r"\s+")
_ROOM_PREFIX = (
    # «на телевизоре в гостиной» (the AI assistant's own wording) is the room as well, not a title «на телевизоре»
    r"\b(?:на\s+(?:телевизоре|телевизор|телике|телеке|тв|tv)\s+)?"
    r"(?:(?:в|на|у|к|in|on|at)\s+(?:the\s+)?)?"
)


class RoomSpec(Protocol):
    """What the parser needs of a configured TV."""

    key: str
    name: str
    words: list[str]


def _word_pattern(word: str) -> str | None:
    """One command word as a regex: the words of a phrase literally, the last one cut to a stem plus a short ending,
    so «спальне» also matches «спальню» and «living room» «living rooms»."""
    tokens = normalize(word).split()
    if not tokens:
        return None
    *head, last = tokens
    stem = last[: max(4, len(last) - 2)]
    parts = [re.escape(t) for t in head] + [re.escape(stem) + r"\w{0,3}"]
    return r"\s+".join(parts)


class Rooms:
    """The TV words of a command, compiled from the configured targets: «в спальне» → the key of that TV."""

    def __init__(self, words: Iterable[tuple[str, Iterable[str]]] = ()) -> None:
        alternatives: list[str] = []
        self._keys: dict[str, str] = {}
        for index, (key, key_words) in enumerate(words):
            patterns = sorted(
                {p for w in key_words if (p := _word_pattern(w)) is not None}, key=len, reverse=True
            )
            if patterns:
                group = f"t{index}"
                self._keys[group] = key
                alternatives.append(f"(?P<{group}>{'|'.join(patterns)})")
        self._re = (
            re.compile(_ROOM_PREFIX + "(?:" + "|".join(alternatives) + r")\b") if alternatives else None
        )

    @classmethod
    def from_targets(cls, specs: Iterable[RoomSpec]) -> Rooms:
        return cls((spec.key, spec.words or [spec.name]) for spec in specs)

    def find(self, norm: str) -> tuple[str, int, int] | None:
        """``(key, start, end)`` of the first room phrase in the normalised text (with its «в» / «на телевизоре»)."""
        if self._re is None:
            return None
        m = self._re.search(norm)
        if m is None or m.lastgroup is None:
            return None
        return self._keys[m.lastgroup], m.start(), m.end()


NO_ROOMS = Rooms()
_RE_SEEK = re.compile(
    r"^(?:(?P<verb>перемотай|перемотать|перемотай-ка|промотай|промотать|отмотай|отмотать|мотни|seek)\s+)?"
    r"(?:(?P<dir>вперед|назад|forward|back)\s+)?(?:на\s+|to\s+|by\s+)?"
    r"(?:(?P<clock>\d{1,2}:\d{2}(?::\d{2})?)|(?P<amount>\d{1,4})\s*(?P<unit>секунд\w*|сек|с|s|минут\w*|мин|м|m|час\w*|ч|h)?)"
    r"(?:\s+(?P<dir2>вперед|назад))?$"
)
_FILLERS = ("аниме", "сериал", "мультик", "пожалуйста", "плиз", "пж", "мне", "нам", "давай")


def normalize(text: str) -> str:
    text = text.lower().replace("ё", "е").replace("_", " ")
    text = _RE_JUNK.sub(" ", text)
    return _RE_WS.sub(" ", text).strip()


# --- Russian numerals ---------------------------------------------------------------------------------------------
_CARDINAL: dict[str, int] = {
    "ноль": 0,
    "один": 1, "одна": 1, "одну": 1, "одной": 1, "одного": 1,
    "два": 2, "две": 2, "двух": 2,
    "три": 3, "трех": 3,
    "четыре": 4, "четырех": 4,
    "пять": 5, "пяти": 5,
    "шесть": 6, "шести": 6,
    "семь": 7, "семи": 7,
    "восемь": 8, "восьми": 8,
    "девять": 9, "девяти": 9,
    "десять": 10, "десяти": 10,
    "одиннадцать": 11, "двенадцать": 12, "тринадцать": 13, "четырнадцать": 14, "пятнадцать": 15,
    "шестнадцать": 16, "семнадцать": 17, "восемнадцать": 18, "девятнадцать": 19,
    "двадцать": 20, "двадцати": 20,
    "тридцать": 30, "тридцати": 30,
    "сорок": 40, "сорока": 40,
    "пятьдесят": 50, "пятидесяти": 50,
    "шестьдесят": 60, "шестидесяти": 60,
    "семьдесят": 70, "семидесяти": 70,
    "восемьдесят": 80, "восьмидесяти": 80,
    "девяносто": 90, "девяноста": 90,
    "сто": 100, "ста": 100,
    "двести": 200, "триста": 300, "четыреста": 400, "пятьсот": 500, "шестьсот": 600, "семьсот": 700,
    "восемьсот": 800, "девятьсот": 900,
    "тысяча": 1000, "тысячи": 1000, "тысячу": 1000,
}  # fmt: skip
_ORDINAL_STEMS: dict[str, int] = {
    "перв": 1, "втор": 2, "трет": 3, "четверт": 4, "пят": 5, "шест": 6, "седьм": 7, "восьм": 8, "девят": 9,
    "десят": 10, "одиннадцат": 11, "двенадцат": 12, "тринадцат": 13, "четырнадцат": 14, "пятнадцат": 15,
    "шестнадцат": 16, "семнадцат": 17, "восемнадцат": 18, "девятнадцат": 19, "двадцат": 20, "тридцат": 30,
    "сороков": 40, "пятидесят": 50, "шестидесят": 60, "семидесят": 70, "восьмидесят": 80, "девяност": 90,
    "сот": 100, "двухсот": 200, "трехсот": 300, "четырехсот": 400, "пятисот": 500, "шестисот": 600,
    "семисот": 700, "восьмисот": 800, "девятисот": 900, "тысячн": 1000,
}  # fmt: skip
_ORDINAL_ENDINGS = (
    "ая",
    "ый",
    "ой",
    "ую",
    "ое",
    "ий",
    "ья",
    "ью",
    "ье",
    "ые",
    "ых",
    "ым",
    "ом",
    "ей",
    "яя",
    "юю",
)


def number_word(token: str) -> int | None:
    """``"тринадцатая"`` → 13, ``"пять"`` → 5, ``"13"`` → 13, anything else → None."""
    if token.isdigit():
        return int(token)
    if token in _CARDINAL:
        return _CARDINAL[token]
    for ending in _ORDINAL_ENDINGS:
        if token.endswith(ending):
            stem = token[: -len(ending)]
            if stem in _ORDINAL_STEMS:
                return _ORDINAL_STEMS[stem]
    return None


def _magnitude(value: int) -> int:
    if value >= 1000:
        return 4
    if value >= 100:
        return 3
    if value >= 20:
        return 2
    return 1 if value >= 10 else 0


def _continues(previous: int, value: int) -> bool:
    """Russian compounds descend: сто → тридцать → пять; «тысяча» after a small number multiplies it."""
    if value >= 1000:
        return previous < 1000
    return _magnitude(previous) > 1 and _magnitude(value) < _magnitude(previous)


def fold_numbers(tokens: list[str]) -> list[str]:
    """Merge runs of number words into one digit token: ``["сто", "тридцать", "пятая"]`` → ``["135"]``."""
    out: list[str] = []
    run: list[int] = []

    def flush() -> None:
        if run:
            total = 0
            for value in run:
                total = total * value if value == 1000 and total else total + value
            out.append(str(total))
            run.clear()

    for token in tokens:
        value = number_word(token)
        if value is None or token.isdigit():
            flush()
            out.append(token)
        elif run and not _continues(run[-1], value):  # "пять три" are two numbers, not 8
            flush()
            run.append(value)
        else:
            run.append(value)
    flush()
    return out


# --- episode / season / quality spec inside a play query ------------------------------------------------------------
_SEASON_WORDS = ("сезон", "сезона", "сезоне", "сезону", "season", "s")
_EPISODE_WORDS = ("серия", "серии", "серию", "серией", "эпизод", "эпизода", "эпизоде", "episode", "ep", "e")
_RE_SXXEYY = re.compile(r"^s(\d+)e(\d+)$")
_RE_NXM = re.compile(r"^(\d+)x(\d+)$")
_RE_S_ONLY = re.compile(r"^s(\d+)$")
_RE_E_ONLY = re.compile(r"^(?:e|ep|эп|ep\.?)(\d+)$")
_RE_QUALITY = re.compile(r"^(\d{3,4})[pр]$")


@dataclass(slots=True)
class _Spec:
    query: str
    season: int | None = None
    episode: int | None = None
    quality: int | None = None


def split_spec(text: str) -> _Spec:
    """Pull season / episode / quality markers out of ``"ван пис 2 сезон 3 серия в 720p"``."""
    tokens = fold_numbers(text.split())
    spec = _Spec(query="")
    rest: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        prev = rest[-1] if rest else None
        if (m := _RE_SXXEYY.match(tok)) or (m := _RE_NXM.match(tok)):
            spec.season, spec.episode = int(m.group(1)), int(m.group(2))
        elif m := _RE_S_ONLY.match(tok):
            spec.season = int(m.group(1))
        elif m := _RE_E_ONLY.match(tok):
            spec.episode = int(m.group(1))
        elif (m := _RE_QUALITY.match(tok)) and int(m.group(1)) in QUALITIES:
            spec.quality = int(m.group(1))
            if prev in ("в", "качество", "качестве"):
                rest.pop()
        elif tok == "качество" and nxt and nxt.isdigit() and int(nxt) in QUALITIES:
            spec.quality = int(nxt)
            i += 1
        elif tok.isdigit():
            value = int(tok)
            if prev in _SEASON_WORDS:  # "сезон 2" — the marker in front wins over the one behind
                rest.pop()
                spec.season = value
            elif prev in _EPISODE_WORDS:
                rest.pop()
                spec.episode = value
            elif nxt in _SEASON_WORDS:
                spec.season = value
                i += 1
            elif nxt in _EPISODE_WORDS:
                spec.episode = value
                i += 1
            elif prev == "в" and value in QUALITIES:
                rest.pop()
                spec.quality = value
            else:
                rest.append(tok)
            if rest and rest[-1] != tok and rest[-1] in ("с", "со"):  # "с 5 серии"
                rest.pop()
        elif tok == "с" and nxt == "начала":
            spec.episode = 1
            i += 1
        else:
            rest.append(tok)
        i += 1
    # trailing bare numbers: "ван пис 15" → episode 15; "ван пис 2 15" → season 2, episode 15
    trailing: list[int] = []
    while rest and rest[-1].isdigit() and len(trailing) < 2:
        trailing.insert(0, int(rest.pop()))
    if trailing and rest:  # a number with nothing in front of it is not an episode spec
        if len(trailing) == 2 and spec.season is None and spec.episode is None:
            spec.season, spec.episode = trailing
        else:
            if spec.episode is None:
                spec.episode = trailing[-1]
            if len(trailing) == 2 and spec.season is None:
                spec.season = trailing[0]
    else:
        rest.extend(str(n) for n in trailing)
    spec.query = _strip_fillers(" ".join(rest))
    return spec


def say_anime(text: str) -> bool:
    """The (normalised) text itself says "anime": an anime word, «jut su», an ``SxxEyy`` / ``NxM`` token or the deep
    link. A bare trailing number does not («будильник на 7» is no episode)."""
    tokens = text.split()
    if any(tok in _ANIME_WORDS or _RE_SXXEYY.match(tok) or _RE_NXM.match(tok) for tok in tokens):
        return True
    return any(a == "jut" and b == "su" for a, b in pairwise(tokens))


def _strip_fillers(query: str) -> str:
    tokens = query.split()
    while tokens and tokens[0] in _FILLERS:
        tokens.pop(0)
    while tokens and tokens[-1] in _FILLERS:
        tokens.pop()
    return " ".join(tokens)


# --- keyword tables (longest first wins) -------------------------------------------------------------------------------
_HELP = ("помощь", "команды", "хелп", "help", "справка", "что ты умеешь", "start")
_STATUS = ("статус", "status", "что с аниме", "состояние", "как дела с аниме")
_LOGIN = ("залогинь", "залогинься", "залогиниться", "перелогинься", "логин", "login", "войди", "авторизуйся")
_FOLLOWING = ("за чем слежу", "за чем я слежу", "за чем следишь", "подписки", "мои подписки", "что отслеживаю",
              "что отслеживаем", "following", "слежу")  # fmt: skip
_RECOMMEND = ("порекомендуй", "порекомендуйте", "посоветуй", "посоветуйте", "рекомендуй", "рекомендации",
              "подбери", "что посмотреть", "что бы посмотреть", "что бы мне посмотреть", "что глянуть",
              "что бы глянуть", "recommend", "recommendations")  # fmt: skip
_WATCHING = ("что я смотрю", "что смотрю", "что мы смотрим", "что смотрим", "что я смотрел", "что я смотрела",
             "список просмотра", "продолжить просмотр", "мои аниме", "что продолжить", "что досмотреть")  # fmt: skip
_RECENT = ("недавнее", "недавние", "недавно", "что недавно", "что я недавно смотрел", "история", "recent")
_EPISODES = ("список серий", "список эпизодов", "серии", "эпизоды", "episodes")
_NEW = ("новые серии", "что нового", "что новенького", "новые эпизоды", "новинки", "новое", "есть новые серии",
        "есть что нового", "что вышло", "news")  # fmt: skip
_CATALOG = ("каталог аниме", "каталог", "catalog", "catalogue")
_GENRES = ("жанры", "жанр", "категории", "категория", "фильтры", "genres")
_UNFOLLOW = ("не следить за", "не следи за", "не следить", "не следи", "перестань следить за", "отпишись от",
             "отписаться от", "отпиши от", "отписка от", "не отслеживай", "unfollow")  # fmt: skip
_FOLLOW = ("следить за", "следи за", "следить", "следи", "подпишись на", "подписаться на", "подпиши на",
           "подписка на", "отслеживай", "отслеживать", "follow")  # fmt: skip
_SEARCH = ("найди", "найти", "поищи", "поиск", "есть ли", "а есть", "есть", "search", "ищи", "найдешь")
_STOP = ("стоп", "хватит", "останови", "остановись", "остановить", "stop", "выключи", "выключай", "выруби",
         "вырубай", "отключи", "выключить")  # fmt: skip
_STOP_OBJECTS = (
    "",
    "аниме",
    "видео",
    "серию",
    "сериал",
    "кино",
    "мультик",
    "плеер",
    "воспроизведение",
    "это",
    "его",
)
_PAUSE = ("пауза", "паузу", "на паузу", "поставь на паузу", "приостанови", "pause")
_RESUME = ("играй", "плей", "возобнови", "сними с паузы", "продолжай играть", "играть", "resume", "play")
_NEXT = ("следующая", "следующую", "следующий", "следующее", "следующ", "след", "некст", "next")
_PREV = ("предыдущая", "предыдущую", "предыдущий", "предыдущее", "пред", "назад", "prev", "previous")
_CONTINUE = ("продолжи", "продолжить", "продолжай", "продолжаем", "дальше", "continue", "резюм")
_PLAY = ("смотри", "смотреть", "включи", "включай", "включить", "давай", "поставь", "запусти", "запускай",
         "посмотрим", "хочу посмотреть", "хочу смотреть", "покажи", "врубай", "вруби", "play", "watch")  # fmt: skip
# the play verbs that play a number whatever list it came from («смотри 2»); «давай» / «покажи» / «поставь» follow
# the list's kind (after «Что именно добавить?» they add)
_FORCE_PLAY = ("смотри", "смотреть", "включи", "включай", "включить", "запусти", "запускай", "вруби", "врубай",
               "хочу посмотреть", "хочу смотреть", "посмотрим", "play", "watch")  # fmt: skip
_QUALITY = ("качество", "quality")
# Play verbs that only ever mean anime; every other _PLAY verb («включи», «запусти», «поставь», «покажи» …) is an everyday
# home verb, and so are «найди» / «следи» / «продолжи» / «следующая»: they take unknown text only with an anime word.
_ANIME_VERBS = ("смотри", "смотреть", "посмотрим", "хочу посмотреть", "хочу смотреть", "watch")
_ANIME_WORDS = frozenset(
    ("аниме", "анимэ", "анимешка", "анимешку", "серия", "серию", "серии", "серий", "сезон", "сезона", "сезоне",
     "эпизод", "эпизода", "эпизоды", "тайтл", "anime", "episode", "season", "jutsu", "джатсу")
)  # fmt: skip
_AUTOPLAY = ("автоплей", "автопродолжение", "автовоспроизведение", "autoplay")
_ON = ("вкл", "включи", "включить", "включен", "on", "да", "включай")
_OFF = ("выкл", "выключи", "выключить", "выключен", "off", "нет", "выключай")
_PICK_PREFIX = ("номер", "вариант", "пункт", "number")
_EPISODE_TAIL = ("серия", "серию", "серии", "эпизод", "аниме", "episode")

# «добавь фрирен» — put an anime into the site's «На очереди» (jut.su queues the whole anime from its first episode,
# so a season / episode spec is dropped). The Telegram chat is shared with a conversational AI assistant, so «добавь …» is
# only taken at once with a queue MARKER next to the title. Anime-specific markers: «в «На очереди»» / «на очереди»,
# «в раздел …», «в (мой) список аниме», «в мои аниме», «в (мой) список просмотра», the word «аниме» right after the verb
# («добавь аниме X») and a slash command. Generic markers («в очередь», «на очередь», «в мою очередь», «в очередь
# просмотра», «to (my) queue») also fit «запиши меня в очередь к врачу», so the service never runs the resolver for
# them: it adds only what the catalogue knows and otherwise only asks. Without a marker the service decides
# ; the parser only reports it (``Command.marked`` / ``specific`` / ``home_words``) and
# hands home words / rooms without a marker over to the AI assistant. «поставь фрирен» plays, «поставь фрирен в очередь» queues: the put-verbs need a queue phrase.
# A text that ENDS with a queue phrase is a queue request whatever stands in front of it — «хоримия в очередь» (no
# verb), «давай хоримию в очередь» (a play word), «добаь хоримию в очередь» (a mistyped «добавь») — and never plays
# («<title> в очередь» must not start the TV). Without a real add verb it is a generic marker, whatever the
# phrase; «на очереди» at the end is no request («что на очереди»).
_QUEUE_ADD = ("добавь", "добавить", "добавим", "добавляй", "add", "queue", "enqueue")
_QUEUE_PUT = ("поставь", "поставить", "закинь", "закинуть", "кинь", "положи", "положить", "запиши", "записать",
              "занеси")  # fmt: skip
_QUEUE_LEAD = ("в мою очередь просмотра", "в очередь просмотра", "в мою очередь", "в очередь", "на очередь")
_PHRASES_SPECIFIC = (
    "в раздел на очереди", "в раздел очередь", "в раздел очереди", "в на очереди", "на очереди",
    "в мой список аниме", "в список аниме", "в мои аниме", "в мой список просмотра", "в список просмотра",
)  # fmt: skip
_PHRASES_GENERIC = (
    "в мою очередь просмотра", "в очередь просмотра", "в мою очередь", "в очередь", "на очередь",
    "to the queue", "to my queue", "to queue",
)  # fmt: skip
_SPECIFIC = frozenset(tuple(p.split()) for p in _PHRASES_SPECIFIC)
_QUEUE_PHRASES = tuple(
    sorted((tuple(p.split()) for p in (*_PHRASES_SPECIFIC, *_PHRASES_GENERIC)), key=len, reverse=True)
)
_QUEUE_FILLERS = (*_FILLERS, "ка", "себе")
# closing phrases that make a request: all but «на очереди» («X на очереди» is a statement)
_QUEUE_TAIL_PHRASES = tuple(p for p in _QUEUE_PHRASES if p != ("на", "очереди"))
# one slip of the finger away from these («добаь», «дабавь», «добваь», «добавть») is still the verb, next to a
# closing phrase («добавил» / «добавим» stay what they are)
_QUEUE_TYPO_VERBS = ("добавь", "добавить")
# «… в очередь на jut.su» (the AI assistant words it so): where the queue lives is no part of the title
_QUEUE_SITE = (("на", "jut", "su"), ("на", "jutsu"), ("на", "джатсу"))
_QUEUE_NOISE = (("в", "мой", "список"), ("в", "список"))  # dropped from the title, never a marker
_RE_SLASH_BOT = re.compile(r"^(/\w+)@\w+")  # «/add@my_bot x» (the bot's name in a group chat)
# Home / assistant words: «добавь звук», «поставь песню в очередь», «добавь молоко в список покупок» belong to the AI
# assistant, never to the anime queue (stems match as a prefix of a word, the others are whole words)
_HOME_STEMS = (
    "громкост", "звук", "ярк", "тепл", "температур", "кондиционер", "обогрев", "отоплен", "таймер", "будильник",
    "напомин", "задач", "заметк", "событи", "встреч", "контакт", "музык", "песн", "трек", "плейлист", "покупк",
    "покупок", "корзин", "календар",
)  # fmt: skip
_HOME_WORDS = frozenset(
    ("свет", "дел", "volume", "music", "song", "songs", "playlist", "alarm", "timer", "thermostat", "calendar",
     "reminder", "reminders", "shopping", "todo", "cart", "grocery", "meeting", "note", "notes", "task", "tasks",
     "contact", "contacts", "event", "events")
)  # fmt: skip


def _lead(text: str, words: tuple[str, ...]) -> tuple[str, str] | None:
    """If ``text`` starts with one of ``words`` (whole-word), return (word, rest)."""
    for word in sorted(words, key=len, reverse=True):
        if text == word:
            return word, ""
        if text.startswith(word + " "):
            return word, text[len(word) + 1 :]
    return None


def _strip_tail(text: str) -> str:
    """Drop «серия» / «эпизод» / «аниме» words after «следующая» / «предыдущая»."""
    tokens = text.split()
    while tokens and tokens[0] in _EPISODE_TAIL:
        tokens.pop(0)
    return _strip_fillers(" ".join(tokens))


def _strip_recommend(text: str) -> str:
    """The request after «порекомендуй» / «что посмотреть»: filler words in front of it («мне», «что-нибудь») go."""
    tokens = text.split()
    while tokens and tokens[0] in (
        *_FILLERS,
        "что",
        "нибудь",
        "что нибудь",
        "чего",
        "какое",
        "какой",
        "какую",
    ):
        tokens.pop(0)
    return " ".join(tokens)


def _cut_queue_phrase(
    tokens: list[str], phrases: tuple[tuple[str, ...], ...] = _QUEUE_PHRASES
) -> tuple[list[str], tuple[str, ...] | None]:
    """``tokens`` without the first queue phrase («в очередь», «на очереди», «to my queue» …) and that phrase (None when
    there was none)."""
    for i in range(len(tokens)):
        for phrase in phrases:
            if tuple(tokens[i : i + len(phrase)]) == phrase:
                return tokens[:i] + tokens[i + len(phrase) :], phrase
    return tokens, None


def _home_word(token: str) -> bool:
    return token in _HOME_WORDS or token.startswith(_HOME_STEMS)


def _queue_tail(norm: str) -> tuple[str, str] | None:
    """«X в очередь», «X в мой список аниме пожалуйста»: (the queue phrase, the text in front of it) when ``norm`` ends
    with a queue phrase (trailing fillers aside), else None."""
    tokens = norm.split()
    while tokens:
        if site := next((p for p in _QUEUE_SITE if tuple(tokens[-len(p) :]) == p), None):
            del tokens[-len(site) :]
            continue
        for phrase in _QUEUE_TAIL_PHRASES:
            if len(tokens) >= len(phrase) and tuple(tokens[-len(phrase) :]) == phrase:
                return " ".join(phrase), " ".join(tokens[: -len(phrase)])
        # «в мои аниме» itself ends with a filler («аниме»): the phrase is tried before a filler is dropped
        if tokens[-1] not in _QUEUE_FILLERS:
            break
        tokens.pop()
    return None


def parse_queue_add(norm: str, target: str | None, *, slash: bool = False) -> Command | None:
    """«добавь X», «добавь X в очередь», «добавь в очередь X», «поставь X в очередь», «в очередь X», «X в очередь»,
    «добавь аниме X», «add X», «/add X» …: ``kind="queue_add"``, ``query`` = X (queue words, fillers and a season /
    episode spec removed;
    None = «добавь» alone), ``number`` = X when it is a bare 1..99 («добавь 2»: the service adds item 2 of a pending list
    when there is one, else X is a title). ``marked`` = a queue marker stood next to the title, ``specific`` = an
    anime-specific one (module comment), ``home_words`` = a home / assistant word is in the text (after a generic marker the service adds only a
    title the catalogue decides: «добавь песнь ночных сов в очередь»; an anime-specific marker ignores it).

    None when ``norm`` is something else («поставь X» plays). An empty ``Command`` (the AI assistant's) when there is no
    marker and the text is about the home: a home / assistant word («добавь звук», «добавь молоко в список покупок») or
    a room («добавь свет в спальне»)."""
    if norm == "очередь":  # the one-word answer to «включить или добавить в очередь?»
        return Command(kind="queue_add", verb=norm, target=target, marked=True)
    needs_phrase = False
    marker_verb = True  # the verb itself may be marked by «аниме» / a slash («добавь аниме X», «/add X»)
    lead_phrase = False
    if not (hit := _lead(norm, _QUEUE_ADD)):
        marker_verb = False
        if hit := _lead(norm, _QUEUE_PUT):
            needs_phrase = True  # «поставь фрирен» plays; only «поставь фрирен в очередь» queues
        elif hit := _lead(norm, _QUEUE_LEAD):  # «в очередь фрирен»: the leading phrase is the marker
            lead_phrase = True
        elif tail := _queue_tail(norm):  # «фрирен в очередь»: so is the closing one, whatever stands in front
            phrase_text, head = tail
            first, _, after = head.partition(" ")
            typo = next((v for v in _QUEUE_TYPO_VERBS if DamerauLevenshtein.distance(first, v) == 1), None)
            if typo and first not in _QUEUE_TYPO_VERBS:  # «добаь фрирен в очередь»
                return parse_queue_add(f"{typo} {after} {phrase_text}", target, slash=slash)
            if play := _lead(head, _PLAY):  # «давай фрирен в очередь»: the phrase wins over the play word
                head = play[1]
            hit = (phrase_text, head)
            lead_phrase = True
        else:
            return None
    verb, rest = hit
    tokens = rest.split()
    tokens_cut, phrase = _cut_queue_phrase(tokens)
    if needs_phrase and phrase is None:
        return None
    # «в список», «на jut.su»: not a marker, but not a title either
    tokens_cut = _cut_queue_phrase(tokens_cut, (*_QUEUE_NOISE, *_QUEUE_SITE))[0]
    anime_word = marker_verb and bool(tokens) and tokens[0] == "аниме"
    specific = anime_word or (marker_verb and slash) or (phrase is not None and phrase in _SPECIFIC)
    marked = specific or lead_phrase or phrase is not None
    home = any(_home_word(tok) for tok in tokens)
    if not marked and (home or target is not None):
        return Command()
    spec = split_spec(" ".join(tokens_cut))
    words = spec.query.split()
    while words and words[0] in _QUEUE_FILLERS:
        words.pop(0)
    while words and words[-1] in _QUEUE_FILLERS:
        words.pop()
    query = " ".join(words)
    return Command(
        kind="queue_add",
        query=query or None,
        season=spec.season,
        episode=spec.episode,
        number=int(query) if query.isdigit() and 1 <= int(query) <= MAX_PICK else None,
        verb=verb,
        target=target,
        marked=marked,
        specific=specific,
        home_words=home,
    )


def lone_play(cmd: Command) -> bool:
    """«включи», «смотреть», «в спальне», «включи в гостиной»: a play word and / or a room with nothing to play. Alone
    it goes on with the last episode or moves the running one; right after a title the AI assistant asked about it is
    the answer «play that» (``Service._follow_up``). «продолжи» / «дальше» always mean the last episode."""
    return (
        cmd.kind == "continue"
        and cmd.season is None
        and cmd.episode is None
        and (cmd.verb == "target" or cmd.verb in _PLAY)
    )


def _is_whole(text: str, words: tuple[str, ...]) -> str | None:
    for word in words:
        if text == word:
            return word
    return None


# --- the parser ----------------------------------------------------------------------------------------------------------
def parse_seek(text: str) -> Command | None:
    """«перемотай на 10:00» (a position), «вперёд 30», «назад 2 минуты», «перемотай вперёд на 1:30», «отмотай на
    30 секунд», «промотай 2 минуты» (deltas; bare numbers are seconds, a clock «m:ss» after «на» is a position)."""
    lowered = text.lower().replace("ё", "е").strip().rstrip(".!")
    folded = " ".join(fold_numbers(lowered.split()))
    m = _RE_SEEK.match(folded)
    if m is None or not (m.group("verb") or m.group("dir") or m.group("dir2")):
        return None
    clock, amount, unit = m.group("clock"), m.group("amount"), (m.group("unit") or "")
    direction = m.group("dir") or m.group("dir2") or ""
    back = direction.startswith(("назад", "back")) or (m.group("verb") or "").startswith("отмота")
    if clock:
        parts = [int(p) for p in clock.split(":")]
        seconds = sum(v * 60**i for i, v in enumerate(reversed(parts)))
    else:
        seconds = int(amount) * (
            3600 if unit.startswith(("час", "ч", "h")) else 60 if unit.startswith(("мин", "m")) else 1
        )
    relative = bool(direction or back or not clock)
    verb = m.group("verb") or direction
    return Command(kind="seek", number=-seconds if back else seconds, relative=relative, verb=verb)


def parse(text: str, rooms: Rooms | None = None) -> Command:
    raw = text.strip()
    if not raw:
        return Command()
    raw = _RE_SLASH_BOT.sub(r"\1", raw)  # «/add@my_bot x» in a group chat
    if m := _RE_DEEPLINK.match(raw):
        return Command(kind="play", query=m.group(1), episode=int(m.group(2)), verb="watch", specific=True)
    if seek := parse_seek(raw):
        return seek
    norm = normalize(raw)
    target: str | None = None
    if room := (rooms or NO_ROOMS).find(norm):
        target, start, end = room
        norm = _RE_WS.sub(" ", (norm[:start] + " " + norm[end:])).strip()
    if not norm:
        return Command(kind="continue", target=target, verb="target") if target else Command()
    words = norm.split()

    if any(w.startswith(_AUTOPLAY) for w in words):
        on: bool | None = None
        others = [w for w in words if not w.startswith(_AUTOPLAY)]
        if any(w in _ON for w in others):
            on = True
        elif any(w in _OFF for w in others):
            on = False
        return Command(kind="autoplay", on=on, target=target, verb="автоплей")

    if hit := _lead(norm, _HELP):
        return Command(kind="help", verb=hit[0], target=target)
    if hit := _lead(norm, _STATUS):
        return Command(kind="status", verb=hit[0], target=target)
    if hit := _lead(norm, _LOGIN):
        return Command(kind="login", verb=hit[0], target=target)
    if hit := _lead(norm, _RECOMMEND):
        return Command(kind="recommend", query=_strip_recommend(hit[1]) or None, verb=hit[0], target=target)
    if (hit := _lead(norm, _FOLLOWING)) and (not hit[1] or hit[0] != "слежу"):
        return Command(kind="following", verb=hit[0], target=target)
    if hit := _lead(norm, _WATCHING):
        return Command(kind="watching", verb=hit[0], target=target)
    if hit := _lead(norm, _RECENT):
        return Command(kind="recent", verb=hit[0], target=target)
    if hit := _lead(norm, _NEW):
        return Command(kind="new", verb=hit[0], target=target)
    if hit := _lead(norm, _GENRES):  # «жанры» → the genre buttons; «жанр боевик» → that selection
        rest = _strip_fillers(hit[1])
        return Command(kind="catalog" if rest else "genres", query=rest or None, verb=hit[0], target=target)
    if hit := _lead(norm, _CATALOG):  # «каталог исекай», «каталог 2024 сериалы»
        return Command(kind="catalog", query=_strip_fillers(hit[1]) or None, verb=hit[0], target=target)
    if hit := _lead(norm, _EPISODES):
        return Command(kind="episodes", query=_strip_fillers(hit[1]) or None, verb=hit[0], target=target)

    if (q := _is_whole(norm, tuple(str(q) for q in QUALITIES))) or (
        (qm := _RE_QUALITY.match(norm)) and int(qm.group(1)) in QUALITIES
    ):
        return Command(kind="quality", quality=int(q or qm.group(1)), verb="качество", target=target)
    if hit := _lead(norm, _QUALITY):
        spec = split_spec("качество " + hit[1]) if hit[1] else _Spec(query="")
        if hit[1] and spec.quality is None and not hit[1].replace(" ", "").isdigit():
            return Command()  # «качество воздуха в спальне»: not a video quality
        return Command(kind="quality", quality=spec.quality, verb=hit[0], target=target)

    folded = " ".join(fold_numbers(words))
    if folded.isdigit() and 1 <= int(folded) <= MAX_PICK:
        return Command(kind="pick", number=int(folded), verb="номер", target=target, bare=True)
    if (hit := _lead(folded, _PICK_PREFIX)) and hit[1].isdigit():
        return Command(kind="pick", number=int(hit[1]), verb=hit[0], target=target)

    if (queue := parse_queue_add(norm, target, slash=raw.startswith("/"))) is not None:
        return queue
    if hit := _lead(norm, _UNFOLLOW):
        return Command(
            kind="unfollow",
            query=_strip_fillers(hit[1]) or None,
            verb=hit[0],
            target=target,
            specific=say_anime(hit[1]),
        )
    if hit := _lead(norm, _FOLLOW):
        return Command(
            kind="follow",
            query=_strip_fillers(hit[1]) or None,
            verb=hit[0],
            target=target,
            specific=say_anime(hit[1]),
        )
    if hit := _lead(norm, _SEARCH):
        query = _strip_fillers(re.sub(r"^(?:ли|у тебя|на jut su|на сайте|там)\s+", "", hit[1]))
        return Command(
            kind="search", query=query or None, verb=hit[0], target=target, specific=say_anime(hit[1])
        )

    if hit := _lead(norm, _STOP):
        rest = _strip_fillers(hit[1])
        if rest in _STOP_OBJECTS:
            return Command(kind="stop", verb=hit[0], target=target)
        return Command()  # «выключи телек», «останови пылесос», «стоп музыка» belong to the home, not to us
    if hit := _lead(norm, _PAUSE):
        rest = _strip_fillers(hit[1])
        if rest and rest not in _STOP_OBJECTS:
            return Command()  # «приостанови пылесос», «пауза музыка»: not ours
        return Command(kind="pause", verb=hit[0], target=target)
    if (hit := _lead(norm, _RESUME)) and not _strip_fillers(hit[1]):
        return Command(kind="resume", verb=hit[0], target=target)
    if (hit := _lead(norm, _NEXT)) or words[0].startswith("следующ"):
        verb = hit[0] if hit else words[0]
        rest = _strip_tail(norm[len(verb) :].strip())
        return Command(kind="next", verb=verb, target=target) if not rest else _play(rest, verb, target, norm)
    if (hit := _lead(norm, _PREV)) or words[0].startswith("предыдущ"):
        verb = hit[0] if hit else words[0]
        rest = _strip_tail(norm[len(verb) :].strip())
        return Command(kind="prev", verb=verb, target=target) if not rest else _play(rest, verb, target, norm)

    if hit := _lead(norm, _CONTINUE):
        rest = _strip_fillers(hit[1])
        if not rest or rest in ("просмотр", "смотреть", "серию"):
            return Command(kind="continue", verb=hit[0], target=target)
        return _play(rest, hit[0], target, norm)
    if hit := _lead(norm, _PLAY):
        rest = _strip_fillers(hit[1])
        if not rest or rest in ("серию", "дальше"):
            return Command(kind="continue", verb=hit[0], target=target)
        if fold_numbers(rest.split()) == [rest] and rest.isdigit() and 1 <= int(rest) <= MAX_PICK:
            return Command(
                kind="pick", number=int(rest), verb=hit[0], target=target, force_play=hit[0] in _FORCE_PLAY
            )
        return _play(rest, hit[0], target, hit[1])
    return _play(norm, None, target)


def _play(text: str, verb: str | None, target: str | None, said: str | None = None) -> Command:
    """``said`` = the text the anime words are looked for in (``text`` has lost its fillers, «аниме» among them)."""
    spec = split_spec(text)
    specific = verb in _ANIME_VERBS or say_anime(text if said is None else said)
    if not spec.query:
        if verb is None:
            return Command()
        return Command(
            kind="continue",
            season=spec.season,
            episode=spec.episode,
            quality=spec.quality,
            verb=verb,
            target=target,
        )
    return Command(
        kind="play",
        query=spec.query,
        season=spec.season,
        episode=spec.episode,
        quality=spec.quality,
        verb=verb,
        target=target,
        specific=specific,
    )
