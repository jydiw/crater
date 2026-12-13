"""Tests for crater.tags.match — normalization and text-search acceptance."""

from __future__ import annotations

import pytest

from crater.tags.match import (
    artist_overlaps,
    artists_match,
    drop_featuring_from_artist,
    drop_featuring_from_title,
    duration_close,
    house_style_title,
    is_reissue,
    normalize,
    strip_mix_suffix,
    text_match_ok,
    titles_match,
    titles_match_without_featuring,
)


class TestNormalize:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("Aphex Twin", "aphex twin"),
            ("APHEX TWIN", "aphex twin"),
            ("Don't Stop", "dont stop"),
            ("Windowlicker (Remix)", "windowlicker remix"),
            ("Four  Tet", "four tet"),
            ("  Spaced \t Out\n", "spaced out"),
            ("", ""),
        ],
    )
    def test_normalize(self, raw: str, expected: str) -> None:
        assert normalize(raw) == expected


class TestDurationClose:
    @pytest.mark.parametrize(
        "a,b,expected",
        [
            (200.0, 200.0, True),
            (200.0, 201.5, True),
            (200.0, 203.0, True),
            (203.0, 200.0, True),
            (200.0, 210.0, False),
            (None, 200.0, None),
            (200.0, None, None),
            (None, None, None),
        ],
    )
    def test_duration_close(
        self, a: float | None, b: float | None, expected: bool | None
    ) -> None:
        assert duration_close(a, b) is expected

    def test_tolerance_is_configurable(self) -> None:
        assert duration_close(200.0, 208.0, tolerance_s=10.0) is True


class TestTextMatchOk:
    @pytest.mark.parametrize(
        "score,artist_eq,title_eq,artists_ok,titles_ok,dur,expected",
        [
            # duration corroborates: the artist must match, then a good score
            # or a matching title decides
            (0.95, True, True, True, True, True, True),
            (0.90, False, False, True, False, True, True),
            (0.89, True, True, False, False, True, False),
            (0.89, False, False, True, False, True, False),
            (0.28, False, False, True, True, True, True),
            (0.28, False, False, False, False, True, False),
            # a score never stands in for a differing artist
            (1.0, False, False, False, True, True, False),
            (1.0, False, False, False, False, True, False),
            # duration unknown: needs a near-perfect score and exact strings
            (0.95, True, True, False, False, None, True),
            (0.94, True, True, True, True, None, False),
            (0.95, False, True, True, True, None, False),
            (0.95, True, False, True, True, None, False),
            # duration disagrees: nothing else matters
            (1.0, True, True, True, True, False, False),
        ],
    )
    def test_text_match_ok(
        self,
        score: float,
        artist_eq: bool,
        title_eq: bool,
        artists_ok: bool,
        titles_ok: bool,
        dur: bool | None,
        expected: bool,
    ) -> None:
        assert (
            text_match_ok(score, artist_eq, title_eq, artists_ok, titles_ok, dur)
            is expected
        )


class TestStripMixSuffix:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("Come Alive (Extended Mix)", "Come Alive"),
            ("Cola (Original Mix)", "Cola"),
            ("Sun & Moon (Radio Edit)", "Sun & Moon"),
            ("Foo [Extended]", "Foo"),
            ("Foo (extended mix)", "Foo"),
            ("Foo (Radio Version)", "Foo"),
        ],
    )
    def test_descriptors_are_stripped(self, raw: str, expected: str) -> None:
        assert strip_mix_suffix(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "Aria (Argy Remix)",
            "Cola (Dario D'Attis Remix)",
            "X (Mousse T.'s Glitterbox Mix)",
            "X (Instrumental)",
            "Song (Live at Wembley)",
            "Plain Title",
            "Foo (Extended Mix) bar",
        ],
    )
    def test_everything_else_survives(self, raw: str) -> None:
        assert strip_mix_suffix(raw) == raw


