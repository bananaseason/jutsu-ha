"""Build ``translations/<lang>.json`` and ``icons.json`` from the fragments in ``translations_src/``.

Each area of the integration owns its fragments, so parallel changes never touch one file:
``translations_src/<area>.<lang>.json`` (a subtree of HA's translation format: ``config``, ``options``, ``entity``,
``services``, ``exceptions``, ``issues``, ``config_subentries`` …) and ``translations_src/<area>.icons.json``.
Fragments are deep-merged; two fragments setting the same leaf is an error.

    python script/translations.py          # write the merged files
    python script/translations.py --check  # fail when the committed files are not what the fragments give
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "translations_src"
PKG = ROOT / "custom_components" / "jutsu_tv"
LANGS = ("en", "ru")


def merge(into: dict[str, Any], add: dict[str, Any], where: str, path: tuple[str, ...] = ()) -> None:
    for key, value in add.items():
        here = (*path, key)
        if key in into:
            if isinstance(into[key], dict) and isinstance(value, dict):
                merge(into[key], value, where, here)
                continue
            raise SystemExit(f"{where}: {'.'.join(here)} is already set by another fragment")
        into[key] = value


def build(suffix: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for file in sorted(SRC.glob(f"*.{suffix}.json")):
        merge(out, json.loads(file.read_text("utf-8")), file.name)
    return out


def render(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def targets() -> dict[Path, str]:
    files = {PKG / "translations" / f"{lang}.json": render(build(lang)) for lang in LANGS}
    files[PKG / "icons.json"] = render(build("icons"))
    return files


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    stale = []
    for path, text in targets().items():
        current = path.read_text("utf-8") if path.exists() else None
        if current == text:
            continue
        if args.check:
            stale.append(path.relative_to(ROOT))
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, "utf-8")
            print(f"wrote {path.relative_to(ROOT)}")
    if stale:
        print("stale (run python script/translations.py):", *stale, sep="\n  ")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
