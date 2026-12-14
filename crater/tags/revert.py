"""Undo an apply batch: write each recorded change's old_value back.

Drift check: a change is only reverted when the file still holds the value
that batch wrote (new_value). Anything else means the file moved on since —
skipped unless --force. Missing files are skipped, never an error; the DB
row (and its history) survives.

A removal row (`removed:<name>`) is undone by the side that holds its text.
Written by apply (text in old_value): the name and text are written back,
unless the file already holds them again. Written by a revert (text in
new_value): they are taken out of the file again, unless the file no longer
holds them. Either skip is drift, even with --force. The copy apply wrote
under the written name stays, so the file reads the same field values as
before the apply.

Restores and re-removals are saved before the field write; if that write
fails they are still logged, so the file never holds an unlogged change.

The revert is itself a batch, with `reverts` pointing at the batch undone.
"""

import json
import sqlite3
from hashlib import sha256
from pathlib import Path

from crater.db.repo import BatchRepo, ChangeRepo, TrackRepo
from crater.tags.art import (
    STASH_SUFFIX,
    ArtBlob,
    embed_art,
    read_art,
    sniff_mime,
    stash_art,
    strip_art,
    unstash_art,
)
from crater.tags.errors import CraterError, TagIOError
from crater.tags.io import (
    DEFAULT_ALBUM_PREFIX,
    TEXTS_PREFIX,
    bandcamp_purchase,
    put_texts,
    read_bare,
    remove_tags,
    restore_tags,
    tag_texts,
    write_tags,
)
from crater.tags.models import REMOVED_PREFIX, Removal, RevertResult
from crater.tags.values import apply_changes_to_tags, current_str, to_db_value


def revert_batch(
    conn: sqlite3.Connection,
    batch_id: int,
    *,
    dry_run: bool = False,
    force: bool = False,
    album_prefix: str | None = DEFAULT_ALBUM_PREFIX,
) -> RevertResult:
    if BatchRepo(conn).get_by_id(batch_id) is None:
        raise CraterError(f"unknown batch: {batch_id}")

    by_track: dict[int, list[sqlite3.Row]] = {}
    for change in ChangeRepo(conn).get_by_batch(batch_id):
        by_track.setdefault(change["track_id"], []).append(change)

    new_batch_id = 0
    if by_track and not dry_run:
        new_batch_id = BatchRepo(conn).insert("revert", reverts=batch_id)

    result = RevertResult(batch_id=new_batch_id)
    for track_id, changes in by_track.items():
        _revert_track(
            conn,
            track_id,
            changes,
            new_batch_id,
            dry_run=dry_run,
            force=force,
            album_prefix=album_prefix,
            result=result,
        )
    return result


def _art_intact(path: Path, embedded: str | None) -> bool:
    """True when the file still carries what the batch left there: the exact
    bytes of the image at `embedded`, the exact pictures of the stash at
    `embedded`, or no picture at all when it stripped one."""
    current = read_art(path)
    if not embedded:
        return current is None
    image = Path(embedded)
    if current is None or not image.is_file():
        return False
    if image.suffix == STASH_SUFFIX:
        return stash_art(path) == image.read_bytes()
    return sha256(current.data).digest() == sha256(image.read_bytes()).digest()


def _art_skip_reason(path: Path, change: sqlite3.Row, *, force: bool) -> str | None:
    """Why this art change can't be reverted, or None when it can be."""
    if not force and not _art_intact(path, change["new_value"]):
        return "album_art"
    stash = change["old_value"]
    if not stash:
        return None  # the file had no art before the apply: strip it back off
    if not Path(stash).is_file():
        return "album_art (stash file missing)"
    if (
        Path(stash).suffix != STASH_SUFFIX
        and sniff_mime(Path(stash).read_bytes()) is None
    ):
        return "album_art (unknown image format)"
    return None


def _restore_art(path: Path, change: sqlite3.Row) -> None:
    stash = change["old_value"]
    if not stash:
        strip_art(path)
        return
    data = Path(stash).read_bytes()
    if Path(stash).suffix == STASH_SUFFIX:
        unstash_art(path, data)
        return
    mime = sniff_mime(data)
    assert mime is not None  # checked by _art_skip_reason
    embed_art(path, ArtBlob(data, mime))


