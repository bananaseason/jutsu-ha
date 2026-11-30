"""Logging helpers: one line per event as ``event=<name> key=value ...``.

Usage::

    log = logging.getLogger("custom_components.jutsu_tv.service")
    event(log, "play.start", slug="oneepiece", episode=13)
"""

from __future__ import annotations

import logging
from typing import Any

_ROOT = "custom_components.jutsu_tv"


def format_event(name: str, **kw: Any) -> str:
    """``event=name k=v ...``; values with spaces are quoted, None values are dropped."""
    parts = [f"event={name}"]
    for k, v in kw.items():
        if v is None:
            continue
        s = str(v)
        if " " in s or "=" in s or not s:
            s = '"' + s.replace('"', "'") + '"'
        parts.append(f"{k}={s}")
    return " ".join(parts)


def event(log: logging.Logger, name: str, *, level: int = logging.INFO, **kw: Any) -> None:
    log.log(level, format_event(name, **kw))


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(f"{_ROOT}.{name}")
