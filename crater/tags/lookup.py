"""MusicBrainz + AcoustID lookup orchestration.

Flow per track:
  1. If `tags_reviewed_at` is set on the DB row → no lookup; only an album
     tag out of the configured prefix shape is proposed for rewriting. An unpinned
     Reissue (`match.is_reissue` on the file's own title and album) is held:
     no identity, enricher or art request, and its row carries only the hold
     note and the comment removals of step 6.
  2. Else if the file already has a `recording_mbid`, the stored
     `mb_confidence` meets the skip threshold and was earned by that same
     recording ID → identified, no identity search.
  3. Else search MB by the file's artist/title (cache-first) and take the first
     candidate that clears the `match` guards.
  4. Else, when an AcoustID key is configured, fingerprint with fpcalc, call
     AcoustID and pick the best match. Either way the score is persisted.
  5. When identified: pull the entry and its Releases from MB (cache-first),
     then search MB (cached) on the entry's own artist/title and pool every
     other entry with that artist/title whose length is within 10 s of the file
     (identity is still matched at 3 s). Take the Earliest release across the
     pool and propose the entry carrying it, via `mb_filter.payload_to_tags`;
     when that entry has no remixer credit, the lowest-ID pooled entry with one
     supplies it. A failed pool
     request skips the Track. A pinned Track takes its Pinned release in place
     of the Earliest release, and no Release when the pin is no longer listed.
     A group-pinned Track also takes its track number, disc number and album
     artist from the Pinned release's track list (cache-first).
     With no official Release only the Recording's fields are proposed and the
     notes say so. When not identified: no MB tags, and the enrichers and art
     sources carry the diff on their own.
  6. Merge whatever was proposed over the file's values, build a TrackDiff.
     For each field a source supplied, every copy the file holds under one of
     the field's other tag names becomes a removal, so the value ends up under
     the one name crater writes. Then every comment value judged a
     Distributor stamp (`cleanup.judge_comment`) becomes a removal, identified
     or not.
  7. Decision/confidence are derived from the identity score bands; an
     unidentified track is always "review".
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlencode

from crater.db.repo import PinRepo, SourceCacheRepo, TrackRepo
from crater.tags.art import ArtStager, art_count
from crater.tags.cleanup import DEFAULT_KEEP_SITES, judge_comment
from crater.tags.enrich import (
    MB_ATTEMPTS,
    MB_RPS,
    Fetcher,
    MbGenreFetcher,
    MbSource,
    failed_requests,
    get_json,
)
from crater.tags.errors import MBLookupError, TagIOError
from crater.tags.io import (
    DEFAULT_ALBUM_PREFIX,
    album_landing,
    bandcamp_purchase,
    comment_values,
    old_copies,
    read_bare,
    read_duration,
)
from crater.tags.match import (
    artists_match,
    duration_close,
    house_style_title,
    is_reissue,
    normalize,
    text_match_ok,
    titles_match_without_featuring,
)
from crater.tags.mb_filter import (
    artist_credit_join,
    date_sort_key,
    digital_issue,
    earliest_release,
    payload_to_tags,
    remixer_credit,
)
from crater.tags.merge import (
    DEFAULT_FIELD_SOURCES,
    MetadataSource,
    StaticSource,
    TrackContext,
    merge_proposals,
)
from crater.tags.models import (
    TAGGABLE_FIELDS,
    ArtChange,
    Confidence,
    Decision,
    Removal,
    TrackDiff,
    TrackTags,
)
from crater.tags.ratelimit import RateLimiter
from crater.tags.values import current_str

ACOUSTID_RPS = 3.0
MB_SEARCH_LIMIT = 100
MB_WS = "https://musicbrainz.org/ws/2"
MB_BROWSE_LIMIT = 100  # the most MB returns per browse page
# P1 cached the musicbrainzngs payload, which has no Release data, under
# "mb-recording", and "mb-recording-releases" entries have no remixer credits;
# a new source name makes those entries miss.
MB_RECORDING_CACHE = "mb-recording-rels"
# Searches cached under "mb-search" asked for 10 hits, too few to reach a
# length-matching hit ranked low by a differing credit; a new name makes them miss.
MB_SEARCH_CACHE = "mb-search-100"
MB_RELEASE_CACHE = "mb-release"
# The same recording is often entered a few seconds apart: a different lead-out,
# a vinyl transfer, a digital reissue.
POOL_TOLERANCE_S = 10.0
# A cover under 500 pixels wide is worse than keeping the picture the file has.
REPLACE_ART_MIN_WIDTH = 500


@dataclass
class AcoustIdMatch:
    score: float
    recording_id: str | None


@dataclass
class RecordingMatch:
    """One MB text-search candidate. Fields are JSON-safe: they go in the cache."""

    score: float
    recording_id: str
    artist: str | None
    title: str | None
    duration_s: float | None


class MbClient(Protocol):
    """Narrow interface for the external APIs. Stubbed in tests."""

    def search_recording(self, artist: str, title: str) -> list[RecordingMatch]: ...
    def fingerprint_and_lookup(self, path: Path) -> list[AcoustIdMatch]: ...
    def get_recording(self, recording_mbid: str) -> dict[str, Any]: ...
    def get_release(self, release_mbid: str) -> dict[str, Any]: ...


@dataclass
class LookupConfig:
    preserve_if_set: tuple[str, ...] = ("bpm",)
    acoustid_skip: float = 0.90
    acoustid_high: float = 0.90
    acoustid_medium: float = 0.75
    fingerprint_enabled: bool = True
    replace_art: bool = False
    field_sources: dict[str, tuple[str, ...]] = field(
        default_factory=lambda: dict(DEFAULT_FIELD_SOURCES)
    )
    keep_sites: tuple[str, ...] = DEFAULT_KEEP_SITES
    stamps: tuple[str, ...] = ()
    album_prefix: str | None = DEFAULT_ALBUM_PREFIX


# ---------------------------------------------------------------------------
# Real client (import-guarded so tests can run without the dependencies)
# ---------------------------------------------------------------------------


_LUCENE_SPECIAL = re.compile(r'([+\-&|!(){}\[\]\^"~*?:\\\/])')


def _lucene_escape(value: str) -> str:
    """Escape and lowercase a search value the way musicbrainzngs did, so the
    hits, and the cache built from them, stay the same."""
    return _LUCENE_SPECIAL.sub(r"\\\1", value).lower()


def _parse_search_entry(entry: dict[str, Any]) -> RecordingMatch | None:
    """Build a candidate from one MB search hit; None when the hit is malformed."""
    try:
        recording_id = entry["id"]
        score = int(entry["score"]) / 100
        length = entry.get("length")
        duration_s = int(length) / 1000 if length is not None else None
    except (KeyError, TypeError, ValueError):
        return None
    return RecordingMatch(
        score=score,
        recording_id=recording_id,
        artist=artist_credit_join(entry.get("artist-credit") or []) or None,
        title=entry.get("title"),
        duration_s=duration_s,
    )


@dataclass
class RealMbClient:
    acoustid_key: str | None = None
    rate_limiter: RateLimiter = field(default_factory=RateLimiter)
    fetch: Fetcher = get_json

    def search_recording(self, artist: str, title: str) -> list[RecordingMatch]:
        query = f"artist:({_lucene_escape(artist)}) recording:({_lucene_escape(title)})"
        params = urlencode({"query": query, "limit": MB_SEARCH_LIMIT, "fmt": "json"})
        hits = self._get(f"{MB_WS}/recording?{params}").get("recordings")
        if not isinstance(hits, list):
            raise MBLookupError("MusicBrainz recording search: no recording list")
        parsed = (_parse_search_entry(x) for x in hits)
        return [m for m in parsed if m is not None]

    def fingerprint_and_lookup(self, path: Path) -> list[AcoustIdMatch]:
        if self.acoustid_key is None:
            raise MBLookupError("no AcoustID key configured")

        import acoustid  # local import so tests don't need the package

        self.rate_limiter.acquire("acoustid", ACOUSTID_RPS)
        try:
            duration, fp = acoustid.fingerprint_file(str(path))
            response = acoustid.lookup(self.acoustid_key, fp, duration)
        except acoustid.FingerprintGenerationError as e:
            raise MBLookupError(f"fingerprint failed: {e}") from e
        except acoustid.NoBackendError as e:
            raise MBLookupError("fpcalc not installed; brew install chromaprint") from e
        except acoustid.WebServiceError as e:
            raise MBLookupError(f"AcoustID API error: {e}") from e

        matches: list[AcoustIdMatch] = []
        for result in response.get("results", []):
            score = float(result.get("score", 0.0))
            for rec in result.get("recordings", []) or [{"id": None}]:
                matches.append(AcoustIdMatch(score=score, recording_id=rec.get("id")))
        return matches

    def get_recording(self, recording_mbid: str) -> dict[str, Any]:
        """The Recording plus every Release that carries it, in MB's JSON shape.

        The recording lookup includes its artist relationships, which carry the
        remixer credits. It cannot include labels or release groups, so the
        Releases come from a paged browse. Both requests take the plain JSON path
        genres use, so the payload has one shape: MB's JSON, not musicbrainzngs's.
        """
        recording = self._get(
            f"{MB_WS}/recording/{recording_mbid}?inc=artists+artist-rels&fmt=json"
        )
        releases: list[Any] = []
        while True:
            page = self._get(
                f"{MB_WS}/release?recording={recording_mbid}"
                f"&inc=labels+media+release-groups&limit={MB_BROWSE_LIMIT}"
                f"&offset={len(releases)}&fmt=json"
            )
            batch = page.get("releases")
            if not isinstance(batch, list):
                raise MBLookupError("MusicBrainz release browse: no release list")
            releases.extend(batch)
            # Without a count, only an empty page proves the list is complete.
            count = page.get("release-count")
            if not batch or (count is not None and len(releases) >= count):
                break
        return {**recording, "releases": releases}

    def get_release(self, release_mbid: str) -> dict[str, Any]:
        """The Release's track list and artist credit, in MB's JSON shape."""
        release = self._get(
            f"{MB_WS}/release/{release_mbid}?inc=recordings+artist-credits&fmt=json"
        )
        if not isinstance(release.get("media"), list):
            raise MBLookupError("MusicBrainz release lookup: no media list")
        return release

    def _get(self, url: str) -> dict[str, Any]:
        for _ in range(MB_ATTEMPTS):
            payload = self.fetch(
                url, limiter=self.rate_limiter, bucket="musicbrainz", rps=MB_RPS
            )
            if isinstance(payload, dict):
                return payload
        raise MBLookupError(
            f"MusicBrainz request failed after {MB_ATTEMPTS} attempts: {url}"
        )


# ---------------------------------------------------------------------------
# Core logic
# ---------------------------------------------------------------------------


def _current_str_dict(tags: TrackTags) -> dict[str, str | None]:
    return {f: current_str(tags, f) for f in TAGGABLE_FIELDS}


def _landing_note(
    album_prefix: str | None,
    file_tags: TrackTags,
    before: dict[str, str | None],
    after: dict[str, str | None],
) -> str | None:
    """The note naming the album text apply writes, when that is not the file's
    text and the album cell does not show it."""
    landing = album_landing(
        album_prefix, file_tags, after["catalog_number"], after["album"]
    )
    if landing == file_tags.album_tag or (
        landing == after["album"] and after["album"] != before["album"]
    ):
        return None
    return f'album: written as "{landing}"'


def _reviewed_diff(
    track_row: sqlite3.Row, path: Path, album_prefix: str | None
) -> TrackDiff | None:
    """A reviewed Track asks no Source anything; its one possible change is the
    album tag's shape, after the prefix format changed."""
    try:
        kept = bandcamp_purchase(path)
        if kept:
            album_prefix = None
        file_tags = read_bare(path, album_prefix, None if kept else track_row["album"])
    except TagIOError:
        return None
    before = _current_str_dict(file_tags)
    landing = album_landing(
        album_prefix, file_tags, before["catalog_number"], before["album"]
    )
    if landing == file_tags.album_tag:
        return None
    return TrackDiff(
        track_id=track_row["id"],
        path=path,
        decision="accept",
        confidence="high",
        before=before,
        after=dict(before),
        notes=_landing_note(album_prefix, file_tags, before, before) or "",
    )


