"""Where a tag came from: Source names in the change log and the source note."""

from __future__ import annotations

import csv
import sqlite3
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import mutagen
import mutagen.id3
import pytest
from click.testing import CliRunner

import crater.db
from crater.cli import main
from crater.db.connection import open_db
from crater.db.repo import BatchRepo, ChangeRepo, TrackRepo
from crater.tags.api import (
    apply_diff,
    generate_diff,
    read_diff_csv,
    revert_batch,
    write_diff_csv,
)
from crater.tags.io import read_tags, write_tags
from crater.tags.models import TAGGABLE_FIELDS, Removal, TrackDiff
from crater.tags.values import current_str
from tests.conftest import _write_silent_flac
from tests.tags.conftest import _write_silent_aiff, _write_silent_mp3, raw_values
from tests.tags.test_lookup import (
    StubClient,
    StubSource,
    StubStager,
    _release,
    _search_match,
)

_MIGRATIONS = Path(crater.db.__file__).parent / "migrations"
_OWN_TAGS = {"title": "Test Track", "artist": "Test Artist"}
_PNG = b"\x89PNG\r\n\x1a\n" + b"staged image" * 4
_RECORDING = {
    "id": "rec-abc",
    "title": "Test Track",
    "artist-credit": [{"name": "Test Artist"}],
    "releases": [
        _release("rel-one", "Test Album", "1999", label="Nimbus Records", catno="NR-1"),
    ],
}

_FORMATS = pytest.mark.parametrize(
    "make",
    [_write_silent_flac, _write_silent_mp3, _write_silent_aiff],
    ids=["flac", "mp3", "aiff"],
)


def _track(tmp_path: Path, make: Callable[..., Path]) -> Path:
    suffix = {
        _write_silent_flac: ".flac",
        _write_silent_mp3: ".mp3",
        _write_silent_aiff: ".aiff",
    }
    return make(tmp_path / f"track{suffix[make]}", tags=_OWN_TAGS)


def _diff(db: sqlite3.Connection, path: Path, tmp_path: Path) -> TrackDiff:
    """A diff with fields from MusicBrainz, genre from Deezer and staged art."""
    staged = tmp_path / "review" / "art" / "rel-one.png"
    staged.parent.mkdir(parents=True, exist_ok=True)
    staged.write_bytes(_PNG)
    [diff] = generate_diff(
        db,
        [path],
        client=StubClient(
            search_matches=[_search_match(duration_s=None)], recording=_RECORDING
        ),
        enrichers={"deezer": StubSource("deezer", {"genre": "House"})},
        art_stager=StubStager(staged),  # type: ignore[arg-type]
    )
    return diff


def _rows(out: Path) -> list[dict[str, str]]:
    with out.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _edit(out: Path, **after_cells: str) -> None:
    """Change cells of the "after" row, as the user does in a spreadsheet."""
    rows = _rows(out)
    next(r for r in rows if r["row_kind"] == "after").update(after_cells)
    with out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _drop(out: Path, kind: str) -> None:
    """Take every row of `kind` out of the CSV."""
    rows = [r for r in _rows(out) if r["row_kind"] != kind]
    with out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def _sources(db: sqlite3.Connection, batch_id: int) -> dict[str, str]:
    return {c["field"]: c["source"] for c in ChangeRepo(db).get_by_batch(batch_id)}


def _first_apply(
    db: sqlite3.Connection, path: Path, tmp_path: Path, **after_cells: str
) -> tuple[int, int]:
    """Apply the generated diff, `after_cells` edited in. Returns the track id
    and the batch id."""
    diff = _diff(db, path, tmp_path)
    out = tmp_path / "diff.csv"
    write_diff_csv([diff], out)
    _edit(out, **after_cells)
    result = apply_diff(db, out)
    assert result.errors == result.skipped_drift == []
    return diff.track_id, result.batch_id


def _next_apply(
    db: sqlite3.Connection,
    path: Path,
    track_id: int,
    tmp_path: Path,
    sources: dict[str, str],
    edits: dict[str, str] | None = None,
    **after: str,
) -> int:
    """Apply a diff over the file as it stands, `sources` naming who proposed
    `after`, `edits` typed into the CSV by hand. Returns the batch id."""
    tags = read_tags(path)
    before = {f: current_str(tags, f) for f in TAGGABLE_FIELDS}
    diff = TrackDiff(
        track_id=track_id,
        path=path.resolve(),
        decision="accept",
        confidence="high",
        before=before,
        after=before | after,
        sources=sources,
    )
    out = tmp_path / "next.csv"
    write_diff_csv([diff], out)
    _edit(out, **(edits or {}))
    result = apply_diff(db, out)
    assert result.errors == result.skipped_drift == []
    return result.batch_id


