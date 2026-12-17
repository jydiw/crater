"""Album art: fetch from an ordered list of sources, embed, strip, read back.

Sources are tried in configured order — by default the Cover Art Archive's
image for the chosen Release itself, so the cover matches the album and label
the diff writes; then its image for a digital issue in the chosen Release's
release group, a clean master rather than a photo of a sleeve; then Deezer and
iTunes, which carry the promo and DJ-pack singles MB has no release for; then
the Cover Art Archive's image for the release group as a whole — and the first
one that hands back sniffable bytes wins. Art is staged to a file at diff time
so the user can look at the image before approving the CSV; apply embeds the
staged bytes, revert either
strips the picture or puts back every picture it stashed. Nothing here decodes an
image's pixels — the magic bytes decide the format, because an embedded
picture's declared mime routinely lies, and the width is read from a header
field.
"""

from __future__ import annotations

import io
import struct
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import mutagen.aiff
import mutagen.flac
import mutagen.id3
import mutagen.mp3

from crater.tags.enrich import (
    CAA_RPS,
    DEEZER_RPS,
    ITUNES_RPS,
    USER_AGENT,
    ArtCandidate,
    ArtSource,
    failed_requests,
)
from crater.tags.errors import TagIOError
from crater.tags.io import detect_format
from crater.tags.merge import TrackContext
from crater.tags.ratelimit import RateLimiter

CAA_RELEASE = "https://coverartarchive.org/release"
CAA_RELEASE_GROUP = "https://coverartarchive.org/release-group"
CAA_SOURCE = "coverartarchive"
CAA_DIGITAL_SOURCE = "coverartarchive-digital"
CAA_RELEASE_SOURCE = "coverartarchive-release"

# Rate bucket and rps per art source. CAA's bucket name predates the source name.
_ART_LIMITS: dict[str, tuple[str, float]] = {
    CAA_SOURCE: ("caa", CAA_RPS),
    CAA_DIGITAL_SOURCE: ("caa", CAA_RPS),
    CAA_RELEASE_SOURCE: ("caa", CAA_RPS),
    "deezer": ("deezer", DEEZER_RPS),
    "itunes": ("itunes", ITUNES_RPS),
}

_JPEG_MAGIC = b"\xff\xd8\xff"
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_EXT = {"image/jpeg": ".jpg", "image/png": ".png"}

_FRONT_COVER = 3

# Suffix of a stash written by `stash_art`; older stashes are a bare image.
STASH_SUFFIX = ".pictures"


def sniff_mime(data: bytes) -> str | None:
    if data.startswith(_JPEG_MAGIC):
        return "image/jpeg"
    if data.startswith(_PNG_MAGIC):
        return "image/png"
    return None


def image_width(data: bytes) -> int | None:
    """Pixel width from the image header; None when it cannot be read."""
    if data.startswith(_PNG_MAGIC):
        if data[12:16] != b"IHDR" or len(data) < 20:
            return None
        return struct.unpack(">I", data[16:20])[0]
    if not data.startswith(_JPEG_MAGIC):
        return None
    pos = 2
    while pos + 4 <= len(data) and data[pos] == 0xFF:
        marker = data[pos + 1]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
            if pos + 9 > len(data):
                return None
            return struct.unpack(">H", data[pos + 7 : pos + 9])[0]
        pos += 2 + struct.unpack(">H", data[pos + 2 : pos + 4])[0]
    return None


@dataclass(frozen=True)
class ArtBlob:
    data: bytes
    mime: str


def _open_id3(path: Path) -> mutagen.mp3.MP3 | mutagen.aiff.AIFF:
    opener = mutagen.aiff.AIFF if detect_format(path) == "aiff" else mutagen.mp3.MP3
    try:
        return opener(path)
    except Exception as exc:
        raise TagIOError(f"could not open {path}: {exc}") from exc


