"""Tests for crater.config — the AcoustID key is optional, sources are opt-in."""

from __future__ import annotations

from pathlib import Path

import pytest

from crater import config as cfg_mod
from crater.tags.enrich import (
    KNOWN_SOURCES,
    unknown_field_names,
    unknown_source_names,
)
from crater.tags.errors import ConfigError


@pytest.fixture()
def xdg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An isolated XDG_CONFIG_HOME so no real config file is read or scaffolded."""
    root = tmp_path / "xdg"
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root))
    monkeypatch.delenv("ACOUSTID_KEY", raising=False)
    return root


def _write_config(xdg: Path, body: str) -> None:
    path = xdg / "crater" / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body)


class TestAcoustidKey:
    def test_absent_key_is_none(self, xdg: Path) -> None:
        assert cfg_mod.tags_acoustid_key(cfg_mod.load()) is None

    def test_config_file_key_is_returned(self, xdg: Path) -> None:
        _write_config(xdg, '[tags]\nacoustid_key = "from-file"\n')
        assert cfg_mod.tags_acoustid_key(cfg_mod.load()) == "from-file"

    def test_env_overrides_config_file(
        self, xdg: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        _write_config(xdg, '[tags]\nacoustid_key = "from-file"\n')
        monkeypatch.setenv("ACOUSTID_KEY", "from-env")
        assert cfg_mod.tags_acoustid_key(cfg_mod.load()) == "from-env"


class TestRemovedReleasePreference:
    def test_the_scaffolded_config_has_no_release_preference(self, xdg: Path) -> None:
        cfg_mod.load()
        template = (xdg / "crater" / "config.toml").read_text()
        assert "prefer" not in template
        assert "acquired" not in template

    def test_a_leftover_prefer_is_ignored(self, xdg: Path) -> None:
        _write_config(
            xdg, '[tags]\nprefer = "acquired"\nacoustid_skip_threshold = 0.8\n'
        )
        cfg = cfg_mod.load()
        assert cfg_mod.tags_acoustid_skip(cfg) == 0.8
        assert cfg_mod.tags_sources(cfg) == {}


class TestTagsSources:
    def test_absent_table_is_empty(self, xdg: Path) -> None:
        assert cfg_mod.tags_sources(cfg_mod.load()) == {}

    def test_lists_become_tuples(self, xdg: Path) -> None:
        _write_config(
            xdg, '[tags.sources]\ngenre = ["itunes", "musicbrainz"]\nbpm = []\n'
        )
        assert cfg_mod.tags_sources(cfg_mod.load()) == {
            "genre": ("itunes", "musicbrainz"),
            "bpm": (),
        }

    def test_string_instead_of_list_is_an_error(self, xdg: Path) -> None:
        _write_config(xdg, '[tags.sources]\ngenre = "itunes"\n')
        with pytest.raises(ConfigError):
            cfg_mod.tags_sources(cfg_mod.load())

    def test_non_table_is_an_error(self, xdg: Path) -> None:
        _write_config(xdg, '[tags]\nsources = "deezer"\n')
        with pytest.raises(ConfigError):
            cfg_mod.tags_sources(cfg_mod.load())


class TestArtSources:
    def test_default_order_puts_the_chosen_release_first(self, xdg: Path) -> None:
        assert cfg_mod.tags_art_sources(cfg_mod.load()) == (
            "coverartarchive-release",
            "coverartarchive-digital",
            "deezer",
            "itunes",
            "coverartarchive",
        )

    def test_override_replaces_the_order(self, xdg: Path) -> None:
        _write_config(xdg, '[tags.sources]\nalbum_art = ["deezer", "itunes"]\n')
        assert cfg_mod.tags_art_sources(cfg_mod.load()) == ("deezer", "itunes")


class TestUnknownSourceNames:
    def test_unknown_name_is_flagged(self) -> None:
        field_sources = {"genre": ("beatport", "deezer"), "bpm": ("beatport",)}
        assert unknown_source_names(field_sources, KNOWN_SOURCES) == ["beatport"]

    def test_known_names_pass(self) -> None:
        field_sources = {"genre": ("deezer", "itunes", "musicbrainz")}
        assert unknown_source_names(field_sources, KNOWN_SOURCES) == []

    def test_the_art_field_and_its_sources_are_known(self) -> None:
        field_sources = {"album_art": cfg_mod.DEFAULT_ART_SOURCES}
        assert unknown_field_names(field_sources) == []
        assert unknown_source_names(field_sources, KNOWN_SOURCES) == []


class TestReleaseFieldSources:
    def test_the_four_fields_take_a_source_order(self, xdg: Path) -> None:
        _write_config(
            xdg,
            "[tags.sources]\n"
            'remixer = ["musicbrainz"]\n'
            'catalog_number = ["musicbrainz"]\n'
            "album_artist = []\n"
            "disc_no = []\n"
            'mood = ["deezer"]\n',
        )
        field_sources = cfg_mod.tags_sources(cfg_mod.load())

        assert field_sources["remixer"] == ("musicbrainz",)
        assert field_sources["catalog_number"] == ("musicbrainz",)
        assert field_sources["album_artist"] == ()
        assert field_sources["disc_no"] == ()
        assert unknown_field_names(field_sources) == ["mood"]


class TestCleanup:
    def test_absent_table_gives_the_shipped_sites_and_no_stamps(
        self, xdg: Path
    ) -> None:
        cfg = cfg_mod.load()
        assert cfg_mod.tags_cleanup_keep_sites(cfg) == (
            "bandcamp.com",
            "beatport.com",
            "junodownload.com",
            "traxsource.com",
        )
        assert cfg_mod.tags_cleanup_stamps(cfg) == ()

    def test_configured_lists_replace_the_defaults(self, xdg: Path) -> None:
        _write_config(
            xdg,
            '[tags.cleanup]\nkeep_sites = ["example.net"]\n'
            'stamps = ["QXR CREW", "Zentrovia Promo"]\n',
        )
        cfg = cfg_mod.load()
        assert cfg_mod.tags_cleanup_keep_sites(cfg) == ("example.net",)
        assert cfg_mod.tags_cleanup_stamps(cfg) == ("QXR CREW", "Zentrovia Promo")

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("keep_sites", '"example.net"'),
            ("keep_sites", "[1]"),
            ("stamps", '"QXR CREW"'),
            ("stamps", "[true]"),
        ],
        ids=["keep_sites-string", "keep_sites-int", "stamps-string", "stamps-bool"],
    )
    def test_a_wrong_type_is_an_error(self, xdg: Path, key: str, value: str) -> None:
        _write_config(xdg, f"[tags.cleanup]\n{key} = {value}\n")
        getter = {
            "keep_sites": cfg_mod.tags_cleanup_keep_sites,
            "stamps": cfg_mod.tags_cleanup_stamps,
        }[key]
        with pytest.raises(
            ConfigError, match=rf"tags\.cleanup\.{key} must be a list of strings"
        ):
            getter(cfg_mod.load())

    def test_a_non_table_is_an_error(self, xdg: Path) -> None:
        _write_config(xdg, '[tags]\ncleanup = "off"\n')
        with pytest.raises(ConfigError, match=r"tags\.cleanup must be a table"):
            cfg_mod.tags_cleanup_stamps(cfg_mod.load())

    def test_the_scaffolded_config_shows_the_table_and_loads_to_the_defaults(
        self, xdg: Path
    ) -> None:
        cfg_mod.load()
        template = (xdg / "crater" / "config.toml").read_text()
        assert "# [tags.cleanup]" in template
        assert (
            '# keep_sites = ["bandcamp.com", "beatport.com", "junodownload.com", '
            '"traxsource.com"]' in template
        )
        assert "# stamps = []" in template
        cfg = cfg_mod.load()
        assert cfg_mod.tags_cleanup_keep_sites(cfg) == (
            "bandcamp.com",
            "beatport.com",
            "junodownload.com",
            "traxsource.com",
        )
        assert cfg_mod.tags_cleanup_stamps(cfg) == ()


class TestAlbumPrefix:
    def test_the_default_is_the_catalog_number_then_the_album(self, xdg: Path) -> None:
        assert cfg_mod.tags_album_prefix(cfg_mod.load()) == "{catno} {album}"

    def test_the_switch_turns_the_prefix_off(self, xdg: Path) -> None:
        _write_config(xdg, "[tags]\nalbum_prefix = false\n")
        assert cfg_mod.tags_album_prefix(cfg_mod.load()) is None

    def test_a_custom_format_is_returned(self, xdg: Path) -> None:
        _write_config(xdg, '[tags]\nalbum_prefix_format = "[{catno}] {album}"\n')
        assert cfg_mod.tags_album_prefix(cfg_mod.load()) == "[{catno}] {album}"

    @pytest.mark.parametrize(
        "value",
        [
            '"{album}"',
            '"{catno}"',
            '"{catno} {catno} {album}"',
            '"{catno} {album} {album}"',
            '"{catno} {album} {year}"',
            '"{catno!z} {album}"',
            '"{catno} {album"',
            '"{catno} {album} {0}"',
            '"{catno} {album}}"',
            "3",
        ],
        ids=[
            "no-catno",
            "no-album",
            "two-catno",
            "two-album",
            "unknown-name",
            "bad-conversion",
            "unclosed",
            "positional",
            "stray-brace",
            "not-a-string",
        ],
    )
    def test_a_bad_format_is_an_error(self, xdg: Path, value: str) -> None:
        _write_config(xdg, f"[tags]\nalbum_prefix_format = {value}\n")
        with pytest.raises(ConfigError, match=r"tags\.album_prefix_format"):
            cfg_mod.tags_album_prefix(cfg_mod.load())

    def test_a_non_bool_switch_is_an_error(self, xdg: Path) -> None:
        _write_config(xdg, '[tags]\nalbum_prefix = "no"\n')
        with pytest.raises(ConfigError, match=r"tags\.album_prefix must be"):
            cfg_mod.tags_album_prefix(cfg_mod.load())

    def test_the_scaffolded_config_shows_both_keys_and_loads_to_the_default(
        self, xdg: Path
    ) -> None:
        cfg_mod.load()
        template = (xdg / "crater" / "config.toml").read_text()
        assert "# album_prefix = true" in template
        assert '# album_prefix_format = "{catno} {album}"' in template
        assert cfg_mod.tags_album_prefix(cfg_mod.load()) == "{catno} {album}"