def _note_name(path: Path) -> str:
    return "crater_sources" if path.suffix == ".flac" else "TXXX:CRATER_SOURCES"


def _notes(db: sqlite3.Connection, path: Path, track_id: int) -> tuple[object, ...]:
    """The note as the file holds it, and as the database holds it."""
    row = TrackRepo(db).get_by_id(track_id)
    assert row is not None
    return raw_values(path, _note_name(path)), row["source_note"]


_FIRST_NOTE = (
    "musicbrainz: album, release_year, label, catalog_number, recording_mbid,"
    " release_mbid, earliest_mbid; deezer: genre; coverartarchive: album_art"
)

_MB_FIELDS = (
    "album",
    "release_year",
    "label",
    "catalog_number",
    "recording_mbid",
    "release_mbid",
    "earliest_mbid",
)


def _version_5_db(db_path: Path) -> None:
    """Build a schema-version-5 database with one track row."""
    conn = sqlite3.connect(db_path)
    conn.execute("""
        CREATE TABLE schema_version (
            version    INTEGER PRIMARY KEY,
            applied_at INTEGER NOT NULL DEFAULT (strftime('%s','now'))
        ) STRICT
    """)
    for version in (1, 2, 3, 4, 5):
        sql = next(_MIGRATIONS.glob(f"{version:03d}_*.sql")).read_text()
        conn.executescript(sql)
        conn.execute("INSERT INTO schema_version (version) VALUES (?)", (version,))
    conn.execute(
        "INSERT INTO track (path, size_bytes, mtime_ns, format, title, acquired_at)"
        " VALUES (?,?,?,?,?,?)",
        ("/music/old.flac", 10, 20, "flac", "Test Track", 1700000000),
    )
    conn.commit()
    conn.close()


def _columns(conn: sqlite3.Connection) -> dict[str, str]:
    return {r["name"]: r["type"] for r in conn.execute("PRAGMA table_info(track)")}


class TestMigration:
    def test_a_fresh_database_has_the_source_note_column(
        self, db: sqlite3.Connection
    ) -> None:
        assert _columns(db)["source_note"] == "TEXT"

    def test_a_version_5_database_gains_the_column_and_keeps_its_row(
        self, tmp_path: Path
    ) -> None:
        db_path = tmp_path / "crater.db"
        _version_5_db(db_path)

        conn = open_db(db_path)
        try:
            columns = _columns(conn)
            row = conn.execute("SELECT * FROM track").fetchone()
        finally:
            conn.close()

        assert columns["source_note"] == "TEXT"
        assert row["title"] == "Test Track"
        assert row["source_note"] is None


class TestProposedRow:
    @_FORMATS
    def test_each_proposed_cell_is_a_checksum_of_the_after_cell(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        diff = _diff(db, _track(tmp_path, make), tmp_path)
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)

        rows = _rows(out)
        assert [r["row_kind"] for r in rows] == [
            "before",
            "after",
            "source",
            "proposed",
        ]
        after, proposed = rows[1], rows[3]
        for column in (*TAGGABLE_FIELDS, "album_art"):
            if after[column]:
                assert proposed[column][0] == "c"
                assert len(proposed[column]) == 9
            else:
                assert proposed[column] == ""
        assert proposed["album"] != proposed["genre"]
        assert proposed["decision"] == proposed["removals"] == ""

    def test_a_track_with_no_field_changes_still_gets_a_proposed_row(
        self, tmp_path: Path
    ) -> None:
        diff = TrackDiff(
            track_id=1,
            path=tmp_path / "track.flac",
            decision="accept",
            confidence="high",
            before={"title": "Test Track"},
            after={"title": "Test Track"},
        )
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)

        assert [r["row_kind"] for r in _rows(out)] == ["before", "after", "proposed"]

    def test_reading_the_csv_brings_back_sources_and_checksums(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        diff = _diff(db, _track(tmp_path, _write_silent_flac), tmp_path)
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)
        proposed = _rows(out)[3]

        [loaded] = read_diff_csv(out)

        assert loaded.sources == diff.sources
        assert loaded.art is not None and loaded.art.source == "coverartarchive"
        assert loaded.proposed == {
            c: proposed[c] for c in (*TAGGABLE_FIELDS, "album_art") if proposed[c]
        }