def _revert_track(
    conn: sqlite3.Connection,
    track_id: int,
    changes: list[sqlite3.Row],
    batch_id: int,
    *,
    dry_run: bool,
    force: bool,
    album_prefix: str | None,
    result: RevertResult,
) -> None:
    row = TrackRepo(conn).get_by_id(track_id)
    if row is None:
        # Track was forgotten; its history rows went with it, nothing to restore.
        return

    path = Path(row["path"])
    if not path.exists():
        result.skipped_missing.append(track_id)
        return

    try:
        # A Bandcamp purchase's album text is the artist's: never reshaped.
        kept = bandcamp_purchase(path)
        if kept:
            album_prefix = None
        current_tags = read_bare(path, album_prefix, None if kept else row["album"])
        texts_now = tag_texts(path)
    except TagIOError as exc:
        result.errors.append(f"{path}: {exc}")
        return

    updates: dict[str, str | None] = {}
    # Exact texts to put back after the field write, per tag table key.
    texts: dict[str, list[str]] = {}
    texts_rows: list[tuple[str, str | None, str | None]] = []
    art_changes: list[sqlite3.Row] = []
    restores: list[Removal] = []
    reremovals: list[Removal] = []
    history: list[tuple[str, str | None, str | None]] = []

    for change in changes:
        field_name = change["field"]
        if field_name.startswith(REMOVED_PREFIX):
            name = field_name.removeprefix(REMOVED_PREFIX)
            # An apply row holds the removed text in old_value; a revert row,
            # which wrote that text back, holds it in new_value.
            if change["old_value"] is not None:
                restores.append(Removal(name, change["old_value"]))
            else:
                reremovals.append(Removal(name, change["new_value"]))
            continue
        if field_name == "album_art":
            reason = _art_skip_reason(path, change, force=force)
            if reason is not None:
                result.skipped_drift.append((track_id, reason))
                continue
            art_changes.append(change)
        elif field_name.startswith(TEXTS_PREFIX):
            key = field_name.removeprefix(TEXTS_PREFIX)
            if texts_now[key] != json.loads(change["new_value"]) and not force:
                result.skipped_drift.append((track_id, field_name))
                continue
            texts[key] = json.loads(change["old_value"])
            texts_rows.append((field_name, change["new_value"], change["old_value"]))
            continue
        elif current_str(current_tags, field_name) != change["new_value"] and not force:
            result.skipped_drift.append((track_id, field_name))
            continue
        elif field_name == "album_tag":
            old = change["old_value"]
            texts["album"] = [] if old is None else [old]
        else:
            updates[field_name] = change["old_value"]
        history.append((field_name, change["new_value"], change["old_value"]))

    try:
        if restores:
            for r in restore_tags(path, restores, dry_run=dry_run):
                restores.remove(r)
                result.skipped_drift.append((track_id, REMOVED_PREFIX + r.name))
        if reremovals:
            for r in remove_tags(path, reremovals, dry_run=dry_run):
                reremovals.remove(r)
                result.skipped_drift.append((track_id, REMOVED_PREFIX + r.name))
    except TagIOError as exc:
        result.errors.append(f"{path}: {exc}")
        return
    removal_history: list[tuple[str, str | None, str | None]] = [
        (REMOVED_PREFIX + r.name, None, r.text) for r in restores
    ]
    removal_history.extend((REMOVED_PREFIX + r.name, r.text, None) for r in reremovals)

    if not updates and not texts and not art_changes and not removal_history:
        return

    if dry_run:
        result.reverted += len(history) + len(removal_history)
        return

    try:
        if updates:
            write_tags(path, apply_changes_to_tags(current_tags, updates), album_prefix)
        if texts:
            put_texts(path, texts)
    except TagIOError as exc:
        result.errors.append(f"{path}: file write failed: {exc}")
        # The restores and re-removals are already saved; log them so they
        # stay revertible.
        _log(conn, track_id, removal_history, batch_id, result)
        return

    for change in art_changes:
        _restore_art(path, change)

    db_updates: dict[str, object] = {f: to_db_value(f, v) for f, v in updates.items()}
    TrackRepo(conn).update_tags(track_id, db_updates)
    # Undone, the Track needs its lookup again, as before the apply.
    if any(f != "album_tag" for f, *_ in history):
        TrackRepo(conn).clear_reviewed(track_id)

    change_repo = ChangeRepo(conn)
    for field_name, before_val, after_val in texts_rows:
        change_repo.insert_row(
            track_id, field_name, before_val, after_val, "revert", batch_id
        )

    _log(conn, track_id, history + removal_history, batch_id, result)


def _log(
    conn: sqlite3.Connection,
    track_id: int,
    rows: list[tuple[str, str | None, str | None]],
    batch_id: int,
    result: RevertResult,
) -> None:
    change_repo = ChangeRepo(conn)
    for field_name, before_val, after_val in rows:
        change_repo.insert_row(
            track_id, field_name, before_val, after_val, "revert", batch_id
        )

    conn.commit()
    result.reverted += len(rows)
