"""Apply an approved diff CSV to the DB (and file tags when the file needs updating).

The removals listed on a track are performed first, each only when the file
still holds that name with that text; one the file no longer holds is drift.
Each performed removal is logged as `removed:<name>` with source `cleanup`,
even when the tag write that follows fails.
"""

import json
import sqlite3
import time
from pathlib import Path

from crater.db.repo import BatchRepo, ChangeRepo, TrackRepo
from crater.tags.art import (
    STASH_SUFFIX,
    ArtBlob,
    art_count,
    embed_art,
    read_art,
    sniff_mime,
    stash_art,
)
from crater.tags.diff import checksum, read_diff_csv
from crater.tags.errors import TagIOError
from crater.tags.io import (
    DEFAULT_ALBUM_PREFIX,
    TEXTS_PREFIX,
    album_landing,
    bandcamp_purchase,
    join_album,
    read_bare,
    remove_tags,
    tag_texts,
    unkept_texts,
    write_tags,
)
from crater.tags.models import (
    REMOVED_PREFIX,
    TAGGABLE_FIELDS,
    ApplyResult,
    Removal,
    TrackDiff,
    TrackTags,
)
from crater.tags.values import apply_changes_to_tags, current_str, to_db_value


def apply_diff(
    conn: sqlite3.Connection,
    csv_path: Path,
    *,
    dry_run: bool = False,
    force: bool = False,
    album_prefix: str | None = DEFAULT_ALBUM_PREFIX,
) -> ApplyResult:
    diffs = read_diff_csv(csv_path)

    actionable = [d for d in diffs if d.decision == "accept"]
    skipped_review = sum(1 for d in diffs if d.decision in ("review", "reject"))

    if not actionable:
        return ApplyResult(batch_id=0, skipped_review=skipped_review)

    batch_id = 0
    if not dry_run:
        batch_id = BatchRepo(conn).insert("csv-apply", csv_path=str(csv_path))

    result = ApplyResult(batch_id=batch_id, skipped_review=skipped_review)

    for d in actionable:
        _apply_track(
            conn,
            d,
            batch_id,
            dry_run=dry_run,
            force=force,
            album_prefix=album_prefix,
            result=result,
        )

    return result


def _source_of(d: TrackDiff, column: str, after: str | None) -> str:
    """The Source a value applied now came from: `manual` when its cell no
    longer matches what the diff proposed, `csv-apply` when the CSV cannot
    tell (written before the proposed row, or no Source named)."""
    if d.proposed is None:
        return "csv-apply"
    if checksum(after or "") != d.proposed.get(column, ""):
        return "manual"
    if column == "album_art":
        assert d.art is not None
        return d.art.source
    return d.sources.get(column, "csv-apply")


_NOTE_FIELDS = (*TAGGABLE_FIELDS, "album_art")


def _source_note(
    conn: sqlite3.Connection,
    track_id: int,
    current_tags: TrackTags,
    applied: list[tuple[str, str]],
) -> str | None:
    """The note after this apply: the file's note, less fields changed outside
    crater since, updated with the fields applied now. `csv-apply` names no
    Source, so it takes a field out of the note."""
    entries: dict[str, str] = {}
    for part in (current_tags.source_note or "").split(";"):
        source, sep, names = part.partition(":")
        for name in names.split(",") if sep and source.strip() else []:
            if name.strip() in _NOTE_FIELDS:
                entries[name.strip()] = source.strip()

    row = TrackRepo(conn).get_by_id(track_id)
    assert row is not None
    stored = TrackTags(**{f: row[f] for f in TAGGABLE_FIELDS})
    for f in TAGGABLE_FIELDS:
        if f in entries and current_str(current_tags, f) != current_str(stored, f):
            del entries[f]

    for f, source in applied:
        if source == "csv-apply":
            entries.pop(f, None)
        else:
            entries[f] = source

    by_source: dict[str, list[str]] = {}
    for f in _NOTE_FIELDS:
        if f in entries:
            by_source.setdefault(entries[f], []).append(f)
    return "; ".join(f"{s}: {', '.join(fs)}" for s, fs in by_source.items()) or None


def _plan_art(d: TrackDiff, *, force: bool, result: ApplyResult) -> ArtBlob | None:
    """Check the staged image against the file as it stands now. Returns the
    blob to embed, or None with a skip recorded."""
    assert d.art is not None
    if not d.art.staged.exists():
        result.skipped_drift.append((d.track_id, "album_art (staged file missing)"))
        return None

    if (read_art(d.path) is not None) != d.art.had_art and not force:
        result.skipped_drift.append((d.track_id, "album_art"))
        return None

    data = d.art.staged.read_bytes()
    mime = sniff_mime(data)
    if mime is None:
        result.skipped_drift.append((d.track_id, "album_art (unknown image format)"))
        return None
    return ArtBlob(data, mime)


def _embed_art_change(
    d: TrackDiff, blob: ArtBlob, batch_id: int
) -> tuple[str, str | None, str | None]:
    """Stash every picture the file carries now so revert can put them back,
    embed the staged one, and return the change row."""
    assert d.art is not None
    stash: Path | None = None
    if art_count(d.path):
        stash = d.art.staged.parent / "stash" / f"{d.track_id}-{batch_id}{STASH_SUFFIX}"
        stash.parent.mkdir(parents=True, exist_ok=True)
        stash.write_bytes(stash_art(d.path))
    embed_art(d.path, blob)
    return ("album_art", str(stash) if stash is not None else None, str(d.art.staged))


