-- Migration 5: the facts block of the jut.su anime page (core/models.AnimeDetails): the Russian description, the
-- genres / themes / years with their catalogue keys, the original title, the age rating, the site's own rating and
-- the ongoing flag. Written by Repo.upsert_anime whenever an anime page was read (play, sync, the details card);
-- the details card and «ℹ подробнее» read it. Catalogue / search / home rows carry no details and never touch it.

CREATE TABLE IF NOT EXISTS anime_details (
    slug            TEXT PRIMARY KEY,
    description     TEXT NOT NULL DEFAULT '',
    genres          TEXT NOT NULL DEFAULT '[]',   -- JSON [{"key": "action", "label": "боевик"}]
    themes          TEXT NOT NULL DEFAULT '[]',   -- JSON, same shape («Темы»: shonen, school, …)
    years           TEXT NOT NULL DEFAULT '[]',   -- JSON [2013, 2017]
    original_title  TEXT,
    age_rating      INTEGER,
    site_rating     REAL,
    site_votes      INTEGER,
    ongoing         INTEGER NOT NULL DEFAULT 0,
    fetched_at      TEXT NOT NULL
);

PRAGMA user_version = 5;