def _open_flac(path: Path) -> mutagen.flac.FLAC:
    try:
        return mutagen.flac.FLAC(path)
    except Exception as exc:
        raise TagIOError(f"could not open {path}: {exc}") from exc


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def read_art(path: Path) -> ArtBlob | None:
    if detect_format(path) != "flac":
        return _read_id3_art(path)
    return _read_flac_art(path)


def art_count(path: Path) -> int:
    """How many pictures the file holds."""
    if detect_format(path) == "flac":
        return len(_open_flac(path).pictures)
    tags = _open_id3(path).tags
    return 0 if tags is None else len(tags.getall("APIC"))


def _blob(data: bytes, declared: str) -> ArtBlob:
    return ArtBlob(data, sniff_mime(data) or declared)


def _read_id3_art(path: Path) -> ArtBlob | None:
    tags = _open_id3(path).tags
    if tags is None:
        return None
    frames = tags.getall("APIC")
    if not frames:
        return None
    return _blob(frames[0].data, frames[0].mime)


def _read_flac_art(path: Path) -> ArtBlob | None:
    pictures = _open_flac(path).pictures
    if not pictures:
        return None
    front = next((p for p in pictures if p.type == _FRONT_COVER), pictures[0])
    return _blob(front.data, front.mime)


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def embed_art(path: Path, blob: ArtBlob) -> None:
    if detect_format(path) != "flac":
        _embed_id3_art(path, blob)
    else:
        _embed_flac_art(path, blob)


def _embed_id3_art(path: Path, blob: ArtBlob) -> None:
    audio = _open_id3(path)
    if audio.tags is None:
        audio.add_tags()
    id3 = audio.tags
    assert id3 is not None
    id3.delall("APIC")
    id3.add(
        mutagen.id3.APIC(
            encoding=3, mime=blob.mime, type=_FRONT_COVER, desc="", data=blob.data
        )
    )
    audio.save()


def _embed_flac_art(path: Path, blob: ArtBlob) -> None:
    audio = _open_flac(path)
    picture = mutagen.flac.Picture()
    picture.type = _FRONT_COVER
    picture.mime = blob.mime
    picture.data = blob.data
    audio.clear_pictures()
    audio.add_picture(picture)
    audio.save()


def stash_art(path: Path) -> bytes:
    """Every picture the file holds, every field and in file order, packed so
    `unstash_art` can put them back exactly: an ID3 tag of the APIC frames, or
    each FLAC picture block behind its length."""
    if detect_format(path) == "flac":
        blocks = [p.write() for p in _open_flac(path).pictures]
        return b"".join(struct.pack(">I", len(b)) + b for b in blocks)
    id3 = mutagen.id3.ID3()
    tags = _open_id3(path).tags
    for frame in [] if tags is None else tags.getall("APIC"):
        id3.add(frame)
    packed = io.BytesIO()
    id3.save(packed)
    return packed.getvalue()


def unstash_art(path: Path, packed: bytes) -> None:
    """Replace the file's pictures with those `stash_art` packed."""
    if detect_format(path) == "flac":
        audio = _open_flac(path)
        audio.clear_pictures()
        pos = 0
        while pos < len(packed):
            (size,) = struct.unpack(">I", packed[pos : pos + 4])
            audio.add_picture(mutagen.flac.Picture(packed[pos + 4 : pos + 4 + size]))
            pos += 4 + size
    else:
        audio = _open_id3(path)
        if audio.tags is None:
            audio.add_tags()
        assert audio.tags is not None
        audio.tags.delall("APIC")
        for frame in mutagen.id3.ID3(io.BytesIO(packed)).getall("APIC"):
            audio.tags.add(frame)
    audio.save()


def strip_art(path: Path) -> None:
    if detect_format(path) != "flac":
        audio = _open_id3(path)
        if audio.tags is None:
            return
        audio.tags.delall("APIC")
    else:
        audio = _open_flac(path)
        audio.clear_pictures()
    audio.save()


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------


