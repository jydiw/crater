"""Round-trip tests for read_tags / write_tags on real MP3 and FLAC files.

The tag library is the independent source of truth: crater writes, mutagen reads
the raw tag under the name in the CLAUDE.md data model table, and the reverse.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import mutagen.flac
import mutagen.id3
import mutagen.mp3
import pytest

from crater.tags.io import (
    comment_values,
    old_copies,
    read_tags,
    remove_tags,
    restore_tags,
    write_tags,
)
from crater.tags.models import Removal, TrackTags
from tests.conftest import _write_silent_flac
from tests.tags.conftest import _write_silent_mp3, raw_values, set_raw_values

_REC = "11111111-1111-1111-1111-111111111111"
_REL = "22222222-2222-2222-2222-222222222222"
_EARLIEST = "33333333-3333-3333-3333-333333333333"

_FULL = TrackTags(
    title="Windowlicker",
    artist="Aphex Twin",
    album="Windowlicker EP",
    release_year=1999,
    release_month=3,
    release_day=22,
    track_no=1,
    genre="IDM",
    label="Warp",
    key="Fm - 4A",
    bpm=127.0,
    recording_mbid=_REC,
    release_mbid=_REL,
    earliest_mbid=_EARLIEST,
)


def _mp3(tmp_path: Path) -> Path:
    return _write_silent_mp3(tmp_path / "track.mp3")


def _flac(tmp_path: Path) -> Path:
    return _write_silent_flac(tmp_path / "track.flac")


def _id3(path: Path) -> mutagen.id3.ID3:
    tags = mutagen.mp3.MP3(path).tags
    assert tags is not None
    return tags


def _vorbis(path: Path) -> mutagen.flac.VCFLACDict:
    tags = mutagen.flac.FLAC(path).tags
    assert tags is not None
    return tags


def _add_id3(path: Path, *frames: mutagen.id3.Frame) -> None:
    audio = mutagen.mp3.MP3(path)
    if audio.tags is None:
        audio.add_tags()
    assert audio.tags is not None
    for frame in frames:
        audio.tags.add(frame)
    audio.save()


def _add_vorbis(path: Path, tags: dict[str, str]) -> None:
    audio = mutagen.flac.FLAC(path)
    if audio.tags is None:
        audio.add_tags()
    assert audio.tags is not None
    for key, val in tags.items():
        audio.tags[key] = [val]
    audio.save()


# ---------------------------------------------------------------------------
# MP3: crater writes, mutagen reads
# ---------------------------------------------------------------------------


def test_mp3_write_puts_every_field_under_its_id3_frame(tmp_path: Path) -> None:
    path = _mp3(tmp_path)
    write_tags(path, _FULL)
    id3 = _id3(path)
    assert id3["TIT2"].text == ["Windowlicker"]
    assert id3["TPE1"].text == ["Aphex Twin"]
    assert id3["TALB"].text == ["Windowlicker EP"]
    assert str(id3["TDRC"]) == "1999-03-22"
    assert id3["TRCK"].text == ["1"]
    assert id3["TCON"].text == ["IDM"]
    assert id3["TPUB"].text == ["Warp"]
    assert id3["TKEY"].text == ["Fm - 4A"]
    assert id3["TBPM"].text == ["127"]
    assert id3["UFID:http://musicbrainz.org"].data == _REC.encode()
    assert id3["TXXX:MusicBrainz Album Id"].text == [_REL]
    assert id3["TXXX:MusicBrainz Earliest Id"].text == [_EARLIEST]


def test_mp3_write_then_read_returns_every_field(tmp_path: Path) -> None:
    path = _mp3(tmp_path)
    write_tags(path, _FULL)
    assert read_tags(path) == _FULL


@pytest.mark.parametrize(
    ("year", "month", "day", "raw"),
    [
        (1999, None, None, "1999"),
        (1999, 3, None, "1999-03"),
        (1999, 3, 22, "1999-03-22"),
    ],
)
def test_mp3_partial_release_date_written_at_its_precision(
    tmp_path: Path, year: int, month: int | None, day: int | None, raw: str
) -> None:
    path = _mp3(tmp_path)
    write_tags(path, TrackTags(release_year=year, release_month=month, release_day=day))
    assert str(_id3(path)["TDRC"]) == raw


def test_mp3_cleared_field_removes_its_frame(tmp_path: Path) -> None:
    path = _mp3(tmp_path)
    write_tags(path, _FULL)
    write_tags(path, TrackTags(title="Windowlicker"))
    id3 = _id3(path)
    assert id3["TIT2"].text == ["Windowlicker"]
    for frame_id in (
        "TPE1",
        "TALB",
        "TDRC",
        "TRCK",
        "TCON",
        "TPUB",
        "TKEY",
        "TBPM",
        "UFID:http://musicbrainz.org",
        "TXXX:MusicBrainz Album Id",
        "TXXX:MusicBrainz Earliest Id",
    ):
        assert frame_id not in id3, frame_id


def test_mp3_write_leaves_unmanaged_frames_untouched(tmp_path: Path) -> None:
    path = _mp3(tmp_path)
    _add_id3(
        path,
        mutagen.id3.COMM(encoding=3, lang="eng", desc="", text=["bought at shop"]),
        mutagen.id3.TXXX(encoding=3, desc="ENERGY", text=["7"]),
        mutagen.id3.TCOM(encoding=3, text=["Richard D. James"]),
    )
    unmanaged = ("COMM::eng", "TXXX:ENERGY", "TCOM")
    before = {k: _id3(path)[k]._writeData() for k in unmanaged}

    write_tags(path, _FULL)
    write_tags(path, TrackTags())

    after = {k: _id3(path)[k]._writeData() for k in unmanaged}
    assert after == before


# ---------------------------------------------------------------------------
# MP3: mutagen writes, crater reads
# ---------------------------------------------------------------------------


def test_mp3_read_returns_every_field_from_raw_frames(tmp_path: Path) -> None:
    path = _mp3(tmp_path)
    _add_id3(
        path,
        mutagen.id3.TIT2(encoding=3, text=["Windowlicker"]),
        mutagen.id3.TPE1(encoding=3, text=["Aphex Twin"]),
        mutagen.id3.TALB(encoding=3, text=["Windowlicker EP"]),
        mutagen.id3.TDRC(encoding=3, text=["1999-03-22"]),
        mutagen.id3.TRCK(encoding=3, text=["1"]),
        mutagen.id3.TCON(encoding=3, text=["IDM"]),
        mutagen.id3.TPUB(encoding=3, text=["Warp"]),
        mutagen.id3.TKEY(encoding=3, text=["Fm - 4A"]),
        mutagen.id3.TBPM(encoding=3, text=["127"]),
        mutagen.id3.UFID(owner="http://musicbrainz.org", data=_REC.encode()),
        mutagen.id3.TXXX(encoding=3, desc="MusicBrainz Album Id", text=[_REL]),
        mutagen.id3.TXXX(encoding=3, desc="MusicBrainz Earliest Id", text=[_EARLIEST]),
    )
    assert read_tags(path) == _FULL


@pytest.mark.parametrize(
    ("raw", "year", "month", "day"),
    [
        ("1999", 1999, None, None),
        ("1999-03", 1999, 3, None),
        ("1999-03-22", 1999, 3, 22),
    ],
)
def test_mp3_read_partial_release_date(
    tmp_path: Path, raw: str, year: int, month: int | None, day: int | None
) -> None:
    path = _mp3(tmp_path)
    _add_id3(path, mutagen.id3.TDRC(encoding=3, text=[raw]))
    tags = read_tags(path)
    assert (tags.release_year, tags.release_month, tags.release_day) == (
        year,
        month,
        day,
    )


def test_mp3_read_drops_track_total(tmp_path: Path) -> None:
    path = _mp3(tmp_path)
    _add_id3(path, mutagen.id3.TRCK(encoding=3, text=["4/12"]))
    assert read_tags(path).track_no == 4


def test_mp3_read_with_no_tags_is_empty(tmp_path: Path) -> None:
    assert read_tags(_mp3(tmp_path)) == TrackTags()


# ---------------------------------------------------------------------------
# FLAC: crater writes, mutagen reads
# ---------------------------------------------------------------------------


def test_flac_write_puts_every_field_under_its_vorbis_name(tmp_path: Path) -> None:
    path = _flac(tmp_path)
    write_tags(path, _FULL)
    vc = _vorbis(path)
    assert vc["title"] == ["Windowlicker"]
    assert vc["artist"] == ["Aphex Twin"]
    assert vc["album"] == ["Windowlicker EP"]
    assert vc["date"] == ["1999-03-22"]
    assert vc["tracknumber"] == ["1"]
    assert vc["genre"] == ["IDM"]
    assert vc["label"] == ["Warp"]
    assert vc["initialkey"] == ["Fm - 4A"]
    assert vc["bpm"] == ["127"]
    assert vc["musicbrainz_trackid"] == [_REC]
    assert vc["musicbrainz_albumid"] == [_REL]
    assert vc["musicbrainz_earliestid"] == [_EARLIEST]


def test_flac_write_then_read_returns_every_field(tmp_path: Path) -> None:
    path = _flac(tmp_path)
    write_tags(path, _FULL)
    assert read_tags(path) == _FULL


@pytest.mark.parametrize(
    ("year", "month", "day", "raw"),
    [
        (1999, None, None, "1999"),
        (1999, 3, None, "1999-03"),
        (1999, 3, 22, "1999-03-22"),
    ],
)
def test_flac_partial_release_date_written_at_its_precision(
    tmp_path: Path, year: int, month: int | None, day: int | None, raw: str
) -> None:
    path = _flac(tmp_path)
    write_tags(path, TrackTags(release_year=year, release_month=month, release_day=day))
    assert _vorbis(path)["date"] == [raw]


def test_flac_cleared_field_removes_its_comment(tmp_path: Path) -> None:
    path = _flac(tmp_path)
    write_tags(path, _FULL)
    write_tags(path, TrackTags(title="Windowlicker"))
    vc = _vorbis(path)
    assert vc["title"] == ["Windowlicker"]
    for key in (
        "artist",
        "album",
        "date",
        "tracknumber",
        "genre",
        "label",
        "initialkey",
        "bpm",
        "musicbrainz_trackid",
        "musicbrainz_albumid",
        "musicbrainz_earliestid",
    ):
        assert key not in vc, key


def test_flac_write_leaves_unmanaged_comments_untouched(tmp_path: Path) -> None:
    path = _flac(tmp_path)
    _add_vorbis(
        path,
        {"comment": "bought at shop", "energy": "7", "composer": "Richard D. James"},
    )
    unmanaged = ("comment", "energy", "composer")
    before = {k: _vorbis(path)[k] for k in unmanaged}

    write_tags(path, _FULL)
    write_tags(path, TrackTags())

    after = {k: _vorbis(path)[k] for k in unmanaged}
    assert (
        after
        == before
        == {
            "comment": ["bought at shop"],
            "energy": ["7"],
            "composer": ["Richard D. James"],
        }
    )


# ---------------------------------------------------------------------------
# FLAC: mutagen writes, crater reads
# ---------------------------------------------------------------------------


def test_flac_read_returns_every_field_from_raw_comments(tmp_path: Path) -> None:
    path = _flac(tmp_path)
    _add_vorbis(
        path,
        {
            "title": "Windowlicker",
            "artist": "Aphex Twin",
            "album": "Windowlicker EP",
            "date": "1999-03-22",
            "tracknumber": "1",
            "genre": "IDM",
            "organization": "Warp",
            "initialkey": "Fm - 4A",
            "bpm": "127",
            "musicbrainz_trackid": _REC,
            "musicbrainz_albumid": _REL,
            "musicbrainz_earliestid": _EARLIEST,
        },
    )
    assert read_tags(path) == _FULL


@pytest.mark.parametrize(
    ("raw", "year", "month", "day"),
    [
        ("1999", 1999, None, None),
        ("1999-03", 1999, 3, None),
        ("1999-03-22", 1999, 3, 22),
    ],
)
def test_flac_read_partial_release_date(
    tmp_path: Path, raw: str, year: int, month: int | None, day: int | None
) -> None:
    path = _flac(tmp_path)
    _add_vorbis(path, {"date": raw})
    tags = read_tags(path)
    assert (tags.release_year, tags.release_month, tags.release_day) == (
        year,
        month,
        day,
    )


def test_flac_read_drops_track_total(tmp_path: Path) -> None:
    path = _flac(tmp_path)
    _add_vorbis(path, {"tracknumber": "4/12"})
    assert read_tags(path).track_no == 4


def test_flac_read_with_no_tags_is_empty(tmp_path: Path) -> None:
    assert read_tags(_flac(tmp_path)) == TrackTags()


# ---------------------------------------------------------------------------
# Remixer, Catalog number, album artist, disc number
# ---------------------------------------------------------------------------

_RELEASE_FIELDS = TrackTags(
    remixer="First Remixer, Second Remixer",
    album_artist="Various Artists",
    disc_no=2,
    catalog_number="TEST-001",
)


def test_mp3_writes_the_release_fields_under_their_id3_frames(tmp_path: Path) -> None:
    path = _mp3(tmp_path)
    write_tags(path, _RELEASE_FIELDS)
    id3 = _id3(path)
    assert id3["TPE4"].text == ["First Remixer, Second Remixer"]
    assert id3["TPE2"].text == ["Various Artists"]
    assert id3["TPOS"].text == ["2"]
    assert id3["TXXX:CATALOGNUMBER"].text == ["TEST-001"]
    assert read_tags(path) == _RELEASE_FIELDS


def test_mp3_reads_the_release_fields_from_raw_frames(tmp_path: Path) -> None:
    path = _mp3(tmp_path)
    _add_id3(
        path,
        mutagen.id3.TPE4(encoding=3, text=["First Remixer, Second Remixer"]),
        mutagen.id3.TPE2(encoding=3, text=["Various Artists"]),
        mutagen.id3.TPOS(encoding=3, text=["2/3"]),
        mutagen.id3.TXXX(encoding=3, desc="CATALOGNUMBER", text=["TEST-001"]),
    )
    assert read_tags(path) == _RELEASE_FIELDS


def test_mp3_cleared_release_fields_remove_their_frames(tmp_path: Path) -> None:
    path = _mp3(tmp_path)
    write_tags(path, _RELEASE_FIELDS)
    write_tags(path, TrackTags())
    id3 = _id3(path)
    for frame_id in ("TPE4", "TPE2", "TPOS", "TXXX:CATALOGNUMBER"):
        assert frame_id not in id3, frame_id


def test_flac_writes_the_release_fields_under_their_vorbis_names(
    tmp_path: Path,
) -> None:
    path = _flac(tmp_path)
    write_tags(path, _RELEASE_FIELDS)
    vc = _vorbis(path)
    assert vc["remixer"] == ["First Remixer, Second Remixer"]
    assert vc["albumartist"] == ["Various Artists"]
    assert vc["discnumber"] == ["2"]
    assert vc["catalognumber"] == ["TEST-001"]
    assert read_tags(path) == _RELEASE_FIELDS


def test_flac_reads_the_release_fields_from_raw_comments(tmp_path: Path) -> None:
    path = _flac(tmp_path)
    _add_vorbis(
        path,
        {
            "remixer": "First Remixer, Second Remixer",
            "albumartist": "Various Artists",
            "discnumber": "2/3",
            "catalognumber": "TEST-001",
        },
    )
    assert read_tags(path) == _RELEASE_FIELDS


def test_flac_cleared_release_fields_remove_their_comments(tmp_path: Path) -> None:
    path = _flac(tmp_path)
    write_tags(path, _RELEASE_FIELDS)
    write_tags(path, TrackTags())
    vc = _vorbis(path)
    for key in ("remixer", "albumartist", "discnumber", "catalognumber"):
        assert key not in vc, key


def test_mp3_a_changed_disc_number_is_written_bare(tmp_path: Path) -> None:
    path = _mp3(tmp_path)
    _add_id3(path, mutagen.id3.TPOS(encoding=3, text=["1/2"]))
    write_tags(path, TrackTags(disc_no=2))
    assert _id3(path)["TPOS"].text == ["2"]


def test_flac_a_changed_disc_number_is_written_bare(tmp_path: Path) -> None:
    path = _flac(tmp_path)
    _add_vorbis(path, {"discnumber": "1/2"})
    write_tags(path, TrackTags(disc_no=2))
    assert _vorbis(path)["discnumber"] == ["2"]


# ---------------------------------------------------------------------------
# Old tag names: read when the written name is absent
# ---------------------------------------------------------------------------


def _txxx(desc: str, *texts: str) -> mutagen.id3.TXXX:
    return mutagen.id3.TXXX(encoding=3, desc=desc, text=list(texts))


@pytest.mark.parametrize(
    ("desc", "field"),
    [
        ("DISCOGS_LABEL", "label"),
        ("CATALOGUENUMBER", "catalog_number"),
        ("DISCOGS_CATALOG", "catalog_number"),
        ("ALBUM ARTIST", "album_artist"),
    ],
)
def test_mp3_reads_a_field_held_only_under_an_old_name(
    tmp_path: Path, desc: str, field: str
) -> None:
    path = _mp3(tmp_path)
    _add_id3(path, _txxx(desc, "Old Copy Value"))
    assert getattr(read_tags(path), field) == "Old Copy Value"


@pytest.mark.parametrize(
    ("name", "field"),
    [
        ("organization", "label"),
        ("publisher", "label"),
        ("catalogid", "catalog_number"),
        ("labelno", "catalog_number"),
        ("album artist", "album_artist"),
        ("ensemble", "album_artist"),
    ],
)
def test_flac_reads_a_field_held_only_under_an_old_name(
    tmp_path: Path, name: str, field: str
) -> None:
    path = _flac(tmp_path)
    _add_vorbis(path, {name: "Old Copy Value"})
    assert getattr(read_tags(path), field) == "Old Copy Value"


def test_mp3_the_written_name_wins_over_an_old_name(tmp_path: Path) -> None:
    path = _mp3(tmp_path)
    _add_id3(
        path,
        mutagen.id3.TPUB(encoding=3, text=["Written Label"]),
        _txxx("DISCOGS_LABEL", "Old Label"),
    )
    assert read_tags(path).label == "Written Label"


def test_flac_the_written_name_wins_over_an_old_name(tmp_path: Path) -> None:
    path = _flac(tmp_path)
    _add_vorbis(path, {"label": "Written Label", "organization": "Old Label"})
    assert read_tags(path).label == "Written Label"


def test_mp3_an_empty_written_name_falls_through_to_an_old_name(
    tmp_path: Path,
) -> None:
    path = _mp3(tmp_path)
    _add_id3(
        path,
        _txxx("CATALOGNUMBER", " "),
        _txxx("DISCOGS_CATALOG", "OLD-002"),
    )
    assert read_tags(path).catalog_number == "OLD-002"


def test_mp3_table_order_decides_between_two_old_names(tmp_path: Path) -> None:
    path = _mp3(tmp_path)
    _add_id3(
        path,
        _txxx("DISCOGS_CATALOG", "SECOND-002"),
        _txxx("CATALOGUENUMBER", "FIRST-001"),
    )
    assert read_tags(path).catalog_number == "FIRST-001"


def test_flac_table_order_decides_between_two_old_names(tmp_path: Path) -> None:
    path = _flac(tmp_path)
    _add_vorbis(path, {"ensemble": "Second Artist", "album artist": "First Artist"})
    assert read_tags(path).album_artist == "First Artist"


# ---------------------------------------------------------------------------
# Old copies: listed, removed, written back
# ---------------------------------------------------------------------------


def test_mp3_lists_each_value_under_an_old_name_as_its_own_copy(
    tmp_path: Path,
) -> None:
    path = _mp3(tmp_path)
    _add_id3(
        path,
        mutagen.id3.TPUB(encoding=3, text=["Written Label"]),
        _txxx("DISCOGS_LABEL", "Old Label"),
        _txxx("CATALOGUENUMBER", "OLD-001", " OLD-002 "),
        _txxx("DISCOGS_CATALOG", ""),
        _txxx("ALBUM ARTIST", "Old Album Artist"),
    )
    assert old_copies(path) == {
        "label": [Removal("TXXX:DISCOGS_LABEL", "Old Label")],
        "catalog_number": [
            Removal("TXXX:CATALOGUENUMBER", "OLD-001"),
            Removal("TXXX:CATALOGUENUMBER", " OLD-002 "),
        ],
        "album_artist": [Removal("TXXX:ALBUM ARTIST", "Old Album Artist")],
    }


def test_flac_lists_each_value_under_an_old_name_as_its_own_copy(
    tmp_path: Path,
) -> None:
    path = _flac(tmp_path)
    audio = mutagen.flac.FLAC(path)
    if audio.tags is None:
        audio.add_tags()
    assert audio.tags is not None
    audio.tags["label"] = ["Written Label"]
    audio.tags["organization"] = ["Old Label", "Other Old Label"]
    audio.tags["publisher"] = [""]
    audio.tags["labelno"] = ["OLD-001"]
    audio.save()
    assert old_copies(path) == {
        "label": [
            Removal("organization", "Old Label"),
            Removal("organization", "Other Old Label"),
        ],
        "catalog_number": [Removal("labelno", "OLD-001")],
    }


def test_a_file_without_old_names_has_no_copies(tmp_path: Path) -> None:
    assert old_copies(_mp3(tmp_path)) == {}
    assert old_copies(_flac(tmp_path)) == {}


def _old_mp3(tmp_path: Path) -> Path:
    path = _mp3(tmp_path)
    _add_id3(
        path,
        _txxx("CATALOGUENUMBER", "OLD-001", "OLD-002"),
        _txxx("DISCOGS_LABEL", "Old Label"),
    )
    return path


def _old_flac(tmp_path: Path) -> Path:
    path = _flac(tmp_path)
    audio = mutagen.flac.FLAC(path)
    if audio.tags is None:
        audio.add_tags()
    assert audio.tags is not None
    audio.tags["catalogid"] = ["OLD-001", "OLD-002"]
    audio.tags["publisher"] = ["Old Label"]
    audio.save()
    return path


def test_mp3_remove_takes_out_only_the_listed_values(tmp_path: Path) -> None:
    path = _old_mp3(tmp_path)
    missing = remove_tags(
        path,
        [
            Removal("TXXX:CATALOGUENUMBER", "OLD-001"),
            Removal("TXXX:DISCOGS_LABEL", "Old Label"),
            Removal("TXXX:DISCOGS_LABEL", "Never There"),
        ],
    )
    id3 = _id3(path)
    assert missing == [Removal("TXXX:DISCOGS_LABEL", "Never There")]
    assert id3["TXXX:CATALOGUENUMBER"].text == ["OLD-002"]
    assert "TXXX:DISCOGS_LABEL" not in id3


def test_flac_remove_takes_out_only_the_listed_values(tmp_path: Path) -> None:
    path = _old_flac(tmp_path)
    missing = remove_tags(
        path,
        [
            Removal("catalogid", "OLD-001"),
            Removal("publisher", "Old Label"),
            Removal("publisher", "Never There"),
        ],
    )
    vc = _vorbis(path)
    assert missing == [Removal("publisher", "Never There")]
    assert vc["catalogid"] == ["OLD-002"]
    assert "publisher" not in vc


def test_a_dry_run_remove_reports_but_leaves_the_file_alone(tmp_path: Path) -> None:
    path = _old_flac(tmp_path)
    missing = remove_tags(
        path,
        [Removal("catalogid", "OLD-001"), Removal("labelno", "Never There")],
        dry_run=True,
    )
    vc = _vorbis(path)
    assert missing == [Removal("labelno", "Never There")]
    assert vc["catalogid"] == ["OLD-001", "OLD-002"]


def test_mp3_restore_writes_back_what_the_file_does_not_hold(tmp_path: Path) -> None:
    path = _mp3(tmp_path)
    _add_id3(path, _txxx("CATALOGUENUMBER", "OLD-002"))
    held = restore_tags(
        path,
        [
            Removal("TXXX:CATALOGUENUMBER", "OLD-001"),
            Removal("TXXX:CATALOGUENUMBER", "OLD-002"),
            Removal("TXXX:DISCOGS_LABEL", "Old Label"),
        ],
    )
    id3 = _id3(path)
    assert held == [Removal("TXXX:CATALOGUENUMBER", "OLD-002")]
    assert id3["TXXX:CATALOGUENUMBER"].text == ["OLD-002", "OLD-001"]
    assert id3["TXXX:DISCOGS_LABEL"].text == ["Old Label"]


def test_flac_restore_writes_back_what_the_file_does_not_hold(tmp_path: Path) -> None:
    path = _flac(tmp_path)
    _add_vorbis(path, {"catalogid": "OLD-002"})
    held = restore_tags(
        path,
        [
            Removal("catalogid", "OLD-001"),
            Removal("catalogid", "OLD-002"),
            Removal("publisher", "Old Label"),
        ],
    )
    vc = _vorbis(path)
    assert held == [Removal("catalogid", "OLD-002")]
    assert vc["catalogid"] == ["OLD-002", "OLD-001"]
    assert vc["publisher"] == ["Old Label"]


def test_a_dry_run_restore_reports_but_leaves_the_file_alone(tmp_path: Path) -> None:
    path = _flac(tmp_path)
    held = restore_tags(
        path,
        [Removal("publisher", "Old Label")],
        dry_run=True,
    )
    assert held == []
    assert "publisher" not in _vorbis(path)


_DUP_NAMES = pytest.mark.parametrize(
    ("make", "name"),
    [(_mp3, "TXXX:DISCOGS_LABEL"), (_flac, "organization")],
    ids=["mp3", "flac"],
)


@_DUP_NAMES
def test_restore_writes_back_every_copy_of_a_repeated_text(
    tmp_path: Path, make: Callable[[Path], Path], name: str
) -> None:
    path = make(tmp_path)
    held = restore_tags(path, [Removal(name, "Dup"), Removal(name, "Dup")])
    assert held == []
    assert raw_values(path, name) == ["Dup", "Dup"]


@_DUP_NAMES
def test_restore_counts_each_held_copy_once(
    tmp_path: Path, make: Callable[[Path], Path], name: str
) -> None:
    path = make(tmp_path)
    set_raw_values(path, name, ["Dup"])
    held = restore_tags(path, [Removal(name, "Dup"), Removal(name, "Dup")])
    assert held == [Removal(name, "Dup")]
    assert raw_values(path, name) == ["Dup", "Dup"]


# ---------------------------------------------------------------------------
# Comment values: listed for cleanup, removed, written back
# ---------------------------------------------------------------------------


def _comm(desc: str, lang: str, *texts: str) -> mutagen.id3.COMM:
    return mutagen.id3.COMM(encoding=3, lang=lang, desc=desc, text=list(texts))


def test_mp3_lists_every_comment_frame_value(tmp_path: Path) -> None:
    path = _mp3(tmp_path)
    _add_id3(
        path,
        _comm("", "eng", "www.promo.example.net", "Dm - 7A"),
        _comm("ID3v1 Comment", "XXX", "QXR CREW"),
        _comm("Songs-DB_Custom1", "deu", "  "),
        _txxx("COMMENT", "files.example.org"),
        mutagen.id3.USLT(encoding=3, lang="eng", desc="", text="example.com"),
        mutagen.id3.TIT2(encoding=3, text=["promo.example.net"]),
    )
    # In the file's frame order, which mutagen sets on save.
    assert comment_values(path) == [
        Removal("COMM:ID3v1 Comment:XXX", "QXR CREW"),
        Removal("COMM::eng", "www.promo.example.net"),
        Removal("COMM::eng", "Dm - 7A"),
    ]


def test_flac_lists_every_comment_and_description_value(tmp_path: Path) -> None:
    path = _flac(tmp_path)
    audio = mutagen.flac.FLAC(path)
    if audio.tags is None:
        audio.add_tags()
    assert audio.tags is not None
    audio.tags["comment"] = ["www.promo.example.net", " Dm - 7A "]
    audio.tags["description"] = ["QXR CREW", ""]
    audio.tags["title"] = ["promo.example.net"]
    audio.tags["comments"] = ["files.example.org"]
    audio.save()
    assert comment_values(path) == [
        Removal("comment", "www.promo.example.net"),
        Removal("comment", " Dm - 7A "),
        Removal("description", "QXR CREW"),
    ]


def test_a_file_without_comments_lists_none(tmp_path: Path) -> None:
    assert comment_values(_mp3(tmp_path)) == []
    assert comment_values(_flac(tmp_path)) == []


def test_mp3_remove_one_comment_value_keeps_the_frame_as_it_was(
    tmp_path: Path,
) -> None:
    path = _mp3(tmp_path)
    _add_id3(
        path,
        mutagen.id3.COMM(
            encoding=1, lang="deu", desc="Notes", text=["QXR CREW", "Dm - 7A"]
        ),
    )
    missing = remove_tags(path, [Removal("COMM:Notes:deu", "QXR CREW")])
    frame = _id3(path)["COMM:Notes:deu"]
    assert missing == []
    assert frame.text == ["Dm - 7A"]
    assert (frame.desc, frame.lang, frame.encoding) == ("Notes", "deu", 1)


def test_mp3_remove_the_last_comment_value_deletes_the_frame(tmp_path: Path) -> None:
    path = _mp3(tmp_path)
    _add_id3(path, _comm("", "eng", "QXR CREW"), _comm("Other", "eng", "Dm - 7A"))
    missing = remove_tags(path, [Removal("COMM::eng", "QXR CREW")])
    id3 = _id3(path)
    assert missing == []
    assert "COMM::eng" not in id3
    assert id3["COMM:Other:eng"].text == ["Dm - 7A"]


def test_mp3_restore_into_a_missing_comment_frame_keeps_description_and_language(
    tmp_path: Path,
) -> None:
    path = _mp3(tmp_path)
    held = restore_tags(
        path,
        [
            Removal("COMM:ID3v1 Comment:XXX", "QXR CREW"),
            Removal("COMM:a:b:fra", "www.promo.example.net"),
            Removal("COMM::eng", "Dm - 7A"),
        ],
    )
    id3 = _id3(path)
    assert held == []
    first = id3["COMM:ID3v1 Comment:XXX"]
    assert (first.desc, first.lang, first.text) == (
        "ID3v1 Comment",
        "XXX",
        ["QXR CREW"],
    )
    colon = id3["COMM:a:b:fra"]
    assert (colon.desc, colon.lang, colon.text) == (
        "a:b",
        "fra",
        ["www.promo.example.net"],
    )
    plain = id3["COMM::eng"]
    assert (plain.desc, plain.lang, plain.text) == ("", "eng", ["Dm - 7A"])


def test_mp3_restore_into_an_existing_comment_frame_edits_it_in_place(
    tmp_path: Path,
) -> None:
    path = _mp3(tmp_path)
    _add_id3(
        path, mutagen.id3.COMM(encoding=1, lang="deu", desc="Notes", text=["Dm - 7A"])
    )
    held = restore_tags(path, [Removal("COMM:Notes:deu", "QXR CREW")])
    frame = _id3(path)["COMM:Notes:deu"]
    assert held == []
    assert frame.text == ["Dm - 7A", "QXR CREW"]
    assert frame.encoding == 1


def test_mp3_restore_beyond_latin1_into_a_latin1_frame_switches_it_to_utf8(
    tmp_path: Path,
) -> None:
    path = _mp3(tmp_path)
    _add_id3(
        path, mutagen.id3.COMM(encoding=0, lang="eng", desc="Notes", text=["Dm - 7A"])
    )
    held = restore_tags(path, [Removal("COMM:Notes:eng", "Zentrovia Promo ✦")])
    frame = _id3(path)["COMM:Notes:eng"]
    assert held == []
    assert frame.text == ["Dm - 7A", "Zentrovia Promo ✦"]
    assert frame.encoding == 3


def test_mp3_restore_within_latin1_keeps_a_latin1_frame(tmp_path: Path) -> None:
    path = _mp3(tmp_path)
    _add_id3(
        path, mutagen.id3.COMM(encoding=0, lang="eng", desc="Notes", text=["Dm - 7A"])
    )
    held = restore_tags(path, [Removal("COMM:Notes:eng", "Zentrovia Promo é")])
    frame = _id3(path)["COMM:Notes:eng"]
    assert held == []
    assert frame.text == ["Dm - 7A", "Zentrovia Promo é"]
    assert frame.encoding == 0


def test_flac_notes_are_not_listed_as_comments(tmp_path: Path) -> None:
    path = _flac(tmp_path)
    _add_vorbis(path, {"notes": "www.promo.example.net"})
    assert comment_values(path) == []
