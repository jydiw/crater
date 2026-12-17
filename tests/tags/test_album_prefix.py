"""Album prefix: the album tag in the file carries the Catalog number."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import mutagen
import mutagen.id3
import pytest
from click.testing import CliRunner

from crater.cli import main
from crater.db.repo import ChangeRepo, SourceCacheRepo, TrackRepo
from crater.tags.api import apply_diff, generate_diff, revert_batch, write_diff_csv
from crater.tags.io import (
    album_landing,
    bare_album,
    join_album,
    read_tags,
    split_album,
    write_tags,
)
from crater.tags.lookup import LookupConfig
from crater.tags.merge import DEFAULT_FIELD_SOURCES
from crater.tags.models import TAGGABLE_FIELDS, ApplyResult, TrackDiff, TrackTags
from crater.tags.values import current_str
from tests.conftest import _write_silent_flac
from tests.tags.conftest import (
    _write_silent_aiff,
    _write_silent_mp3,
    raw_values,
    set_raw_values,
)
from tests.tags.test_lookup import StubClient, _release, _search_match

_DEFAULT = "{catno} {album}"
_BRACKETS = "[{catno}] {album}"
_ALBUM_FIRST = "{album} ({catno})"
_OWN_TAGS = {"title": "Test Track", "artist": "Test Artist"}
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
_SUFFIX = {
    _write_silent_flac: ".flac",
    _write_silent_mp3: ".mp3",
    _write_silent_aiff: ".aiff",
}


def _album_name(path: Path) -> str:
    return "album" if path.suffix == ".flac" else "TALB"


def _note_name(path: Path) -> str:
    return "crater_sources" if path.suffix == ".flac" else "TXXX:CRATER_SOURCES"


def _catno_name(path: Path) -> str:
    return "catalognumber" if path.suffix == ".flac" else "TXXX:CATALOGNUMBER"


def _set_album(path: Path, text: str) -> None:
    """Store `text` as the album tag, as another tool would."""
    audio = mutagen.File(path)
    if path.suffix == ".flac":
        audio.tags["album"] = [text]
    else:
        audio.tags.add(mutagen.id3.TALB(encoding=3, text=[text]))
    audio.save()


def _track(
    tmp_path: Path,
    make: Callable[..., Path],
    album: str | None = None,
    catno: str | None = None,
) -> Path:
    """A file whose album and Catalog number tags hold exactly these texts."""
    tags = _OWN_TAGS | ({"album": album} if album is not None else {})
    path = make(tmp_path / f"track{_SUFFIX[make]}", tags=tags)
    if catno is not None:
        set_raw_values(path, _catno_name(path), [catno])
    return path


def _register(db: sqlite3.Connection, path: Path) -> int:
    generate_diff(db, [path])
    row = TrackRepo(db).get_by_path(path.resolve())
    assert row is not None
    return int(row["id"])


def _register_as(db: sqlite3.Connection, path: Path, album_prefix: str | None) -> int:
    generate_diff(db, [path], lookup_cfg=LookupConfig(album_prefix=album_prefix))
    row = TrackRepo(db).get_by_path(path.resolve())
    assert row is not None
    return int(row["id"])


def _apply(
    db: sqlite3.Connection,
    path: Path,
    track_id: int,
    tmp_path: Path,
    album_prefix: str | None = _DEFAULT,
    *,
    dry_run: bool = False,
    **after: str | None,
) -> ApplyResult:
    """Apply a diff over the file as it stands, `after` changed."""
    tags = read_tags(path, album_prefix)
    before = {f: current_str(tags, f) for f in TAGGABLE_FIELDS}
    diff = TrackDiff(
        track_id=track_id,
        path=path.resolve(),
        decision="accept",
        confidence="high",
        before=before,
        after=before | after,
    )
    out = tmp_path / "apply.csv"
    write_diff_csv([diff], out)
    result = apply_diff(db, out, dry_run=dry_run, album_prefix=album_prefix)
    assert result.errors == result.skipped_drift == []
    return result


def _changes(db: sqlite3.Connection, batch_id: int) -> list[tuple[object, ...]]:
    return [
        (c["field"], c["old_value"], c["new_value"], c["source"])
        for c in ChangeRepo(db).get_by_batch(batch_id)
    ]


def _stored_album(db: sqlite3.Connection, track_id: int) -> str | None:
    row = TrackRepo(db).get_by_id(track_id)
    assert row is not None
    return row["album"]


def _client() -> StubClient:
    return StubClient(
        search_matches=[_search_match(duration_s=None)], recording=_RECORDING
    )


def _lookup(
    db: sqlite3.Connection,
    path: Path,
    album_prefix: str | None = _DEFAULT,
    client: StubClient | None = None,
) -> list[TrackDiff]:
    return generate_diff(
        db,
        [path],
        client=client or _client(),
        lookup_cfg=LookupConfig(album_prefix=album_prefix),
    )


def _apply_csv(
    db: sqlite3.Connection,
    diffs: list[TrackDiff],
    tmp_path: Path,
    album_prefix: str | None = _DEFAULT,
) -> ApplyResult:
    out = tmp_path / "diff.csv"
    write_diff_csv(diffs, out)
    result = apply_diff(db, out, album_prefix=album_prefix)
    assert result.errors == result.skipped_drift == []
    return result


class TestJoinAndSplit:
    @pytest.mark.parametrize(
        ("fmt", "catno", "album", "text"),
        [
            (_DEFAULT, "NR-1", "Test Album", "NR-1 Test Album"),
            (_DEFAULT, None, "Test Album", "Test Album"),
            (None, "NR-1", "Test Album", "Test Album"),
            (_BRACKETS, "NR-1", "Test Album", "[NR-1] Test Album"),
            (_ALBUM_FIRST, "NR-1", "Test Album", "Test Album (NR-1)"),
            (_DEFAULT, "NR-1", None, None),
        ],
        ids=["default", "no-catno", "off", "brackets", "album-first", "no-album"],
    )
    def test_join(
        self, fmt: str | None, catno: str | None, album: str | None, text: str | None
    ) -> None:
        assert join_album(fmt, catno, album) == text

    @pytest.mark.parametrize(
        ("fmt", "catno", "text", "album"),
        [
            (_DEFAULT, "NR-1", "NR-1 Test Album", "Test Album"),
            (_DEFAULT, None, "NR-1 Test Album", "NR-1 Test Album"),
            (None, "NR-1", "NR-1 Test Album", "NR-1 Test Album"),
            (_BRACKETS, "NR-1", "[NR-1] Test Album", "Test Album"),
            (_BRACKETS, "NR-1", "NR-1 Test Album", "NR-1 Test Album"),
            (_ALBUM_FIRST, "NR-1", "Test Album (NR-1)", "Test Album"),
            (_ALBUM_FIRST, "NR-1", "Test Album (XX)", "Test Album (XX)"),
            (_DEFAULT, "NR-1", "NR-1 ", "NR-1 "),
            (_DEFAULT, "NR-1", "NR-1", "NR-1"),
            (_DEFAULT, "NR-1", "Test Album", "Test Album"),
            (_DEFAULT, "NR-2", "NR-1 Test Album", "NR-1 Test Album"),
            (_DEFAULT, "NR-1", None, None),
        ],
        ids=[
            "default",
            "no-catno",
            "off",
            "brackets",
            "other-shape",
            "album-first",
            "album-first-wrong-tail",
            "only-prefix",
            "only-catno",
            "bare",
            "other-catno",
            "no-text",
        ],
    )
    def test_split(
        self, fmt: str | None, catno: str | None, text: str | None, album: str | None
    ) -> None:
        assert split_album(fmt, catno, text) == album

    @pytest.mark.parametrize("fmt", [_DEFAULT, _BRACKETS, _ALBUM_FIRST, None])
    def test_round_trip(self, fmt: str | None) -> None:
        text = join_album(fmt, "NR-1", "Test Album")
        assert split_album(fmt, "NR-1", text) == "Test Album"


class TestBareAlbum:
    @pytest.mark.parametrize(
        ("read", "text", "catno", "stored", "album"),
        [
            (None, "[NR-1] Test Album", "NR-1", "Test Album", "Test Album"),
            (None, "Test Album (NR-1)", "NR-1", "Test Album", "Test Album"),
            (None, "NR-1 Test Album", "NR-1", "Test Album", "Test Album"),
            (None, "NR-1 Test Album (Deluxe)", "NR-1", "Test Album", None),
            (None, "NR-1 EP Extra", "NR-1", "EP", None),
            (None, "Some EP NR-1 Edition", "NR-1", "EP", None),
            (
                "Test Album (Deluxe)",
                "NR-1 Test Album (Deluxe)",
                "NR-1",
                "Test Album",
                None,
            ),
            (None, "[NR-1] Test Album", "NR-1", None, None),
            (None, "[NR-1] Test Album", None, "Test Album", None),
            (None, "[NR-1] Test Album", "NR-1", "Other Album", None),
            (None, "[NR-1] Test Album", "NR-2", "Test Album", None),
            (None, "[EP-1] EP", "EP-1", "EP", "EP"),
        ],
        ids=[
            "brackets",
            "album-first",
            "other-format",
            "deluxe",
            "extra",
            "edition",
            "split",
            "no-stored",
            "no-catno",
            "stored-not-in-text",
            "catno-not-in-text",
            "catno-holds-album",
        ],
    )
    def test_bare_album(
        self,
        read: str | None,
        text: str,
        catno: str | None,
        stored: str | None,
        album: str | None,
    ) -> None:
        """`read` None: the reader could not split `text`; `album` None: the
        album as read."""
        tags = TrackTags(album=read or text, catalog_number=catno, album_tag=text)
        assert bare_album(tags, stored) == (album or tags.album)


class TestAlbumLanding:
    _UNSPLIT = TrackTags(
        album="[NR-1] Test Album",
        catalog_number="NR-1",
        album_tag="[NR-1] Test Album",
    )
    _BARE = TrackTags(album="Test Album", catalog_number="NR-1", album_tag="Test Album")

    @pytest.mark.parametrize(
        ("fmt", "tags", "catno", "album", "text"),
        [
            (_DEFAULT, _UNSPLIT, "NR-1", "[NR-1] Test Album", "[NR-1] Test Album"),
            (_DEFAULT, _UNSPLIT, "NR-1", "Other Album", "NR-1 Other Album"),
            (
                _DEFAULT,
                _UNSPLIT,
                "NR-2",
                "[NR-1] Test Album",
                "NR-2 [NR-1] Test Album",
            ),
            (_DEFAULT, _BARE, "NR-1", "Test Album", "NR-1 Test Album"),
            (None, _UNSPLIT, "NR-1", "Other Album", "Other Album"),
        ],
        ids=["unchanged", "album-changed", "catno-changed", "bare", "off"],
    )
    def test_album_landing(
        self,
        fmt: str | None,
        tags: TrackTags,
        catno: str | None,
        album: str | None,
        text: str,
    ) -> None:
        assert album_landing(fmt, tags, catno, album) == text


class TestRead:
    @_FORMATS
    def test_a_prefixed_album_reads_bare(
        self, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="NR-1 Test Album", catno="NR-1")

        tags = read_tags(path)

        assert (tags.album, tags.catalog_number) == ("Test Album", "NR-1")
        assert tags.album_tag == "NR-1 Test Album"

    @_FORMATS
    def test_without_a_catalog_number_tag_the_full_text_is_the_album(
        self, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="NR-1 Test Album")

        tags = read_tags(path)

        assert (tags.album, tags.catalog_number) == ("NR-1 Test Album", None)

    @_FORMATS
    def test_the_configured_format_is_honoured(
        self, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="[NR-1] Test Album", catno="NR-1")

        assert read_tags(path, _BRACKETS).album == "Test Album"
        assert read_tags(path).album == "[NR-1] Test Album"
        assert read_tags(path, None).album == "[NR-1] Test Album"

    @_FORMATS
    def test_album_tag_takes_no_part_in_equality(
        self, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="[NR-1] Test Album", catno="NR-1")

        assert read_tags(path, _BRACKETS) == replace(
            read_tags(path, _BRACKETS), album_tag="Test Album"
        )


class TestWrite:
    @_FORMATS
    def test_the_album_tag_carries_the_catalog_number(
        self, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make)

        write_tags(
            path, replace(read_tags(path), album="Test Album", catalog_number="NR-1")
        )

        assert raw_values(path, _album_name(path)) == ["NR-1 Test Album"]
        assert raw_values(path, _catno_name(path)) == ["NR-1"]

    @_FORMATS
    def test_without_a_catalog_number_the_album_is_written_bare(
        self, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make)

        write_tags(path, replace(read_tags(path), album="Test Album"))

        assert raw_values(path, _album_name(path)) == ["Test Album"]

    @_FORMATS
    def test_the_configured_format_shapes_the_album_tag(
        self, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make)
        tags = replace(read_tags(path), album="Test Album", catalog_number="NR-1")

        write_tags(path, tags, _BRACKETS)

        assert raw_values(path, _album_name(path)) == ["[NR-1] Test Album"]

    @_FORMATS
    def test_with_the_prefix_off_the_album_is_written_bare(
        self, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make)
        tags = replace(read_tags(path), album="Test Album", catalog_number="NR-1")

        write_tags(path, tags, None)

        assert raw_values(path, _album_name(path)) == ["Test Album"]

    @_FORMATS
    def test_an_unchanged_album_leaves_an_out_of_shape_album_tag_alone(
        self, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="Test Album", catno="NR-1")

        write_tags(path, replace(read_tags(path), genre="House"))

        assert raw_values(path, _album_name(path)) == ["Test Album"]

    @_FORMATS
    def test_a_catalog_number_change_alone_rewrites_the_prefix(
        self, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="NR-1 Test Album", catno="NR-1")

        write_tags(path, replace(read_tags(path), catalog_number="NR-2"))

        assert raw_values(path, _album_name(path)) == ["NR-2 Test Album"]

    @_FORMATS
    def test_an_explicit_album_tag_is_written_verbatim(
        self, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="Test Album", catno="NR-1")

        write_tags(path, replace(read_tags(path), album_tag="NR-1 - Test Album"))

        assert raw_values(path, _album_name(path)) == ["NR-1 - Test Album"]


class TestApply:
    @_FORMATS
    def test_a_bare_album_with_a_catalog_number_gets_its_prefix(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make, album="Test Album", catno="NR-1")
        track_id = _register(db, path)

        result = _apply(db, path, track_id, tmp_path)

        assert result.applied == 1
        assert raw_values(path, _album_name(path)) == ["NR-1 Test Album"]
        assert _changes(db, result.batch_id) == [
            ("album_tag", "Test Album", "NR-1 Test Album", "csv-apply")
        ]
        row = TrackRepo(db).get_by_id(track_id)
        assert row is not None
        assert (row["album"], row["catalog_number"]) == ("Test Album", "NR-1")
        assert row["tags_reviewed_at"] is None
        assert row["source_note"] is None
        assert raw_values(path, _note_name(path)) is None

    @_FORMATS
    def test_a_file_in_shape_gets_no_album_tag_row(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make, album="NR-1 Test Album", catno="NR-1")
        track_id = _register(db, path)

        result = _apply(db, path, track_id, tmp_path, album="Test Album II")

        assert raw_values(path, _album_name(path)) == ["NR-1 Test Album II"]
        assert _changes(db, result.batch_id) == [
            ("album", "Test Album", "Test Album II", "csv-apply")
        ]
        row = TrackRepo(db).get_by_id(track_id)
        assert row is not None
        assert row["tags_reviewed_at"] is not None

    @_FORMATS
    def test_an_album_change_on_a_bare_file_logs_both_rows(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make, album="Test Album", catno="NR-1")
        track_id = _register(db, path)

        planned = _apply(
            db, path, track_id, tmp_path, dry_run=True, album="Test Album II"
        ).applied
        result = _apply(db, path, track_id, tmp_path, album="Test Album II")

        assert planned == result.applied == 2
        assert raw_values(path, _album_name(path)) == ["NR-1 Test Album II"]
        assert _changes(db, result.batch_id) == [
            ("album", "Test Album", "Test Album II", "csv-apply"),
            ("album_tag", "Test Album", "NR-1 Test Album II", "csv-apply"),
        ]
        row = TrackRepo(db).get_by_id(track_id)
        assert row is not None
        assert row["album"] == "Test Album II"

    @_FORMATS
    def test_dry_run_counts_the_album_tag_row(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make, album="Test Album", catno="NR-1")
        track_id = _register(db, path)

        planned = _apply(db, path, track_id, tmp_path, dry_run=True).applied

        assert planned == 1
        assert raw_values(path, _album_name(path)) == ["Test Album"]

    @_FORMATS
    def test_an_out_of_shape_file_already_holding_the_landing_text_is_untouched(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make, album="NR-1 Test Album", catno="OLD-9")
        track_id = _register(db, path)

        result = _apply(
            db, path, track_id, tmp_path, album="Test Album", catalog_number="NR-1"
        )

        # The album_tag row keeps the text for revert, which would otherwise
        # reshape it with the old Catalog number.
        assert sorted(c[0] for c in _changes(db, result.batch_id)) == [
            "album",
            "album_tag",
            "catalog_number",
        ]
        assert raw_values(path, _album_name(path)) == ["NR-1 Test Album"]
        assert raw_values(path, _catno_name(path)) == ["NR-1"]

    @_FORMATS
    def test_an_album_change_under_the_bracket_format(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make, album="[NR-1] Test Album", catno="NR-1")
        track_id = _register_as(db, path, _BRACKETS)

        result = _apply(db, path, track_id, tmp_path, _BRACKETS, album="Other Album")

        assert result.applied == 1
        assert raw_values(path, _album_name(path)) == ["[NR-1] Other Album"]

    @_FORMATS
    def test_first_registration_under_the_bracket_format_stores_the_bare_album(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make, album="[NR-1] Test Album", catno="NR-1")

        track_id = _register_as(db, path, _BRACKETS)

        assert _stored_album(db, track_id) == "Test Album"


class TestRevert:
    @_FORMATS
    def test_revert_under_the_bracket_format_it_was_applied_with(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make, album="[NR-1] Test Album", catno="NR-1")
        track_id = _register_as(db, path, _BRACKETS)
        applied = _apply(db, path, track_id, tmp_path, _BRACKETS, album="Other Album")

        result = revert_batch(db, applied.batch_id, album_prefix=_BRACKETS)

        assert result.errors == result.skipped_drift == []
        assert result.reverted == 1
        assert raw_values(path, _album_name(path)) == ["[NR-1] Test Album"]
        assert _stored_album(db, track_id) == "Test Album"

    @_FORMATS
    def test_cli_revert_under_the_bracket_format_it_was_applied_with(
        self,
        db: sqlite3.Connection,
        tmp_library: Path,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make, album="[NR-1] Test Album", catno="NR-1")
        track_id = _register_as(db, path, _BRACKETS)
        applied = _apply(db, path, track_id, tmp_path, _BRACKETS, album="Other Album")
        config = tmp_path / "xdg" / "crater" / "config.toml"
        config.parent.mkdir(parents=True)
        config.write_text('[tags]\nalbum_prefix_format = "[{catno}] {album}"\n')
        env = {
            "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
            "CRATER_LIBRARY_ROOT": str(tmp_library),
        }

        result = CliRunner().invoke(
            main, ["tags", "revert", str(applied.batch_id)], env=env
        )

        assert result.exit_code == 0, result.output
        assert raw_values(path, _album_name(path)) == ["[NR-1] Test Album"]
        assert _stored_album(db, track_id) == "Test Album"

    @_FORMATS
    def test_revert_restores_the_bare_album_tag_exactly(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make, album="Test Album", catno="NR-1")
        track_id = _register(db, path)
        applied = _apply(db, path, track_id, tmp_path, album="Test Album II")

        result = revert_batch(db, applied.batch_id)

        assert result.errors == result.skipped_drift == []
        assert raw_values(path, _album_name(path)) == ["Test Album"]
        assert sorted(_changes(db, result.batch_id)) == [
            ("album", "Test Album II", "Test Album", "revert"),
            ("album_tag", "NR-1 Test Album II", "Test Album", "revert"),
        ]
        row = TrackRepo(db).get_by_id(track_id)
        assert row is not None
        assert row["album"] == "Test Album"

    @_FORMATS
    def test_revert_undoes_an_apply_that_only_reshaped_the_album_tag(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make, album="Test Album", catno="NR-1")
        track_id = _register(db, path)
        applied = _apply(db, path, track_id, tmp_path)

        result = revert_batch(db, applied.batch_id)

        assert result.reverted == 1
        assert raw_values(path, _album_name(path)) == ["Test Album"]
        assert _changes(db, result.batch_id) == [
            ("album_tag", "NR-1 Test Album", "Test Album", "revert")
        ]

    @_FORMATS
    def test_a_batch_with_an_album_row_and_no_album_tag_row_reverts_the_album(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make, album="NR-1 Test Album", catno="NR-1")
        track_id = _register(db, path)
        applied = _apply(db, path, track_id, tmp_path, album="Test Album II")
        assert [c[0] for c in _changes(db, applied.batch_id)] == ["album"]

        result = revert_batch(db, applied.batch_id)

        assert result.errors == result.skipped_drift == []
        assert raw_values(path, _album_name(path)) == ["NR-1 Test Album"]
        row = TrackRepo(db).get_by_id(track_id)
        assert row is not None
        assert row["album"] == "Test Album"


class TestDiff:
    @_FORMATS
    def test_the_note_shows_the_album_text_that_lands_and_apply_writes_it(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make)

        [diff] = _lookup(db, path)

        assert (diff.after["album"], diff.after["catalog_number"]) == (
            "Test Album",
            "NR-1",
        )
        assert 'album: written as "NR-1 Test Album"' in diff.notes.split("; ")
        _apply_csv(db, [diff], tmp_path)
        assert raw_values(path, _album_name(path)) == ["NR-1 Test Album"]
        assert raw_values(path, _catno_name(path)) == ["NR-1"]
        tags = read_tags(path)
        assert (tags.album, tags.catalog_number) == ("Test Album", "NR-1")
        row = TrackRepo(db).get_by_id(diff.track_id)
        assert row is not None
        assert (row["album"], row["catalog_number"]) == ("Test Album", "NR-1")

    @_FORMATS
    def test_a_second_diff_proposes_no_album_change(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make)
        [diff] = _lookup(db, path)
        _apply_csv(db, [diff], tmp_path)
        TrackRepo(db).clear_reviewed(diff.track_id)

        assert _lookup(db, path) == []

    @_FORMATS
    def test_a_bare_album_tag_alone_keeps_a_note_only_row(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make)
        [diff] = _lookup(db, path)
        _apply_csv(db, [diff], tmp_path)
        TrackRepo(db).clear_reviewed(diff.track_id)
        _set_album(path, "Test Album")

        [diff] = _lookup(db, path)

        assert diff.changed_fields() == []
        assert diff.decision == "accept"
        assert 'album: written as "NR-1 Test Album"' in diff.notes.split("; ")
        applied = _apply_csv(db, [diff], tmp_path)
        assert raw_values(path, _album_name(path)) == ["NR-1 Test Album"]
        assert _changes(db, applied.batch_id) == [
            ("album_tag", "Test Album", "NR-1 Test Album", "csv-apply")
        ]
        reverted = revert_batch(db, applied.batch_id)
        assert reverted.errors == reverted.skipped_drift == []
        assert raw_values(path, _album_name(path)) == ["Test Album"]

    @_FORMATS
    def test_an_album_change_without_a_catalog_number_gets_no_note(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make, album="Other Album")
        recording = _RECORDING | {
            "releases": [_release("rel-one", "Test Album", "1999")]
        }
        client = StubClient(
            search_matches=[_search_match(duration_s=None)], recording=recording
        )

        [diff] = _lookup(db, path, client=client)

        assert ("album", "Other Album", "Test Album") in diff.changed_fields()
        assert diff.after["catalog_number"] is None
        assert not any(n.startswith("album:") for n in diff.notes.split("; "))


class TestFormatChange:
    @_FORMATS
    def test_a_reviewed_track_is_rewritten_in_the_new_format_without_a_lookup(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make)
        _apply_csv(db, _lookup(db, path), tmp_path)
        client = _client()

        [diff] = _lookup(db, path, _BRACKETS, client)

        assert (client.search_calls, client.mb_calls, client.release_calls) == (0, 0, 0)
        assert client.fingerprint_calls == 0
        assert diff.before["album"] == "Test Album"
        assert diff.changed_fields() == []
        assert (diff.decision, diff.confidence) == ("accept", "high")
        assert diff.notes == 'album: written as "[NR-1] Test Album"'
        assert (diff.sources, diff.art, diff.removals) == ({}, None, [])
        applied = _apply_csv(db, [diff], tmp_path, _BRACKETS)
        assert raw_values(path, _album_name(path)) == ["[NR-1] Test Album"]
        assert read_tags(path, _BRACKETS).album == "Test Album"
        assert _changes(db, applied.batch_id) == [
            ("album_tag", "NR-1 Test Album", "[NR-1] Test Album", "csv-apply")
        ]
        assert _stored_album(db, diff.track_id) == "Test Album"
        reverted = revert_batch(db, applied.batch_id, album_prefix=_BRACKETS)
        assert reverted.errors == reverted.skipped_drift == []
        assert raw_values(path, _album_name(path)) == ["NR-1 Test Album"]
        assert _stored_album(db, diff.track_id) == "Test Album"

    @_FORMATS
    def test_after_a_reverted_reshape_the_next_diff_proposes_the_same_text(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make)
        _apply_csv(db, _lookup(db, path), tmp_path)
        applied = _apply_csv(db, _lookup(db, path, _BRACKETS), tmp_path, _BRACKETS)
        revert_batch(db, applied.batch_id, album_prefix=_BRACKETS)

        [diff] = _lookup(db, path, _BRACKETS)

        assert diff.notes == 'album: written as "[NR-1] Test Album"'
        row = TrackRepo(db).get_by_id(diff.track_id)
        assert row is not None
        assert row["album"] == "Test Album"

    @_FORMATS
    def test_switching_the_prefix_off_proposes_the_bare_album_from_the_database(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make)
        _apply_csv(db, _lookup(db, path), tmp_path)

        [diff] = _lookup(db, path, None)

        assert diff.before["album"] == "Test Album"
        assert diff.changed_fields() == []
        assert diff.notes == 'album: written as "Test Album"'
        applied = _apply_csv(db, [diff], tmp_path, None)
        assert raw_values(path, _album_name(path)) == ["Test Album"]
        assert _changes(db, applied.batch_id) == [
            ("album_tag", "NR-1 Test Album", "Test Album", "csv-apply")
        ]
        assert _stored_album(db, diff.track_id) == "Test Album"
        reverted = revert_batch(db, applied.batch_id, album_prefix=None)
        assert reverted.errors == reverted.skipped_drift == []
        assert raw_values(path, _album_name(path)) == ["NR-1 Test Album"]
        assert _stored_album(db, diff.track_id) == "Test Album"

    @_FORMATS
    def test_a_reviewed_track_in_shape_is_skipped(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make)
        _apply_csv(db, _lookup(db, path), tmp_path)
        client = _client()

        assert _lookup(db, path, _DEFAULT, client) == []
        assert (client.search_calls, client.mb_calls) == (0, 0)

    @_FORMATS
    def test_a_reviewed_track_whose_file_cannot_be_read_is_skipped(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make)
        _apply_csv(db, _lookup(db, path), tmp_path)
        path.write_bytes(b"not audio")

        assert _lookup(db, path, _BRACKETS) == []

    @_FORMATS
    def test_an_unreviewed_track_reads_the_bare_album_when_no_source_supplies_one(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make)
        [diff] = _lookup(db, path)
        _apply_csv(db, [diff], tmp_path)
        TrackRepo(db).clear_reviewed(diff.track_id)

        [diff] = generate_diff(
            db,
            [path],
            client=_client(),
            lookup_cfg=LookupConfig(
                album_prefix=_BRACKETS,
                field_sources={**DEFAULT_FIELD_SOURCES, "album": ()},
            ),
        )

        assert diff.before["album"] == diff.after["album"] == "Test Album"
        assert 'album: written as "[NR-1] Test Album"' in diff.notes.split("; ")
        _apply_csv(db, [diff], tmp_path, _BRACKETS)
        assert raw_values(path, _album_name(path)) == ["[NR-1] Test Album"]

    @_FORMATS
    def test_an_album_a_source_supplies_wins_over_the_database(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
    ) -> None:
        path = _track(tmp_path, make)
        [diff] = _lookup(db, path)
        _apply_csv(db, [diff], tmp_path)
        TrackRepo(db).clear_reviewed(diff.track_id)
        recording = _RECORDING | {
            "releases": [
                _release(
                    "rel-one",
                    "NR-1 Test Album",
                    "1999",
                    label="Nimbus Records",
                    catno="NR-1",
                )
            ]
        }
        client = StubClient(
            search_matches=[_search_match(duration_s=None)], recording=recording
        )
        SourceCacheRepo(db).delete("mb-recording-rels", "rec-abc")

        [diff] = _lookup(db, path, _BRACKETS, client)

        assert ("album", "Test Album", "NR-1 Test Album") in diff.changed_fields()


def _client_for(release: dict) -> StubClient:
    return StubClient(
        search_matches=[_search_match(duration_s=None)],
        recording=_RECORDING | {"releases": [release]},
    )


class TestPlaceholders:
    """MusicBrainz's `[no label]` and `[none]` are not a label or a number."""

    @_FORMATS
    def test_a_no_label_release_leaves_the_files_label(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="Test Album")
        write_tags(path, replace(read_tags(path), label="Own Label"))
        release = _release("rel-one", "Test Album", "1999", label="[no label]")

        [diff] = _lookup(db, path, client=_client_for(release))

        assert diff.after["label"] == "Own Label"
        assert diff.removals == []
        _apply_csv(db, [diff], tmp_path)
        assert read_tags(path).label == "Own Label"

    @_FORMATS
    def test_a_none_catalog_number_tag_reads_as_no_catalog_number(
        self, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="[none] Test Album", catno="[none]")

        tags = read_tags(path)

        assert (tags.album, tags.catalog_number) == ("[none] Test Album", None)

    @_FORMATS
    def test_a_none_catalog_number_tag_builds_no_prefix(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="Test Album", catno="[none]")
        release = _release("rel-one", "Test Album", "1999", label="Nimbus Records")

        [diff] = _lookup(db, path, client=_client_for(release))

        assert diff.after["album"] == "Test Album"
        assert not any(n.startswith("album:") for n in diff.notes.split("; "))
        _apply_csv(db, [diff], tmp_path)
        assert raw_values(path, _album_name(path)) == ["Test Album"]

    @_FORMATS
    def test_a_none_catalog_number_tag_stays_without_a_real_number(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="Test Album", catno="[none]")
        release = _release("rel-one", "Test Album", "1999", label="Nimbus Records")

        [diff] = _lookup(db, path, client=_client_for(release))

        assert diff.after["catalog_number"] is None
        assert diff.removals == []
        applied = _apply_csv(db, [diff], tmp_path)
        assert raw_values(path, _catno_name(path)) == ["[none]"]
        assert not any(
            f == "catalog_number" or str(f).startswith("removed:")
            for f, *_ in _changes(db, applied.batch_id)
        )

    @_FORMATS
    def test_a_real_catalog_number_replaces_none_and_revert_restores_it(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="Test Album", catno="[none]")

        [diff] = _lookup(db, path)

        assert diff.after["catalog_number"] == "NR-1"
        applied = _apply_csv(db, [diff], tmp_path)
        assert raw_values(path, _catno_name(path)) == ["NR-1"]
        assert raw_values(path, _album_name(path)) == ["NR-1 Test Album"]
        reverted = revert_batch(db, applied.batch_id)
        assert reverted.errors == reverted.skipped_drift == []
        assert raw_values(path, _catno_name(path)) == ["[none]"]
        assert raw_values(path, _album_name(path)) == ["Test Album"]

    @_FORMATS
    def test_values_that_merely_hold_brackets_are_kept(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="[R]001 Test Album", catno="[R]001")
        assert read_tags(path).catalog_number == "[R]001"
        release = _release(
            "rel-one", "Test Album", "1999", label="[PIAS] Recordings", catno="[R]001"
        )

        [diff] = _lookup(db, path, client=_client_for(release))

        assert (diff.after["label"], diff.after["catalog_number"]) == (
            "[PIAS] Recordings",
            "[R]001",
        )
        _apply_csv(db, [diff], tmp_path)
        assert raw_values(path, _album_name(path)) == ["[R]001 Test Album"]
        assert read_tags(path).label == "[PIAS] Recordings"