class TestSourceOnChangeRows:
    @_FORMATS
    def test_each_row_names_the_source_that_supplied_it(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        diff = _diff(db, _track(tmp_path, make), tmp_path)
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)

        result = apply_diff(db, out)

        assert result.errors == result.skipped_drift == []
        sources = _sources(db, result.batch_id)
        assert {f: sources.pop(f) for f in _MB_FIELDS} == dict.fromkeys(
            _MB_FIELDS, "musicbrainz"
        )
        assert sources.pop("genre") == "deezer"
        assert sources.pop("album_art") == "coverartarchive"
        assert sources.pop("source_note") == "csv-apply"
        assert sources == {}
        batch = BatchRepo(db).get_by_id(result.batch_id)
        assert batch is not None and batch["source"] == "csv-apply"

    @_FORMATS
    def test_a_hand_edited_value_is_manual(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        _, batch_id = _first_apply(
            db, _track(tmp_path, make), tmp_path, album="Test Album II"
        )

        sources = _sources(db, batch_id)
        assert sources["album"] == "manual"
        assert sources["label"] == "musicbrainz"

    @_FORMATS
    def test_a_value_typed_into_a_field_the_diff_left_alone_is_manual(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        _, batch_id = _first_apply(db, _track(tmp_path, make), tmp_path, key="Fm - 4A")

        assert _sources(db, batch_id)["key"] == "manual"

    @_FORMATS
    def test_a_hand_changed_art_path_is_manual(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        mine = tmp_path / "mine.png"
        mine.write_bytes(_PNG)

        _, batch_id = _first_apply(
            db, _track(tmp_path, make), tmp_path, album_art=str(mine)
        )

        assert _sources(db, batch_id)["album_art"] == "manual"

    @_FORMATS
    def test_dry_run_counts_what_the_apply_does(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        diff = _diff(db, _track(tmp_path, make), tmp_path)
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)

        planned = apply_diff(db, out, dry_run=True).applied
        done = apply_diff(db, out).applied

        assert planned == done == len(_MB_FIELDS) + 3  # genre, art, note

    @_FORMATS
    def test_a_csv_without_proposed_rows_logs_csv_apply_and_writes_no_note(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make)
        diff = _diff(db, path, tmp_path)
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)
        rows = [r for r in _rows(out) if r["row_kind"] != "proposed"]
        with out.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=list(rows[0]))
            writer.writeheader()
            writer.writerows(rows)

        result = apply_diff(db, out)

        assert result.errors == result.skipped_drift == []
        assert set(_sources(db, result.batch_id).values()) == {"csv-apply"}
        assert _notes(db, path, diff.track_id) == (None, None)

    @_FORMATS
    def test_a_csv_without_its_source_row_logs_csv_apply_for_art_too(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make)
        diff = _diff(db, path, tmp_path)
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)
        _drop(out, "source")

        result = apply_diff(db, out)

        assert result.errors == result.skipped_drift == []
        sources = _sources(db, result.batch_id)
        assert "album_art" in sources
        assert set(sources.values()) == {"csv-apply"}
        assert _notes(db, path, diff.track_id) == (None, None)

    @_FORMATS
    def test_art_from_another_step_keeps_that_step_name(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make)
        diff = _diff(db, path, tmp_path)
        assert diff.art is not None
        diff = replace(diff, art=replace(diff.art, source="coverartarchive-digital"))
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)

        result = apply_diff(db, out)

        assert result.errors == result.skipped_drift == []
        assert _sources(db, result.batch_id)["album_art"] == "coverartarchive-digital"
        row = TrackRepo(db).get_by_id(diff.track_id)
        assert row is not None
        assert row["source_note"].endswith("; coverartarchive-digital: album_art")

    @_FORMATS
    def test_a_date_part_the_diff_empties_names_its_source(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make)
        write_tags(
            path,
            replace(
                read_tags(path), release_year=1999, release_month=6, release_day=15
            ),
        )

        _, batch_id = _first_apply(db, path, tmp_path)

        sources = _sources(db, batch_id)
        assert sources["release_month"] == sources["release_day"] == "musicbrainz"


