# What rekordbox 6 does when a file is renamed, moved or deleted

Question: GitHub issue 31. Version checked: rekordbox 6.8.7 (app bundle reports 6.8.7.0303). Researched 2026-12-20.

Summary:
- A renamed, moved or deleted file shows as missing ([!], "File is Missing"); the track stays in the Collection and its playlists. Not playable until fixed. (official)
- Fix paths with Relocate (one or several selected tracks, all pointed at the first track's folder) or Auto Relocate (searches folders you list in Preferences). Both official.
- Official sources never say what Relocate keeps. Only indirect evidence (app function names, third-party tools) says cues, grid and playlists stay attached. Nothing found on My Tags, play count, date added.
- No import of an old-path/new-path list exists in rekordbox 6. Bulk = Auto Relocate, or edit Location in an XML export and re-import (third party, unverified).
- Dead entries: Missing File Manager > Delete, or Remove from Collection. Delete in Missing File Manager is described for the list; multi-select delete not documented.
- Identity: the collection row holds path, file name and size plus internal IDs; no content hash column found. Treat a track as identified by its stored path. Several points need a hands-on test (last section).

## 1. How is a missing track shown, and what happens to playlists?

Answer: The track is marked [!] in the Collection, status "File is Missing", and cannot be played or exported. File and folder renames, moves and deletes all produce this. The manual says that after such changes "it may no longer be possible to play the music file". The track row is not removed automatically. Playlist behaviour is not stated in any official text; the app's own help text for the missing state says only that it can be registered again via Relocate, which implies the row (and so its playlist entries) stays. Playlist entries reference the collection row by internal ID, not by path (pyrekordbox schema), which supports this.
Confidence: confirmed (official source) for the display; likely (code or community source) for playlists staying intact.

- Manual, "Updating the file paths of missing music files": names changed or files moved or deleted may make a file unplayable, [!] shown. https://cdn.rekordbox.com/files/20221004201925/rekordbox6.6.5_manual_EN.pdf (6.6.5 manual, the newest 6 manual found; 6.8.7 manual not retrieved)
- FAQ: when a track's location changed, the message "File is Missing" is shown. https://rekordbox.com/en/support/faq/v6/#faq-q600162
- App bundle, 6.8.7, strings in the rekordbox executable (path: /Applications/rekordbox 6/rekordbox.app/Contents/MacOS/rekordbox): "File can not be found at the registered location." followed by "Select [Relocate] from the right-click menu to register it again." and "The track can not be played."
- pyrekordbox schema: djmdSongPlaylist.ContentID links to djmdContent.ID; djmdCue has both ContentID and ContentUUID. https://pyrekordbox.readthedocs.io/en/latest/formats/db6.html
- FAQ `#faq-43270` (troubleshooting): with 50 or more missing files, a "Copying music files" dialog appears at startup. https://rekordbox.com/en/support/faq/trouble-shooting-6/

## 2. Ways to point rekordbox at the new path, and what each keeps

Answer: see the table. Official sources list Relocate and Auto Relocate and say nothing about what is kept. Rekordbox 6 documents no "relocate by XML". The XML route is a re-import (a new Collection row), so it is a different mechanism.
Confidence: confirmed (official source) that the two methods exist; "not found" for what they keep.

| method | bulk or one at a time | what it keeps (cue points, beat grid, My Tags, play count, date added) | confidence |
|---|---|---|---|
| Relocate (right-click a [!] track, or Missing File Manager > Relocate) | One or several selected; with several selected, "all selected tracks" go to the first track's file path (manual), so it only suits files in one folder. After one relocate the app asks whether to find other missing files using that track's location (app string). | Not stated by any official source. App function names `modifyContentFilePath` / `relocateTrack_MasterDB` suggest the same row is edited in place (inference). Third-party tool says cues, beat grids and playlists stay attached. My Tags, play count, date added: not found. | cue/grid/playlists: likely (code or community source); My Tags, play count, date added: not found |
| Auto Relocate (Preferences > Advanced > Database > Auto Relocate Search Folders, then File > Display All Missing Files > Auto Relocate, or right-click) | Bulk, any number of selected or all missing tracks | Not stated officially. Match rule (name, size, other) not documented; community and third-party tools describe matching by file name. Files found are removed from the missing list. | exists: confirmed (official source); what it keeps and match rule: not found |
| Relocate after a file extension change | Not possible: FAQ says Relocate and Auto Relocate cannot be used for that case; the files must be re-imported and earlier waveform/time/cue data "cannot be used as is" | Loses analysis data from before the change (official) | confirmed (official source) |
| Re-import by rekordbox xml (edit `Location` in an XML export, drag tracks from the rekordbox xml tree into Collection) | Bulk (whole file) | Third-party tool (rekordbox-repair) claims the repaired XML keeps "original cue points and loops" and playlists, but tells you to delete broken tracks from the Collection first, which implies import adds new rows rather than updating old ones. Date added, play count, My Tags: not found. | likely (code or community source); unverified |
| Remove from Collection, then re-add the file | One or several | Per-track data stored in the removed row goes with it; the manual says removal keeps the file on disk. Whether history/play count survive: not found. | confirmed (official source) that the row is removed; kept data: not found |
| Edit `djmdContent.FolderPath` in master.db directly (third-party tool, rekordbox closed) | Bulk | Third party says cues, beat grids and playlists stay attached since the same row is edited. Not supported by AlphaTheta. | likely (code or community source) |

Sources:
- Manual "Relocate automatically" and "Relocate manually" pages (22-24 of the 6.6.5 manual): https://cdn.rekordbox.com/files/20221004201925/rekordbox6.6.5_manual_EN.pdf
- FAQ on extension change: https://rekordbox.com/en/support/faq/v6/#faq-48437
- App strings: "Would you like rekordbox to find other missing file using the location of this track ?"; symbols `MissingFileTable::relocateSelectedFiles`, `modifyContentFilePath`, `replaceAllContentPath`, `relocateTrack_MasterDB`, `relocateSharedTrack_MasterDB` (app executable named above).
- rekordbox-repair (third party): https://github.com/edkennard/rekordbox-repair
- rekordbox library fixer (third party; writes master.db): https://github.com/koraysels/rekordbox-library-fixer
- Official FAQ `#faq-q600162` has no notes on what is kept or lost: https://rekordbox.com/en/support/faq/v6/#faq-q600162

## 3. Can relocation be done in bulk from old-path/new-path pairs?

Answer: No such feature found in rekordbox 6. No import of a mapping list, no command line, no script hook. Closest official options: Auto Relocate over search folders, multi-select Relocate to one folder, and the "find other missing files from this location" prompt. Pairs would have to be applied by editing Location in an XML export (re-import, see table) or by editing master.db directly (unsupported).
Confidence: not found (absence of evidence in the manual, FAQ and app strings; not a negative proof).

- Manual: the only bulk relocate options are Auto Relocate and multi-select Relocate to the first track's path. 6.6.5 manual link above.
- Community report (lower trust): mass relocate works only if the folder structure is unchanged. Forum, summarized from search results; the page itself returned 403, so unread: https://community.pioneerdj.com/hc/en-us/community/posts/22977097936025/comments/22994365811865
- rekordbox 7: no official release note found adding a batch/pairs relocate (7.0.5-7.1.4 notes page checked: https://rekordbox.com/en/support/releasenote/page/3). A third-party README mentions a "Relocate All" tool in rekordbox; its version was not established.
- Release note: 6.7.3 fixed "not all missing files were displayed" in Display All Missing Files (so use 6.8.7, which includes the fix). https://rekordbox.com/en/support/releasenote/page/5

## 4. Deleted files: removing the dead entry, and in bulk

Answer: Auto Relocate leaves files it cannot find in the Missing File Manager list; there, click [Delete] to remove the track from the Collection. A track can also be removed with Delete key or right-click > Remove from Collection, which does not delete the music file. Bulk: the manual says tracks can be selected together for Relocate and Auto Relocate; multi-select for Delete is not documented but the Collection list accepts multi-selection for Remove (confirm: "Are you sure you want to remove the selected track(s) from your Collection?"). Whether removal also drops the track from playlists is not stated; the removal confirmation string refers to synced devices only. Removed rows keep nothing in the Collection; history of the track was not checked.
Confidence: confirmed (official source) for the removal paths; not found for bulk Delete in the Missing File Manager and for playlist effects.

- Manual "Relocate automatically" step 4: if a file "has been deleted from your computer, it remains on the list. In that case, click [Delete] to remove it from [Collection]." 6.6.5 manual.
- Manual "Removing a track from [Collection]": the music file is not deleted from the computer; Delete key or right-click Remove from Collection.
- FAQ `#faq-43270`: "If a music file has already been deleted, the missing file will be removed from the collection" via the Missing File Manager. https://rekordbox.com/en/support/faq/trouble-shooting-6/
- App strings: "Are you sure you want to remove the selected track(s) from your Collection?" and "Track(s) will be removed from the Collections of all synced devices."
- Third party: the XML route cannot remove entries ("an XML import can't remove entries", rekordbox library fixer), so cleaning means the in-app Delete or editing master.db.

## 5. Path only, or anything inside the file?

Answer: Everything found says the path. The collection row (djmdContent) stores the full path, file name, file size, an internal ID, a UUID and an `rb_file_id`; no content-hash or checksum column appears in pyrekordbox's schema or in the SQL select lists inside the 6.8.7 executable. Relocate and Auto Relocate need a user-supplied location or search folders; the rule Auto Relocate uses to recognise a file is not documented. Tags and analysis data inside the file are not used as the identity of a Collection row as far as sources show; this is an absence of evidence, not proof.
Confidence: likely (code or community source) for path-based identity; not found for Auto Relocate's match rule.

- pyrekordbox djmdContent: FolderPath ("The full path of the file"), FileNameL, FileSize, rb_file_id, UUID, OrgFolderPath; no checksum column. https://pyrekordbox.readthedocs.io/en/latest/formats/db6.html
- App executable (6.8.7) embeds `select ID, FolderPath, FileNameL, Title, ... FileSize, ... ContentLink, ... rb_file_id, ... UUID from djmdContent ...`; none of the listed columns is a hash.
- XML import: app string "This track already exists in the current collection." (`ImportXmlTrackAlert`); the matching rule is not documented. Not found.
- rekordbox 7 differences: not found. Any claim here would be a guess; the 7.x database layout and relocate dialog were not checked against official text.

## Where sources disagree

- The FAQ line "Relocate and Auto Relocate also cannot be used when the music files are listed as Missing Files" (extension-change entry `#faq-48437`) sits oddly beside the rest of the FAQ and manual, which use Relocate precisely for Missing Files. Read narrowly: after an extension change the old row cannot be relocated to the new-extension file. Not resolved by an official source.
- Third-party tools claim cues, grids and playlists survive path edits; the official manual and FAQ are silent. Treat as unconfirmed until the hands-on checks below pass.
- The manual retrieved is 6.6.5; 6.8.7 may differ. The 6.8.7 app's strings match the manual's wording for the missing-file flow.

## Needs a hands-on check in rekordbox

Setup for every test: back up the rekordbox library first, use a throwaway MP3 never in a real playlist, import it, analyze it, set one hot cue and one memory cue, add a My Tag, put it in a test playlist, play it once past the play-count threshold, and note Date Added.

1. **Rename in Finder, then Relocate.** Rename the file, confirm [!] appears, right-click > Relocate and pick the renamed file. Check: cues, grid, My Tag, play count, Date Added, playlist membership. Also check the same row is reused (track count in Collection unchanged).
2. **Move to another folder, then Auto Relocate.** Add the new folder under Auto Relocate Search Folders, run it. Check the same items. Also try with the file renamed as well as moved, to see whether the match rule is by file name.
3. **Multi-select Relocate.** Move two throwaway files with different names to one folder, select both, Relocate, pick one. Note what the second track gets (the manual says the first track's path, which suggests the same file name is not required).
4. **Delete the file, then Missing File Manager > Delete, with two tracks selected.** Check if multi-select Delete works and whether the track disappears from the test playlist and from history.
5. **XML re-import.** Export the collection to XML, edit one track's `Location` to a moved file, import via rekordbox xml tree, drag it to Collection without deleting the old row. Check for a duplicate row, and compare cues/My Tag/play count/Date Added on the new row.
6. **Extension change.** Convert the file to a new extension, then try Relocate on the old row. Confirm the FAQ claim (it cannot be used) and that analysis data is lost.
7. **Same bytes, new path, re-add.** Copy the file elsewhere, drag it into Collection while the original still exists. Check whether rekordbox says "This file is already in the collection" (path vs content check) or creates a second row.
8. **rekordbox 7 comparison** (only if a rekordbox 7 install is available): repeat tests 1 and 3 and look for a "Relocate All" button.