def _score_to_decision(score: float, cfg: LookupConfig) -> tuple[Decision, Confidence]:
    if score >= cfg.acoustid_high:
        return ("accept", "high")
    if score >= cfg.acoustid_medium:
        return ("review", "medium")
    return ("review", "low")


@dataclass
class _Identity:
    recording_mbid: str
    score: float
    via: str


def _parse_matches(cached: list[Any]) -> list[RecordingMatch]:
    return [RecordingMatch(**entry) for entry in cached]


def _cached_search(
    conn: sqlite3.Connection, client: MbClient, artist: str, title: str
) -> list[RecordingMatch]:
    """MB text search, cache-first. Raises MBLookupError when MB fails."""
    cache = SourceCacheRepo(conn)
    cache_key = f"{normalize(artist)}|{normalize(title)}"
    cached = cache.get(MB_SEARCH_CACHE, cache_key)
    if cached is None:
        found = client.search_recording(artist, title)
        cached = [asdict(m) for m in found]
        cache.put(MB_SEARCH_CACHE, cache_key, cached)
    assert isinstance(cached, list)  # the cache is shared with dict-shaped sources
    return _parse_matches(cached)


def _search_identity(
    conn: sqlite3.Connection,
    client: MbClient,
    track_row: sqlite3.Row,
    *,
    strict: bool = False,
) -> _Identity | None:
    """Identify by MB text search over the file's own artist/title. A failed
    search counts as no match unless `strict`, which raises MBLookupError."""
    artist = track_row["artist"]
    title = track_row["title"]
    if not artist or not title:
        return None

    try:
        matches = _cached_search(conn, client, artist, title)
    except MBLookupError:
        if strict:
            raise
        return None

    duration_s = read_duration(Path(track_row["path"]))
    # A length is evidence a no-length hit cannot give, so every hit with one is
    # tried first; the sort is stable, keeping MB's order within each group.
    for match in sorted(matches, key=lambda m: m.duration_s is None):
        ok = text_match_ok(
            match.score,
            normalize(match.artist or "") == normalize(artist),
            normalize(match.title or "") == normalize(title),
            artists_match(match.artist or "", artist),
            titles_match_without_featuring(match.title or "", title),
            duration_close(duration_s, match.duration_s),
        )
        if ok:
            TrackRepo(conn).set_mb_confidence(
                track_row["id"], match.score, match.recording_id
            )
            return _Identity(match.recording_id, match.score, "mb-search")
    return None


