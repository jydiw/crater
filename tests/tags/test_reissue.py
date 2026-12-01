"""Reissues: a Track whose own tags name a remaster or reissue waits for a pin."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import mutagen.flac
import pytest

from crater.tags.api import (
    apply_diff,
    generate_diff,
    pin_release,
    read_diff_csv,
    unpin_track,
    write_diff_csv,
)
from tests.conftest import _write_silent_flac
from tests.tags.test_lookup import (
    StubClient,
    StubSource,
    StubStager,
    _entry,
    _release,
    _search_match,
)
from tests.tags.test_pins import CFG, REPRESS_ID, _client, _track_id

HOLD_NOTE = "release: held as a reissue, needs a pin"


@pytest.fixture()
def reissue(tmp_path: Path) -> Path:
    """The fixture FLAC's tags, on an album that names a remaster."""
    return _write_silent_flac(
        tmp_path / "reissue.flac",
        tags={
            "title": "Test Track",
            "artist": "Test Artist",
            "album": "Test Album (2009 Remastered)",
            "date": "1996-09-23",
            "organization": "Test Label",
        },
    )


class TestHeld:
    def test_an_unpinned_reissue_proposes_nothing_and_asks_nothing(
        self, db: sqlite3.Connection, reissue: Path, tmp_path: Path
    ) -> None:
        generate_diff(db, [reissue])
        client = _client()
        deezer = StubSource("deezer", {"genre": "House"})
        stager = StubStager(tmp_path / "unused.png")

        [diff] = generate_diff(
            db,
            [reissue],
            client=client,
            lookup_cfg=CFG,
            enrichers={"deezer": deezer},
            art_stager=stager,  # type: ignore[arg-type]
        )

        assert diff.after == diff.before
        assert diff.before["album"] == "Test Album (2009 Remastered)"
        assert diff.notes == HOLD_NOTE
        assert diff.art is None
        assert diff.sources == {}
        assert diff.removals == []
        assert (diff.decision, diff.confidence) == ("review", "review")
        assert (
            client.search_calls,
            client.mb_calls,
            client.fingerprint_calls,
            client.release_calls,
        ) == (0, 0, 0, 0)
        assert deezer.calls == 0
        assert stager.asked == []

    def test_a_stamp_in_a_comment_is_still_removed_and_survives_the_csv(
        self, db: sqlite3.Connection, reissue: Path, tmp_path: Path
    ) -> None:
        audio = mutagen.flac.FLAC(reissue)
        assert audio.tags is not None
        audio.tags["comment"] = ["www.promo.example.net", "Dm - 7A"]
        audio.save()
        generate_diff(db, [reissue])

        [diff] = generate_diff(db, [reissue], client=_client(), lookup_cfg=CFG)
        csv = tmp_path / "held.csv"
        write_diff_csv([diff], csv)
        [read] = read_diff_csv(csv)

        assert diff.notes == f"{HOLD_NOTE}; comment: web address"
        assert [(r.name, r.text) for r in diff.removals] == [
            ("comment", "www.promo.example.net")
        ]
        assert read.after == read.before
        assert read.removals == diff.removals
        assert read.notes == diff.notes

    def test_the_held_row_comes_back_on_the_next_diff_and_after_an_apply(
        self, db: sqlite3.Connection, reissue: Path, tmp_path: Path
    ) -> None:
        generate_diff(db, [reissue])
        [first] = generate_diff(db, [reissue], client=_client(), lookup_cfg=CFG)
        csv = tmp_path / "held.csv"
        write_diff_csv([first], csv)
        apply_diff(db, csv)

        [again] = generate_diff(db, [reissue], client=_client(), lookup_cfg=CFG)

        assert again.notes == HOLD_NOTE
        assert again.after == again.before


class TestDetection:
    def test_the_file_is_read_not_the_track_row(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        generate_diff(db, [flac_with_tags])
        audio = mutagen.flac.FLAC(flac_with_tags)
        assert audio.tags is not None
        audio.tags["title"] = ["Test Track (Anniversary Mix)"]
        audio.save()

        [diff] = generate_diff(db, [flac_with_tags], client=_client(), lookup_cfg=CFG)

        assert diff.notes == HOLD_NOTE

    def test_a_source_title_naming_a_remaster_does_not_hold_the_track(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        generate_diff(db, [flac_with_tags])
        single = _release(REPRESS_ID, "Bright Single (Remastered)", "2002-03-04")
        client = StubClient(
            search_matches=[_search_match(recording_id="rec-a")],
            recordings={
                "rec-a": {
                    **_entry("rec-a", single),
                    "title": "Test Track (Remastered)",
                }
            },
        )

        [diff] = generate_diff(db, [flac_with_tags], client=client, lookup_cfg=CFG)

        assert diff.after["title"] == "Test Track (Remastered)"
        assert diff.after["album"] == "Bright Single (Remastered)"
        assert HOLD_NOTE not in diff.notes
        assert client.search_calls > 0

    def test_a_track_that_is_not_a_reissue_is_tagged_from_the_earliest_release(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        generate_diff(db, [flac_with_tags])

        [diff] = generate_diff(db, [flac_with_tags], client=_client(), lookup_cfg=CFG)

        assert diff.after["album"] == "Bright Single"
        assert HOLD_NOTE not in diff.notes


class TestPinnedReissue:
    def test_a_pinned_reissue_is_tagged_from_its_pin(
        self, db: sqlite3.Connection, reissue: Path
    ) -> None:
        generate_diff(db, [reissue])
        pin_release(
            db, [_track_id(db, reissue)], REPRESS_ID, client=_client(), lookup_cfg=CFG
        )

        [diff] = generate_diff(db, [reissue], client=_client(), lookup_cfg=CFG)

        assert diff.after["album"] == "Bright Single Repress"
        assert (
            diff.after["release_year"],
            diff.after["release_month"],
            diff.after["release_day"],
        ) == ("2002", "3", "4")
        assert diff.after["label"] == "Halyard"
        assert diff.after["release_mbid"] == REPRESS_ID
        assert "release: pinned" in diff.notes.split("; ")
        assert HOLD_NOTE not in diff.notes

    def test_unpinning_a_reissue_holds_it_again(
        self, db: sqlite3.Connection, reissue: Path
    ) -> None:
        generate_diff(db, [reissue])
        track_id = _track_id(db, reissue)
        pin_release(db, [track_id], REPRESS_ID, client=_client(), lookup_cfg=CFG)

        unpin_track(db, track_id)
        [diff] = generate_diff(db, [reissue], client=_client(), lookup_cfg=CFG)

        assert diff.notes == HOLD_NOTE
        assert diff.after == diff.before
