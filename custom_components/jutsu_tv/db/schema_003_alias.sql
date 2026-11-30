-- Migration 3: learned title aliases (src/jutsu_tv/core/resolve.py). One row per normalised query the LLM resolved
-- to a catalogue entry, so the next identical query is answered from SQLite without asking the LLM again.

CREATE TABLE IF NOT EXISTS title_alias (
    query_norm  TEXT PRIMARY KEY,               -- matching.normalize(query)
    slug        TEXT NOT NULL,                  -- no FK: the anime row may be re-created; the resolver checks it exists
    source      TEXT NOT NULL DEFAULT 'llm',    -- llm | user
    created_at  TEXT NOT NULL
);

PRAGMA user_version = 3;