@_FORMATS
def test_the_cli_honours_the_configured_format(
    db: sqlite3.Connection,
    tmp_library: Path,
    tmp_path: Path,
    make: Callable[..., Path],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    path = _track(tmp_path, make)
    _apply_csv(db, _lookup(db, path), tmp_path)
    config = tmp_path / "xdg" / "crater" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text('[tags]\nalbum_prefix_format = "[{catno}] {album}"\n')
    client = _client()
    monkeypatch.setattr("crater.cli.RealMbClient", lambda **kw: client)
    runner = CliRunner()
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
        "CRATER_LIBRARY_ROOT": str(tmp_library),
    }

    diffed = runner.invoke(
        main, ["tags", "diff", str(path), "--out", "cli.csv"], env=env
    )
    applied = runner.invoke(main, ["tags", "apply", "cli.csv", "--yes"], env=env)
    after_apply = raw_values(path, _album_name(path))
    batch_id = applied.stdout.split("in batch ")[1].rstrip(".\n")
    reverted = runner.invoke(main, ["tags", "revert", batch_id], env=env)

    assert diffed.exit_code == applied.exit_code == reverted.exit_code == 0
    assert client.search_calls == client.mb_calls == 0
    assert after_apply == ["[NR-1] Test Album"]
    assert raw_values(path, _album_name(path)) == ["NR-1 Test Album"]


