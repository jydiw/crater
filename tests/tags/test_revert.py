"""Tests for crater tags revert.

Each test applies a real batch first (see tests/tags/conftest.py), then
reverts it. "drift" means the file tag moved on since the apply.
"""

import sqlite3
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path

import mutagen.flac
import mutagen.mp3
import pytest

from crater.db.repo import BatchRepo, ChangeRepo, TrackRepo
from crater.tags.api import apply_diff, generate_diff, revert_batch, write_diff_csv
from crater.tags.art import ArtBlob, embed_art, read_art
from crater.tags.errors import CraterError, TagIOError
from crater.tags.io import read_tags
from crater.tags.models import (
    TAGGABLE_FIELDS,
    ApplyResult,
    ArtChange,
    Removal,
    TrackDiff,
    TrackTags,
)
from tests.tags.conftest import Labelled, raw_values, set_raw_values

EXISTING_JPEG = b"\xff\xd8\xff" + b"the file's own cover" * 2
FOREIGN_PNG = b"\x89PNG\r\n\x1a\n" + b"someone else's cover" * 2


def _file_title(path: Path) -> str:
    audio = mutagen.flac.FLAC(path)
    assert audio.tags is not None
    return audio.tags["title"][0]  # type: ignore[index,no-any-return]


def _set_file_title(path: Path, title: str) -> None:
    audio = mutagen.flac.FLAC(path)
    audio.tags["title"] = [title]  # type: ignore[index]
    audio.save()


# ---------------------------------------------------------------------------
# Round trip
# ---------------------------------------------------------------------------

