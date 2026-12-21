# What can rekordbox 6 XML carry in and out?

Research for issue 29. Version in use: rekordbox 6.8.7 (app bundle `Info.plist` reports 6.8.7.0303). Researched 2026-12-20.

Summary:
- The official XML spec (`xml_format_list.pdf`) covers collection, per-track fields, beat grid, cue marks and a playlist/folder tree with track order. It says nothing about Intelligent Playlists, My Tags, or import merge rules.
- Per-track fields in the spec: BPM (`AverageBpm`), key (`Tonality`), `PlayCount`, `LastPlayed`, `Rating`, `DateAdded`, `POSITION_MARK` cues. `TEMPO` beat grid is written only if a preference is on.
- "Import" in 6.8.7 is not a file merge: you point Preferences at an XML file, it appears as a read-only "rekordbox xml" tree, and you drag a playlist into Playlists (or tracks into Collection).
- Not found in any official source: whether Intelligent Playlists export (and as what), what happens to cues/grid/My Tags/Date Added for already-owned tracks, whether `DateAdded` is honoured, re-import behaviour. These need the hands-on tests at the bottom.
- Intelligent Playlists cannot be created through XML according to the spec (no element for filter rules). Confidence: likely, from absence.
- Rekordbox 7.1.4 manual text for these features is the same as 6.6.4; no XML difference found.

## 1. Out: are all playlists, folders and track order in the export?

Answer: Yes for playlists and folders. The export is described as holding "all playlist information" with all track information of those tracks. The `PLAYLISTS` tree is nested `NODE`s: `Type="0"` folder (with `Count`), `Type="1"` playlist (with `Entries` and `KeyType`). Each playlist lists `TRACK Key=...` entries, in the file order; the spec has no explicit "order" field, so track order is the element order (inference). Tracks not in any playlist are not required to appear in the collection. Tracks held only on another computer or mobile device under Cloud Library Sync are not exported.

Confidence: confirmed (official source) for playlists/folders/export scope; order-by-element-position is likely (inference, no sentence states it).

Citations:
- https://cdn.rekordbox.com/files/20200410160904/xml_format_list.pdf : the NODE/Type/Count/Entries/KeyType/TRACK Key table; "Type" 0 = folder, 1 = playlist; `KeyType` 0 = Track ID, 1 = Location; track info for tracks in no playlist is "unnecessary".
- https://cdn.rekordbox.com/files/20220627093437/rekordbox6.6.4_manual_EN.pdf : under [Export Collection in xml format], exports all playlist information and all track information in those playlists as one file; Cloud Library Sync tracks on other devices are not supported.
- https://pyrekordbox.readthedocs.io/en/stable/formats/xml.html : third-party restatement of the same tree.

## 2. Out: which per-track values?

Answer, per the spec's `TRACK` attributes:
- Analysed BPM: `AverageBpm` (float). Yes.
- Key: `Tonality` (string, "Kind of musical key"); the spec gives no value format. Yes.
- Play count: `PlayCount` (int). Yes.
- Last played: `LastPlayed` (yyyy-mm-dd, date only, no time). Yes.
- Rating: `Rating` (0, 51, 102, 153, 204, 255 for 0 to 5 stars). Yes.
- Date added: `DateAdded` (yyyy-mm-dd, date only). Yes.
- Cue points: `POSITION_MARK` children: `Name`, `Type` (Cue 0, Fade-In 1, Fade-Out 2, Load 3, Loop 4), `Start`, `End` (seconds), `Num` (hot cue A/B/C = 0/1/2; memory cue = -1). Yes.
- Beat grid: `TEMPO` children (`Inizio` start, `Bpm`, `Metro` meter, `Battito` beat number; more than one allowed). Only when the preference [Advanced] > [Database] > [rekordbox xml] > [Export BeatGrid information] is on.
- Not in the spec: My Tags, hot cue colours or banks beyond `Num`, loop/cue colours, ratings of cues, energy, analysis waveform. `Colour` is a track colour from 8 named values.
- Spec units are sloppy: the PDF labels BPM units as seconds, and `TotalTime` as seconds "without decimal numbers" while typing it float64. Treat units with care (pyrekordbox notes the same).

