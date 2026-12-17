"""Tests for generate_diff (registration) and CSV read/write round-trip."""

import csv
import sqlite3
from pathlib import Path

import mutagen.flac
import pytest

from crater.db.repo import ChangeRepo, TrackRepo
from crater.tags.api import (
    apply_diff,
    generate_diff,
    pin_release,
    read_diff_csv,
    revert_batch,
    write_diff_csv,
)
from crater.tags.art import (
    CAA_RELEASE,
    CAA_RELEASE_GROUP,
    ArtBlob,
    ArtStager,
    CaaArtSource,
    CaaDigitalArtSource,
    CaaReleaseArtSource,
    embed_art,
    read_art,
)
from crater.tags.errors import MBLookupError
from crater.tags.io import read_tags
from crater.tags.lookup import AcoustIdMatch, LookupConfig
from crater.tags.models import TAGGABLE_FIELDS, ArtChange, Removal, TrackDiff
from crater.tags.ratelimit import RateLimiter
from crater.tags.values import current_str
from tests.conftest import _write_silent_flac
from tests.tags.conftest import set_raw_values
from tests.tags.test_art import (
    DEEZER_CANDIDATE,
    DEEZER_COVER,
    JPEG_A,
    PNG_A,
    PNG_B,
    StubArtSource,
    add_second_picture,
    png_of_width,
)
from tests.tags.test_art import FakeFetch as FakeArtFetch
from tests.tags.test_lookup import StubClient, _already_tagged_recording, _release


# ---------------------------------------------------------------------------
# Registration (the side-effect of generate_diff)
# ---------------------------------------------------------------------------


