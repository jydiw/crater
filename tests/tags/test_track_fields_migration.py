"""Migration 004: remixer, Catalog number, album artist and disc number columns."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import crater.db
from crater.db.connection import open_db

_MIGRATIONS = Path(crater.db.__file__).parent / "migrations"


def _version_3_db(db_path: Path) -> None:
    """Build a schema-version-3 database with one track row."""
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE schema_version (
            version    INTEGER PRIMARY KEY,
            applied_at INTEGER NOT NULL DEFAULT (strftime('%s','now'))
        ) STRICT
    """)
    for version in (1, 2, 3):
        sql = next(_MIGRATIONS.glob(f"{version:03d}_*.sql")).read_text()
        conn.executescript(sql)
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
    conn.execute(
        "INSERT INTO track (path, size_bytes, mtime_ns, format, title, acquired_at)"
        " VALUES (?,?,?,?,?,?)",
        ("/music/old.flac", 10, 20, "flac", "Old Title", 1700000000),
    )
    conn.commit()
    conn.close()


class TestTrackFieldsMigration:
    def test_a_version_3_database_gains_the_four_columns_and_keeps_its_row(
        self, tmp_path: Path
    ) -> None:
        db_path = tmp_path / "crater.db"
        _version_3_db(db_path)

        conn = open_db(db_path)
        try:
            columns = {
                r["name"]: r["type"] for r in conn.execute("PRAGMA table_info(track)")
            }
            row = conn.execute("SELECT * FROM track").fetchone()
        finally:
            conn.close()

        assert columns["remixer"] == "TEXT"
        assert columns["catalog_number"] == "TEXT"
        assert columns["album_artist"] == "TEXT"
        assert columns["disc_no"] == "INTEGER"
        assert row["path"] == "/music/old.flac"
        assert row["title"] == "Old Title"
        assert row["remixer"] is None
        assert row["disc_no"] is None
