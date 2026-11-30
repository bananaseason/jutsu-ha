"""Build ``panel/dev/fake_data.js`` — the data behind the fake ``hass`` of the panel's dev page.

Titles, posters (gen.jut.su), years, episode counts and the catalogue's filter chips come from the committed
fixtures (``tests/fixtures/jutsu/catalog_page1.html``); One Piece and Attack on Titan get their real details card
(Russian description, genres, arcs / seasons) from ``anime_*.html``. AniList is asked once (network) for the real
covers, banners, scores and English synopses of the same titles — the HTTPS artwork the service pushes as
``poster_https`` / ``banner_https``. Without network the jut.su thumbnails stand in.

    uv run python panel/dev/make_fake_data.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from custom_components.jutsu_tv.core.details import details_fields
from custom_components.jutsu_tv.core.models import Anime
from custom_components.jutsu_tv.jutsu.catalog import (
    parse_anime_details,
    parse_anime_page,
    parse_catalog_cards,
    parse_episode_list,
    parse_filters,
)

FIX = REPO / "tests" / "unit" / "fixtures" / "jutsu"
OUT = Path(__file__).resolve().parent / "fake_data.js"
ANILIST = "https://graphql.anilist.co"
SEARCH_AS = {  # AniList's search picks a spin-off for these
    "nanaatsu-no-taizai": "The Seven Deadly Sins",
    "code-geass": "Code Geass: Lelouch of the Rebellion",
}
PROXY = "https://example.invalid"  # a stand-in host for the pushed poster and banner URLs


def page(name: str) -> str:
    return (FIX / name).read_bytes().decode("cp1251", errors="replace")


def anilist(titles: dict[str, str]) -> dict[str, dict]:
    """{slug: Media} for up to ~30 titles in a few aliased GraphQL requests."""
    out: dict[str, dict] = {}
    items = list(titles.items())
    fields = (
        "id coverImage{extraLarge} bannerImage averageScore genres seasonYear episodes status "
        "description(asHtml:false) title{romaji english}"
    )
    for i in range(0, len(items), 10):
        chunk = items[i : i + 10]
        parts = [
            f"a{n}: Media(search: {json.dumps(title)}, type: ANIME, sort: SEARCH_MATCH) {{ {fields} }}"
            for n, (_slug, title) in enumerate(chunk)
        ]
        try:
            resp = httpx.post(ANILIST, json={"query": "{" + " ".join(parts) + "}"}, timeout=30)
            data = resp.json().get("data") or {}
        except (httpx.HTTPError, ValueError) as exc:
            print(f"AniList unavailable ({exc}); jut.su thumbnails only", file=sys.stderr)
            return out
        for n, (slug, _title) in enumerate(chunk):
            if data.get(f"a{n}"):
                out[slug] = data[f"a{n}"]
    return out


def clean(text: str | None, limit: int = 600) -> str:
    text = (text or "").replace("<br>", " ").replace("<i>", "").replace("</i>", "").replace("\n", " ")
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rsplit(" ", 1)[0] + "…"


def seasons_of(slug: str, body: str) -> list[dict]:
    """The compact ``seasons`` of ``sensor.jutsu_selected_anime`` (ids invented, stable)."""
    out, next_id = [], 1000
    for n, season in enumerate(parse_episode_list(body, slug)):
        first = season.episodes[0] if season.episodes else None
        label = (first.group if first else None) or f"{n + 1}"
        kind = getattr(season, "kind", "season")
        eps = []
        for ep in season.episodes:
            next_id += 1
            item: dict = {"id": next_id, "number": ep.number}
            if kind == "films":
                item["label"] = f"фильм {ep.number}"
            eps.append(item)
        out.append({"key": f"{'f' if kind == 'films' else 'a' if kind == 'arc' else 's'}{n}", "label": label,
                    "episodes": eps})  # fmt: skip
    return out


def main() -> None:
    body = page("catalog_page1.html")
    cards = parse_catalog_cards(body)
    filters = parse_filters(body).as_dict()
    media = anilist({c.slug: SEARCH_AS.get(c.slug) or c.title_en or c.title for c in cards})
    titles = []
    for c in cards:
        m = media.get(c.slug) or {}
        score = m.get("averageScore")
        titles.append(
            {
                "slug": c.slug,
                "title": c.title,
                "title_en": c.title_en,
                "title_orig": ((m.get("title") or {}).get("romaji")) or c.title_en,
                "poster": f"{PROXY}/poster/{c.slug}",
                "banner": f"{PROXY}/artwork/{c.slug}?kind=banner",
                "poster_https": (m.get("coverImage") or {}).get("extraLarge") or c.poster_url,
                "banner_https": m.get("bannerImage") or (m.get("coverImage") or {}).get("extraLarge"),
                "thumb": c.poster_url,
                "rating": round(score / 10, 1) if score else None,
                "genres": (m.get("genres") or [])[:4],
                "year": c.year,
                "episodes": c.episodes_count,
                "ongoing": c.ongoing,
                "description_en": clean(m.get("description")),
            }
        )
    details = {}
    for slug, name in (
        ("oneepiece", "anime_oneepiece.html"),
        ("shingekii-no-kyojin", "anime_shingekii-no-kyojin.html"),
    ):
        html = page(name)
        anime: Anime = parse_anime_page(html, slug)
        facts = details_fields(anime, parse_anime_details(html), None)
        seasons = seasons_of(slug, html)
        facts["episodes_count"] = sum(len(s["episodes"]) for s in seasons if not s["key"].startswith("f"))
        details[slug] = {**facts, "seasons": seasons}
    data = {"titles": titles, "filters": filters, "details": details}
    OUT.write_text(
        "// generated by panel/dev/make_fake_data.py from tests/fixtures + AniList; do not edit\n"
        "export default " + json.dumps(data, ensure_ascii=False, separators=(",", ":")) + ";\n",
        encoding="utf-8",
    )
    print(f"wrote {OUT.relative_to(REPO)}: {len(titles)} titles, {len(media)} with AniList artwork")


if __name__ == "__main__":
    main()