def _fingerprint_identity(
    conn: sqlite3.Connection,
    client: MbClient,
    track_row: sqlite3.Row,
    *,
    strict: bool = False,
) -> _Identity | None:
    """A failed lookup counts as no match unless `strict`, which raises
    MBLookupError."""
    try:
        matches = client.fingerprint_and_lookup(Path(track_row["path"]))
    except MBLookupError:
        if strict:
            raise
        return None
    matches = [m for m in matches if m.recording_id]
    if not matches:
        return None
    best = max(matches, key=lambda m: m.score)
    assert best.recording_id is not None
    TrackRepo(conn).set_mb_confidence(track_row["id"], best.score, best.recording_id)
    return _Identity(best.recording_id, best.score, "acoustid")


def _resolve_identity(
    conn: sqlite3.Connection,
    client: MbClient,
    track_row: sqlite3.Row,
    cfg: LookupConfig,
    *,
    strict: bool = False,
) -> _Identity | None:
    """Settle on a recording MBID: a confident stored one, else MB text search,
    else a fingerprint when a key is configured."""
    existing_mbid = track_row["recording_mbid"]
    existing_score = track_row["mb_confidence"]
    if (
        existing_mbid
        and existing_score is not None
        and existing_score >= cfg.acoustid_skip
        and track_row["mb_confidence_mbid"] == existing_mbid
    ):
        return _Identity(existing_mbid, float(existing_score), "stored")

    searched = _search_identity(conn, client, track_row, strict=strict)
    if searched is not None:
        return searched

    if not cfg.fingerprint_enabled:
        return None
    return _fingerprint_identity(conn, client, track_row, strict=strict)


