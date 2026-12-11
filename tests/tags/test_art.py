"""Tests for crater.tags.art — sniffing, embed/read/strip, multi-source staging.

The image payloads are not real images: nothing in crater decodes them, so a
valid magic prefix plus distinguishable bytes is enough to prove that the exact
bytes staged are the exact bytes embedded, stashed and restored.
"""

from __future__ import annotations

import struct
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

import mutagen.flac
import mutagen.id3
import pytest

from crater.tags.art import (
    CAA_RELEASE,
    CAA_RELEASE_GROUP,
    ArtBlob,
    ArtStager,
    CaaArtSource,
    CaaDigitalArtSource,
    CaaReleaseArtSource,
    StagedArt,
    art_count,
    embed_art,
    fetch_bytes,
    image_width,
    read_art,
    sniff_mime,
    strip_art,
)
from crater.tags.enrich import USER_AGENT, ArtCandidate, ArtSource
from crater.tags.merge import TrackContext
from crater.tags.models import TAGGABLE_FIELDS
from crater.tags.ratelimit import RateLimiter

PNG_A = b"\x89PNG\r\n\x1a\n" + b"payload A" * 4
PNG_B = b"\x89PNG\r\n\x1a\n" + b"payload B" * 4
JPEG_A = b"\xff\xd8\xff" + b"payload J" * 4


def png_of_width(width: int) -> bytes:
    """A PNG signature and IHDR chunk: enough header for image_width."""
    ihdr = struct.pack(">IIBBBBB", width, 64, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + ihdr + b"\0" * 4


def jpeg_of_width(width: int) -> bytes:
    """SOI, an APP0 and a DHT segment, then SOF0, so the walk has to skip two."""
    app0 = b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\0" + b"\0" * 9
    dht = b"\xff\xc4" + struct.pack(">H", 2)
    sof0 = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, 64, width, 1) + b"\x01\x11\0"
    return b"\xff\xd8" + app0 + dht + sof0 + b"\xff\xd9"


FRONT_1200 = f"{CAA_RELEASE_GROUP}/rg-abc/front-1200"
FRONT = f"{CAA_RELEASE_GROUP}/rg-abc/front"
DIGITAL_1200 = f"{CAA_RELEASE}/rel-dig/front-1200"
DIGITAL_FRONT = f"{CAA_RELEASE}/rel-dig/front"
RELEASE_1200 = f"{CAA_RELEASE}/rel-chosen/front-1200"
RELEASE_FRONT = f"{CAA_RELEASE}/rel-chosen/front"
DEEZER_COVER = "https://cdn.deezer.test/album/123/cover_xl.jpg"
ITUNES_COVER = "https://is1.itunes.test/456/1200x1200bb.jpg"


class FakeFetch:
    """Canned image bytes by URL + a call log. Unknown URL = a failed request."""

    def __init__(self, payloads: dict[str, bytes]) -> None:
        self.payloads = payloads
        self.calls: list[tuple[str, str, float]] = []

    def __call__(
        self, url: str, *, limiter: RateLimiter, bucket: str, rps: float
    ) -> bytes | None:
        self.calls.append((url, bucket, rps))
        return self.payloads.get(url)

    @property
    def urls(self) -> list[str]:
        return [url for url, _, _ in self.calls]


class StubArtSource:
    """One canned candidate + a call counter, so "the later sources were never
    consulted" is an assertion rather than a hope."""

    def __init__(self, name: str, candidate: ArtCandidate | None) -> None:
        self.name = name
        self.candidate = candidate
        self.calls = 0

    def find(self, ctx: TrackContext) -> ArtCandidate | None:
        self.calls += 1
        return self.candidate


def _ctx(
    *,
    release_mbid: str | None = None,
    digital_mbid: str | None = None,
    release_group_mbid: str | None = "rg-abc",
) -> TrackContext:
    return TrackContext(
        path=Path("/tmp/track.flac"),
        before=dict.fromkeys(TAGGABLE_FIELDS),
        duration_s=200.0,
        recording_mbid="rec-abc",
        release_mbid=release_mbid,
        digital_mbid=digital_mbid,
        release_group_mbid=release_group_mbid,
    )