def fetch_bytes(
    url: str,
    *,
    limiter: RateLimiter,
    bucket: str,
    rps: float,
    timeout: float = 10.0,
) -> bytes | None:
    """GET raw bytes. A 404 is empty bytes, the answer "no such image"; any
    other failure at all is None: art is optional."""
    limiter.acquire(bucket, rps)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as exc:
        return b"" if exc.code == 404 else None
    except Exception:
        return None


@dataclass
class CaaArtSource:
    """The Cover Art Archive front cover for the chosen Release's release group."""

    name: str = CAA_SOURCE

    def find(self, ctx: TrackContext) -> ArtCandidate | None:
        if not ctx.release_group_mbid:
            return None
        return ArtCandidate(
            self.name,
            ctx.release_group_mbid,
            f"{CAA_RELEASE_GROUP}/{ctx.release_group_mbid}/front-1200",
        )


@dataclass
class CaaReleaseArtSource:
    """The Cover Art Archive front cover of the chosen Release itself."""

    name: str = CAA_RELEASE_SOURCE

    def find(self, ctx: TrackContext) -> ArtCandidate | None:
        if not ctx.release_mbid:
            return None
        return ArtCandidate(
            self.name, ctx.release_mbid, f"{CAA_RELEASE}/{ctx.release_mbid}/front-1200"
        )


@dataclass
class CaaDigitalArtSource:
    """The Cover Art Archive front cover of the Release group's digital issue."""

    name: str = CAA_DIGITAL_SOURCE

    def find(self, ctx: TrackContext) -> ArtCandidate | None:
        if not ctx.digital_mbid:
            return None
        return ArtCandidate(
            self.name, ctx.digital_mbid, f"{CAA_RELEASE}/{ctx.digital_mbid}/front-1200"
        )


@dataclass(frozen=True)
class StagedArt:
    """A staged image plus the source that supplied it, so the review CSV can
    name where a cover came from."""

    path: Path
    source: str


@dataclass
class ArtStager:
    """Ordered art sources → a file under `art_dir`, one per candidate key.

    A key already on disk is never re-fetched, so re-running a diff over the
    same album costs nothing.
    """

    art_dir: Path
    limiter: RateLimiter
    sources: list[ArtSource] = field(default_factory=list)
    fetch: Callable[..., bytes | None] = fetch_bytes

    def stage(self, ctx: TrackContext, *, min_width: int = 0) -> StagedArt | None:
        for source in self.sources:
            candidate = source.find(ctx)
            if candidate is None:
                continue

            staged = self._on_disk(candidate.key)
            if staged is None:
                data = self._get(candidate)
                if data is None:
                    continue
                mime = sniff_mime(data)
                if mime is None:  # a 404 page or a redirect, not an image
                    continue

                self.art_dir.mkdir(parents=True, exist_ok=True)
                staged = self.art_dir / f"{candidate.key}{_EXT[mime]}"
                staged.write_bytes(data)

            if min_width:
                width = image_width(staged.read_bytes())
                if width is not None and width < min_width:
                    ctx.notes.append(
                        f"art: {candidate.source} cover is {width} wide,"
                        f" under {min_width}"
                    )
                    continue
            return StagedArt(staged, candidate.source)
        return None

    def _on_disk(self, key: str) -> Path | None:
        for ext in _EXT.values():
            staged = self.art_dir / f"{key}{ext}"
            if staged.exists():
                return staged
        return None

    def _get(self, candidate: ArtCandidate) -> bytes | None:
        bucket, rps = _ART_LIMITS.get(candidate.source, (candidate.source, 1.0))
        urls = [candidate.url]
        if candidate.source in (CAA_SOURCE, CAA_DIGITAL_SOURCE, CAA_RELEASE_SOURCE):
            # Not every release has the 1200px thumbnail; the full front does.
            urls.append(candidate.url.replace("front-1200", "front"))
        for url in urls:
            data = self.fetch(url, limiter=self.limiter, bucket=bucket, rps=rps)
            if data is None:
                failed_requests[candidate.source] += 1
            elif data:
                return data
        return None
