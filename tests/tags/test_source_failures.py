"""A Source request that fails is counted, noted on the Track's row, reported at
the end of `tags diff`, and never cached; a real "no result" is none of these.

No network: `urllib.request.urlopen` or the injected fetcher is stubbed, and
every limiter skips its sleep.
"""

from __future__ import annotations

import sqlite3
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from click.testing import CliRunner

from crater.cli import main
from crater.db.repo import SourceCacheRepo
from crater.tags import enrich
from crater.tags.art import CAA_RELEASE_GROUP, ArtStager, CaaArtSource
from crater.tags.diff import generate_diff
from crater.tags.enrich import DeezerSource, ITunesSource, MbGenreFetcher, MbSource
from crater.tags.merge import StaticSource
from crater.tags.ratelimit import RateLimiter
from tests.tags import test_pins as pins
from tests.tags.test_art import _ctx as _art_ctx
from tests.tags.test_enrich import (
    DEEZER_SEARCH,
    MB_GENRES,
    FakeFetch,
    _ctx,
    _deezer_hit,
    _FakeResponse,
)
from tests.tags.test_merge import StubSource, _merge
from tests.tags.test_merge import _ctx as _merge_ctx


def _limiter() -> RateLimiter:
    return RateLimiter(sleep=lambda _: None)


def _failed() -> dict[str, int]:
    return dict(enrich.failed_requests)


@pytest.fixture(autouse=True)
def _fresh_count() -> None:
    enrich.failed_requests.clear()


def _no_connection(request: Any, timeout: float) -> _FakeResponse:
    raise urllib.error.URLError("no route")


def _status(code: int) -> Callable[[Any, float], _FakeResponse]:
    def urlopen(request: Any, timeout: float) -> _FakeResponse:
        raise urllib.error.HTTPError(request.full_url, code, "boom", None, None)  # type: ignore[arg-type]

    return urlopen


def _not_json(request: Any, timeout: float) -> _FakeResponse:
    return _FakeResponse(b"<html>Service Unavailable</html>")


_KINDS = pytest.mark.parametrize(
    "urlopen",
    [_no_connection, _status(500), _not_json],
    ids=["no connection", "error status", "not json"],
)


# ---------------------------------------------------------------------------
# 1. Each Source counts its failed requests, whatever the failure
# ---------------------------------------------------------------------------


