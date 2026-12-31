# crater

A tagging and library tool for one DJ's music collection. This glossary fixes the words used when deciding what a file is and which release its tags describe.

## Language

### What a file is

**Track**:
One audio file crater has registered, in the Inbox or the Library.
_Avoid_: Song, entry

**Recording**:
One specific piece of audio, recognised by its name and its length together. Two files with the same name but different lengths are different Recordings; a shorter edit is never the same Recording as the full-length one.
_Avoid_: Version, edit, mix (as a synonym), unique entry

**Content hash**:
A value worked out from a Track's audio alone. Two Tracks with the same Content hash hold the same audio, whatever their tags or names say.
_Avoid_: Checksum, file hash, fingerprint (that word is AcoustID's)

**Duplicate**:
A Track that has the same Content hash as another (an exact Duplicate), or is the same Recording in the same file format as another (a likely Duplicate). The same Recording kept in two formats, such as an MP3 beside a FLAC, is not a Duplicate.

### Entering

**Inbox**:
The one folder where new files wait until each is kept or deleted.
_Avoid_: Staging, drop folder, unstaged

**Library**:
Every Track that is not in the Inbox.
_Avoid_: Collection, store

**Tagged**:
A Track whose tags the user has approved in a review, even when the review changed nothing. A Track is Untagged until then.
_Avoid_: Processed, staged, cleaned

**Keep**:
To move a Track's file out of the Inbox into the Library, under a name built from its tags. Every Inbox Track ends kept or deleted.
_Avoid_: File (as a verb), ingest, import, shelve

**Acquired date**:
The day the owner downloaded a Track's file. It is known to the day, to the quarter only, or not at all.
_Avoid_: Date added (rekordbox's word for the day it imported a file), creation date, import date

### Where tags come from

**Release**:
One published issue of one or more Recordings, with its own date, label, catalog number and format.
_Avoid_: Album (an album is one kind of Release)

**Release group**:
Every issue of one single, EP, album or compilation taken together: vinyl, CD, digital and reissues.
_Avoid_: Album (when the issues differ), edition

**Earliest release**:
The earliest-dated Release that is official (not a promo or bootleg) and carries a given Recording, in any format. DJ-mix and compilation Releases count only when no single, EP or album carries the Recording.
_Avoid_: Original release, first pressing

**Pinned release**:
A Release the user chose for a Track from those that carry its Recording, which supplies its tags in place of the Earliest release until the pin is cleared. Several Tracks can share one Pinned release; that is how an album or compilation is kept together.
_Avoid_: Acquired release, album mode, single mode, override

**Reissue**:
A Track whose own title or album names it a remaster, reissue, re-release or anniversary edition. A Reissue takes its tags only from a Pinned release, never from the Earliest release.
_Avoid_: Remaster (as the general word)

**Catalog number**:
The identifier a label prints on a Release, such as ANJ-014.
_Avoid_: Cat no, release number

**Source**:
An external catalogue that supplies tag values, such as MusicBrainz or Deezer.
_Avoid_: Provider, distributor

**Matched**:
A Track that a Source has recognised as a Recording. Matched and Tagged are separate facts: a Track whose tags were approved as they were is Tagged and not Matched.
_Avoid_: Identified, found, looked up, auto-tagged

**Distributor stamp**:
Unwanted text left in a Track's comment by whoever passed the file along, such as a promo pool, a download blog or a release group: a web address, or a group name such as "GAF".
_Avoid_: Distributor information, watermark, junk

**Store mark**:
Text left in a Track's comment by the shop it was bought from, such as "Visit https://artist.bandcamp.com". A Store mark is wanted; it is never a Distributor stamp.
_Avoid_: Distributor stamp (for shop text), purchase note

**House style**:
crater's own spelling rules applied on top of what a Source supplies: the mix descriptor in a title is capitalised ("Armin van Buuren Remix", "Radio Edit"), and artist names stay as credited.
_Avoid_: Normalisation, as printed

### Browsing

**Facet**:
One dimension the Library is sliced by, whose values many Tracks share, such as genre, key or energy. A title is not a Facet.
_Avoid_: Axis, tag axis, trait, My Tag (outside rekordbox's own menus)

**Genre**:
A name for a kind of music that a Track carries; a Track can carry several. A Genre can sit under any number of broader Genres, and browsing a Genre shows the Tracks that carry it or any Genre under it.
_Avoid_: Style, genre family, coarse or fine genre. "Subgenre" only as a relative word: Psy-Trance is a subgenre of Trance.

### Keying

**Detector**:
A program that works out a Track's key from its audio.

**Key estimate**:
The key a Detector gives for a Track. It stays in crater and is never written to the file.
_Avoid_: Guess, vote, suggestion

**Confirmed key**:
A key the user has approved by ear. Only a Confirmed key is written to the file.
_Avoid_: Ground truth, manual key

### Playing

**Playlist**:
An ordered set of Tracks built for playing and exported to DJ software.
_Avoid_: Using "playlist" for a batch of files being tagged together

**Imported playlist**:
A playlist that belongs to DJ software and is shown in crater. Copying or editing one makes a new Playlist from it and leaves the original unchanged.
_Avoid_: Legacy playlist, synced playlist

**Playlist folder**:
A named group of Playlists and other Playlist folders. It never holds Tracks directly.
_Avoid_: Crate, group

**Smart playlist**:
A saved rule that DJ software evaluates to list the Tracks that match it, such as rekordbox's Intelligent Playlist. It has no order of its own and is never a Playlist.
_Avoid_: Intelligent playlist (outside rekordbox's own menus), dynamic playlist, filter

**Unplaced**:
A Library Track that is in no Playlist. A Track in at least one Playlist is Placed. An Imported playlist never makes a Track Placed.
_Avoid_: Lost, unsorted, loose, orphan

### Curating

**Marked**:
A Track the user has chosen to Delete and has not yet confirmed. Nothing has happened to its file.
_Avoid_: Flagged, queued, trashed

**Delete**:
To move a Track's file to the Trash and drop the Track from crater and from every Playlist it is in, leaving a Deletion record. A Delete can be undone until the Trash is emptied. Forgetting a Track only drops it from crater: the file stays where it is and no Deletion record is kept.
_Avoid_: Remove, cull (as the action), prune

**Deletion record**:
What crater keeps about a deleted Track: enough to recognise the same Recording if it is acquired again, and to undo the Delete while its file is still in the Trash.
_Avoid_: Tombstone, blacklist, soft delete