def _cached_recording(
    conn: sqlite3.Connection, client: MbClient, recording_mbid: str
) -> dict[str, Any]:
    """The Recording and its Releases, cache-first. Raises MBLookupError."""
    cache = SourceCacheRepo(conn)
    payload = cache.get(MB_RECORDING_CACHE, recording_mbid)
    if payload is None:
        payload = client.get_recording(recording_mbid)
        cache.put(MB_RECORDING_CACHE, recording_mbid, payload)
    assert isinstance(payload, dict)  # the cache is shared with list-shaped sources
    return payload


def _cached_release(
    conn: sqlite3.Connection, client: MbClient, release_mbid: str
) -> dict[str, Any]:
    """The Release's track list and artist credit, cache-first. Raises
    MBLookupError."""
    cache = SourceCacheRepo(conn)
    payload = cache.get(MB_RELEASE_CACHE, release_mbid)
    if payload is None:
        payload = client.get_release(release_mbid)
        cache.put(MB_RELEASE_CACHE, release_mbid, payload)
    assert isinstance(payload, dict)  # the cache is shared with list-shaped sources
    return payload


def _release_position(
    release: dict[str, Any], recording_ids: set[str], duration_s: float | None
) -> dict[str, str | None]:
    """Album artist, track and disc number from the Release's track list. With
    the Recording on it more than once, the first entry within 3 s of the file."""
    entries = [
        (medium, track)
        for medium in release["media"]
        for track in medium.get("tracks") or []
        if (track.get("recording") or {}).get("id") in recording_ids
    ]
    if len(entries) > 1:
        entries = [
            (medium, track)
            for medium, track in entries
            if duration_close(duration_s, _length_s(track)) is True
        ]
    medium, track = entries[0] if entries else ({}, {})
    return {
        "album_artist": artist_credit_join(release.get("artist-credit") or []) or None,
        "track_no": _number(track.get("position")),
        "disc_no": _number(medium.get("position")),
    }