def add_second_picture(path: Path) -> None:
    """Add a back cover beside the front, the way a tagger leaves a file."""
    if path.suffix == ".flac":
        audio = mutagen.flac.FLAC(path)
        picture = mutagen.flac.Picture()
        picture.type = 4
        picture.mime = "image/png"
        picture.data = PNG_B
        audio.add_picture(picture)
    else:
        audio = mutagen.File(path)
        audio.tags.add(
            mutagen.id3.APIC(
                encoding=3, mime="image/png", type=4, desc="back", data=PNG_B
            )
        )
    audio.save()


def _stager(
    art_dir: Path, payloads: dict[str, bytes], sources: list[ArtSource] | None = None
) -> tuple[ArtStager, FakeFetch]:
    fetch = FakeFetch(payloads)
    stager = ArtStager(
        art_dir,
        RateLimiter(),
        [CaaArtSource()] if sources is None else sources,
        fetch,
    )
    return stager, fetch


# ---------------------------------------------------------------------------
# sniff_mime
# ---------------------------------------------------------------------------


class TestSniffMime:
    @pytest.mark.parametrize(
        "data,expected",
        [
            (PNG_A, "image/png"),
            (JPEG_A, "image/jpeg"),
            (b"GIF89a not supported", None),
            (b"", None),
        ],
    )
    def test_magic_bytes_decide(self, data: bytes, expected: str | None) -> None:
        assert sniff_mime(data) == expected


class TestImageWidth:
    @pytest.mark.parametrize(
        "data,expected",
        [
            (png_of_width(1200), 1200),
            (jpeg_of_width(640), 640),
            (PNG_A, None),
            (JPEG_A, None),
            (png_of_width(1200)[:18], None),
            (jpeg_of_width(640)[:-7], None),  # cut inside the SOF0 width
            (b"GIF89a not supported", None),
            (b"", None),
        ],
    )
    def test_width_comes_from_the_header(
        self, data: bytes, expected: int | None
    ) -> None:
        assert image_width(data) == expected


# ---------------------------------------------------------------------------
# embed / read / strip
# ---------------------------------------------------------------------------


class TestRoundTrip:
    @pytest.fixture(params=["flac", "mp3", "aiff"])
    def audio_file(
        self,
        request: pytest.FixtureRequest,
        flac_with_tags: Path,
        mp3_with_tags: Path,
        aiff_with_tags: Path,
    ) -> Path:
        return {"flac": flac_with_tags, "mp3": mp3_with_tags, "aiff": aiff_with_tags}[
            request.param
        ]

    def test_no_art_reads_as_none(self, audio_file: Path) -> None:
        assert read_art(audio_file) is None

    def test_embed_then_read_returns_the_exact_bytes(self, audio_file: Path) -> None:
        embed_art(audio_file, ArtBlob(PNG_A, "image/png"))

        blob = read_art(audio_file)
        assert blob is not None
        assert blob.data == PNG_A
        assert blob.mime == "image/png"

    def test_embed_replaces_rather_than_appends(self, audio_file: Path) -> None:
        embed_art(audio_file, ArtBlob(PNG_A, "image/png"))
        embed_art(audio_file, ArtBlob(JPEG_A, "image/jpeg"))

        blob = read_art(audio_file)
        assert blob is not None
        assert blob.data == JPEG_A
        assert blob.mime == "image/jpeg"

    def test_strip_removes_the_picture(self, audio_file: Path) -> None:
        embed_art(audio_file, ArtBlob(PNG_A, "image/png"))
        strip_art(audio_file)

        assert read_art(audio_file) is None

    def test_pictures_are_counted(self, audio_file: Path) -> None:
        assert art_count(audio_file) == 0
        embed_art(audio_file, ArtBlob(PNG_A, "image/png"))
        assert art_count(audio_file) == 1
        add_second_picture(audio_file)
        assert art_count(audio_file) == 2

    def test_declared_mime_does_not_override_the_bytes(self, audio_file: Path) -> None:
        embed_art(audio_file, ArtBlob(JPEG_A, "image/png"))

        blob = read_art(audio_file)
        assert blob is not None
        assert blob.mime == "image/jpeg"