def _reviewed(db: sqlite3.Connection, track_id: int) -> None:
    TrackRepo(db).mark_reviewed(track_id, 1)


class TestOutsideEdit:
    @_FORMATS
    def test_a_reviewed_track_gets_no_row(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="NR-1 Test Album", catno="NR-1")
        track_id = _register(db, path)
        _set_album(path, "NR-1 Test Album (Deluxe)")
        _reviewed(db, track_id)

        assert _lookup(db, path) == []

    @_FORMATS
    def test_an_unreviewed_read_keeps_the_edit(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="NR-1 Test Album", catno="NR-1")
        _register(db, path)
        _set_album(path, "NR-1 Test Album (Deluxe)")

        [diff] = _lookup(db, path)

        assert diff.before["album"] == "Test Album (Deluxe)"

    @_FORMATS
    def test_an_apply_of_another_field_leaves_the_album_tag_alone(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="NR-1 Test Album", catno="NR-1")
        track_id = _register(db, path)
        _set_album(path, "NR-1 Test Album (Deluxe)")

        result = _apply(db, path, track_id, tmp_path, genre="House")

        assert raw_values(path, _album_name(path)) == ["NR-1 Test Album (Deluxe)"]
        assert [c[0] for c in _changes(db, result.batch_id)] == ["genre"]


