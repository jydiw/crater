"""Old copies of label and Catalog number end to end: diff, CSV, apply, file,
history, revert, file."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path

import mutagen
import mutagen.aiff
import mutagen.id3
import mutagen.mp3
import pytest

from crater.db.repo import ChangeRepo, TrackRepo
from crater.tags.api import (
    apply_diff,
    format_history,
    generate_diff,
    read_diff_csv,
    revert_batch,
    track_history,
    write_diff_csv,
)
from crater.tags.io import read_tags
from crater.tags.lookup import AcoustIdMatch
from crater.tags.models import Removal
from tests.conftest import _write_silent_flac
from tests.tags.conftest import (
    Labelled,
    _applier,
    _write_silent_aiff,
    _write_silent_mp3,
    set_raw_values,
)
from tests.tags.test_lookup import StubClient, _release

_OWN_TAGS = {"title": "Test Track", "artist": "Test Artist"}


def _flac(tmp_path: Path) -> Path:
    return _write_silent_flac(
        tmp_path / "track.flac",
        tags=_OWN_TAGS | {"organization": "Old Label", "catalogid": "OLD-001"},
    )


def _mp3(tmp_path: Path) -> Path:
    path = _write_silent_mp3(tmp_path / "track.mp3", tags=_OWN_TAGS)
    audio = mutagen.mp3.MP3(path)
    assert audio.tags is not None
    audio.tags.add(
        mutagen.id3.TXXX(encoding=3, desc="DISCOGS_LABEL", text=["Old Label"])
    )
    audio.tags.add(
        mutagen.id3.TXXX(encoding=3, desc="DISCOGS_CATALOG", text=["OLD-001"])
    )
    audio.save()
    return path


def _aiff(tmp_path: Path) -> Path:
    path = _write_silent_aiff(tmp_path / "track.aiff", tags=_OWN_TAGS)
    audio = mutagen.aiff.AIFF(path)
    assert audio.tags is not None
    audio.tags.add(
        mutagen.id3.TXXX(encoding=3, desc="DISCOGS_LABEL", text=["Old Label"])
    )
    audio.tags.add(
        mutagen.id3.TXXX(encoding=3, desc="DISCOGS_CATALOG", text=["OLD-001"])
    )
    audio.save()
    return path


# Per suffix: (written label, written catno), (old label, old catno).
_NAMES = {
    ".flac": (("label", "catalognumber"), ("organization", "catalogid")),
    ".mp3": (
        ("TPUB", "TXXX:CATALOGNUMBER"),
        ("TXXX:DISCOGS_LABEL", "TXXX:DISCOGS_CATALOG"),
    ),
    ".aiff": (
        ("TPUB", "TXXX:CATALOGNUMBER"),
        ("TXXX:DISCOGS_LABEL", "TXXX:DISCOGS_CATALOG"),
    ),
}


def _client() -> StubClient:
    return StubClient(
        matches=[AcoustIdMatch(0.95, "rec-abc")],
        recording={
            "id": "rec-abc",
            "title": "Test Track",
            "artist-credit": [{"name": "Test Artist"}],
            "releases": [
                _release(
                    "rel-1",
                    "Test Album",
                    "2001-02-03",
                    label="Test Label",
                    catno="TEST-001",
                )
            ],
        },
    )


def _raw(path: Path, name: str) -> list[str] | None:
    tags = mutagen.File(path).tags
    assert tags is not None
    if name not in tags:
        return None
    value = tags[name]
    return list(value) if path.suffix == ".flac" else list(value.text)


@pytest.mark.parametrize("make", [_flac, _mp3, _aiff], ids=["flac", "mp3", "aiff"])
def test_old_copies_are_removed_logged_and_written_back(
    db: sqlite3.Connection, tmp_path: Path, make: Callable[[Path], Path]
) -> None:
    path = make(tmp_path)
    (label, catno), (old_label, old_catno) = _NAMES[path.suffix]

    [diff] = generate_diff(db, [path], client=_client())
    out = tmp_path / "diff.csv"
    write_diff_csv([diff], out)
    [loaded] = read_diff_csv(out)

    assert loaded.before["label"] == "Old Label"
    assert loaded.before["catalog_number"] == "OLD-001"
    assert loaded.removals == [
        Removal(old_label, "Old Label"),
        Removal(old_catno, "OLD-001"),
    ]

    applied = apply_diff(db, out)

    assert applied.errors == []
    assert applied.skipped_drift == []
    assert _raw(path, label) == ["Test Label"]
    assert _raw(path, catno) == ["TEST-001"]
    assert _raw(path, old_label) is None
    assert _raw(path, old_catno) is None

    table = format_history(track_history(db, diff.track_id))
    assert f"removed:{old_label}" in table
    assert f"removed:{old_catno}" in table
    assert "cleanup" in table

    reverted = revert_batch(db, applied.batch_id)

    assert reverted.errors == []
    assert reverted.skipped_drift == []
    assert _raw(path, old_label) == ["Old Label"]
    assert _raw(path, old_catno) == ["OLD-001"]
    assert _raw(path, label) == ["Old Label"]
    assert _raw(path, catno) == ["OLD-001"]
    on_disk = read_tags(path)
    assert on_disk.label == "Old Label"
    assert on_disk.catalog_number == "OLD-001"


@pytest.mark.parametrize(
    ("name", "frame"),
    [
        (
            "UFID:http://musicbrainz.org",
            mutagen.id3.UFID(owner="http://musicbrainz.org", data=b"rec-abc"),
        ),
        (
            "APIC:",
            mutagen.id3.APIC(encoding=3, mime="image/png", type=3, desc="", data=b"x"),
        ),
    ],
    ids=["ufid", "apic"],
)
@pytest.mark.parametrize("fixture", ["mp3_with_tags", "aiff_with_tags"])
def test_a_removal_naming_a_frame_without_text_is_drift(
    db: sqlite3.Connection,
    request: pytest.FixtureRequest,
    tmp_path: Path,
    fixture: str,
    name: str,
    frame: mutagen.id3.Frame,
) -> None:
    path: Path = request.getfixturevalue(fixture)
    audio = mutagen.File(path)
    assert audio.tags is not None
    audio.tags.add(frame)
    audio.save()
    frame_bytes = mutagen.File(path).tags[name]._writeData()
    generate_diff(db, [path])
    row = TrackRepo(db).get_by_path(path.resolve())
    assert row is not None
    apply = _applier(db, path, int(row["id"]), tmp_path)

    result = apply(removals=[Removal(name, "x")], title="New Title")

    assert result.errors == []
    assert result.skipped_drift == [(int(row["id"]), f"removed:{name}")]
    assert mutagen.File(path).tags[name]._writeData() == frame_bytes
    assert _raw(path, "TIT2") == ["New Title"]


def test_a_text_held_twice_under_one_name_comes_back_twice(
    db: sqlite3.Connection, labelled: Labelled
) -> None:
    set_raw_values(labelled.path, labelled.old.name, ["Dup", "Dup"])
    dup = Removal(labelled.old.name, "Dup")
    applied = labelled.apply(removals=[dup, dup])
    assert _raw(labelled.path, labelled.old.name) is None

    reverted = revert_batch(db, applied.batch_id)

    assert reverted.skipped_drift == []
    assert reverted.reverted == 2
    assert _raw(labelled.path, labelled.old.name) == ["Dup", "Dup"]


def test_reverting_a_revert_takes_the_old_copy_out_again(
    db: sqlite3.Connection, labelled: Labelled
) -> None:
    applied = labelled.apply(removals=[labelled.old])
    first = revert_batch(db, applied.batch_id)
    assert _raw(labelled.path, labelled.old.name) == ["Test Label"]

    second = revert_batch(db, first.batch_id)

    assert second.errors == []
    assert second.skipped_drift == []
    assert second.reverted == 1
    assert _raw(labelled.path, labelled.old.name) is None
    assert _raw(labelled.path, labelled.written) == ["Test Label"]
    assert read_tags(labelled.path).label == "Test Label"
    rows = ChangeRepo(db).get_by_batch(second.batch_id)
    assert [
        (c["field"], c["old_value"], c["new_value"], c["source"]) for c in rows
    ] == [(f"removed:{labelled.old.name}", "Test Label", None, "revert")]


def test_reverting_a_revert_after_the_old_copy_went_is_drift(
    db: sqlite3.Connection, labelled: Labelled
) -> None:
    applied = labelled.apply(removals=[labelled.old])
    first = revert_batch(db, applied.batch_id)
    set_raw_values(labelled.path, labelled.old.name, ["Other Label"])

    second = revert_batch(db, first.batch_id)

    assert second.errors == []
    assert second.skipped_drift == [(labelled.track_id, f"removed:{labelled.old.name}")]
    assert second.reverted == 0
    assert _raw(labelled.path, labelled.old.name) == ["Other Label"]
    assert ChangeRepo(db).get_by_batch(second.batch_id) == []