class TestRegistration:
    def test_new_track_inserted_into_db(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        generate_diff(db, [flac_with_tags])
        assert TrackRepo(db).get_by_path(flac_with_tags) is not None

    def test_file_tags_populated_on_first_insert(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        generate_diff(db, [flac_with_tags])
        row = TrackRepo(db).get_by_path(flac_with_tags)
        assert row is not None
        assert row["title"] == "Test Track"
        assert row["artist"] == "Test Artist"
        assert row["release_year"] == 1996
        assert row["release_month"] == 9
        assert row["release_day"] == 23
        assert row["track_no"] == 3
        assert row["bpm"] == pytest.approx(120.0)

    def test_existing_track_not_overwritten(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        generate_diff(db, [flac_with_tags])
        track = TrackRepo(db).get_by_path(flac_with_tags)
        assert track is not None
        # Manually clobber a field in the DB
        TrackRepo(db).update_tags(track["id"], {"title": "Manually Set"})

        # Second diff should leave the existing row intact
        generate_diff(db, [flac_with_tags])
        row = TrackRepo(db).get_by_path(flac_with_tags)
        assert row is not None
        assert row["title"] == "Manually Set"

    def test_missing_file_skipped(self, db: sqlite3.Connection, tmp_path: Path) -> None:
        ghost = tmp_path / "ghost.flac"
        generate_diff(db, [ghost])
        assert TrackRepo(db).list_all() == []

    def test_no_diff_rows_returned(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        # MB lookup not yet wired — always empty
        diffs = generate_diff(db, [flac_with_tags])
        assert diffs == []


# ---------------------------------------------------------------------------
# CSV write/read round-trip (independent of generate_diff)
# ---------------------------------------------------------------------------


def _make_diff(track_id: int, path: Path, **after_overrides: str | None) -> TrackDiff:
    """Build a TrackDiff simulating an MB proposal."""
    before: dict[str, str | None] = {f: None for f in TAGGABLE_FIELDS}
    after = dict(before)
    after.update(after_overrides)
    return TrackDiff(
        track_id=track_id,
        path=path,
        decision="accept",
        confidence="high",
        before=before,
        after=after,
    )


class TestCsvRoundtrip:
    def test_write_and_read_preserves_fields(
        self, db: sqlite3.Connection, flac_with_tags: Path, tmp_path: Path
    ) -> None:
        diff = _make_diff(1, flac_with_tags, title="MB Title", artist="MB Artist")
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)
        loaded = read_diff_csv(out)

        assert len(loaded) == 1
        assert loaded[0].track_id == 1
        assert loaded[0].after["title"] == "MB Title"
        assert loaded[0].after["artist"] == "MB Artist"
        assert loaded[0].decision == "accept"
        assert loaded[0].confidence == "high"

    def test_csv_has_a_before_and_an_after_row_per_track(
        self, db: sqlite3.Connection, flac_with_tags: Path, tmp_path: Path
    ) -> None:
        diff = _make_diff(1, flac_with_tags, title="X")
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)

        with out.open(newline="") as f:
            rows = list(csv.DictReader(f))
        assert len(rows) == 3
        assert rows[0]["row_kind"] == "before"
        assert rows[1]["row_kind"] == "after"
        assert rows[2]["row_kind"] == "proposed"

    def test_decision_only_on_after_row(
        self, db: sqlite3.Connection, flac_with_tags: Path, tmp_path: Path
    ) -> None:
        diff = _make_diff(1, flac_with_tags, title="X")
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)

        with out.open(newline="") as f:
            rows = list(csv.DictReader(f))
        assert rows[0]["decision"] == ""
        assert rows[1]["decision"] == "accept"

    def test_csv_headers_include_all_field_columns(
        self, tmp_path: Path, flac_with_tags: Path
    ) -> None:
        diff = _make_diff(1, flac_with_tags)
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)

        with out.open(newline="") as f:
            headers = csv.DictReader(f).fieldnames
        assert headers is not None
        for col in (
            "track_id",
            "path",
            "row_kind",
            "decision",
            "confidence",
            "notes",
            "title",
            "artist",
            "bpm",
            "recording_mbid",
        ):
            assert col in headers

    def test_before_values_preserved_on_read(
        self, tmp_path: Path, flac_with_tags: Path
    ) -> None:
        before = {f: None for f in TAGGABLE_FIELDS}
        before["title"] = "Old Title"
        after = dict(before)
        after["title"] = "New Title"
        diff = TrackDiff(
            track_id=1,
            path=flac_with_tags,
            decision="accept",
            confidence="high",
            before=before,
            after=after,
        )
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)
        loaded = read_diff_csv(out)

        assert loaded[0].before["title"] == "Old Title"
        assert loaded[0].after["title"] == "New Title"

    def test_reject_decision_round_trips(
        self, tmp_path: Path, flac_with_tags: Path
    ) -> None:
        diff = _make_diff(1, flac_with_tags, title="X")
        diff.decision = "reject"
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)
        loaded = read_diff_csv(out)
        assert loaded[0].decision == "reject"

    def test_no_source_row_when_provenance_is_empty(
        self, tmp_path: Path, flac_with_tags: Path
    ) -> None:
        diff = _make_diff(1, flac_with_tags, title="X")
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)

        with out.open(newline="") as f:
            rows = list(csv.DictReader(f))
        assert [r["row_kind"] for r in rows] == ["before", "after", "proposed"]

    def test_source_row_names_the_winner_per_field(
        self, tmp_path: Path, flac_with_tags: Path
    ) -> None:
        diff = _make_diff(1, flac_with_tags, title="X", genre="House")
        diff.sources = {"title": "musicbrainz", "genre": "deezer"}
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)

        with out.open(newline="") as f:
            rows = list(csv.DictReader(f))
        assert [r["row_kind"] for r in rows] == [
            "before",
            "after",
            "source",
            "proposed",
        ]

        source_row = rows[2]
        assert source_row["title"] == "musicbrainz"
        assert source_row["genre"] == "deezer"
        assert source_row["decision"] == ""
        assert source_row["confidence"] == ""
        assert source_row["notes"] == ""
        assert all(
            source_row[f] == "" for f in TAGGABLE_FIELDS if f not in diff.sources
        )

    def test_source_row_reads_back_as_sources_only(
        self, tmp_path: Path, flac_with_tags: Path
    ) -> None:
        plain = _make_diff(1, flac_with_tags, title="X")
        with_sources = _make_diff(1, flac_with_tags, title="X")
        with_sources.sources = {"title": "musicbrainz"}

        plain_out = tmp_path / "plain.csv"
        sourced_out = tmp_path / "sourced.csv"
        write_diff_csv([plain], plain_out)
        write_diff_csv([with_sources], sourced_out)

        [sourced] = read_diff_csv(sourced_out)
        assert sourced.sources == {"title": "musicbrainz"}
        sourced.sources = {}
        assert [sourced] == read_diff_csv(plain_out)

    def test_edited_after_cell_read_as_new_value(
        self, tmp_path: Path, flac_with_tags: Path
    ) -> None:
        diff = _make_diff(1, flac_with_tags, title="MB Title")
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)

        # Simulate user hand-editing the after row's title cell
        text = out.read_text()
        out.write_text(text.replace("MB Title", "User Override"))

        loaded = read_diff_csv(out)
        assert loaded[0].after["title"] == "User Override"


# ---------------------------------------------------------------------------
# Remixer, Catalog number, album artist, disc number columns
# ---------------------------------------------------------------------------

_NEW_COLUMNS = ("remixer", "album_artist", "disc_no", "catalog_number")