def _length_s(track: dict[str, Any]) -> float | None:
    length = track.get("length") or (track.get("recording") or {}).get("length")
    return None if length is None else length / 1000


def _number(value: int | None) -> str | None:
    return None if value is None else str(value)


def _pooled_entries(
    conn: sqlite3.Connection,
    client: MbClient,
    matched_mbid: str,
    matched: dict[str, Any],
    duration_s: float | None,
) -> list[tuple[str, dict[str, Any]]]:
    """Every MB entry that is the matched Recording by name and by a length
    within 10 s of the file (ADR 0001), matched first. Identity itself is still
    matched at 3 s. Raises MBLookupError."""
    pool = [(matched_mbid, matched)]
    artist = artist_credit_join(matched.get("artist-credit") or [])
    title = matched.get("title") or ""
    if duration_s is None or not artist or not title:
        return pool
    for hit in _cached_search(conn, client, artist, title):
        if (
            hit.recording_id != matched_mbid
            and artists_match(hit.artist or "", artist)
            and titles_match_without_featuring(hit.title or "", title)
            and duration_close(duration_s, hit.duration_s, tolerance_s=POOL_TOLERANCE_S)
            is True
        ):
            payload = _cached_recording(conn, client, hit.recording_id)
            pool.append((hit.recording_id, payload))
    return pool


