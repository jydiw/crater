"""Pins: list the Releases that carry a Track's Recording, pin one, unpin."""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

import mutagen
import mutagen.flac
import mutagen.id3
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
from tests.tags.conftest import _write_silent_aiff, _write_silent_mp3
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
_ELSEWHERE = _release(ELSEWHERE_ID, "Elsewhere Pressing", "2005")
CFG = LookupConfig(fingerprint_enabled=False)


def _other(recording_id: str, title: str, *releases: dict) -> dict:
    """An entry under another title, so no search hit pools with it."""
    return {**_entry(recording_id, *releases), "title": title}


def _client(**overrides: object) -> StubClient:
    """The fixture FLAC matches rec-a; rec-b is the same Recording by name and
    length. Both carry the repress; only rec-b carries the single and the album.
    rec-c and rec-d are the Recordings of `_other_track`."""
    kwargs: dict = {
        "search_matches": [
            _search_match(recording_id="rec-a"),
            _search_match(recording_id="rec-b", duration_s=2.0),
        ],
        "recordings": {
            "rec-a": _entry("rec-a", _UNDATED, _REPRESS, _PROMO),
            "rec-b": _entry("rec-b", _SINGLE, _REPRESS, _ALBUM),
            "rec-c": _other("rec-c", "Second Track", _REPRESS, _SINGLE, _PROMO),
            "rec-d": _other("rec-d", "Third Track", _ALBUM, _REPRESS, _PROMO),
            "rec-e": _other("rec-e", "Fourth Track", _ELSEWHERE),
        },
    }
    return StubClient(**(kwargs | overrides))  # type: ignore[arg-type]


def _track_id(db: sqlite3.Connection, path: Path) -> int:
    row = TrackRepo(db).get_by_path(path.resolve())
    assert row is not None
    return int(row["id"])


def _other_track(
    db: sqlite3.Connection, tmp_path: Path, recording_id: str, name: str
) -> int:
    """A Track already identified as `recording_id`, so no search names it."""
    path = _write_silent_flac(
        tmp_path / f"{name}.flac", {"artist": "Test Artist", "title": name}
    )
    generate_diff(db, [path])
    other_id = _track_id(db, path)
    TrackRepo(db).update_tags(other_id, {"recording_mbid": recording_id})
    TrackRepo(db).set_mb_confidence(other_id, 0.95, recording_id)
    return other_id


class TestSharedList:
    def test_only_releases_carrying_every_track_are_listed_in_order(
        self, db: sqlite3.Connection, track_id: int, tmp_path: Path
    ) -> None:
        second = _other_track(db, tmp_path, "rec-c", "Second")
        third = _other_track(db, tmp_path, "rec-d", "Third")
        client = _client()

        two = list_releases(db, [track_id, second], client=client, lookup_cfg=CFG)
        three = list_releases(
            db, [track_id, second, third], client=client, lookup_cfg=CFG
        )

        assert two is not None and three is not None
        assert [(c.number, c.release_id, c.marks) for c in two] == [
            (1, PROMO_ID, ("not official",)),
            (2, SINGLE_ID, ("earliest",)),  # the Earliest release of both
            (3, REPRESS_ID, ()),
        ]
        assert [(c.number, c.release_id, c.marks) for c in three] == [
            (1, PROMO_ID, ("not official",)),
            (2, REPRESS_ID, ()),
        ]

    def test_a_mark_shows_only_when_it_holds_for_every_track(
        self, db: sqlite3.Connection, track_id: int, tmp_path: Path
    ) -> None:
        # The second Track's Earliest release is shared; the first's (the single)
        # is not.
        second = _other_track(db, tmp_path, "rec-c", "Second")
        client = _client(
            recordings={
                "rec-a": _entry("rec-a", _UNDATED, _REPRESS, _PROMO),
                "rec-b": _entry("rec-b", _SINGLE, _REPRESS, _ALBUM),
                "rec-c": _other("rec-c", "Second Track", _REPRESS, _ALBUM),
            }
        )

        def marks(ids: list[int]) -> dict[str, tuple[str, ...]]:
            listed = list_releases(db, ids, client=client, lookup_cfg=CFG)
            assert listed is not None
            return {c.release_id: c.marks for c in listed}

        assert "earliest" in marks([second])[REPRESS_ID]
        for ids in ([track_id, second], [second, track_id]):
            assert marks(ids) == {REPRESS_ID: (), ALBUM_ID: ()}

        pin_release(db, [second], REPRESS_ID, client=client, lookup_cfg=CFG)
        assert marks([track_id, second])[REPRESS_ID] == ()
        unpin_track(db, second)
        pin_release(db, [track_id], REPRESS_ID, client=client, lookup_cfg=CFG)
        assert marks([track_id, second])[REPRESS_ID] == ()
        pin_release(db, [second], REPRESS_ID, client=client, lookup_cfg=CFG)
        assert marks([track_id, second])[REPRESS_ID] == ("pinned",)


