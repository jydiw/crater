# What can a rekordbox Intelligent Playlist filter on?

Answers GitHub issue 30. Target: rekordbox 6.8.7, macOS. Researched 2026-12-20.

## Summary

- The rule editor offers **11 operators** (=, !=, >, <, is in the range, is in the last, is not in the last, contains, does not contain, starts with, ends with) and **23 fields**. The field list is **not in any official manual**; it comes from the app's binary and pyrekordbox/rbox. Which operators each field shows is not confirmed.
- Date windows exist: "is in the last / is not in the last" with units **day(s)** or **month(s)** (app strings and manual).
- **No rule for "is in no playlist"** was found anywhere. Workaround: tag every track you place with a My Tag (or put new tracks in a staging playlist) and test the absence of it.
- Every field is read from rekordbox's **database**, not the file. File tags reach it only at import or "Reload Tag". My Tag, rating, play count, date added are DB-only.
- Tag edits on disk are **not picked up automatically**; only "Reload Tag" (manual) re-reads them. Reload overwrites edits made inside rekordbox.
- Multi-value tags: no splitting is documented; use "contains" on the whole string (substring match is likely, unconfirmed).
- rekordbox 7.2.14 manual text for Intelligent Playlists is identical to 6.6.5.

## 1. Fields and operators (including date ranges)

**Answer.** Operators (manual, step 3): `=`, `!=`, `>`, `<`, `contains`, `does not contain`, `starts with`, `ends with`, `is in the range` (two values), `is in the last`, `is not in the last` (days or months from today). Combine rules with "Match all of" or "Match any of" (one flat level only, no nesting). An "Update automatically" checkbox exists. Max 128 Intelligent Playlists (German locale string for the limit message).

**Confidence.** Operator list: confirmed (official source). Field list: likely (code or community source), because the app binary confirms most property tokens but no document maps UI labels to them. Per-field operator availability: not found officially; the table's column is from pyrekordbox and is likely.

**Citations.**
- https://cdn.rekordbox.com/files/20221004201925/rekordbox6.6.5_manual_EN.pdf, "Using Intelligent Playlists" (p.44-45): lists the eleven operators and the all/any choice; it says "such as a release date" for the last-N-days operators.
- https://cdn.rekordbox.com/files/20260409151936/rekordbox7.214_manual_EN.pdf, same section (p.56): same text; no rekordbox 7 difference.
- App bundle, `/Applications/rekordbox 6/rekordbox.app/Contents/MacOS/rekordbox` (strings): contains the operator labels, the unit labels "day(s)" / "month(s)", "Update automatically", and the XML tokens `LogicalOperator`, `AutomaticUpdate`, `CONDITION`, `PropertyName`, `Operator`, `ValueUnit`, `ValueLeft`, `ValueRight`, plus property tokens `albumArtist, producer, mixName, remixedBy, originalArtist, fileName, duration, year, counter, rating, dateReleased, stockDate, dateCreated, myTag, grouping`. Also a string `smartlist.xml`.
- App bundle `Contents/Resources/locale/german.lang`: "Intelligent playlist" labels, the operator labels, "day(s)", "month(s)", and the 128-list limit.
- https://github.com/dylanljones/pyrekordbox (file `pyrekordbox/masterdb/smartlist.py`): operator ids 1-11, logical operator 1=all, 2=any, the 23 property tokens, and the operators it allows per property.
- https://docs.rs/crate/rbox/latest/source/src/masterdb/smart_list.rs: same enums in Rust (same author; not an independent source).

Field table. "Operators" is pyrekordbox's per-field list (lower trust). The UI label column is my reading of the token and column names (unconfirmed). "Source" is the file tag it is originally read from, or DB-only.