class TestTitlesMatch:
    def test_a_remix_is_a_different_recording(self) -> None:
        assert titles_match("Aria", "Aria (Argy Remix)") is False

    @pytest.mark.parametrize(
        "a,b,expected",
        [
            ("Come Alive", "Come Alive (Extended Mix)", True),
            ("Come Alive (Extended Mix)", "Come Alive (Radio Edit)", True),
            ("Come Alive", "Sun & Moon", False),
            ("", "Come Alive", False),
            ("Come Alive", "", False),
            ("", "", False),
        ],
    )
    def test_titles_match(self, a: str, b: str, expected: bool) -> None:
        assert titles_match(a, b) is expected

    @pytest.mark.parametrize(
        "a,b",
        [
            ("Carol’s Song", "Carol Song"),
            ("Carol's Song", "Carol Song"),
            ("Song (Bob & Carol’s unplugged mix)", "Song (Bob & Carol unplugged mix)"),
            ("Song (Bob & Carol's unplugged mix)", "Song (Bob & Carol unplugged mix)"),
            ("Carol’s Song", "Carol's Song"),
            ("Lets Go", "Let's Go"),
        ],
    )
    def test_a_possessive_alone_does_not_split_titles(self, a: str, b: str) -> None:
        assert titles_match(a, b) is True
        assert titles_match(b, a) is True

    @pytest.mark.parametrize(
        "a,b",
        [("Carols Song", "Carol Song"), ("Carol’s Song", "Carl Song")],
    )
    def test_a_plural_or_another_name_still_differs(self, a: str, b: str) -> None:
        assert titles_match(a, b) is False
        assert titles_match(b, a) is False

    def test_normalize_keeps_the_possessive_s(self) -> None:
        assert normalize("Carol’s") == "carols"


class TestArtistOverlaps:
    @pytest.mark.parametrize(
        "a,b,expected",
        [
            ("Jerome Isma-Ae", "Jerome Isma-Ae, JES", True),
            ("Jerome Isma-Ae, JES", "Jerome Isma-Ae", True),
            ("Above & Beyond", "Above & Beyond", True),
            ("Above & Beyond", "Armin van Buuren", False),
            ("", "Armin van Buuren", False),
            ("Armin van Buuren", "", False),
        ],
    )
    def test_artist_overlaps(self, a: str, b: str, expected: bool) -> None:
        assert artist_overlaps(a, b) is expected


class TestDropFeaturingFromArtist:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            ("OceanLab feat. Justine Suissa", "OceanLab"),
            ("OceanLab feat Justine Suissa", "OceanLab"),
            ("OceanLab featuring Justine Suissa", "OceanLab"),
            ("OceanLab ft. Justine Suissa", "OceanLab"),
            ("OceanLab ft Justine Suissa", "OceanLab"),
            ("OceanLab FEAT. Justine Suissa", "OceanLab"),
            ("OceanLab Feature", "OceanLab Feature"),
            ("Defeat", "Defeat"),
            ("Soft Cell", "Soft Cell"),
            ("Lift Off", "Lift Off"),
            ("Above & Beyond presents OceanLab", "Above & Beyond presents OceanLab"),
        ],
    )
    def test_drop_featuring_from_artist(self, raw: str, expected: str) -> None:
        assert drop_featuring_from_artist(raw) == expected


class TestDropFeaturingFromTitle:
    @pytest.mark.parametrize(
        "raw,expected",
        [
            (
                "Sky Falls Down (feat. Justine Suissa) (Armin van Buuren Remix)",
                "Sky Falls Down (Armin van Buuren Remix)",
            ),
            (
                "Sky Falls Down (Armin van Buuren Remix) [feat. Justine Suissa]",
                "Sky Falls Down (Armin van Buuren Remix)",
            ),
            ("Sky Falls Down (Featuring Justine Suissa)", "Sky Falls Down"),
            ("Sky Falls Down [ft Justine Suissa]", "Sky Falls Down"),
            (
                "Sky Falls Down (Armin van Buuren Remix)",
                "Sky Falls Down (Armin van Buuren Remix)",
            ),
            ("Defeat (Feature Mix)", "Defeat (Feature Mix)"),
            # unbracketed: up to the next bracket or the end
            ("Sky Falls Down feat. Justine Suissa", "Sky Falls Down"),
            (
                "Sky Falls Down ft. Justine Suissa (Armin van Buuren Remix)",
                "Sky Falls Down (Armin van Buuren Remix)",
            ),
            (
                "Sky Falls Down (Armin Remix feat. X)",
                "Sky Falls Down (Armin Remix feat. X)",
            ),
        ],
    )
    def test_drop_featuring_from_title(self, raw: str, expected: str) -> None:
        assert drop_featuring_from_title(raw) == expected


