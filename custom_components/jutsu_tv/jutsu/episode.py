"""episode() and sources() for an episode page; raises GatedError on placeholder sources."""

from __future__ import annotations

import html as html_lib

from ..core.models import Episode, Source
from ..jutsu import site
from ..jutsu.client import GatedError, JutsuClient, LoginExpired, ParseError


async def episode(client: JutsuClient, path: str) -> Episode:
    """Fetch ``path`` (like ``oneepiece/episode-1.html``) and return the Episode with its page-level facts."""
    body = await client.get("/" + path.lstrip("/"))
    return parse_episode_page(body, path)


async def sources(client: JutsuClient, ep: Episode) -> list[Source]:
    """Playable mp4 links of ``ep`` (highest quality first).

    Raises LoginExpired when the session is anonymous and GatedError when a logged-in page still only offers the
    ``pixel.png`` placeholders (no Jutsu+ on the account).
    """
    body = await client.get("/" + ep.path.lstrip("/"), require_login=True)
    fresh = parse_episode_page(body, ep.path)
    _merge(ep, fresh)
    return sources_from_page(body, ep.path)


def sources_from_page(body: str, path: str = "") -> list[Source]:
    """Pure variant of ``sources`` for an already fetched page."""
    found = parse_sources(body)
    if not found:
        raise ParseError(f"episode {path!r}: no <source> tags")
    real = [s for s in found if not site.is_placeholder_source(s.url)]
    if not real:
        hash_m = site.RE_LOGIN_HASH.search(body)
        if hash_m and hash_m.group(1) == "":
            raise LoginExpired(f"episode {path!r}: anonymous page (placeholder sources)")
        raise GatedError(f"episode {path!r}: only placeholder sources (Jutsu+ required)")
    return real


def is_gated(body: str) -> bool:
    """True when the page shows the Jutsu+ gate or only placeholder sources."""
    if site.GATED_MARK in body:
        return True
    found = parse_sources(body)
    return bool(found) and all(site.is_placeholder_source(s.url) for s in found)


# --- parsers (pure) ----------------------------------------------------------------------------------------------------
def parse_sources(body: str) -> list[Source]:
    """``<source>`` tags of the video.js player, falling back to the ``data-player-*`` attributes."""
    result: dict[int, Source] = {}
    for attrs_text in site.RE_SOURCE_TAG.findall(body):
        attrs = dict(site.RE_ATTR.findall(attrs_text))
        url = attrs.get("src")
        res = attrs.get("res") or attrs.get("label", "").rstrip("p")
        if not url or not res.isdigit():
            continue
        quality = int(res)
        result.setdefault(
            quality, Source(quality=quality, url=html_lib.unescape(url), lang=attrs.get("lang", "ru"))
        )
    if not result:
        for res, url in site.RE_WAP_PLAYER.findall(body):
            result.setdefault(int(res), Source(quality=int(res), url=html_lib.unescape(url)))
    return [result[q] for q in sorted(result, reverse=True)]


def parse_episode_page(body: str, path: str) -> Episode:
    path = path.lstrip("/")
    parsed = site.RE_EPISODE_PATH.match(path)
    blob = site.decode_pview_blob(body)
    script = blob + "\n" + body  # globals may sit in the blob (category, season...) or in plain script (id)
    pview_id = _str(site.RE_PVIEW_ID, script)
    if parsed:
        slug = parsed.group("slug")
        number = int(parsed.group("number"))
        season = int(parsed.group("season")) if parsed.group("season") else None
        kind = "film" if parsed.group("kind") == "film" else "episode"
    else:
        slug = _str(site.RE_PVIEW_ANIME, script) or ""
        number = _int(site.RE_PVIEW_EPISODE, script) or 0
        season = _int(site.RE_PVIEW_SEASON, script) or None
        kind = "episode"
    if pview_id is None and not parsed:
        raise ParseError(f"episode {path!r}: neither pview_id nor a recognisable path")
    h1 = site.RE_EPISODE_H1.search(body)
    title = site.RE_EPISODE_TITLE.search(body)
    duration = _int(site.RE_VIDEO_DURATION, script)
    if duration is None:
        meta = site.RE_META_DURATION.search(body)
        duration = site.parse_iso_duration(meta.group(1)) if meta else None
    next_m = site.RE_NEXT_EPISODE.search(body)
    intro_start, intro_end, outro_start = parse_timecodes(script, duration)
    return Episode(
        anime_slug=slug,
        number=number,
        path=path,
        season=season,
        kind=kind,
        pview_id=pview_id,
        category=_str(site.RE_PVIEW_CATEGORY, script),
        title=html_lib.unescape(title.group(1)).strip() if title else None,
        label=html_lib.unescape(h1.group(1)).strip() if h1 else "",
        duration_s=duration,
        next_path=next_m.group(1) if next_m else None,
        resume_s=_int(site.RE_EPISODE_LOGGED_START, script),
        intro_start_s=intro_start,
        intro_end_s=intro_end,
        outro_start_s=outro_start,
    )


def parse_timecodes(script: str, duration_s: int | None) -> tuple[int | None, int | None, int | None]:
    """``(intro_start, intro_end, outro_start)`` in seconds from the page's player globals; None for what is absent
    or makes no sense (the opening needs both ends with ``intro_end > intro_start`` and ``intro_end`` before the
    end of the video; the ending must start after the opening and before the video ends)."""
    intro_start = _int(site.RE_VIDEO_INTRO_START, script)
    intro_end = _int(site.RE_VIDEO_INTRO_END, script)
    outro_start = _int(site.RE_VIDEO_OUTRO_START, script)
    if (
        intro_start is None
        or intro_end is None
        or intro_end <= intro_start
        or (duration_s is not None and intro_end >= duration_s)
    ):
        intro_start = intro_end = None
    if outro_start is not None and (
        outro_start <= (intro_end or 0) or (duration_s is not None and outro_start >= duration_s)
    ):
        outro_start = None
    return intro_start, intro_end, outro_start


def _merge(target: Episode, fresh: Episode) -> None:
    """Copy page-level facts into an Episode that came from the anime list."""
    for name in (
        "pview_id",
        "category",
        "title",
        "duration_s",
        "next_path",
        "resume_s",
        "intro_start_s",
        "intro_end_s",
        "outro_start_s",
    ):
        value = getattr(fresh, name)
        if value is not None:
            setattr(target, name, value)
    if fresh.label and not target.label:
        target.label = fresh.label


def _int(pattern, text: str) -> int | None:
    m = pattern.search(text)
    return int(m.group(1)) if m else None


def _str(pattern, text: str) -> str | None:
    m = pattern.search(text)
    return m.group(1) if m else None