class TestListReleases:
    def test_releases_are_listed_once_by_date_then_id(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        listed = list_releases(db, [track_id], client=_client(), lookup_cfg=CFG)

        assert listed is not None
        assert [(c.number, c.release_id) for c in listed] == [
            (1, PROMO_ID),
            (2, SINGLE_ID),
            (3, REPRESS_ID),
            (4, ALBUM_ID),
            (5, UNDATED_ID),
        ]

    def test_an_entry_8_s_off_the_file_lists_its_releases(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        client = _client(
            search_matches=[
                _search_match(recording_id="rec-a"),
                _search_match(recording_id="rec-b", duration_s=9.0),
            ]
        )

        listed = list_releases(db, [track_id], client=client, lookup_cfg=CFG)

        assert listed is not None
        assert SINGLE_ID in [c.release_id for c in listed]

    def test_the_date_orders_the_list_before_the_id(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        early = _release(ELSEWHERE_ID, "Early Pressing", "1999-05-05")
        client = _client(
            search_matches=[_search_match(recording_id="rec-a")],
            recordings={"rec-a": _entry("rec-a", _SINGLE, early)},
        )

        listed = list_releases(db, [track_id], client=client, lookup_cfg=CFG)

        assert listed is not None
        assert [c.release_id for c in listed] == [ELSEWHERE_ID, SINGLE_ID]

    def test_a_row_carries_the_release_columns(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        listed = list_releases(db, [track_id], client=_client(), lookup_cfg=CFG)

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

        listed = list_releases(db, [track_id], client=client, lookup_cfg=CFG)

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
            list_releases(db, [track_id], client=client, lookup_cfg=CFG)

    def test_a_failed_fingerprint_lookup_raises(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        client = StubClient(fingerprint_error=MBLookupError("acoustid down"))
        cfg = LookupConfig(fingerprint_enabled=True)

        with pytest.raises(MBLookupError, match="acoustid down"):
            list_releases(db, [track_id], client=client, lookup_cfg=cfg)

    def test_a_track_with_no_match_is_refused(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        with pytest.raises(
            CraterError, match=f"no MusicBrainz match for track {track_id}"
        ):
            list_releases(db, [track_id], client=StubClient(), lookup_cfg=CFG)

    def test_a_missing_file_is_skipped(
        self, db: sqlite3.Connection, track_id: int, flac_with_tags: Path
    ) -> None:
        flac_with_tags.unlink()
        client = _client()

        assert list_releases(db, [track_id], client=client, lookup_cfg=CFG) is None
        assert client.search_calls == 0


def _pins(db: sqlite3.Connection) -> list[tuple[int, str, int]]:
    rows = db.execute("SELECT * FROM pin ORDER BY track_id").fetchall()
    return [(r["track_id"], r["release_mbid"], r["grouped"]) for r in rows]


class TestGroupPin:
    @pytest.mark.parametrize(
        "value",
        ["2", SINGLE_ID, f"https://musicbrainz.org/release/{SINGLE_ID}"],
        ids=["number", "id", "address"],
    )
    def test_every_named_track_is_pinned_as_a_group(
        self, db: sqlite3.Connection, track_id: int, tmp_path: Path, value: str
    ) -> None:
        second = _other_track(db, tmp_path, "rec-c", "Second")

        pinned = pin_release(
            db, [track_id, second], value, client=_client(), lookup_cfg=CFG
        )

        assert pinned is not None
        assert (pinned.number, pinned.release_id) == (2, SINGLE_ID)
        assert pinned.marks == ("earliest", "pinned")
        assert _pins(db) == [(track_id, SINGLE_ID, 1), (second, SINGLE_ID, 1)]

    def test_a_release_lacking_some_tracks_names_them_and_stores_nothing(
        self, db: sqlite3.Connection, track_id: int, tmp_path: Path
    ) -> None:
        second = _other_track(db, tmp_path, "rec-c", "Second")
        third = _other_track(db, tmp_path, "rec-d", "Third")

        with pytest.raises(CraterError) as refused:
            pin_release(
                db,
                [track_id, second, third],
                ALBUM_ID,
                client=_client(),
                lookup_cfg=CFG,
            )

        assert str(refused.value) == (
            f"release {ALBUM_ID} does not carry the recording of track {second}"
        )
        assert _pins(db) == []

    @pytest.mark.parametrize(
        ("recording_id", "value", "message"),
        [
            ("rec-c", "4", "no release 4 in the list for tracks {0}, {1} (1 to 3)"),
            ("rec-e", "1", "no release carries the recording of tracks {0}, {1}"),
            ("rec-x", "1", "no MusicBrainz match for track {1}"),
        ],
        ids=["number-outside-the-list", "empty-shared-list", "no-match"],
    )
    def test_a_group_pin_refused_otherwise_stores_nothing(
        self,
        db: sqlite3.Connection,
        track_id: int,
        tmp_path: Path,
        recording_id: str,
        value: str,
        message: str,
    ) -> None:
        second = _other_track(db, tmp_path, recording_id, "Second")
        if recording_id == "rec-x":
            # An untrusted ID makes the Track searched, and the search finds nothing.
            TrackRepo(db).set_mb_confidence(second, 0.1, recording_id)
            SourceCacheRepo(db).put("mb-search-100", "test artist|second", [])

        with pytest.raises(CraterError) as refused:
            pin_release(db, [track_id, second], value, client=_client(), lookup_cfg=CFG)

        assert str(refused.value) == message.format(track_id, second)
        assert _pins(db) == []

    def test_a_failed_request_for_any_track_stores_nothing(
        self, db: sqlite3.Connection, track_id: int, tmp_path: Path
    ) -> None:
        pin_release(db, [track_id], "2", client=_client(), lookup_cfg=CFG)
        second = _other_track(db, tmp_path, "rec-c", "Second")

        with pytest.raises(MBLookupError):
            pin_release(
                db,
                [track_id, second],
                "3",
                client=_client(mb_error=MBLookupError("mb down")),
                lookup_cfg=CFG,
            )

        assert _pins(db) == [(track_id, SINGLE_ID, 0)]

    def test_a_missing_file_is_skipped_and_the_rest_are_pinned_as_a_group(
        self,
        db: sqlite3.Connection,
        track_id: int,
        tmp_path: Path,
        flac_with_tags: Path,
    ) -> None:
        second = _other_track(db, tmp_path, "rec-c", "Second")
        third = _other_track(db, tmp_path, "rec-d", "Third")
        flac_with_tags.unlink()
        ids = [track_id, second, third]

        listed = list_releases(db, ids, client=_client(), lookup_cfg=CFG)
        pinned = pin_release(db, ids, REPRESS_ID, client=_client(), lookup_cfg=CFG)

        assert listed is not None
        assert [c.release_id for c in listed] == [PROMO_ID, REPRESS_ID]
        assert pinned is not None and pinned.release_id == REPRESS_ID
        assert _pins(db) == [(second, REPRESS_ID, 1), (third, REPRESS_ID, 1)]

    def test_every_missing_file_pins_nothing(
        self,
        db: sqlite3.Connection,
        track_id: int,
        tmp_path: Path,
        flac_with_tags: Path,
    ) -> None:
        flac_with_tags.unlink()

        assert (
            pin_release(db, [track_id, track_id], "1", client=_client(), lookup_cfg=CFG)
            is None
        )
        assert _pins(db) == []

    def test_a_track_named_twice_counts_once(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        twice = list_releases(
            db, [track_id, track_id], client=_client(), lookup_cfg=CFG
        )
        once = list_releases(db, [track_id], client=_client(), lookup_cfg=CFG)
        pinned = pin_release(
            db, [track_id, track_id], "3", client=_client(), lookup_cfg=CFG
        )

        assert twice == once
        assert pinned is not None and pinned.release_id == REPRESS_ID
        assert _pins(db) == [(track_id, REPRESS_ID, 0)]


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

        pin_release(db, [track_id], "3", client=_client(), lookup_cfg=CFG)

        row = db.execute("SELECT * FROM pin").fetchone()
        assert (row["track_id"], row["release_mbid"], row["grouped"]) == (
            track_id,
            REPRESS_ID,
            0,
        )
        assert start <= row["pinned_at"] <= int(time.time())


def _marks(db: sqlite3.Connection, track_id: int) -> dict[str, tuple[str, ...]]:
    listed = list_releases(db, [track_id], client=_client(), lookup_cfg=CFG)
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
        pinned = pin_release(db, [track_id], value, client=_client(), lookup_cfg=CFG)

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
            pin_release(db, [track_id], value, client=_client(), lookup_cfg=CFG)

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

        pin_release(db, [track_id], value, client=client, lookup_cfg=CFG)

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
            pin_release(db, [track_id], value, client=client, lookup_cfg=CFG)

        assert db.execute("SELECT count(*) FROM pin").fetchone()[0] == 0

    def test_a_new_pin_replaces_the_old_one(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        pin_release(db, [track_id], "3", client=_client(), lookup_cfg=CFG)
        pin_release(db, [track_id], ALBUM_ID, client=_client(), lookup_cfg=CFG)

        marks = _marks(db, track_id)
        assert marks[REPRESS_ID] == ()
        assert marks[ALBUM_ID] == ("pinned",)

    def test_a_missing_file_is_skipped_and_nothing_is_stored(
        self, db: sqlite3.Connection, track_id: int, flac_with_tags: Path
    ) -> None:
        held = flac_with_tags.read_bytes()
        flac_with_tags.unlink()

        assert (
            pin_release(db, [track_id], "3", client=_client(), lookup_cfg=CFG) is None
        )

        flac_with_tags.write_bytes(held)
        assert all("pinned" not in m for m in _marks(db, track_id).values())

    def test_pinning_changes_no_file_and_logs_no_change(
        self, db: sqlite3.Connection, track_id: int, flac_with_tags: Path
    ) -> None:
        before = flac_with_tags.read_bytes()

        pin_release(db, [track_id], "3", client=_client(), lookup_cfg=CFG)

        assert flac_with_tags.read_bytes() == before
        assert db.execute("SELECT count(*) FROM change").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM batch").fetchone()[0] == 0


class TestUnpin:
    def test_unpin_clears_the_pin(self, db: sqlite3.Connection, track_id: int) -> None:
        pin_release(db, [track_id], "3", client=_client(), lookup_cfg=CFG)

        assert unpin_track(db, track_id) is True
        assert all("pinned" not in m for m in _marks(db, track_id).values())

    def test_unpinning_a_track_with_no_pin_is_not_an_error(
        self, db: sqlite3.Connection, track_id: int
    ) -> None:
        assert unpin_track(db, track_id) is False

    def test_unpinning_one_track_of_a_group_leaves_the_others_grouped(
        self, db: sqlite3.Connection, track_id: int, tmp_path: Path
    ) -> None:
        second = _other_track(db, tmp_path, "rec-c", "Second")
        pin_release(db, [track_id, second], "2", client=_client(), lookup_cfg=CFG)

        assert unpin_track(db, track_id) is True
        assert _pins(db) == [(second, SINGLE_ID, 1)]

    def test_unpin_needs_no_file(
        self, db: sqlite3.Connection, track_id: int, flac_with_tags: Path
    ) -> None:
        pin_release(db, [track_id], "3", client=_client(), lookup_cfg=CFG)
        flac_with_tags.unlink()

        assert unpin_track(db, track_id) is True


class TestDiffAfterPin:
    def test_the_pinned_release_supplies_the_release_fields(
        self, db: sqlite3.Connection, track_id: int, flac_with_tags: Path
    ) -> None:
        client = _client()
        pin_release(db, [track_id], REPRESS_ID, client=client, lookup_cfg=CFG)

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
        pin_release(db, [track_id], PROMO_ID, client=client, lookup_cfg=CFG)

        [diff] = generate_diff(db, [flac_with_tags], client=client, lookup_cfg=CFG)

        assert diff.after["album"] == "Promo Cut"
        assert diff.after["release_mbid"] == PROMO_ID
        assert diff.after["earliest_mbid"] == SINGLE_ID
        assert "release: no official release" not in diff.notes

    def test_a_pinned_release_no_longer_listed_proposes_no_release(
        self, db: sqlite3.Connection, track_id: int, flac_with_tags: Path
    ) -> None:
        pin_release(db, [track_id], ALBUM_ID, client=_client(), lookup_cfg=CFG)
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


def _track_list(*media: list[tuple[int, str, int | None]]) -> dict:
    """The single's track list: per medium, (position, recording ID, length in
    ms) for each track."""
    return {
        "id": SINGLE_ID,
        "title": "Bright Single",
        "artist-credit": [
            {"name": "Nimbus Choir", "joinphrase": " & "},
            {"name": "Halyard Band"},
        ],
        "media": [
            {
                "position": disc,
                "format": "CD",
                "tracks": [
                    {
                        "position": position,
                        "number": str(position),
                        "length": length,
                        "recording": {"id": recording_id, "length": None},
                    }
                    for position, recording_id, length in tracks
                ],
            }
            for disc, tracks in enumerate(media, 1)
        ],
    }


# The fixture FLAC is 1 s long; rec-b carries the single, rec-a is matched.
_SINGLE_TRACKS = _track_list([(1, "rec-z", 1000)], [(5, "rec-b", 1000)])


def _group_diff(
    db: sqlite3.Connection,
    track_id: int,
    tmp_path: Path,
    path: Path,
    track_list: dict = _SINGLE_TRACKS,
) -> tuple[dict[str, str | None], StubClient]:
    """Pin the Track and another to the single as a group; diff the Track."""
    client = _client(releases={SINGLE_ID: track_list})
    second = _other_track(db, tmp_path, "rec-c", "Second")
    pin_release(db, [track_id, second], SINGLE_ID, client=client, lookup_cfg=CFG)
    [diff] = generate_diff(db, [path], client=client, lookup_cfg=CFG)
    return diff.after, client


class TestDiffAfterGroupPin:
    def test_the_release_supplies_track_number_disc_number_and_album_artist(
        self,
        db: sqlite3.Connection,
        track_id: int,
        tmp_path: Path,
        flac_with_tags: Path,
    ) -> None:
        after, _ = _group_diff(db, track_id, tmp_path, flac_with_tags)

        assert (after["track_no"], after["disc_no"], after["album_artist"]) == (
            "5",
            "2",
            "Nimbus Choir & Halyard Band",
        )

    @pytest.mark.parametrize("pinned", [False, True], ids=["unpinned", "plain-pin"])
    def test_a_track_not_group_pinned_gets_none_of_the_three_and_no_request(
        self,
        db: sqlite3.Connection,
        track_id: int,
        flac_with_tags: Path,
        pinned: bool,
    ) -> None:
        client = _client(releases={SINGLE_ID: _SINGLE_TRACKS})
        if pinned:
            pin_release(db, [track_id], SINGLE_ID, client=client, lookup_cfg=CFG)

        [diff] = generate_diff(db, [flac_with_tags], client=client, lookup_cfg=CFG)

        assert diff.after["release_mbid"] == SINGLE_ID
        assert (
            diff.after["track_no"],
            diff.after["disc_no"],
            diff.after["album_artist"],
        ) == ("3", None, None)
        assert client.release_calls == 0

    @pytest.mark.parametrize(
        ("lengths", "expected"),
        # None within 3 s proposes neither number: the file keeps its own.
        [((5000, 2000, 1500), ("4", "2")), ((5000, 9000, 4500), ("3", None))],
        ids=["first-within-3s", "none-within-3s"],
    )
    def test_a_recording_twice_on_the_release_takes_the_first_within_3_s(
        self,
        db: sqlite3.Connection,
        track_id: int,
        tmp_path: Path,
        flac_with_tags: Path,
        lengths: tuple[int, int, int],
        expected: tuple[str | None, str | None],
    ) -> None:
        first, second, third = lengths
        track_list = _track_list(
            [(1, "rec-b", first)], [(4, "rec-a", second), (6, "rec-b", third)]
        )

        after, _ = _group_diff(db, track_id, tmp_path, flac_with_tags, track_list)

        assert (after["track_no"], after["disc_no"]) == expected
        assert after["album_artist"] == "Nimbus Choir & Halyard Band"

    def test_a_track_with_no_length_takes_its_recordings_length(
        self,
        db: sqlite3.Connection,
        track_id: int,
        tmp_path: Path,
        flac_with_tags: Path,
    ) -> None:
        track_list = _track_list([(1, "rec-b", 9000), (2, "rec-b", None)])
        track_list["media"][0]["tracks"][1]["recording"]["length"] = 1000

        after, _ = _group_diff(db, track_id, tmp_path, flac_with_tags, track_list)

        assert (after["track_no"], after["disc_no"]) == ("2", "1")

    def test_a_duplicate_with_no_length_is_passed_over(
        self,
        db: sqlite3.Connection,
        track_id: int,
        tmp_path: Path,
        flac_with_tags: Path,
    ) -> None:
        track_list = _track_list([(1, "rec-b", None), (2, "rec-b", 1000)])

        after, _ = _group_diff(db, track_id, tmp_path, flac_with_tags, track_list)

        assert (after["track_no"], after["disc_no"]) == ("2", "1")

    def test_the_track_number_is_the_position_not_the_printed_number(
        self,
        db: sqlite3.Connection,
        track_id: int,
        tmp_path: Path,
        flac_with_tags: Path,
    ) -> None:
        track_list = _track_list([(2, "rec-b", 1000)])
        track_list["media"][0]["tracks"][0]["number"] = "A2"

        after, _ = _group_diff(db, track_id, tmp_path, flac_with_tags, track_list)

        assert after["track_no"] == "2"

    def test_a_group_pinned_release_no_longer_listed_proposes_none_of_the_three(
        self,
        db: sqlite3.Connection,
        track_id: int,
        tmp_path: Path,
        flac_with_tags: Path,
    ) -> None:
        second = _other_track(db, tmp_path, "rec-c", "Second")
        pin_release(db, [track_id, second], SINGLE_ID, client=_client(), lookup_cfg=CFG)
        # MusicBrainz moves the single off this Recording.
        SourceCacheRepo(db).delete("mb-recording-rels", "rec-b")
        client = _client(
            recordings={
                "rec-a": _entry("rec-a", _UNDATED, _REPRESS, _PROMO),
                "rec-b": _entry("rec-b", _REPRESS, _ALBUM),
            },
            releases={SINGLE_ID: _SINGLE_TRACKS},
        )

        [diff] = generate_diff(db, [flac_with_tags], client=client, lookup_cfg=CFG)

        assert "release: pinned release not found" in diff.notes
        assert (
            diff.after["track_no"],
            diff.after["disc_no"],
            diff.after["album_artist"],
        ) == ("3", None, None)
        assert client.release_calls == 0

    def test_the_track_list_is_cached(
        self,
        db: sqlite3.Connection,
        track_id: int,
        tmp_path: Path,
        flac_with_tags: Path,
    ) -> None:
        _, client = _group_diff(db, track_id, tmp_path, flac_with_tags)

        [again] = generate_diff(db, [flac_with_tags], client=client, lookup_cfg=CFG)

        assert client.release_calls == 1
        assert again.after["track_no"] == "5"

    def test_a_failed_release_request_skips_the_track(
        self,
        db: sqlite3.Connection,
        track_id: int,
        tmp_path: Path,
        flac_with_tags: Path,
    ) -> None:
        second = _other_track(db, tmp_path, "rec-c", "Second")
        client = _client()  # no track list: every release request fails
        pin_release(db, [track_id, second], SINGLE_ID, client=client, lookup_cfg=CFG)

        assert generate_diff(db, [flac_with_tags], client=client, lookup_cfg=CFG) == []
        assert client.release_calls == 1


def _dated_file(path: Path) -> Path:
    """The fixture artist and title, dated 2002-03-04."""
    if path.suffix == ".flac":
        return _write_silent_flac(
            path,
            {"artist": "Test Artist", "title": "Test Track", "date": "2002-03-04"},
        )
    write = _write_silent_mp3 if path.suffix == ".mp3" else _write_silent_aiff
    write(path, {"artist": "Test Artist", "title": "Test Track"})
    audio = mutagen.File(path)
    assert audio.tags is not None
    audio.tags.add(mutagen.id3.TDRC(encoding=3, text=["2002-03-04"]))
    audio.save()
    return path


def _file_date(path: Path) -> str:
    if path.suffix == ".flac":
        return mutagen.flac.FLAC(path)["date"][0]
    return str(mutagen.File(path)["TDRC"].text[0])


class TestDateFromOneRelease:
    @pytest.mark.parametrize("name", ["dated.flac", "dated.mp3", "dated.aiff"])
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
        pin_release(db, [track_id], ELSEWHERE_ID, client=client, lookup_cfg=CFG)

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


def _numbered_file(path: Path) -> Path:
    """The fixture artist and title on track 3 of disc 1 by Old Artist."""
    if path.suffix == ".flac":
        return _write_silent_flac(
            path,
            {
                "artist": "Test Artist",
                "title": "Test Track",
                "tracknumber": "3",
                "discnumber": "1",
                "albumartist": "Old Artist",
            },
        )
    write = _write_silent_mp3 if path.suffix == ".mp3" else _write_silent_aiff
    write(path, {"artist": "Test Artist", "title": "Test Track", "tracknumber": "3"})
    audio = mutagen.File(path)
    assert audio.tags is not None
    audio.tags.add(mutagen.id3.TPOS(encoding=3, text=["1"]))
    audio.tags.add(mutagen.id3.TPE2(encoding=3, text=["Old Artist"]))
    audio.save()
    return path


def _file_numbers(path: Path) -> tuple[str, str, str]:
    """Track number, disc number and album artist, as the file holds them."""
    if path.suffix == ".flac":
        tags = mutagen.flac.FLAC(path)
        return (tags["tracknumber"][0], tags["discnumber"][0], tags["albumartist"][0])
    tags = mutagen.File(path)
    return (str(tags["TRCK"]), str(tags["TPOS"]), str(tags["TPE2"]))


class TestGroupPinAcrossApply:
    @pytest.mark.parametrize("name", ["grouped.flac", "grouped.mp3", "grouped.aiff"])
    def test_the_three_fields_are_written_and_revert_restores_them(
        self, db: sqlite3.Connection, tmp_path: Path, name: str
    ) -> None:
        path = _numbered_file(tmp_path / name)
        duration = mutagen.File(path).info.length
        client = _client(
            search_matches=[_search_match(recording_id="rec-a", duration_s=duration)],
            recordings={
                "rec-a": _entry("rec-a", _SINGLE),
                "rec-c": _other("rec-c", "Second Track", _SINGLE),
            },
            releases={
                SINGLE_ID: _track_list([(1, "rec-z", None)], [(5, "rec-a", None)])
            },
        )
        generate_diff(db, [path])
        track_id = _track_id(db, path)
        second = _other_track(db, tmp_path, "rec-c", "Second")
        pin_release(db, [track_id, second], "1", client=client, lookup_cfg=CFG)

        [diff] = generate_diff(db, [path], client=client, lookup_cfg=CFG)
        csv = tmp_path / "diff.csv"
        write_diff_csv([diff], csv)
        applied = apply_diff(db, csv)

        assert _file_numbers(path) == ("5", "2", "Nimbus Choir & Halyard Band")

        revert_batch(db, applied.batch_id)

        assert _file_numbers(path) == ("3", "1", "Old Artist")


def _apply(db: sqlite3.Connection, path: Path, tmp_path: Path, name: str) -> str:
    """Diff and apply `path`; returns the album written."""
    [diff] = generate_diff(db, [path], client=_client(), lookup_cfg=CFG)
    diff.decision = "accept"  # the 1996 file moves to a 2002 Release; accepted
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

        pin_release(db, [track_id], ALBUM_ID, client=_client(), lookup_cfg=CFG)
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
        pin_release(db, [track_id], "3", client=_client(), lookup_cfg=CFG)

        forget_track(db, track_id)

        assert db.execute("SELECT count(*) FROM pin").fetchone()[0] == 0


_LATER = "release: later than the file's year"


def _file_of_year(tmp_path: Path, date: str | None) -> Path:
    """The fixture artist and title, 1 s long, dated `date` or undated."""
    tags = {"artist": "Test Artist", "title": "Test Track"}
    if date is not None:
        tags["date"] = date
    return _write_silent_flac(tmp_path / "year.flac", tags)


class TestLaterYearHold:
    """The Earliest release, Bright Single, is dated 2002."""

    @pytest.mark.parametrize("score", [1.0, 0.8])
    def test_a_release_later_than_the_files_year_is_held_for_review(
        self, db: sqlite3.Connection, flac_with_tags: Path, score: float
    ) -> None:
        client = _client(
            search_matches=[
                _search_match(score=score, recording_id="rec-a"),
                _search_match(score=score, recording_id="rec-b", duration_s=2.0),
            ]
        )

        [diff] = generate_diff(db, [flac_with_tags], client=client, lookup_cfg=CFG)

        assert diff.before["release_year"] == "1996"
        assert diff.decision == "review"

    def test_the_notes_say_why(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        [diff] = generate_diff(db, [flac_with_tags], client=_client(), lookup_cfg=CFG)

        assert _LATER in diff.notes.split("; ")

    def test_the_fields_are_still_proposed(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        [diff] = generate_diff(db, [flac_with_tags], client=_client(), lookup_cfg=CFG)

        assert diff.after["album"] == "Bright Single"
        assert diff.after["release_year"] == "2002"
        assert diff.after["release_mbid"] == SINGLE_ID

    def test_a_pinned_release_is_exempt(
        self, db: sqlite3.Connection, track_id: int, flac_with_tags: Path
    ) -> None:
        client = _client()
        pin_release(db, [track_id], REPRESS_ID, client=client, lookup_cfg=CFG)

        [diff] = generate_diff(db, [flac_with_tags], client=client, lookup_cfg=CFG)

        assert diff.after["release_year"] == "2002"
        assert diff.decision == "accept"
        assert _LATER not in diff.notes

    def test_a_group_pinned_release_is_exempt(
        self,
        db: sqlite3.Connection,
        track_id: int,
        tmp_path: Path,
        flac_with_tags: Path,
    ) -> None:
        client = _client(releases={SINGLE_ID: _SINGLE_TRACKS})
        second = _other_track(db, tmp_path, "rec-c", "Second")
        pin_release(db, [track_id, second], SINGLE_ID, client=client, lookup_cfg=CFG)

        [diff] = generate_diff(db, [flac_with_tags], client=client, lookup_cfg=CFG)

        assert diff.after["release_year"] == "2002"
        assert diff.decision == "accept"
        assert _LATER not in diff.notes

    @pytest.mark.parametrize(
        "date",
        [None, "2002", "2002-12-31", "2005"],
        ids=["none", "same", "same-later-day", "earlier"],
    )
    def test_no_year_or_a_year_not_earlier_is_unaffected(
        self, db: sqlite3.Connection, tmp_path: Path, date: str | None
    ) -> None:
        path = _file_of_year(tmp_path, date)

        [diff] = generate_diff(db, [path], client=_client(), lookup_cfg=CFG)

        assert diff.after["release_year"] == "2002"
        assert diff.decision == "accept"
        assert _LATER not in diff.notes
