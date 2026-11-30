-- jutsu-tv state. Applied by db/repo.py; versioned by PRAGMA user_version.
-- Migration 1: initial schema. Later migrations live in schema_NNN_<name>.sql (see db/repo.py MIGRATIONS).

CREATE TABLE IF NOT EXISTS anime (
    slug        TEXT PRIMARY KEY,
    title_ru    TEXT NOT NULL,
    title_en    TEXT NOT NULL DEFAULT '',
    poster_url  TEXT NOT NULL DEFAULT '',
    kind        TEXT NOT NULL DEFAULT 'tv',
    aliases     TEXT NOT NULL DEFAULT '[]',      -- JSON list
    episode_count INTEGER,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS episode (
    id          INTEGER PRIMARY KEY,             -- local id (the anime page lists episodes without pview_id)
    anime_slug  TEXT NOT NULL REFERENCES anime(slug) ON DELETE CASCADE,
    season      INTEGER,
    number      INTEGER NOT NULL,
    kind        TEXT NOT NULL DEFAULT 'episode', -- episode | film
    title       TEXT NOT NULL DEFAULT '',
    path        TEXT NOT NULL UNIQUE,            -- "oneepiece/episode-1.html": the stable site-side identity
    pview_id    INTEGER,                         -- the site's player id, known once the episode page was fetched
    category    INTEGER,                         -- pview_category
    duration_s  INTEGER,
    published_at TEXT
);
CREATE INDEX IF NOT EXISTS episode_anime ON episode(anime_slug, season, number);

CREATE TABLE IF NOT EXISTS source (
    episode_id  INTEGER NOT NULL REFERENCES episode(id) ON DELETE CASCADE,
    quality     INTEGER NOT NULL,
    url         TEXT NOT NULL,
    fetched_at  TEXT NOT NULL,
    expires_at  TEXT,
    PRIMARY KEY (episode_id, quality)
);

CREATE TABLE IF NOT EXISTS progress (
    episode_id  INTEGER PRIMARY KEY REFERENCES episode(id) ON DELETE CASCADE,
    position_s  INTEGER NOT NULL DEFAULT 0,
    duration_s  INTEGER,
    watched     INTEGER NOT NULL DEFAULT 0,
    updated_at  TEXT NOT NULL,
    synced_at   TEXT
);

CREATE TABLE IF NOT EXISTS follow (
    anime_slug  TEXT PRIMARY KEY REFERENCES anime(slug) ON DELETE CASCADE,
    since       TEXT NOT NULL,
    last_seen_episode_id INTEGER,
    notify      INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS notification (
    episode_id  INTEGER PRIMARY KEY,
    sent_at     TEXT,                            -- NULL while queued during quiet hours (digest pending)
    kind        TEXT NOT NULL DEFAULT 'instant'  -- instant | queued | digest
);

CREATE TABLE IF NOT EXISTS pending_list (
    chat_id     TEXT PRIMARY KEY,
    kind        TEXT NOT NULL,
    items_json  TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS setting (
    key         TEXT PRIMARY KEY,
    value       TEXT NOT NULL                    -- JSON encoded
);

CREATE TABLE IF NOT EXISTS session (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    episode_id  INTEGER NOT NULL,
    target      TEXT NOT NULL,
    player      TEXT NOT NULL,
    started_at  TEXT NOT NULL,
    state       TEXT NOT NULL,
    last_position_s INTEGER NOT NULL DEFAULT 0,
    duration_s  INTEGER,
    updated_at  TEXT NOT NULL
);

PRAGMA user_version = 1;
