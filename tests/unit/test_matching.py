from __future__ import annotations

import pytest

from custom_components.jutsu_tv.core.matching import (
    STRONG_SCORE,
    Match,
    candidates,
    choose,
    match,
    names_only,
    normalize,
    score,
    sound_key,
    spans,
    translit_lat_to_ru,
    translit_ru_to_lat,
)
from custom_components.jutsu_tv.core.models import Anime

CATALOGUE = [
    Anime(slug="oneepiece", title_ru="Ван Пис", title_en="One Piece"),
    Anime(slug="oneepiece-stampede", title_ru="Ван Пис: Стампид", title_en="One Piece: Stampede"),
    Anime(slug="naruuto", title_ru="Наруто", title_en="Naruto"),
    Anime(slug="naruto-shippuuden", title_ru="Наруто: Ураганные хроники", title_en="Naruto Shippuuden"),
    Anime(
        slug="boruto", title_ru="Боруто: Новое поколение Наруто", title_en="Boruto: Naruto Next Generations"
    ),
    Anime(slug="frieren", title_ru="Провожающая в последний путь Фрирен", title_en="Sousou no Frieren"),
    Anime(slug="shingekii-no-kyojin", title_ru="Атака титанов", title_en="Shingeki no Kyojin"),
    Anime(slug="onepuunchman", title_ru="Ванпанчмен", title_en="One Punch Man", aliases=["опм"]),
    Anime(slug="fullmeetal-alchemist", title_ru="Стальной алхимик", title_en="Fullmetal Alchemist"),
    Anime(slug="kime-no-yaiba", title_ru="Клинок, рассекающий демонов", title_en="Kimetsu no Yaiba"),
    Anime(slug="jujutsu-kaisen", title_ru="Магическая битва", title_en="Jujutsu Kaisen"),
]
BY_SLUG = {a.slug: a for a in CATALOGUE}


def best(query: str) -> str | None:
    found = match(query, CATALOGUE)
    return found[0].anime.slug if found else None


@pytest.mark.parametrize(
    ("query", "slug"),
    [
        ("ван пис", "oneepiece"),
        ("Ван Пис", "oneepiece"),
        ("ванпис", "oneepiece"),
        ("one piece", "oneepiece"),
        ("onepiece", "oneepiece"),
        ("van pis", "oneepiece"),  # Latin transliteration of the Russian title
        ("ван пиис", "oneepiece"),  # typo
        ("вам пис", "oneepiece"),
        ("ван пис стампид", "oneepiece-stampede"),
        ("наруто", "naruuto"),
        ("narutto", "naruuto"),
        ("наруто ураганные", "naruto-shippuuden"),
        ("шипуден", "naruto-shippuuden"),
        ("боруто", "boruto"),
        ("фрирен", "frieren"),
        ("frieren", "frieren"),
        ("провожающая фрирен", "frieren"),
        ("атака титанов", "shingekii-no-kyojin"),
        ("атака титонов", "shingekii-no-kyojin"),
        ("шингеки но кёдзин", "shingekii-no-kyojin"),  # romaji → Cyrillic
        ("ванпанчмен", "onepuunchman"),
        ("ван панч мен", "onepuunchman"),
        ("опм", "onepuunchman"),  # alias
        ("one punch man", "onepuunchman"),
        ("стальной алхимик", "fullmeetal-alchemist"),
        ("стальной", "fullmeetal-alchemist"),
        ("алхимик", "fullmeetal-alchemist"),
        ("клинок рассекающий демонов", "kime-no-yaiba"),
        ("клинок", "kime-no-yaiba"),
        ("кимецу но яйба", "kime-no-yaiba"),
        ("магическая битва", "jujutsu-kaisen"),
        ("джуджуцу кайсен", "jujutsu-kaisen"),
    ],
)
def test_best_match(query: str, slug: str) -> None:
    assert best(query) == slug, match(query, CATALOGUE)[:3]


@pytest.mark.parametrize("query", ["как дела", "погода завтра", "включи свет", "", "   ", "?!"])
def test_no_match(query: str) -> None:
    assert match(query, CATALOGUE) == []


def test_results_sorted_and_limited() -> None:
    found = match("наруто", CATALOGUE)
    assert [m.anime.slug for m in found][:3] == ["naruuto", "naruto-shippuuden", "boruto"]
    assert found[0].score == 1.0
    assert all(found[i].score >= found[i + 1].score for i in range(len(found) - 1))
    assert len(match("наруто", CATALOGUE, limit=1)) == 1


def test_exact_title_beats_longer_titles_containing_it() -> None:
    kind, picked = choose(match("ван пис", CATALOGUE))
    assert kind == "pick" and picked[0].anime.slug == "oneepiece"
    kind, picked = choose(match("наруто", CATALOGUE))
    assert kind == "pick" and picked[0].anime.slug == "naruuto"


def test_choose_rules() -> None:
    assert choose([]) == ("none", [])
    strong = [Match(BY_SLUG["naruuto"], 0.9), Match(BY_SLUG["boruto"], 0.7)]
    assert choose(strong) == ("pick", [strong[0]])
    close = [Match(BY_SLUG["naruuto"], 0.9), Match(BY_SLUG["boruto"], 0.8)]
    assert choose(close) == ("ask", close)
    lone = [Match(BY_SLUG["frieren"], 0.78)]
    assert choose(lone) == ("pick", lone)
    weak_pair = [Match(BY_SLUG["naruuto"], 0.7), Match(BY_SLUG["boruto"], 0.65)]
    assert choose(weak_pair) == ("ask", weak_pair)
    exact_tie = [Match(BY_SLUG["naruuto"], 1.0), Match(BY_SLUG["boruto"], 1.0)]
    assert choose(exact_tie) == ("ask", exact_tie)


