CREATE TABLE pin (
    track_id     INTEGER PRIMARY KEY REFERENCES track(id) ON DELETE CASCADE,
    release_mbid TEXT    NOT NULL,
    grouped      INTEGER NOT NULL DEFAULT 0,
    pinned_at    INTEGER NOT NULL
) STRICT;
