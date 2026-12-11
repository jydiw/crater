"""Bandcamp purchases: the file's tags and art are kept, only empty fields fill."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import mutagen
import mutagen.flac
import mutagen.id3
import pytest

from crater.db.repo import PinRepo
from crater.tags.api import apply_diff, generate_diff, revert_batch, write_diff_csv
from crater.tags.art import ArtBlob, embed_art
from crater.tags.cleanup import is_bandcamp_mark
from crater.tags.diff import _register_track
from crater.tags.io import write_tags
from crater.tags.lookup import AcoustIdMatch, LookupConfig
from crater.tags.models import TAGGABLE_FIELDS, Removal, TrackDiff, TrackTags
from tests.conftest import _write_silent_flac
from tests.tags.conftest import _write_silent_aiff, _write_silent_mp3, raw_values
from tests.tags.test_lookup import (
    EXISTING_JPEG,
    STAGED_PNG,
    StubClient,
    StubSource,
    StubStager,
)

_MARK = "Visit https://someartist.bandcamp.com"
_KEPT = "bandcamp: file's tags kept"


@pytest.mark.parametrize(
    "text",
    [
        _MARK,
        "Visit http://someartist.bandcamp.com",
        "Visit https://bandcamp.com",
        "Visit https://someartist.bandcamp.com/album/some-album",
    ],
)
def test_the_mark_bandcamp_writes_is_a_purchase(text: str) -> None:
    assert is_bandcamp_mark(text)


@pytest.mark.parametrize(
    "text",
    [
        "https://someartist.bandcamp.com",
        "Visit someartist.bandcamp.com",
        "Visit ftp://someartist.bandcamp.com",
        "Bought on Bandcamp",
        "Visit https://someartist.bandcamp.com for more",
        "Visit https://notbandcamp.com",
        "Visit https://someartist.bandcamp.com.example.net",
        "visit https://someartist.bandcamp.com",
        "Free download: Visit https://someartist.bandcamp.com",
    ],
)
def test_any_other_mention_of_bandcamp_is_not(text: str) -> None:
    assert not is_bandcamp_mark(text)


_MAKERS = {".flac": _write_silent_flac, ".mp3": _write_silent_mp3}
_MAKERS[".aiff"] = _write_silent_aiff
_FORMATS = pytest.mark.parametrize("suffix", list(_MAKERS))


def _album_name(path: Path) -> str:
    return "album" if path.suffix == ".flac" else "TALB"


def _catno_name(path: Path) -> str:
    return "catalognumber" if path.suffix == ".flac" else "TXXX:CATALOGNUMBER"


def _add_comments(path: Path, texts: list[str]) -> None:
    audio = mutagen.File(path)
    assert audio.tags is not None
    if path.suffix == ".flac":
        audio.tags["comment"] = texts
    else:
        audio.tags.add(mutagen.id3.COMM(encoding=3, lang="eng", desc="", text=texts))
    audio.save()


def _file(
    tmp_path: Path, suffix: str, *, marked: bool = True, **fields: object
) -> Path:
    """A file holding exactly `fields`, and the Bandcamp mark when `marked`."""
    path = _MAKERS[suffix](tmp_path / f"track{suffix}")
    write_tags(path, TrackTags(**fields), None)  # type: ignore[arg-type]
    if marked:
        _add_comments(path, [_MARK])
    return path


def _purchase(tmp_path: Path, suffix: str, **fields: object) -> Path:
    return _file(
        tmp_path,
        suffix,
        **(
            {"title": "Own Title", "artist": "Own Artist", "album": "Own Album"}
            | fields
        ),
    )


def _client() -> StubClient:
    return StubClient(matches=[AcoustIdMatch(0.95, "rec-abc")])


def _snapshot(path: Path) -> list[tuple[str, str]]:
    tags = mutagen.File(path).tags
    assert tags is not None
    if path.suffix == ".flac":
        return sorted(tags)
    return sorted((k, str(v)) for k, v in tags.items())


def _apply(db: sqlite3.Connection, diffs: list[TrackDiff], tmp_path: Path) -> int:
    out = tmp_path / "diff.csv"
    write_diff_csv(diffs, out)
    result = apply_diff(db, out)
    assert result.errors == result.skipped_drift == []
    return result.batch_id


@_FORMATS
def test_set_fields_are_kept_for_every_source_and_empty_ones_filled(
    db: sqlite3.Connection, tmp_path: Path, suffix: str
) -> None:
    # MB proposes "Own Title (Extended Mix)" in House style and its own artist,
    # album and full date; Deezer a genre and a BPM.
    path = _purchase(
        tmp_path,
        suffix,
        title="own title (extended mix)",
        release_year=2019,
        genre="Own Genre",
    )
    deezer = StubSource("deezer", {"genre": "House", "bpm": "128"})

    [diff] = generate_diff(db, [path], client=_client(), enrichers={"deezer": deezer})

    kept = ("title", "artist", "album", "release_year", "genre")
    assert {f: diff.after[f] for f in kept} == {f: diff.before[f] for f in kept}
    assert diff.after["release_month"] is None
    assert diff.after["release_day"] is None
    assert diff.after["label"] == "MB Label"
    assert diff.after["catalog_number"] == "MB-1"
    assert diff.after["recording_mbid"] == "rec-abc"
    assert diff.after["release_mbid"] == "rel-early"
    assert diff.after["bpm"] == "128"
    assert _KEPT in diff.notes.split("; ")
    assert "album: written as" not in diff.notes


def test_a_pinned_release_fills_only_empty_fields(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    path = _purchase(tmp_path, ".flac", release_year=2019, release_month=5)
    track_id = _register_track(db, path.resolve())
    PinRepo(db).put(track_id, "rel-late", 0, grouped=False)

    [diff] = generate_diff(db, [path], client=_client())

    assert "release: pinned" in diff.notes
    assert diff.after["album"] == "Own Album"
    assert (
        diff.after["release_year"],
        diff.after["release_month"],
        diff.after["release_day"],
    ) == ("2019", "5", None)
    assert diff.after["release_mbid"] == "rel-late"


@_FORMATS
def test_diff_apply_revert_never_reshapes_the_album_and_restores_every_tag(
    db: sqlite3.Connection, tmp_path: Path, suffix: str
) -> None:
    path = _purchase(tmp_path, suffix, release_year=2019)
    original = _snapshot(path)

    [diff] = generate_diff(db, [path], client=_client())
    assert diff.after["catalog_number"] == "MB-1"
    batch_id = _apply(db, [diff], tmp_path)

    assert raw_values(path, _album_name(path)) == ["Own Album"]
    assert raw_values(path, _catno_name(path)) == ["MB-1"]
    # Reviewed now: the next diff finds no album tag to reshape.
    assert generate_diff(db, [path], client=_client()) == []

    reverted = revert_batch(db, batch_id)

    assert reverted.errors == reverted.skipped_drift == []
    assert _snapshot(path) == original


@_FORMATS
def test_an_empty_album_is_filled_bare(
    db: sqlite3.Connection, tmp_path: Path, suffix: str
) -> None:
    path = _file(tmp_path, suffix, title="Own Title", artist="Own Artist")

    [diff] = generate_diff(db, [path], client=_client())
    _apply(db, [diff], tmp_path)

    assert raw_values(path, _album_name(path)) == ["MB Album"]
    assert raw_values(path, _catno_name(path)) == ["MB-1"]


def test_an_album_registered_before_the_mark_keeps_its_text(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    # Registered under the prefix, the database holds the bare "Own Album".
    path = _file(
        tmp_path,
        ".flac",
        marked=False,
        title="Own Title",
        artist="Own Artist",
        album="SA-01 Own Album",
        catalog_number="SA-01",
    )
    _register_track(db, path.resolve())
    _add_comments(path, [_MARK])

    [diff] = generate_diff(
        db,
        [path],
        client=_client(),
        enrichers={"deezer": StubSource("deezer", {"genre": "House"})},
    )
    assert diff.before["album"] == diff.after["album"] == "SA-01 Own Album"
    assert "album: written as" not in diff.notes
    _apply(db, [diff], tmp_path)

    assert raw_values(path, "album") == ["SA-01 Own Album"]
    assert raw_values(path, "genre") == ["House"]


@_FORMATS
def test_a_value_typed_into_the_after_row_is_written(
    db: sqlite3.Connection, tmp_path: Path, suffix: str
) -> None:
    path = _purchase(tmp_path, suffix)

    [diff] = generate_diff(db, [path], client=_client())
    diff.after["title"] = "Typed Title"
    diff.after["album"] = "Typed Album"
    _apply(db, [diff], tmp_path)

    assert raw_values(path, "title" if suffix == ".flac" else "TIT2") == ["Typed Title"]
    assert raw_values(path, _album_name(path)) == ["Typed Album"]


def _stager(tmp_path: Path) -> StubStager:
    staged = tmp_path / "rel-early.png"
    staged.write_bytes(STAGED_PNG)
    return StubStager(staged)


@_FORMATS
@pytest.mark.parametrize("replace_art", [False, True])
def test_a_purchase_with_a_picture_gets_no_art(
    db: sqlite3.Connection, tmp_path: Path, suffix: str, replace_art: bool
) -> None:
    # No Release ID in the file, so the diff moves it to the Earliest release.
    path = _purchase(tmp_path, suffix)
    embed_art(path, ArtBlob(EXISTING_JPEG, "image/jpeg"))
    stager = _stager(tmp_path)

    [diff] = generate_diff(
        db,
        [path],
        client=_client(),
        lookup_cfg=LookupConfig(replace_art=replace_art),
        art_stager=stager,  # type: ignore[arg-type]
    )

    assert diff.before["release_mbid"] != diff.after["release_mbid"]
    assert diff.art is None
    assert stager.asked == []


@_FORMATS
def test_a_purchase_without_a_picture_gets_art(
    db: sqlite3.Connection, tmp_path: Path, suffix: str
) -> None:
    path = _purchase(tmp_path, suffix)
    stager = _stager(tmp_path)

    [diff] = generate_diff(
        db,
        [path],
        client=_client(),
        art_stager=stager,  # type: ignore[arg-type]
    )

    assert diff.art is not None
    assert diff.art.had_art is False


@_FORMATS
def test_the_rule_adds_no_row_of_its_own(
    db: sqlite3.Connection, tmp_path: Path, suffix: str
) -> None:
    path = _purchase(tmp_path, suffix)
    cfg = LookupConfig(field_sources={f: () for f in TAGGABLE_FIELDS})

    assert generate_diff(db, [path], client=_client(), lookup_cfg=cfg) == []


@_FORMATS
def test_a_purchase_without_the_mark_is_tagged_as_any_file(
    db: sqlite3.Connection, tmp_path: Path, suffix: str
) -> None:
    path = _file(tmp_path, suffix, marked=False, title="Own Title", artist="Own Artist")
    _add_comments(path, ["https://someartist.bandcamp.com"])

    [diff] = generate_diff(db, [path], client=_client())

    assert diff.after["title"] == "MB Title"
    assert _KEPT not in diff.notes


@_FORMATS
def test_a_stamp_beside_the_mark_is_still_removed(
    db: sqlite3.Connection, tmp_path: Path, suffix: str
) -> None:
    path = _purchase(tmp_path, suffix)
    _add_comments(path, [_MARK, "www.promo.example.net"])

    [diff] = generate_diff(db, [path], client=_client())

    name = "comment" if suffix == ".flac" else "COMM::eng"
    assert diff.removals == [Removal(name, "www.promo.example.net")]
    assert diff.after["title"] == "Own Title"


def test_a_marked_reissue_is_still_held(db: sqlite3.Connection, tmp_path: Path) -> None:
    path = _purchase(tmp_path, ".flac", album="Own Album (Remastered)")
    client = _client()

    [diff] = generate_diff(db, [path], client=client)

    assert "release: held as a reissue, needs a pin" in diff.notes
    assert client.fingerprint_calls == client.search_calls == 0
    assert diff.changed_fields() == []
