"""Tests for crater.tags.lookup — MB search + AcoustID orchestration."""

from __future__ import annotations

import sqlite3
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

import mutagen.flac
import mutagen.id3
import mutagen.mp3
import numpy as np
import pytest
import soundfile as sf

from crater.db.repo import SourceCacheRepo, TrackRepo
from crater.tags.api import generate_diff
from crater.tags.art import ArtBlob, StagedArt, embed_art
from crater.tags.diff import _register_track
from crater.tags.errors import MBLookupError
from crater.tags.lookup import (
    AcoustIdMatch,
    LookupConfig,
    RealMbClient,
    RecordingMatch,
    lookup_track,
)
from crater.tags.merge import TrackContext
from crater.tags.models import TAGGABLE_FIELDS, ArtChange, Removal
from tests.conftest import _write_silent_flac
from tests.tags.conftest import _write_silent_mp3, set_raw_values
from tests.tags.test_enrich import FakeFetch

STAGED_PNG = b"\x89PNG\r\n\x1a\n" + b"staged" * 4
EXISTING_JPEG = b"\xff\xd8\xff" + b"existing" * 4


class StubClient:
    """Canned responses + call counters for lookup_track tests."""

    def __init__(
        self,
        matches: list[AcoustIdMatch] | None = None,
        recording: dict | None = None,
        fingerprint_error: Exception | None = None,
        mb_error: Exception | None = None,
        search_matches: list[RecordingMatch] | None = None,
        search_error: Exception | None = None,
        recordings: dict[str, dict] | None = None,
        releases: dict[str, dict] | None = None,
    ) -> None:
        self._matches = matches or []
        self._recording = recording or _default_recording()
        self._recordings = recordings or {}
        self._search_matches = search_matches or []
        self.fingerprint_error = fingerprint_error
        self.mb_error = mb_error
        self.search_error = search_error
        self.fingerprint_calls = 0
        self.mb_calls = 0
        self.search_calls = 0
        self.recording_ids: list[str] = []
        self._releases = releases or {}
        self.release_calls = 0

    def search_recording(self, artist: str, title: str) -> list[RecordingMatch]:
        self.search_calls += 1
        if self.search_error:
            raise self.search_error
        return list(self._search_matches)

    def fingerprint_and_lookup(self, path: Path) -> list[AcoustIdMatch]:
        self.fingerprint_calls += 1
        if self.fingerprint_error:
            raise self.fingerprint_error
        return list(self._matches)

    def get_recording(self, recording_mbid: str) -> dict[str, Any]:
        self.mb_calls += 1
        self.recording_ids.append(recording_mbid)
        if self.mb_error:
            raise self.mb_error
        return dict(self._recordings.get(recording_mbid, self._recording))

    def get_release(self, release_mbid: str) -> dict[str, Any]:
        self.release_calls += 1
        if release_mbid not in self._releases:
            raise MBLookupError(f"no canned release {release_mbid}")
        return dict(self._releases[release_mbid])


def _search_match(
    score: float = 1.0,
    duration_s: float | None = 1.0,  # the fixture FLAC is exactly 1 second
    artist: str = "Test Artist",
    title: str = "Test Track",
    recording_id: str = "rec-abc",
) -> RecordingMatch:
    return RecordingMatch(
        score=score,
        recording_id=recording_id,
        artist=artist,
        title=title,
        duration_s=duration_s,
    )


def _release(
    id_: str,
    title: str,
    date: str | None,
    *,
    status: str | None = "Official",
    primary: str = "Single",
    secondary: tuple[str, ...] = (),
    label: str | None = None,
    catno: str | None = None,
) -> dict:
    """One Release in the shape MusicBrainz's JSON release browse returns."""
    release: dict = {
        "id": id_,
        "title": title,
        "date": date,
        "country": "GB",
        "release-group": {
            "id": f"rg-{id_}",
            "primary-type": primary,
            "secondary-types": list(secondary),
        },
        "media": [{"format": "CD"}],
        "label-info": (
            [{"catalog-number": catno, "label": {"name": label}}] if label else []
        ),
    }
    if status is not None:
        release["status"] = status
    return release


def _default_recording() -> dict:
    return {
        "id": "rec-abc",
        "title": "MB Title",
        "artist-credit": [{"name": "MB Artist"}],
        "releases": [
            _release(
                "rel-early", "MB Album", "1990-01-01", label="MB Label", catno="MB-1"
            ),
            _release("rel-late", "Reissue", "2010-06-15", primary="Album"),
        ],
    }


def _cfg(**kwargs: Any) -> LookupConfig:
    return LookupConfig(**kwargs)


def _register(db: sqlite3.Connection, path: Path) -> sqlite3.Row:
    tid = _register_track(db, path.resolve())
    row = TrackRepo(db).get_by_id(tid)
    assert row is not None
    return row


# ---------------------------------------------------------------------------
# Short-circuit paths
# ---------------------------------------------------------------------------