@dataclass
class TrackReleases:
    """The pool of entries that are the Track's Recording, and the Releases
    they carry."""

    pool: list[tuple[str, dict[str, Any]]]
    # Each Release once, by date then ID: a list number names the same Release
    # in `tags releases`, in `tags pin` and in the diff.
    candidates: list[dict[str, Any]]
    earliest: dict[str, Any] | None


def track_releases(
    conn: sqlite3.Connection,
    client: MbClient,
    recording_mbid: str,
    duration_s: float | None,
) -> TrackReleases:
    """Raises MBLookupError."""
    payload = _cached_recording(conn, client, recording_mbid)
    pool = _pooled_entries(conn, client, recording_mbid, payload, duration_s)
    by_id: dict[str | None, dict[str, Any]] = {}
    for _, entry in pool:
        for release in entry.get("releases") or []:
            by_id.setdefault(release.get("id"), release)
    candidates = sorted(
        by_id.values(),
        key=lambda r: (date_sort_key(r.get("date")), r.get("id") or ""),
    )
    return TrackReleases(pool, candidates, earliest_release({"releases": candidates}))


def identified_releases(
    conn: sqlite3.Connection,
    client: MbClient,
    track_row: sqlite3.Row,
    cfg: LookupConfig,
) -> TrackReleases | None:
    """Identify the Track as the diff does and gather its Releases; None when
    nothing matches. Unlike the diff, any failed MB request raises
    MBLookupError: a listing cut short would number the Releases wrongly."""
    identity = _resolve_identity(conn, client, track_row, cfg, strict=True)
    if identity is None:
        return None
    duration_s = read_duration(Path(track_row["path"]))
    return track_releases(conn, client, identity.recording_mbid, duration_s)


def _carrier(
    pool: list[tuple[str, dict[str, Any]]], release: dict[str, Any] | None
) -> tuple[str, dict[str, Any]]:
    """The pooled entry on `release`, lowest ID first so the pick never depends
    on which entry matched; the matched entry when there is no Release."""
    if release is None:
        return pool[0]
    release_id = release.get("id")
    carriers = [
        entry
        for entry in pool
        if any(r.get("id") == release_id for r in entry[1].get("releases") or [])
    ]
    return min(carriers, key=lambda entry: entry[0])


def _pooled_remixer(pool: list[tuple[str, dict[str, Any]]]) -> str | None:
    """The remixer credit of the lowest-ID pooled entry that has one: a duplicate
    entry may carry the credit the proposed entry lacks."""
    for _, payload in sorted(pool, key=lambda entry: entry[0]):
        if remixer := remixer_credit(payload):
            return remixer
    return None


def _propose_art(
    ctx: TrackContext,
    stager: ArtStager | None,
    cfg: LookupConfig,
    release_changed: bool,
    kept: bool,
) -> ArtChange | None:
    """Skip-if-present: a file that already has a picture costs no art request
    unless the user asked for a replacement, or the diff moves the file to
    another Release, whose cover the old picture may not be. A Bandcamp
    purchase's picture is always kept."""
    if stager is None:
        return None
    pictures = art_count(ctx.path)
    if pictures and kept:
        return None
    if pictures and not cfg.replace_art:
        if not release_changed:
            return None
        if pictures > 1:
            # shortcut: apply replaces every picture but revert restores only one,
            # so a file with several keeps them; upgrade when the stash and
            # revert carry every picture
            ctx.notes.append(f"art: kept, file holds {pictures} pictures")
            return None
    if pictures:
        staged = stager.stage(ctx, min_width=REPLACE_ART_MIN_WIDTH)
    else:
        staged = stager.stage(ctx)
    if staged is None:
        return None
    return ArtChange(staged.path, had_art=pictures > 0, source=staged.source)


