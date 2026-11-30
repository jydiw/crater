"""The comment report: how many files hold each comment value, and its verdict."""

from __future__ import annotations

import sqlite3
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from crater.db.repo import TrackRepo
from crater.tags.cleanup import Verdict, judge_comment
from crater.tags.errors import TagIOError
from crater.tags.io import comment_values, detect_format


@dataclass(frozen=True)
class CommentRow:
    text: str
    count: int
    verdict: Verdict


@dataclass
class CommentReport:
    rows: list[CommentRow]
    skipped: dict[Path, str]


def _supported(path: Path) -> bool:
    try:
        detect_format(path)
    except TagIOError:
        return False
    return True


def _files(paths: Iterable[Path]) -> list[Path]:
    """Named paths as given; a folder's audio files, walked into subfolders.
    A file reached more than once is kept once, under its first spelling."""
    files: dict[Path, Path] = {}
    for path in paths:
        if path.is_dir():
            found = sorted(
                p
                for p in path.rglob("*")
                # macOS writes a "._" sidecar beside each file on some volumes.
                if p.is_file() and not p.name.startswith("._") and _supported(p)
            )
        else:
            found = [path]
        for p in found:
            files.setdefault(p.resolve(), p)
    return list(files.values())


def comment_report(
    conn: sqlite3.Connection | None,
    paths: Iterable[Path] | None,
    *,
    keep_sites: Iterable[str],
    stamps: Iterable[str],
    limit: int = 50,
) -> CommentReport:
    counts: Counter[str] = Counter()
    skipped: dict[Path, str] = {}
    if not paths:
        assert conn is not None
        paths = [Path(row["path"]) for row in TrackRepo(conn).list_all()]
    for path in _files(paths):
        if not path.exists():
            skipped[path] = "file not found"
            continue
        if not _supported(path):
            skipped[path] = "unsupported format"
            continue
        try:
            values = comment_values(path)
        except TagIOError:
            skipped[path] = "could not be read"
            continue
        counts.update({r.text.strip() for r in values})
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
    return CommentReport(
        [
            CommentRow(
                text, n, judge_comment(text, keep_sites=keep_sites, stamps=stamps)
            )
            for text, n in ordered[:limit]
        ],
        skipped,
    )
