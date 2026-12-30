# A Content hash covers the audio only

A Track's Content hash is worked out from its audio and nothing else, in every format crater tags. A tag edit, new album art, a rename or a move does not change it. The hash has three uses: carrying rille's Confirmed keys over once (ADR 0004), finding Duplicates, and letting a Deletion record recognise a file that comes back. The plan until now, a SHA256 of the whole file, serves none of them well, because crater writes tags into files and every tag write would change the hash.

rille's hashing code moves into crater. It already ignores tags for MP3 and for a FLAC that has a stored checksum; the other two cases change:

- **MP3**: SHA256 of the bytes between the ID3v2 block and the ID3v1 block. Unchanged from rille.
- **FLAC**: the checksum of the decoded audio that the encoder stored in the stream header. Unchanged from rille.
- **FLAC with no stored checksum**: SHA256 of the bytes after the metadata blocks. rille hashed the whole file.
- **AIFF**: SHA256 of the sound chunk. rille hashed the whole file.

An MP3 whose ID3v2 size runs past the end of the file gets no hash and is reported as unreadable. In rille every such file hashed zero bytes, so they all got the same value.

Every stored value starts with a prefix naming the scheme that made it. rille's `mp3-sha256:` and `flac-md5:` are kept, and each of the two new schemes gets its own; their names are left to the spec. A Deletion record's hash outlives its file and cannot be worked out again, so the prefix is what lets a later scheme sit beside this one.

The hash is computed at scan, when a Track is registered, and again when the file's size or modified time differs from crater's record. If the value then differs, crater stores the new one and reports the Track once. The Track keeps its row, its Confirmed key and its places in Playlists.

A Content hash is not unique across Tracks, so the unique constraint on its column is dropped. Two Tracks with the same one are an exact Duplicate; two Tracks of the same Recording in the same file format are a likely Duplicate. The same Recording kept in two formats, such as an MP3 beside a FLAC, is not a Duplicate. A Deletion record recognises a returning file by its Content hash or by its Recording, in any format. Those two matches are flags and never block a Keep; a name clash at Keep still stops that file (ADR 0003).

rille's Confirmed keys are matched by Content hash first. Its MP3 values, and its FLAC values that came from a stored checksum, equal crater's, so those keys carry over whatever was re-tagged since. Its values for AIFF and for FLAC with no stored checksum no longer match. A key still unmatched goes to the Track at the path rille recorded, if the file's length is within 1 second of the length rille measured; these are shown as their own labelled group in the reviewed batch. Everything left is listed and never guessed at.

Two limits are known. A FLAC with no stored checksum never matches a copy of the same audio that has one, though the two are still a likely Duplicate. And a tool that adds or removes an APEv2 or Lyrics3 block changes an MP3's hash with the audio untouched.

## Considered Options

- **A plain SHA256 of the whole file** (the plan in ROADMAP.md): rejected because it changes at every tag write, cannot recognise a re-tagged copy, and matches none of rille's MP3 or FLAC values.
- **rille's scheme as it stands**: rejected because an AIFF, or a FLAC with no stored checksum, changes its hash when it is re-tagged.
- **Decode a FLAC that has no stored checksum, to compute the missing one**: it would match a copy that has a checksum. Rejected because it puts an audio decoder in the scan and is slower than reading bytes.
- **Also skip APEv2 and Lyrics3 blocks in an MP3**: rejected because crater and rekordbox write ID3 only, and the MP3s that carry such a block would stop matching rille's values.
