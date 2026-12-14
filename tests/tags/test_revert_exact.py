"""Revert puts the file back exactly (ticket #22).

Each test applies a real batch over a file another tagger left in an untidy
shape — pictures with descriptions, several values under one name, a "/total"
on the track number, an album text without its Catalog number — then reverts
it and compares the raw tags mutagen reads before and after.
"""

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import mutagen
import mutagen.flac
import mutagen.id3
import pytest

from crater.db.repo import TrackRepo
from crater.tags.api import generate_diff, revert_batch
from crater.tags.models import ApplyResult, ArtChange
from tests.tags.conftest import _applier

FRONT = b"\xff\xd8\xff" + b"front cover" * 4
BACK = b"\x89PNG\r\n\x1a\n" + b"back cover" * 8


@dataclass(frozen=True)
class Track:
    path: Path
    track_id: int
    apply: Callable[..., ApplyResult]


def _set_raw(path: Path, name: str, values: list[str]) -> None:
    """Store `values` under `name` with mutagen alone, replacing what was there."""
    audio = mutagen.File(path)
    if path.suffix == ".flac":
        audio.tags[name] = values
    elif name.startswith("TXXX:"):
        audio.tags.add(
            mutagen.id3.TXXX(encoding=3, desc=name.removeprefix("TXXX:"), text=values)
        )
    else:
        audio.tags.add(mutagen.id3.Frames[name](encoding=3, text=values))
    audio.save()


def _raw(path: Path, name: str) -> list[str] | None:
    tags = mutagen.File(path).tags
    if name not in tags:
        return None
    value = tags[name]
    return list(value) if path.suffix == ".flac" else [str(t) for t in value.text]


def _add_pictures(path: Path) -> None:
    """A front cover with a description and a back cover, as a tagger leaves them."""
    audio = mutagen.File(path)
    if path.suffix == ".flac":
        for kind, desc, mime, data in (
            (3, "Front", "image/jpeg", FRONT),
            (4, "Back", "image/png", BACK),
        ):
            picture = mutagen.flac.Picture()
            picture.type, picture.desc, picture.mime, picture.data = (
                kind,
                desc,
                mime,
                data,
            )
            audio.add_picture(picture)
    else:
        audio.tags.add(
            mutagen.id3.APIC(
                encoding=3, mime="image/jpeg", type=3, desc="Front", data=FRONT
            )
        )
        audio.tags.add(
            mutagen.id3.APIC(
                encoding=0, mime="image/png", type=4, desc="Back", data=BACK
            )
        )
    audio.save()


def _pictures(path: Path) -> list[object]:
    """Every picture in file order, every field included."""
    audio = mutagen.File(path)
    if path.suffix == ".flac":
        return [p.write() for p in audio.pictures]
    return [repr(f) for f in audio.tags.getall("APIC")]


def _snapshot(path: Path) -> dict[str, object]:
    """The file's raw tags: each name's values in order, and the pictures."""
    audio = mutagen.File(path)
    if path.suffix == ".flac":
        tags: dict[str, object] = {k: audio.tags[k] for k in sorted(audio.tags.keys())}
    else:
        tags = {k: repr(f) for k, f in sorted(audio.tags.items())}
    return tags | {"pictures": _pictures(path)}


@pytest.fixture(params=["flac", "mp3", "aiff"])
def track(
    request: pytest.FixtureRequest,
    db: sqlite3.Connection,
    flac_with_tags: Path,
    mp3_with_tags: Path,
    aiff_with_tags: Path,
    tmp_path: Path,
) -> Track:
    path = {"flac": flac_with_tags, "mp3": mp3_with_tags, "aiff": aiff_with_tags}[
        request.param
    ]
    generate_diff(db, [path])
    row = TrackRepo(db).get_by_path(path.resolve())
    assert row is not None
    return Track(path, int(row["id"]), _applier(db, path, int(row["id"]), tmp_path))


def _names(path: Path) -> dict[str, str]:
    if path.suffix == ".flac":
        return {
            "artist": "artist",
            "album": "album",
            "catno": "catalognumber",
            "track": "tracknumber",
            "disc": "discnumber",
        }
    return {
        "artist": "TPE1",
        "album": "TALB",
        "catno": "TXXX:CATALOGNUMBER",
        "track": "TRCK",
        "disc": "TPOS",
    }


# ---------------------------------------------------------------------------
# Criteria 1 and 2: pictures
# ---------------------------------------------------------------------------


def test_a_pictures_description_and_type_come_back(
    db: sqlite3.Connection, track: Track, staged_art: Path
) -> None:
    audio = mutagen.File(track.path)
    if track.path.suffix == ".flac":
        picture = mutagen.flac.Picture()
        picture.type, picture.desc, picture.mime, picture.data = (
            4,
            "scan",
            "image/jpeg",
            FRONT,
        )
        audio.add_picture(picture)
    else:
        audio.tags.add(
            mutagen.id3.APIC(
                encoding=3, mime="image/jpeg", type=4, desc="scan", data=FRONT
            )
        )
    audio.save()
    before = _pictures(track.path)

    applied = track.apply(art=ArtChange(staged_art, had_art=True))
    result = revert_batch(db, applied.batch_id)

    assert result.skipped_drift == []
    assert _pictures(track.path) == before


