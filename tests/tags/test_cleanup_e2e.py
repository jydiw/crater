"""Distributor stamps end to end: diff, CSV, apply, file, history, revert, file."""

from __future__ import annotations

import csv
import sqlite3
from collections.abc import Callable
from pathlib import Path

import mutagen.aiff
import mutagen.flac
import mutagen.id3
import mutagen.mp3
import pytest

from crater.db.repo import ChangeRepo
from crater.tags.api import (
    apply_diff,
    generate_diff,
    read_diff_csv,
    revert_batch,
    write_diff_csv,
)
from crater.tags.errors import MBLookupError
from crater.tags.lookup import LookupConfig
from crater.tags.models import Removal
from tests.conftest import _write_silent_flac
from tests.tags.conftest import _write_silent_aiff, _write_silent_mp3, raw_values
from tests.tags.test_lookup import StubClient, _search_match

_OWN_TAGS = {"title": "Test Track", "artist": "Test Artist"}
_MULTI_LINE = "QXR CREW\r\nfiles.example.org"
_SHOP = "Visit https://artist.bandcamp.com"
_CFG = LookupConfig(stamps=("Zentrovia Promo",))


def _flac(tmp_path: Path) -> Path:
    path = _write_silent_flac(tmp_path / "track.flac", tags=_OWN_TAGS)
    audio = mutagen.flac.FLAC(path)
    assert audio.tags is not None
    audio.tags["comment"] = [
        "www.promo.example.net",
        "Dm - 7A",
        _SHOP,
    ]
    audio.tags["description"] = [_MULTI_LINE, "zentrovia promo"]
    audio.save()
    return path


def _mp3(tmp_path: Path) -> Path:
    path = _write_silent_mp3(tmp_path / "track.mp3", tags=_OWN_TAGS)
    audio = mutagen.mp3.MP3(path)
    assert audio.tags is not None
    for desc, texts in [
        ("", ["www.promo.example.net", "Dm - 7A"]),
        ("Promo", [_MULTI_LINE, "zentrovia promo"]),
        ("Shop", [_SHOP]),
    ]:
        audio.tags.add(mutagen.id3.COMM(encoding=3, lang="eng", desc=desc, text=texts))
    audio.save()
    return path


def _aiff(tmp_path: Path) -> Path:
    path = _write_silent_aiff(tmp_path / "track.aiff", tags=_OWN_TAGS)
    audio = mutagen.aiff.AIFF(path)
    assert audio.tags is not None
    for desc, texts in [
        ("", ["www.promo.example.net", "Dm - 7A"]),
        ("Promo", [_MULTI_LINE, "zentrovia promo"]),
        ("Shop", [_SHOP]),
    ]:
        audio.tags.add(mutagen.id3.COMM(encoding=3, lang="eng", desc=desc, text=texts))
    audio.save()
    return path


# Per suffix: the name holding the address stamp, the name holding the
# multi-line stamp and the stamp-list entry.
_NAMES = {
    ".flac": ("comment", "description"),
    ".mp3": ("COMM::eng", "COMM:Promo:eng"),
}
_AFTER_APPLY: dict[str, dict[str, list[str] | None]] = {
    ".flac": {"comment": ["Dm - 7A", _SHOP], "description": None},
    ".mp3": {
        "COMM::eng": ["Dm - 7A"],
        "COMM:Promo:eng": None,
        "COMM:Shop:eng": [_SHOP],
    },
}
# Restored values go after the ones the file still holds.
_AFTER_REVERT: dict[str, dict[str, list[str] | None]] = {
    ".flac": {
        "comment": ["Dm - 7A", _SHOP, "www.promo.example.net"],
        "description": [_MULTI_LINE, "zentrovia promo"],
    },
    ".mp3": {
        "COMM::eng": ["Dm - 7A", "www.promo.example.net"],
        "COMM:Promo:eng": [_MULTI_LINE, "zentrovia promo"],
        "COMM:Shop:eng": [_SHOP],
    },
}
# AIFF holds the same ID3 frames as MP3.
_NAMES[".aiff"] = _NAMES[".mp3"]
_AFTER_APPLY[".aiff"] = _AFTER_APPLY[".mp3"]
_AFTER_REVERT[".aiff"] = _AFTER_REVERT[".mp3"]


