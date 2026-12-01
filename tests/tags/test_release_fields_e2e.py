"""Remixer and Catalog number end to end: diff, CSV, apply, file, revert, history."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from pathlib import Path

import mutagen
import mutagen.flac
import mutagen.id3
import mutagen.mp3
import pytest

from crater.db.repo import TrackRepo
from crater.tags.api import (
    apply_diff,
    format_history,
    generate_diff,
    revert_batch,
    track_history,
    write_diff_csv,
)
from crater.tags.io import read_tags
from crater.tags.lookup import AcoustIdMatch
from crater.tags.models import TAGGABLE_FIELDS, TrackDiff
from crater.tags.values import current_str
from tests.conftest import _write_silent_flac
from tests.tags.conftest import _write_silent_aiff, _write_silent_mp3
from tests.tags.test_lookup import StubClient, _release, _remixer_rel

_OWN_TAGS = {"title": "Test Track", "artist": "Test Artist"}
_RAW_NAMES = {
    ".mp3": ("TPE4", "TXXX:CATALOGNUMBER"),
    ".aiff": ("TPE4", "TXXX:CATALOGNUMBER"),
    ".flac": ("remixer", "catalognumber"),
}


def _flac(tmp_path: Path) -> Path:
    return _write_silent_flac(tmp_path / "track.flac", tags=_OWN_TAGS)


def _mp3(tmp_path: Path) -> Path:
    return _write_silent_mp3(tmp_path / "track.mp3", tags=_OWN_TAGS)


def _aiff(tmp_path: Path) -> Path:
    return _write_silent_aiff(tmp_path / "track.aiff", tags=_OWN_TAGS)


def _client() -> StubClient:
    return StubClient(
        matches=[AcoustIdMatch(0.95, "rec-abc")],
        recording={
            "id": "rec-abc",
            "title": "Test Track",
            "artist-credit": [{"name": "Test Artist"}],
            "relations": [
                _remixer_rel("First Remixer"),
                _remixer_rel("Second Remixer"),
            ],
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


@pytest.mark.parametrize("make", [_flac, _mp3, _aiff], ids=["flac", "mp3", "aiff"])
def test_remixer_and_catalog_number_are_applied_logged_and_reverted(
    db: sqlite3.Connection, tmp_path: Path, make: Callable[[Path], Path]
) -> None:
    path = make(tmp_path)
    [diff] = generate_diff(db, [path], client=_client())
    out = tmp_path / "diff.csv"
    write_diff_csv([diff], out)

    applied = apply_diff(db, out)
    on_disk = read_tags(path)

    assert applied.errors == []
    assert on_disk.remixer == "First Remixer, Second Remixer"
    assert on_disk.catalog_number == "TEST-001"

    history = track_history(db, diff.track_id)
    changed = {(e.field, e.old_value, e.new_value) for e in history}
    assert ("remixer", None, "First Remixer, Second Remixer") in changed
    assert ("catalog_number", None, "TEST-001") in changed
    table = format_history(history)
    assert "remixer" in table
    assert "First Remixer, Second Remixer" in table
    assert "catalog_number" in table
    assert "TEST-001" in table

    reverted = revert_batch(db, applied.batch_id)
    after_revert = read_tags(path)

    assert reverted.errors == []
    assert reverted.skipped_drift == []
    assert after_revert.remixer is None
    assert after_revert.catalog_number is None

    row = TrackRepo(db).get_by_id(diff.track_id)
    assert row is not None
    assert row["remixer"] is None
    assert row["catalog_number"] is None
    raw = mutagen.File(path).tags
    assert raw is not None
    names = _RAW_NAMES[path.suffix]
    assert [name for name in names if name in raw] == []


# ---------------------------------------------------------------------------
# A write leaves a tag alone unless its value changes
# ---------------------------------------------------------------------------


def _apply_title(db: sqlite3.Connection, path: Path, tmp_path: Path) -> int:
    """Register `path` and apply a diff that changes only its title."""
    generate_diff(db, [path], client=StubClient())
    row = TrackRepo(db).get_by_path(path.resolve())
    assert row is not None
    tags = read_tags(path)
    before = {f: current_str(tags, f) for f in TAGGABLE_FIELDS}
    diff = TrackDiff(
        track_id=int(row["id"]),
        path=path.resolve(),
        decision="accept",
        confidence="high",
        before=before,
        after=before | {"title": "New Title"},
    )
    out = tmp_path / "title.csv"
    write_diff_csv([diff], out)
    applied = apply_diff(db, out)
    assert applied.errors == []
    return applied.batch_id


_FLAC_RAW = {
    "discnumber": ["1/2"],
    "tracknumber": ["3/9"],
    "bpm": ["128.00"],
    "albumartist": ["First Album Artist", "Second Album Artist"],
    "remixer": ["First Remixer", "Second Remixer"],
}


def _vorbis(path: Path) -> mutagen.flac.VCFLACDict:
    tags = mutagen.flac.FLAC(path).tags
    assert tags is not None
    return tags


def test_a_title_apply_and_its_revert_leave_the_other_flac_tags_alone(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    path = _flac(tmp_path)
    audio = mutagen.flac.FLAC(path)
    assert audio.tags is not None
    for name, values in _FLAC_RAW.items():
        audio.tags[name] = values
    audio.save()

    batch_id = _apply_title(db, path, tmp_path)

    vc = _vorbis(path)
    assert vc["title"] == ["New Title"]
    assert {name: vc[name] for name in _FLAC_RAW} == _FLAC_RAW

    reverted = revert_batch(db, batch_id)

    vc = _vorbis(path)
    assert reverted.errors == []
    assert vc["title"] == ["Test Track"]
    assert {name: vc[name] for name in _FLAC_RAW} == _FLAC_RAW


def test_a_title_apply_leaves_the_other_mp3_frames_alone(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    path = _mp3(tmp_path)
    audio = mutagen.mp3.MP3(path)
    assert audio.tags is not None
    audio.tags.add(mutagen.id3.TPOS(encoding=3, text=["1/2"]))
    audio.tags.add(mutagen.id3.TRCK(encoding=3, text=["3/9"]))
    audio.tags.add(mutagen.id3.TPE2(encoding=3, text=["Test Album Artist"]))
    audio.save()

    _apply_title(db, path, tmp_path)

    id3 = mutagen.mp3.MP3(path).tags
    assert id3 is not None
    assert id3["TIT2"].text == ["New Title"]
    assert id3["TPOS"].text == ["1/2"]
    assert id3["TRCK"].text == ["3/9"]
    assert id3["TPE2"].text == ["Test Album Artist"]
