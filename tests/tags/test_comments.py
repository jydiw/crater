"""The comment report: which comment values are most common, and their verdicts."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import mutagen.aiff
import mutagen.flac
import mutagen.id3
import mutagen.mp3
import pytest

from crater.db.repo import TrackRepo
from crater.tags.api import comment_report, generate_diff
from crater.tags.comments import CommentReport
from tests.conftest import _write_silent_flac
from tests.tags.conftest import _write_silent_aiff, _write_silent_mp3

_NO_LISTS: dict[str, tuple[str, ...]] = {"keep_sites": (), "stamps": ()}


def _mp3(path: Path, comments: list[tuple[str, str]]) -> Path:
    """An MP3 with one COMM frame per (description, text)."""
    _write_silent_mp3(path)
    audio = mutagen.mp3.MP3(path)
    audio.add_tags()
    assert audio.tags is not None
    for desc, text in comments:
        audio.tags.add(mutagen.id3.COMM(encoding=3, lang="eng", desc=desc, text=text))
    audio.save()
    return path


def _aiff(path: Path, text: str) -> Path:
    _write_silent_aiff(path)
    audio = mutagen.aiff.AIFF(path)
    audio.add_tags()
    assert audio.tags is not None
    audio.tags.add(mutagen.id3.COMM(encoding=3, lang="eng", desc="", text=text))
    audio.save()
    return path


def _flac(path: Path, **values: list[str]) -> Path:
    _write_silent_flac(path)
    audio = mutagen.flac.FLAC(path)
    assert audio.tags is not None
    for name, texts in values.items():
        audio.tags[name] = texts
    audio.save()
    return path


def _rows(report: CommentReport) -> list[tuple[str, int]]:
    return [(r.text, r.count) for r in report.rows]


def test_counts_files_across_formats_most_common_first(tmp_path: Path) -> None:
    mp3 = _mp3(tmp_path / "a.mp3", [("", "QXR CREW"), ("note", "Zentrovia Promo")])
    one = _flac(tmp_path / "b.flac", comment=["QXR CREW"], description=["Bravo"])
    two = _flac(tmp_path / "c.flac", description=["QXR CREW", "Alpha"])

    report = comment_report(None, [mp3, one, two], **_NO_LISTS)

    assert _rows(report) == [
        ("QXR CREW", 3),
        ("Alpha", 1),
        ("Bravo", 1),
        ("Zentrovia Promo", 1),
    ]


def test_a_file_holding_a_value_twice_counts_once(tmp_path: Path) -> None:
    mp3 = _mp3(tmp_path / "a.mp3", [("", "QXR CREW"), ("note", "QXR CREW")])
    flac = _flac(tmp_path / "b.flac", comment=["QXR CREW", "QXR CREW"])

    report = comment_report(None, [mp3, flac], **_NO_LISTS)

    assert _rows(report) == [("QXR CREW", 2)]


def test_rows_group_on_stripped_text_and_keep_case(tmp_path: Path) -> None:
    one = _flac(tmp_path / "a.flac", comment=["QXR CREW"])
    two = _flac(tmp_path / "b.flac", comment=["  QXR CREW\r\n"])
    three = _flac(tmp_path / "c.flac", comment=["qxr crew"])

    report = comment_report(None, [one, two, three], **_NO_LISTS)

    assert _rows(report) == [("QXR CREW", 2), ("qxr crew", 1)]


def test_equal_counts_tie_in_plain_string_order(tmp_path: Path) -> None:
    flac = _flac(tmp_path / "a.flac", comment=["bravo", "Bravo", "alpha", "Alpha"])

    report = comment_report(None, [flac], **_NO_LISTS)

    assert [r.text for r in report.rows] == ["Alpha", "Bravo", "alpha", "bravo"]


def test_each_row_carries_its_verdict(tmp_path: Path) -> None:
    flac = _flac(
        tmp_path / "a.flac",
        comment=[
            "Get more at www.example.com",
            "QXR CREW",
            "Visit https://artist.bandcamp.com",
            "Mixed live",
        ],
        description=["From shop.example.org"],
    )

    report = comment_report(
        None, [flac], keep_sites=["bandcamp.com", "example.org"], stamps=["qxr crew"]
    )

    assert {r.text: r.verdict for r in report.rows} == {
        "Get more at www.example.com": "remove: web address",
        "QXR CREW": "remove: stamp list",
        "Visit https://artist.bandcamp.com": "keep: shop",
        "From shop.example.org": "keep: shop",
        "Mixed live": "keep",
    }


def test_limit_caps_the_rows_and_defaults_to_50(tmp_path: Path) -> None:
    texts = [f"Note {i:02}" for i in range(51)]
    flac = _flac(tmp_path / "a.flac", comment=texts)

    default = comment_report(None, [flac], **_NO_LISTS)
    capped = comment_report(None, [flac], limit=2, **_NO_LISTS)

    assert [r.text for r in default.rows] == texts[:50]
    assert [r.text for r in capped.rows] == ["Note 00", "Note 01"]


def test_a_folder_is_walked_and_other_files_in_it_ignored(tmp_path: Path) -> None:
    music = tmp_path / "music"
    (music / "sub").mkdir(parents=True)
    _flac(music / "a.flac", comment=["QXR CREW"])
    _mp3(music / "sub" / "b.mp3", [("", "QXR CREW")])
    (music / "sub" / "notes.txt").write_text("QXR CREW")

    report = comment_report(None, [music], **_NO_LISTS)

    assert _rows(report) == [("QXR CREW", 2)]
    assert report.skipped == {}


def test_a_folder_walk_reads_upper_case_suffixes(tmp_path: Path) -> None:
    music = tmp_path / "music"
    music.mkdir()
    _mp3(music / "TRACK.MP3", [("", "QXR CREW")])

    report = comment_report(None, [music], **_NO_LISTS)

    assert _rows(report) == [("QXR CREW", 1)]


def test_a_folder_walk_reads_both_aiff_suffixes(tmp_path: Path) -> None:
    music = tmp_path / "music"
    music.mkdir()
    _aiff(music / "a.aif", "QXR CREW")
    _aiff(music / "b.aiff", "QXR CREW")

    report = comment_report(None, [music], **_NO_LISTS)

    assert _rows(report) == [("QXR CREW", 2)]
    assert report.skipped == {}


def test_a_folder_walk_ignores_macos_sidecar_files(tmp_path: Path) -> None:
    music = tmp_path / "music"
    music.mkdir()
    (music / "._track.mp3").write_bytes(b"\x00\x05\x16\x07 sidecar")

    report = comment_report(None, [music], **_NO_LISTS)

    assert _rows(report) == []
    assert report.skipped == {}


def test_a_file_reached_twice_counts_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    music = tmp_path / "music"
    music.mkdir()
    inside = _flac(music / "a.flac", comment=["QXR CREW"])
    monkeypatch.chdir(tmp_path)

    folder_and_file = comment_report(None, [music, inside], **_NO_LISTS)
    named_twice = comment_report(None, [inside, inside], **_NO_LISTS)
    relative_and_absolute = comment_report(
        None, [Path("music/a.flac"), inside], **_NO_LISTS
    )

    assert _rows(folder_and_file) == [("QXR CREW", 1)]
    assert _rows(named_twice) == [("QXR CREW", 1)]
    assert _rows(relative_and_absolute) == [("QXR CREW", 1)]


def test_a_missing_file_named_twice_is_skipped_once(tmp_path: Path) -> None:
    missing = tmp_path / "gone.flac"

    report = comment_report(None, [missing, missing], **_NO_LISTS)

    assert report.skipped == {missing: "file not found"}


def test_named_files_that_cannot_be_read_are_skipped_with_a_reason(
    tmp_path: Path,
) -> None:
    good = _flac(tmp_path / "a.flac", comment=["QXR CREW"])
    text = tmp_path / "notes.txt"
    text.write_text("QXR CREW")
    missing = tmp_path / "gone.flac"
    garbage = tmp_path / "garbage.mp3"
    garbage.write_bytes(b"not audio at all")

    report = comment_report(None, [text, missing, good, garbage], **_NO_LISTS)

    assert _rows(report) == [("QXR CREW", 1)]
    assert list(report.skipped) == [text, missing, garbage]
    assert report.skipped[text] == "unsupported format"
    assert report.skipped[missing] == "file not found"
    assert report.skipped[garbage] == "could not be read"


def test_without_paths_every_tracked_file_is_read(
    db: sqlite3.Connection, tmp_path: Path
) -> None:
    mp3 = _mp3(tmp_path / "a.mp3", [("", "QXR CREW")])
    flac = _flac(tmp_path / "b.flac", comment=["QXR CREW"])
    gone = _flac(tmp_path / "c.flac", comment=["Zentrovia Promo"])
    _flac(tmp_path / "untracked.flac", comment=["Not tracked"])
    generate_diff(db, [mp3, flac, gone])
    gone.unlink()

    report = comment_report(db, **_NO_LISTS)

    assert _rows(report) == [("QXR CREW", 2)]
    assert report.skipped == {gone.resolve(): "file not found"}


def test_nothing_is_written(
    db: sqlite3.Connection, tmp_library: Path, tmp_path: Path
) -> None:
    tracked = _flac(tmp_path / "a.flac", comment=["QXR CREW"])
    loose = _mp3(tmp_path / "b.mp3", [("", "QXR CREW")])
    generate_diff(db, [tracked])
    tracks = TrackRepo(db).list_all()
    audio = {p: p.read_bytes() for p in (tracked, loose)}
    files = sorted(tmp_library.rglob("*"))

    comment_report(db, **_NO_LISTS)
    comment_report(None, [tmp_path, loose], **_NO_LISTS)

    assert TrackRepo(db).list_all() == tracks
    assert {p: p.read_bytes() for p in audio} == audio
    assert sorted(tmp_library.rglob("*")) == files
