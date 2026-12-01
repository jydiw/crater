"""AIFF files end to end: the ID3 tag family, held in an AIFF chunk."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import mutagen.aiff
import mutagen.id3
import pytest

from crater.db.repo import ChangeRepo, TrackRepo
from crater.tags.api import generate_diff, revert_batch, track_history
from crater.tags.art import ArtBlob, embed_art, read_art, strip_art
from crater.tags.errors import TagIOError
from crater.tags.io import detect_format, read_duration, read_tags, write_tags
from crater.tags.models import TAGGABLE_FIELDS, ArtChange, TrackTags
from crater.tags.values import current_str
from tests.tags.conftest import _applier, _write_silent_aiff
from tests.tags.test_lookup import StubClient


@pytest.mark.parametrize("name", ["a.aif", "a.aiff", "a.AIF", "a.AIFF"])
def test_both_aiff_extensions_in_any_case_are_aiff(name: str) -> None:
    assert detect_format(Path(name)) == "aiff"


def test_aifc_is_refused() -> None:
    with pytest.raises(TagIOError, match="unsupported format"):
        detect_format(Path("a.aifc"))


def test_an_aiff_without_tags_reads_as_empty(tmp_path: Path) -> None:
    assert read_tags(_write_silent_aiff(tmp_path / "t.aiff")) == TrackTags()


_FULL = TrackTags(
    title="Test Track",
    artist="Test Artist",
    remixer="QXR CREW",
    album="Test Album",
    album_artist="Test Artist",
    release_year=1999,
    release_month=3,
    release_day=22,
    track_no=1,
    disc_no=2,
    genre="Electronic",
    label="Nimbus Records",
    catalog_number="NIM001",
    key="Fm - 4A",
    bpm=127.0,
    recording_mbid="11111111-1111-1111-1111-111111111111",
    release_mbid="22222222-2222-2222-2222-222222222222",
    earliest_mbid="33333333-3333-3333-3333-333333333333",
)


def _id3(path: Path) -> mutagen.id3.ID3:
    tags = mutagen.aiff.AIFF(path).tags
    assert tags is not None
    return tags


def test_a_write_adds_tags_to_an_aiff_without_them(tmp_path: Path) -> None:
    path = _write_silent_aiff(tmp_path / "t.aiff")
    write_tags(path, _FULL)
    assert _id3(path)["TIT2"].text == ["Test Track"]
    assert read_tags(path) == _FULL


def test_an_aiff_write_leaves_unmanaged_frames_untouched(tmp_path: Path) -> None:
    path = _write_silent_aiff(tmp_path / "t.aiff")
    audio = mutagen.aiff.AIFF(path)
    audio.add_tags()
    assert audio.tags is not None
    audio.tags.add(mutagen.id3.TXXX(encoding=3, desc="CRATE MOOD", text=["dusk"]))
    audio.tags.add(mutagen.id3.TCOM(encoding=3, text=["Test Composer"]))
    audio.save()
    unmanaged = ("TXXX:CRATE MOOD", "TCOM")
    before = {k: _id3(path)[k]._writeData() for k in unmanaged}

    write_tags(path, _FULL)
    write_tags(path, TrackTags())

    assert {k: _id3(path)[k]._writeData() for k in unmanaged} == before


def test_the_length_of_an_aiff_is_read(tmp_path: Path) -> None:
    duration = read_duration(_write_silent_aiff(tmp_path / "t.aiff"))
    assert duration == pytest.approx(1.0, abs=0.01)


def test_an_aiff_without_tags_has_no_art_and_strips_cleanly(tmp_path: Path) -> None:
    path = _write_silent_aiff(tmp_path / "t.aiff")
    assert read_art(path) is None
    strip_art(path)
    assert read_art(path) is None
    assert read_tags(path) == TrackTags()


# ---------------------------------------------------------------------------
# End to end: register, apply, revert, history, art
# ---------------------------------------------------------------------------


def _register(db: sqlite3.Connection, path: Path) -> int:
    generate_diff(db, [path], client=StubClient())
    row = TrackRepo(db).get_by_path(path.resolve())
    assert row is not None
    return int(row["id"])


@pytest.mark.parametrize("name", ["t.aif", "t.aiff"])
def test_an_aiff_track_is_stored_as_aiff(
    db: sqlite3.Connection, tmp_path: Path, name: str
) -> None:
    track_id = _register(db, _write_silent_aiff(tmp_path / name))
    row = TrackRepo(db).get_by_id(track_id)
    assert row is not None
    assert row["format"] == "aiff"


def test_every_field_is_applied_logged_and_reverted(
    db: sqlite3.Connection, aiff_with_tags: Path, tmp_path: Path
) -> None:
    old = read_tags(aiff_with_tags)
    track_id = _register(db, aiff_with_tags)
    full = {f: current_str(_FULL, f) for f in TAGGABLE_FIELDS}

    applied = _applier(db, aiff_with_tags, track_id, tmp_path)(**full)

    assert applied.errors == []
    assert read_tags(aiff_with_tags) == _FULL
    changed = {e.field: e.new_value for e in track_history(db, track_id)}
    assert changed == full

    reverted = revert_batch(db, applied.batch_id)

    assert reverted.errors == []
    assert reverted.skipped_drift == []
    assert read_tags(aiff_with_tags) == old


def test_art_is_embedded_stashed_and_restored(
    db: sqlite3.Connection, aiff_with_tags: Path, staged_art: Path, tmp_path: Path
) -> None:
    old_jpeg = b"\xff\xd8\xff" + b"old cover" * 4
    embed_art(aiff_with_tags, ArtBlob(old_jpeg, "image/jpeg"))
    track_id = _register(db, aiff_with_tags)

    applied = _applier(db, aiff_with_tags, track_id, tmp_path)(
        art=ArtChange(staged_art, had_art=True)
    )

    assert applied.errors == []
    blob = read_art(aiff_with_tags)
    assert blob is not None
    assert blob.data == staged_art.read_bytes()
    [change] = ChangeRepo(db).get_by_track(track_id, field="album_art")
    assert Path(change["old_value"]).read_bytes() == old_jpeg

    revert_batch(db, applied.batch_id)

    blob = read_art(aiff_with_tags)
    assert blob is not None
    assert blob.data == old_jpeg
