"""Pins: list the Releases that carry a Track's Recording, pin one, unpin."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import mutagen
import mutagen.flac
import mutagen.id3
import mutagen.mp3
import pytest

from crater.db.repo import SourceCacheRepo, TrackRepo
from crater.tags.api import (
    apply_diff,
    forget_track,
    generate_diff,
    list_releases,
    pin_release,
    read_diff_csv,
    revert_batch,
    track_history,
    unpin_track,
    write_diff_csv,
)
from crater.tags.errors import CraterError, MBLookupError
from crater.tags.lookup import LookupConfig
from tests.conftest import _write_silent_flac
from tests.tags.conftest import _write_silent_mp3
from tests.tags.test_lookup import StubClient, _entry, _release, _search_match

# Invented Release IDs, named for where each lands in the list.
PROMO_ID = "11111111-1111-1111-1111-111111111111"
SINGLE_ID = "22222222-2222-2222-2222-222222222222"
REPRESS_ID = "33333333-3333-3333-3333-333333333333"
ALBUM_ID = "44444444-4444-4444-4444-444444444444"
UNDATED_ID = "55555555-5555-5555-5555-555555555555"
ELSEWHERE_ID = "66666666-6666-6666-6666-666666666666"
HEX_ID = "abcdef12-3456-4789-abcd-ef1234567890"

_PROMO = _release(PROMO_ID, "Promo Cut", "2001-01-01", status="Promotion")
_SINGLE = _release(
    SINGLE_ID, "Bright Single", "2002-03-04", label="Nimbus Records", catno="NIM-001"
)
# Same day as the single, so the ID decides the order; the pool meets it
# before the single, so the order cannot come from the input.
_REPRESS = _release(
    REPRESS_ID, "Bright Single Repress", "2002-03-04", label="Halyard", catno="HAL-9"
)
_ALBUM = _release(ALBUM_ID, "Vague Album", "2002", primary="Album")
_UNDATED = {
    **_release(
        UNDATED_ID,
        "Night Compilation",
        None,
        primary="Album",
        secondary=("Compilation",),
    ),
    "media": [{"format": '12" Vinyl'}, {"format": '12" Vinyl'}, {"format": "CD"}],
}
CFG = LookupConfig(fingerprint_enabled=False)


def _client(**overrides: object) -> StubClient:
    """The fixture FLAC matches rec-a; rec-b is the same Recording by name and
    length. Both carry the repress; only rec-b carries the single and the album."""
    kwargs: dict = {
        "search_matches": [
            _search_match(recording_id="rec-a"),
            _search_match(recording_id="rec-b", duration_s=2.0),
        ],
        "recordings": {
            "rec-a": _entry("rec-a", _UNDATED, _REPRESS, _PROMO),
            "rec-b": _entry("rec-b", _SINGLE, _REPRESS, _ALBUM),
        },
    }
    return StubClient(**(kwargs | overrides))  # type: ignore[arg-type]


def _track_id(db: sqlite3.Connection, path: Path) -> int:
    row = TrackRepo(db).get_by_path(path.resolve())
    assert row is not None
    return int(row["id"])


class TestListReleases:
    def test_releases_are_listed_once_by_date_then_id(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        listed = list_releases(db, track_id, client=_client(), lookup_cfg=CFG)

        assert listed is not None
        assert [(c.number, c.release_id) for c in listed] == [
            (1, PROMO_ID),
            (2, SINGLE_ID),
            (3, REPRESS_ID),
            (4, ALBUM_ID),
            (5, UNDATED_ID),
        ]

    def test_the_date_orders_the_list_before_the_id(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        early = _release(ELSEWHERE_ID, "Early Pressing", "1999-05-05")
        client = _client(
            search_matches=[_search_match(recording_id="rec-a")],
            recordings={"rec-a": _entry("rec-a", _SINGLE, early)},
        )

        listed = list_releases(db, track_id, client=client, lookup_cfg=CFG)

        assert listed is not None
        assert [c.release_id for c in listed] == [ELSEWHERE_ID, SINGLE_ID]

    def test_a_row_carries_the_release_columns(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        listed = list_releases(db, track_id, client=_client(), lookup_cfg=CFG)

        assert listed is not None
        single, undated = listed[1], listed[4]
        assert (
            single.date,
            single.format,
            single.label,
            single.catalog_number,
            single.type,
            single.status,
            single.country,
            single.title,
        ) == (
            "2002-03-04",
            "CD",
            "Nimbus Records",
            "NIM-001",
            "Single",
            "Official",
            "GB",
            "Bright Single",
        )
        assert undated.date is None
        assert undated.format == '12" Vinyl + CD'
        assert undated.label is None
        assert undated.catalog_number is None
        assert undated.type == "Album + Compilation"

    def test_the_earliest_and_the_not_official_releases_are_marked(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        no_status = _release(ELSEWHERE_ID, "Unlabelled Pressing", "2003", status=None)
        client = _client(
            search_matches=[_search_match(recording_id="rec-a")],
            recordings={
                "rec-a": _entry("rec-a", _PROMO, _SINGLE, _REPRESS, no_status),
            },
        )

        listed = list_releases(db, track_id, client=client, lookup_cfg=CFG)

        assert listed is not None
        assert [(c.release_id, c.marks) for c in listed] == [
            (PROMO_ID, ("not official",)),
            (SINGLE_ID, ("earliest",)),
            (REPRESS_ID, ()),
            (ELSEWHERE_ID, ("not official",)),
        ]

    @pytest.mark.parametrize("failing", ["search", "recording", "pooled recording"])
    def test_a_failed_musicbrainz_request_raises(
        self, db: sqlite3.Connection, track_id: int, failing: str
    ) -> None:
        down = MBLookupError("mb down")
        if failing == "search":
            client = _client(search_error=down)
        else:
            if failing == "pooled recording":
                SourceCacheRepo(db).put(
                    "mb-recording-rels", "rec-a", _entry("rec-a", _SINGLE)
                )
            client = _client(mb_error=down)

        with pytest.raises(MBLookupError):
            list_releases(db, track_id, client=client, lookup_cfg=CFG)

    def test_a_failed_fingerprint_lookup_raises(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        client = StubClient(fingerprint_error=MBLookupError("acoustid down"))
        cfg = LookupConfig(fingerprint_enabled=True)

        with pytest.raises(MBLookupError, match="acoustid down"):
            list_releases(db, track_id, client=client, lookup_cfg=cfg)

    def test_a_track_with_no_match_is_refused(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        with pytest.raises(
            CraterError, match=f"no MusicBrainz match for track {track_id}"
        ):
            list_releases(db, track_id, client=StubClient(), lookup_cfg=CFG)

    def test_a_missing_file_is_skipped(
        self, db: sqlite3.Connection, track_id: int, flac_with_tags: Path
    ) -> None:
        flac_with_tags.unlink()
        client = _client()

        assert list_releases(db, track_id, client=client, lookup_cfg=CFG) is None
        assert client.search_calls == 0


class TestPinTable:
    def test_the_pin_table_is_strict(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        with pytest.raises(sqlite3.IntegrityError, match="cannot store TEXT"):
            db.execute(
                "INSERT INTO pin (track_id, release_mbid, pinned_at) VALUES (?,?,?)",
                (track_id, "11111111-1111-1111-1111-111111111111", "yesterday"),
            )

    def test_a_pin_is_stored_ungrouped_with_the_time_pinned(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        start = int(time.time())

        pin_release(db, track_id, "3", client=_client(), lookup_cfg=CFG)

        row = db.execute("SELECT * FROM pin").fetchone()
        assert (row["track_id"], row["release_mbid"], row["grouped"]) == (
            track_id,
            REPRESS_ID,
            0,
        )
        assert start <= row["pinned_at"] <= int(time.time())


def _marks(db: sqlite3.Connection, track_id: int) -> dict[str, tuple[str, ...]]:
    listed = list_releases(db, track_id, client=_client(), lookup_cfg=CFG)
    assert listed is not None
    return {c.release_id: c.marks for c in listed}


class TestPin:
    @pytest.mark.parametrize(
        "value",
        [
            "3",
            REPRESS_ID,
            REPRESS_ID.upper(),
            f"https://musicbrainz.org/release/{REPRESS_ID}",
            f"https://beta.musicbrainz.org/release/{REPRESS_ID}/cover-art",
            f"https://musicbrainz.org/release/{REPRESS_ID}?x=1",
            f"https://musicbrainz.org/release/{REPRESS_ID}#frag",
        ],
        ids=[
            "number",
            "id",
            "upper-case-id",
            "address",
            "subdomain-address",
            "query",
            "fragment",
        ],
    )
    def test_a_release_is_pinned_by_number_id_or_address(
        self, db: sqlite3.Connection, track_id: int, value: str
    ) -> None:
        pinned = pin_release(db, track_id, value, client=_client(), lookup_cfg=CFG)

        assert pinned is not None
        assert (pinned.number, pinned.release_id) == (3, REPRESS_ID)
        assert pinned.title == "Bright Single Repress"
        assert pinned.marks == ("pinned",)
        assert _marks(db, track_id)[REPRESS_ID] == ("pinned",)

    @pytest.mark.parametrize(
        ("value", "message"),
        [
            ("0", "no release 0 in the list"),
            ("6", "no release 6 in the list"),
            (ELSEWHERE_ID, f"release {ELSEWHERE_ID} does not carry the recording"),
            ("not-a-release", "not a release number, ID or MusicBrainz address"),
            ("-1", "not a release number, ID or MusicBrainz address"),
            (f"https://example.org/release/{REPRESS_ID}", "not a release number"),
            (f"https://musicbrainz.org/recording/{REPRESS_ID}", "not a release number"),
            (f"musicbrainz.org/release/{REPRESS_ID}", "not a release number"),
            (f"http://musicbrainz.org/release/{REPRESS_ID}abc", "not a release number"),
            (f"ftp://musicbrainz.org/release/{REPRESS_ID}", "not a release number"),
        ],
    )
    def test_a_value_naming_no_listed_release_is_refused_and_nothing_is_stored(
        self, db: sqlite3.Connection, track_id: int, value: str, message: str
    ) -> None:
        with pytest.raises(CraterError, match=message):
            pin_release(db, track_id, value, client=_client(), lookup_cfg=CFG)

        assert all("pinned" not in m for m in _marks(db, track_id).values())

    @pytest.mark.parametrize(
        "value",
        [HEX_ID.upper(), f"https://musicbrainz.org/release/{HEX_ID.upper()}"],
        ids=["bare", "address"],
    )
    def test_an_upper_case_id_is_stored_lower_case(
        self, db: sqlite3.Connection, track_id: int, value: str
    ) -> None:
        hexed = _release(HEX_ID, "Lettered Pressing", "2002-03-04")
        client = _client(
            search_matches=[_search_match(recording_id="rec-a")],
            recordings={"rec-a": _entry("rec-a", hexed)},
        )

        pin_release(db, track_id, value, client=client, lookup_cfg=CFG)

        row = db.execute("SELECT release_mbid FROM pin").fetchone()
        assert row["release_mbid"] == HEX_ID

    @pytest.mark.parametrize("value", ["1", REPRESS_ID])
    def test_a_recording_on_no_release_is_refused(
        self, db: sqlite3.Connection, track_id: int, value: str
    ) -> None:
        client = _client(
            search_matches=[_search_match(recording_id="rec-a")],
            recordings={"rec-a": _entry("rec-a")},
        )

        with pytest.raises(
            CraterError, match=f"no release carries the recording of track {track_id}"
        ):
            pin_release(db, track_id, value, client=client, lookup_cfg=CFG)

        assert db.execute("SELECT count(*) FROM pin").fetchone()[0] == 0

    def test_a_new_pin_replaces_the_old_one(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        pin_release(db, track_id, "3", client=_client(), lookup_cfg=CFG)
        pin_release(db, track_id, ALBUM_ID, client=_client(), lookup_cfg=CFG)

        marks = _marks(db, track_id)
        assert marks[REPRESS_ID] == ()
        assert marks[ALBUM_ID] == ("pinned",)

    def test_a_missing_file_is_skipped_and_nothing_is_stored(
        self, db: sqlite3.Connection, track_id: int, flac_with_tags: Path
    ) -> None:
        held = flac_with_tags.read_bytes()
        flac_with_tags.unlink()

        assert pin_release(db, track_id, "3", client=_client(), lookup_cfg=CFG) is None

        flac_with_tags.write_bytes(held)
        assert all("pinned" not in m for m in _marks(db, track_id).values())

    def test_pinning_changes_no_file_and_logs_no_change(
        self, db: sqlite3.Connection, track_id: int, flac_with_tags: Path
    ) -> None:
        before = flac_with_tags.read_bytes()

        pin_release(db, track_id, "3", client=_client(), lookup_cfg=CFG)

        assert flac_with_tags.read_bytes() == before
        assert db.execute("SELECT count(*) FROM change").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM batch").fetchone()[0] == 0


class TestUnpin:
    def test_unpin_clears_the_pin(self, db: sqlite3.Connection, track_id: int) -> None:
        pin_release(db, track_id, "3", client=_client(), lookup_cfg=CFG)

        assert unpin_track(db, track_id) is True
        assert all("pinned" not in m for m in _marks(db, track_id).values())

    def test_unpinning_a_track_with_no_pin_is_not_an_error(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        assert unpin_track(db, track_id) is False

    def test_unpin_needs_no_file(
        self, db: sqlite3.Connection, track_id: int, flac_with_tags: Path
    ) -> None:
        pin_release(db, track_id, "3", client=_client(), lookup_cfg=CFG)
        flac_with_tags.unlink()

        assert unpin_track(db, track_id) is True


class TestDiffAfterPin:
    def test_the_pinned_release_supplies_the_release_fields(
        self, db: sqlite3.Connection, track_id: int, flac_with_tags: Path
    ) -> None:
        client = _client()
        pin_release(db, track_id, REPRESS_ID, client=client, lookup_cfg=CFG)

        [diff] = generate_diff(db, [flac_with_tags], client=client, lookup_cfg=CFG)

        assert diff.after["album"] == "Bright Single Repress"
        assert (
            diff.after["release_year"],
            diff.after["release_month"],
            diff.after["release_day"],
        ) == ("2002", "3", "4")
        assert diff.after["label"] == "Halyard"
        assert diff.after["catalog_number"] == "HAL-9"
        assert diff.after["release_mbid"] == REPRESS_ID
        assert diff.after["earliest_mbid"] == SINGLE_ID
        assert diff.after["recording_mbid"] == "rec-a"  # lowest ID carrying it
        assert "release: pinned" in diff.notes.split("; ")

    def test_a_not_official_release_can_be_pinned(
        self, db: sqlite3.Connection, track_id: int, flac_with_tags: Path
    ) -> None:
        client = _client()
        pin_release(db, track_id, PROMO_ID, client=client, lookup_cfg=CFG)

        [diff] = generate_diff(db, [flac_with_tags], client=client, lookup_cfg=CFG)

        assert diff.after["album"] == "Promo Cut"
        assert diff.after["release_mbid"] == PROMO_ID
        assert diff.after["earliest_mbid"] == SINGLE_ID
        assert "release: no official release" not in diff.notes

    def test_a_pinned_release_no_longer_listed_proposes_no_release(
        self, db: sqlite3.Connection, track_id: int, flac_with_tags: Path
    ) -> None:
        pin_release(db, track_id, ALBUM_ID, client=_client(), lookup_cfg=CFG)
        # MusicBrainz moves the album off this Recording.
        SourceCacheRepo(db).delete("mb-recording-rels", "rec-b")
        client = _client(
            recordings={
                "rec-a": _entry("rec-a", _UNDATED, _REPRESS, _PROMO),
                "rec-b": _entry("rec-b", _SINGLE, _REPRESS),
            }
        )

        [diff] = generate_diff(db, [flac_with_tags], client=client, lookup_cfg=CFG)

        assert diff.after["album"] == "Test Album"
        assert diff.after["label"] == "Test Label"
        assert diff.after["release_mbid"] is None
        assert diff.after["earliest_mbid"] == SINGLE_ID
        assert "release: pinned release not found" in diff.notes
        assert "release: no official release" not in diff.notes


def _dated_file(path: Path) -> Path:
    """The fixture artist and title, dated 2002-03-04."""
    if path.suffix == ".flac":
        return _write_silent_flac(
            path,
            {"artist": "Test Artist", "title": "Test Track", "date": "2002-03-04"},
        )
    _write_silent_mp3(path, {"artist": "Test Artist", "title": "Test Track"})
    audio = mutagen.mp3.MP3(path)
    assert audio.tags is not None
    audio.tags.add(mutagen.id3.TDRC(encoding=3, text=["2002-03-04"]))
    audio.save()
    return path


def _file_date(path: Path) -> str:
    if path.suffix == ".flac":
        return mutagen.flac.FLAC(path)["date"][0]
    return str(mutagen.mp3.MP3(path)["TDRC"].text[0])


class TestDateFromOneRelease:
    @pytest.mark.parametrize("name", ["dated.flac", "dated.mp3"])
    def test_a_year_only_release_clears_the_month_and_day_and_revert_restores_them(
        self, db: sqlite3.Connection, tmp_path: Path, name: str
    ) -> None:
        path = _dated_file(tmp_path / name)
        year_only = _release(ELSEWHERE_ID, "Year Album", "2004", primary="Album")
        duration = mutagen.File(path).info.length
        client = _client(
            search_matches=[_search_match(recording_id="rec-a", duration_s=duration)],
            recordings={"rec-a": _entry("rec-a", _SINGLE, year_only)},
        )
        generate_diff(db, [path])
        track_id = _track_id(db, path)
        pin_release(db, track_id, ELSEWHERE_ID, client=client, lookup_cfg=CFG)

        [diff] = generate_diff(db, [path], client=client, lookup_cfg=CFG)
        csv = tmp_path / "diff.csv"
        write_diff_csv([diff], csv)
        [read] = read_diff_csv(csv)
        applied = apply_diff(db, csv)

        assert (
            read.after["release_year"],
            read.after["release_month"],
            read.after["release_day"],
        ) == ("2004", None, None)
        assert _file_date(path) == "2004"
        row = TrackRepo(db).get_by_id(track_id)
        assert row is not None
        assert (row["release_year"], row["release_month"], row["release_day"]) == (
            2004,
            None,
            None,
        )
        changes = {
            (e.field, e.old_value, e.new_value)
            for e in track_history(db, track_id, batch_id=applied.batch_id)
        }
        assert {
            ("release_year", "2002", "2004"),
            ("release_month", "3", None),
            ("release_day", "4", None),
        } <= changes

        revert_batch(db, applied.batch_id)

        assert _file_date(path) == "2002-03-04"


def _apply(db: sqlite3.Connection, path: Path, tmp_path: Path, name: str) -> str:
    """Diff and apply `path`; returns the album written."""
    [diff] = generate_diff(db, [path], client=_client(), lookup_cfg=CFG)
    csv = tmp_path / f"{name}.csv"
    write_diff_csv([diff], csv)
    apply_diff(db, csv)
    album = diff.after["album"]
    assert album is not None
    return album


class TestPinAcrossApplies:
    def test_a_pin_brings_an_applied_track_back_and_unpin_returns_it_to_earliest(
        self,
        db: sqlite3.Connection,
        track_id: int,
        flac_with_tags: Path,
        tmp_path: Path,
    ) -> None:
        assert _apply(db, flac_with_tags, tmp_path, "first") == "Bright Single"
        assert generate_diff(db, [flac_with_tags], client=_client()) == []

        pin_release(db, track_id, ALBUM_ID, client=_client(), lookup_cfg=CFG)
        assert _apply(db, flac_with_tags, tmp_path, "pinned") == "Vague Album"
        assert _marks(db, track_id)[ALBUM_ID] == ("pinned",)  # survives the apply

        unpin_track(db, track_id)
        assert _apply(db, flac_with_tags, tmp_path, "unpinned") == "Bright Single"

    def test_unpinning_a_track_with_no_pin_leaves_it_reviewed(
        self,
        db: sqlite3.Connection,
        track_id: int,
        flac_with_tags: Path,
        tmp_path: Path,
    ) -> None:
        _apply(db, flac_with_tags, tmp_path, "first")

        unpin_track(db, track_id)

        assert generate_diff(db, [flac_with_tags], client=_client()) == []

    def test_forgetting_a_track_removes_its_pin(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        pin_release(db, track_id, "3", client=_client(), lookup_cfg=CFG)

        forget_track(db, track_id)

        assert db.execute("SELECT count(*) FROM pin").fetchone()[0] == 0