class TestCsvReleaseFields:
    def test_the_header_has_a_column_for_each_field(
        self, tmp_path: Path, flac_with_tags: Path
    ) -> None:
        out = tmp_path / "diff.csv"
        write_diff_csv([_make_diff(1, flac_with_tags)], out)

        with out.open(newline="") as f:
            headers = csv.DictReader(f).fieldnames
        assert headers is not None
        assert headers[6:] == [
            "title",
            "artist",
            "remixer",
            "album",
            "album_artist",
            "release_year",
            "release_month",
            "release_day",
            "track_no",
            "disc_no",
            "genre",
            "label",
            "catalog_number",
            "key",
            "bpm",
            "recording_mbid",
            "release_mbid",
            "earliest_mbid",
            "removals",
            "album_art",
        ]

    def test_the_fields_round_trip(self, tmp_path: Path, flac_with_tags: Path) -> None:
        diff = _make_diff(
            1,
            flac_with_tags,
            remixer="First Remixer, Second Remixer",
            album_artist="Various Artists",
            disc_no="2",
            catalog_number="TEST-001",
        )
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)

        [loaded] = read_diff_csv(out)
        assert loaded.after["remixer"] == "First Remixer, Second Remixer"
        assert loaded.after["album_artist"] == "Various Artists"
        assert loaded.after["disc_no"] == "2"
        assert loaded.after["catalog_number"] == "TEST-001"

    def test_a_csv_without_the_columns_applies_and_leaves_those_tags_alone(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        path = _write_silent_flac(
            tmp_path / "older.flac",
            tags={
                "title": "Old Title",
                "remixer": "File Remixer",
                "catalognumber": "FILE-001",
                "albumartist": "File Album Artist",
                "discnumber": "2",
            },
        )
        generate_diff(db, [path])
        row = TrackRepo(db).get_by_path(path.resolve())
        assert row is not None
        tags = read_tags(path)
        before = {f: current_str(tags, f) for f in TAGGABLE_FIELDS}
        diff = TrackDiff(
            track_id=row["id"],
            path=path.resolve(),
            decision="accept",
            confidence="high",
            before=before,
            after=before | {"title": "New Title"},
        )
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)
        with out.open(newline="") as f:
            rows = list(csv.DictReader(f))
        older = [c for c in rows[0] if c not in _NEW_COLUMNS]
        with out.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=older, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)

        result = apply_diff(db, out)

        assert result.errors == []
        assert result.skipped_drift == []
        assert result.applied == 1
        after = read_tags(path)
        assert after.title == "New Title"
        assert after.remixer == "File Remixer"
        assert after.catalog_number == "FILE-001"
        assert after.album_artist == "File Album Artist"
        assert after.disc_no == 2


# ---------------------------------------------------------------------------
# Album art column
# ---------------------------------------------------------------------------


class TestCsvArt:
    def _art_only(self, path: Path, staged: Path, *, had_art: bool) -> TrackDiff:
        diff = _make_diff(1, path)
        diff.art = ArtChange(staged, had_art=had_art)
        return diff

    def test_art_only_diff_is_written_with_a_source_row(
        self, tmp_path: Path, flac_with_tags: Path, staged_art: Path
    ) -> None:
        out = tmp_path / "diff.csv"
        write_diff_csv([self._art_only(flac_with_tags, staged_art, had_art=True)], out)

        with out.open(newline="") as f:
            rows = list(csv.DictReader(f))
        assert [r["row_kind"] for r in rows] == [
            "before",
            "after",
            "source",
            "proposed",
        ]
        assert rows[0]["album_art"] == "present"
        assert rows[1]["album_art"] == str(staged_art)
        assert rows[2]["album_art"] == "coverartarchive"

    def test_absent_art_leaves_the_before_cell_empty(
        self, tmp_path: Path, flac_with_tags: Path, staged_art: Path
    ) -> None:
        out = tmp_path / "diff.csv"
        write_diff_csv([self._art_only(flac_with_tags, staged_art, had_art=False)], out)

        with out.open(newline="") as f:
            rows = list(csv.DictReader(f))
        assert rows[0]["album_art"] == ""

    @pytest.mark.parametrize("had_art", [True, False])
    def test_art_survives_the_round_trip(
        self, tmp_path: Path, flac_with_tags: Path, staged_art: Path, had_art: bool
    ) -> None:
        out = tmp_path / "diff.csv"
        write_diff_csv(
            [self._art_only(flac_with_tags, staged_art, had_art=had_art)], out
        )

        loaded = read_diff_csv(out)
        assert len(loaded) == 1
        assert loaded[0].art == ArtChange(staged_art, had_art=had_art)

    def test_no_art_reads_back_as_none(
        self, tmp_path: Path, flac_with_tags: Path
    ) -> None:
        out = tmp_path / "diff.csv"
        write_diff_csv([_make_diff(1, flac_with_tags, title="X")], out)

        assert read_diff_csv(out)[0].art is None

    def test_legacy_csv_without_the_column_reads_as_none(
        self, tmp_path: Path, flac_with_tags: Path, staged_art: Path
    ) -> None:
        out = tmp_path / "diff.csv"
        write_diff_csv([self._art_only(flac_with_tags, staged_art, had_art=True)], out)

        # album_art is the last column: drop it to get a pre-art CSV back
        trimmed = [ln.rsplit(",", 1)[0] for ln in out.read_text().splitlines()]
        out.write_text("\n".join(trimmed) + "\n")

        loaded = read_diff_csv(out)
        assert loaded[0].art is None


