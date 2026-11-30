"""Cookie export helper shared by the programmatic login: the jar in the shape ``cookies.json`` is read back from."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from ..jutsu.client import COOKIES_FILE


def write_cookie_export(profile_dir: Path, cookies: list[dict[str, Any]]) -> Path:
    """Write a cookie list (``context.cookies()`` shape) to ``cookies.json`` readable by the current user only."""
    profile_dir.mkdir(parents=True, exist_ok=True)
    path = profile_dir / COOKIES_FILE
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cookies, ensure_ascii=False, indent=0), "utf-8")
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return path