class TestReviewedSkip:
    def test_reviewed_tracks_are_skipped(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        TrackRepo(db).mark_reviewed(row["id"], int(time.time()))
        row = TrackRepo(db).get_by_id(row["id"])

        client = StubClient()
        assert lookup_track(db, client, row, lookup_cfg=_cfg()) is None
        assert client.fingerprint_calls == 0
        assert client.mb_calls == 0


class TestSkipReason:
    def test_a_missing_file_reports_file_not_found(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        flac_with_tags.unlink()
        reasons: list[str] = []

        diff = lookup_track(
            db, StubClient(), row, lookup_cfg=_cfg(), on_skip=reasons.append
        )

        assert diff is None
        assert reasons == ["file not found"]

    def test_a_reviewed_track_reports_already_reviewed(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        TrackRepo(db).mark_reviewed(row["id"], int(time.time()))
        row = TrackRepo(db).get_by_id(row["id"])
        reasons: list[str] = []

        diff = lookup_track(
            db, StubClient(), row, lookup_cfg=_cfg(), on_skip=reasons.append
        )

        assert diff is None
        assert reasons == ["already reviewed"]

    def test_a_track_with_a_diff_reports_nothing(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(search_matches=[_search_match()])
        reasons: list[str] = []

        diff = lookup_track(db, client, row, lookup_cfg=_cfg(), on_skip=reasons.append)

        assert diff is not None
        assert reasons == []


class TestSkipFingerprint:
    def test_high_stored_confidence_skips_fingerprint(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        TrackRepo(db).update_tags(row["id"], {"recording_mbid": "rec-abc"})
        TrackRepo(db).set_mb_confidence(row["id"], 0.95, "rec-abc")
        row = TrackRepo(db).get_by_id(row["id"])

        client = StubClient()
        diff = lookup_track(db, client, row, lookup_cfg=_cfg())
        assert diff is not None
        assert client.fingerprint_calls == 0
        assert client.mb_calls == 1

    def test_low_stored_confidence_still_fingerprints(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        TrackRepo(db).update_tags(row["id"], {"recording_mbid": "rec-abc"})
        TrackRepo(db).set_mb_confidence(row["id"], 0.5, "rec-abc")
        row = TrackRepo(db).get_by_id(row["id"])

        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])
        lookup_track(db, client, row, lookup_cfg=_cfg())
        assert client.fingerprint_calls == 1

    def test_a_score_saved_without_its_recording_id_is_not_trusted(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        TrackRepo(db).update_tags(row["id"], {"recording_mbid": "rec-abc"})
        # A row scored before the score carried its recording ID.
        db.execute("UPDATE track SET mb_confidence = 0.95 WHERE id = ?", (row["id"],))
        row = TrackRepo(db).get_by_id(row["id"])

        client = StubClient(search_matches=[_search_match()])
        diff = lookup_track(db, client, row, lookup_cfg=_cfg())

        assert diff is not None
        assert "identity: mb-search" in diff.notes


# ---------------------------------------------------------------------------
# Text-search identity
# ---------------------------------------------------------------------------


class TestTextSearch:
    def test_text_hit_skips_the_fingerprint(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(search_matches=[_search_match()])

        diff = lookup_track(db, client, row, lookup_cfg=_cfg())

        assert diff is not None
        assert client.fingerprint_calls == 0
        assert "identity: mb-search" in diff.notes

    def test_a_length_matching_hit_beats_an_earlier_one_with_no_length(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(
            search_matches=[
                _search_match(duration_s=None, recording_id="rec-no-length"),
                _search_match(score=0.91, recording_id="rec-length"),
            ]
        )

        lookup_track(db, client, row, lookup_cfg=_cfg())

        assert client.recording_ids == ["rec-length"]

    def test_weak_score_falls_through_to_the_fingerprint(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")],
            search_matches=[_search_match(score=0.50, artist="Other Artist")],
        )

        diff = lookup_track(db, client, row, lookup_cfg=_cfg())

        assert diff is not None
        assert client.search_calls == 2  # the file's name, then the pool's MB name
        assert client.fingerprint_calls == 1
        assert "identity: acoustid" in diff.notes

    def test_duration_mismatch_falls_through_to_the_fingerprint(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")],
            search_matches=[_search_match(score=0.92, duration_s=11.0)],
        )

        lookup_track(db, client, row, lookup_cfg=_cfg())

        assert client.fingerprint_calls == 1

    def test_no_match_and_no_key_gives_up(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])

        diff = lookup_track(db, client, row, lookup_cfg=_cfg(fingerprint_enabled=False))

        assert diff is None
        assert client.fingerprint_calls == 0

    @pytest.mark.parametrize("blank", ["artist", "title"])
    def test_missing_artist_or_title_skips_the_search(
        self, db: sqlite3.Connection, flac_with_tags: Path, blank: str
    ) -> None:
        row = _register(db, flac_with_tags)
        TrackRepo(db).update_tags(row["id"], {blank: None})
        row = TrackRepo(db).get_by_id(row["id"])

        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")],
            search_matches=[_search_match()],
        )
        lookup_track(db, client, row, lookup_cfg=_cfg())

        assert client.search_calls == 1  # only the pool search, under the MB name
        assert client.fingerprint_calls == 1

    def test_search_is_cached_under_the_normalized_query(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(search_matches=[_search_match()])

        lookup_track(db, client, row, lookup_cfg=_cfg())
        second = lookup_track(db, client, row, lookup_cfg=_cfg())

        assert client.search_calls == 2  # the file's name, then the pool's MB name
        assert second is not None
        assert "identity: mb-search" in second.notes  # cached matches still resolve
        assert (
            SourceCacheRepo(db).get("mb-search-100", "test artist|test track")
            is not None
        )

    def test_a_second_diff_keeps_the_searched_recording_over_the_files_own(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        path = _write_silent_flac(
            tmp_path / "tagged.flac",
            {
                "artist": "Test Artist",
                "title": "Test Track",
                "musicbrainz_trackid": "rec-old",
            },
        )
        client = StubClient(
            search_matches=[_search_match(recording_id="rec-new")],
            recordings={
                "rec-new": _entry("rec-new", _REL_2003),
                "rec-old": _entry("rec-old", _REL_2002),
            },
        )
        cfg = _cfg(fingerprint_enabled=False)

        [first] = generate_diff(db, [path], client=client, lookup_cfg=cfg)
        [second] = generate_diff(db, [path], client=client, lookup_cfg=cfg)

        assert first.after["recording_mbid"] == "rec-new"
        assert second.after["recording_mbid"] == first.after["recording_mbid"]
        assert "identity: mb-search" in second.notes

    def test_a_search_cached_with_ten_hits_is_fetched_again_once(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        old = [
            asdict(_search_match(duration_s=None, recording_id=f"rec-old-{i}"))
            for i in range(10)
        ]
        SourceCacheRepo(db).put("mb-search", "test artist|test track", old)
        client = StubClient(search_matches=[_search_match()])

        lookup_track(db, client, row, lookup_cfg=_cfg())
        lookup_track(db, client, row, lookup_cfg=_cfg())

        assert client.search_calls == 2  # the file's name, then the pool's MB name
        assert client.recording_ids == ["rec-abc"]

    def test_search_error_skips_the_track(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        from crater.tags.errors import MBLookupError

        row = _register(db, flac_with_tags)
        client = StubClient(search_error=MBLookupError("mb down"))

        diff = lookup_track(db, client, row, lookup_cfg=_cfg(fingerprint_enabled=False))

        assert diff is None
        assert client.fingerprint_calls == 0


def _signal_file(tmp_path: Path, artist: str = "Halden Row") -> Path:
    return _write_silent_flac(
        tmp_path / "signal.flac",
        {"artist": artist, "title": "The Signal (Original Mix)"},
    )


class TestSearchHitArtist:
    def test_a_near_same_title_by_another_artist_is_refused(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        row = _register(db, _signal_file(tmp_path))
        client = StubClient(
            search_matches=[
                _search_match(artist="Brannick", title="Signal (original mix)")
            ]
        )

        diff = lookup_track(db, client, row, lookup_cfg=_cfg(fingerprint_enabled=False))

        assert diff is None
        assert client.recording_ids == []

    def test_a_hit_by_a_longer_act_name_is_refused(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        row = _register(db, _signal_file(tmp_path))
        client = StubClient(
            search_matches=[
                _search_match(
                    artist="Halden Row Collective", title="The Signal (Original Mix)"
                )
            ]
        )

        diff = lookup_track(db, client, row, lookup_cfg=_cfg(fingerprint_enabled=False))

        assert diff is None
        assert client.recording_ids == []

    def test_a_later_hit_by_the_files_artist_is_taken(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        row = _register(db, _signal_file(tmp_path))
        client = StubClient(
            search_matches=[
                _search_match(
                    artist="Brannick",
                    title="Signal (original mix)",
                    recording_id="rec-other-artist",
                ),
                _search_match(
                    score=0.60,
                    artist="Halden Row",
                    title="The Signal",
                    recording_id="rec-right",
                ),
            ]
        )

        diff = lookup_track(db, client, row, lookup_cfg=_cfg(fingerprint_enabled=False))

        assert diff is not None
        assert client.recording_ids == ["rec-right"]
        assert "identity: mb-search" in diff.notes

    def test_a_refused_hit_falls_through_to_the_fingerprint(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        row = _register(db, _signal_file(tmp_path))
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")],
            search_matches=[
                _search_match(artist="Brannick", title="Signal (original mix)")
            ],
        )

        diff = lookup_track(db, client, row, lookup_cfg=_cfg())

        assert diff is not None
        assert client.fingerprint_calls == 1
        assert "identity: acoustid" in diff.notes

    def test_a_good_score_still_stands_in_for_a_differing_title(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        row = _register(db, _signal_file(tmp_path))
        client = StubClient(
            search_matches=[
                _search_match(score=0.90, artist="Halden Row", title="Signal Path")
            ]
        )

        diff = lookup_track(db, client, row, lookup_cfg=_cfg(fingerprint_enabled=False))

        assert diff is not None
        assert "identity: mb-search" in diff.notes

    def test_a_versus_credit_matches_the_same_acts_listed(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        row = _register(db, _signal_file(tmp_path, "Halden Row, Brannick, Ostrava"))
        client = StubClient(
            search_matches=[
                _search_match(
                    score=0.95,
                    artist="Halden Row vs. Brannick & Ostrava",
                    title="Signal Path",
                )
            ]
        )

        diff = lookup_track(db, client, row, lookup_cfg=_cfg(fingerprint_enabled=False))

        assert diff is not None
        assert "identity: mb-search" in diff.notes


# ---------------------------------------------------------------------------
# Artist-credit variants, measured on live MusicBrainz
# ---------------------------------------------------------------------------

SKY_FALLS_DOWN_ID = "e0b55748-8780-499d-ba95-26010a29153a"
SKY_FALLS_DOWN = "Sky Falls Down (Armin van Buuren Remix)"
PRESENTS = "Above & Beyond presents OceanLab"


def _sky_falls_down_hit(score: float) -> RecordingMatch:
    return RecordingMatch(
        score=score,
        recording_id=SKY_FALLS_DOWN_ID,
        artist=PRESENTS,
        title="Sky Falls Down (Armin van Buuren remix)",
        duration_s=1.0,
    )


# Within 3 seconds of the file, yet a different Recording by name.
_EXTENDED_MIX = RecordingMatch(
    score=0.28,
    recording_id="rec-extended",
    artist=PRESENTS,
    title="Sky Falls Down (Armin van Buuren extended mix)",
    duration_s=2.0,
)


def _no_length_hit(artist: str) -> RecordingMatch:
    return RecordingMatch(
        score=1.0,
        recording_id="rec-no-length",
        artist=artist,
        title=SKY_FALLS_DOWN,
        duration_s=None,
    )


class TestArtistCreditVariants:
    @pytest.mark.parametrize(
        "artist,title,decoys,score",
        [
            (PRESENTS, SKY_FALLS_DOWN, [], 1.00),
            (
                "Above & Beyond pres. OceanLab",
                SKY_FALLS_DOWN,
                [
                    RecordingMatch(
                        score=1.0,
                        recording_id="rec-far",
                        artist="Above & Beyond pres. OceanLab",
                        title=SKY_FALLS_DOWN,
                        duration_s=400.0,
                    )
                ],
                1.00,
            ),
            ("OceanLab", SKY_FALLS_DOWN, [_no_length_hit("OceanLab")], 0.94),
            (
                "OceanLab feat. Justine Suissa",
                SKY_FALLS_DOWN,
                [_no_length_hit("OceanLab feat. Justine Suissa")],
                0.67,
            ),
            ("OceanLab featuring Justine Suissa", SKY_FALLS_DOWN, [], 0.70),
            (
                "OceanLab",
                "Sky Falls Down (feat. Justine Suissa) (Armin van Buuren Remix)",
                [],
                0.87,
            ),
            (
                "OceanLab",
                "Sky Falls Down (Armin van Buuren Remix) [feat. Justine Suissa]",
                [],
                0.87,
            ),
        ],
    )
    def test_the_right_recording_is_chosen(
        self,
        db: sqlite3.Connection,
        tmp_path: Path,
        artist: str,
        title: str,
        decoys: list[RecordingMatch],
        score: float,
    ) -> None:
        path = _write_silent_flac(
            tmp_path / "sky.flac", {"artist": artist, "title": title}
        )
        client = StubClient(
            search_matches=[_EXTENDED_MIX, *decoys, _sky_falls_down_hit(score)]
        )

        [diff] = generate_diff(
            db, [path], client=client, lookup_cfg=_cfg(fingerprint_enabled=False)
        )

        assert client.recording_ids == [SKY_FALLS_DOWN_ID]
        assert "identity: mb-search" in diff.notes


# ---------------------------------------------------------------------------
# Pooled Recordings: same name and length is one Recording
# ---------------------------------------------------------------------------


def _entry(recording_id: str, *releases: dict) -> dict:
    """One MB entry under the fixture FLAC's own artist and title."""
    return {
        "id": recording_id,
        "title": "Test Track",
        "artist-credit": [{"name": "Test Artist"}],
        "releases": list(releases),
    }


_REL_2003 = _release("rel-2003", "Album 2003", "2003-05-01")
_REL_2002 = _release("rel-2002", "Album 2002", "2002-03-04")


def _two_entries() -> dict[str, dict]:
    return {
        "rec-2003": _entry("rec-2003", _REL_2003),
        "rec-2002": _entry("rec-2002", _REL_2002),
    }


class TestPooledRecordings:
    @pytest.mark.parametrize("first", ["rec-2003", "rec-2002"])
    def test_a_duplicate_entry_on_an_earlier_release_supplies_it(
        self, db: sqlite3.Connection, flac_with_tags: Path, first: str
    ) -> None:
        second = "rec-2002" if first == "rec-2003" else "rec-2003"
        client = StubClient(
            search_matches=[
                _search_match(recording_id=first),
                _search_match(recording_id=second, duration_s=2.0),
            ],
            recordings=_two_entries(),
        )

        [diff] = generate_diff(
            db,
            [flac_with_tags],
            client=client,
            lookup_cfg=_cfg(fingerprint_enabled=False),
        )

        assert diff.after["album"] == "Album 2002"
        assert diff.after["release_year"] == "2002"
        assert diff.after["release_month"] == "3"
        assert diff.after["release_day"] == "4"

    @pytest.mark.parametrize("first", ["rec-2003", "rec-2002"])
    def test_the_entry_on_the_chosen_release_is_proposed(
        self, db: sqlite3.Connection, flac_with_tags: Path, tmp_path: Path, first: str
    ) -> None:
        row = _register(db, flac_with_tags)
        second = "rec-2002" if first == "rec-2003" else "rec-2003"
        client = StubClient(
            search_matches=[
                _search_match(recording_id=first),
                _search_match(recording_id=second, duration_s=2.0),
            ],
            recordings=_two_entries(),
        )
        staged = tmp_path / "art.png"
        staged.write_bytes(STAGED_PNG)
        stager = StubStager(staged)

        diff = lookup_track(
            db,
            client,
            row,
            lookup_cfg=_cfg(fingerprint_enabled=False),
            art_stager=stager,  # type: ignore[arg-type]
        )

        assert diff is not None
        assert diff.after["recording_mbid"] == "rec-2002"
        assert diff.after["release_mbid"] == "rel-2002"
        assert diff.after["earliest_mbid"] == "rel-2002"
        [ctx] = stager.asked
        assert (ctx.recording_mbid, ctx.release_group_mbid) == (
            "rec-2002",
            "rg-rel-2002",
        )

    @pytest.mark.parametrize("first", ["rec-b", "rec-a"])
    def test_a_release_on_two_entries_proposes_the_lowest_id(
        self, db: sqlite3.Connection, flac_with_tags: Path, first: str
    ) -> None:
        second = "rec-a" if first == "rec-b" else "rec-b"
        client = StubClient(
            search_matches=[
                _search_match(recording_id=first),
                _search_match(recording_id=second, duration_s=2.0),
            ],
            recordings={
                "rec-a": _entry("rec-a", _REL_2002),
                "rec-b": _entry("rec-b", _REL_2002),
            },
        )

        [diff] = generate_diff(
            db,
            [flac_with_tags],
            client=client,
            lookup_cfg=_cfg(fingerprint_enabled=False),
        )

        assert diff.after["recording_mbid"] == "rec-a"

    def test_a_pool_with_no_official_release_proposes_the_matched_entry(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        client = StubClient(
            search_matches=[
                _search_match(recording_id="rec-b"),
                _search_match(recording_id="rec-a", duration_s=2.0),
            ],
            recordings={
                "rec-b": _entry(
                    "rec-b", _release("rel-b", "Promo B", "2003", status="Promotion")
                ),
                "rec-a": _entry(
                    "rec-a", _release("rel-a", "Promo A", "2002", status="Promotion")
                ),
            },
        )

        [diff] = generate_diff(
            db,
            [flac_with_tags],
            client=client,
            lookup_cfg=_cfg(fingerprint_enabled=False),
        )

        assert diff.after["recording_mbid"] == "rec-b"
        assert "release: no official release" in diff.notes

    @pytest.mark.parametrize(
        "other",
        [
            _search_match(recording_id="rec-1990", duration_s=400.0),
            _search_match(recording_id="rec-1990", duration_s=None),
            _search_match(recording_id="rec-1990", title="Other Track"),
            _search_match(recording_id="rec-1990", artist="Other Artist"),
        ],
        ids=["far-length", "no-length", "other-title", "other-artist"],
    )
    def test_an_entry_that_is_another_recording_is_not_pooled(
        self, db: sqlite3.Connection, flac_with_tags: Path, other: RecordingMatch
    ) -> None:
        rel_1990 = _release("rel-1990", "Album 1990", "1990-01-01")
        client = StubClient(
            search_matches=[_search_match(recording_id="rec-2003"), other],
            recordings={
                "rec-2003": _entry("rec-2003", _REL_2003),
                "rec-1990": _entry("rec-1990", rel_1990),
            },
        )

        [diff] = generate_diff(
            db,
            [flac_with_tags],
            client=client,
            lookup_cfg=_cfg(fingerprint_enabled=False),
        )

        assert diff.after["album"] == "Album 2003"
        assert client.recording_ids == ["rec-2003"]

    @pytest.mark.parametrize(
        ("other_length", "pooled"),
        [(12.0, True), (10.0, True), (9.0, False)],
        ids=["8-s-shorter", "10-s-shorter", "11-s-shorter"],
    )
    def test_an_entry_up_to_10_s_off_the_file_is_pooled(
        self, db: sqlite3.Connection, tmp_path: Path, other_length: float, pooled: bool
    ) -> None:
        # A 20 s file, so an entry can sit well short of it.
        path = tmp_path / "long.flac"
        sf.write(str(path), np.zeros((20 * 44100,), dtype=np.float32), 44100)
        audio = mutagen.flac.FLAC(path)
        audio["artist"], audio["title"] = "Test Artist", "Test Track"
        audio.save()
        single = _release("rel-1999", "First Single", "1999-02-01")
        client = StubClient(
            search_matches=[
                _search_match(recording_id="rec-2003", duration_s=20.0),
                _search_match(recording_id="rec-1999", duration_s=other_length),
            ],
            recordings={
                "rec-2003": _entry(
                    "rec-2003",
                    _release(
                        "rel-2003",
                        "Album 2003",
                        "2003-05-01",
                        primary="Album",
                        secondary=("Compilation",),
                    ),
                ),
                "rec-1999": _entry("rec-1999", single),
            },
        )

        [diff] = generate_diff(
            db, [path], client=client, lookup_cfg=_cfg(fingerprint_enabled=False)
        )

        assert diff.after["album"] == ("First Single" if pooled else "Album 2003")

    def test_an_entry_differing_only_by_a_possessive_is_pooled(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        single = _release("rel-1999", "First Single", "1999-02-01")
        possessive = _entry("rec-1999", single)
        possessive["title"] = "Test’s Track"
        client = StubClient(
            search_matches=[
                _search_match(recording_id="rec-2003"),
                _search_match(
                    recording_id="rec-1999", title="Test’s Track", duration_s=2.0
                ),
            ],
            recordings={
                "rec-2003": _entry(
                    "rec-2003",
                    _release(
                        "rel-2003",
                        "Album 2003",
                        "2003-05-01",
                        primary="Album",
                        secondary=("Compilation",),
                    ),
                ),
                "rec-1999": possessive,
            },
        )

        [diff] = generate_diff(
            db,
            [flac_with_tags],
            client=client,
            lookup_cfg=_cfg(fingerprint_enabled=False),
        )

        assert diff.after["album"] == "First Single"

    def test_a_stored_recording_id_is_pooled(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        TrackRepo(db).update_tags(row["id"], {"recording_mbid": "rec-2003"})
        TrackRepo(db).set_mb_confidence(row["id"], 0.95, "rec-2003")
        row = TrackRepo(db).get_by_id(row["id"])
        client = StubClient(
            search_matches=[_search_match(recording_id="rec-2002", duration_s=2.0)],
            recordings=_two_entries(),
        )

        diff = lookup_track(db, client, row, lookup_cfg=_cfg())

        assert diff is not None
        assert diff.after["album"] == "Album 2002"
        assert diff.after["recording_mbid"] == "rec-2002"

    def test_a_fingerprint_match_is_pooled(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        # No artist tag, so the text search is skipped and the fingerprint decides.
        path = _write_silent_flac(tmp_path / "untitled.flac", {"title": "Test Track"})
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-2003")],
            search_matches=[_search_match(recording_id="rec-2002", duration_s=2.0)],
            recordings=_two_entries(),
        )

        [diff] = generate_diff(db, [path], client=client)

        assert "identity: acoustid 0.95" in diff.notes
        assert diff.after["album"] == "Album 2002"
        assert diff.after["recording_mbid"] == "rec-2002"

    def test_the_pool_search_reuses_the_identity_search_and_is_cached(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        client = StubClient(
            search_matches=[
                _search_match(recording_id="rec-2003"),
                _search_match(recording_id="rec-2002", duration_s=2.0),
            ],
            recordings=_two_entries(),
        )
        cfg = _cfg(fingerprint_enabled=False)

        generate_diff(db, [flac_with_tags], client=client, lookup_cfg=cfg)
        first = (client.search_calls, list(client.recording_ids))
        [second] = generate_diff(db, [flac_with_tags], client=client, lookup_cfg=cfg)

        assert first == (1, ["rec-2003", "rec-2002"])
        assert (client.search_calls, client.recording_ids) == first
        assert second.after["album"] == "Album 2002"

    def test_a_stored_recording_id_costs_one_search(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        TrackRepo(db).update_tags(row["id"], {"recording_mbid": "rec-2003"})
        TrackRepo(db).set_mb_confidence(row["id"], 0.95, "rec-2003")
        row = TrackRepo(db).get_by_id(row["id"])
        client = StubClient(recordings=_two_entries())

        lookup_track(db, client, row, lookup_cfg=_cfg())
        lookup_track(db, client, row, lookup_cfg=_cfg())

        assert client.search_calls == 1
        assert client.recording_ids == ["rec-2003"]

    def test_a_failed_pool_search_skips_the_track(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        from crater.tags.errors import MBLookupError

        row = _register(db, flac_with_tags)
        TrackRepo(db).update_tags(row["id"], {"recording_mbid": "rec-2003"})
        TrackRepo(db).set_mb_confidence(row["id"], 0.95, "rec-2003")
        row = TrackRepo(db).get_by_id(row["id"])
        client = StubClient(
            recordings=_two_entries(), search_error=MBLookupError("mb down")
        )

        assert lookup_track(db, client, row, lookup_cfg=_cfg()) is None

    def test_a_failed_lookup_of_a_pooled_entry_skips_the_track(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        from crater.tags.errors import MBLookupError

        row = _register(db, flac_with_tags)
        SourceCacheRepo(db).put(
            "mb-recording-rels", "rec-2003", _entry("rec-2003", _REL_2003)
        )
        client = StubClient(
            search_matches=[
                _search_match(recording_id="rec-2003"),
                _search_match(recording_id="rec-2002", duration_s=2.0),
            ],
            mb_error=MBLookupError("mb down"),
        )

        diff = lookup_track(db, client, row, lookup_cfg=_cfg(fingerprint_enabled=False))

        assert diff is None
        assert client.recording_ids == ["rec-2002"]


# ---------------------------------------------------------------------------
# Remixer and Catalog number in the diff
# ---------------------------------------------------------------------------


def _credited(entry: dict, *remixers: str) -> dict:
    return entry | {"relations": [_remixer_rel(name) for name in remixers]}


def _pooled_diff(
    db: sqlite3.Connection, path: Path, recordings: dict[str, dict]
) -> dict[str, str | None]:
    """Diff `path` with the first recording matched and the rest pooled."""
    first, *rest = recordings
    client = StubClient(
        search_matches=[_search_match(recording_id=first)]
        + [_search_match(recording_id=r, duration_s=2.0) for r in rest],
        recordings=recordings,
    )
    [diff] = generate_diff(
        db, [path], client=client, lookup_cfg=_cfg(fingerprint_enabled=False)
    )
    return diff.after


class TestRemixerAndCatalogNumberInTheDiff:
    def test_the_diff_proposes_the_remixer_and_the_catalog_number(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")],
            recording=_credited(
                _default_recording(), "First Remixer", "Second Remixer"
            ),
        )

        [diff] = generate_diff(db, [flac_with_tags], client=client)

        assert diff.after["remixer"] == "First Remixer, Second Remixer"
        assert diff.after["catalog_number"] == "MB-1"
        assert diff.sources["remixer"] == "musicbrainz"
        assert diff.sources["catalog_number"] == "musicbrainz"

    def test_an_empty_source_order_proposes_no_remixer_or_catalog_number(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")],
            recording=_credited(_default_recording(), "First Remixer"),
        )
        sources = LookupConfig().field_sources | {"remixer": (), "catalog_number": ()}

        diff = lookup_track(db, client, row, lookup_cfg=_cfg(field_sources=sources))

        assert diff is not None
        assert diff.after["remixer"] is None
        assert diff.after["catalog_number"] is None
        assert diff.after["label"] == "MB Label"

    def test_the_carrying_entry_supplies_its_own_remixer(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        after = _pooled_diff(
            db,
            flac_with_tags,
            {
                "rec-a": _credited(_entry("rec-a", _REL_2003), "Other Remixer"),
                "rec-b": _credited(_entry("rec-b", _REL_2002), "Own Remixer"),
            },
        )

        assert after["recording_mbid"] == "rec-b"
        assert after["remixer"] == "Own Remixer"

    def test_a_carrier_without_a_remixer_takes_the_lowest_id_entry_with_one(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        after = _pooled_diff(
            db,
            flac_with_tags,
            {
                "rec-a": _entry("rec-a", _REL_2002),
                "rec-d": _entry("rec-d", _REL_2003),
                "rec-c": _credited(_entry("rec-c", _REL_2003), "C Remixer"),
                "rec-b": _credited(_entry("rec-b", _REL_2003), "B Remixer"),
            },
        )

        assert after["recording_mbid"] == "rec-a"
        assert after["remixer"] == "B Remixer"

    def test_the_file_remixer_stays_when_no_pooled_entry_has_one(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        path = _write_silent_flac(
            tmp_path / "remix.flac",
            tags={
                "title": "Test Track",
                "artist": "Test Artist",
                "remixer": "File Remixer",
            },
        )

        after = _pooled_diff(db, path, _two_entries())

        assert after["remixer"] == "File Remixer"


# ---------------------------------------------------------------------------
# MB cache
# ---------------------------------------------------------------------------


class TestMbCache:
    def test_cache_hit_skips_mb_call(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        TrackRepo(db).update_tags(row["id"], {"recording_mbid": "rec-abc"})
        TrackRepo(db).set_mb_confidence(row["id"], 0.95, "rec-abc")
        SourceCacheRepo(db).put("mb-recording-rels", "rec-abc", _default_recording())
        row = TrackRepo(db).get_by_id(row["id"])

        client = StubClient()
        lookup_track(db, client, row, lookup_cfg=_cfg())
        assert client.mb_calls == 0

    def test_cache_miss_stores_response(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])
        lookup_track(db, client, row, lookup_cfg=_cfg())
        cached = SourceCacheRepo(db).get("mb-recording-rels", "rec-abc")
        assert cached is not None


# ---------------------------------------------------------------------------
# Decision bands
# ---------------------------------------------------------------------------


class TestDecisionBands:
    @pytest.mark.parametrize(
        "score,expected_decision,expected_confidence",
        [
            (0.95, "accept", "high"),
            (0.90, "accept", "high"),
            (0.80, "review", "medium"),
            (0.60, "review", "low"),
        ],
    )
    def test_score_to_decision(
        self,
        db: sqlite3.Connection,
        flac_with_tags: Path,
        score: float,
        expected_decision: str,
        expected_confidence: str,
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(matches=[AcoustIdMatch(score, "rec-abc")])
        diff = lookup_track(db, client, row, lookup_cfg=_cfg())
        assert diff is not None
        assert diff.decision == expected_decision
        assert diff.confidence == expected_confidence


# ---------------------------------------------------------------------------
# preserve_if_set
# ---------------------------------------------------------------------------


class TestPreserveIfSet:
    def test_bpm_preserved_when_file_has_value(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        # MB never proposes bpm anyway, but the file has "120" tagged.
        row = _register(db, flac_with_tags)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])
        diff = lookup_track(db, client, row, lookup_cfg=_cfg())
        assert diff is not None
        assert diff.after["bpm"] == "120"

    def test_artist_is_overwritten_even_if_file_had_one(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])
        diff = lookup_track(db, client, row, lookup_cfg=_cfg())
        assert diff is not None
        assert diff.after["artist"] == "MB Artist"


# ---------------------------------------------------------------------------
# Failure modes
# ---------------------------------------------------------------------------


class TestFailureModes:
    def test_no_acoustid_match_returns_none(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(matches=[])
        assert lookup_track(db, client, row, lookup_cfg=_cfg()) is None

    def test_fingerprint_error_returns_none(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        from crater.tags.errors import MBLookupError

        row = _register(db, flac_with_tags)
        client = StubClient(fingerprint_error=MBLookupError("boom"))
        assert lookup_track(db, client, row, lookup_cfg=_cfg()) is None

    def test_mb_error_returns_none(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        from crater.tags.errors import MBLookupError

        row = _register(db, flac_with_tags)
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")],
            mb_error=MBLookupError("mb down"),
        )
        assert lookup_track(db, client, row, lookup_cfg=_cfg()) is None


# ---------------------------------------------------------------------------
# The release ID already in the file
# ---------------------------------------------------------------------------


class TestAcquiredReleaseIgnored:
    def test_the_earliest_release_wins_over_the_file_release_id(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        TrackRepo(db).update_tags(row["id"], {"release_mbid": "rel-late"})
        row = TrackRepo(db).get_by_id(row["id"])

        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])
        diff = lookup_track(db, client, row, lookup_cfg=_cfg())
        assert diff is not None
        assert diff.after["release_mbid"] == "rel-early"


# ---------------------------------------------------------------------------
# Earliest release, through the tags API
# ---------------------------------------------------------------------------


def _sky_falls_down(*releases: dict) -> dict:
    return {
        "id": "rec-abc",
        "title": "Sky Falls Down (Armin van Buuren remix)",
        "artist-credit": [{"name": "OceanLab"}],
        "releases": list(releases),
    }


_SINGLE_2002 = _release(
    "rel-single",
    "Sky Falls Down",
    "2002-10-14",
    label="Anjunabeats",
    catno="ANJCDS002",
)
_PROMO_2003 = _release(
    "rel-promo",
    "Sky Falls Down (promo)",
    "2003",
    status="Promotion",
    label="Promo Pool",
    catno="PROMO-1",
)
_ALBUM_2008 = _release(
    "rel-album",
    "Sirens of the Sea",
    "2008-07-21",
    primary="Album",
    label="Anjunabeats",
    catno="ANJCD011",
)


class TestEarliestReleaseInTheDiff:
    def test_the_2002_single_supplies_album_date_and_label(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")],
            recording=_sky_falls_down(_ALBUM_2008, _PROMO_2003, _SINGLE_2002),
        )

        [diff] = generate_diff(db, [flac_with_tags], client=client)

        assert diff.after["album"] == "Sky Falls Down"
        assert diff.after["release_year"] == "2002"
        assert diff.after["release_month"] == "10"
        assert diff.after["release_day"] == "14"
        assert diff.after["label"] == "Anjunabeats"
        assert diff.after["release_mbid"] == "rel-single"
        assert diff.after["earliest_mbid"] == "rel-single"

    def test_no_official_release_proposes_no_release_fields(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")],
            recording=_sky_falls_down(_PROMO_2003),
        )

        [diff] = generate_diff(db, [flac_with_tags], client=client)

        assert diff.after["title"] == "Sky Falls Down (Armin van Buuren Remix)"
        assert diff.after["album"] == "Test Album"
        assert diff.after["release_year"] == "1996"
        assert diff.after["release_month"] == "9"
        assert diff.after["release_day"] == "23"
        assert diff.after["label"] == "Test Label"
        assert diff.after["release_mbid"] is None
        assert diff.after["earliest_mbid"] is None
        assert "release: no official release" in diff.notes

    def test_no_official_release_is_reported_even_with_nothing_to_change(
        self, tmp_path: Path, db: sqlite3.Connection
    ) -> None:
        path = _write_silent_flac(
            tmp_path / "already.flac",
            tags={
                "title": "Test Track",
                "artist": "Test Artist",
                "musicbrainz_trackid": "rec-abc",
            },
        )
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")],
            recording=_already_tagged_recording(_PROMO_2003),
        )

        diffs = generate_diff(db, [path], client=client)

        assert len(diffs) == 1
        assert diffs[0].changed_fields() == []
        assert "release: no official release" in diffs[0].notes

    def test_an_identified_track_with_nothing_to_report_is_dropped(
        self, tmp_path: Path, db: sqlite3.Connection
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

        assert generate_diff(db, [path], client=client) == []


class TestHouseStyleInTheDiff:
    def test_the_mix_descriptor_is_capitalised(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")],
            recording=_sky_falls_down(_SINGLE_2002),
        )

        [diff] = generate_diff(db, [flac_with_tags], client=client)

        assert diff.after["title"] == "Sky Falls Down (Armin van Buuren Remix)"

    def test_the_files_original_mix_is_kept(
        self, tmp_path: Path, db: sqlite3.Connection
    ) -> None:
        path = _write_silent_flac(
            tmp_path / "cola.flac",
            tags={"title": "cola (original mix)", "artist": "CamelPhat"},
        )
        recording = {
            "id": "rec-abc",
            "title": "Cola",
            "artist-credit": [{"name": "CamelPhat"}],
            "releases": [_SINGLE_2002],
        }
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")], recording=recording
        )

        [diff] = generate_diff(db, [path], client=client)

        assert diff.after["title"] == "Cola (Original Mix)"

    def test_album_and_artist_are_not_house_styled(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        recording = {
            "id": "rec-abc",
            "title": "Sky Falls Down",
            "artist-credit": [{"name": "OceanLab (dub)"}],
            "releases": [_release("rel-x", "Sky Falls Down (club mix)", "2002")],
        }
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")], recording=recording
        )

        [diff] = generate_diff(db, [flac_with_tags], client=client)

        assert diff.after["album"] == "Sky Falls Down (club mix)"
        assert diff.after["artist"] == "OceanLab (dub)"


def _already_tagged_recording(*releases: dict) -> dict:
    """The Recording whose title and artist the fixture FLAC already carries."""
    return {
        "id": "rec-abc",
        "title": "Test Track",
        "artist-credit": [{"name": "Test Artist"}],
        "releases": list(releases),
    }


_RECORDING_URL = (
    "https://musicbrainz.org/ws/2/recording/rec-abc?inc=artists+artist-rels&fmt=json"
)


def _releases_url(offset: int) -> str:
    return (
        "https://musicbrainz.org/ws/2/release?recording=rec-abc"
        f"&inc=labels+media+release-groups&limit=100&offset={offset}&fmt=json"
    )


def _two_page_payloads() -> dict[str, object]:
    """101 Releases: a page of later album issues, then the 2002 single alone."""
    albums = [
        _release(f"rel-{i:03d}", "Sirens of the Sea", "2008-07-21", primary="Album")
        for i in range(100)
    ]
    return {
        _RECORDING_URL: _sky_falls_down(),
        _releases_url(0): {
            "release-count": 101,
            "release-offset": 0,
            "releases": albums,
        },
        _releases_url(100): {
            "release-count": 101,
            "release-offset": 100,
            "releases": [_SINGLE_2002],
        },
    }


def _register_with_stored_identity(db: sqlite3.Connection, path: Path) -> None:
    """A confident recording ID already on the row, and the pool search for its
    name already cached, so no search request is made."""
    generate_diff(db, [path])
    row = TrackRepo(db).get_by_path(path.resolve())
    assert row is not None
    TrackRepo(db).update_tags(row["id"], {"recording_mbid": "rec-abc"})
    TrackRepo(db).set_mb_confidence(row["id"], 0.95, "rec-abc")
    SourceCacheRepo(db).put(
        "mb-search-100", "oceanlab|sky falls down armin van buuren remix", []
    )


class TestRealClientReleaseList:
    def test_a_release_list_longer_than_one_page_is_fetched_completely(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        _register_with_stored_identity(db, flac_with_tags)
        client = RealMbClient(fetch=FakeFetch(_two_page_payloads()))

        [diff] = generate_diff(db, [flac_with_tags], client=client)

        assert diff.after["album"] == "Sky Falls Down"
        assert diff.after["release_year"] == "2002"
        assert diff.after["label"] == "Anjunabeats"

    def test_pages_without_a_release_count_are_fetched_until_one_comes_back_empty(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        _register_with_stored_identity(db, flac_with_tags)
        payloads = _two_page_payloads()
        for offset in (0, 100):
            del payloads[_releases_url(offset)]["release-count"]  # type: ignore[attr-defined]
        payloads[_releases_url(101)] = {"release-offset": 101, "releases": []}

        [diff] = generate_diff(
            db, [flac_with_tags], client=RealMbClient(fetch=FakeFetch(payloads))
        )

        assert diff.after["album"] == "Sky Falls Down"
        assert diff.after["release_year"] == "2002"

    def test_a_second_diff_of_the_same_file_makes_no_request(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        _register_with_stored_identity(db, flac_with_tags)
        fetch = FakeFetch(_two_page_payloads())
        client = RealMbClient(fetch=fetch)

        generate_diff(db, [flac_with_tags], client=client)
        requests_after_first = list(fetch.urls)
        [second] = generate_diff(db, [flac_with_tags], client=client)

        assert requests_after_first == [
            _RECORDING_URL,
            _releases_url(0),
            _releases_url(100),
        ]
        assert fetch.urls == requests_after_first
        assert second.after["album"] == "Sky Falls Down"

    def test_a_failed_page_is_not_cached_as_a_short_list(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        _register_with_stored_identity(db, flac_with_tags)
        payloads = _two_page_payloads()
        last_page = payloads.pop(_releases_url(100))

        failed = generate_diff(
            db, [flac_with_tags], client=RealMbClient(fetch=FakeFetch(payloads))
        )
        payloads[_releases_url(100)] = last_page
        [retried] = generate_diff(
            db, [flac_with_tags], client=RealMbClient(fetch=FakeFetch(payloads))
        )

        assert failed == []
        assert retried.after["album"] == "Sky Falls Down"

    def test_a_recording_cached_before_release_data_is_fetched_again(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        _register_with_stored_identity(db, flac_with_tags)
        # What P1 cached: musicbrainzngs's shape, no status, no label data.
        SourceCacheRepo(db).put(
            "mb-recording",
            "rec-abc",
            {"id": "rec-abc", "title": "Old", "release-list": [{"id": "rel-x"}]},
        )
        fetch = FakeFetch(_two_page_payloads())

        [diff] = generate_diff(db, [flac_with_tags], client=RealMbClient(fetch=fetch))

        assert diff.after["album"] == "Sky Falls Down"
        assert _RECORDING_URL in fetch.urls

    def test_a_recording_lookup_that_fails_once_is_retried(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        _register_with_stored_identity(db, flac_with_tags)
        fetch = FakeFetch(_two_page_payloads(), failures={_RECORDING_URL: 1})

        [diff] = generate_diff(db, [flac_with_tags], client=RealMbClient(fetch=fetch))

        assert diff.after["album"] == "Sky Falls Down"

    def test_a_release_page_that_fails_once_is_retried(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        _register_with_stored_identity(db, flac_with_tags)
        fetch = FakeFetch(_two_page_payloads(), failures={_releases_url(100): 1})

        [diff] = generate_diff(db, [flac_with_tags], client=RealMbClient(fetch=fetch))

        assert diff.after["album"] == "Sky Falls Down"
        assert diff.after["release_year"] == "2002"

    def test_a_request_that_never_answers_is_tried_four_times(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        _register_with_stored_identity(db, flac_with_tags)
        dead = FakeFetch(_two_page_payloads(), failures={_RECORDING_URL: 99})

        failed = generate_diff(db, [flac_with_tags], client=RealMbClient(fetch=dead))
        [retried] = generate_diff(
            db,
            [flac_with_tags],
            client=RealMbClient(fetch=FakeFetch(_two_page_payloads())),
        )

        assert dead.urls == [_RECORDING_URL] * 4
        assert failed == []
        assert retried.after["album"] == "Sky Falls Down"


_RELEASE_URL = (
    "https://musicbrainz.org/ws/2/release/rel-abc"
    "?inc=recordings+artist-credits&fmt=json"
)
_TRACK_LIST = {
    "id": "rel-abc",
    "title": "Night Compilation",
    "artist-credit": [{"name": "Various Artists"}],
    "media": [
        {
            "position": 1,
            "format": "CD",
            "tracks": [
                {
                    "position": 3,
                    "number": "3",
                    "length": 301920,
                    "recording": {"id": "rec-abc", "length": 301000},
                }
            ],
        }
    ],
}


class TestRealClientTrackList:
    def test_the_release_is_asked_for_with_its_recordings_and_artist_credit(
        self,
    ) -> None:
        fetch = FakeFetch({_RELEASE_URL: _TRACK_LIST})

        found = RealMbClient(fetch=fetch).get_release("rel-abc")

        assert found == _TRACK_LIST
        assert fetch.calls == [(_RELEASE_URL, "musicbrainz", 1.0)]

    def test_a_response_with_no_media_list_raises(self) -> None:
        fetch = FakeFetch({_RELEASE_URL: {"id": "rel-abc", "title": "No Media"}})

        with pytest.raises(MBLookupError, match="no media list"):
            RealMbClient(fetch=fetch).get_release("rel-abc")

    def test_a_failed_request_is_retried_and_then_raises(self) -> None:
        once = FakeFetch({_RELEASE_URL: _TRACK_LIST}, failures={_RELEASE_URL: 1})
        dead = FakeFetch({_RELEASE_URL: _TRACK_LIST}, failures={_RELEASE_URL: 99})

        assert RealMbClient(fetch=once).get_release("rel-abc") == _TRACK_LIST
        with pytest.raises(MBLookupError, match="after 4 attempts"):
            RealMbClient(fetch=dead).get_release("rel-abc")
        assert dead.urls == [_RELEASE_URL] * 4


def _remixer_rel(name: str) -> dict:
    """One remixer credit as MB's JSON recording lookup returns it."""
    return {
        "type": "remixer",
        "target-type": "artist",
        "direction": "backward",
        "target-credit": "",
        "attributes": [],
        "artist": {"id": f"art-{name}", "name": name, "sort-name": name},
    }


class TestRealClientRemixer:
    def test_the_remixer_credit_comes_with_the_recording_request(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        _register_with_stored_identity(db, flac_with_tags)
        payloads = _two_page_payloads()
        payloads[_RECORDING_URL] = _sky_falls_down() | {
            "relations": [_remixer_rel("Armin van Buuren")]
        }
        fetch = FakeFetch(payloads)

        [diff] = generate_diff(db, [flac_with_tags], client=RealMbClient(fetch=fetch))

        assert fetch.urls[0] == (
            "https://musicbrainz.org/ws/2/recording/rec-abc"
            "?inc=artists+artist-rels&fmt=json"
        )
        assert diff.after["remixer"] == "Armin van Buuren"
        assert diff.after["catalog_number"] == "ANJCDS002"

    def test_a_recording_cached_before_remixer_credits_is_fetched_again(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        _register_with_stored_identity(db, flac_with_tags)
        SourceCacheRepo(db).put(
            "mb-recording-releases", "rec-abc", _sky_falls_down(_SINGLE_2002)
        )
        payloads = _two_page_payloads()
        payloads[_RECORDING_URL] = _sky_falls_down() | {
            "relations": [_remixer_rel("Armin van Buuren")]
        }
        fetch = FakeFetch(payloads)

        [diff] = generate_diff(db, [flac_with_tags], client=RealMbClient(fetch=fetch))

        assert _RECORDING_URL in fetch.urls
        assert diff.after["remixer"] == "Armin van Buuren"


_SKY_SEARCH_URL = (
    "https://musicbrainz.org/ws/2/recording?query=artist%3A%28oceanlab%29+"
    "recording%3A%28sky+falls+down+%5C%28armin+van+buuren+remix%5C%29%29"
    "&limit=100&fmt=json"
)
_TEST_TRACK_SEARCH_URL = (
    "https://musicbrainz.org/ws/2/recording?query=artist%3A%28test+artist%29+"
    "recording%3A%28test+track%29&limit=100&fmt=json"
)


class TestRealClientSearch:
    def test_one_paced_request_carries_the_escaped_query(self) -> None:
        fetch = FakeFetch({_SKY_SEARCH_URL: {"recordings": []}})

        found = RealMbClient(fetch=fetch).search_recording(
            "OceanLab", "Sky Falls Down (Armin van Buuren Remix)"
        )

        assert found == []
        assert fetch.calls == [(_SKY_SEARCH_URL, "musicbrainz", 1.0)]

    def test_hits_are_read_from_the_json_shape(self) -> None:
        payload = {
            "recordings": [
                {
                    "id": "rec-full",
                    "score": 100,
                    "length": 621000,
                    "title": "Sky Falls Down (Armin van Buuren remix)",
                    "artist-credit": [
                        {"name": "Above & Beyond", "joinphrase": " presents "},
                        {"name": "OceanLab"},
                    ],
                },
                {
                    "id": "rec-nolength",
                    "score": 87,
                    "title": "Sky Falls Down",
                    "artist-credit": [{"name": "OceanLab"}],
                },
                {"score": 90, "title": "No ID", "artist-credit": []},
                {"id": "rec-noscore", "title": "No Score", "artist-credit": []},
            ]
        }
        fetch = FakeFetch({_SKY_SEARCH_URL: payload})

        found = RealMbClient(fetch=fetch).search_recording(
            "OceanLab", "Sky Falls Down (Armin van Buuren Remix)"
        )

        assert found == [
            RecordingMatch(
                score=1.0,
                recording_id="rec-full",
                artist="Above & Beyond presents OceanLab",
                title="Sky Falls Down (Armin van Buuren remix)",
                duration_s=621.0,
            ),
            RecordingMatch(
                score=0.87,
                recording_id="rec-nolength",
                artist="OceanLab",
                title="Sky Falls Down",
                duration_s=None,
            ),
        ]

    def test_a_search_answering_on_the_fourth_try_returns_its_hits(self) -> None:
        payload = {"recordings": [{"id": "rec-late", "score": 95, "title": "T"}]}
        fetch = FakeFetch({_SKY_SEARCH_URL: payload}, failures={_SKY_SEARCH_URL: 3})

        found = RealMbClient(fetch=fetch).search_recording(
            "OceanLab", "Sky Falls Down (Armin van Buuren Remix)"
        )

        assert [m.recording_id for m in found] == ["rec-late"]
        assert fetch.urls == [_SKY_SEARCH_URL] * 4

    def test_a_search_failing_four_times_raises(self) -> None:
        payload = {"recordings": [{"id": "rec-late", "score": 95, "title": "T"}]}
        fetch = FakeFetch({_SKY_SEARCH_URL: payload}, failures={_SKY_SEARCH_URL: 4})

        with pytest.raises(MBLookupError):
            RealMbClient(fetch=fetch).search_recording(
                "OceanLab", "Sky Falls Down (Armin van Buuren Remix)"
            )
        assert fetch.urls == [_SKY_SEARCH_URL] * 4

    def test_an_answer_without_a_recording_list_raises_without_a_retry(self) -> None:
        error = {"error": "Your requests are exceeding the allowable rate limit."}
        fetch = FakeFetch({_SKY_SEARCH_URL: error})

        with pytest.raises(MBLookupError):
            RealMbClient(fetch=fetch).search_recording(
                "OceanLab", "Sky Falls Down (Armin van Buuren Remix)"
            )
        assert fetch.urls == [_SKY_SEARCH_URL]

    def test_a_diff_from_an_empty_cache_searches_then_picks_the_earliest_release(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        payloads = _two_page_payloads()
        payloads[_TEST_TRACK_SEARCH_URL] = {
            "recordings": [
                {
                    "id": "rec-abc",
                    "score": 100,
                    "length": 1000,
                    "title": "Test Track",
                    "artist-credit": [{"name": "Test Artist"}],
                }
            ]
        }
        # The pool search, asked on the matched entry's own artist and title.
        payloads[_SKY_SEARCH_URL] = {"recordings": []}
        fetch = FakeFetch(payloads)

        [diff] = generate_diff(db, [flac_with_tags], client=RealMbClient(fetch=fetch))

        assert diff.after["album"] == "Sky Falls Down"
        assert diff.after["release_year"] == "2002"
        assert diff.after["label"] == "Anjunabeats"
        assert fetch.urls[0] == _TEST_TRACK_SEARCH_URL
        assert set(fetch.urls) <= set(payloads)

    def test_a_search_cached_before_the_json_path_is_reused(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        cache = SourceCacheRepo(db)
        cache.put(
            "mb-search-100",
            "test artist|test track",
            [
                {
                    "score": 1.0,
                    "recording_id": "rec-abc",
                    "artist": "Test Artist",
                    "title": "Test Track",
                    "duration_s": 1.0,
                }
            ],
        )
        cache.put("mb-search-100", "oceanlab|sky falls down armin van buuren remix", [])
        fetch = FakeFetch(_two_page_payloads())

        [diff] = generate_diff(db, [flac_with_tags], client=RealMbClient(fetch=fetch))

        assert diff.after["album"] == "Sky Falls Down"
        assert not [
            url
            for url in fetch.urls
            if url.startswith("https://musicbrainz.org/ws/2/recording?query=")
        ]


# ---------------------------------------------------------------------------
# Enrichers
# ---------------------------------------------------------------------------


class StubSource:
    """Canned values + call counters, standing in for a network adapter."""

    def __init__(self, name: str, values: dict[str, str | None]) -> None:
        self.name = name
        self.values = values
        self.calls = 0
        self.asked: list[frozenset[str]] = []

    def propose(
        self, ctx: TrackContext, fields: frozenset[str]
    ) -> dict[str, str | None]:
        self.calls += 1
        self.asked.append(fields)
        return {f: self.values[f] for f in fields if f in self.values}


class StubGenreFetcher:
    def __init__(self, genre: str | None) -> None:
        self.genre_value = genre
        self.calls = 0

    def genre(self, recording_mbid: str) -> str | None:
        self.calls += 1
        return self.genre_value


class StubStager:
    """Hands back one canned staged image and counts what it was asked for."""

    def __init__(self, staged: Path | None) -> None:
        self.staged = staged
        self.asked: list[TrackContext] = []

    def stage(self, ctx: TrackContext, *, min_width: int = 0) -> StagedArt | None:
        self.asked.append(ctx)
        if self.staged is None:
            return None
        return StagedArt(self.staged, "coverartarchive")


class TestArt:
    def _stager(self, tmp_path: Path) -> StubStager:
        staged = tmp_path / "rel-early.png"
        staged.write_bytes(STAGED_PNG)
        return StubStager(staged)

    def test_art_is_proposed_when_the_file_has_none(
        self, db: sqlite3.Connection, flac_with_tags: Path, tmp_path: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])
        stager = self._stager(tmp_path)

        diff = lookup_track(
            db,
            client,
            row,
            lookup_cfg=_cfg(),
            art_stager=stager,  # type: ignore[arg-type]
        )

        assert diff is not None
        assert diff.art == ArtChange(stager.staged, had_art=False)
        assert [c.release_group_mbid for c in stager.asked] == ["rg-rel-early"]

    def test_existing_art_on_the_chosen_release_is_left_alone(
        self, db: sqlite3.Connection, flac_with_tags: Path, tmp_path: Path
    ) -> None:
        embed_art(flac_with_tags, ArtBlob(EXISTING_JPEG, "image/jpeg"))
        set_raw_values(flac_with_tags, "musicbrainz_albumid", ["rel-early"])
        row = _register(db, flac_with_tags)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])
        stager = self._stager(tmp_path)

        diff = lookup_track(
            db,
            client,
            row,
            lookup_cfg=_cfg(),
            art_stager=stager,  # type: ignore[arg-type]
        )

        assert diff is not None
        assert diff.art is None
        assert stager.asked == []

    def test_replace_art_proposes_over_an_existing_picture(
        self, db: sqlite3.Connection, flac_with_tags: Path, tmp_path: Path
    ) -> None:
        embed_art(flac_with_tags, ArtBlob(EXISTING_JPEG, "image/jpeg"))
        row = _register(db, flac_with_tags)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])
        stager = self._stager(tmp_path)

        diff = lookup_track(
            db,
            client,
            row,
            lookup_cfg=_cfg(replace_art=True),
            art_stager=stager,  # type: ignore[arg-type]
        )

        assert diff is not None
        assert diff.art == ArtChange(stager.staged, had_art=True)

    def test_art_alone_still_yields_a_diff(
        self, db: sqlite3.Connection, flac_with_tags: Path, tmp_path: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])
        stager = self._stager(tmp_path)

        # No field takes proposals, so every text value stays as the file has it.
        diff = lookup_track(
            db,
            client,
            row,
            lookup_cfg=_cfg(field_sources={f: () for f in TAGGABLE_FIELDS}),
            art_stager=stager,  # type: ignore[arg-type]
        )

        assert diff is not None
        assert diff.changed_fields() == []
        assert diff.art == ArtChange(stager.staged, had_art=False)

    def test_no_stager_means_no_art(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])

        diff = lookup_track(db, client, row, lookup_cfg=_cfg())

        assert diff is not None
        assert diff.art is None


class TestEnrichers:
    def test_deezer_fills_an_empty_bpm(
        self, db: sqlite3.Connection, flac_no_tags: Path
    ) -> None:
        row = _register(db, flac_no_tags)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])
        deezer = StubSource("deezer", {"bpm": "128"})

        diff = lookup_track(
            db, client, row, lookup_cfg=_cfg(), enrichers={"deezer": deezer}
        )

        assert diff is not None
        assert diff.after["bpm"] == "128"
        assert diff.sources["bpm"] == "deezer"

    def test_tagged_bpm_is_never_asked_about(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])
        deezer = StubSource("deezer", {"bpm": "128"})

        diff = lookup_track(
            db, client, row, lookup_cfg=_cfg(), enrichers={"deezer": deezer}
        )

        assert diff is not None
        assert diff.after["bpm"] == "120"
        assert all("bpm" not in asked for asked in deezer.asked)

    def test_itunes_is_not_consulted_once_deezer_has_the_genre(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])
        deezer = StubSource("deezer", {"genre": "House"})
        itunes = StubSource("itunes", {"genre": "Dance"})

        diff = lookup_track(
            db,
            client,
            row,
            lookup_cfg=_cfg(),
            enrichers={"deezer": deezer, "itunes": itunes},
        )

        assert diff is not None
        assert diff.sources["genre"] == "deezer"
        assert itunes.calls == 0

    def test_itunes_answers_when_deezer_has_no_genre(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])
        deezer = StubSource("deezer", {})
        itunes = StubSource("itunes", {"genre": "Dance"})

        diff = lookup_track(
            db,
            client,
            row,
            lookup_cfg=_cfg(),
            enrichers={"deezer": deezer, "itunes": itunes},
        )

        assert diff is not None
        assert diff.after["genre"] == "Dance"
        assert diff.sources["genre"] == "itunes"

    def test_mb_genre_is_the_last_resort(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])
        deezer = StubSource("deezer", {})
        itunes = StubSource("itunes", {})
        fetcher = StubGenreFetcher("Techno")

        diff = lookup_track(
            db,
            client,
            row,
            lookup_cfg=_cfg(),
            enrichers={"deezer": deezer, "itunes": itunes},
            mb_genre_fetcher=fetcher,  # type: ignore[arg-type]
        )

        assert diff is not None
        assert diff.after["genre"] == "Techno"
        assert diff.sources["genre"] == "musicbrainz"
        assert fetcher.calls == 1


# ---------------------------------------------------------------------------
# Unidentified tracks
# ---------------------------------------------------------------------------


class TestUnidentified:
    """MB can't name it — an extended mix, usually — but the enrichers and art
    sources search on the file's own tags, so there is still a diff to review."""

    def test_enricher_genre_survives_a_failed_identity(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient()
        deezer = StubSource("deezer", {"genre": "House"})

        diff = lookup_track(
            db,
            client,
            row,
            lookup_cfg=_cfg(fingerprint_enabled=False),
            enrichers={"deezer": deezer},
        )

        assert diff is not None
        assert diff.decision == "review"
        assert diff.confidence == "review"
        assert "identity: none" in diff.notes
        assert diff.after["genre"] == "House"
        assert diff.sources["genre"] == "deezer"

    def test_art_alone_yields_a_review_diff(
        self, db: sqlite3.Connection, flac_with_tags: Path, tmp_path: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient()
        staged = tmp_path / "deezer-42.png"
        staged.write_bytes(STAGED_PNG)

        diff = lookup_track(
            db,
            client,
            row,
            lookup_cfg=_cfg(fingerprint_enabled=False),
            art_stager=StubStager(staged),  # type: ignore[arg-type]
        )

        assert diff is not None
        assert diff.before == diff.after
        assert diff.art == ArtChange(staged, had_art=False)

    def test_nothing_proposed_is_still_a_skip(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient()

        diff = lookup_track(db, client, row, lookup_cfg=_cfg(fingerprint_enabled=False))

        assert diff is None

    def test_no_identity_skips_the_mb_fetch(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient()
        deezer = StubSource("deezer", {"genre": "House"})

        lookup_track(
            db,
            client,
            row,
            lookup_cfg=_cfg(fingerprint_enabled=False),
            enrichers={"deezer": deezer},
        )

        assert client.mb_calls == 0

    def test_identified_tracks_keep_their_score_band(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(matches=[AcoustIdMatch(0.80, "rec-abc")])

        diff = lookup_track(db, client, row, lookup_cfg=_cfg())

        assert diff is not None
        assert (diff.decision, diff.confidence) == ("review", "medium")
        assert "identity: none" not in diff.notes

    def test_identity_without_any_release_says_so_in_the_notes(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        row = _register(db, flac_with_tags)
        client = StubClient(
            matches=[AcoustIdMatch(0.95, "rec-abc")],
            recording={"id": "rec-abc", "title": "MB Title", "releases": []},
        )

        diff = lookup_track(db, client, row, lookup_cfg=_cfg())

        assert diff is not None
        assert diff.after["title"] == "MB Title"
        assert diff.after["album"] == "Test Album"
        assert diff.after["release_mbid"] is None
        assert "release: no official release" in diff.notes


# ---------------------------------------------------------------------------
# Old copies of a field become removals
# ---------------------------------------------------------------------------


class TestOldCopiesInTheDiff:
    def test_label_and_catalog_number_copies_are_proposed_as_removals(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        path = _write_silent_flac(
            tmp_path / "old.flac",
            tags={
                "title": "Test Track",
                "artist": "Test Artist",
                "organization": "Old Label",
                "catalogid": "OLD-001",
                "labelno": "OLD-002",
            },
        )
        row = _register(db, path)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])

        diff = lookup_track(db, client, row, lookup_cfg=_cfg())

        assert diff is not None
        assert diff.after["label"] == "MB Label"
        assert diff.after["catalog_number"] == "MB-1"
        assert diff.removals == [
            Removal("organization", "Old Label"),
            Removal("catalogid", "OLD-001"),
            Removal("labelno", "OLD-002"),
        ]
        assert "label: old copy under organization" in diff.notes
        assert "catalog_number: old copy under catalogid, labelno" in diff.notes

    def test_an_album_artist_copy_is_proposed_when_a_source_supplies_one(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        path = _write_silent_mp3(
            tmp_path / "old.mp3", tags={"title": "Test Track", "artist": "Test Artist"}
        )
        audio = mutagen.mp3.MP3(path)
        assert audio.tags is not None
        audio.tags.add(
            mutagen.id3.TXXX(encoding=3, desc="ALBUM ARTIST", text=["Old Artist"])
        )
        audio.save()
        row = _register(db, path)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])
        sources = LookupConfig().field_sources | {"album_artist": ("deezer",)}
        deezer = StubSource("deezer", {"album_artist": "New Album Artist"})

        diff = lookup_track(
            db,
            client,
            row,
            lookup_cfg=_cfg(field_sources=sources),
            enrichers={"deezer": deezer},
        )

        assert diff is not None
        assert diff.after["album_artist"] == "New Album Artist"
        assert diff.removals == [Removal("TXXX:ALBUM ARTIST", "Old Artist")]
        assert "album_artist: old copy under TXXX:ALBUM ARTIST" in diff.notes

    def test_a_copy_equal_to_the_proposed_value_is_still_removed(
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

        [diff] = generate_diff(db, [path], client=client)

        assert diff.changed_fields() == []
        assert diff.removals == [Removal("organization", "Test Label")]

    def test_no_source_for_the_field_means_no_removal(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        path = _write_silent_flac(
            tmp_path / "kept.flac",
            tags={
                "title": "Test Track",
                "artist": "Test Artist",
                "organization": "Old Label",
                "ensemble": "Old Artist",
            },
        )
        row = _register(db, path)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])
        sources = LookupConfig().field_sources | {"label": ()}

        diff = lookup_track(db, client, row, lookup_cfg=_cfg(field_sources=sources))

        assert diff is not None
        assert diff.removals == []
        assert "old copy" not in diff.notes


# ---------------------------------------------------------------------------
# Distributor stamps in the comments become removals
# ---------------------------------------------------------------------------


def _commented(tmp_path: Path, comments: list[str]) -> Path:
    path = _write_silent_flac(
        tmp_path / "commented.flac",
        tags={"title": "Test Track", "artist": "Test Artist"},
    )
    audio = mutagen.flac.FLAC(path)
    assert audio.tags is not None
    audio.tags["comment"] = comments
    audio.save()
    return path


class TestCommentCleanup:
    def test_a_matched_track_gets_its_stamp_removed_beside_the_field_changes(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        path = _commented(
            tmp_path,
            ["www.promo.example.net", "https://artist.bandcamp.com", "Dm - 7A"],
        )
        row = _register(db, path)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])

        diff = lookup_track(db, client, row, lookup_cfg=_cfg())

        assert diff is not None
        assert diff.decision == "accept"
        assert diff.after["title"] == "MB Title"
        assert diff.removals == [Removal("comment", "www.promo.example.net")]
        assert "comment: web address" in diff.notes

    def test_an_unmatched_track_gets_a_diff_with_only_the_removal(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        path = _commented(tmp_path, ["Free download at files.example.org"])
        row = _register(db, path)

        diff = lookup_track(db, StubClient(), row, lookup_cfg=_cfg())

        assert diff is not None
        assert (diff.decision, diff.confidence) == ("review", "review")
        assert diff.changed_fields() == []
        assert diff.removals == [
            Removal("comment", "Free download at files.example.org")
        ]
        assert diff.notes == "identity: none; comment: web address"

    def test_a_store_mark_and_a_note_are_left_alone(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        path = _commented(tmp_path, ["www.beatport.com", "8A - Energy 7"])
        row = _register(db, path)

        assert lookup_track(db, StubClient(), row, lookup_cfg=_cfg()) is None

    def test_the_stamp_list_comes_from_the_config(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        path = _commented(tmp_path, ["qxr crew", "Ripped by QXR CREW"])
        row = _register(db, path)

        diff = lookup_track(
            db, StubClient(), row, lookup_cfg=_cfg(stamps=("QXR CREW",))
        )

        assert diff is not None
        assert diff.removals == [Removal("comment", "qxr crew")]
        assert "comment: stamp list" in diff.notes

    def test_a_custom_keep_list_replaces_the_shipped_one(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        path = _commented(tmp_path, ["www.promo.example.net", "artist.bandcamp.com"])
        row = _register(db, path)

        diff = lookup_track(
            db, StubClient(), row, lookup_cfg=_cfg(keep_sites=("example.net",))
        )

        assert diff is not None
        assert diff.removals == [Removal("comment", "artist.bandcamp.com")]

    def test_stamps_follow_the_old_copies(
        self, db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        path = _commented(tmp_path, ["www.promo.example.net"])
        audio = mutagen.flac.FLAC(path)
        assert audio.tags is not None
        audio.tags["organization"] = ["Old Label"]
        audio.save()
        row = _register(db, path)
        client = StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])

        diff = lookup_track(db, client, row, lookup_cfg=_cfg())

        assert diff is not None
        assert diff.removals == [
            Removal("organization", "Old Label"),
            Removal("comment", "www.promo.example.net"),
        ]
        assert diff.notes.endswith(
            "label: old copy under organization; comment: web address"
        )