class TestRevertRoundTrip:
    def test_restores_file_tag(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(title="MB Title")
        assert _file_title(flac_with_tags) == "MB Title"

        result = revert_batch(db, applied.batch_id)

        assert result.reverted == 1
        assert _file_title(flac_with_tags) == "Test Track"

    def test_restores_db_value(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        track_id: int,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(album="MB Album")
        revert_batch(db, applied.batch_id)

        row = TrackRepo(db).get_by_id(track_id)
        assert row is not None
        assert row["album"] == "Test Album"

    def test_reverts_every_field_in_the_batch(
        self,
        db: sqlite3.Connection,
        track_id: int,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(title="T", artist="A", album="B")
        result = revert_batch(db, applied.batch_id)

        assert result.reverted == 3
        row = TrackRepo(db).get_by_id(track_id)
        assert row is not None
        assert (row["title"], row["artist"], row["album"]) == (
            "Test Track",
            "Test Artist",
            "Test Album",
        )

    def test_records_a_new_batch_pointing_at_the_original(
        self, db: sqlite3.Connection, apply_change: Callable[..., ApplyResult]
    ) -> None:
        applied = apply_change(title="MB Title")
        result = revert_batch(db, applied.batch_id)

        batch = BatchRepo(db).get_by_id(result.batch_id)
        assert batch is not None
        assert batch["source"] == "revert"
        assert batch["reverts"] == applied.batch_id

    def test_history_shows_both_batches(
        self,
        db: sqlite3.Connection,
        track_id: int,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(title="MB Title")
        result = revert_batch(db, applied.batch_id)

        changes = ChangeRepo(db).get_by_track(track_id)
        assert [c["batch_id"] for c in changes] == [applied.batch_id, result.batch_id]
        assert [c["source"] for c in changes] == ["csv-apply", "revert"]
        undo = changes[1]
        assert (undo["old_value"], undo["new_value"]) == ("MB Title", "Test Track")

    def test_unknown_batch_raises(self, db: sqlite3.Connection) -> None:
        with pytest.raises(CraterError):
            revert_batch(db, 999)

    def test_integer_field_bpm_reverts_on_flac(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        track_id: int,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(bpm="130")

        result = revert_batch(db, applied.batch_id)

        assert result.skipped_drift == []
        assert result.reverted == 1
        audio = mutagen.flac.FLAC(flac_with_tags)
        assert audio.tags is not None
        assert audio.tags["bpm"] == ["120"]
        row = TrackRepo(db).get_by_id(track_id)
        assert row is not None
        assert row["bpm"] == 120

    def test_mp3_title_and_track_no_round_trip(
        self,
        db: sqlite3.Connection,
        mp3_with_tags: Path,
        tmp_path: Path,
    ) -> None:
        generate_diff(db, [mp3_with_tags])
        row = TrackRepo(db).get_by_path(mp3_with_tags.resolve())
        assert row is not None
        track_id = int(row["id"])

        tags = read_tags(mp3_with_tags)
        before = {
            f: (str(getattr(tags, f)) if getattr(tags, f) is not None else None)
            for f in TAGGABLE_FIELDS
        }
        after = dict(before)
        after["title"] = "Changed Title"
        after["track_no"] = "7"

        diff = TrackDiff(
            track_id=track_id,
            path=mp3_with_tags.resolve(),
            decision="accept",
            confidence="high",
            before=before,
            after=after,
        )
        csv_path = tmp_path / "mp3_diff.csv"
        write_diff_csv([diff], csv_path)
        applied = apply_diff(db, csv_path)

        result = revert_batch(db, applied.batch_id)

        assert result.reverted == 2
        assert result.skipped_drift == []
        audio = mutagen.mp3.MP3(mp3_with_tags)
        assert audio.tags is not None
        assert str(audio.tags["TIT2"]) == "MP3 Track"
        assert str(audio.tags["TRCK"]) == "5"
        final_row = TrackRepo(db).get_by_id(track_id)
        assert final_row is not None
        assert final_row["title"] == "MP3 Track"
        assert final_row["track_no"] == 5


# ---------------------------------------------------------------------------
# Drift
# ---------------------------------------------------------------------------

class TestRevertDrift:
    def test_drift_skips_the_change(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        track_id: int,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(title="MB Title")
        _set_file_title(flac_with_tags, "Changed Externally")

        result = revert_batch(db, applied.batch_id)

        assert result.skipped_drift == [(track_id, "title")]
        assert result.reverted == 0
        assert _file_title(flac_with_tags) == "Changed Externally"

    def test_drift_leaves_no_revert_history(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        track_id: int,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(title="MB Title")
        _set_file_title(flac_with_tags, "Changed Externally")
        revert_batch(db, applied.batch_id)

        changes = ChangeRepo(db).get_by_track(track_id)
        assert [c["source"] for c in changes] == ["csv-apply"]

    def test_force_reverts_drifted_field(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(title="MB Title")
        _set_file_title(flac_with_tags, "Changed Externally")

        result = revert_batch(db, applied.batch_id, force=True)

        assert result.skipped_drift == []
        assert result.reverted == 1
        assert _file_title(flac_with_tags) == "Test Track"

    def test_only_drifted_field_is_skipped(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        track_id: int,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(title="MB Title", artist="MB Artist")
        _set_file_title(flac_with_tags, "Changed Externally")

        result = revert_batch(db, applied.batch_id)

        assert result.skipped_drift == [(track_id, "title")]
        assert result.reverted == 1
        row = TrackRepo(db).get_by_id(track_id)
        assert row is not None
        assert row["artist"] == "Test Artist"


# ---------------------------------------------------------------------------
# Album art
# ---------------------------------------------------------------------------

class TestRevertArt:
    def test_strips_art_the_apply_added(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        staged_art: Path,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(art=ArtChange(staged_art, had_art=False))
        assert read_art(flac_with_tags) is not None

        result = revert_batch(db, applied.batch_id)

        assert result.reverted == 2  # the art and the source note
        assert read_art(flac_with_tags) is None

    def test_restores_the_stashed_image_byte_for_byte(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        staged_art: Path,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        embed_art(flac_with_tags, ArtBlob(EXISTING_JPEG, "image/jpeg"))
        applied = apply_change(art=ArtChange(staged_art, had_art=True))

        result = revert_batch(db, applied.batch_id)

        assert result.reverted == 2  # the art and the source note
        blob = read_art(flac_with_tags)
        assert blob is not None
        assert sha256(blob.data).digest() == sha256(EXISTING_JPEG).digest()

    def test_art_changed_since_the_apply_is_drift(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        staged_art: Path,
        track_id: int,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(art=ArtChange(staged_art, had_art=False))
        embed_art(flac_with_tags, ArtBlob(FOREIGN_PNG, "image/png"))

        result = revert_batch(db, applied.batch_id)

        assert result.skipped_drift == [(track_id, "album_art")]
        assert result.reverted == 1  # the source note alone
        blob = read_art(flac_with_tags)
        assert blob is not None
        assert blob.data == FOREIGN_PNG

    def test_force_reverts_drifted_art(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        staged_art: Path,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(art=ArtChange(staged_art, had_art=False))
        embed_art(flac_with_tags, ArtBlob(FOREIGN_PNG, "image/png"))

        result = revert_batch(db, applied.batch_id, force=True)

        assert result.skipped_drift == []
        assert read_art(flac_with_tags) is None

    def test_reverting_the_revert_re_embeds(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        staged_art: Path,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(art=ArtChange(staged_art, had_art=False))
        undone = revert_batch(db, applied.batch_id)

        redone = revert_batch(db, undone.batch_id)

        assert redone.reverted == 2  # the art and the source note
        assert redone.skipped_drift == []
        blob = read_art(flac_with_tags)
        assert blob is not None
        assert blob.data == staged_art.read_bytes()

    def test_missing_stash_is_skipped_with_a_reason(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        staged_art: Path,
        track_id: int,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        embed_art(flac_with_tags, ArtBlob(EXISTING_JPEG, "image/jpeg"))
        applied = apply_change(art=ArtChange(staged_art, had_art=True))
        stash = Path(
            ChangeRepo(db).get_by_track(track_id, field="album_art")[0]["old_value"]
        )
        stash.unlink()

        result = revert_batch(db, applied.batch_id)

        assert result.skipped_drift == [(track_id, "album_art (stash file missing)")]
        assert result.reverted == 1  # the source note alone
        blob = read_art(flac_with_tags)
        assert blob is not None
        assert blob.data == staged_art.read_bytes()


# ---------------------------------------------------------------------------
# Missing file
# ---------------------------------------------------------------------------

class TestRevertMissingFile:
    def test_missing_file_skipped_not_an_error(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        track_id: int,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(title="MB Title")
        flac_with_tags.unlink()

        result = revert_batch(db, applied.batch_id)

        assert result.skipped_missing == [track_id]
        assert result.reverted == 0

    def test_missing_file_keeps_db_row_and_history(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        track_id: int,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(title="MB Title")
        flac_with_tags.unlink()
        revert_batch(db, applied.batch_id)

        assert TrackRepo(db).get_by_id(track_id) is not None
        assert len(ChangeRepo(db).get_by_track(track_id)) == 1


# ---------------------------------------------------------------------------
# Dry run
# ---------------------------------------------------------------------------

class TestRevertDryRun:
    def test_dry_run_writes_nothing(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        track_id: int,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(title="MB Title")
        result = revert_batch(db, applied.batch_id, dry_run=True)

        assert result.reverted == 1
        assert result.batch_id == 0
        assert _file_title(flac_with_tags) == "MB Title"
        row = TrackRepo(db).get_by_id(track_id)
        assert row is not None
        assert row["title"] == "MB Title"
        assert len(ChangeRepo(db).get_by_track(track_id)) == 1

    def test_dry_run_reports_drift(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        track_id: int,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(title="MB Title")
        _set_file_title(flac_with_tags, "Changed Externally")

        result = revert_batch(db, applied.batch_id, dry_run=True)

        assert result.skipped_drift == [(track_id, "title")]


# ---------------------------------------------------------------------------
# Removals
# ---------------------------------------------------------------------------

# flac_with_tags holds its label only under the old name "organization".
_OLD_LABEL = Removal("organization", "Test Label")


def _vorbis(path: Path) -> mutagen.flac.VCFLACDict:
    tags = mutagen.flac.FLAC(path).tags
    assert tags is not None
    return tags


class TestRevertRemovals:
    def test_writes_the_name_and_text_back(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        track_id: int,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(removals=[_OLD_LABEL])

        result = revert_batch(db, applied.batch_id)

        vc = _vorbis(flac_with_tags)
        assert result.errors == []
        assert result.skipped_drift == []
        assert result.reverted == 1
        assert vc["organization"] == ["Test Label"]
        # The copy apply wrote under the written name stays; it reads the same.
        assert vc["label"] == ["Test Label"]
        assert read_tags(flac_with_tags).label == "Test Label"
        rows = ChangeRepo(db).get_by_batch(result.batch_id)
        assert [
            (c["field"], c["old_value"], c["new_value"], c["source"]) for c in rows
        ] == [("removed:organization", None, "Test Label", "revert")]

    def test_a_field_change_and_its_removal_revert_together(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(removals=[_OLD_LABEL], label="New Label")
        assert _vorbis(flac_with_tags)["label"] == ["New Label"]

        result = revert_batch(db, applied.batch_id)

        vc = _vorbis(flac_with_tags)
        assert result.reverted == 2
        assert vc["organization"] == ["Test Label"]
        assert vc["label"] == ["Test Label"]

    @pytest.mark.parametrize("force", [False, True])
    def test_a_file_that_holds_the_text_again_is_drift(
        self,
        db: sqlite3.Connection,
        labelled: Labelled,
        force: bool,
    ) -> None:
        old = labelled.old
        applied = labelled.apply(removals=[old])
        set_raw_values(labelled.path, old.name, ["Test Label"])

        result = revert_batch(db, applied.batch_id, force=force)

        assert result.skipped_drift == [(labelled.track_id, f"removed:{old.name}")]
        assert result.reverted == 0
        assert raw_values(labelled.path, old.name) == ["Test Label"]

    def test_several_values_under_one_key_come_back(
        self,
        db: sqlite3.Connection,
        labelled: Labelled,
    ) -> None:
        old = labelled.old
        set_raw_values(labelled.path, old.name, ["Test Label", "Second Label"])
        applied = labelled.apply(
            removals=[old, Removal(old.name, "Second Label")]
        )
        assert raw_values(labelled.path, old.name) is None
        removed = [
            (c["field"], c["old_value"])
            for c in ChangeRepo(db).get_by_batch(applied.batch_id)
        ]
        assert sorted(removed) == [
            (f"removed:{old.name}", "Second Label"),
            (f"removed:{old.name}", "Test Label"),
        ]

        result = revert_batch(db, applied.batch_id)

        assert result.reverted == 2
        assert sorted(raw_values(labelled.path, old.name) or []) == [
            "Second Label",
            "Test Label",
        ]

    def test_dry_run_writes_nothing_back(
        self,
        db: sqlite3.Connection,
        labelled: Labelled,
    ) -> None:
        applied = labelled.apply(removals=[labelled.old])
        file_bytes = labelled.path.read_bytes()

        result = revert_batch(db, applied.batch_id, dry_run=True)

        assert result.reverted == 1
        assert labelled.path.read_bytes() == file_bytes
        assert len(ChangeRepo(db).get_by_track(labelled.track_id)) == 1

    def test_a_different_text_under_the_name_is_not_drift(
        self,
        db: sqlite3.Connection,
        labelled: Labelled,
    ) -> None:
        old = labelled.old
        applied = labelled.apply(removals=[old])
        set_raw_values(labelled.path, old.name, ["Other Label"])

        result = revert_batch(db, applied.batch_id)

        assert result.skipped_drift == []
        assert result.reverted == 1
        assert raw_values(labelled.path, old.name) == ["Other Label", "Test Label"]

    def test_restores_are_logged_when_the_write_that_follows_fails(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        track_id: int,
        apply_change: Callable[..., ApplyResult],
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        applied = apply_change(removals=[_OLD_LABEL], title="New Title")

        def _fail(path: Path, tags: TrackTags, album_prefix: str | None) -> None:
            raise TagIOError("disk full")

        monkeypatch.setattr("crater.tags.revert.write_tags", _fail)

        result = revert_batch(db, applied.batch_id)

        assert result.errors == [
            f"{flac_with_tags.resolve()}: file write failed: disk full"
        ]
        assert result.reverted == 1
        assert _vorbis(flac_with_tags)["organization"] == ["Test Label"]
        rows = ChangeRepo(db).get_by_batch(result.batch_id)
        assert [
            (c["field"], c["old_value"], c["new_value"], c["source"]) for c in rows
        ] == [("removed:organization", None, "Test Label", "revert")]
        row = TrackRepo(db).get_by_id(track_id)
        assert row is not None
        assert row["title"] == "New Title"

        monkeypatch.undo()
        again = revert_batch(db, result.batch_id)

        assert again.errors == []
        assert "organization" not in _vorbis(flac_with_tags)