def lookup_track(
    conn: sqlite3.Connection,
    client: MbClient,
    track_row: sqlite3.Row,
    *,
    lookup_cfg: LookupConfig,
    enrichers: dict[str, MetadataSource] | None = None,
    mb_genre_fetcher: MbGenreFetcher | None = None,
    art_stager: ArtStager | None = None,
    on_skip: Callable[[str], None] | None = None,
) -> TrackDiff | None:
    """Look up MB tags for one track. Returns a TrackDiff or None when skipped
    (file gone, nothing to change or report), passing the reason to `on_skip`.

    `enrichers` are extra sources (Deezer, iTunes) merged per
    `lookup_cfg.field_sources`; without them the diff is MB-only.
    """

    def skip(reason: str) -> None:
        if on_skip is not None:
            on_skip(reason)

    path = Path(track_row["path"])
    track_id = track_row["id"]
    if not path.exists():
        skip("file not found")
        return None
    if track_row["tags_reviewed_at"] is not None:
        reviewed = _reviewed_diff(track_row, path, lookup_cfg.album_prefix)
        if reviewed is None:
            skip("already reviewed")
        return reviewed

    # A Bandcamp purchase is tagged by the artist: its album text is never
    # reshaped, and the database album is not used to strip it.
    kept = bandcamp_purchase(path)
    album_prefix = None if kept else lookup_cfg.album_prefix
    file_tags = read_bare(path, album_prefix, None if kept else track_row["album"])
    before = _current_str_dict(file_tags)
    pin = PinRepo(conn).get(track_id)
    pinned_id = None if pin is None else pin["release_mbid"]
    # An unpinned Reissue is never tagged from the Earliest release, so it asks
    # no Source anything until the user pins one.
    held = pin is None and is_reissue(before["title"], before["album"])
    identity = None if held else _resolve_identity(conn, client, track_row, lookup_cfg)

    # An unidentified track still gets enriched and staged: this library is
    # mostly extended mixes, which MB largely doesn't catalog, but Deezer,
    # iTunes and the art sources search on the file's own artist/title.
    mb_tags: dict[str, str | None] = {}
    release: dict[str, Any] | None = None
    digital: dict[str, Any] | None = None
    recording_mbid: str | None = None
    duration_s = read_duration(path)
    seen_failures = failed_requests.copy()
    if identity is not None:
        try:
            found = track_releases(conn, client, identity.recording_mbid, duration_s)
        except MBLookupError:
            skip("MusicBrainz request failed")
            return None

        earliest_mbid = found.earliest.get("id") if found.earliest else None
        # A pinned Track never falls back to the Earliest release: a pin the
        # Releases no longer include proposes no Release at all.
        release = (
            found.earliest
            if pinned_id is None
            else next((r for r in found.candidates if r["id"] == pinned_id), None)
        )
        digital = digital_issue(found.candidates, release)
        recording_mbid, payload = _carrier(found.pool, release)
        mb_tags = payload_to_tags(payload, release, earliest_mbid=earliest_mbid)
        if mb_tags["remixer"] is None:
            mb_tags["remixer"] = _pooled_remixer(found.pool)
        if release is not None and pin is not None and pin["grouped"]:
            try:
                track_list = _cached_release(conn, client, release["id"])
            except MBLookupError:
                skip("MusicBrainz request failed")
                return None
            pooled_ids = {entry_id for entry_id, _ in found.pool}
            mb_tags |= _release_position(track_list, pooled_ids, duration_s)

    if mb_title := mb_tags.get("title"):
        mb_tags["title"] = house_style_title(mb_title, before["title"])
    ctx = TrackContext(
        path=path,
        before=before,
        duration_s=duration_s,
        recording_mbid=recording_mbid,
        # Only an explicit False rules the front out, as for the digital issue.
        release_mbid=(
            release["id"]
            if release
            and (release.get("cover-art-archive") or {}).get("front") is not False
            else None
        ),
        digital_mbid=digital.get("id") if digital else None,
        release_group_mbid=(
            (release.get("release-group") or {}).get("id") if release else None
        ),
    )
    if held:
        ctx.notes.append("release: held as a reissue, needs a pin")
    elif identity is None:
        ctx.notes.append("identity: none")
    elif identity.via != "stored":
        ctx.notes.append(f"identity: {identity.via} {identity.score:.2f}")
    no_release = identity is not None and release is None
    if identity is not None and pinned_id is not None:
        ctx.notes.append(
            "release: pinned" if release else "release: pinned release not found"
        )
    elif no_release:
        ctx.notes.append("release: no official release")
    if kept:
        ctx.notes.append("bandcamp: file's tags kept")
    sources: dict[str, MetadataSource] = (
        {}
        if held
        else {
            "musicbrainz": MbSource(
                StaticSource("musicbrainz", mb_tags), mb_genre_fetcher
            ),
            **(enrichers or {}),
        }
    )
    merged = merge_proposals(
        ctx,
        lookup_cfg.field_sources,
        sources,
        preserve_if_set=TAGGABLE_FIELDS if kept else tuple(lookup_cfg.preserve_if_set),
    )
    # The Earliest release cannot postdate a year the file already carries; a
    # pin is the user's choice, so it is trusted.
    later = (
        pinned_id is None
        and before["release_year"] is not None
        and merged.after["release_year"] is not None
        and int(merged.after["release_year"]) > int(before["release_year"])
    )
    if later:
        ctx.notes.append("release: later than the file's year")
    landing_note = _landing_note(album_prefix, file_tags, before, merged.after)
    if landing_note is not None:
        ctx.notes.append(landing_note)

    release_changed = (
        release is not None and merged.after["release_mbid"] != before["release_mbid"]
    )
    art = (
        None
        if held
        else _propose_art(ctx, art_stager, lookup_cfg, release_changed, kept)
    )
    for source_name, count in (failed_requests - seen_failures).items():
        ctx.notes.append(f"{source_name}: {count} request(s) failed")

    # Also when the supplied value equals the file's: a label held only under
    # an old name still has to move to the written one.
    removals: list[Removal] = []
    for field_name, copies in old_copies(path).items():
        if field_name not in merged.supplied:
            continue
        removals.extend(copies)
        names = ", ".join(dict.fromkeys(r.name for r in copies))
        ctx.notes.append(f"{field_name}: old copy under {names}")
    for comment in comment_values(path):
        verdict = judge_comment(
            comment.text, keep_sites=lookup_cfg.keep_sites, stamps=lookup_cfg.stamps
        )
        if verdict.startswith("remove: "):
            removals.append(comment)
            ctx.notes.append(f"{comment.name}: {verdict.removeprefix('remove: ')}")

    # Art alone is a diff worth reviewing, even when every text field agrees;
    # so are removals, an album tag apply rewrites, and a missing official
    # Release or a held Reissue, which the user has to pin by hand.
    if (
        before == merged.after
        and art is None
        and not removals
        and landing_note is None
        and not no_release
        and not held
    ):
        skip("no MusicBrainz match" if identity is None else "nothing to change")
        return None

    decision, confidence = (
        _score_to_decision(identity.score, lookup_cfg)
        if identity is not None
        else ("review", "review")
    )
    if later:
        decision = "review"
    return TrackDiff(
        track_id=track_id,
        path=path,
        decision=decision,
        confidence=confidence,
        before=before,
        after=merged.after,
        notes="; ".join(ctx.notes),
        sources=merged.winners,
        art=art,
        removals=removals,
    )