# ---------------------------------------------------------------------------
# Digital-issue art first
# ---------------------------------------------------------------------------

_DIGITAL_1200 = f"{CAA_RELEASE}/rel-digital/front-1200"
_GROUP_1200 = f"{CAA_RELEASE_GROUP}/rg-ep/front-1200"


def _issue(id_: str, date: str, *formats: str, front: bool = True) -> dict:
    """A Release of the EP `rg-ep` on the given medium formats."""
    return {
        **_release(id_, "The EP", date, primary="EP"),
        "release-group": {"id": "rg-ep", "primary-type": "EP", "secondary-types": []},
        "media": [{"format": f} for f in formats],
        "cover-art-archive": {"front": front},
    }


def _ep_client(*releases: dict) -> StubClient:
    return StubClient(
        matches=[AcoustIdMatch(0.95, "rec-abc")],
        recording={
            "id": "rec-abc",
            "title": "Test Track",
            "artist-credit": [{"name": "Test Artist"}],
            "releases": list(releases),
        },
    )


class TestDigitalIssueArt:
    def _stager(self, tmp_path: Path, payloads: dict[str, bytes]) -> ArtStager:
        return ArtStager(
            tmp_path / "review" / "art",
            RateLimiter(),
            [CaaDigitalArtSource(), CaaArtSource()],
            FakeArtFetch(payloads),
        )

    def test_a_vinyl_pick_stages_the_digital_issues_front(
        self, tmp_path: Path, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        client = _ep_client(
            _issue("rel-vinyl", "2001-01-01", '12" Vinyl'),
            _issue("rel-digital", "2002-01-01", "Digital Media"),
        )
        stager = self._stager(tmp_path, {_DIGITAL_1200: PNG_A, _GROUP_1200: PNG_B})

        [diff] = generate_diff(db, [flac_with_tags], client=client, art_stager=stager)
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)

        assert diff.after["release_mbid"] == "rel-vinyl"
        assert diff.art is not None
        assert diff.art.staged.read_bytes() == PNG_A
        assert stager.fetch.urls == [_DIGITAL_1200]  # type: ignore[attr-defined]
        with out.open(newline="") as f:
            rows = list(csv.DictReader(f))
        assert rows[2]["row_kind"] == "source"
        assert rows[2]["album_art"] == "coverartarchive-digital"

    def test_a_mixed_format_release_falls_through_to_the_release_group(
        self, tmp_path: Path, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        client = _ep_client(
            _issue("rel-vinyl", "2001-01-01", '12" Vinyl'),
            _issue("rel-digital", "2002-01-01", "Digital Media", "CD"),
        )
        stager = self._stager(tmp_path, {_DIGITAL_1200: PNG_A, _GROUP_1200: PNG_B})

        [diff] = generate_diff(db, [flac_with_tags], client=client, art_stager=stager)

        assert diff.art is not None
        assert diff.art.staged.read_bytes() == PNG_B
        assert diff.art.source == "coverartarchive"
        assert stager.fetch.urls == [_GROUP_1200]  # type: ignore[attr-defined]

    def test_existing_art_is_replaced_only_with_replace_art(
        self, tmp_path: Path, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        embed_art(flac_with_tags, ArtBlob(JPEG_A, "image/jpeg"))
        # Already on the chosen Release, so only --replace-art asks for art.
        set_raw_values(flac_with_tags, "musicbrainz_albumid", ["rel-vinyl"])
        client = _ep_client(
            _issue("rel-vinyl", "2001-01-01", '12" Vinyl'),
            _issue("rel-digital", "2002-01-01", "Digital Media"),
        )
        stager = self._stager(tmp_path, {_DIGITAL_1200: PNG_A})

        [kept] = generate_diff(db, [flac_with_tags], client=client, art_stager=stager)
        assert kept.art is None
        assert stager.fetch.calls == []  # type: ignore[attr-defined]

        [replaced] = generate_diff(
            db,
            [flac_with_tags],
            client=client,
            lookup_cfg=LookupConfig(replace_art=True),
            art_stager=stager,
        )
        assert replaced.art == ArtChange(
            tmp_path / "review" / "art" / "rel-digital.png",
            had_art=True,
            source="coverartarchive-digital",
        )
        assert stager.fetch.urls == [_DIGITAL_1200]  # type: ignore[attr-defined]

    def test_a_second_diff_reuses_the_staged_image(
        self, tmp_path: Path, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        client = _ep_client(
            _issue("rel-vinyl", "2001-01-01", '12" Vinyl'),
            _issue("rel-digital", "2002-01-01", "Digital Media"),
        )
        stager = self._stager(tmp_path, {_DIGITAL_1200: PNG_A})

        [first] = generate_diff(db, [flac_with_tags], client=client, art_stager=stager)
        [second] = generate_diff(db, [flac_with_tags], client=client, art_stager=stager)

        assert first.art is not None
        assert second.art == first.art
        assert second.art.source == "coverartarchive-digital"
        assert stager.fetch.urls == [_DIGITAL_1200]  # type: ignore[attr-defined]

    def test_a_pinned_release_takes_its_own_groups_digital_issue(
        self, tmp_path: Path, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        remix_vinyl = "77777777-7777-7777-7777-777777777777"
        remix_digital = "88888888-8888-8888-8888-888888888888"
        remix_group = {"id": "rg-remix", "primary-type": "EP", "secondary-types": []}
        client = _ep_client(
            _issue("rel-vinyl", "2001-01-01", '12" Vinyl'),
            _issue("rel-digital", "2002-01-01", "Digital Media"),
            {
                **_issue(remix_vinyl, "2003-01-01", '12" Vinyl'),
                "release-group": remix_group,
            },
            {
                **_issue(remix_digital, "2004-01-01", "Digital Media"),
                "release-group": remix_group,
            },
        )
        remix_1200 = f"{CAA_RELEASE}/{remix_digital}/front-1200"
        stager = self._stager(tmp_path, {_DIGITAL_1200: PNG_A, remix_1200: PNG_B})
        generate_diff(db, [flac_with_tags])
        row = TrackRepo(db).get_by_path(flac_with_tags.resolve())
        assert row is not None
        pin_release(
            db, [row["id"]], remix_vinyl, client=client, lookup_cfg=LookupConfig()
        )

        [diff] = generate_diff(db, [flac_with_tags], client=client, art_stager=stager)

        assert diff.after["release_mbid"] == remix_vinyl
        assert diff.art is not None
        assert diff.art.source == "coverartarchive-digital"
        assert stager.fetch.urls == [remix_1200]  # type: ignore[attr-defined]

    def test_an_unidentified_track_asks_the_shops_but_not_the_archive(
        self, tmp_path: Path, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        fetch = FakeArtFetch({})
        stager = ArtStager(
            tmp_path / "review" / "art",
            RateLimiter(),
            [
                CaaDigitalArtSource(),
                StubArtSource("deezer", DEEZER_CANDIDATE),
                CaaArtSource(),
            ],
            fetch,
        )

        generate_diff(db, [flac_with_tags], client=StubClient(), art_stager=stager)

        assert fetch.urls == [DEEZER_COVER]


# ---------------------------------------------------------------------------
# A picture is replaced when the diff moves the file to another Release
# ---------------------------------------------------------------------------

_VINYL_1200 = f"{CAA_RELEASE}/rel-vinyl/front-1200"
_NARROW_NOTE = "art: coverartarchive-release cover is 150 wide, under 500"


class TestReleaseArt:
    def _stager(self, tmp_path: Path, payloads: dict[str, bytes]) -> ArtStager:
        return ArtStager(
            tmp_path / "review" / "art",
            RateLimiter(),
            [CaaReleaseArtSource(), CaaDigitalArtSource(), CaaArtSource()],
            FakeArtFetch(payloads),
        )

    def _client(self, *, front: bool = True) -> StubClient:
        return _ep_client(
            _issue("rel-vinyl", "2001-01-01", '12" Vinyl', front=front),
            _issue("rel-digital", "2002-01-01", "Digital Media"),
        )

    def test_a_picture_without_a_release_id_is_replaced_by_the_releases_own(
        self, tmp_path: Path, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        embed_art(flac_with_tags, ArtBlob(JPEG_A, "image/jpeg"))
        stager = self._stager(tmp_path, {_VINYL_1200: PNG_A, _DIGITAL_1200: PNG_B})

        [diff] = generate_diff(
            db, [flac_with_tags], client=self._client(), art_stager=stager
        )

        assert diff.after["release_mbid"] == "rel-vinyl"
        assert diff.art == ArtChange(
            tmp_path / "review" / "art" / "rel-vinyl.png",
            had_art=True,
            source="coverartarchive-release",
        )
        assert stager.fetch.urls == [_VINYL_1200]  # type: ignore[attr-defined]

    def test_a_picture_on_the_chosen_release_is_kept(
        self, tmp_path: Path, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        embed_art(flac_with_tags, ArtBlob(JPEG_A, "image/jpeg"))
        set_raw_values(flac_with_tags, "musicbrainz_albumid", ["rel-vinyl"])
        stager = self._stager(tmp_path, {_VINYL_1200: PNG_A})

        [diff] = generate_diff(
            db, [flac_with_tags], client=self._client(), art_stager=stager
        )

        assert diff.art is None
        assert stager.fetch.calls == []  # type: ignore[attr-defined]

    def test_a_picture_on_another_release_is_replaced(
        self, tmp_path: Path, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        embed_art(flac_with_tags, ArtBlob(JPEG_A, "image/jpeg"))
        set_raw_values(flac_with_tags, "musicbrainz_albumid", ["rel-elsewhere"])
        stager = self._stager(tmp_path, {_VINYL_1200: PNG_A})

        [diff] = generate_diff(
            db, [flac_with_tags], client=self._client(), art_stager=stager
        )

        assert diff.art == ArtChange(
            tmp_path / "review" / "art" / "rel-vinyl.png",
            had_art=True,
            source="coverartarchive-release",
        )

    def test_a_picture_with_no_chosen_release_is_kept(
        self, tmp_path: Path, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        embed_art(flac_with_tags, ArtBlob(JPEG_A, "image/jpeg"))
        stager = self._stager(tmp_path, {_VINYL_1200: PNG_A})

        diffs = generate_diff(
            db, [flac_with_tags], client=StubClient(), art_stager=stager
        )

        assert all(d.art is None for d in diffs)
        assert stager.fetch.calls == []  # type: ignore[attr-defined]

    def test_no_front_in_the_archive_skips_to_the_next_step(
        self, tmp_path: Path, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        stager = self._stager(tmp_path, {_VINYL_1200: PNG_A, _DIGITAL_1200: PNG_B})

        [diff] = generate_diff(
            db, [flac_with_tags], client=self._client(front=False), art_stager=stager
        )

        assert diff.art is not None
        assert diff.art.source == "coverartarchive-digital"
        assert stager.fetch.urls == [_DIGITAL_1200]  # type: ignore[attr-defined]

    def test_two_pictures_are_kept_unless_replace_art_is_set(
        self, tmp_path: Path, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        embed_art(flac_with_tags, ArtBlob(JPEG_A, "image/jpeg"))
        add_second_picture(flac_with_tags)
        stager = self._stager(tmp_path, {_VINYL_1200: PNG_A})

        [kept] = generate_diff(
            db, [flac_with_tags], client=self._client(), art_stager=stager
        )
        assert kept.art is None
        assert "art: kept, file holds 2 pictures" in kept.notes
        assert stager.fetch.calls == []  # type: ignore[attr-defined]

        [replaced] = generate_diff(
            db,
            [flac_with_tags],
            client=self._client(),
            lookup_cfg=LookupConfig(replace_art=True),
            art_stager=stager,
        )
        assert replaced.art == ArtChange(
            tmp_path / "review" / "art" / "rel-vinyl.png",
            had_art=True,
            source="coverartarchive-release",
        )

    def test_a_narrow_cover_does_not_replace_a_picture(
        self, tmp_path: Path, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        embed_art(flac_with_tags, ArtBlob(JPEG_A, "image/jpeg"))
        set_raw_values(flac_with_tags, "musicbrainz_albumid", ["rel-elsewhere"])
        stager = self._stager(tmp_path, {_VINYL_1200: png_of_width(150)})

        [diff] = generate_diff(
            db, [flac_with_tags], client=self._client(), art_stager=stager
        )

        assert diff.art is None
        assert _NARROW_NOTE in diff.notes

    def test_a_narrow_cover_still_fills_a_file_with_no_picture(
        self, tmp_path: Path, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        stager = self._stager(tmp_path, {_VINYL_1200: png_of_width(150)})

        [diff] = generate_diff(
            db, [flac_with_tags], client=self._client(), art_stager=stager
        )

        assert diff.art == ArtChange(
            tmp_path / "review" / "art" / "rel-vinyl.png",
            had_art=False,
            source="coverartarchive-release",
        )
        assert _NARROW_NOTE not in diff.notes

    def test_replace_art_does_not_take_a_narrow_cover(
        self, tmp_path: Path, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        embed_art(flac_with_tags, ArtBlob(JPEG_A, "image/jpeg"))
        set_raw_values(flac_with_tags, "musicbrainz_albumid", ["rel-vinyl"])
        stager = self._stager(tmp_path, {_VINYL_1200: png_of_width(150)})

        [diff] = generate_diff(
            db,
            [flac_with_tags],
            client=self._client(),
            lookup_cfg=LookupConfig(replace_art=True),
            art_stager=stager,
        )

        assert diff.art is None
        assert _NARROW_NOTE in diff.notes

    def test_apply_embeds_the_releases_front_and_revert_restores_the_old(
        self, tmp_path: Path, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        embed_art(flac_with_tags, ArtBlob(JPEG_A, "image/jpeg"))
        stager = self._stager(tmp_path, {_VINYL_1200: PNG_A})
        out = tmp_path / "diff.csv"
        [diff] = generate_diff(
            db, [flac_with_tags], client=self._client(), art_stager=stager
        )
        diff.decision = "accept"  # held: the Release is later than the file's 1996
        write_diff_csv([diff], out)

        applied = apply_diff(db, out)
        after_apply = read_art(flac_with_tags)
        revert_batch(db, applied.batch_id)
        after_revert = read_art(flac_with_tags)

        assert applied.errors == []
        assert after_apply is not None
        assert after_apply.data == PNG_A
        assert after_revert is not None
        assert after_revert.data == JPEG_A


# ---------------------------------------------------------------------------
# A Track with no official Release and nothing to change
# ---------------------------------------------------------------------------


class TestNoOfficialReleaseRow:
    def test_the_row_round_trips_and_applying_it_changes_nothing(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        path = _write_silent_flac(
            tmp_path / "already.flac",
            tags={
                "title": "Test Track",
                "artist": "Test Artist",
                "musicbrainz_trackid": "rec-abc",
            },
        )
        promo = {"id": "rel-promo", "title": "Promo", "status": "Promotion"}
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")],
            recording={
                "id": "rec-abc",
                "title": "Test Track",
                "artist-credit": [{"name": "Test Artist"}],
                "releases": [promo],
            },
        )
        out = tmp_path / "diff.csv"
        write_diff_csv(generate_diff(db, [path], client=client), out)
        file_bytes = path.read_bytes()

        [loaded] = read_diff_csv(out)
        result = apply_diff(db, out)

        assert "release: no official release" in loaded.notes
        assert loaded.changed_fields() == []
        assert result.errors == []
        assert path.read_bytes() == file_bytes
        assert ChangeRepo(db).get_by_track(loaded.track_id) == []


# ---------------------------------------------------------------------------
# Removals column
# ---------------------------------------------------------------------------

_REMOVALS = [
    Removal("organization", "Old Label"),
    Removal("catalogid", "OLD-001"),
]


def _with_removals(path: Path) -> TrackDiff:
    diff = _make_diff(1, path, label="New Label")
    diff.removals = list(_REMOVALS)
    diff.sources = {"label": "musicbrainz"}
    return diff


class TestCsvRemovals:
    def test_the_after_row_lists_one_removal_per_line(
        self, tmp_path: Path, flac_with_tags: Path
    ) -> None:
        out = tmp_path / "diff.csv"
        write_diff_csv([_with_removals(flac_with_tags)], out)

        with out.open(newline="") as f:
            reader = csv.DictReader(f)
            rows = list(reader)
        assert reader.fieldnames is not None
        assert reader.fieldnames[-2:] == ["removals", "album_art"]
        assert [r["row_kind"] for r in rows] == [
            "before",
            "after",
            "source",
            "proposed",
        ]
        assert rows[0]["removals"] == ""
        assert rows[1]["removals"] == "organization = Old Label\ncatalogid = OLD-001"
        assert rows[2]["removals"] == ""

    def test_removals_survive_the_round_trip(
        self, tmp_path: Path, flac_with_tags: Path
    ) -> None:
        out = tmp_path / "diff.csv"
        write_diff_csv([_with_removals(flac_with_tags)], out)

        [loaded] = read_diff_csv(out)
        assert loaded.removals == _REMOVALS

    def test_a_multi_line_text_stays_on_one_line_and_round_trips(
        self, tmp_path: Path, flac_with_tags: Path
    ) -> None:
        diff = _make_diff(1, flac_with_tags)
        diff.removals = [
            Removal("comment", "QXR CREW\nwww.promo.example.net\r\nC:\\rips\\n"),
            Removal("description", "plain"),
        ]
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)

        with out.open(newline="") as f:
            rows = list(csv.DictReader(f))
        assert rows[1]["removals"] == (
            "comment = QXR CREW\\nwww.promo.example.net\\r\\nC:\\\\rips\\\\n\n"
            "description = plain"
        )
        [loaded] = read_diff_csv(out)
        assert loaded.removals == diff.removals

    @pytest.mark.parametrize(
        "removal",
        [
            Removal("comment", "QXR CREW\u2028www.promo.example.net"),
            Removal("comment", "QXR CREW\x0bwww.promo.example.net"),
            Removal("COMM:a = b:eng", "www.promo.example.net"),
            Removal("COMM:two\nlines:eng", "www.promo.example.net"),
            Removal("COMM:C:\\rips\\n = x\r:eng", "a = b"),
        ],
        ids=["u2028-text", "vt-text", "equals-name", "lf-name", "mixed-name"],
    )
    def test_any_name_and_text_round_trip(
        self, tmp_path: Path, flac_with_tags: Path, removal: Removal
    ) -> None:
        diff = _make_diff(1, flac_with_tags)
        diff.removals = [removal, Removal("description", "plain")]
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)

        [loaded] = read_diff_csv(out)
        assert loaded.removals == diff.removals

    def test_a_plain_name_is_written_as_is(
        self, tmp_path: Path, flac_with_tags: Path
    ) -> None:
        diff = _make_diff(1, flac_with_tags)
        diff.removals = [Removal("COMM:Promo:eng", "a = b")]
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)

        with out.open(newline="") as f:
            rows = list(csv.DictReader(f))
        assert rows[1]["removals"] == "COMM:Promo:eng = a = b"

    def test_a_deleted_line_is_not_read_back(
        self, tmp_path: Path, flac_with_tags: Path
    ) -> None:
        out = tmp_path / "diff.csv"
        write_diff_csv([_with_removals(flac_with_tags)], out)
        with out.open(newline="") as f:
            reader = csv.DictReader(f)
            fieldnames = reader.fieldnames
            rows = list(reader)
        assert fieldnames is not None
        rows[1]["removals"] = (
            "\ncatalogid = OLD-001\nno separator here\nlabelno = A = B"
        )
        with out.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(rows)

        [loaded] = read_diff_csv(out)
        assert loaded.removals == [
            Removal("catalogid", "OLD-001"),
            Removal("labelno", "A = B"),
        ]

    def test_a_csv_without_the_column_reads_as_no_removals_and_applies(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        path = _write_silent_flac(
            tmp_path / "older.flac",
            tags={"title": "Old Title", "organization": "Old Label"},
        )
        generate_diff(db, [path])
        row = TrackRepo(db).get_by_path(path.resolve())
        assert row is not None
        tags = read_tags(path)
        before = {f: current_str(tags, f) for f in TAGGABLE_FIELDS}
        diff = TrackDiff(
            track_id=row["id"],
            path=path.resolve(),
            decision="accept",
            confidence="high",
            before=before,
            after=before | {"title": "New Title"},
            removals=[Removal("organization", "Old Label")],
        )
        out = tmp_path / "diff.csv"
        write_diff_csv([diff], out)
        with out.open(newline="") as f:
            rows = list(csv.DictReader(f))
        older = [c for c in rows[0] if c != "removals"]
        with out.open("w", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=older, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)

        [loaded] = read_diff_csv(out)
        result = apply_diff(db, out)

        assert loaded.removals == []
        assert result.errors == []
        assert result.applied == 1
        assert read_tags(path).title == "New Title"
        vc = mutagen.flac.FLAC(path).tags
        assert vc is not None
        assert vc["organization"] == ["Old Label"]

    def test_the_progress_line_counts_removals(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        path = _write_silent_flac(
            tmp_path / "moved.flac",
            tags={
                "title": "Test Track",
                "artist": "Test Artist",
                "album": "Test Album",
                "date": "1996-09-23",
                "organization": "Test Label",
                "musicbrainz_trackid": "rec-abc",
                "musicbrainz_albumid": "rel-test",
                "musicbrainz_earliestid": "rel-test",
            },
        )
        official = _release("rel-test", "Test Album", "1996-09-23", label="Test Label")
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")],
            recording=_already_tagged_recording(official),
        )
        lines: list[str] = []

        generate_diff(db, [path], client=client, progress=lines.append)

        assert lines == ["[1/1] Test Artist — Test Track … 1 change(s)"]

    def test_the_progress_line_names_a_missed_match(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        lines: list[str] = []

        generate_diff(
            db,
            [flac_with_tags],
            client=StubClient(),
            lookup_cfg=LookupConfig(fingerprint_enabled=False),
            progress=lines.append,
        )

        assert lines == [
            "[1/1] Test Artist — Test Track … skipped: no MusicBrainz match"
        ]

    def test_the_progress_line_names_nothing_to_change(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        path = _write_silent_flac(
            tmp_path / "already.flac",
            tags={
                "title": "Test Track",
                "artist": "Test Artist",
                "album": "Test Album",
                "date": "1996-09-23",
                "label": "Test Label",
                "musicbrainz_trackid": "rec-abc",
                "musicbrainz_albumid": "rel-test",
                "musicbrainz_earliestid": "rel-test",
            },
        )
        official = _release("rel-test", "Test Album", "1996-09-23", label="Test Label")
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")],
            recording=_already_tagged_recording(official),
        )
        lines: list[str] = []

        generate_diff(db, [path], client=client, progress=lines.append)

        assert lines == ["[1/1] Test Artist — Test Track … skipped: nothing to change"]

    def test_the_progress_line_names_a_failed_request(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")],
            mb_error=MBLookupError("mb down"),
        )
        lines: list[str] = []

        generate_diff(db, [flac_with_tags], client=client, progress=lines.append)

        assert lines == [
            "[1/1] Test Artist — Test Track … skipped: MusicBrainz request failed"
        ]
