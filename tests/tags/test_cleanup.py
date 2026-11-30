"""Tests for crater.tags.cleanup — which comment values are Distributor stamps."""

from __future__ import annotations

import pytest

from crater.tags.cleanup import DEFAULT_KEEP_SITES, judge_comment

_STAMPS = ("QXR CREW", "  Zentrovia Promo  ")


class TestWebAddresses:
    @pytest.mark.parametrize(
        "text,verdict",
        [
            ("http://files.example.org/x", "remove: web address"),
            ("ftp://example.net", "remove: web address"),
            ("Get more at HTTPS://PROMO.EXAMPLE.NET/free", "remove: web address"),
            ("www.promo.example.net", "remove: web address"),
            ("WWW.EXAMPLE.ORG", "remove: web address"),
            ("example.com", "remove: web address"),
            ("Downloaded from example.com!", "remove: web address"),
            ("(promo.example.net)", "remove: web address"),
            ("Visit example.org.", "remove: web address"),
            ("pool.example.org", "remove: web address"),
            ("my-pool.example.net", "remove: web address"),
            ("www.example.club", "remove: web address"),
            ("http://example.fm/x", "remove: web address"),
            ("example.co.uk", "remove: web address"),
            ("Dm - 7A", "keep"),
            ("8A - Energy 7", "keep"),
            ("128.00", "keep"),
            ("Vol.2", "keep"),
            ("Mr.Fingers", "keep"),
            ("example.mp3", "keep"),
            ("great track", "keep"),
            ("email.comx", "keep"),
            # Endings that read as words in titles and notes are not taken bare.
            ("feat.DJ Someone", "keep"),
            ("Extended.Club Mix", "keep"),
            ("Deep.House.Music", "keep"),
            ("great.Top tune", "keep"),
            ("Mix.Top", "keep"),
            ("my.site notes", "keep"),
            ("on.fm radio", "keep"),
            ("Tune.Fm", "keep"),
            ("Live.fm", "keep"),
            ("label.co release", "keep"),
        ],
    )
    def test_web_address(self, text: str, verdict: str) -> None:
        assert judge_comment(text, keep_sites=DEFAULT_KEEP_SITES, stamps=()) == verdict


class TestKeepList:
    @pytest.mark.parametrize(
        "text,verdict",
        [
            ("Visit https://artist.bandcamp.com", "keep: shop"),
            ("bandcamp.com", "keep: shop"),
            ("www.beatport.com", "keep: shop"),
            ("https://www.junodownload.com/products/x", "keep: shop"),
            ("traxsource.com/title/1", "keep: shop"),
            ("http://user@artist.bandcamp.com:8080/x", "keep: shop"),
            ("notbandcamp.com", "remove: web address"),
            ("bandcamp.com.example.net", "remove: web address"),
            ("artist.bandcamp.com and www.promo.example.net", "remove: web address"),
            ("www.promo.example.net, then beatport.com", "remove: web address"),
        ],
    )
    def test_keep_list(self, text: str, verdict: str) -> None:
        assert judge_comment(text, keep_sites=DEFAULT_KEEP_SITES, stamps=()) == verdict

    @pytest.mark.parametrize(
        "text,verdict",
        [
            ("www.promo.example.net", "keep: shop"),
            ("EXAMPLE.NET", "keep: shop"),
            ("artist.bandcamp.com", "remove: web address"),
        ],
    )
    def test_a_custom_keep_list(self, text: str, verdict: str) -> None:
        assert judge_comment(text, keep_sites=("Example.NET",), stamps=()) == verdict

    def test_a_keep_list_entry_is_trimmed_and_matched_in_any_case(self) -> None:
        verdict = judge_comment(
            "https://example.org/x", keep_sites=(" Example.org ",), stamps=()
        )
        assert verdict == "keep: shop"


class TestStampList:
    @pytest.mark.parametrize(
        "text,verdict",
        [
            ("QXR CREW", "remove: stamp list"),
            ("  qxr crew \n", "remove: stamp list"),
            ("zentrovia promo", "remove: stamp list"),
            ("Ripped by QXR CREW", "keep"),
            ("QXR CREW beatport.com", "keep: shop"),
            ("great track", "keep"),
        ],
    )
    def test_stamp_list(self, text: str, verdict: str) -> None:
        assert (
            judge_comment(text, keep_sites=DEFAULT_KEEP_SITES, stamps=_STAMPS)
            == verdict
        )

    def test_the_stamp_list_wins_over_a_kept_address(self) -> None:
        verdict = judge_comment(
            "Artist.Bandcamp.com",
            keep_sites=DEFAULT_KEEP_SITES,
            stamps=("artist.bandcamp.com",),
        )
        assert verdict == "remove: stamp list"

    def test_an_address_that_is_not_kept_wins_over_the_stamp_list(self) -> None:
        verdict = judge_comment(
            "promo.example.net",
            keep_sites=DEFAULT_KEEP_SITES,
            stamps=("promo.example.net",),
        )
        assert verdict == "remove: web address"


def test_the_shipped_keep_list() -> None:
    assert DEFAULT_KEEP_SITES == (
        "bandcamp.com",
        "beatport.com",
        "junodownload.com",
        "traxsource.com",
    )
