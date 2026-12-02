from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal


@dataclass(frozen=True)
class TrackTags:
    title: str | None = None
    artist: str | None = None
    remixer: str | None = None
    album: str | None = None
    album_artist: str | None = None
    release_year: int | None = None
    release_month: int | None = None
    release_day: int | None = None
    track_no: int | None = None
    disc_no: int | None = None
    genre: str | None = None
    label: str | None = None
    catalog_number: str | None = None
    key: str | None = None
    bpm: float | None = None
    recording_mbid: str | None = None
    release_mbid: str | None = None
    earliest_mbid: str | None = None
    source_note: str | None = None
    # The album tag's text as the file holds it, Catalog number prefix and all;
    # file-only, so two tags with the same fields compare equal.
    album_tag: str | None = field(default=None, compare=False)


# Fields written to/from file tags (ordered for CSV readability)
TAGGABLE_FIELDS: tuple[str, ...] = (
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
)


Decision = Literal["accept", "reject", "review"]
Confidence = Literal["high", "medium", "low", "review"]


@dataclass(frozen=True)
class ArtChange:
    """Cover art proposed for one track: the image staged on disk at diff time,
    plus whether the file already carried a picture back then."""
    staged: Path
    had_art: bool
    source: str = "coverartarchive"


@dataclass(frozen=True)
class Removal:
    """One tag value to take out of a file: the tag name as the file has it and
    that value's text exactly as stored, so apply can check it is still there."""
    name: str
    text: str


# Prefixes the tag name in the field of a change row that records a removed tag.
REMOVED_PREFIX = "removed:"


@dataclass
class TrackDiff:
    """One track's proposed tag changes. CSV rendering is two rows (before/after)."""
    track_id: int
    path: Path
    decision: Decision
    confidence: Confidence
    before: dict[str, str | None]
    after: dict[str, str | None]
    notes: str = ""
    sources: dict[str, str] = field(default_factory=dict)
    art: ArtChange | None = None
    removals: list[Removal] = field(default_factory=list)
    # Column -> checksum of the "after" cell as the diff wrote it; None when
    # the CSV predates the proposed row.
    proposed: dict[str, str] | None = None

    def changed_fields(self) -> list[tuple[str, str | None, str | None]]:
        return [
            (f, self.before.get(f), self.after.get(f))
            for f in TAGGABLE_FIELDS
            if self.before.get(f) != self.after.get(f)
        ]


@dataclass
class ApplyResult:
    batch_id: int
    applied: int = 0
    skipped_review: int = 0
    skipped_drift: list[tuple[int, str]] = field(default_factory=list)
    skipped_missing: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass
class RevertResult:
    batch_id: int
    reverted: int = 0
    skipped_drift: list[tuple[int, str]] = field(default_factory=list)
    skipped_missing: list[int] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class HistoryEntry:
    id: int
    track_id: int
    field: str
    old_value: str | None
    new_value: str | None
    changed_at: int
    source: str
    batch_id: int
