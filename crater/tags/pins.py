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
    track_ids: list[int],
    *,
    client: MbClient,
    lookup_cfg: LookupConfig,
) -> list[Candidate] | None:
    """Every Release that carries the Recording of each named Track whose file
    exists; None when every file is missing. Raises MBLookupError when MB
    fails, CraterError when a Track matches nothing."""
    found = _tracks_releases(conn, track_ids, client, lookup_cfg)
    if not found:
        return None
    pins = PinRepo(conn)
    return _candidates(list(found.values()), [_pinned_id(pins.get(t)) for t in found])


def pin_release(
    conn: sqlite3.Connection,
    track_ids: list[int],
    release: str,
    *,
    client: MbClient,
    lookup_cfg: LookupConfig,
) -> Candidate | None:
    """Pin each named Track whose file exists to the Release `release` names: a
    number from the shared list, a release ID or a MusicBrainz release address.
    More than one Track named is a group pin. Returns the Release's list row;
    None when every file is missing. Raises CraterError, storing nothing, when
    the Release does not carry every Track's Recording."""
    wanted = _release_ref(release)
    found = _tracks_releases(conn, track_ids, client, lookup_cfg)
    if not found:
        return None
    named = tracks_named(list(found))
    shared = _candidates(list(found.values()), [None] * len(found))
    ids = [c.release_id for c in shared]
    if not ids:
        raise CraterError(f"no release carries the recording of {named}")
    if isinstance(wanted, int):
        if not 1 <= wanted <= len(ids):
            raise CraterError(
                f"no release {wanted} in the list for {named} (1 to {len(ids)})"
            )
        index = wanted - 1
    elif wanted in ids:
        index = ids.index(wanted)
    else:
        lacking = [
            t for t, f in found.items() if all(r["id"] != wanted for r in f.candidates)
        ]
        raise CraterError(
            f"release {wanted} does not carry the recording of {tracks_named(lacking)}"
        )
    grouped = len(set(track_ids)) > 1
    now = int(time.time())
    for track_id in found:
        PinRepo(conn).put(track_id, ids[index], now, grouped=grouped)
        # The diff skips a reviewed Track, so the pin would never reach one.
        TrackRepo(conn).clear_reviewed(track_id)
    return _candidates(list(found.values()), [ids[index]] * len(found))[index]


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


def _tracks_releases(
    conn: sqlite3.Connection, track_ids: list[int], client: MbClient, cfg: LookupConfig
) -> dict[int, TrackReleases]:
    """Each named Track whose file exists, once, with its Releases."""
    found: dict[int, TrackReleases] = {}
    for track_id in dict.fromkeys(track_ids):
        row = TrackRepo(conn).get_by_id(track_id)
        assert row is not None
        if not Path(row["path"]).exists():
            continue
        releases = identified_releases(conn, client, row, cfg)
        if releases is None:
            raise CraterError(f"no MusicBrainz match for track {track_id}")
        found[track_id] = releases
    return found


def tracks_named(track_ids: list[int]) -> str:
    if len(track_ids) == 1:
        return f"track {track_ids[0]}"
    return "tracks " + ", ".join(map(str, track_ids))


def _pinned_id(pin: sqlite3.Row | None) -> str | None:
    return None if pin is None else pin["release_mbid"]


def _candidates(
    found: list[TrackReleases], pinned_ids: list[str | None]
) -> list[Candidate]:
    """The Releases every Track's list holds, in that shared order. A mark
    other than `not official` shows only when it holds for every Track."""
    shared = set.intersection(*({r["id"] for r in f.candidates} for f in found))
    earliest = {f.earliest.get("id") if f.earliest else None for f in found}
    earliest_id = earliest.pop() if len(earliest) == 1 else None
    pinned_id = pinned_ids[0] if len(set(pinned_ids)) == 1 else None
    releases = [r for r in found[0].candidates if r["id"] in shared]
    return [_candidate(n, r, earliest_id, pinned_id) for n, r in enumerate(releases, 1)]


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