class TestArtistsMatch:
    @pytest.mark.parametrize(
        "a,b,expected",
        [
            ("OceanLab", "Above & Beyond presents OceanLab", True),
            ("OceanLab feat. Justine Suissa", "Above & Beyond presents OceanLab", True),
            ("Armin van Buuren", "OceanLab", False),
            ("Air", "Fairmont", False),
            ("M", "Eminem", False),
            ("Fairmont", "Air", False),
            ("Air", "Air", True),
            ("oceanlab", "OCEANLAB", True),
            ("Above & Beyond", "Above & Beyond presents OceanLab", True),
            ("Above OceanLab", "Above & Beyond presents OceanLab", False),
            ("Air feat. Someone", "Fairmont", False),
            ("Air feat. Someone", "Air", True),
            ("", "OceanLab", False),
            # joining words between acts separate them, like punctuation
            (
                "Halden Row, Brannick, Ostrava",
                "Halden Row vs. Brannick & Ostrava",
                True,
            ),
            ("Halden Row pres. Brannick", "Halden Row presents Brannick", True),
            ("Halden Row and Brannick", "Halden Row & Brannick", True),
            ("Halden Row versus Brannick", "Halden Row, Brannick", True),
            ("Halden Row x Brannick", "Halden Row & Brannick", True),
            ("Halden Row with Brannick", "Halden Row, Brannick", True),
            ("Halden Row meets Brannick", "Halden Row & Brannick", True),
            # at the start or end of a credit, or beside a separator, the word
            # is part of a name
            ("Halden X", "Halden Brannick", False),
            ("And Halden", "Halden Row", False),
            ("Halden X & Brannick", "Halden X", True),
            ("Sure", "Pressure", False),
            ("vs.", "Halden Row vs. Brannick", False),
            # acts are compared whole, in any order
            ("Brannick & Halden Row", "Halden Row & Brannick", True),
            ("Halden Row & Ostrava", "Halden Row, Brannick & Ostrava", True),
            ("Halden Row / Brannick", "Brannick + Halden Row", True),
            ("Halden Row", "Halden Row, Brannick & Ostrava", True),
            ("DJ Halden", "DJ", False),
            ("Halden", "Halden Row", False),
            ("Halden Row & Zell", "Halden Row & Brannick", False),
            # a leading "DJ" or "The" on an act is optional
            ("DJ Halden", "Halden", True),
            ("The Halden Row", "Halden Row", True),
            ("DJ Halden featuring Brannick", "Halden feat. Brannick", True),
            ("Halden Row & DJ Brannick", "Brannick & Halden Row", True),
            ("DJ Halden", "DJ Brannick", False),
            ("Halden DJ", "Halden", False),
            ("The", "The Halden Row", False),
        ],
    )
    def test_artists_match(self, a: str, b: str, expected: bool) -> None:
        assert artists_match(a, b) is expected


class TestTitlesMatchWithoutFeaturing:
    @pytest.mark.parametrize(
        "a,b,expected",
        [
            (
                "Sky Falls Down (feat. Justine Suissa) (Armin van Buuren Remix)",
                "Sky Falls Down (Armin van Buuren remix)",
                True,
            ),
            (
                "Sky Falls Down (feat. Justine Suissa) (Armin van Buuren Remix)",
                "Sky Falls Down (Armin van Buuren extended mix)",
                False,
            ),
            (
                "Song (Bob & Carol’s unplugged mix) [feat. Dee]",
                "Song (Bob & Carol unplugged mix)",
                True,
            ),
        ],
    )
    def test_titles_match_without_featuring(
        self, a: str, b: str, expected: bool
    ) -> None:
        assert titles_match_without_featuring(a, b) is expected


