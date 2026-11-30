-- Migration 2: artwork cache (src/jutsu_tv/artwork). One row per anime slug, refreshed after [artwork] cache_days.

CREATE TABLE IF NOT EXISTS artwork (
    slug        TEXT PRIMARY KEY,
    cover_url   TEXT NOT NULL DEFAULT '',       -- portrait poster
    banner_url  TEXT,                           -- wide banner (NULL when the provider has none)
    source      TEXT NOT NULL DEFAULT 'jutsu',  -- anilist | kitsu | jutsu
    fetched_at  TEXT NOT NULL
);

PRAGMA user_version = 2;