class TestSourceNote:
    @_FORMATS
    def test_the_note_lists_each_source_with_its_fields(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make)

        track_id, _ = _first_apply(db, path, tmp_path)

        assert _notes(db, path, track_id) == ([_FIRST_NOTE], _FIRST_NOTE)

    @_FORMATS
    def test_a_later_apply_keeps_the_earlier_entries(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make)
        track_id, _ = _first_apply(db, path, tmp_path)

        _next_apply(db, path, track_id, tmp_path, {"bpm": "deezer"}, bpm="124")

        note = _FIRST_NOTE.replace("deezer: genre", "deezer: genre, bpm")
        assert _notes(db, path, track_id) == ([note], note)

    @_FORMATS
    def test_a_field_re_applied_by_hand_moves_to_manual(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make)
        track_id, _ = _first_apply(db, path, tmp_path)

        _next_apply(
            db,
            path,
            track_id,
            tmp_path,
            {"album": "musicbrainz"},
            edits={"album": "Test Album III"},
            album="Test Album II",
        )

        note = "manual: album; " + _FIRST_NOTE.replace("album, ", "", 1)
        assert _notes(db, path, track_id) == ([note], note)

    @_FORMATS
    def test_a_field_changed_outside_crater_is_dropped(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make)
        track_id, _ = _first_apply(db, path, tmp_path)
        write_tags(path, replace(read_tags(path), genre="Techno"))

        _next_apply(db, path, track_id, tmp_path, {"bpm": "deezer"}, bpm="124")

        note = _FIRST_NOTE.replace("deezer: genre", "deezer: bpm")
        assert _notes(db, path, track_id) == ([note], note)

    @_FORMATS
    def test_an_older_csv_takes_its_fields_out_of_the_note(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make)
        track_id, _ = _first_apply(db, path, tmp_path)
        tags = read_tags(path)
        before = {f: current_str(tags, f) for f in TAGGABLE_FIELDS}
        diff = TrackDiff(
            track_id=track_id,
            path=path.resolve(),
            decision="accept",
            confidence="high",
            before=before,
            after=before | {"album": "Test Album II"},
            sources={"album": "musicbrainz"},
        )
        out = tmp_path / "next.csv"
        write_diff_csv([diff], out)
        _drop(out, "proposed")

        result = apply_diff(db, out)

        assert result.errors == result.skipped_drift == []
        assert _sources(db, result.batch_id)["album"] == "csv-apply"
        note = _FIRST_NOTE.replace("album, ", "", 1)
        assert _notes(db, path, track_id) == ([note], note)

    @_FORMATS
    def test_a_removals_only_apply_leaves_the_note_alone(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make)
        track_id, _ = _first_apply(db, path, tmp_path)
        write_tags(path, replace(read_tags(path), genre="Techno"))
        audio = mutagen.File(path)
        if path.suffix == ".flac":
            audio.tags["comment"] = ["www.example.com"]
            name = "comment"
        else:
            audio.tags.add(
                mutagen.id3.COMM(
                    encoding=3, lang="eng", desc="", text="www.example.com"
                )
            )
            name = "COMM::eng"
        audio.save()
        tags = read_tags(path)
        before = {f: current_str(tags, f) for f in TAGGABLE_FIELDS}
        diff = TrackDiff(
            track_id=track_id,
            path=path.resolve(),
            decision="accept",
            confidence="high",
            before=before,
            after=before,
            removals=[Removal(name, "www.example.com")],
        )
        out = tmp_path / "next.csv"
        write_diff_csv([diff], out)

        result = apply_diff(db, out)

        assert result.errors == result.skipped_drift == []
        assert raw_values(path, name) is None
        assert "source_note" not in _sources(db, result.batch_id)
        assert _notes(db, path, track_id) == ([_FIRST_NOTE], _FIRST_NOTE)

    @_FORMATS
    def test_revert_takes_the_note_back_off(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make)
        track_id, batch_id = _first_apply(db, path, tmp_path)

        result = revert_batch(db, batch_id)

        assert result.errors == result.skipped_drift == []
        assert _notes(db, path, track_id) == (None, None)
        assert _sources(db, result.batch_id)["source_note"] == "revert"

    @_FORMATS
    def test_revert_restores_the_earlier_note(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make)
        track_id, _ = _first_apply(db, path, tmp_path)
        batch_id = _next_apply(
            db, path, track_id, tmp_path, {"bpm": "deezer"}, bpm="124"
        )

        result = revert_batch(db, batch_id)

        assert result.errors == result.skipped_drift == []
        assert _notes(db, path, track_id) == ([_FIRST_NOTE], _FIRST_NOTE)
        assert _sources(db, result.batch_id)["source_note"] == "revert"


def test_history_shows_the_source_of_each_change(
    db: sqlite3.Connection, tmp_library: Path, tmp_path: Path
) -> None:
    track_id, _ = _first_apply(db, _track(tmp_path, _write_silent_flac), tmp_path)

    result = CliRunner().invoke(
        main,
        ["tags", "history", str(track_id)],
        env={
            "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
            "CRATER_LIBRARY_ROOT": str(tmp_library),
        },
    )

    assert result.exit_code == 0
    lines = result.stdout.splitlines()
    assert lines[0].split() == ["when", "field", "change", "source", "batch"]
    by_field = {line.split()[2]: line.split()[-2] for line in lines[1:]}
    assert by_field["album"] == "musicbrainz"
    assert by_field["genre"] == "deezer"
    assert by_field["album_art"] == "coverartarchive"
    assert by_field["source_note"] == "csv-apply"