| field (XML token) | operators (pyrekordbox) | tags or database only |
|---|---|---|
| name (track title) | =, !=, contains, not contains, starts, ends | tag (TIT2 / title), stored in DB |
| artist | same string set | tag, stored in DB |
| album | same string set | tag, stored in DB |
| albumArtist | same string set | tag, stored in DB |
| originalArtist | same string set | tag, stored in DB |
| remixedBy | same string set | tag, stored in DB |
| producer | same string set (pyrekordbox maps it to the Composer column) | tag, stored in DB |
| label | same string set | tag, stored in DB |
| genre | same string set | tag, stored in DB |
| comments | same string set | tag, stored in DB |
| mixName | same string set | tag, stored in DB |
| fileName | same string set | file path, stored in DB |
| key | same string set | tag or rekordbox analysis, stored in DB |
| bpm | =, !=, >, <, range | tag or rekordbox analysis, stored in DB |
| year | =, !=, >, <, range | tag, stored in DB |
| duration (Time) | =, !=, >, <, range | audio file, stored in DB |
| dateReleased | =, !=, >, <, range, in last, not in last | tag, stored in DB |
| stockDate (Date Added) | same date set | DB only |
| dateCreated | same date set | DB (file creation date at import) |
| counter (DJ Play Count) | =, !=, >, <, range | DB only |
| rating | =, !=, >, <, range | DB only (whether rekordbox writes it back to the file: not found) |
| myTag | contains, not contains | DB only |
| grouping | =, != only | unclear: pyrekordbox maps it to the Color column (ColorID), not the Grouping tag; see section 7 |

Caveat: rbox's SQL builder shows copy-paste errors (BPM mapped to artist), so its code is evidence for the token list only, not the semantics.

## 2. "Is in no playlist"

**Answer.** No rule for playlist membership exists in the operator or property lists above (nothing like "in playlist"). Closest workarounds: (a) give each track a My Tag when it is filed and make a rule `My Tag does not contain <tag>`; (b) use "Date Added is in the last N days" as an inbox and review it; (c) a staging playlist you empty by hand. Note a community report that a "does not contain" My Tag rule also matched untagged tracks (lower trust), which is what workaround (a) relies on.

**Confidence.** not found (no such rule in manuals, binary strings, or pyrekordbox). Workarounds are my inference.

**Citations.**
- Manuals above (no such operator or field).
- App binary property tokens (no playlist-membership token).
- Lower trust: https://forums.pioneerdj.com/hc/en-us/community/posts/205770023-Rekordbox-Intelligent-Playlists-doesn-t-auto-update (user thread about a does-not-contain tag rule and untagged tracks).

## 3. Tags versus database

**Answer.** Every rule runs against the rekordbox database, not the files. Tag-derived fields (title, artist, album, genre, comments, label, year, remixer, key, BPM and so on) are copied from the file when a track is added to Collection or reloaded. DB-only: My Tag, Date Added, DJ Play Count, rating (write-back to file not found), and the Color value. The manual lists the readable tag formats: ID3 v1 to v2.4 for MP3/AIFF, M4A meta tags, RIFF INFO for WAVE, Vorbis Comment for FLAC.

**Confidence.** confirmed (official source) for the tag-copy behavior and DB-only My Tag; likely (code or community source) for the per-field assignment in the table. Which exact ID3 frame feeds Grouping or Producer: not found.

**Citations.**
- https://cdn.rekordbox.com/files/20221004201925/rekordbox6.6.5_manual_EN.pdf, "Adding tracks to Collection" note (p.~19): tag information is loaded when tracks are added; supported tag formats listed. "Using My Tag" (p.29-30): My Tag is attached inside rekordbox and can be shown in the Comments column (a display option; it does not write the file).
- pyrekordbox `smartlist.py` PROPERTY_COLUMN_MAP: each property maps to a column of the content table.

## 4. When tag changes on disk are picked up

**Answer.** Not automatically. Only via [Reload Tag] (right-click track, or the reload button in the track information window). Reload re-reads the ID3 tag and overwrites edits made in rekordbox. After a reload the playlists are re-evaluated only if "Update automatically" is on for that list; how quickly rekordbox re-evaluates an automatic list is not documented. Whether a changed file (new modified time) is detected without Reload: not found.

