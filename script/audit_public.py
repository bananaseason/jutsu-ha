"""Fail when a tree that is about to be published contains anything private.

    python script/audit_public.py <tree> [--allow script/audit_allow.txt]

Scans every text file under <tree> (case-insensitive) for addresses, account data, process notes and secrets.
Patterns that would themselves be private (names, the maintainer's own setup) live in a local ``audit_private.txt``
next to this script (``name<TAB>regex`` per line), which is never published; extra private strings can also be
passed through the ``AUDIT_EXTRA`` environment variable (``|``-separated). An allow file lists ``path:regex`` pairs
for reviewed false positives.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from pathlib import Path

PATTERNS: dict[str, str] = {
    "private address": r"\b192\.168\.\d+\.\d+|\b10\.\d+\.\d+\.\d+\b|\b100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.\d+\.\d+",
    "tailnet": r"\.ts\.net\b|\btail[0-9a-f]{6}\b",
    "mDNS host": r"homeassistant\.local",
    "old service port": r":10210\b",
    "MAC address": r"\b([0-9a-f]{2}:){5}[0-9a-f]{2}\b",
    "live-test date": r"\blive[ ,(]+20\d\d|\b(since|on) 20\d\d-\d\d-\d\d|checked 20\d\d-\d\d-\d\d|20\d\d-1[01]-[0-3]\d",
    "process note": r"\bWP\d+[a-z]?\b|TASKS\.md|SPIKES\.md|RUNBOOK\.md|BRIEF\.md|\bclaude\b|co-authored-by",
    "account id": r"dle_user_id=\d|login_hash[\"'=:\s]+[0-9a-f]{16,}",
    "chat id": r"chat_id[\"'=:\s]+-?\d{6,}|-100\d{9,}",
    "token": r"eyJ[A-Za-z0-9_-]{20,}|gh[op]_[A-Za-z0-9]{20,}|\b\d{8,10}:[A-Za-z0-9_-]{35}\b",
}
SKIP_DIRS = {".git", ".venv", "__pycache__", "node_modules", ".ruff_cache", ".pytest_cache"}
BINARY = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".webp", ".zip", ".pyc", ".db"}
DATE_OK = {"CHANGELOG.md"}  # release dates
SKIP_FILES = {
    "uv.lock",
    "audit_public.py",
    "audit_private.txt",
}  # upload dates of packages; the patterns themselves


def load_allow(path: Path | None) -> list[tuple[str, re.Pattern[str]]]:
    if path is None or not path.exists():
        return []
    out = []
    for line in path.read_text("utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            file, _, regex = line.partition(":")
            out.append((file, re.compile(regex, re.IGNORECASE)))
    return out


def read(file: Path) -> str | None:
    for encoding in ("utf-8", "cp1251"):
        try:
            return file.read_text(encoding)
        except UnicodeDecodeError:
            continue
    return None


def load_private(path: Path | None) -> dict[str, str]:
    """``name<TAB>regex`` lines of the local private pattern file; empty when there is none."""
    if path is None or not path.exists():
        return {}
    out = {}
    for line in path.read_text("utf-8").splitlines():
        if line.strip() and not line.startswith("#"):
            name, _, regex = line.partition("\t")
            out[name.strip()] = regex.strip()
    return out


def audit(
    tree: Path, allow: list[tuple[str, re.Pattern[str]]], private: dict[str, str] | None = None
) -> list[str]:
    patterns = {name: re.compile(rx, re.IGNORECASE) for name, rx in {**PATTERNS, **(private or {})}.items()}
    extra = [s for s in os.environ.get("AUDIT_EXTRA", "").split("|") if s.strip()]
    if extra:
        patterns["private string"] = re.compile("|".join(re.escape(s) for s in extra), re.IGNORECASE)
    hits = []
    for file in sorted(tree.rglob("*")):
        if (
            not file.is_file()
            or SKIP_DIRS & set(file.parts)
            or file.suffix.lower() in BINARY
            or file.name in SKIP_FILES
        ):
            continue
        rel = file.relative_to(tree).as_posix()
        text = read(file)
        if text is None:
            continue
        for lineno, line in enumerate(text.splitlines(), 1):
            for name, rx in patterns.items():
                if name == "live-test date" and file.name in DATE_OK:
                    continue
                m = rx.search(line)
                if m and not any(f == rel and a.search(line) for f, a in allow):
                    hits.append(f"{rel}:{lineno}: {name}: {m.group(0)!r}")
    return hits


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("tree", type=Path)
    parser.add_argument("--allow", type=Path, default=Path(__file__).with_name("audit_allow.txt"))
    parser.add_argument("--private", type=Path, default=Path(__file__).with_name("audit_private.txt"))
    args = parser.parse_args()
    hits = audit(args.tree, load_allow(args.allow), load_private(args.private))
    for hit in hits:
        print(hit)
    print(f"{len(hits)} finding(s)")
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