def test_several_pictures_come_back_in_order(
    db: sqlite3.Connection, track: Track, staged_art: Path
) -> None:
    _add_pictures(track.path)
    before = _pictures(track.path)
    assert len(before) == 2

    applied = track.apply(art=ArtChange(staged_art, had_art=True))
    assert len(_pictures(track.path)) == 1
    result = revert_batch(db, applied.batch_id)

    assert result.skipped_drift == []
    assert _pictures(track.path) == before


def test_reverting_the_revert_puts_the_staged_picture_back(
    db: sqlite3.Connection, track: Track, staged_art: Path
) -> None:
    _add_pictures(track.path)
    applied = track.apply(art=ArtChange(staged_art, had_art=True))
    after_apply = _pictures(track.path)
    undone = revert_batch(db, applied.batch_id)

    redone = revert_batch(db, undone.batch_id)

    assert redone.skipped_drift == []
    assert _pictures(track.path) == after_apply


# ---------------------------------------------------------------------------
# Criteria 3, 4, 5: text tags
# ---------------------------------------------------------------------------


def test_several_values_under_one_name_come_back(
    db: sqlite3.Connection, track: Track
) -> None:
    name = _names(track.path)["artist"]
    _set_raw(track.path, name, ["First Artist", "Second Artist"])

    applied = track.apply(artist="New Artist")
    assert _raw(track.path, name) == ["New Artist"]
    result = revert_batch(db, applied.batch_id)

    assert result.skipped_drift == []
    assert _raw(track.path, name) == ["First Artist", "Second Artist"]


def test_an_album_text_apply_left_alone_is_not_reshaped(
    db: sqlite3.Connection, track: Track
) -> None:
    names = _names(track.path)
    _set_raw(track.path, names["catno"], ["CAT0"])
    album = _raw(track.path, names["album"])

    applied = track.apply(catalog_number=None)
    assert _raw(track.path, names["album"]) == album
    result = revert_batch(db, applied.batch_id)

    assert result.skipped_drift == []
    assert _raw(track.path, names["catno"]) == ["CAT0"]
    assert _raw(track.path, names["album"]) == album


def test_track_and_disc_totals_come_back(db: sqlite3.Connection, track: Track) -> None:
    names = _names(track.path)
    _set_raw(track.path, names["track"], ["3/12"])
    _set_raw(track.path, names["disc"], ["1/2"])

    applied = track.apply(track_no="4", disc_no="2")
    assert _raw(track.path, names["track"]) == ["4"]
    result = revert_batch(db, applied.batch_id)

    assert result.skipped_drift == []
    assert _raw(track.path, names["track"]) == ["3/12"]
    assert _raw(track.path, names["disc"]) == ["1/2"]


# ---------------------------------------------------------------------------
# Criterion 6: reviewed mark
# ---------------------------------------------------------------------------


def test_a_reverted_track_is_no_longer_reviewed(
    db: sqlite3.Connection, track: Track
) -> None:
    applied = track.apply(title="New Title")
    row = TrackRepo(db).get_by_id(track.track_id)
    assert row is not None and row["tags_reviewed_at"] is not None

    revert_batch(db, applied.batch_id)

    row = TrackRepo(db).get_by_id(track.track_id)
    assert row is not None
    assert row["tags_reviewed_at"] is None


# ---------------------------------------------------------------------------
# Criterion 7: the whole file
# ---------------------------------------------------------------------------


def test_the_raw_tags_after_revert_equal_those_before_apply(
    db: sqlite3.Connection, track: Track, staged_art: Path
) -> None:
    names = _names(track.path)
    _add_pictures(track.path)
    _set_raw(track.path, names["artist"], ["First Artist", "Second Artist"])
    _set_raw(track.path, names["catno"], ["CAT0"])
    _set_raw(track.path, names["track"], ["3/12"])
    _set_raw(track.path, names["disc"], ["1/2"])
    before = _snapshot(track.path)

    applied = track.apply(
        art=ArtChange(staged_art, had_art=True),
        artist="New Artist",
        catalog_number=None,
        track_no="4",
        disc_no="2",
        title="New Title",
    )
    assert applied.errors == []
    # Another tool writes its own tag after the apply; revert leaves it.
    other = "serato_markers" if track.path.suffix == ".flac" else "TXXX:SERATO"
    _set_raw(track.path, other, ["cue data"])
    result = revert_batch(db, applied.batch_id)

    assert result.errors == []
    assert result.skipped_drift == []
    after = _snapshot(track.path)
    assert _raw(track.path, other) == ["cue data"]
    del after[other]
    assert after == before
