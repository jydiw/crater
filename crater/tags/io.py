"""Read and write audio file tags via mutagen."""

from dataclasses import replace
from pathlib import Path

import mutagen
import mutagen.aiff
import mutagen.flac
import mutagen.id3
import mutagen.mp3

from crater.tags.cleanup import is_bandcamp_mark
from crater.tags.errors import TagIOError
from crater.tags.mb_filter import no_placeholder
from crater.tags.models import Removal, TrackTags

# The album tag in the file carries the Catalog number in this shape.
DEFAULT_ALBUM_PREFIX = "{catno} {album}"

# Prefixes the tag table key in the field of a change row that holds, as JSON
# lists, the exact texts under the key's written name a field write would lose.
TEXTS_PREFIX = "tag:"

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_date(s: str | None) -> tuple[int | None, int | None, int | None]:
    if not s:
        return None, None, None
    parts = s.strip().split("-")
    try:
        year = int(parts[0]) if parts[0].isdigit() else None
        month = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else None
        day = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else None
    except (ValueError, IndexError):
        return None, None, None
    return year, month, day


def _format_date(year: int | None, month: int | None, day: int | None) -> str | None:
    if year is None:
        return None
    if month is None:
        return str(year)
    if day is None:
        return f"{year:04d}-{month:02d}"
    return f"{year:04d}-{month:02d}-{day:02d}"


def _parse_number(s: str | None) -> int | None:
    """Parse a track or disc number, discarding any "/total" suffix."""
    if not s:
        return None
    try:
        return int(s.split("/")[0].strip())
    except ValueError:
        return None


# Field -> (tag name crater writes, other names for the same field).
# The other names are read, in order, when the written name is absent or empty;
# crater never writes them. "date" stands for release_year/month/day together.
# Row order is write order.
_TagTable = dict[str, tuple[str, tuple[str, ...]]]

_ID3_NAMES: _TagTable = {
    "title": ("TIT2", ()),
    "artist": ("TPE1", ()),
    "remixer": ("TPE4", ()),
    "album": ("TALB", ()),
    "album_artist": ("TPE2", ("TXXX:ALBUM ARTIST",)),
    "track_no": ("TRCK", ()),
    "disc_no": ("TPOS", ()),
    "genre": ("TCON", ()),
    "label": ("TPUB", ("TXXX:DISCOGS_LABEL",)),
    "catalog_number": (
        "TXXX:CATALOGNUMBER",
        ("TXXX:CATALOGUENUMBER", "TXXX:DISCOGS_CATALOG"),
    ),
    "key": ("TKEY", ()),
    "date": ("TDRC", ()),
    "bpm": ("TBPM", ()),
    "recording_mbid": ("UFID:http://musicbrainz.org", ()),
    "release_mbid": ("TXXX:MusicBrainz Album Id", ()),
    "earliest_mbid": ("TXXX:MusicBrainz Earliest Id", ()),
    "source_note": ("TXXX:CRATER_SOURCES", ()),
}

_VORBIS_NAMES: _TagTable = {
    "title": ("title", ()),
    "artist": ("artist", ()),
    "remixer": ("remixer", ()),
    "album": ("album", ()),
    "album_artist": ("albumartist", ("album artist", "ensemble")),
    "track_no": ("tracknumber", ()),
    "disc_no": ("discnumber", ()),
    "genre": ("genre", ()),
    "label": ("label", ("organization", "publisher")),
    "catalog_number": ("catalognumber", ("catalogid", "labelno")),
    "key": ("initialkey", ()),
    "date": ("date", ()),
    "bpm": ("bpm", ()),
    "recording_mbid": ("musicbrainz_trackid", ()),
    "release_mbid": ("musicbrainz_albumid", ()),
    "earliest_mbid": ("musicbrainz_earliestid", ()),
    "source_note": ("crater_sources", ()),
}


