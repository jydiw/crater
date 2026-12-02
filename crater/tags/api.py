"""Public API for the tags module."""

import sqlite3
from collections.abc import Callable, Iterable
from pathlib import Path

from crater.tags.apply import apply_diff as _apply_diff
from crater.tags.art import ArtStager
from crater.tags.comments import CommentReport
from crater.tags.comments import comment_report as _comment_report
from crater.tags.delete import forget_track as _forget_track
from crater.tags.delete import list_missing as _list_missing
from crater.tags.delete import prune_missing as _prune_missing
from crater.tags.diff import generate_diff as _generate_diff
from crater.tags.diff import read_diff_csv as _read_diff_csv
from crater.tags.diff import write_diff_csv as _write_diff_csv
from crater.tags.enrich import MbGenreFetcher
from crater.tags.history import format_history as _format_history
from crater.tags.history import track_history as _track_history
from crater.tags.io import DEFAULT_ALBUM_PREFIX
from crater.tags.lookup import LookupConfig, MbClient
from crater.tags.merge import MetadataSource
from crater.tags.models import ApplyResult, HistoryEntry, RevertResult, TrackDiff
from crater.tags.pins import Candidate
from crater.tags.pins import format_releases as _format_releases
from crater.tags.pins import list_releases as _list_releases
from crater.tags.pins import pin_release as _pin_release
from crater.tags.pins import tracks_named as _tracks_named
from crater.tags.pins import unpin_track as _unpin_track
from crater.tags.revert import revert_batch as _revert_batch
from crater.tags.tracks import find_track as _find_track


def generate_diff(
    conn: sqlite3.Connection,
    paths: Iterable[Path] | None = None,
    *,
    client: MbClient | None = None,
    lookup_cfg: LookupConfig | None = None,
    enrichers: dict[str, MetadataSource] | None = None,
    mb_genre_fetcher: MbGenreFetcher | None = None,
    art_stager: ArtStager | None = None,
    progress: Callable[[str], None] | None = None,
) -> list[TrackDiff]:
    return _generate_diff(
        conn,
        paths or [],
        client=client,
        lookup_cfg=lookup_cfg,
        enrichers=enrichers,
        mb_genre_fetcher=mb_genre_fetcher,
        art_stager=art_stager,
        progress=progress,
    )


def write_diff_csv(diffs: list[TrackDiff], out: Path) -> None:
    _write_diff_csv(diffs, out)


def read_diff_csv(path: Path) -> list[TrackDiff]:
    return _read_diff_csv(path)


def apply_diff(
    conn: sqlite3.Connection,
    csv_path: Path,
    *,
    dry_run: bool = False,
    force: bool = False,
    album_prefix: str | None = DEFAULT_ALBUM_PREFIX,
) -> ApplyResult:
    return _apply_diff(
        conn, csv_path, dry_run=dry_run, force=force, album_prefix=album_prefix
    )


def revert_batch(
    conn: sqlite3.Connection,
    batch_id: int,
    *,
    dry_run: bool = False,
    force: bool = False,
    album_prefix: str | None = DEFAULT_ALBUM_PREFIX,
) -> RevertResult:
    return _revert_batch(
        conn, batch_id, dry_run=dry_run, force=force, album_prefix=album_prefix
    )


def find_track(conn: sqlite3.Connection, ref: str) -> sqlite3.Row:
    return _find_track(conn, ref)


def track_history(
    conn: sqlite3.Connection,
    track_id: int,
    *,
    field: str | None = None,
    batch_id: int | None = None,
) -> list[HistoryEntry]:
    return _track_history(conn, track_id, field=field, batch_id=batch_id)


def format_history(entries: list[HistoryEntry], fmt: str = "table") -> str:
    return _format_history(entries, fmt)


def forget_track(conn: sqlite3.Connection, track_id: int) -> bool:
    return _forget_track(conn, track_id)


def list_missing(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    return _list_missing(conn)


def prune_missing(
    conn: sqlite3.Connection, *, dry_run: bool = False
) -> list[sqlite3.Row]:
    return _prune_missing(conn, dry_run=dry_run)


def comment_report(
    conn: sqlite3.Connection | None,
    paths: Iterable[Path] | None = None,
    *,
    keep_sites: Iterable[str],
    stamps: Iterable[str],
    limit: int = 50,
) -> CommentReport:
    return _comment_report(
        conn, paths, keep_sites=keep_sites, stamps=stamps, limit=limit
    )


def list_releases(
    conn: sqlite3.Connection,
    track_ids: list[int],
    *,
    client: MbClient,
    lookup_cfg: LookupConfig,
) -> list[Candidate] | None:
    return _list_releases(conn, track_ids, client=client, lookup_cfg=lookup_cfg)


def pin_release(
    conn: sqlite3.Connection,
    track_ids: list[int],
    release: str,
    *,
    client: MbClient,
    lookup_cfg: LookupConfig,
) -> Candidate | None:
    return _pin_release(conn, track_ids, release, client=client, lookup_cfg=lookup_cfg)


def unpin_track(conn: sqlite3.Connection, track_id: int) -> bool:
    return _unpin_track(conn, track_id)


def format_releases(candidates: list[Candidate]) -> str:
    return _format_releases(candidates)


def tracks_named(track_ids: list[int]) -> str:
    return _tracks_named(track_ids)