class TestHouseStyleTitle:
    @pytest.mark.parametrize(
        "source,current,expected",
        [
            (
                "Sky Falls Down (Armin van Buuren remix)",
                None,
                "Sky Falls Down (Armin van Buuren Remix)",
            ),
            ("Sun & Moon (radio edit)", None, "Sun & Moon (Radio Edit)"),
            ("Come Alive (extended mix)", None, "Come Alive (Extended Mix)"),
            ("Come Alive [extended mix]", None, "Come Alive [Extended Mix]"),
            ("Foo [radio edit]", None, "Foo [Radio Edit]"),
            ("X (dub)", None, "X (Dub)"),
            ("X (vocal version)", None, "X (Vocal Version)"),
            ("X (instrumental)", None, "X (Instrumental)"),
            ("X (Argy rework)", None, "X (Argy Rework)"),
            ("X (Argy bootleg)", None, "X (Argy Bootleg)"),
            ("X (original mix)", None, "X (Original Mix)"),
            ("X (club mix)", None, "X (Club Mix)"),
            ("X (REMIX)", None, "X (REMIX)"),
            ("X (rEMIX)", None, "X (REMIX)"),
            ("club life", None, "club life"),
            ("radio edit (Argy remix)", None, "radio edit (Argy Remix)"),
            ("Song (feat. someone)", None, "Song (feat. someone)"),
            ("Song [feat. someone]", None, "Song [feat. someone]"),
            ("Song (the remixes)", None, "Song (the remixes)"),
            ("Song (mixed by someone)", None, "Song (mixed by someone)"),
            ("Song (dubstep edit)", None, "Song (dubstep Edit)"),
            ("Song (feat. van dyke) (dub)", None, "Song (feat. van dyke) (Dub)"),
            ("Cola", "Cola (Original Mix)", "Cola (Original Mix)"),
            ("Cola", "cola (original mix)", "Cola (Original Mix)"),
            ("Cola", "Cola [ORIGINAL MIX]  ", "Cola (Original Mix)"),
            ("Cola (feat. X)", "Cola (Original Mix)", "Cola (feat. X) (Original Mix)"),
            ("Cola", "Cola", "Cola"),
            ("Cola", None, "Cola"),
            ("Cola", "Cola (Extended Mix)", "Cola"),
            ("Cola", "Cola (Original Mix) bar", "Cola"),
            ("Cola (extended mix)", "Cola (Original Mix)", "Cola (Extended Mix)"),
            ("Cola (Argy remix)", "Cola (Original Mix)", "Cola (Argy Remix)"),
            ("Cola (re-edit)", None, "Cola (Re-Edit)"),
            ("Cola (someone re-edit)", None, "Cola (someone Re-Edit)"),
            ("Cola (Re-edit)", None, "Cola (Re-Edit)"),
            ("Cola (Re-Edit)", None, "Cola (Re-Edit)"),
            ("Cola [re-edit]", None, "Cola [Re-Edit]"),
            ("Cola (radio-edit)", None, "Cola (Radio-Edit)"),
            ("Cola (non-vocal mix)", None, "Cola (Non-Vocal Mix)"),
            ("Cola (12-inch mix)", None, "Cola (12-inch Mix)"),
            ("Cola (lo-fi version)", None, "Cola (lo-fi Version)"),
            ("re-edit Cola", None, "re-edit Cola"),
            ("Cola (re-edit)", "Cola (Original Mix)", "Cola (Re-Edit)"),
        ],
    )
    def test_house_style_title(
        self, source: str, current: str | None, expected: str
    ) -> None:
        assert house_style_title(source, current) == expected


class TestIsReissue:
    @pytest.mark.parametrize(
        "title,album",
        [
            ("Glass Tide (Remaster)", None),
            ("Glass Tide (Remastered)", None),
            ("Glass Tide (Reissue)", None),
            ("Glass Tide (Re-Issue)", None),
            ("Glass Tide (Rerelease)", None),
            ("Glass Tide (Re-Release)", None),
            ("Glass Tide (Anniversary Mix)", None),
            ("Glass Tide (2009 REMASTER)", None),
            ("Glass Tide (rEmAsTeReD)", None),
            ("Glass Tide", "Low Harbour [Re-Issue]"),
            ("Glass Tide", "Low Harbour (20th-Anniversary Edition)"),
            (None, "Low Harbour Remastered"),
        ],
    )
    def test_a_whole_word_in_the_title_or_album_matches(
        self, title: str | None, album: str | None
    ) -> None:
        assert is_reissue(title, album)

    @pytest.mark.parametrize(
        "text",
        [
            "Glass Tide (Remasters)",
            "Remastering Sessions",
            "Re-Released Cuts",
            "Anniversaries",
            "Reissued",
            "Unremastered",
            "Glass Tide",
            "",
        ],
    )
    def test_a_longer_word_or_no_word_does_not_match(self, text: str) -> None:
        assert not is_reissue(text, text)

    def test_no_title_and_no_album_does_not_match(self) -> None:
        assert not is_reissue(None, None)