def test_typo_asks_when_two_are_close() -> None:
    kind, options = choose(match("нарута", CATALOGUE))
    assert kind in ("pick", "ask") and options[0].anime.slug == "naruuto"


def test_candidates_and_weights() -> None:
    cands = dict(candidates(BY_SLUG["onepuunchman"]))
    assert cands["ванпанчмен"] == 1.0 and cands["one punch man"] == 1.0 and cands["опм"] == 1.0
    assert cands["vanpanchmen"] < 1.0  # transliteration ranks below the real titles
    assert "оне пунч ман" in cands
    assert candidates(Anime(slug="x", title_ru="")) == []


def test_score_edges() -> None:
    assert score("", "x") == 0.0 and score("x", "") == 0.0
    assert score("ван пис", "ван пис") == 1.0
    assert score("ванпис", "ван пис") == 1.0
    assert 0.6 < score("ван пиис", "ван пис") < 1.0
    assert score("ван", "ван пис") < 0.85  # short queries do not get containment credit


def test_normalize_and_translit() -> None:
    assert normalize("  Ван-Пис: Стампид!  ") == "ван пис стампид"
    assert translit_ru_to_lat("ван пис") == "van pis"
    assert translit_ru_to_lat("щука ёж") == "schuka ёzh"  # ё is folded by normalize() before transliteration
    assert translit_lat_to_ru("shingeki no kyojin") == "шингеки но кеджин"
    assert translit_lat_to_ru("one piece") == "оне пиеке"
    assert translit_lat_to_ru("x-men 2") == "кс-мен 2"


LONG = Anime(
    slug="kaoru-wa-rin",
    title_ru="Благоухающий цветок расцветает с достоинством",
    title_en="Kaoru Hana wa Rin to Saku",
)


@pytest.mark.parametrize(
    "query",
    [
        "благоухающий цветок расцветает с достоинством",
        "Благоухающий цветок",
        "благаухающий цветок расцветает",  # a typo inside a word
        "kaoru hana wa rin to saku",
        "kaoruhanawarintosaku",  # spaces aside
    ],
)
def test_names_only_takes_the_title_and_its_words(query: str) -> None:
    assert names_only(query, LONG)


@pytest.mark.parametrize(
    "query",
    [
        "благоухающий цветок расцветает с достоинством в очередь",  # scored 0.91 and started the TV
        "добаь благоухающий цветок расцветает с достоинством",
        "благоухающий цветок расцветает с достоинством это про что",
        "",
    ],
)
def test_names_only_refuses_words_the_title_does_not_have(query: str) -> None:
    assert not names_only(query, LONG)


def test_names_only_short_titles() -> None:
    one_piece = CATALOGUE[0]
    assert (
        names_only("ван пис", one_piece)
        and names_only("ванпис", one_piece)
        and names_only("one piece", one_piece)
    )
    assert names_only("нарута", CATALOGUE[2])
    assert not names_only("ван пис в очередь", one_piece)


# --- spoken titles: as speech-to-text heard them («Хоримия» may come as «Харими Наджуцу») ---------------
HEARD = [
    Anime(slug="horimiya", title_ru="Хоримия", title_en="Horimiya"),
    Anime(slug="aria", title_ru="Ария", title_en="Aria"),
    Anime(slug="kusuriya", title_ru="Монолог фармацевта", title_en="Kusuriya no Hitorigoto"),
    Anime(slug="naruto", title_ru="Наруто", title_en="Naruto"),
    Anime(
        slug="boruto", title_ru="Боруто: Новое поколение Наруто", title_en="Boruto: Naruto Next Generations"
    ),
]


@pytest.mark.parametrize(
    ("heard", "slug"),
    [
        (
            "харими наджуцу",
            "horimiya",
        ),  # a misheard extra word: the whole query finds nothing, a run of it does
        ("харими", "horimiya"),
        ("хари мия", "horimiya"),
        ("монолог фармазона", "kusuriya"),
    ],
)
def test_a_misheard_title_still_finds_the_anime(heard: str, slug: str) -> None:
    found = match(heard, HEARD)
    assert found and found[0].anime.slug == slug, found[:3]


def test_sound_alone_never_decides() -> None:
    """«нарута» sounds exactly like «наруто», yet a sound match stays under the automatic pick: the LLM decides."""
    assert sound_key("наруто") == sound_key("нарута") == "нарута"
    heard_only = match("нарута", [Anime(slug="naruto", title_ru="Наруто")])
    assert heard_only[0].score < STRONG_SCORE
    assert match("боруто", HEARD)[0].anime.slug == "boruto"  # a spelled match still wins over a sound one


def test_runs_of_words_only_when_the_whole_query_finds_nothing() -> None:
    assert spans("харими наджуцу") == [("харими", 0.8), ("наджуцу", 0.8)]
    assert spans("хоримия") == []
    # «наруто ураганные» names a longer title: the run «наруто» must not pull the shorter one ahead
    found = match("наруто боруто новое поколение", HEARD)
    assert found[0].anime.slug == "boruto"