def _from_tag_values(
    values: dict[str, str | None], album_prefix: str | None
) -> TrackTags:
    bpm_str = values["bpm"]
    bpm: float | None = None
    if bpm_str:
        try:
            bpm = float(bpm_str)
        except ValueError:
            pass

    year, month, day = _parse_date(values["date"])
    # The tag stays in the file: a field that reads None is never written.
    catno = no_placeholder(values["catalog_number"])

    return TrackTags(
        title=values["title"],
        artist=values["artist"],
        remixer=values["remixer"],
        album=split_album(album_prefix, catno, values["album"]),
        album_artist=values["album_artist"],
        release_year=year,
        release_month=month,
        release_day=day,
        track_no=_parse_number(values["track_no"]),
        disc_no=_parse_number(values["disc_no"]),
        genre=values["genre"],
        label=values["label"],
        catalog_number=catno,
        key=values["key"],
        bpm=bpm,
        recording_mbid=values["recording_mbid"],
        release_mbid=values["release_mbid"],
        earliest_mbid=values["earliest_mbid"],
        source_note=values["source_note"],
        album_tag=values["album"],
    )


def _to_tag_values(tags: TrackTags) -> dict[str, str | None]:
    return {
        "title": tags.title,
        "artist": tags.artist,
        "remixer": tags.remixer,
        "album": tags.album,
        "album_artist": tags.album_artist,
        "track_no": str(tags.track_no) if tags.track_no is not None else None,
        "disc_no": str(tags.disc_no) if tags.disc_no is not None else None,
        "genre": tags.genre,
        "label": tags.label,
        "catalog_number": tags.catalog_number,
        "key": tags.key,
        "date": _format_date(tags.release_year, tags.release_month, tags.release_day),
        "bpm": str(int(tags.bpm)) if tags.bpm is not None else None,
        "recording_mbid": tags.recording_mbid,
        "release_mbid": tags.release_mbid,
        "earliest_mbid": tags.earliest_mbid,
        "source_note": tags.source_note,
    }


def join_album(fmt: str | None, catno: str | None, album: str | None) -> str | None:
    """The album tag text for `album` and `catno` in the prefix format `fmt`."""
    if album is None or fmt is None or catno is None:
        return album
    return fmt.format(catno=catno, album=album)


def split_album(fmt: str | None, catno: str | None, text: str | None) -> str | None:
    """The album inside album tag `text`, when the text is exactly `fmt` filled
    with `catno` and a non-empty album; otherwise the text as it is."""
    if text is None or fmt is None or catno is None:
        return text
    # Neither the format nor a single Catalog number holds a NUL, so it marks
    # where the album sits.
    head, _, tail = fmt.format(catno=catno, album="\0").partition("\0")
    if len(text) > len(head) + len(tail) and (
        text.startswith(head) and text.endswith(tail)
    ):
        return text[len(head) : len(text) - len(tail)]
    return text


def bare_album(tags: TrackTags, stored: str | None) -> str | None:
    """`stored` when the reader could not split the file's album text and that
    text is nothing but `stored` and the file's Catalog number plus decoration;
    else the album as read."""
    text = tags.album_tag or ""
    catno = tags.catalog_number
    if (
        tags.album != text
        or not stored
        or not catno
        or stored == text
        or stored not in text
        or catno not in text
    ):
        return tags.album
    # One may contain the other, so take them out in both orders.
    for first, second in ((stored, catno), (catno, stored)):
        rest = text.replace(first, "", 1).replace(second, "", 1)
        if not any(c.isalnum() for c in rest):
            return stored
    return tags.album


def album_landing(
    album_prefix: str | None, tags: TrackTags, catno: str | None, album: str | None
) -> str | None:
    """The album tag text the file `tags` was read from should hold once its
    album is `album` and its Catalog number `catno`."""
    text = tags.album_tag
    if (
        (album, catno) == (tags.album, tags.catalog_number)
        and tags.album == text
        and catno
        and catno in (text or "")
    ):
        # An unsplit text that already holds its Catalog number is left alone.
        return text
    return join_album(album_prefix, catno, album)


