# crater

DJ music library management CLI. Cleans MP3, FLAC and AIFF tags against
MusicBrainz, Deezer and iTunes through a reviewed CSV diff, and keeps every
change reversible. Files are never moved or renamed.

## Status

| Module | Status |
|--------|--------|
| `tags diff` | Working (multi-source lookup: MB text-match, Deezer, iTunes, album art) |
| `tags apply` | Working |
| `tags revert` | Working |
| `tags history` | Working |
| `tags forget / prune` | Working |
| `tags comments` | Working |
| `tags releases / pin / unpin` | Working |

Key detection lives in a separate project (rille); a file store and symlink
views are parked. See `ROADMAP.md`.

Supported formats: MP3, FLAC and AIFF (`.aif`, `.aiff`; tagged with ID3, like MP3).

---

## Installation

Requires Python 3.13. [`fpcalc`](https://acoustid.org/chromaprint) is optional —
only needed for AcoustID fingerprint fallback (files MB text search can't match).

```bash
# macOS
brew install chromaprint

pip install -e .
```

---

## Configuration

crater creates a starter `~/.config/crater/config.toml` (or
`$XDG_CONFIG_HOME/crater/config.toml`) on first run. Every setting, with the
default the code uses when it is absent:

```toml
library_root = "/path/to/your/dj/library"

[tags]
preserve_if_set = ["bpm"]          # never propose overwriting these if already tagged
# acoustid_key = "YOUR_KEY"        # optional — https://acoustid.org/login
                                   # without it, files MB text search can't match are skipped
acoustid_skip_threshold = 0.90     # skip re-lookup when stored score ≥ this
acoustid_high_threshold = 0.90     # score ≥ this → decision=accept, confidence=high
acoustid_medium_threshold = 0.75   # score ≥ this → confidence=medium (review)
album_prefix = true                # album tag starts with the Catalog number
album_prefix_format = "{catno} {album}"   # must hold {catno} and {album} once each

[tags.sources]                     # per-field source priority, highest first
genre = ["deezer", "itunes", "musicbrainz"]
bpm = ["deezer"]                   # [] means "never propose it"
key = []                           # every other tag field: ["musicbrainz"]
album_art = ["coverartarchive-release", "coverartarchive-digital", "deezer",
             "itunes", "coverartarchive"]

[tags.cleanup]                     # Distributor stamps to remove from comments
keep_sites = ["bandcamp.com", "beatport.com", "junodownload.com", "traxsource.com"]
                                   # web addresses on these sites (and subdomains)
                                   # are kept; a list here replaces this one
stamps = []                        # whole comments to remove, ignoring case
```

A `[tags.sources]` entry replaces the default for that field only. Field names
are the CSV column names; source names are `musicbrainz`, `deezer`, `itunes`
and, for `album_art` only, the three `coverartarchive*` names. Unknown names
are warned about and skipped.

Or use environment variables:

```bash
export CRATER_LIBRARY_ROOT="/path/to/your/dj/library"
export ACOUSTID_KEY="YOUR_KEY"
```

The library root (created with `crater.db` if missing) holds only crater's own
files; audio files stay wherever they already live:

```
<library_root>/
  crater.db       # SQLite database (auto-created on first run)
  review/         # diff CSVs (YYYY-MM-DD-HHMMSS.csv)
    art/          # album art staged by `diff`
      stash/      # pictures `apply` replaced, kept for `revert`
```

---

## Usage

### `crater tags diff`

Registers any new files in the database (file tags → DB) and runs a
multi-source metadata lookup: MusicBrainz text search first (AcoustID
fingerprint fallback if `acoustid_key` is configured), then Deezer and iTunes
Search for the fields `[tags.sources]` gives them, and the album art sources.
Tracks with something to change or report are written to a review CSV; album
art is staged to `{library_root}/review/art/` for inspection before apply.

```bash
# Register + look up one or more files
crater tags diff track.flac

# Multiple files
crater tags diff ~/Downloads/*.mp3

# Propose cover art even for files that already have some
crater tags diff track.flac --replace-art

# Save to a specific file (default: {library_root}/review/YYYY-MM-DD-HHMMSS.csv)
crater tags diff track.flac --out tmp/review.csv
```

`--track ID` (repeatable) is accepted but has no effect: the IDs are never
used, so name the files as PATHs.

Progress prints one line per track:

```
[1/3] Night Ferry — Harbour Lights … 4 change(s)
[2/3] ? — unknown.flac … skipped: no MusicBrainz match
[3/3] Low Tide Club — Saltwater … 2 change(s)
```

A skipped track says why: file not found, already reviewed, MusicBrainz
request failed, no MusicBrainz match, or nothing to change.

**Identity.** A MusicBrainz search hit is taken when its length is within 3 s
of the file's, its artist matches the file's, and either its score is ≥ 0.90 or
its title matches too. An artist credit is split into acts at `,` `&` `+` `/`
`;` and at a joining word standing between two names: `and`, `vs`, `versus`,
`pres`, `presents`, `x`, `with` or `meets`. "feat." credits are dropped. Two
credits match when every act of one is an act of the other, in any order. An
act is compared whole, so `DJ Halden` does not match `DJ`. A leading `DJ` or
`The` on an act is optional, so `DJ Halden` matches `Halden`. Known limit: two
different acts named `DJ Halden` and `Halden` match as well. At the start or
end of a credit, or beside one of those marks, a joining word is part of a
name. A hit with no length needs a score ≥ 0.95 and an exact artist and title.
A hit whose length is more than 3 s off is never taken.

**Which Release supplies the tags.** Once the Recording is identified, crater
pools every MusicBrainz entry with the same artist and title whose length is
within 10 s of the file (the same Recording is often entered twice), and takes
the **Earliest release** across the pool: the earliest-dated official Release,
singles, EPs and albums before DJ-mix and compilation Releases, a Release with
a Catalog number first on equal dates. Album, date, label, Catalog number and
`release_mbid` come from it; `earliest_mbid` always names the Earliest
release. A missing remixer credit is taken from another pooled entry. Track
number, disc number and album artist are left as the file has them. With no official Release only the Recording's own fields are proposed,
and the notes say `release: no official release`.

- **Pinned release:** a Track pinned with `tags pin` takes its Pinned release
  instead, and no Release at all if the pin is no longer among its Releases.
  Tracks pinned as a group also take track number, disc number and album
  artist from the Release's track list.
- **Reissue hold:** an unpinned Track whose title or album says remaster,
  remastered, reissue, re-issue, rerelease, re-release or anniversary asks no
  Source anything. Its row carries only the note
  `release: held as a reissue, needs a pin` and any comment removals.

**Album prefix.** With `album_prefix` on (the default), apply writes the album
tag as `album_prefix_format` filled with the Catalog number, e.g.
`ABC-014 Harbour Lights EP`. The CSV `album` column holds the bare album;
reading a file strips the prefix back off. When the text apply will write is
not what the cell shows, the notes say `album: written as "…"`. An album tag in
another shape is rewritten, even on a reviewed Track. With no Catalog number,
or `album_prefix = false`, the bare album is written.

**Album art.** The sources are tried in `[tags.sources] album_art` order —
by default the Cover Art Archive front of the chosen Release, then of a
digital issue in its release group, then Deezer, iTunes, and the Cover Art
Archive front of the release group — and the first JPEG or PNG wins. A file
with no picture gets one proposed. A file that has one keeps it unless you
pass `--replace-art`, or the diff moves the file to another Release and the
file holds exactly one picture. A replacement must be at least 500 pixels wide;
a narrower one is passed over (with a note) for the next source. A held
Reissue gets no art.

**Bandcamp purchases.** A file with a comment that is exactly `Visit ` and an
address on bandcamp.com, e.g. `Visit https://someartist.bandcamp.com`, was
tagged by the artist, so crater keeps every tag and the picture it already has
and only fills fields that are empty (a file with a year keeps its whole date).
Its album tag is never reshaped around the Catalog number, by diff, apply or
revert, and an empty album is filled bare. The notes say
`bandcamp: file's tags kept`. A value you type into the `after` row is still
written.

The review CSV has **up to four rows per track**, told apart by `row_kind`:

| `row_kind` | Holds |
|---|---|
| `before` | Current file state |
| `after` | Proposed values, plus `decision`, `confidence`, `notes` and `removals` |
| `source` | Which Source supplied each changed value and the art (only when a Source changed something) |
| `proposed` | A checksum of each `after` cell, so apply can tell a cell you edited |

Columns: `track_id`, `path`, `row_kind`, `decision`, `confidence`, `notes`,
then one per tag field — `title`, `artist`, `remixer`, `album`,
`album_artist`, `release_year`, `release_month`, `release_day`, `track_no`,
`disc_no`, `genre`, `label`, `catalog_number`, `key`, `bpm`,
`recording_mbid`, `release_mbid`, `earliest_mbid` — then `removals` and
`album_art`. Editing an `after` cell is an implicit override; apply records it
with source `manual`.

The `removals` cell lists tag values apply will take out of the file, one
`name = text` per line: a copy of a supplied field under another tag name
(e.g. a FLAC `organization` when crater writes `label`), and every comment judged a
Distributor stamp (see `crater tags comments`). Delete a line to keep that
value. A backslash is written `\\`, a line break `\n` or `\r`, and an `=` in
the name `\=`.

The per-track `decision` column on the `after` row is one of:

| `decision` value | Effect |
|---|---|
| `accept` | Write the `after` row's values |
| `reject` | Skip this track |
| `review` | Skip and leave for later (default for medium-/low-confidence matches) |

Confidence bands (driven by the identity score: the MusicBrainz search score,
the AcoustID score, or the stored score):

| Score | `confidence` | Default `decision` |
|---|---|---|
| ≥ 0.90 | `high` | `accept` |
| 0.75–0.90 | `medium` | `review` |
| < 0.75 | `low` | `review` |

An unidentified track gets `confidence` and `decision` both `review`.
A row that moves a dated file to a Release from a later year gets `review`
whatever the score, with the note `release: later than the file's year`; a
Pinned release is exempt.

**Lookup short-circuits:**
- Tracks where you've already applied a diff that wrote a field
  (`tags_reviewed_at` is set) ask no Source anything; the only change they can
  get is an album tag rewritten to the prefix shape. `pin` and `unpin` clear
  the mark.
- Tracks with a stored `recording_mbid` whose stored score is ≥
  `acoustid_skip_threshold` and was earned by that same ID go straight to the
  MusicBrainz recording lookup, skipping both text search and fingerprinting.
- A held Reissue makes no request at all.

All source responses are cached in the `source_cache` table, so re-running `diff`
on the same files doesn't hit the network again.

### `crater tags apply`

Applies an approved diff CSV to the database. Records every change in a single
batch for future revert.

```bash
# Preview without writing anything
crater tags apply review.csv --dry-run

# Apply (prompts for confirmation)
crater tags apply review.csv

# Apply without prompting
crater tags apply review.csv --yes

# Apply even if the file changed on disk since the diff was generated
crater tags apply review.csv --force
```

**Exit codes:** `0` success, `2` partial (drift/missing files detected — see stderr).

**Drift detection:** if a file's tag value changed on disk between `diff` and
`apply`, that field is skipped and reported. Re-run `diff` to get fresh values,
or use `--force` to write anyway.

### `crater tags revert`

Undoes one `apply` batch as a unit — every field it wrote goes back to its
earlier value, in the file tags and the DB. The revert is recorded as a batch
of its own, pointing at the batch it undid.

```bash
# Preview (including drift warnings)
crater tags revert 3 --dry-run

# Revert
crater tags revert 3

# Revert fields whose file value moved on since the apply
crater tags revert 3 --force
```

**Exit codes:** `0` success, `1` unknown batch, `2` partial (drift/missing files).

**Drift detection:** a field is only reverted if the file still holds the value
that batch wrote. Anything else is skipped and reported — use `--force` to
restore it anyway. Tracks whose file is gone are skipped, never an error.

### `crater tags history`

Shows the change log for one track, given its id or its path.

```bash
crater tags history 12
crater tags history /path/to/track.flac

# Filter
crater tags history 12 --field title
crater tags history 12 --batch 3

# Machine-readable
crater tags history 12 --format json
```

```
when                 field              change                                source       batch
2026-07-30 14:02:11  title              Saltwater → Saltwater (Extended Mix)  musicbrainz  3
2026-07-30 14:02:11  removed:COMM::eng  get it at example-pool.net → —        cleanup      3
2026-07-30 14:09:48  title              Saltwater (Extended Mix) → Saltwater  revert       4
```

The `source` is the Source that supplied the value (`musicbrainz`, `deezer`,
`itunes`, a `coverartarchive*` art source), `manual` for a cell you edited,
`csv-apply` when the CSV cannot tell (or for crater's own bookkeeping fields),
`cleanup` for a removed tag value (field `removed:<tag name>`), or `revert`.

### `crater tags forget` / `crater tags prune`

Deletion is first-class: `forget` drops one track, `prune` sweeps every track
whose file is gone. Both delete the DB row and its change history; batches and
the files on disk are left alone.

```bash
# One track (id or path), prompts for confirmation
crater tags forget 12
crater tags forget 12 --yes

# Sweep tracks whose file no longer exists
crater tags prune --dry-run
crater tags prune
crater tags prune --yes
```

### `crater tags comments`

Shows the most common comment values, how many files hold each, and the
verdict cleanup gives it: `remove: web address`, `remove: stamp list`,
`keep: shop` (a Store mark) or `keep`. A value is a Distributor stamp when it
holds a web address on a site not in `keep_sites` (subdomains count), or equals
an entry in `stamps`, ignoring case. With PATHs (files or folders, walked into
subfolders) those are read without being registered; without, every tracked
file is read. Nothing is written. Use it to tune `[tags.cleanup]` before a
`diff`, which lists the stamps in its `removals` column.

```bash
# Every tracked file, top 50 values
crater tags comments

# A folder, top 10 values
crater tags comments ~/Music/DJ/incoming --limit 10
```

```
files  verdict              value
412    remove: web address  "get it at example-pool.net"
37     keep: shop           "Visit https://nightferry.bandcamp.com"
5      keep                 "warm-up"
```

### `crater tags releases` / `pin` / `unpin`

`releases` identifies each named track the way `diff` does and lists, by date,
the Releases that carry its Recording (pooled entries included): number, date,
format, label, catalog, type, status, country, title, release ID and marks
(`earliest`, `pinned`, `not official`). Name several tracks and only the
Releases that carry all of them are listed. `pin` makes a Release the Pinned
release: give a number from that list (for the same set of tracks), a
MusicBrainz release ID, or a MusicBrainz release address. Several tracks are
pinned as a group, which also takes track number, disc number and album artist
from the Release. A pin is refused when the Release does not carry every
track's Recording. `unpin` sends a track back to the Earliest release (a Reissue goes back to
the hold). `pin`
and `unpin` clear the reviewed mark, so the next `diff` looks the track up
again. Tracks whose file is gone are skipped.

```bash
# What Releases carry this track?
crater tags releases 12

# Pin it to the third one
crater tags pin 3 12

# Keep an EP together: pin its tracks as a group
crater tags pin https://musicbrainz.org/release/<release-id> 12 13 14

# Back to the Earliest release
crater tags unpin 12 13 14
```

**Exit codes:** `0` success, `1` unknown track, no MusicBrainz match or bad
release, `3` MusicBrainz request failed (`releases` and `pin`).

### Live smoke

```bash
# Pick a few real files and generate a diff
crater tags diff track1.flac track2.mp3 track3.flac

# Open the CSV and inspect any fetched art before applying
open ~/Music/DJ/review/*.csv
open ~/Music/DJ/review/art/

# Apply the approved rows
crater tags apply 2026-08-02-120000.csv

# Confirm tags landed: re-diff should produce no changes
crater tags diff track1.flac track2.mp3 track3.flac

# Undo if needed
crater tags revert <batch_id>
```

---

## Development

```bash
# Install with dev dependencies
pip install -e . pytest mypy soundfile numpy

# Run tests
pytest

# Type check
mypy crater/
```

Tests use self-authored silent audio fixtures generated at test time via
`soundfile` + `numpy`. No copyrighted audio is committed to the repo.
