"""Tests for crater.tags.merge — per-field source priority and call batching."""

from __future__ import annotations

from pathlib import Path

from crater.tags.merge import (
    DEFAULT_FIELD_SOURCES,
    MergeResult,
    MetadataSource,
    TrackContext,
    merge_proposals,
)
from crater.tags.models import TAGGABLE_FIELDS


class StubSource:
    """Canned values + call counters. Only answers the fields it's asked for."""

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


def _ctx(**before: str | None) -> TrackContext:
    return TrackContext(
        path=Path("/tmp/track.flac"),
        before={f: before.get(f) for f in TAGGABLE_FIELDS},
        duration_s=None,
        recording_mbid=None,
        release_mbid=None,
    )


def _merge(
    ctx: TrackContext,
    field_order: dict[str, tuple[str, ...]],
    *sources: StubSource,
    preserve_if_set: tuple[str, ...] = (),
) -> MergeResult:
    registry: dict[str, MetadataSource] = {s.name: s for s in sources}
    return merge_proposals(ctx, field_order, registry, preserve_if_set=preserve_if_set)


# ---------------------------------------------------------------------------
# Priority
# ---------------------------------------------------------------------------


class TestPriority:
    def test_first_source_in_order_wins(self) -> None:
        first = StubSource("first", {"genre": "House"})
        second = StubSource("second", {"genre": "Techno"})
        result = _merge(_ctx(), {"genre": ("first", "second")}, first, second)
        assert result.after["genre"] == "House"
        assert result.winners["genre"] == "first"

    def test_none_falls_through_to_next_source(self) -> None:
        first = StubSource("first", {"genre": None})
        second = StubSource("second", {"genre": "Techno"})
        result = _merge(_ctx(), {"genre": ("first", "second")}, first, second)
        assert result.after["genre"] == "Techno"
        assert result.winners["genre"] == "second"

    def test_all_none_keeps_before(self) -> None:
        first = StubSource("first", {"genre": None})
        second = StubSource("second", {})
        result = _merge(
            _ctx(genre="Electronic"), {"genre": ("first", "second")}, first, second
        )
        assert result.after["genre"] == "Electronic"
        assert "genre" not in result.winners

    def test_unregistered_source_name_is_skipped(self) -> None:
        mb = StubSource("musicbrainz", {"genre": "House"})
        result = _merge(_ctx(), {"genre": ("deezer", "musicbrainz")}, mb)
        assert result.after["genre"] == "House"

    def test_empty_order_never_proposes(self) -> None:
        src = StubSource("first", {"key": "Am - 8A"})
        result = _merge(_ctx(key="Fm - 4A"), {"key": ()}, src)
        assert result.after["key"] == "Fm - 4A"
        assert src.calls == 0


# ---------------------------------------------------------------------------
# preserve_if_set
# ---------------------------------------------------------------------------


class TestPreserve:
    def test_preserved_field_consults_no_source(self) -> None:
        src = StubSource("first", {"bpm": "128"})
        result = _merge(
            _ctx(bpm="120"),
            {"bpm": ("first",)},
            src,
            preserve_if_set=("bpm",),
        )
        assert result.after["bpm"] == "120"
        assert src.calls == 0

    def test_preserved_field_still_filled_when_before_is_empty(self) -> None:
        src = StubSource("first", {"bpm": "128"})
        result = _merge(
            _ctx(), {"bpm": ("first",)}, src, preserve_if_set=("bpm",)
        )
        assert result.after["bpm"] == "128"

    def test_preserved_field_excluded_from_the_source_request(self) -> None:
        src = StubSource("first", {"bpm": "128", "genre": "House"})
        _merge(
            _ctx(bpm="120"),
            {"bpm": ("first",), "genre": ("first",)},
            src,
            preserve_if_set=("bpm",),
        )
        assert src.asked == [frozenset({"genre"})]


# ---------------------------------------------------------------------------
# Call batching
# ---------------------------------------------------------------------------


class TestCallBatching:
    def test_source_is_called_once_for_all_its_fields(self) -> None:
        src = StubSource(
            "first", {"title": "T", "artist": "A", "album": "AL"}
        )
        order = {f: ("first",) for f in ("title", "artist", "album")}
        result = _merge(_ctx(), order, src)
        assert src.calls == 1
        assert src.asked == [frozenset({"title", "artist", "album"})]
        assert result.after["album"] == "AL"

    def test_fields_already_won_are_not_requested_from_later_sources(self) -> None:
        first = StubSource("first", {"genre": "House"})
        second = StubSource("second", {"genre": "Techno", "label": "L"})
        _merge(
            _ctx(),
            {"genre": ("first", "second"), "label": ("second",)},
            first,
            second,
        )
        assert second.asked == [frozenset({"label"})]


# ---------------------------------------------------------------------------
# winners
# ---------------------------------------------------------------------------