# ---------------------------------------------------------------------------
# fetch_bytes
# ---------------------------------------------------------------------------


class _FakeResponse:
    def __init__(self, body: bytes) -> None:
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeResponse:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


class TestFetchBytes:
    def test_rate_limits_before_requesting(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        events: list[str] = []
        seen: list[urllib.request.Request] = []

        class Limiter:
            def acquire(self, name: str, rps: float) -> None:
                events.append(f"acquire {name} {rps}")

        def fake_urlopen(request: Any, timeout: float) -> _FakeResponse:
            events.append("request")
            seen.append(request)
            return _FakeResponse(PNG_A)

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        data = fetch_bytes(
            FRONT_1200,
            limiter=Limiter(),  # type: ignore[arg-type]
            bucket="caa",
            rps=1.0,
        )

        assert data == PNG_A
        assert events == ["acquire caa 1.0", "request"]
        assert seen[0].get_header("User-agent") == USER_AGENT

    def test_any_failure_is_none(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def boom(request: Any, timeout: float) -> _FakeResponse:
            raise urllib.error.URLError("no route")

        monkeypatch.setattr(urllib.request, "urlopen", boom)
        assert (
            fetch_bytes(FRONT_1200, limiter=RateLimiter(), bucket="caa", rps=1.0)
            is None
        )


# ---------------------------------------------------------------------------
# ArtStager
# ---------------------------------------------------------------------------


class TestCaaArtSource:
    def test_candidate_is_the_release_groups_1200px_front(self) -> None:
        assert CaaArtSource().find(_ctx()) == ArtCandidate(
            "coverartarchive", "rg-abc", FRONT_1200
        )

    def test_no_release_group_means_no_candidate(self, tmp_path: Path) -> None:
        stager, fetch = _stager(tmp_path / "art", {FRONT_1200: PNG_A})

        assert stager.stage(_ctx(release_group_mbid=None)) is None
        assert fetch.calls == []


class TestCaaDigitalArtSource:
    def test_candidate_is_the_digital_issues_1200px_front(self) -> None:
        assert CaaDigitalArtSource().find(_ctx(digital_mbid="rel-dig")) == (
            ArtCandidate("coverartarchive-digital", "rel-dig", DIGITAL_1200)
        )

    def test_no_digital_issue_means_no_candidate(self) -> None:
        assert CaaDigitalArtSource().find(_ctx()) is None

    def test_falls_back_to_front_in_the_caa_bucket(self, tmp_path: Path) -> None:
        stager, fetch = _stager(
            tmp_path / "art", {DIGITAL_FRONT: PNG_B}, [CaaDigitalArtSource()]
        )

        staged = stager.stage(_ctx(digital_mbid="rel-dig"))

        assert staged == StagedArt(
            tmp_path / "art" / "rel-dig.png", "coverartarchive-digital"
        )
        assert staged.path.read_bytes() == PNG_B
        assert fetch.calls == [(DIGITAL_1200, "caa", 1.0), (DIGITAL_FRONT, "caa", 1.0)]


class TestCaaReleaseArtSource:
    def test_candidate_is_the_chosen_releases_1200px_front(self) -> None:
        assert CaaReleaseArtSource().find(_ctx(release_mbid="rel-chosen")) == (
            ArtCandidate("coverartarchive-release", "rel-chosen", RELEASE_1200)
        )

    def test_no_chosen_release_means_no_candidate(self) -> None:
        assert CaaReleaseArtSource().find(_ctx()) is None

    def test_falls_back_to_front_in_the_caa_bucket(self, tmp_path: Path) -> None:
        stager, fetch = _stager(
            tmp_path / "art", {RELEASE_FRONT: PNG_B}, [CaaReleaseArtSource()]
        )

        staged = stager.stage(_ctx(release_mbid="rel-chosen"))

        assert staged == StagedArt(
            tmp_path / "art" / "rel-chosen.png", "coverartarchive-release"
        )
        assert staged.path.read_bytes() == PNG_B
        assert fetch.calls == [(RELEASE_1200, "caa", 1.0), (RELEASE_FRONT, "caa", 1.0)]


class TestArtStager:
    def test_front_1200_is_written_under_its_mbid(self, tmp_path: Path) -> None:
        stager, fetch = _stager(tmp_path / "art", {FRONT_1200: PNG_A})

        staged = stager.stage(_ctx())

        assert staged == StagedArt(tmp_path / "art" / "rg-abc.png", "coverartarchive")
        assert staged.path.read_bytes() == PNG_A
        assert [(b, r) for _, b, r in fetch.calls] == [("caa", 1.0)]

    def test_jpeg_gets_a_jpg_extension(self, tmp_path: Path) -> None:
        stager, _ = _stager(tmp_path / "art", {FRONT_1200: JPEG_A})
        assert stager.stage(_ctx()) == StagedArt(
            tmp_path / "art" / "rg-abc.jpg", "coverartarchive"
        )

    def test_already_on_disk_is_never_fetched(self, tmp_path: Path) -> None:
        art_dir = tmp_path / "art"
        art_dir.mkdir()
        (art_dir / "rg-abc.png").write_bytes(PNG_A)
        stager, fetch = _stager(art_dir, {FRONT_1200: PNG_B})

        assert stager.stage(_ctx()) == StagedArt(
            art_dir / "rg-abc.png", "coverartarchive"
        )
        assert fetch.calls == []
        assert (art_dir / "rg-abc.png").read_bytes() == PNG_A

    def test_falls_back_to_front_when_front_1200_is_missing(
        self, tmp_path: Path
    ) -> None:
        stager, fetch = _stager(tmp_path / "art", {FRONT: PNG_B})

        staged = stager.stage(_ctx())

        assert staged is not None
        assert staged.path.read_bytes() == PNG_B
        assert fetch.urls == [FRONT_1200, FRONT]

    def test_no_art_at_either_url(self, tmp_path: Path) -> None:
        stager, fetch = _stager(tmp_path / "art", {})

        assert stager.stage(_ctx()) is None
        assert fetch.urls == [FRONT_1200, FRONT]
        assert not (tmp_path / "art").exists()

    def test_unrecognized_format_is_not_staged(self, tmp_path: Path) -> None:
        stager, _ = _stager(tmp_path / "art", {FRONT_1200: b"GIF89a nope"})

        assert stager.stage(_ctx()) is None
        assert not (tmp_path / "art").exists()


# ---------------------------------------------------------------------------
# ArtStager — the source chain
# ---------------------------------------------------------------------------


CAA_CANDIDATE = ArtCandidate("coverartarchive", "rg-abc", FRONT_1200)
DEEZER_CANDIDATE = ArtCandidate("deezer", "deezer-123", DEEZER_COVER)
ITUNES_CANDIDATE = ArtCandidate("itunes", "itunes-456", ITUNES_COVER)


def _chain(
    art_dir: Path,
    payloads: dict[str, bytes],
    *candidates: ArtCandidate | None,
) -> tuple[ArtStager, FakeFetch, list[StubArtSource]]:
    sources = [
        StubArtSource(name, candidate)
        for name, candidate in zip(
            ("coverartarchive", "deezer", "itunes"), candidates, strict=True
        )
    ]
    stager, fetch = _stager(art_dir, payloads, list(sources))
    return stager, fetch, sources


class TestSourceChain:
    def test_sources_with_no_candidate_are_skipped(self, tmp_path: Path) -> None:
        stager, fetch, sources = _chain(tmp_path / "art", {}, None, None, None)

        assert stager.stage(_ctx()) is None
        assert [s.calls for s in sources] == [1, 1, 1]
        assert fetch.calls == []

    def test_a_failed_fetch_falls_through_to_the_next_source(
        self, tmp_path: Path
    ) -> None:
        stager, fetch, sources = _chain(
            tmp_path / "art",
            {ITUNES_COVER: PNG_B},
            CAA_CANDIDATE,
            DEEZER_CANDIDATE,
            ITUNES_CANDIDATE,
        )

        staged = stager.stage(_ctx())

        assert staged == StagedArt(tmp_path / "art" / "itunes-456.png", "itunes")
        assert staged.path.read_bytes() == PNG_B
        assert [s.calls for s in sources] == [1, 1, 1]
        assert fetch.urls == [FRONT_1200, FRONT, DEEZER_COVER, ITUNES_COVER]

    def test_the_first_source_with_bytes_wins(self, tmp_path: Path) -> None:
        stager, fetch, sources = _chain(
            tmp_path / "art",
            {DEEZER_COVER: PNG_A, ITUNES_COVER: PNG_B},
            None,
            DEEZER_CANDIDATE,
            ITUNES_CANDIDATE,
        )

        staged = stager.stage(_ctx())

        assert staged == StagedArt(tmp_path / "art" / "deezer-123.png", "deezer")
        assert staged.path.read_bytes() == PNG_A
        assert [s.calls for s in sources] == [1, 1, 0]
        assert fetch.urls == [DEEZER_COVER]

    def test_a_key_already_on_disk_short_circuits_its_source(
        self, tmp_path: Path
    ) -> None:
        art_dir = tmp_path / "art"
        art_dir.mkdir()
        (art_dir / "deezer-123.jpg").write_bytes(JPEG_A)
        stager, fetch, sources = _chain(
            art_dir,
            {DEEZER_COVER: PNG_A},
            None,
            DEEZER_CANDIDATE,
            ITUNES_CANDIDATE,
        )

        assert stager.stage(_ctx()) == StagedArt(art_dir / "deezer-123.jpg", "deezer")
        assert fetch.calls == []
        assert [s.calls for s in sources] == [1, 1, 0]

    def test_unsniffable_bytes_fall_through_and_write_nothing(
        self, tmp_path: Path
    ) -> None:
        art_dir = tmp_path / "art"
        stager, _, _ = _chain(
            art_dir,
            {DEEZER_COVER: b"<html>404</html>", ITUNES_COVER: PNG_B},
            None,
            DEEZER_CANDIDATE,
            ITUNES_CANDIDATE,
        )

        assert stager.stage(_ctx()) == StagedArt(art_dir / "itunes-456.png", "itunes")
        assert not (art_dir / "deezer-123.png").exists()
        assert not (art_dir / "deezer-123.jpg").exists()

    def test_each_source_gets_its_own_bucket_and_rate(self, tmp_path: Path) -> None:
        stager, fetch, _ = _chain(
            tmp_path / "art",
            {ITUNES_COVER: PNG_B},
            CAA_CANDIDATE,
            DEEZER_CANDIDATE,
            ITUNES_CANDIDATE,
        )

        stager.stage(_ctx())

        assert [(b, r) for _, b, r in fetch.calls] == [
            ("caa", 1.0),
            ("caa", 1.0),
            ("deezer", 10.0),
            ("itunes", 0.3),
        ]


NARROW_NOTE = "art: coverartarchive cover is 150 wide, under 500"


class TestMinWidth:
    def test_a_narrow_cover_is_passed_over_for_the_next_source(
        self, tmp_path: Path
    ) -> None:
        art_dir = tmp_path / "art"
        stager, fetch, _ = _chain(
            art_dir,
            {FRONT_1200: png_of_width(150), DEEZER_COVER: png_of_width(600)},
            CAA_CANDIDATE,
            DEEZER_CANDIDATE,
            None,
        )
        ctx = _ctx()

        staged = stager.stage(ctx, min_width=500)

        assert staged == StagedArt(art_dir / "deezer-123.png", "deezer")
        assert ctx.notes == [NARROW_NOTE]
        assert fetch.urls == [FRONT_1200, DEEZER_COVER]
        # kept on disk so the next diff does not fetch it again
        assert (art_dir / "rg-abc.png").read_bytes() == png_of_width(150)

    def test_a_narrow_cover_already_on_disk_is_passed_over(
        self, tmp_path: Path
    ) -> None:
        art_dir = tmp_path / "art"
        art_dir.mkdir()
        (art_dir / "rg-abc.png").write_bytes(png_of_width(150))
        stager, fetch, _ = _chain(
            art_dir,
            {DEEZER_COVER: png_of_width(600)},
            CAA_CANDIDATE,
            DEEZER_CANDIDATE,
            None,
        )
        ctx = _ctx()

        staged = stager.stage(ctx, min_width=500)

        assert staged == StagedArt(art_dir / "deezer-123.png", "deezer")
        assert ctx.notes == [NARROW_NOTE]
        assert fetch.urls == [DEEZER_COVER]

    def test_an_unreadable_width_is_accepted(self, tmp_path: Path) -> None:
        stager, _, _ = _chain(
            tmp_path / "art", {FRONT_1200: PNG_A}, CAA_CANDIDATE, None, None
        )
        ctx = _ctx()

        assert stager.stage(ctx, min_width=500) == StagedArt(
            tmp_path / "art" / "rg-abc.png", "coverartarchive"
        )
        assert ctx.notes == []

    def test_no_floor_stages_the_narrow_cover(self, tmp_path: Path) -> None:
        stager, _, _ = _chain(
            tmp_path / "art",
            {FRONT_1200: png_of_width(150), DEEZER_COVER: png_of_width(600)},
            CAA_CANDIDATE,
            DEEZER_CANDIDATE,
            None,
        )
        ctx = _ctx()

        assert stager.stage(ctx) == StagedArt(
            tmp_path / "art" / "rg-abc.png", "coverartarchive"
        )
        assert ctx.notes == []


def _default_chain(
    art_dir: Path, payloads: dict[str, bytes]
) -> tuple[ArtStager, FakeFetch, list[StubArtSource]]:
    """The default order, with stubbed shops so only the CAA steps build URLs."""
    shops = [
        StubArtSource("deezer", DEEZER_CANDIDATE),
        StubArtSource("itunes", ITUNES_CANDIDATE),
    ]
    stager, fetch = _stager(
        art_dir,
        payloads,
        [CaaReleaseArtSource(), CaaDigitalArtSource(), *shops, CaaArtSource()],
    )
    return stager, fetch, shops


class TestDefaultChain:
    def test_the_digital_issue_comes_before_the_shops(self, tmp_path: Path) -> None:
        stager, fetch, shops = _default_chain(
            tmp_path / "art", {DIGITAL_1200: PNG_A, DEEZER_COVER: PNG_B}
        )

        staged = stager.stage(_ctx(digital_mbid="rel-dig"))

        assert staged == StagedArt(
            tmp_path / "art" / "rel-dig.png", "coverartarchive-digital"
        )
        assert staged.path.read_bytes() == PNG_A
        assert fetch.calls == [(DIGITAL_1200, "caa", 1.0)]
        assert [s.calls for s in shops] == [0, 0]

    def test_without_a_digital_issue_deezer_is_asked_first(
        self, tmp_path: Path
    ) -> None:
        stager, fetch, shops = _default_chain(
            tmp_path / "art", {DEEZER_COVER: PNG_B, FRONT_1200: PNG_A}
        )

        assert stager.stage(_ctx()) == StagedArt(
            tmp_path / "art" / "deezer-123.png", "deezer"
        )
        assert fetch.urls == [DEEZER_COVER]
        assert [s.calls for s in shops] == [1, 0]

    def test_each_step_is_reached_only_when_the_one_before_finds_nothing(
        self, tmp_path: Path
    ) -> None:
        stager, fetch, _ = _default_chain(tmp_path / "art", {FRONT: PNG_A})

        staged = stager.stage(_ctx(digital_mbid="rel-dig"))

        assert staged == StagedArt(tmp_path / "art" / "rg-abc.png", "coverartarchive")
        assert fetch.calls == [
            (DIGITAL_1200, "caa", 1.0),
            (DIGITAL_FRONT, "caa", 1.0),
            (DEEZER_COVER, "deezer", 10.0),
            (ITUNES_COVER, "itunes", 0.3),
            (FRONT_1200, "caa", 1.0),
            (FRONT, "caa", 1.0),
        ]
