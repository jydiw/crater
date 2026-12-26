# How music library managers separate the in-app view from the folders on disk, and what changing the folders costs

Question: does the folder layout matter once the app does the browsing, and what would a later bulk rename or move cost? Researched 2026-12-26. Terms (Track, Inbox, Library, Keep) are from `CONTEXT.md`; the one-move rule is `docs/adr/0002-a-file-is-moved-once-out-of-the-inbox.md`.

Summary:
- All five apps keep their own view (or none) and treat the on-disk layout as a separate, optional step. beets, Picard, Apple Music, MediaMonkey and Lexicon can all move and rename files from tags.
- The layout still matters to anything that holds a path: the app's own database, other DJ software, playlist files. A move made by the app updates its own record. A move made outside it leaves a missing file to be found again.
- The layout can reach into browsing through path-based filters: beets `path:` queries and Lexicon's Location smartlist rule.
- A rename or move inside one APFS volume kept the file number in a test; a move to another volume did not.
- Google does not document whether a local rename in a mirrored folder syncs as a rename or as delete plus upload.

## 1 to 4. The five apps

### Who owns the layout

| app | owns the layout? | layout defined by | applied again when | preview / undo for a bulk move |
|---|---|---|---|---|
| beets | user picks: copy (default), move, link or leave | path templates built from tags | on `beet move`; also after `modify` and `update` by default settings | `-p` preview; no undo documented |
| MusicBrainz Picard | user picks: rename and move are separate options | a file naming script | each save | examples only; no undo documented |
| Apple Music | user picks: "Keep Media folder organized" | fixed: album and artist folders | when information changes | none documented |
| MediaMonkey | user picks: manual, or background rule (Gold) | masks built from tags | manual command; or on add, scan and edit | preview; "There is no undo!" |
| Lexicon | leaves files alone until told | subfolder and filename patterns | command, or marking an incoming track done | no preview or undo documented for moves |

Sources are in the per-app bullets below.

### beets

