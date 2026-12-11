"""Which comment values are Distributor stamps: pure rules, no file access.

A value is judged whole. It is a stamp when it holds a web address whose site
is not on the keep list, or when it equals a stamp-list entry. A value holding
only kept addresses is a Store mark; anything else is left alone.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Literal

Verdict = Literal["remove: web address", "remove: stamp list", "keep: shop", "keep"]

DEFAULT_KEEP_SITES: tuple[str, ...] = (
    "bandcamp.com",
    "beatport.com",
    "junodownload.com",
    "traxsource.com",
)

# Endings a bare host name must have; without a scheme or "www." this is what
# tells "example.com" apart from notes like "Vol.2" or "Mr.Fingers". Endings
# that are also words in titles ("feat.DJ", "Extended.Club Mix") are left out;
# an address on one is still caught when written with a scheme or "www.".
_TLDS = (
    "com net org info biz io tv cc ws ru su ua uk ca de fr nl es pl se"
    " ch eu br au jp xyz"
).split()

_LABEL = r"[a-z0-9](?:[a-z0-9\-]*[a-z0-9])?"
_TLD = "|".join(sorted(_TLDS, key=len, reverse=True))
# A host ends where no further letter, digit, hyphen or ".label" follows, so
# "example.comx" and "example.com.mp3" are not cut short into an address. The
# bare and "www." forms need it; after a scheme the host runs to its own end.
_HOST_END = r"(?![\w\-]|\.\w)"
_ADDRESS = re.compile(
    # Start at a word edge, so the tail of a longer token ("notbandcamp.com"
    # matching as "bandcamp.com") is never read as a host of its own.
    r"(?<![\w.\-])(?:"
    # With a scheme any ending counts. A "user:pass@" part is skipped so the
    # host after it is judged, not the user name before it.
    r"[a-z][a-z0-9+.\-]*://(?:[^\s/?#@]*@)?(?P<url>[a-z0-9.\-]+)"
    rf"|(?P<www>www(?:\.{_LABEL})+){_HOST_END}"
    rf"|(?P<bare>(?:{_LABEL}\.)+(?:{_TLD})){_HOST_END}"
    # The port and path are taken too, so a name in a path is not a host.
    r")(?::\d+)?(?:[/?#]\S*)?",
    re.IGNORECASE,
)


def _hosts(text: str) -> list[str]:
    return [
        (m["url"] or m["www"] or m["bare"]).rstrip(".").lower()
        for m in _ADDRESS.finditer(text)
    ]


def _kept(host: str, keep_sites: Iterable[str]) -> bool:
    for site in keep_sites:
        site = site.strip().lower()
        if host == site or host.endswith("." + site):
            return True
    return False


def is_bandcamp_mark(text: str) -> bool:
    """Whether a comment value is, whole, the mark Bandcamp writes into a
    purchase: "Visit " and an http(s) address on bandcamp.com."""
    if not re.fullmatch(r"Visit https?://\S+", text):
        return False
    hosts = _hosts(text)
    return len(hosts) == 1 and _kept(hosts[0], ("bandcamp.com",))


def judge_comment(
    text: str, *, keep_sites: Iterable[str], stamps: Iterable[str]
) -> Verdict:
    """The verdict on one comment value. An address that is not kept condemns
    the value even beside a kept one; the stamp list wins over a kept address."""
    hosts = _hosts(text)
    if any(not _kept(h, keep_sites) for h in hosts):
        return "remove: web address"
    if text.strip().casefold() in {s.strip().casefold() for s in stamps}:
        return "remove: stamp list"
    if hosts:
        return "keep: shop"
    return "keep"