def _state(path: Path) -> dict[str, list[str] | None]:
    return {name: raw_values(path, name) for name in _AFTER_APPLY[path.suffix]}


_FORMATS = pytest.mark.parametrize(
    "make", [_flac, _mp3, _aiff], ids=["flac", "mp3", "aiff"]
)


def _approve(out: Path, drop: str | None = None) -> None:
    """Accept the diff, as the user does by editing the CSV; `drop` deletes the
    removal line starting with it."""
    with out.open(newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        fieldnames = reader.fieldnames
        rows = list(reader)
    assert fieldnames is not None
    after = next(r for r in rows if r["row_kind"] == "after")
    after["decision"] = "accept"
    if drop is not None:
        after["removals"] = "\n".join(
            line for line in after["removals"].split("\n") if not line.startswith(drop)
        )
    with out.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


@_FORMATS
def test_stamps_are_removed_logged_and_written_back(
    db: sqlite3.Connection, tmp_path: Path, make: Callable[[Path], Path]
) -> None:
    path = make(tmp_path)
    main, promo = _NAMES[path.suffix]

    [diff] = generate_diff(db, [path], client=StubClient(), lookup_cfg=_CFG)
    out = tmp_path / "diff.csv"
    write_diff_csv([diff], out)
    [loaded] = read_diff_csv(out)

    assert loaded.removals == [
        Removal(main, "www.promo.example.net"),
        Removal(promo, _MULTI_LINE),
        Removal(promo, "zentrovia promo"),
    ]

    _approve(out)
    applied = apply_diff(db, out)

    assert applied.errors == []
    assert applied.skipped_drift == []
    assert applied.applied == 3
    assert _state(path) == _AFTER_APPLY[path.suffix]
    rows = ChangeRepo(db).get_by_batch(applied.batch_id)
    assert [
        (c["field"], c["old_value"], c["new_value"], c["source"]) for c in rows
    ] == [
        (f"removed:{main}", "www.promo.example.net", None, "cleanup"),
        (f"removed:{promo}", _MULTI_LINE, None, "cleanup"),
        (f"removed:{promo}", "zentrovia promo", None, "cleanup"),
    ]

    reverted = revert_batch(db, applied.batch_id)

    assert reverted.errors == []
    assert reverted.skipped_drift == []
    assert reverted.reverted == 3
    assert _state(path) == _AFTER_REVERT[path.suffix]


@_FORMATS
def test_a_deleted_line_keeps_that_stamp(
    db: sqlite3.Connection, tmp_path: Path, make: Callable[[Path], Path]
) -> None:
    path = make(tmp_path)
    main, promo = _NAMES[path.suffix]

    [diff] = generate_diff(db, [path], client=StubClient(), lookup_cfg=_CFG)
    out = tmp_path / "diff.csv"
    write_diff_csv([diff], out)
    _approve(out, drop=f"{main} = ")
    applied = apply_diff(db, out)

    assert applied.errors == []
    assert applied.applied == 2
    assert "www.promo.example.net" in (raw_values(path, main) or [])
    assert raw_values(path, promo) is None


def test_a_comment_description_holding_the_separator_is_removed(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    path = _write_silent_mp3(tmp_path / "track.mp3", tags=_OWN_TAGS)
    audio = mutagen.mp3.MP3(path)
    assert audio.tags is not None
    audio.tags.add(
        mutagen.id3.COMM(
            encoding=3, lang="eng", desc="a = b", text=["www.promo.example.net"]
        )
    )
    audio.save()

    [diff] = generate_diff(db, [path], client=StubClient())
    out = tmp_path / "diff.csv"
    write_diff_csv([diff], out)
    _approve(out)
    applied = apply_diff(db, out)

    assert applied.errors == []
    assert applied.skipped_drift == []
    assert applied.applied == 1
    assert raw_values(path, "COMM:a = b:eng") is None


def test_a_cleanup_only_apply_leaves_the_track_open_to_lookup(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    path = _write_silent_flac(tmp_path / "track.flac", tags=_OWN_TAGS)
    audio = mutagen.flac.FLAC(path)
    assert audio.tags is not None
    audio.tags["comment"] = ["www.promo.example.net"]
    audio.save()

    # A failed search leaves no cached answer, so the later lookup searches again.
    failing = StubClient(search_error=MBLookupError("MusicBrainz is down"))
    [diff] = generate_diff(db, [path], client=failing)
    assert diff.changed_fields() == []
    out = tmp_path / "diff.csv"
    write_diff_csv([diff], out)
    _approve(out)
    assert apply_diff(db, out).applied == 1

    matching = StubClient(search_matches=[_search_match()])
    [later] = generate_diff(db, [path], client=matching)

    assert later.changed_fields() != []


# Invented payloads, shaped like what Serato and Traktor store.
_SERATO = b"application/octet-stream\x00\x00Serato Markers2\x00\x01\x01QUJD\x00\xff"
_TRAKTOR = b"DMRT\x00\x00\x01\x00\xfe\xed\xfa\xce"


@pytest.mark.parametrize("v2_version", [4, 3], ids=["id3v2.4", "id3v2.3"])
def test_mp3_dj_software_frames_are_untouched(
    db: sqlite3.Connection, tmp_path: Path, v2_version: int
) -> None:
    path = _write_silent_mp3(tmp_path / "dj.mp3", tags=_OWN_TAGS)
    audio = mutagen.mp3.MP3(path)
    assert audio.tags is not None
    audio.tags.add(
        mutagen.id3.GEOB(
            encoding=0,
            mime="application/octet-stream",
            filename="",
            desc="Serato Markers2",
            data=_SERATO,
        )
    )
    audio.tags.add(mutagen.id3.PRIV(owner="TRAKTOR4", data=_TRAKTOR))
    audio.tags.add(
        mutagen.id3.COMM(
            encoding=3, lang="eng", desc="", text=["www.promo.example.net"]
        )
    )
    audio.save(v2_version=v2_version)

    def dj_frames() -> list[bytes]:
        tags = mutagen.mp3.MP3(path).tags
        assert tags is not None
        frames = tags.getall("GEOB") + tags.getall("PRIV")
        assert len(frames) == 2
        return [frame._writeData() for frame in frames]

    before = dj_frames()
    [diff] = generate_diff(db, [path], client=StubClient())
    assert diff.removals == [Removal("COMM::eng", "www.promo.example.net")]
    out = tmp_path / "diff.csv"
    write_diff_csv([diff], out)
    _approve(out)

    applied = apply_diff(db, out)

    assert applied.errors == []
    assert applied.applied == 1
    assert raw_values(path, "COMM::eng") is None
    assert dj_frames() == before
    tags = mutagen.mp3.MP3(path).tags
    assert tags is not None
    assert tags["GEOB:Serato Markers2"].data == _SERATO
    assert tags.getall("PRIV")[0].data == _TRAKTOR

    reverted = revert_batch(db, applied.batch_id)

    assert reverted.errors == []
    assert raw_values(path, "COMM::eng") == ["www.promo.example.net"]
    assert dj_frames() == before


def test_flac_dj_software_comments_are_untouched(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    serato = "YXBwbGljYXRpb24vb2N0ZXQtc3RyZWFtAABTZXJhdG8gTWFya2VyczIA\nAQFRVUpE"
    cuesheet = 'FILE "dj.flac" WAVE\n  TRACK 01 AUDIO\n    INDEX 01 00:00:00\n'
    path = _write_silent_flac(tmp_path / "dj.flac", tags=_OWN_TAGS)
    audio = mutagen.flac.FLAC(path)
    assert audio.tags is not None
    audio.tags["serato_markers_v2"] = [serato]
    audio.tags["cuesheet"] = [cuesheet]
    audio.tags["comment"] = ["www.promo.example.net"]
    audio.save()

    [diff] = generate_diff(db, [path], client=StubClient())
    assert diff.removals == [Removal("comment", "www.promo.example.net")]
    out = tmp_path / "diff.csv"
    write_diff_csv([diff], out)
    _approve(out)

    applied = apply_diff(db, out)

    assert applied.errors == []
    assert applied.applied == 1
    assert raw_values(path, "comment") is None
    assert raw_values(path, "serato_markers_v2") == [serato]
    assert raw_values(path, "cuesheet") == [cuesheet]