class TestTextHoldingTheCatalogNumber:
    @_FORMATS
    def test_a_reviewed_track_gets_no_row(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="[NR-1] Test Album", catno="NR-1")
        _reviewed(db, _register(db, path))

        assert _lookup(db, path) == []

    @_FORMATS
    def test_a_genre_only_apply_leaves_the_album_tag_alone(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="[NR-1] Test Album", catno="NR-1")
        track_id = _register(db, path)

        result = _apply(db, path, track_id, tmp_path, genre="House")

        assert raw_values(path, _album_name(path)) == ["[NR-1] Test Album"]
        assert [c[0] for c in _changes(db, result.batch_id)] == ["genre"]

    @_FORMATS
    def test_an_album_change_logs_the_album_tag_and_revert_restores_it(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="[NR-1] Test Album", catno="NR-1")
        track_id = _register(db, path)

        applied = _apply(db, path, track_id, tmp_path, album="Other Album")
        assert ("album_tag", "[NR-1] Test Album", "NR-1 Other Album", "csv-apply") in (
            _changes(db, applied.batch_id)
        )
        reverted = revert_batch(db, applied.batch_id)

        assert reverted.errors == reverted.skipped_drift == []
        assert raw_values(path, _album_name(path)) == ["[NR-1] Test Album"]
        assert _stored_album(db, track_id) == "[NR-1] Test Album"

    @_FORMATS
    def test_under_the_matching_format_the_album_reads_bare_and_gets_no_row(
        self, db: sqlite3.Connection, tmp_path: Path, make: Callable[..., Path]
    ) -> None:
        path = _track(tmp_path, make, album="[NR-1] Test Album", catno="NR-1")
        track_id = _register_as(db, path, _BRACKETS)
        _reviewed(db, track_id)

        assert _lookup(db, path, _BRACKETS) == []
        assert _stored_album(db, track_id) == "Test Album"