- `beet import` copies files into the library directory by default (`copy: yes`); `move`, `link`, `hardlink` and `reflink` are alternatives. [config reference](https://beets.readthedocs.io/en/stable/reference/config.html)
- Layout is the `paths:` config, for example `$albumartist/$album%aunique{}/$track $title`. [config reference](https://beets.readthedocs.io/en/stable/reference/config.html), [path formats](https://beets.readthedocs.io/en/stable/reference/pathformat.html)
- `beet move` renames matching items into the current layout. `-p` lists the moves without making them; `-t` asks before each one. No undo command is documented on that page. [CLI reference](https://beets.readthedocs.io/en/stable/reference/cli.html#move)
- `beet update` renames files to match changed tags unless `-M` is given. [CLI reference](https://beets.readthedocs.io/en/stable/reference/cli.html#update)
- `modify` moves by default when the import settings copy or move. [`should_move`](https://github.com/beetbox/beets/blob/master/beets/ui/__init__.py)
- A destination that already exists gets a modified, unique name. [`Item.move_file`](https://github.com/beetbox/beets/blob/master/beets/library/models.py)
- Reference: a database row per item with a `path`, stored relative to the music directory when the file is inside it. A move by beets rewrites the path. [`pathutils.py`](https://github.com/beetbox/beets/blob/master/beets/dbcore/pathutils.py), [`models.py`](https://github.com/beetbox/beets/blob/master/beets/library/models.py)
- Moved outside beets: `beet update` reports the item as deleted and **removes it from the database**. [`update.py`](https://github.com/beetbox/beets/blob/master/beets/ui/commands/update.py)
- The FAQ's options after an outside move are: move the files back, delete the database and re-import, or edit the SQLite file by hand. [FAQ](https://beets.readthedocs.io/en/stable/faq.html)
- Queries run on database fields, so grouping does not need folders; `path:` queries are the exception. [query reference](https://beets.readthedocs.io/en/stable/reference/query.html)
- M3U files written elsewhere hold paths. The `playlist` plugin rewrites them on a move only with `auto: yes` (default `no`). [playlist plugin](https://beets.readthedocs.io/en/stable/plugins/playlist.html)

### MusicBrainz Picard

- "Rename files" and "Move files" are independent options. Both use one naming script: the part up to the last `/` is the folder, the rest the filename. [File Naming Options](https://picard-docs.musicbrainz.org/en/v3.0/config/options_filerenaming.html)
- They act when files are saved. The options screen shows before/after examples for up to 10 files. [File Naming Options](https://picard-docs.musicbrainz.org/en/v3.0/config/options_filerenaming.html)
- Save can also move extra files (art, cue sheets) and delete emptied folders. [same page](https://picard-docs.musicbrainz.org/en/v3.0/config/options_filerenaming.html)
- Unless overwrite is on, a name collision gets another available name. [`file.py`](https://github.com/metabrainz/picard/blob/master/picard/file.py)
- The docs read describe no persistent library database. Sessions can be saved and hold absolute file paths. [Sessions](https://picard-docs.musicbrainz.org/en/v3.0/usage/sessions.html)
- While a file is loaded, Picard records its inode, size, modification time and a partial hash to notice outside changes; a mismatch is logged as a warning. [`FileIdentity` in `file.py`](https://github.com/metabrainz/picard/blob/master/picard/file.py)

### Apple Music

- "Keep Media folder organized" moves imported music into folders for album and artist. A separate setting controls whether added files are copied into the Media folder at all. [Files settings](https://support.apple.com/guide/music/mus0f5accea/mac)
- "By default, changing information for an item in Music also changes the file's name on your hard disk." Deselecting "Keep Media folder organized" stops it. [Change song information](https://support.apple.com/guide/music/change-song-and-cd-information-mus2561f46f8/mac)
- No user-defined folder template, preview or undo appears on those pages.
- Changing the Media folder location affects new imports only. "Consolidate files" copies into the folder and leaves the originals where they were. [Where music files are stored](https://support.apple.com/guide/music/mus69248042d/mac)
- Reference: the iTunesLibrary framework exposes a `location` URL and a `persistentID` for each item. [location](https://developer.apple.com/documentation/ituneslibrary/itlibmediaitem/location), [persistentID](https://developer.apple.com/documentation/ituneslibrary/itlibmediaentity/persistentid) How the library stores the file reference internally is not documented.
- A file Music cannot find gets an exclamation point and cannot be played or synced. The user clicks Locate; Music may then offer "Find Files" for other missing songs from that location. [Missing songs](https://support.apple.com/en-us/118287)
- Smart Playlists are rules such as genre, favorite or year, updated as items change. [Smart Playlists](https://support.apple.com/guide/music/create-edit-and-delete-smart-playlists-mus1712973f4/mac)

### MediaMonkey (Windows; MediaMonkey 5 help)

- The Library "has links to the files". Move or rename inside MediaMonkey or it "will lose the connection". [Organizing Files and Folders](https://www.mediamonkey.com/wiki/WebHelp:Changing_Filenames/5.0)
- "Auto-Organize Files" moves or copies by a mask built from tags. It lists every new path first, lets you edit or untick rows, and warns **"There is no undo!"** Duplicate target paths get a number appended. [same page](https://www.mediamonkey.com/wiki/WebHelp:Changing_Filenames/5.0)
- Background Auto-Organize (Gold) runs when a file is added or edited, and optionally during scans. A new rule does not move files already in the Library until you run the manual command. [same page](https://www.mediamonkey.com/wiki/WebHelp:Changing_Filenames/5.0)
- Drag-and-drop moves inside the app update the Library. [same page](https://www.mediamonkey.com/wiki/WebHelp:Changing_Filenames/5.0)
- Moved outside: Folder Monitoring updates the location if the new folder is monitored. Otherwise "Locate Moved/Missing Files" (Gold) matches on file size and timestamps, or on length, artist, album and title, and asks before updating. [Adding Existing Files](https://www.mediamonkey.com/wiki/WebHelp:Adding_Existing_Files_to_the_Library/5.0)
- Drives are tracked by drive ID, not letter; a swapped drive has to be re-assigned. [same page](https://www.mediamonkey.com/wiki/WebHelp:Adding_Existing_Files_to_the_Library/5.0)
- AutoPlaylists are criteria over tags and follow tag edits. [Using AutoPlaylists](https://www.mediamonkey.com/wiki/WebHelp:Using_AutoPlaylists/5.0)

### Lexicon

- Two ways to move and rename, both on the Ultimate plan: "Move/Rename files" (one chosen folder, no subfolders) and target-folder patterns applied from the Incoming page. "Both methods keep your tracks working in Lexicon and your playlists intact." [Moving & Renaming Files](https://www.lexicondj.com/manual/moving-and-renaming-f-iles)
- Up to three subfolder levels and a filename pattern such as `%artist% - %title%`; the move happens when an incoming track is marked done. [Watch Folder & Incoming Tracks](https://www.lexicondj.com/manual/watch-folder-and-incoming-tracks)
- After moving, Lexicon says to Full Sync to the DJ app, because a partial sync leaves the old-location tracks behind. [Moving & Renaming Files](https://www.lexicondj.com/manual/moving-and-renaming-f-iles) A Full Sync also removes from the DJ app every track and playlist that is not in Lexicon. [Sync](https://www.lexicondj.com/manual/sync)
- Undo History covers edits, cleanups and deletes for 60 minutes or until restart. File moves are not in its list. [Undo History](https://www.lexicondj.com/manual/undo-history)
- Reference: an integer track id and a location. A location can exist only once; the API can repoint a track without touching the file. A normalised form of the location "is the basis of unique tracks in Lexicon". [API spec](https://www.lexicondj.com/developer/api-docs.yaml)
- Moved outside: the track shows as missing. Relocating several tracks searches a chosen folder for matching filenames. "Find Lost Tracks" replaces one folder prefix with another for all matching tracks, and can back up first. [Find Lost Tracks](https://www.lexicondj.com/manual/find-lost-tracks)
- Smartlists can use a **Location** rule that matches the full path, folders included. Rekordbox and Serato have no such rule, so such a list syncs to them as a normal playlist. [Smartlists](https://www.lexicondj.com/manual/smartlists)

## 5. APFS: does the file number survive a move?

- `rename(2)` renames the link and requires both names to be on the same file system. Source: `man 2 rename` on macOS.
- Across file systems `mv` is documented as equivalent to remove destination, `cp -pRP`, remove source. Source: `man mv` on macOS.
- Tested on macOS 27.2 with a scratch file and a scratch APFS disk image:

| operation | file number | creation time | modification time |
|---|---|---|---|
| rename in the same folder | same | same | same |
| move to another folder, same volume | same | same | same |
| `mv` to another APFS volume | **new** | same | same |

- Apple says the file number (`fileIdentifierKey`) is not stable on all file systems or across all mounts and should not be persisted. [fileIdentifierKey](https://developer.apple.com/documentation/foundation/urlresourcekey/fileidentifierkey)
- `fileResourceIdentifierKey` is not persistent across restarts. [fileResourceIdentifierKey](https://developer.apple.com/documentation/foundation/urlresourcekey/fileresourceidentifierkey)
- `documentIdentifierKey` persists across moves on a volume and across restarts, is not copied with the file, and is not supported on all volumes. [documentIdentifierKey](https://developer.apple.com/documentation/foundation/urlresourcekey/documentidentifierkey)
- A bookmark "usually continues to work if the user moves or renames the resource". [NSURL](https://developer.apple.com/documentation/foundation/nsurl)

## 6. Google Drive for desktop, mirror mode

- Mirrored files are stored both on the computer and in the cloud, and changes on one device reflect everywhere. [Stream & mirror](https://support.google.com/drive/answer/13401938)
- "If you edit, delete, or move a file in one location, the same change happens in the other location." [Learning Center](https://support.google.com/a/users/answer/13022292)
- **Not documented:** whether a local rename or move is sent as a rename/move (same Drive file, nothing uploaded) or as delete plus upload. None of the pages read says.
- **Not documented:** whether Drive keeps the local file number. The rename itself is an ordinary file system rename (item 5); what Drive does to the local file afterwards is not stated.
- If the whole synced folder is moved or renamed, Drive asks you to Locate it. [Fix problems](https://support.google.com/drive/answer/2565956)
- Files deleted through Drive for desktop go to Drive's trash and are permanently deleted after 30 days. [Admin help](https://knowledge.workspace.google.com/admin/drive/set-up-drive-for-desktop-for-your-organization)

## 7. rekordbox

Already tested and written up in `docs/research/rekordbox-file-moves.md`: a renamed or moved file shows as missing and cannot be played until fixed; the fix is Relocate or Auto Relocate; rekordbox 6 has no import of old-path/new-path pairs; identity appears to be the stored path (that file rates this "likely", not confirmed). What each relocate method keeps is not stated by official sources; see that file's table and hands-on checks before relying on it for a bulk move.

## What this means for crater

Shared patterns:
- The database row, not the folder, is what the app's views and ordinary playlists hang on. Folders matter to browsing only through path-based rules (beets `path:`, Lexicon Location).
- beets, MediaMonkey and Lexicon are documented to update their stored path when they move a file; Apple's internal handling is not documented, and Picard has no library record to update. None of the pages read describes identifying a library file by content hash.
- Recovery after an outside move is weaker than a move by the app: path replacement or filename matching (Lexicon), size/timestamp or tag matching (MediaMonkey), manual Locate (Apple), no in-app repair (beets).
- Automatic reorganising on tag edit exists (Apple by default, MediaMonkey when enabled, beets on `modify`/`update` by default), so a tag correction can change a path.

Costs of changing the folder scheme later:
- **Every stored absolute path must change with the files.** crater stores absolute paths (`CLAUDE.md`); beets shows what happens when record and file disagree (the row is dropped by `update`).
- **Every outside holder of a path breaks:** rekordbox shows the tracks missing (item 7); M3U files need rewriting (beets playlist plugin). Lexicon's answer for DJ apps is a Full Sync, which also removes DJ-app content Lexicon does not know about.
- **Undo is not provided:** none of the five documents an undo for a bulk move, and MediaMonkey says there is none. ADR 0002 makes the Keep move undoable and leaves later reorganising as a separate question.
- **Collisions:** a new scheme can map two files to one name. beets, Picard and MediaMonkey each handle this by altering the name.
- **Companions and empty folders:** art or cue files beside the audio and emptied folders need handling (Picard and MediaMonkey have options for both).
- **Same volume versus another:** within one volume the file number and dates stayed; to another volume the move is copy then delete and the file number changes.
- **Google Drive:** whether a few thousand renames re-upload the files is unknown from Google's documentation.

## Not verified

- Whether Google Drive for desktop (mirror mode) syncs a local rename or move as a rename/move or as delete plus upload.
- Whether Google Drive keeps the local file's number after syncing a rename, or a rename made on another device.
- The inode result is one test on one macOS version, on the internal volume and a disk image, not inside a Google Drive folder and not onto a physical external drive. Apple text promising that a same-volume rename keeps the file number was not found.
- How Apple Music stores file references internally, and whether `persistentID` or playlist membership survives a move made outside the app.
- Whether Apple Music reorganizes existing files when "Keep Media folder organized" is switched on later, and whether Smart Playlists can filter on a file's location.
- Any undo for a bulk move in beets, Picard, Apple Music or Lexicon: none found in the pages read, which is not proof of absence.
- Whether Lexicon previews a bulk move, how it handles a filename collision, and whether cue points survive Relocate.
- MediaMonkey's database schema, and whether AutoPlaylists can filter on file path. The help read is for version 5, not checked against the current release.
- Apps were not run; everything about them comes from documentation and source code (beets and Picard at their `master` branches, which may be ahead of the latest release).