def detect_format(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".mp3":
        return "mp3"
    if suffix == ".flac":
        return "flac"
    if suffix in (".aif", ".aiff"):
        return "aiff"
    raise TagIOError(f"unsupported format: {path.suffix!r}")


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------


def read_tags(path: Path, album_prefix: str | None = DEFAULT_ALBUM_PREFIX) -> TrackTags:
    """The file's tags; `album` is the album tag less its Catalog number prefix
    in the format `album_prefix` (None: no prefix)."""
    fmt = detect_format(path)
    if fmt != "flac":
        return _read_id3(path, album_prefix)
    return _read_flac(path, album_prefix)


def read_bare(
    path: Path, album_prefix: str | None, stored_album: str | None
) -> TrackTags:
    """The file's tags with the bare album, even when the album tag is in
    another shape than `album_prefix`; `stored_album` is the database album."""
    tags = read_tags(path, album_prefix)
    return replace(tags, album=bare_album(tags, stored_album))


def read_duration(path: Path) -> float | None:
    """Stream length in seconds, or None when the file won't parse.

    Unlike tag reads this never raises: callers use duration as corroboration,
    and a file we can't measure just means "unknown", not "broken".
    """
    try:
        audio = mutagen.File(path)
        return float(audio.info.length) if audio is not None else None
    except Exception:
        return None


def _read_id3(path: Path, album_prefix: str | None) -> TrackTags:
    audio = _open(path)
    if audio.tags is None:
        return TrackTags()
    return _from_tag_values(_id3_values(audio.tags), album_prefix)


def _id3_values(tags: mutagen.id3.ID3) -> dict[str, str | None]:
    def read(name: str) -> str | None:
        frame = tags.get(name)
        if frame is None:
            return None
        kind = name.partition(":")[0]
        if kind == "UFID":
            try:
                val = frame.data.decode("utf-8")
            except UnicodeDecodeError:
                return None
        elif kind == "TXXX":
            val = frame.text[0] if frame.text else ""
        else:
            val = str(frame)
        return val.strip() or None

    return {
        f: next((v for n in (name, *others) if (v := read(n))), None)
        for f, (name, others) in _ID3_NAMES.items()
    }


def _read_flac(path: Path, album_prefix: str | None) -> TrackTags:
    try:
        audio = mutagen.flac.FLAC(path)
    except Exception as exc:
        raise TagIOError(f"could not open {path}: {exc}") from exc

    return _from_tag_values(_vorbis_values(audio.tags), album_prefix)


def _vorbis_values(tags: mutagen.flac.VCFLACDict | None) -> dict[str, str | None]:
    def read(name: str) -> str | None:
        if tags is None:
            return None
        vals = tags.get(name)
        if not vals:
            return None
        return vals[0].strip() or None

    return {
        f: next((v for n in (name, *others) if (v := read(n))), None)
        for f, (name, others) in _VORBIS_NAMES.items()
    }


# ---------------------------------------------------------------------------
# Writing
# ---------------------------------------------------------------------------


def write_tags(
    path: Path, tags: TrackTags, album_prefix: str | None = DEFAULT_ALBUM_PREFIX
) -> None:
    """Write `tags` to the file, touching only fields whose value changes.

    apply and revert write a whole TrackTags back after changing a few fields;
    a tag that reads the same as before is left as it is in the file, extra
    values and "/total" included, so crater does not erase what it ignores.
    A value is written under the written name only; copies under a field's
    other names stay until `remove_tags` takes them out.

    The album tag gets `tags.album_tag` verbatim when that differs from the
    file's text; else, when the album or Catalog number changes, the album with
    its prefix in the format `album_prefix`; else it stays as it is.
    """
    fmt = detect_format(path)
    if fmt != "flac":
        _write_id3(path, tags, album_prefix)
    else:
        _write_flac(path, tags, album_prefix)


def _write_plan(
    tags: TrackTags, raw: dict[str, str | None], album_prefix: str | None
) -> tuple[dict[str, str | None], dict[str, str | None]]:
    """The tag values to write and the file's current ones, album as tag text."""
    now = _from_tag_values(raw, album_prefix)
    values = _to_tag_values(tags)
    current = _to_tag_values(now)
    current["album"] = now.album_tag
    if tags.album_tag is not None and tags.album_tag != now.album_tag:
        values["album"] = tags.album_tag
    elif (tags.album, tags.catalog_number) != (now.album, now.catalog_number):
        values["album"] = join_album(album_prefix, tags.catalog_number, tags.album)
    else:
        values["album"] = now.album_tag
    return values, current


def _write_id3(path: Path, tags: TrackTags, album_prefix: str | None) -> None:
    audio = _open(path)
    if audio.tags is None:
        audio.add_tags()
    id3 = audio.tags
    assert id3 is not None

    values, current = _write_plan(tags, _id3_values(id3), album_prefix)
    for f, (name, _) in _ID3_NAMES.items():
        val = values[f]
        if val == current[f]:
            continue
        if val is not None:
            id3[name] = _id3_frame(name, val)
        elif name in id3:
            del id3[name]

    audio.save()


def _id3_frame(name: str, val: str) -> mutagen.id3.Frame:
    kind, _, desc = name.partition(":")
    if kind == "UFID":
        return mutagen.id3.UFID(owner=desc, data=val.encode("utf-8"))
    if kind == "TXXX":
        return mutagen.id3.TXXX(encoding=3, desc=desc, text=[val])
    if kind == "COMM":
        # COMM:<description>:<language>; the description may hold colons.
        desc, _, lang = desc.rpartition(":")
        return mutagen.id3.COMM(encoding=3, lang=lang, desc=desc, text=[val])
    return mutagen.id3.Frames[kind](encoding=3, text=[val])


def _write_flac(path: Path, tags: TrackTags, album_prefix: str | None) -> None:
    try:
        audio = mutagen.flac.FLAC(path)
    except Exception as exc:
        raise TagIOError(f"could not open {path}: {exc}") from exc

    if audio.tags is None:
        audio.add_tags()
    vc = audio.tags
    assert vc is not None

    values, current = _write_plan(tags, _vorbis_values(vc), album_prefix)
    for f, (name, _) in _VORBIS_NAMES.items():
        val = values[f]
        if val == current[f]:
            continue
        if val is not None:
            vc[name] = [val]
        elif name in vc:
            del vc[name]

    audio.save()


# ---------------------------------------------------------------------------
# Removals: single tag values, by name and exact text
# ---------------------------------------------------------------------------


_OPENERS = {
    "mp3": mutagen.mp3.MP3,
    "aiff": mutagen.aiff.AIFF,
    "flac": mutagen.flac.FLAC,
}


def _open(path: Path) -> mutagen.mp3.MP3 | mutagen.aiff.AIFF | mutagen.flac.FLAC:
    opener = _OPENERS[detect_format(path)]
    try:
        return opener(path)
    except Exception as exc:
        raise TagIOError(f"could not open {path}: {exc}") from exc


def _texts(
    audio: mutagen.mp3.MP3 | mutagen.aiff.AIFF | mutagen.flac.FLAC, name: str
) -> list[str]:
    if audio.tags is None:
        return []
    if not isinstance(audio, mutagen.flac.FLAC):
        # UFID, APIC and the like carry no text: they hold nothing to remove.
        return list(getattr(audio.tags.get(name), "text", []))
    return list(audio.tags.get(name) or [])


def _set_texts(
    audio: mutagen.mp3.MP3 | mutagen.aiff.AIFF | mutagen.flac.FLAC,
    name: str,
    texts: list[str],
) -> None:
    if audio.tags is None:
        audio.add_tags()
    tags = audio.tags
    assert tags is not None
    if not texts:
        if name in tags:
            del tags[name]
    elif not isinstance(audio, mutagen.flac.FLAC):
        # An existing frame of any kind is edited in place, so it keeps what
        # its name does not carry: the encoding, and a comment's description
        # and language as the file spells them.
        frame = tags[name] if name in tags else _id3_frame(name, texts[0])
        frame.text = texts
        # A frame another tool saved as Latin-1 cannot hold a restored text
        # beyond it; mutagen would raise on save.
        if frame.encoding == 0 and any(ord(c) > 0xFF for t in texts for c in t):
            frame.encoding = 3
        tags[name] = frame
    else:
        tags[name] = texts


def _table(
    audio: mutagen.mp3.MP3 | mutagen.aiff.AIFF | mutagen.flac.FLAC,
) -> _TagTable:
    return _VORBIS_NAMES if isinstance(audio, mutagen.flac.FLAC) else _ID3_NAMES


def tag_texts(path: Path) -> dict[str, list[str]]:
    """Per tag table key ("date" for the release date), the texts the file
    holds under the key's written name, exactly as stored."""
    audio = _open(path)
    return {
        key: [str(t) for t in _texts(audio, name)]
        for key, (name, _) in _table(audio).items()
    }


def unkept_texts(path: Path, tags: TrackTags) -> dict[str, list[str]]:
    """The keys of `tag_texts` whose texts writing `tags` back would not
    reproduce: several values, a "/total", a spelling the field value drops.
    Empty keys are left out, and the album, whose text an `album_tag` change
    row keeps."""
    values = _to_tag_values(tags)
    return {
        key: texts
        for key, texts in tag_texts(path).items()
        if key != "album" and texts and texts != [values[key]]
    }


def put_texts(path: Path, texts: dict[str, list[str]]) -> None:
    """Store each key's texts under its written name, replacing what is there."""
    audio = _open(path)
    table = _table(audio)
    for key, values in texts.items():
        _set_texts(audio, table[key][0], values)
    audio.save()


def old_copies(path: Path) -> dict[str, list[Removal]]:
    """Per field, every non-empty value the file holds under the field's other
    names, one Removal per value, text exactly as stored."""
    audio = _open(path)
    table = _VORBIS_NAMES if isinstance(audio, mutagen.flac.FLAC) else _ID3_NAMES
    copies: dict[str, list[Removal]] = {}
    for f, (_, others) in table.items():
        found = [
            Removal(name, text)
            for name in others
            for text in _texts(audio, name)
            if text.strip()
        ]
        if found:
            copies[f] = found
    return copies


def comment_values(path: Path) -> list[Removal]:
    """Every non-empty comment value the file holds, one Removal per value, text
    exactly as stored: on MP3 and AIFF each COMM frame, whatever its description and
    language; on FLAC the `comment` and `description` values."""
    audio = _open(path)
    if audio.tags is None:
        return []
    if not isinstance(audio, mutagen.flac.FLAC):
        names = [frame.HashKey for frame in audio.tags.getall("COMM")]
    else:
        names = ["comment", "description"]
    return [
        Removal(name, text)
        for name in names
        for text in _texts(audio, name)
        if text.strip()
    ]


def bandcamp_purchase(path: Path) -> bool:
    """Whether one of the file's comment values is the mark Bandcamp writes."""
    return any(is_bandcamp_mark(c.text) for c in comment_values(path))


def remove_tags(
    path: Path, removals: list[Removal], *, dry_run: bool = False
) -> list[Removal]:
    """Take each removal's value out of the file, leaving any other values under
    the same name. Returns the removals the file did not hold; those are left
    undone. A dry run checks the same way and saves nothing."""
    audio = _open(path)
    missing: list[Removal] = []
    for r in removals:
        texts = _texts(audio, r.name)
        if r.text not in texts:
            missing.append(r)
            continue
        texts.remove(r.text)
        _set_texts(audio, r.name, texts)
    if not dry_run and len(missing) < len(removals):
        audio.save()
    return missing


def restore_tags(
    path: Path, removals: list[Removal], *, dry_run: bool = False
) -> list[Removal]:
    """Write each removal's value back under its name, after any values already
    there. Returns the removals the file already held; those are left as they
    are. Each value the file held on opening accounts for one removal at most,
    so a text removed twice comes back twice. A dry run checks the same way
    and saves nothing."""
    audio = _open(path)
    stored = {r.name: _texts(audio, r.name) for r in removals}
    held: list[Removal] = []
    for r in removals:
        if r.text in stored[r.name]:
            stored[r.name].remove(r.text)
            held.append(r)
            continue
        _set_texts(audio, r.name, [*_texts(audio, r.name), r.text])
    if not dry_run and len(held) < len(removals):
        audio.save()
    return held