class TestRevertUnderAnotherFormat:
    @_FORMATS
    @pytest.mark.parametrize("fmt", [_BRACKETS, None], ids=["brackets", "off"])
    def test_file_and_database_both_come_back(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        make: Callable[..., Path],
        fmt: str | None,
    ) -> None:
        path = _track(tmp_path, make, album="Test Album", catno="NR-1")
        track_id = _register(db, path)
        applied = _apply(db, path, track_id, tmp_path, album="Other Album")

        result = revert_batch(db, applied.batch_id, album_prefix=fmt)

        assert result.errors == result.skipped_drift == []
        assert raw_values(path, _album_name(path)) == ["Test Album"]
        assert _stored_album(db, track_id) == "Test Album"


@_FORMATS
def test_cli_apply_reports_a_bad_prefix_format(
    db: sqlite3.Connection,
    tmp_library: Path,
    tmp_path: Path,
    make: Callable[..., Path],
) -> None:
    path = _track(tmp_path, make, album="Test Album", catno="NR-1")
    track_id = _register(db, path)
    _apply(db, path, track_id, tmp_path, dry_run=True, genre="House")
    config = tmp_path / "xdg" / "crater" / "config.toml"
    config.parent.mkdir(parents=True)
    config.write_text('[tags]\nalbum_prefix_format = "{album}"\n')
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
        "CRATER_LIBRARY_ROOT": str(tmp_library),
    }

    result = CliRunner().invoke(
        main, ["tags", "apply", str(tmp_path / "apply.csv"), "--yes"], env=env
    )

    assert result.exit_code == 1
    assert result.output.startswith("error:")
    assert isinstance(result.exception, SystemExit)
