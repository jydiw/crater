"""Guards for accepting a MusicBrainz text-search hit as a track's identity.

A search score alone is not evidence: MB scores how well the *query* matched,
not whether this is the same recording. Duration is the cheap independent
check, so a far duration vetoes a hit. A close one needs the artist to match,
ignoring featuring credits; then a good score or a matching title is enough.
The score may stand in for a differing title, never for a differing artist.
When duration is unknown on either side, the artist and title strings have to
agree exactly (normalized) on top of a near-perfect score.

The enrichment guards at the bottom (`artist_overlaps`, `titles_match`) are
looser than that on purpose — a wrong genre costs less than a wrong identity,
and this library's extended mixes and multi-artist credits fail exact equality
against the right hit.
"""

from __future__ import annotations

import re

_PUNCT_RE = re.compile(r"[^\w\s]")
_WS_RE = re.compile(r"\s+")
# Kept out of normalize: "Lets"/"Let's" must stay equal, and lookup's search
# cache key is built from normalize.
_POSSESSIVE_RE = re.compile(r"['’]s\b", re.IGNORECASE)

_SCORE_WITH_DURATION = 0.90
_SCORE_WITHOUT_DURATION = 0.95

# Closed allowlist: these name the same recording as the bare title. A remix or
# an instrumental is a different recording with its own release and artwork, so
# nothing may be added here that isn't just a packaging label.
_MIX_DESCRIPTORS = frozenset(
    {
        "extended",
        "extended mix",
        "extended version",
        "original",
        "original mix",
        "original version",
        "radio",
        "radio edit",
        "radio mix",
        "radio version",
    }
)

_TRAILING_GROUP_RE = re.compile(r"[(\[]([^()\[\]]*)[)\]]\s*$")

# Whole words only, so "feature", "defeat", "soft" and "lift" are left alone.
_FEATURING = r"\b(?:feat|featuring|ft)\b"
_ARTIST_FEATURING_RE = re.compile(rf"\s*{_FEATURING}.*", re.IGNORECASE)
# Acts in a credit are separated by punctuation or by a joining word standing
# between two names: "A vs. B" credits A and B. The word needs a word on each
# side with only spaces between, so "DJ X" and "X & Y" keep their X.
_ACT_SEPARATOR_RE = re.compile(
    r"[,&+/;]"
    r"|(?<=\w)\s+(?:and|vs|versus|pres|presents|x|with|meets)\.?(?=\s+\w)",
    re.IGNORECASE,
)
# One side of a credit often drops a leading "DJ" or "The".
# shortcut: an act "DJ X" also matches a different act "X" (chosen 2026-12-13
# to keep "DJ X" matching its own entry "X"), list exceptions if one turns up.
_ACT_PREFIX_RE = re.compile(r"^(?:dj|the) (?=\S)")
# Any other bracketed part is matched as `keep` so a featuring word inside it,
# such as "(X Remix feat. Y)", is not taken for an unbracketed phrase.
_TITLE_FEATURING_RE = re.compile(
    rf"[(\[]{_FEATURING}[^()\[\]]*[)\]]"
    r"|(?P<keep>[(\[][^()\[\]]*[)\]])"
    rf"|{_FEATURING}[^()\[\]]*",
    re.IGNORECASE,
)

# House style, not matching: unrelated to _MIX_DESCRIPTORS above.
_HOUSE_STYLE_WORDS = frozenset(
    {
        "remix",
        "mix",
        "edit",
        "dub",
        "version",
        "instrumental",
        "rework",
        "bootleg",
        "original",
        "extended",
        "radio",
        "club",
        "vocal",
    }
)
_BRACKET_GROUP_RE = re.compile(r"[(\[][^()\[\]]*[)\]]")
_WORD_RE = re.compile(r"\w+(?:-\w+)*")
_ORIGINAL_MIX_RE = re.compile(r"[(\[]original mix[)\]]\s*$", re.IGNORECASE)
_REISSUE_RE = re.compile(
    r"\b(?:remaster|remastered|reissue|re-issue|rerelease|re-release|anniversary)\b",
    re.IGNORECASE,
)


def normalize(s: str) -> str:
    """Casefolded, punctuation-free form for comparing artist/title strings."""
    return _WS_RE.sub(" ", _PUNCT_RE.sub("", s.casefold())).strip()


def duration_close(
    a_s: float | None, b_s: float | None, *, tolerance_s: float = 3.0
) -> bool | None:
    """None when either duration is unknown — "don't know" is not "doesn't match"."""
    if a_s is None or b_s is None:
        return None
    return abs(a_s - b_s) <= tolerance_s


