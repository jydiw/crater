"""Multi-source field merge.

Each source proposes values for the fields it can speak to; `merge_proposals`
picks a winner per field from a priority list. A source is asked at once for
every field it might answer, so an adapter can hide a single API call behind
`propose` without the merge loop fanning out one request per field. A field is
left out until every source ahead of it in that field's order has been asked,
so the source is asked again for it only when those came up empty.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from crater.tags.models import TAGGABLE_FIELDS


@dataclass(frozen=True)
class TrackContext:
    """What a source gets to identify the track.

    `notes` is append-only: sources add human-readable lines (why they matched,
    what they had to guess) that end up in the diff CSV.
    """

    path: Path
    before: dict[str, str | None]
    duration_s: float | None
    recording_mbid: str | None
    notes: list[str] = field(default_factory=list)
    # For the art sources: the chosen Release when the Cover Art Archive may
    # have its front, the Release group's digital issue, and the group.
    release_mbid: str | None = None
    digital_mbid: str | None = None
    release_group_mbid: str | None = None


class MetadataSource(Protocol):
    name: str

    def propose(
        self, ctx: TrackContext, fields: frozenset[str]
    ) -> dict[str, str | None]: ...


@dataclass
class StaticSource:
    """A source over an already-fetched payload's tags. No network."""

    name: str
    values: dict[str, str | None]

    def propose(
        self, ctx: TrackContext, fields: frozenset[str]
    ) -> dict[str, str | None]:
        return {f: self.values[f] for f in fields if f in self.values}


# Per-field source priority, highest first. Empty tuple = never proposed, so the
# file's existing value always survives.
DEFAULT_FIELD_SOURCES: dict[str, tuple[str, ...]] = {
    "title": ("musicbrainz",),
    "artist": ("musicbrainz",),
    "remixer": ("musicbrainz",),
    "album": ("musicbrainz",),
    "album_artist": ("musicbrainz",),
    "release_year": ("musicbrainz",),
    "release_month": ("musicbrainz",),
    "release_day": ("musicbrainz",),
    "track_no": ("musicbrainz",),
    "disc_no": ("musicbrainz",),
    "genre": ("deezer", "itunes", "musicbrainz"),
    "label": ("musicbrainz",),
    "catalog_number": ("musicbrainz",),
    "key": (),
    "bpm": ("deezer",),
    "recording_mbid": ("musicbrainz",),
    "release_mbid": ("musicbrainz",),
    "earliest_mbid": ("musicbrainz",),
}


_DATE_PARTS = ("release_month", "release_day")


@dataclass
class MergeResult:
    after: dict[str, str | None]
    # Fields whose value changed, and the source that changed each.
    winners: dict[str, str]
    # Fields any source gave a value for, changed or not.
    supplied: set[str]


def merge_proposals(
    ctx: TrackContext,
    field_order: dict[str, tuple[str, ...]],
    sources: dict[str, MetadataSource],
    *,
    preserve_if_set: tuple[str, ...],
) -> MergeResult:
    """Resolve each taggable field to its highest-priority available proposal.

    Sources named in `field_order` but absent from `sources` are skipped: the
    priority table lists every source crater knows about, not just the ones
    configured for this run.
    """
    after = dict(ctx.before)
    winners: dict[str, str] = {}
    resolved: set[str] = set()
    proposals: dict[str, dict[str, str | None]] = {}
    asked: dict[str, frozenset[str]] = {}
    year_source: str | None = None

    def preserved(name: str) -> bool:
        # A kept year keeps its month and day, so the date stays one Release's.
        if name in _DATE_PARTS and preserved("release_year"):
            return True
        return name in preserve_if_set and bool(ctx.before.get(name))

    def ahead_asked(f: str, source_name: str) -> bool:
        order = field_order[f]
        return all(
            s not in sources or f in asked.get(s, ())
            for s in order[: order.index(source_name)]
        )

    def wanted_from(source_name: str) -> frozenset[str]:
        return frozenset(
            f
            for f in TAGGABLE_FIELDS
            if source_name in field_order.get(f, ())
            and f not in resolved
            and not preserved(f)
            and f not in asked.get(source_name, ())
            and ahead_asked(f, source_name)
        )

    for field_name in TAGGABLE_FIELDS:
        if preserved(field_name):
            continue
        for source_name in field_order.get(field_name, ()):
            source = sources.get(source_name)
            if source is None:
                continue
            if field_name not in asked.get(source_name, ()):
                wanted = wanted_from(source_name)
                proposals.setdefault(source_name, {}).update(
                    source.propose(ctx, wanted)
                )
                asked[source_name] = asked.get(source_name, frozenset()) | wanted
            value = proposals[source_name].get(field_name)
            if value is None:
                continue
            resolved.add(field_name)
            after[field_name] = value
            if value != ctx.before.get(field_name):
                winners[field_name] = source.name
            if field_name == "release_year":
                year_source = source_name
            break

    # A date mixed from two Releases is wrong, so the source that supplies the
    # year supplies the month and day too, empty when it has none.
    if year_source is not None:
        for part in _DATE_PARTS:
            if preserved(part):
                continue
            after[part] = proposals[year_source].get(part)
            winners.pop(part, None)
            if after[part] != ctx.before.get(part):
                winners[part] = sources[year_source].name

    return MergeResult(after=after, winners=winners, supplied=resolved)