Confidence: confirmed (official source). Whether 6.8.7 actually writes every attribute (for example `Tonality` format, or whether cue colours appear as extra attributes) is not settled by the spec; see hands-on checks.

Citations:
- https://cdn.rekordbox.com/files/20200410160904/xml_format_list.pdf : attribute table for TRACK, TEMPO, POSITION_MARK as listed above.
- https://cdn.rekordbox.com/files/20220627093437/rekordbox6.6.4_manual_EN.pdf : the [Export BeatGrid information] option is described as controlling whether beat grid is written.
- https://pyrekordbox.readthedocs.io/en/stable/formats/xml.html : confirms the same attribute list; flags the unit mislabels.

## 3. Out: are Intelligent Playlists in the export, and in what form?

Answer: Not found. The spec has no node type for a rule-based playlist; `Type` is only 0 or 1. Two possibilities, neither documented: the smart playlist is exported as a normal playlist with its current tracks, or it is skipped. A lead from a blog (lower trust) says smart playlists are evaluated inside rekordbox and their rules are not part of the XML, which fits the first possibility but is not proof. The rules themselves (filters, Match all/any) cannot be carried: the spec has nowhere for them.

Confidence: not found (rule export: likely absent, from the spec's silence).

Citations:
- https://cdn.rekordbox.com/files/20200410160904/xml_format_list.pdf : `Type` limited to "0" (FOLDER) or "1" (PLAYLIST); no filter attributes anywhere.
- https://cdn.rekordbox.com/files/20220627093437/rekordbox6.6.4_manual_EN.pdf : the Intelligent Playlist section and the [Export Collection in xml format] entry never mention each other.
- https://pyrekordbox.readthedocs.io/en/stable/formats/xml.html : XML page says nothing about smart playlists (the master.db page of the same project does model them separately, as a different playlist attribute; that is a different format).

## 4. In: can one playlist or one folder be imported without touching the rest?

Answer: Playlist: yes, by design. The XML is loaded as a separate "rekordbox xml" library (File > Preferences > Advanced > Database > rekordbox xml > Imported Library in 6.8.7; the official developer page words the path as Preferences > Bridge). You expand [rekordbox xml] > [Playlists] and drag one playlist under [Playlists] in the main tree; the manual says that adds "the rekordbox xml playlist" there. Right-click [Playlist] > [Import Playlist] is also listed for [rekordbox xml]. Nothing else in Collection is stated to change. A whole folder: the manual says only "a playlist"; folder drag is not documented. The developer page adds one restriction: playlists or folders at the same level cannot share a name.

Confidence: confirmed (official source) for single playlist; folder: not found.

Citations:
- https://cdn.rekordbox.com/files/20220627093437/rekordbox6.6.4_manual_EN.pdf : sections "Using rekordbox xml" and "Importing from rekordbox xml" (drag a playlist under [Playlists]); [Import Playlist] menu entry covers [iTunes], [rekordbox xml], [Devices].
- https://rekordbox.com/en/support/developer/ : steps to point the app at the file; same-name restriction at one level.

## 5. In: an imported track already in the collection: cue points, beat grid, My Tags, date added?

Answer: Not found in official sources. The manual describes only adding playlist and tracks, not merging fields. Forum material (lower trust, not confirmed for 6.8.7 and mostly about other DJ software or third-party editors) suggests rekordbox keeps existing cues unless an external tool asks to overwrite, and that beat grids are the part that goes wrong on re-import. My Tags are not in the XML spec, so an XML cannot carry them; whether rekordbox clears or keeps them on import is untested.

Confidence: not found.

Citations:
- https://cdn.rekordbox.com/files/20220627093437/rekordbox6.6.4_manual_EN.pdf : no text about conflict handling in the import sections.
- https://cdn.rekordbox.com/files/20200410160904/xml_format_list.pdf : no My Tag attribute exists.
- Lower trust: search snippets of Mixed In Key and Pioneer forum threads describing cue-keep and grid problems; pages were not readable (one 404, one 403), so no usable URL is cited.

## 6. In: is `DateAdded` in the file honoured?

Answer: Not found. The spec defines `DateAdded` (yyyy-mm-dd) as export data; no text says import honours it. Tracks added to Collection are normally stamped when added, so honouring is doubtful, but that is a guess, not a finding. The XML field also has day precision only.

Confidence: not found.

Citations:
- https://cdn.rekordbox.com/files/20200410160904/xml_format_list.pdf : defines `DateAdded` as "Date of addition", format yyyy-mm-dd; silent on import.

## 7. In: can an Intelligent Playlist be created through XML?

Answer: No documented way. The spec has no rule/filter element and `NODE Type` allows only folder or playlist. Intelligent Playlists are created through the in-app dialog (right-click [Playlists] > [Create New Intelligent Playlist]) with filters, = / != / > / < / contains / starts with / ends with / in range / in the last, and Match all or any.

Confidence: likely (absence in the official spec; the manual covers only in-app creation).

Citations:
- https://cdn.rekordbox.com/files/20200410160904/xml_format_list.pdf : no filter element.
- https://cdn.rekordbox.com/files/20220627093437/rekordbox6.6.4_manual_EN.pdf : "Using Intelligent Playlists" lists the in-app filters.

## 8. In: how is a second import of a changed playlist handled?

Answer: Not found. The manual says importing "adds" the playlist under [Playlists]; it does not say replace, duplicate or merge. A forum report (lower trust, unverified, could not be fetched) says re-importing produces a duplicate rather than replacing, and that XML import only adds and updates, never removes. Also the "same name at one level" rule hints that name clashes are a known problem.

Confidence: not found.

Citations:
- https://cdn.rekordbox.com/files/20220627093437/rekordbox6.6.4_manual_EN.pdf : "The rekordbox xml playlist is added into [Playlists]."
- https://rekordbox.com/en/support/developer/ : same-name restriction.

## Rekordbox 7 differences

- Spec: no newer XML spec found; the same `xml_format_list.pdf` is the only one linked from the official developer page.
- The 7.1.4 manual repeats the same sections (Using rekordbox xml, Importing from rekordbox xml, [Export Collection in xml format], [Export BeatGrid information]). The visible difference is the 7.x text saying to tick [rekordbox xml] in [Media Browser] to show the library. No change in merge or Intelligent Playlist handling is documented.
- Source: https://cdn.rekordbox.com/files/20250718115648/rekordbox7.1.4_manual_EN.pdf

## Not an answer source

The installed app's `english.lang` has no XML strings, and the binary only shows an `ImportXmlTrackAlert` class name (an import-time alert exists; its text and trigger were not found). Path: `/Applications/rekordbox 6/rekordbox.app/Contents/MacOS/rekordbox`.

## Needs a hands-on check in rekordbox

Use a throwaway copy of the library or a few test tracks; back up first (File > Library > Backup).

1. **Intelligent Playlist export.** Make a 3-track Intelligent Playlist (BPM > 100), run [Export Collection in xml format], open the file in a text editor and search for the playlist name. Record: absent, or present as `Type="1"` with N `TRACK` rows?
2. **Which fields really appear.** In the same export, read one `TRACK` and one with hot cues: is `Tonality` like `Fm` or `4A`? Are `Bpm`/`AverageBpm`, `PlayCount`, `LastPlayed`, `Rating`, `DateAdded` present? Is there `TEMPO` only after turning on [Export BeatGrid information]? Any attributes not in the PDF (cue colours)?
3. **Playlist and folder drag.** Point [Imported Library] at a hand-edited XML with a folder of 2 playlists; try dragging the folder, then a single playlist. Does the folder drag work and are sub-playlists created?
4. **Existing-track merge.** Pick a track with 2 hot cues, a memory cue, a My Tag and a custom grid. Edit its XML `POSITION_MARK`, `TEMPO` and `DateAdded` to different values, import a playlist containing it. Compare cues, grid, My Tags, Date Added before and after.
5. **DateAdded honoured.** Edit a never-seen file's `DateAdded` to 2001-01-01 in the XML, import its playlist and drag the track into Collection. Is Date Added 2001-01-01 or today?
6. **Re-import.** Import playlist "X" (3 tracks), edit the XML to 4 tracks in a new order, import again. Does the tree show a second "X", a replacement, or an error? Is the track order the new one?
7. **Name clash.** Create a playlist "X" in [Playlists], then drag XML playlist "X" in. Prompt, rename or refusal?
8. **Missing files.** Import a playlist whose `Location` does not exist; does the `ImportXmlTrackAlert` prompt appear, and does the playlist still import?