def text_match_ok(
    score: float,
    artist_eq: bool,
    title_eq: bool,
    artists_ok: bool,
    titles_ok: bool,
    dur: bool | None,
) -> bool:
    """`artists_ok` and `titles_ok` are the looser featuring-blind comparisons.
    With the length agreeing, the artist must match; a matching title then
    stands in for a score that a differing credit drags down. The score may
    stand in for a differing title, never for a differing artist."""
    if dur is False:
        return False
    if dur is None:
        return score >= _SCORE_WITHOUT_DURATION and artist_eq and title_eq
    return artists_ok and (score >= _SCORE_WITH_DURATION or titles_ok)


def strip_mix_suffix(title: str) -> str:
    """Drop one trailing `(...)`/`[...]` group, and only if it's a descriptor."""
    match = _TRAILING_GROUP_RE.search(title)
    if match is None or normalize(match.group(1)) not in _MIX_DESCRIPTORS:
        return title
    return title[: match.start()].rstrip()


def titles_match(a: str, b: str) -> bool:
    """Equal once packaging labels are dropped, as is or with possessive 's
    dropped from both. Empty is never a match."""
    a, b = strip_mix_suffix(a), strip_mix_suffix(b)
    left, right = normalize(a), normalize(b)
    if left and left == right:
        return True
    left = normalize(_POSSESSIVE_RE.sub("", a))
    right = normalize(_POSSESSIVE_RE.sub("", b))
    return bool(left) and left == right


def artist_overlaps(a: str, b: str) -> bool:
    """A file tag credits every artist; a search hit often credits only one."""
    left, right = normalize(a), normalize(b)
    if not left or not right:
        return False
    return left in right or right in left


def drop_featuring_from_artist(artist: str) -> str:
    """The credit before any featuring phrase; MB often credits guests apart."""
    return _ARTIST_FEATURING_RE.sub("", artist)


def drop_featuring_from_title(title: str) -> str:
    """The title without its featuring phrases, wherever the file put them."""
    dropped = _TITLE_FEATURING_RE.sub(lambda m: m.group("keep") or " ", title)
    return _WS_RE.sub(" ", dropped).strip()


def _acts(artist: str) -> frozenset[str]:
    """The acts a credit names, guests and a leading "DJ" or "The" dropped."""
    parts = _ACT_SEPARATOR_RE.split(drop_featuring_from_artist(artist))
    acts = filter(None, map(normalize, parts))
    return frozenset(_ACT_PREFIX_RE.sub("", act) for act in acts)


def artists_match(a: str, b: str) -> bool:
    """Same credit for identity: every act of one side is an act of the other,
    in any order, guests dropped. An act is compared whole, so "DJ X" is not
    "DJ"; a leading "DJ" or "The" is optional, so "DJ X" is "X". Empty is never
    a match."""
    left, right = _acts(a), _acts(b)
    return bool(left and right) and (left <= right or right <= left)


def titles_match_without_featuring(a: str, b: str) -> bool:
    return titles_match(drop_featuring_from_title(a), drop_featuring_from_title(b))


def _capitalise_word(match: re.Match[str]) -> str:
    parts = match.group().split("-")
    if not any(part.casefold() in _HOUSE_STYLE_WORDS for part in parts):
        return match.group()
    return "-".join(part[0].upper() + part[1:] for part in parts)


def _capitalise_group(match: re.Match[str]) -> str:
    return _WORD_RE.sub(_capitalise_word, match.group())


def _has_mix_descriptor(title: str) -> bool:
    return any(
        part.casefold() in _HOUSE_STYLE_WORDS
        for group in _BRACKET_GROUP_RE.findall(title)
        for word in _WORD_RE.findall(group)
        for part in word.split("-")
    )


def house_style_title(source: str, current: str | None) -> str:
    """The Source title with crater's House style applied.

    Sources drop `(Original Mix)`, but a DJ library keeps it to tell the
    original apart from remixes, so a file that already has it keeps it.
    """
    styled = _BRACKET_GROUP_RE.sub(_capitalise_group, source)
    if (
        current is not None
        and _ORIGINAL_MIX_RE.search(current)
        and not _has_mix_descriptor(source)
    ):
        return f"{styled} (Original Mix)"
    return styled


def is_reissue(title: str | None, album: str | None) -> bool:
    """True when the title or album names a remaster, reissue, re-release or
    anniversary edition as a whole word."""
    return any(text and _REISSUE_RE.search(text) for text in (title, album))