class TestEachSourceCountsFailures:
    @_KINDS
    def test_deezer(
        self, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, urlopen: Any
    ) -> None:
        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        source = DeezerSource(SourceCacheRepo(db), _limiter())

        assert source.propose(_ctx(), frozenset({"genre"})) == {}
        assert _failed() == {"deezer": 1}

    @_KINDS
    def test_itunes(
        self, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, urlopen: Any
    ) -> None:
        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        source = ITunesSource(SourceCacheRepo(db), _limiter())

        assert source.propose(_ctx(), frozenset({"genre"})) == {}
        assert _failed() == {"itunes": 1}

    @_KINDS
    def test_musicbrainz_genres(
        self, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch, urlopen: Any
    ) -> None:
        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        fetcher = MbGenreFetcher(SourceCacheRepo(db), _limiter())
        source = MbSource(StaticSource("musicbrainz", {}), fetcher)

        assert source.propose(_ctx(), frozenset({"genre"})) == {}
        # One request, however many attempts it took.
        assert _failed() == {"musicbrainz": 1}

    @pytest.mark.parametrize(
        "urlopen", [_no_connection, _status(500)], ids=["no connection", "error status"]
    )
    def test_cover_art_archive(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, urlopen: Any
    ) -> None:
        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        stager = ArtStager(tmp_path / "art", _limiter(), [CaaArtSource()])

        assert stager.stage(_art_ctx()) is None
        # The 1200px front, then the full front.
        assert _failed() == {"coverartarchive": 2}

    def test_a_cover_art_404_is_no_image_not_a_failure(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[str] = []

        def urlopen(request: Any, timeout: float) -> _FakeResponse:
            seen.append(request.full_url)
            return _status(404)(request, timeout)

        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        stager = ArtStager(tmp_path / "art", _limiter(), [CaaArtSource()])

        assert stager.stage(_art_ctx()) is None
        assert seen == [
            f"{CAA_RELEASE_GROUP}/rg-abc/front-1200",
            f"{CAA_RELEASE_GROUP}/rg-abc/front",
        ]
        assert _failed() == {}

    def test_an_empty_result_is_not_a_failure(self, db: sqlite3.Connection) -> None:
        fetch = FakeFetch({DEEZER_SEARCH: {"data": []}})
        source = DeezerSource(SourceCacheRepo(db), _limiter(), fetch)

        assert source.propose(_ctx(), frozenset({"genre"})) == {}
        assert _failed() == {}


# ---------------------------------------------------------------------------
# 2. The row of a Track that lost a request names the Source
# ---------------------------------------------------------------------------


class TestRowNote:
    def test_a_lost_request_is_noted_on_the_row(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        cache = SourceCacheRepo(db)
        [diff] = generate_diff(
            db,
            [flac_with_tags],
            client=pins._client(),
            lookup_cfg=pins.CFG,
            enrichers={"deezer": DeezerSource(cache, _limiter(), FakeFetch({}))},
        )

        assert "deezer: 1 request(s) failed" in diff.notes.split("; ")

    def test_no_note_when_nothing_failed(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        cache = SourceCacheRepo(db)
        fetch = FakeFetch({DEEZER_SEARCH: {"data": []}})
        [diff] = generate_diff(
            db,
            [flac_with_tags],
            client=pins._client(),
            lookup_cfg=pins.CFG,
            enrichers={"deezer": DeezerSource(cache, _limiter(), fetch)},
        )

        assert "failed" not in diff.notes


# ---------------------------------------------------------------------------
# 3. A failed request is not cached, so the next diff asks again
# ---------------------------------------------------------------------------


class TestNotCached:
    def test_a_failed_search_is_asked_again(self, db: sqlite3.Connection) -> None:
        cache = SourceCacheRepo(db)
        fetch = FakeFetch(
            {DEEZER_SEARCH: {"data": [_deezer_hit()]}}, {DEEZER_SEARCH: 1}
        )
        source = DeezerSource(cache, _limiter(), fetch)

        source.propose(_ctx(), frozenset({"genre"}))
        assert cache.get("deezer", DEEZER_SEARCH) is None

        source.propose(_ctx(), frozenset({"genre"}))
        assert fetch.urls.count(DEEZER_SEARCH) == 2
        assert cache.get("deezer", DEEZER_SEARCH) == {"data": [_deezer_hit()]}

    def test_an_empty_result_is_cached(self, db: sqlite3.Connection) -> None:
        cache = SourceCacheRepo(db)
        source = DeezerSource(
            cache, _limiter(), FakeFetch({DEEZER_SEARCH: {"data": []}})
        )

        source.propose(_ctx(), frozenset({"genre"}))
        assert cache.get("deezer", DEEZER_SEARCH) == {"data": []}


# ---------------------------------------------------------------------------
# 3b. Deezer's HTTP 200 error body is a failure, except code 800 ("no data")
# ---------------------------------------------------------------------------

_QUOTA = {"error": {"type": "Exception", "message": "Quota limit exceeded", "code": 4}}
_NO_DATA = {"error": {"type": "DataException", "message": "no data", "code": 800}}


class TestErrorBody:
    def test_an_error_body_is_a_failure_and_not_cached(
        self, db: sqlite3.Connection
    ) -> None:
        cache = SourceCacheRepo(db)
        source = DeezerSource(cache, _limiter(), FakeFetch({DEEZER_SEARCH: _QUOTA}))

        assert source.propose(_ctx(), frozenset({"genre"})) == {}
        assert cache.get("deezer", DEEZER_SEARCH) is None
        assert _failed() == {"deezer": 1}

    def test_an_error_body_is_noted_on_the_row(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        cache = SourceCacheRepo(db)
        fetch = FakeFetch({DEEZER_SEARCH: _QUOTA})
        [diff] = generate_diff(
            db,
            [flac_with_tags],
            client=pins._client(),
            lookup_cfg=pins.CFG,
            enrichers={"deezer": DeezerSource(cache, _limiter(), fetch)},
        )

        assert "deezer: 1 request(s) failed" in diff.notes.split("; ")

    def test_no_data_is_cached_and_not_a_failure(self, db: sqlite3.Connection) -> None:
        cache = SourceCacheRepo(db)
        source = DeezerSource(cache, _limiter(), FakeFetch({DEEZER_SEARCH: _NO_DATA}))

        assert source.propose(_ctx(), frozenset({"genre"})) == {}
        assert cache.get("deezer", DEEZER_SEARCH) == _NO_DATA
        assert _failed() == {}

    def test_a_cached_error_body_is_fetched_again_and_replaced(
        self, db: sqlite3.Connection
    ) -> None:
        cache = SourceCacheRepo(db)
        cache.put("deezer", DEEZER_SEARCH, _QUOTA)
        good = {"data": [_deezer_hit()]}
        fetch = FakeFetch({DEEZER_SEARCH: good})

        payload = enrich._cached_json(
            cache, fetch, DEEZER_SEARCH, limiter=_limiter(), bucket="deezer", rps=1.0
        )

        assert payload == good
        assert fetch.urls == [DEEZER_SEARCH]
        assert cache.get("deezer", DEEZER_SEARCH) == good

    def test_an_error_body_then_a_good_answer_is_retried(
        self, db: sqlite3.Connection
    ) -> None:
        cache = SourceCacheRepo(db)
        good = {"data": [_deezer_hit()]}
        answers: list[object] = [_QUOTA, good]

        def fetch(url: str, **_: Any) -> object | None:
            return answers.pop(0)

        payload = enrich._cached_json(
            cache,
            fetch,
            DEEZER_SEARCH,
            limiter=_limiter(),
            bucket="deezer",
            rps=1.0,
            attempts=2,
        )

        assert payload == good
        assert cache.get("deezer", DEEZER_SEARCH) == good
        assert _failed() == {}


# ---------------------------------------------------------------------------
# 4. A MusicBrainz genre request that gets a 503 is retried
# ---------------------------------------------------------------------------


class TestMbGenreRetry:
    def test_a_503_is_retried(
        self, db: sqlite3.Connection, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        answers = [
            _status(503),
            lambda r, t: _FakeResponse(b'{"genres": [{"name": "techno", "count": 7}]}'),
        ]
        seen: list[str] = []

        def urlopen(request: Any, timeout: float) -> _FakeResponse:
            seen.append(request.full_url)
            return answers.pop(0)(request, timeout)

        monkeypatch.setattr(urllib.request, "urlopen", urlopen)
        fetcher = MbGenreFetcher(SourceCacheRepo(db), _limiter())
        source = MbSource(StaticSource("musicbrainz", {}), fetcher)

        assert source.propose(_ctx(), frozenset({"genre"})) == {"genre": "techno"}
        assert seen == [MB_GENRES, MB_GENRES]
        assert _failed() == {}


# ---------------------------------------------------------------------------
# 5. MusicBrainz genres are asked only after the earlier Sources come up empty
# ---------------------------------------------------------------------------


class TestGenreOrder:
    _ORDER = {"title": ("musicbrainz",), "genre": ("deezer", "musicbrainz")}

    def test_an_earlier_genre_means_musicbrainz_is_not_asked_for_one(self) -> None:
        mb = StubSource("musicbrainz", {"title": "T", "genre": "MB Genre"})
        deezer = StubSource("deezer", {"genre": "House"})

        result = _merge(_merge_ctx(), self._ORDER, mb, deezer)

        assert result.after["genre"] == "House"
        assert mb.asked == [frozenset({"title"})]

    def test_musicbrainz_is_asked_once_the_earlier_sources_have_none(self) -> None:
        mb = StubSource("musicbrainz", {"title": "T", "genre": "MB Genre"})
        deezer = StubSource("deezer", {})

        result = _merge(_merge_ctx(), self._ORDER, mb, deezer)

        assert result.after["genre"] == "MB Genre"
        assert result.winners["genre"] == "musicbrainz"
        assert mb.asked == [frozenset({"title"}), frozenset({"genre"})]

    def test_no_genre_request_when_deezer_gave_one(
        self, db: sqlite3.Connection, flac_with_tags: Path
    ) -> None:
        cache = SourceCacheRepo(db)
        deezer = FakeFetch(
            {
                DEEZER_SEARCH: {"data": [_deezer_hit(duration=1)]},
                "https://api.deezer.com/album/99": {
                    "genres": {"data": [{"name": "Dance"}]}
                },
            }
        )
        genres = FakeFetch({})
        [diff] = generate_diff(
            db,
            [flac_with_tags],
            client=pins._client(),
            lookup_cfg=pins.CFG,
            enrichers={"deezer": DeezerSource(cache, _limiter(), deezer)},
            mb_genre_fetcher=MbGenreFetcher(cache, _limiter(), genres),
        )

        assert diff.after["genre"] == "Dance"
        assert genres.calls == []


# ---------------------------------------------------------------------------
# 1 and 6. `tags diff` ends with one line per failing Source, and with nothing
# new when none failed
# ---------------------------------------------------------------------------


def _run_diff(
    tmp_library: Path,
    tmp_path: Path,
    path: Path,
    monkeypatch: pytest.MonkeyPatch,
    urlopen: Callable[[Any, float], _FakeResponse],
) -> Any:
    monkeypatch.setattr("crater.cli.RealMbClient", lambda **kw: pins._client())
    monkeypatch.setattr("crater.cli.RateLimiter", _limiter)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
        "CRATER_LIBRARY_ROOT": str(tmp_library),
    }
    return CliRunner().invoke(main, ["tags", "diff", str(path)], env=env)


class TestCliClosingLines:
    def test_each_failing_source_gets_one_closing_line(
        self,
        tmp_library: Path,
        tmp_path: Path,
        flac_with_tags: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        result = _run_diff(
            tmp_library, tmp_path, flac_with_tags, monkeypatch, _no_connection
        )

        assert result.exit_code == 0
        lines = result.stderr.splitlines()
        failing = [line for line in lines if line.endswith("request(s) failed")]
        assert failing == [
            "warning: 2 coverartarchive request(s) failed",
            "warning: 2 coverartarchive-release request(s) failed",
            "warning: 2 deezer request(s) failed",
            "warning: 2 itunes request(s) failed",
            "warning: 1 musicbrainz request(s) failed",
        ]
        assert result.output.endswith("\n".join(failing) + "\n")

    def test_no_failure_prints_nothing_new(
        self,
        tmp_library: Path,
        tmp_path: Path,
        flac_with_tags: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        def answer(request: Any, timeout: float) -> _FakeResponse:
            if "coverartarchive.org" in request.full_url:
                return _status(404)(request, timeout)
            return _FakeResponse(b"{}")

        result = _run_diff(tmp_library, tmp_path, flac_with_tags, monkeypatch, answer)

        assert result.exit_code == 0
        assert "failed" not in result.output
        assert result.stdout.splitlines()[-1].startswith("wrote 1 track diff(s) to ")