**Confidence.** confirmed (official source) for "Reload Tag is the way and replaces edited info"; not found for auto-detection and for re-evaluation timing.

**Citations.**
- https://cdn.rekordbox.com/files/20221004201925/rekordbox6.6.5_manual_EN.pdf, "Reloading tag information" (p.25): "need to reload tag information" for changes made in another application; note that edited info is replaced.
- Same manual, track-list context menu table (p.~190): [Reload Tag] reads the ID3 tag again into the library database.
- https://cdn.rekordbox.com/files/20260409151936/rekordbox7.214_manual_EN.pdf: same wording in rekordbox 7.
- App binary: `AutomaticUpdate` attribute and "Update automatically" label for the list.

## 5. Matching one of several values in a tag

**Answer.** rekordbox stores genre (and similar fields) as one string, and `contains` is the documented substring operator, so `Genre contains "House"` should match "Deep House, Techno". Splitting on a separator is not documented. Risks: substring hits ("House" also matches "Tech House"), and `=` needs the whole string. Using a delimiter-wrapped convention, or My Tag (which is multi-valued by design; "contains" on My Tag matches one of several) avoids false hits.

**Confidence.** likely (code or community source) for substring semantics (pyrekordbox builds contains as a LIKE-style filter); not found officially for multi-value genres. My Tag multi-value is confirmed (official source): the manual says multiple My Tags can attach to one track.

**Citations.**
- Manual operator list: "[contains]: ...contains the text you enter" (6.6.5, p.45).
- pyrekordbox `smartlist.py`: `myTag` allows only contains / does not contain.
- Manual "To attach My Tag to a track" (p.30): several My Tags at once.

## 6. rekordbox 6 versus 7

- The Intelligent Playlist section is word-for-word the same in the 6.6.5 and 7.2.14 manuals (checked by diff). No official statement of a field-list change. Whether 7 adds fields: not found.
- The 6.8.7 field list above comes from the 6.8.7 app binary, so it matches the installed version for tokens; pyrekordbox's operator-per-field table was written against an older version and may differ.

**Confidence.** confirmed (official source) that the documented text is unchanged; not found for undocumented changes.

## 7. Needs a hands-on check in rekordbox

Each is a 5-minute test.

1. **Field list.** Create a new Intelligent Playlist, open the first drop-down, and write down every field label. Compare with the table (is there a "Producer", a "Grouping", a "Color", a "Track Number"?).
2. **Operators per field.** For each field, note which operators appear. Check especially Genre (is `=` offered?), Key, BPM, Year, My Tag, Rating.
3. **Grouping.** Set a Grouping tag on two files in another app, reload, and test a rule `Grouping = <text>`. If the drop-down shows colors instead, grouping means Color, not the tag.
4. **Date units.** Add rule `Date Added is in the last 7 day(s)` then `... 1 month(s)`; confirm both units exist and a just-added track appears.
5. **"In no playlist."** Check if any drop-down entry mentions playlists. If not, test the My Tag workaround: tag one track, make a rule `My Tag does not contain <tag>`, confirm untagged tracks appear.
6. **Reload timing.** Change a genre with a tag editor on a test file, look at rekordbox without doing anything (does the value change on its own? after switching the window?), then do Reload Tag and check the Intelligent Playlist membership, with and without "Update automatically".
7. **Multi-value genre.** Give a test file the genre "Deep House; Techno" and "House" on another; rule `Genre contains House` and `Genre contains Techno`: check which match and whether `=` matches either part.
8. **Rating and My Tag write-back.** Set a rating and a My Tag, then read the file with a tag tool: confirm they are not written to the file.
9. **Match-any inside one list.** Build a rule set with "Match any of" and two genres; confirm results (one flat level, no nested groups).
