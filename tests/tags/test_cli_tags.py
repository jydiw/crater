"""CLI-level tests for revert / history / forget / prune.

The runner points crater at the tmp library and an isolated XDG_CONFIG_HOME,
so no real config file is read or scaffolded.
"""

import json
import sqlite3
from collections.abc import Callable
from pathlib import Path

import mutagen.flac
import pytest
from click.testing import CliRunner, Result

from crater.cli import main
from crater.db.repo import TrackRepo
from crater.tags.api import generate_diff, pin_release
from crater.tags.art import ArtStager
from crater.tags.errors import ConfigError, MBLookupError
from crater.tags.lookup import LookupConfig
from crater.tags.models import ApplyResult
from tests.conftest import _write_silent_flac
from tests.tags import test_pins as pins
from tests.tags.test_comments import _flac, _mp3
from tests.tags.test_lookup import StubClient, _entry, _search_match


@pytest.fixture()
def cli(tmp_library: Path, tmp_path: Path) -> Callable[..., Result]:
    runner = CliRunner()
    env = {
        "XDG_CONFIG_HOME": str(tmp_path / "xdg"),
        "CRATER_LIBRARY_ROOT": str(tmp_library),
    }

    def _invoke(*args: str, stdin: str | None = None) -> Result:
        return runner.invoke(main, list(args), env=env, input=stdin)

    return _invoke


def _file_title(path: Path) -> str:
    audio = mutagen.flac.FLAC(path)
    assert audio.tags is not None
    return audio.tags["title"][0]  # type: ignore[index,no-any-return]


# ---------------------------------------------------------------------------
# revert
# ---------------------------------------------------------------------------


