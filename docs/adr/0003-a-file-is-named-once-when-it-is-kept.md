# A file is named once, when it is kept

crater gives a Track's file its name in the same move that keeps it: `Artist - Title`, built from the tags the user approved, inside a folder named for the quarter of the file's acquired date. After that crater does not rename or move the file again, even when a tag is corrected, so a name can fall behind its tags. We chose this because Keep is the one moment a rename is free: the file is moving anyway, its tags are approved, and no other app holds its path yet. Any later rename breaks the path rekordbox holds until the user repairs it there by hand.

The name format, the folder format and the folder that kept files land in are settings. A changed setting applies to files kept after the change. Bringing files already in the Library to the current format is a separate operation that is not scheduled.

Two files that would get the same name are not both kept: Keep stops for that file and reports the pair as a likely duplicate.

## Considered Options

- **Never rename**: the file keeps the name it arrived with. Rejected because arriving names follow no pattern, and a readable name is free at Keep. macOS search already finds files by their tags, so this was a close call.
- **Rename whenever a tag changes**: the name always matches the tags. Rejected because every tag fix would change a path rekordbox holds, and rekordbox shows the track as missing until the user runs Auto Relocate.
- **Name every file by its content hash in one flat folder** (the store parked since the first design): ruled out for good. A file cannot carry both names, and a hash name is unreadable everywhere outside crater. Finding duplicates, checking for damage and matching a loose file to its Track all work from a hash kept in the database. A hash of the whole file would also change on every tag write.
- **Add a number to a clashing name**: rejected because a clash is nearly always a duplicate, and a numbered name hides it.
