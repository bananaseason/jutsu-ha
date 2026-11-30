"""The translation files read well and stay complete: every form field is explained, both languages have the same
texts, and the Russian UI addresses the user formally."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

PACKAGE = Path(__file__).resolve().parents[2] / "custom_components" / "jutsu_tv"
TRANSLATIONS = PACKAGE / "translations"
INFORMAL = re.compile(
    r"\b(?:ты|тебя|тебе|твой|твоя|твоё|твои|проверь|найди|подожди|введи|выбери|войди|попробуй|нажми|загляни)\b",
    re.IGNORECASE,
)
LANGS = ("en", "ru")


def load(lang: str) -> dict[str, Any]:
    return json.loads((TRANSLATIONS / f"{lang}.json").read_text("utf-8"))


def leaves(node: Any, path: tuple[str, ...] = ()) -> dict[tuple[str, ...], str]:
    if isinstance(node, dict):
        return {k: v for key, value in node.items() for k, v in leaves(value, (*path, key)).items()}
    return {path: str(node)}


@pytest.mark.parametrize("lang", LANGS)
def test_every_form_field_has_a_description(lang: str) -> None:
    missing: list[str] = []

    def walk(node: Any, path: tuple[str, ...]) -> None:
        if not isinstance(node, dict):
            return
        data = node.get("data")
        if isinstance(data, dict):
            described = node.get("data_description", {})
            missing.extend(".".join((*path, key)) for key in data if key not in described)
        for key, value in node.items():
            walk(value, (*path, key))

    walk(load(lang), ())
    assert missing == []


def test_english_and_russian_have_the_same_keys() -> None:
    assert set(leaves(load("en"))) == set(leaves(load("ru")))


def test_placeholders_are_the_same_in_both_languages() -> None:
    en, ru = leaves(load("en")), leaves(load("ru"))
    pattern = re.compile(r"\{(\w+)\}")
    assert {k: set(pattern.findall(v)) for k, v in en.items()} == {
        k: set(pattern.findall(v)) for k, v in ru.items()
    }


def test_the_russian_ui_uses_the_formal_you() -> None:
    found = {".".join(k): v for k, v in leaves(load("ru")).items() if INFORMAL.search(v)}
    assert found == {}


def test_the_russian_panel_uses_the_formal_you_and_the_shared_terms() -> None:
    script = (PACKAGE / "frontend" / "jutsu-tv-panel.js").read_text("utf-8")
    russian = script[script.index("  ru: {") : script.index("  en: {")]
    assert INFORMAL.findall(russian) == []
    assert "Автоплей" not in russian and "Слежу" not in russian


def test_one_spelling_of_the_shared_terms() -> None:
    texts = " ".join(leaves(load("ru")).values()) + " " + " ".join(leaves(load("en")).values())
    for wrong in ("Автоплей", "автоплей", "Catalogue", "catalogue", "Фриерен", "рендерер"):
        assert wrong not in texts
