"""Locale loader: ``t("play.started", title=...)`` reads ``custom_components/jutsu_tv/locale/<lang>.toml``.

Keys are dotted paths into the TOML tables (``section.key``). A missing key returns the key itself so a typo
is visible instead of crashing; a missing format argument leaves the placeholder in place for the same reason.
``en.toml`` is the fallback for keys absent from the active locale.

The active language is set once at start with :func:`set_locale` (it reads the TOML file: call it from an executor
inside an event loop); callers that need another language pass ``lang`` explicitly: ``t(key, lang, **kw)``.
:func:`lookup` returns raw TOML values (lists, tables).
"""

from __future__ import annotations

import string
import tomllib
from pathlib import Path
from typing import Any

LOCALE_DIR = Path(__file__).parent / "locale"
DEFAULT = "ru"
FALLBACK = "en"

_raw: dict[str, dict[str, Any]] = {}
_tables: dict[str, dict[str, str]] = {}
_active = DEFAULT


class _Safe(dict):
    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


def _flatten(data: dict[str, Any], prefix: str = "") -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in data.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flatten(v, key + "."))
        else:
            out[key] = str(v)
    return out


def available() -> list[str]:
    return sorted(p.stem for p in LOCALE_DIR.glob("*.toml"))


def load_locale(lang: str) -> dict[str, Any]:
    """Load (and cache) the raw TOML tables of one locale."""
    if lang not in _raw:
        path = LOCALE_DIR / f"{lang}.toml"
        if not path.is_file():
            raise FileNotFoundError(f"locale {lang!r} not found in {LOCALE_DIR}")
        _raw[lang] = tomllib.loads(path.read_text(encoding="utf-8"))
    return _raw[lang]


def load(lang: str) -> dict[str, str]:
    """Load (and cache) one locale as a flat ``section.key -> text`` table."""
    if lang not in _tables:
        _tables[lang] = _flatten(load_locale(lang))
    return _tables[lang]


def set_locale(lang: str) -> None:
    global _active
    load(lang)
    _active = lang


def get_locale() -> str:
    return _active


def lookup(key: str, lang: str | None = None) -> Any:
    """Raw value at the dotted ``key`` (str, list or table), or None when absent (fallback locale tried too)."""
    for candidate in (lang or _active, FALLBACK):
        node: Any = load_locale(candidate)
        for part in key.split("."):
            if not isinstance(node, dict) or part not in node:
                node = None
                break
            node = node[part]
        if node is not None:
            return node
    return None


def table(key: str, lang: str | None = None) -> dict[str, Any]:
    value = lookup(key, lang)
    return dict(value) if isinstance(value, dict) else {}


def t(key: str, lang: str | None = None, **kw: Any) -> str:
    """Translate ``key`` (active locale unless ``lang`` is given) with ``str.format`` style substitution."""
    active = lang or _active
    text = load(active).get(key)
    if text is None and active != FALLBACK:
        text = load(FALLBACK).get(key)
    if text is None:
        return key
    if not kw:
        return text
    return string.Formatter().vformat(text, (), _Safe(kw))


def plural_form(n: int, lang: str | None = None) -> str:
    """``one`` / ``few`` / ``many`` for a count: Russian 1 серия, 2 серии, 5 серий; English 1 episode, 2 episodes
    (``few`` and ``many`` are the same there)."""
    if (lang or _active) != "ru":
        return "one" if n == 1 else "many"
    n = abs(int(n))
    if n % 10 == 1 and n % 100 != 11:
        return "one"
    if 2 <= n % 10 <= 4 and not 12 <= n % 100 <= 14:
        return "few"
    return "many"


def human_duration(seconds: int | None) -> str:
    """``mm:ss`` or ``h:mm:ss`` for replies; language neutral."""
    s = max(0, int(seconds or 0))
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m:02d}:{sec:02d}"
