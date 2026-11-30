-- Migration 8: the progress line the site's anime page draws inside the button of a started episode. It is a share of
-- the episode (0..100) with no position or duration behind it, so it lives apart from ``position_s``: a row mirrored
-- from the page has ``position_s = 0``, the site's ``updated_at`` stays unknown and a local position always wins.

ALTER TABLE progress ADD COLUMN site_pct INTEGER;

PRAGMA user_version = 8;