class TestWinners:
    def test_unchanged_field_is_not_a_winner(self) -> None:
        src = StubSource("first", {"title": "Same", "artist": "New"})
        order = {"title": ("first",), "artist": ("first",)}
        result = _merge(_ctx(title="Same", artist="Old"), order, src)
        assert result.winners == {"artist": "first"}

    def test_untouched_fields_keep_their_before_values(self) -> None:
        src = StubSource("first", {"title": "New"})
        result = _merge(_ctx(title="Old", label="Mine"), {"title": ("first",)}, src)
        assert result.after["label"] == "Mine"
        assert result.after["title"] == "New"

    def test_supplied_holds_every_field_a_source_gave_a_value_for(self) -> None:
        src = StubSource("first", {"title": "Same", "artist": "New", "genre": None})
        order = {f: ("first",) for f in ("title", "artist", "genre", "label")}
        result = _merge(_ctx(title="Same", artist="Old", label="Mine"), order, src)
        assert result.supplied == {"title", "artist"}


# ---------------------------------------------------------------------------
# Date parts
# ---------------------------------------------------------------------------

_DATE_ORDER = {
    f: ("first",) for f in ("release_year", "release_month", "release_day")
}


class TestDateParts:
    def test_a_year_only_date_clears_the_files_month_and_day(self) -> None:
        src = StubSource("first", {"release_year": "2004"})
        result = _merge(
            _ctx(release_year="2002", release_month="3", release_day="4"),
            _DATE_ORDER,
            src,
        )
        assert (
            result.after["release_year"],
            result.after["release_month"],
            result.after["release_day"],
        ) == ("2004", None, None)
        assert result.winners == {
            "release_year": "first",
            "release_month": "first",
            "release_day": "first",
        }

    def test_an_unchanged_year_still_clears_the_month_and_day(self) -> None:
        src = StubSource("first", {"release_year": "2002"})
        result = _merge(
            _ctx(release_year="2002", release_month="9", release_day="23"),
            _DATE_ORDER,
            src,
        )
        assert (
            result.after["release_month"],
            result.after["release_day"],
        ) == (None, None)
        assert result.winners == {"release_month": "first", "release_day": "first"}

    def test_the_parts_come_from_the_source_that_supplied_the_year(self) -> None:
        first = StubSource("first", {"release_year": "2004"})
        second = StubSource(
            "second",
            {"release_year": "2001", "release_month": "5", "release_day": "6"},
        )
        order = {
            f: ("first", "second")
            for f in ("release_year", "release_month", "release_day")
        }
        result = _merge(_ctx(), order, first, second)
        assert (
            result.after["release_year"],
            result.after["release_month"],
            result.after["release_day"],
        ) == ("2004", None, None)
        assert result.winners == {"release_year": "first"}

    def test_no_year_supplied_leaves_the_parts_as_today(self) -> None:
        src = StubSource("first", {"release_month": "5"})
        result = _merge(
            _ctx(release_year="2002", release_month="3", release_day="4"),
            _DATE_ORDER,
            src,
        )
        assert (
            result.after["release_year"],
            result.after["release_month"],
            result.after["release_day"],
        ) == ("2002", "5", "4")

    def test_a_preserved_year_leaves_all_three_alone(self) -> None:
        src = StubSource(
            "first",
            {"release_year": "2004", "release_month": "1", "release_day": "2"},
        )
        result = _merge(
            _ctx(release_year="2002", release_month="3", release_day="4"),
            _DATE_ORDER,
            src,
            preserve_if_set=("release_year",),
        )
        assert (
            result.after["release_year"],
            result.after["release_month"],
            result.after["release_day"],
        ) == ("2002", "3", "4")

    def test_a_preserved_month_is_kept(self) -> None:
        src = StubSource("first", {"release_year": "2004"})
        result = _merge(
            _ctx(release_year="2002", release_month="3", release_day="4"),
            _DATE_ORDER,
            src,
            preserve_if_set=("release_month",),
        )
        assert (
            result.after["release_year"],
            result.after["release_month"],
            result.after["release_day"],
        ) == ("2004", "3", None)


# ---------------------------------------------------------------------------
# Default table
# ---------------------------------------------------------------------------


class TestDefaultFieldSources:
    def test_covers_every_taggable_field(self) -> None:
        assert set(DEFAULT_FIELD_SOURCES) == set(TAGGABLE_FIELDS)

    def test_track_no_comes_from_musicbrainz_and_key_is_never_proposed(self) -> None:
        assert DEFAULT_FIELD_SOURCES["track_no"] == ("musicbrainz",)
        assert DEFAULT_FIELD_SOURCES["key"] == ()

    def test_musicbrainz_alone_proposes_nothing_for_bpm(self) -> None:
        assert "musicbrainz" not in DEFAULT_FIELD_SOURCES["bpm"]
