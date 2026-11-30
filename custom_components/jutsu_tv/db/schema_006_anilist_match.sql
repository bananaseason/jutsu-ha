-- Migration 6: which AniList entry an anime was matched to (src/jutsu_tv/artwork/anilist.py). One row per slug.
-- A row with anilist_id is a positive decision: it is kept forever (an LLM pick costs a call), later refreshes ask
-- AniList for that id instead of searching again, and POST /artwork/rematch deletes it. A row without anilist_id only
-- records when a search came up empty (tried_at), so the backfill does not retry a title every night: a NONE is never
-- remembered as an answer.

CREATE TABLE IF NOT EXISTS anilist_match (
    slug        TEXT PRIMARY KEY,
    anilist_id  INTEGER,                        -- NULL = only an attempt was recorded
    strategy    TEXT,                           -- original | fuzzy | slug | synonym | llm
    score       REAL,
    matched_at  TEXT,
    tried_at    TEXT NOT NULL
);

PRAGMA user_version = 6;