class TestCliRevert:
    def test_reverts_a_batch(
        self,
        cli: Callable[..., Result],
        flac_with_tags: Path,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(title="MB Title")

        result = cli("tags", "revert", str(applied.batch_id))

        assert result.exit_code == 0
        assert "reverted 1 field change(s)" in result.output
        assert _file_title(flac_with_tags) == "Test Track"

    def test_drift_exits_2(
        self,
        cli: Callable[..., Result],
        flac_with_tags: Path,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        applied = apply_change(title="MB Title")
        audio = mutagen.flac.FLAC(flac_with_tags)
        audio.tags["title"] = ["Changed Externally"]  # type: ignore[index]
        audio.save()

        result = cli("tags", "revert", str(applied.batch_id))

        assert result.exit_code == 2
        assert "drift" in result.output
        assert _file_title(flac_with_tags) == "Changed Externally"

    def test_unknown_batch_exits_1(self, cli: Callable[..., Result]) -> None:
        result = cli("tags", "revert", "999")

        assert result.exit_code == 1
        assert "unknown batch: 999" in result.output


# ---------------------------------------------------------------------------
# history
# ---------------------------------------------------------------------------


class TestCliHistory:
    def test_json_format(
        self,
        cli: Callable[..., Result],
        track_id: int,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        apply_change(title="MB Title", artist="MB Artist")

        result = cli("tags", "history", str(track_id), "--format", "json")

        assert result.exit_code == 0
        payload = json.loads(result.stdout)  # stdout only: stderr carries notices
        assert {e["field"] for e in payload} == {"title", "artist"}

    def test_field_filter_by_path(
        self,
        cli: Callable[..., Result],
        flac_with_tags: Path,
        apply_change: Callable[..., ApplyResult],
    ) -> None:
        apply_change(title="MB Title", artist="MB Artist")

        result = cli("tags", "history", str(flac_with_tags), "--field", "title")

        assert result.exit_code == 0
        assert "Test Track → MB Title" in result.output
        assert "MB Artist" not in result.output


# ---------------------------------------------------------------------------
# forget
# ---------------------------------------------------------------------------


class TestCliForget:
    def test_yes_deletes_without_prompting(
        self, cli: Callable[..., Result], db: sqlite3.Connection, track_id: int
    ) -> None:
        result = cli("tags", "forget", str(track_id), "--yes")

        assert result.exit_code == 0
        assert f"forgot track {track_id}." in result.output
        assert TrackRepo(db).get_by_id(track_id) is None

    def test_declining_the_prompt_keeps_the_track(
        self, cli: Callable[..., Result], db: sqlite3.Connection, track_id: int
    ) -> None:
        result = cli("tags", "forget", str(track_id), stdin="n\n")

        assert result.exit_code == 1
        assert TrackRepo(db).get_by_id(track_id) is not None

    def test_unknown_track_exits_1(self, cli: Callable[..., Result]) -> None:
        result = cli("tags", "forget", "999", "--yes")

        assert result.exit_code == 1
        assert "unknown track: 999" in result.output


# ---------------------------------------------------------------------------
# prune
# ---------------------------------------------------------------------------


class TestCliPrune:
    def test_dry_run_deletes_nothing(
        self,
        cli: Callable[..., Result],
        db: sqlite3.Connection,
        flac_with_tags: Path,
        track_id: int,
    ) -> None:
        flac_with_tags.unlink()

        result = cli("tags", "prune", "--dry-run")

        assert result.exit_code == 0
        assert "1 track(s) would be forgotten" in result.output
        assert TrackRepo(db).get_by_id(track_id) is not None

    def test_yes_deletes_missing_tracks(
        self,
        cli: Callable[..., Result],
        db: sqlite3.Connection,
        flac_with_tags: Path,
        track_id: int,
    ) -> None:
        flac_with_tags.unlink()

        result = cli("tags", "prune", "--yes")

        assert result.exit_code == 0
        assert "forgot 1 track(s)." in result.output
        assert TrackRepo(db).get_by_id(track_id) is None

    def test_nothing_missing(self, cli: Callable[..., Result], track_id: int) -> None:
        result = cli("tags", "prune", "--yes")

        assert result.exit_code == 0
        assert "no tracks with missing files." in result.output


# ---------------------------------------------------------------------------
# diff — config warnings
# ---------------------------------------------------------------------------


@pytest.fixture()
def no_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("crater.cli.RealMbClient", lambda **kw: object())
    monkeypatch.setattr("crater.cli.generate_diff", lambda *a, **kw: [])


class TestCliDiffSources:
    @pytest.mark.usefixtures("no_lookup")
    def test_unknown_source_and_field_are_warned_about(
        self, cli: Callable[..., Result], tmp_path: Path, flac_with_tags: Path
    ) -> None:
        config = tmp_path / "xdg" / "crater" / "config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text('[tags.sources]\ngenre = ["beatport"]\nmood = ["deezer"]\n')

        result = cli("tags", "diff", str(flac_with_tags))

        assert result.exit_code == 0
        assert "warning: unknown tag source 'beatport' (skipped)" in result.output
        assert "warning: unknown tag field 'mood' (skipped)" in result.output

    @pytest.mark.usefixtures("no_lookup")
    def test_the_new_fields_are_not_warned_about(
        self, cli: Callable[..., Result], tmp_path: Path, flac_with_tags: Path
    ) -> None:
        config = tmp_path / "xdg" / "crater" / "config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(
            "[tags.sources]\n"
            'remixer = ["musicbrainz"]\n'
            'catalog_number = ["musicbrainz"]\n'
            "album_artist = []\n"
            "disc_no = []\n"
            'mood = ["deezer"]\n'
        )

        result = cli("tags", "diff", str(flac_with_tags))

        assert result.exit_code == 0
        for name in ("remixer", "catalog_number", "album_artist", "disc_no"):
            assert f"unknown tag field '{name}'" not in result.output
        assert "warning: unknown tag field 'mood' (skipped)" in result.output

    @pytest.mark.parametrize("key", ["keep_sites", "stamps"])
    def test_the_cleanup_lists_are_read_from_the_config(
        self, cli: Callable[..., Result], tmp_path: Path, flac_with_tags: Path, key: str
    ) -> None:
        config = tmp_path / "xdg" / "crater" / "config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(f'[tags.cleanup]\n{key} = "QXR CREW"\n')

        result = cli("tags", "diff", str(flac_with_tags))

        assert isinstance(result.exception, ConfigError)
        assert f"tags.cleanup.{key} must be a list of strings" in str(result.exception)

    def test_the_cleanup_lists_reach_the_lookup(
        self,
        cli: Callable[..., Result],
        tmp_path: Path,
        flac_with_tags: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        config = tmp_path / "xdg" / "crater" / "config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(
            "[tags.cleanup]\n"
            'keep_sites = ["example.org"]\n'
            'stamps = ["QXR CREW", "Zentrovia Promo"]\n'
        )
        seen: list[LookupConfig] = []

        def _capture(*args: object, lookup_cfg: LookupConfig, **kw: object) -> list:
            seen.append(lookup_cfg)
            return []

        monkeypatch.setattr("crater.cli.RealMbClient", lambda **kw: object())
        monkeypatch.setattr("crater.cli.generate_diff", _capture)

        result = cli("tags", "diff", str(flac_with_tags))

        assert result.exit_code == 0
        [lookup_cfg] = seen
        assert lookup_cfg.keep_sites == ("example.org",)
        assert lookup_cfg.stamps == ("QXR CREW", "Zentrovia Promo")

    @pytest.mark.parametrize(
        "config_text,names",
        [
            (
                "",
                (
                    "coverartarchive-release",
                    "coverartarchive-digital",
                    "deezer",
                    "itunes",
                    "coverartarchive",
                ),
            ),
            (
                '[tags.sources]\nalbum_art = ["coverartarchive", '
                '"coverartarchive-digital", "coverartarchive-release"]\n',
                (
                    "coverartarchive",
                    "coverartarchive-digital",
                    "coverartarchive-release",
                ),
            ),
        ],
    )
    def test_the_art_order_reaches_the_stager(
        self,
        cli: Callable[..., Result],
        tmp_path: Path,
        flac_with_tags: Path,
        monkeypatch: pytest.MonkeyPatch,
        config_text: str,
        names: tuple[str, ...],
    ) -> None:
        config = tmp_path / "xdg" / "crater" / "config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(config_text)
        seen: list[ArtStager] = []

        def _capture(*args: object, art_stager: ArtStager, **kw: object) -> list:
            seen.append(art_stager)
            return []

        monkeypatch.setattr("crater.cli.RealMbClient", lambda **kw: object())
        monkeypatch.setattr("crater.cli.generate_diff", _capture)

        result = cli("tags", "diff", str(flac_with_tags))

        assert result.exit_code == 0
        [stager] = seen
        assert tuple(s.name for s in stager.sources) == names

    @pytest.mark.usefixtures("no_lookup")
    def test_the_caa_steps_are_not_warned_about_but_an_unknown_name_is(
        self, cli: Callable[..., Result], tmp_path: Path, flac_with_tags: Path
    ) -> None:
        config = tmp_path / "xdg" / "crater" / "config.toml"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(
            '[tags.sources]\nalbum_art = ["coverartarchive-release", '
            '"coverartarchive-digital", "pinterest"]\n'
        )

        result = cli("tags", "diff", str(flac_with_tags))

        assert result.exit_code == 0
        assert "coverartarchive-release" not in result.output
        assert "coverartarchive-digital" not in result.output
        assert "warning: unknown tag source 'pinterest' (skipped)" in result.output

    def test_the_source_option_no_longer_exists(
        self, cli: Callable[..., Result]
    ) -> None:
        result = cli("tags", "diff", "--source", "acquired")

        assert result.exit_code == 2
        assert "No such option: --source" in result.output

    def test_the_track_option_no_longer_exists(
        self, cli: Callable[..., Result]
    ) -> None:
        result = cli("tags", "diff", "--track", "1")

        assert result.exit_code == 2
        assert "No such option: --track" in result.output
        assert "--track" not in cli("tags", "diff", "--help").output


# ---------------------------------------------------------------------------
# comments
# ---------------------------------------------------------------------------


class TestCliComments:
    def test_prints_the_most_common_values_of_the_named_paths(
        self, cli: Callable[..., Result], tmp_library: Path, tmp_path: Path
    ) -> None:
        # An existing config keeps the first-run scaffold notice off stderr.
        config = tmp_path / "xdg" / "crater" / "config.toml"
        config.parent.mkdir(parents=True)
        config.write_text("")
        music = tmp_library / "music"
        (music / "sub").mkdir(parents=True)
        _flac(
            music / "a.flac",
            comment=["QXR CREW", "Visit https://artist.bandcamp.com"],
        )
        _mp3(music / "sub" / "b.mp3", [("", "QXR CREW")])
        _flac(music / "c.flac", description=["Zentrovia Promo"])
        (music / "notes.txt").write_text("QXR CREW")
        gone = tmp_library / "gone.flac"

        result = cli("tags", "comments", str(music), str(gone), "--limit", "2")

        assert result.exit_code == 0
        assert result.stdout.splitlines() == [
            "files  verdict     value",
            '2      keep        "QXR CREW"',
            '1      keep: shop  "Visit https://artist.bandcamp.com"',
        ]
        assert result.stderr.splitlines() == [f"skipped {gone} — file not found"]
        assert not (tmp_library / "crater.db").exists()

    def test_without_paths_tracked_files_are_judged_with_the_config_stamps(
        self, cli: Callable[..., Result], db: sqlite3.Connection, tmp_path: Path
    ) -> None:
        config = tmp_path / "xdg" / "crater" / "config.toml"
        config.parent.mkdir(parents=True)
        config.write_text('[tags.cleanup]\nstamps = ["Zentrovía Promo"]\n')
        one = _flac(tmp_path / "a.flac", comment=["Zentrovía Promo"])
        two = _flac(tmp_path / "b.flac", comment=["Zentrovía Promo", "Mixed live"])
        generate_diff(db, [one, two])

        result = cli("tags", "comments", "--limit", "1")

        assert result.exit_code == 0
        assert result.stdout.splitlines() == [
            "files  verdict             value",
            '2      remove: stamp list  "Zentrovía Promo"',
        ]

    def test_without_paths_or_a_db_nothing_is_tracked_and_no_db_is_made(
        self, cli: Callable[..., Result], tmp_library: Path
    ) -> None:
        result = cli("tags", "comments")

        assert result.exit_code == 0
        assert result.stdout == "no tracked files.\n"
        assert not (tmp_library / "crater.db").exists()

    def test_a_limit_below_1_is_a_usage_error(
        self, cli: Callable[..., Result], tmp_library: Path
    ) -> None:
        result = cli("tags", "comments", str(tmp_library), "--limit", "0")

        assert result.exit_code == 2


# ---------------------------------------------------------------------------
# releases / pin / unpin
# ---------------------------------------------------------------------------


def _bare_client() -> StubClient:
    """The Track titled "Bare" is a Recording no Release carries."""
    return pins._client(
        search_matches=[_search_match(title="Bare", recording_id="rec-bare")],
        recordings={"rec-bare": {**_entry("rec-bare"), "title": "Bare"}},
    )


class TestCliPins:
    def test_releases_lists_the_candidates(
        self,
        cli: Callable[..., Result],
        db: sqlite3.Connection,
        flac_with_tags: Path,
        track_id: int,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("crater.cli.RealMbClient", lambda **kw: pins._client())

        result = cli("tags", "releases", str(flac_with_tags))

        assert result.exit_code == 0
        assert result.stdout.splitlines() == [
            "#  date        format          label           catalog  type"
            "                 status     country  title                  release"
            "                               marks",
            "1  2001-01-01  CD              —               —        Single"
            "               Promotion  GB       Promo Cut              "
            f"{pins.PROMO_ID}  not official",
            "2  2002-03-04  CD              Nimbus Records  NIM-001  Single"
            "               Official   GB       Bright Single          "
            f"{pins.SINGLE_ID}  earliest",
            "3  2002-03-04  CD              Halyard         HAL-9    Single"
            "               Official   GB       Bright Single Repress  "
            f"{pins.REPRESS_ID}",
            "4  2002        CD              —               —        Album"
            "                Official   GB       Vague Album            "
            f"{pins.ALBUM_ID}",
            '5  —           12" Vinyl + CD  —               —        Album +'
            " Compilation  Official   GB       Night Compilation      "
            f"{pins.UNDATED_ID}",
        ]

        # A Recording on no Release.
        bare = _write_silent_flac(
            tmp_path / "bare.flac", {"artist": "Test Artist", "title": "Bare"}
        )
        generate_diff(db, [bare])
        monkeypatch.setattr("crater.cli.RealMbClient", lambda **kw: _bare_client())
        result = cli("tags", "releases", str(bare))

        assert result.exit_code == 0
        assert result.stdout == (
            f"no release carries the recording of track {track_id + 1}.\n"
        )

        # A Track whose search is not cached yet, so MusicBrainz is asked.
        other = _write_silent_flac(
            tmp_path / "other.flac", {"artist": "Test Artist", "title": "Other"}
        )
        generate_diff(db, [other])
        down = MBLookupError("mb down")
        monkeypatch.setattr(
            "crater.cli.RealMbClient", lambda **kw: pins._client(search_error=down)
        )
        result = cli("tags", "releases", str(other))

        assert result.exit_code == 3
        assert "error: mb down" in result.stderr

        # Several Tracks: only the Releases that carry every one.
        second = pins._other_track(db, tmp_path, "rec-c", "Second")
        monkeypatch.setattr("crater.cli.RealMbClient", lambda **kw: pins._client())
        shared = cli("tags", "releases", str(track_id), str(second))

        assert shared.exit_code == 0
        assert shared.stdout.splitlines() == [
            "#  date        format  label           catalog  type    status     country"
            "  title                  release                               marks",
            "1  2001-01-01  CD      —               —        Single  Promotion  GB     "
            f"  Promo Cut              {pins.PROMO_ID}  not official",
            "2  2002-03-04  CD      Nimbus Records  NIM-001  Single  Official   GB     "
            f"  Bright Single          {pins.SINGLE_ID}  earliest",
            "3  2002-03-04  CD      Halyard         HAL-9    Single  Official   GB     "
            f"  Bright Single Repress  {pins.REPRESS_ID}",
        ]

    def test_pin_prints_the_resolved_release(
        self,
        cli: Callable[..., Result],
        db: sqlite3.Connection,
        flac_with_tags: Path,
        track_id: int,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("crater.cli.RealMbClient", lambda **kw: pins._client())

        refused = cli("tags", "pin", "9", str(track_id))
        result = cli("tags", "pin", "3", str(track_id))

        assert refused.exit_code == 1
        assert "error: no release 9 in the list" in refused.stderr
        assert result.exit_code == 0
        assert result.stdout.splitlines() == [
            "#  date        format  label    catalog  type    status    country"
            "  title                  release                               marks",
            "3  2002-03-04  CD      Halyard  HAL-9    Single  Official  GB     "
            f"  Bright Single Repress  {pins.REPRESS_ID}  pinned",
            f"pinned track {track_id}.",
        ]

        # A Recording on no Release.
        bare = _write_silent_flac(
            tmp_path / "bare.flac", {"artist": "Test Artist", "title": "Bare"}
        )
        generate_diff(db, [bare])
        monkeypatch.setattr("crater.cli.RealMbClient", lambda **kw: _bare_client())
        empty = cli("tags", "pin", "1", str(bare))

        assert empty.exit_code == 1
        assert empty.stderr == (
            f"error: no release carries the recording of track {track_id + 1}\n"
        )

        # A Track whose search is not cached yet, so MusicBrainz is asked.
        other = _write_silent_flac(
            tmp_path / "other.flac", {"artist": "Test Artist", "title": "Other"}
        )
        generate_diff(db, [other])
        down = MBLookupError("mb down")
        monkeypatch.setattr(
            "crater.cli.RealMbClient", lambda **kw: pins._client(search_error=down)
        )
        failed = cli("tags", "pin", "1", str(other))

        assert failed.exit_code == 3
        assert failed.stderr == "error: mb down\n"

        # A group pin.
        second = pins._other_track(db, tmp_path, "rec-c", "Second")
        monkeypatch.setattr("crater.cli.RealMbClient", lambda **kw: pins._client())
        group = cli("tags", "pin", "2", str(track_id), str(second))

        assert group.exit_code == 0
        assert group.stdout.splitlines() == [
            "#  date        format  label           catalog  type    status    country"
            "  title          release                               marks",
            "2  2002-03-04  CD      Nimbus Records  NIM-001  Single  Official  GB     "
            f"  Bright Single  {pins.SINGLE_ID}  earliest, pinned",
            f"pinned tracks {track_id}, {second} as a group.",
        ]

        flac_with_tags.unlink()
        skipped = cli("tags", "pin", "2", str(track_id))

        assert skipped.exit_code == 0
        assert skipped.stderr == f"skipped {flac_with_tags} — file not found\n"

        # A missing file among several: the rest are pinned, still as a group.
        rest = cli("tags", "pin", "3", str(track_id), str(second))

        assert rest.exit_code == 0
        assert rest.stderr == f"skipped {flac_with_tags} — file not found\n"
        assert rest.stdout.splitlines()[-1] == f"pinned track {second} as a group."

    def test_a_group_pin_refused_for_one_track_pins_none(
        self,
        cli: Callable[..., Result],
        db: sqlite3.Connection,
        track_id: int,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("crater.cli.RealMbClient", lambda **kw: pins._client())
        second = pins._other_track(db, tmp_path, "rec-c", "Second")
        third = pins._other_track(db, tmp_path, "rec-d", "Third")

        refused = cli(
            "tags", "pin", pins.ALBUM_ID, str(track_id), str(second), str(third)
        )

        assert refused.exit_code == 1
        assert refused.stderr.endswith(
            f"error: release {pins.ALBUM_ID} does not carry the recording"
            f" of track {second}\n"
        )
        assert db.execute("SELECT count(*) FROM pin").fetchone()[0] == 0

    def test_unpin_clears_each_named_track(
        self,
        cli: Callable[..., Result],
        db: sqlite3.Connection,
        flac_with_tags: Path,
        track_id: int,
        tmp_path: Path,
    ) -> None:
        other = _write_silent_flac(tmp_path / "other.flac", {"title": "Other"})
        generate_diff(db, [other])
        other_id = track_id + 1
        pin_release(db, [track_id], "3", client=pins._client(), lookup_cfg=pins.CFG)

        unknown = cli("tags", "unpin", str(track_id), "999")
        result = cli("tags", "unpin", str(flac_with_tags), str(other_id))

        assert unknown.exit_code == 1
        assert "error: unknown track: 999" in unknown.stderr
        assert result.exit_code == 0
        assert result.stdout.splitlines() == [
            f"unpinned track {track_id}.",
            f"track {other_id} had no pin.",
        ]