def _apply_track(
    conn: sqlite3.Connection,
    d: TrackDiff,
    batch_id: int,
    *,
    dry_run: bool,
    force: bool,
    album_prefix: str | None,
    result: ApplyResult,
) -> None:
    if not d.path.exists():
        result.skipped_missing.append(d.track_id)
        return

    track_row = TrackRepo(conn).get_by_id(d.track_id)
    try:
        # A Bandcamp purchase's album text is the artist's: never reshaped.
        kept = bandcamp_purchase(d.path)
        if kept:
            album_prefix = None
        current_tags = read_bare(
            d.path,
            album_prefix,
            None if kept or track_row is None else track_row["album"],
        )
    except TagIOError as exc:
        result.errors.append(f"{d.path}: {exc}")
        return

    updates: dict[str, str | None] = {}
    history: list[tuple[str, str | None, str | None, str]] = []
    needs_file_write = False

    for field_name, before_val, after_val in d.changed_fields():
        current = current_str(current_tags, field_name)
        row = (field_name, before_val, after_val, _source_of(d, field_name, after_val))

        if current == after_val:
            # File already has the target value; DB-only sync.
            updates[field_name] = after_val
            history.append(row)
            continue

        if current != before_val and not force:
            result.skipped_drift.append((d.track_id, field_name))
            continue

        # File needs updating to reach after_val.
        needs_file_write = True
        updates[field_name] = after_val
        history.append(row)

    # An album tag in another shape than the configured one is rewritten as
    # text, so revert can put that exact text back; logged too when it lands
    # unchanged, as revert would otherwise reshape it with the old fields.
    file_text = current_tags.album_tag
    if file_text != join_album(
        album_prefix, current_tags.catalog_number, current_tags.album
    ):
        landing_tags = apply_changes_to_tags(current_tags, updates)
        landing = album_landing(
            album_prefix, current_tags, landing_tags.catalog_number, landing_tags.album
        )
        if landing != file_text or updates.keys() & {"album", "catalog_number"}:
            needs_file_write = True
            updates["album_tag"] = landing
            history.append(("album_tag", file_text, landing, "csv-apply"))

    art_blob = None if d.art is None else _plan_art(d, force=force, result=result)

    performed: list[Removal] = list(d.removals)
    if d.removals:
        try:
            missing = remove_tags(d.path, d.removals, dry_run=dry_run)
        except TagIOError as exc:
            result.errors.append(f"{d.path}: {exc}")
            return
        for r in missing:
            performed.remove(r)
            result.skipped_drift.append((d.track_id, REMOVED_PREFIX + r.name))

    if not updates and art_blob is None and not performed:
        return

    art_source = ""
    applied = [(f, source) for f, _, _, source in history if f != "album_tag"]
    if applied or art_blob is not None:
        if art_blob is not None:
            assert d.art is not None
            art_source = _source_of(d, "album_art", str(d.art.staged))
            applied.append(("album_art", art_source))
        note = _source_note(conn, d.track_id, current_tags, applied)
        if note != current_tags.source_note:
            needs_file_write = True
            updates["source_note"] = note
            history.append(("source_note", current_tags.source_note, note, "csv-apply"))

    if dry_run:
        result.applied += (
            len(updates) + len(performed) + (1 if art_blob is not None else 0)
        )
        return

    # The tags read before the removals: a value that lived only under a
    # removed name now reads as missing, so write_tags puts it under the
    # written name.
    texts_rows: list[tuple[str, str, str]] = []
    if needs_file_write or performed:
        updated_tags = apply_changes_to_tags(current_tags, updates)
        try:
            unkept = unkept_texts(d.path, current_tags)
            write_tags(d.path, updated_tags, album_prefix)
            written = tag_texts(d.path)
        except TagIOError as exc:
            result.errors.append(f"{d.path}: file write failed: {exc}")
            # The removals are already saved; their rows keep them revertible.
            _log_removals(conn, d.track_id, performed, batch_id)
            conn.commit()
            result.applied += len(performed)
            return
        texts_rows = [
            (TEXTS_PREFIX + key, json.dumps(texts), json.dumps(written[key]))
            for key, texts in unkept.items()
            if written[key] != texts
        ]

    if art_blob is not None:
        history.append((*_embed_art_change(d, art_blob, batch_id), art_source))

    db_updates: dict[str, object] = {
        f: to_db_value(f, v) for f, v in updates.items() if f != "album_tag"
    }
    repo = TrackRepo(conn)
    repo.update_tags(d.track_id, db_updates)
    # Removals alone review nothing, nor does a reshaped album tag: the Track
    # still needs its lookup.
    if any(f != "album_tag" for f, *_ in history):
        repo.mark_reviewed(d.track_id, int(time.time()))

    change_repo = ChangeRepo(conn)
    for field_name, before_val, after_val, source in history:
        change_repo.insert_row(
            d.track_id, field_name, before_val, after_val, source, batch_id
        )
    for field_name, before_val, after_val in texts_rows:
        change_repo.insert_row(
            d.track_id, field_name, before_val, after_val, "csv-apply", batch_id
        )
    _log_removals(conn, d.track_id, performed, batch_id)

    conn.commit()
    result.applied += len(history) + len(performed)


def _log_removals(
    conn: sqlite3.Connection, track_id: int, performed: list[Removal], batch_id: int
) -> None:
    change_repo = ChangeRepo(conn)
    for r in performed:
        change_repo.insert_row(
            track_id, REMOVED_PREFIX + r.name, r.text, None, "cleanup", batch_id
        )
