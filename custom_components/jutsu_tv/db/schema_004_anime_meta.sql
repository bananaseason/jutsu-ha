-- Migration 4: AniList metadata per anime slug (src/jutsu_tv/artwork, core/recommend.py): the scores and genres the
-- tiles and Telegram lists show as «★ 8.7», the tags and synopsis the recommender filters on and quotes.
-- Written together with the artwork row (same TTL, [artwork] cache_days); a row exists only for slugs matched on AniList.
-- anilist_slug caches «which jut.su slug is this AniList entry», negative answers too (slug NULL = not on jut.su).

CREATE TABLE IF NOT EXISTS anime_meta (
    slug          TEXT PRIMARY KEY,
    anilist_id    INTEGER,
    average_score INTEGER,                      -- 0..100, NULL while unrated
    mean_score    INTEGER,
    popularity    INTEGER,
    genres        TEXT NOT NULL DEFAULT '[]',   -- JSON list of AniList genres
    tags          TEXT NOT NULL DEFAULT '[]',   -- JSON [{"name", "rank"}], best first
    episodes      INTEGER,
    season_year   INTEGER,
    status        TEXT,
    description   TEXT NOT NULL DEFAULT '',
    fetched_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS anilist_slug (
    anilist_id  INTEGER PRIMARY KEY,
    slug        TEXT,                           -- NULL = looked for it, jut.su does not have it
    checked_at  TEXT NOT NULL
);

PRAGMA user_version = 4;
