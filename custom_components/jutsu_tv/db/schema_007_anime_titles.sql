-- Migration 7: alternative titles of an anime, kept apart from the catalogue row (src/jutsu_tv/core/matching.py finds an
-- anime by them): the titles AniList knows (romaji / English / native and the ``synonyms``, which often hold the
-- Russian fan names) and the original title of the anime page's facts block. ``anime.aliases`` is no place for them:
-- every catalogue / search upsert overwrites that column. Repo.list_anime() hands them to the matcher as ``Anime.aliases``.

CREATE TABLE IF NOT EXISTS anime_title (
    slug    TEXT NOT NULL,                      -- no FK: the anime row may be re-created
    source  TEXT NOT NULL,                      -- anilist | jutsu; one source's titles are replaced as a whole
    norm    TEXT NOT NULL,                      -- matching.normalize(title); one row per (slug, source, norm)
    title   TEXT NOT NULL,                      -- as the source spells it
    pos     INTEGER NOT NULL DEFAULT 0,         -- the writer's order (the most useful titles first)
    PRIMARY KEY (slug, source, norm)
);

-- What was fetched for a slug from a source, even when it turned out to be nothing: the backfill asks AniList for the
-- slugs whose matched entry (anilist_match.anilist_id) differs from ``ref`` here, so it never repeats itself.
CREATE TABLE IF NOT EXISTS anime_title_sync (
    slug       TEXT NOT NULL,
    source     TEXT NOT NULL,
    ref        INTEGER,                         -- anilist: the AniList id the titles came from; jutsu: NULL
    synced_at  TEXT NOT NULL,
    PRIMARY KEY (slug, source)
);

PRAGMA user_version = 7;
