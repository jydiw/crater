"""Pins: the Releases that carry a Track's Recording, and the one it is tagged from."""

from __future__ import annotations

import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from crater.db.repo import PinRepo, TrackRepo
from crater.tags.errors import CraterError
from crater.tags.history import _show
from crater.tags.lookup import (
    LookupConfig,
    MbClient,
    TrackReleases,
    identified_releases,
)
from crater.tags.mb_filter import catalog_number, label_entry, label_name

_UUID = re.compile(
    r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.IGNORECASE
)

_HEADER = (
    "#",
    "date",
    "format",
    "label",
    "catalog",
    "type",
    "status",
    "country",
    "title",
    "release",
    "marks",
)


@dataclass(frozen=True)
class Candidate:
    """One row of the Release list."""

    number: int
    release_id: str
    title: str | None
    date: str | None
    format: str | None
    label: str | None
    catalog_number: str | None
    type: str | None
    status: str | None
    country: str | None
    marks: tuple[str, ...]


def list_releases(
    conn: sqlite3.Connection,
    track_id: int,
    *,
    client: MbClient,
    lookup_cfg: LookupConfig,
) -> list[Candidate] | None:
    """Every Release that carries the Track's Recording; None when its file is
    missing. Raises MBLookupError when MB fails, CraterError when nothing matches."""
    found = _track_releases(conn, track_id, client, lookup_cfg)
    if found is None:
        return None
    return _candidates(found, PinRepo(conn).get(track_id))


def pin_release(
    conn: sqlite3.Connection,
    track_id: int,
    release: str,
    *,
    client: MbClient,
    lookup_cfg: LookupConfig,
) -> Candidate | None:
    """Pin the Release `release` names: a number from the list, a release ID or
    a MusicBrainz release address. Returns its list row; None when the file is
    missing. Raises CraterError, storing nothing, when it names no listed Release."""
    wanted = _release_ref(release)
    found = _track_releases(conn, track_id, client, lookup_cfg)
    if found is None:
        return None
    ids = [r["id"] for r in found.candidates]
    if not ids:
        raise CraterError(f"no release carries the recording of track {track_id}")
    if isinstance(wanted, int):
        if not 1 <= wanted <= len(ids):
            raise CraterError(
                f"no release {wanted} in the list for track {track_id} "
                f"(1 to {len(ids)})"
            )
        index = wanted - 1
    elif wanted in ids:
        index = ids.index(wanted)
    else:
        raise CraterError(
            f"release {wanted} does not carry the recording of track {track_id}"
        )
    PinRepo(conn).put(track_id, ids[index], int(time.time()))
    # The diff skips a reviewed Track, so the pin would never reach one.
    TrackRepo(conn).clear_reviewed(track_id)
    return _candidates(found, ids[index])[index]


def unpin_track(conn: sqlite3.Connection, track_id: int) -> bool:
    """Clear the Track's pin; False when it had none. A Track that had one
    returns to the diff, which tags it from the Earliest release again."""
    if not PinRepo(conn).delete(track_id):
        return False
    TrackRepo(conn).clear_reviewed(track_id)
    return True


def format_releases(candidates: list[Candidate]) -> str:
    rows = [
        (
            str(c.number),
            _show(c.date),
            _show(c.format),
            _show(c.label),
            _show(c.catalog_number),
            _show(c.type),
            _show(c.status),
            _show(c.country),
            _show(c.title),
            c.release_id,
            ", ".join(c.marks),
        )
        for c in candidates
    ]
    widths = [max(len(r[i]) for r in [_HEADER, *rows]) for i in range(len(_HEADER))]
    return "\n".join(
        "  ".join(cell.ljust(w) for cell, w in zip(row, widths, strict=True)).rstrip()
        for row in [_HEADER, *rows]
    )


def _release_ref(value: str) -> int | str:
    """A list number, or a release ID in lower case. Raises CraterError."""
    if re.fullmatch(r"[0-9]+", value):
        return int(value)
    if _UUID.fullmatch(value):
        return value.lower()
    url = urlsplit(value)
    host = url.hostname or ""
    found = re.match(rf"/release/({_UUID.pattern})(?:/|$)", url.path, re.IGNORECASE)
    if (
        found
        and url.scheme in ("http", "https")
        and (host == "musicbrainz.org" or host.endswith(".musicbrainz.org"))
    ):
        return found[1].lower()
    raise CraterError(f"not a release number, ID or MusicBrainz address: {value}")


def _track_releases(
    conn: sqlite3.Connection, track_id: int, client: MbClient, cfg: LookupConfig
) -> TrackReleases | None:
    row = TrackRepo(conn).get_by_id(track_id)
    assert row is not None
    if not Path(row["path"]).exists():
        return None
    found = identified_releases(conn, client, row, cfg)
    if found is None:
        raise CraterError(f"no MusicBrainz match for track {track_id}")
    return found


def _candidates(found: TrackReleases, pinned_id: str | None) -> list[Candidate]:
    earliest_id = found.earliest.get("id") if found.earliest else None
    return [
        _candidate(n, r, earliest_id, pinned_id)
        for n, r in enumerate(found.candidates, 1)
    ]


def _joined(values: list[str | None]) -> str | None:
    return " + ".join(v for v in dict.fromkeys(values) if v) or None


def _candidate(
    number: int,
    release: dict[str, Any],
    earliest_id: str | None,
    pinned_id: str | None,
) -> Candidate:
    group = release.get("release-group") or {}
    entry = label_entry(release)
    marks = []
    if release["id"] == earliest_id:
        marks.append("earliest")
    if release["id"] == pinned_id:
        marks.append("pinned")
    if release.get("status") != "Official":
        marks.append("not official")
    return Candidate(
        number=number,
        release_id=release["id"],
        title=release.get("title"),
        date=release.get("date") or None,
        format=_joined([m.get("format") for m in release.get("media") or []]),
        label=label_name(entry),
        catalog_number=catalog_number(entry),
        type=_joined(
            [group.get("primary-type"), *(group.get("secondary-types") or [])]
        ),
        status=release.get("status"),
        country=release.get("country"),
        marks=tuple(marks),
    )
