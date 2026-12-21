# A file is moved once, out of the Inbox

crater moves a Track's file exactly once: out of the Inbox into the Library, when the user keeps it. The move is made on the user's command, is recorded, and can be undone. We chose this over "files are never moved or renamed", crater's first design principle until 2026-12-21, because the user wants the filesystem to show which new files are still undecided, and one folder boundary shows that with one move. The cost is accepted: crater now changes a file's path, so it must not let any other app hold a path that is about to change. It does that by keeping an Inbox Track out of Playlists and exports until it is kept.

A file already in the Library is not moved by this decision. Whether crater renames files or reorganises folders is a separate question.

## Considered Options

- **Never move a file**: the Inbox is a mark in crater's database and every file stays where it landed. Rejected because nothing outside the app would show which files are undecided.
- **A folder per status**: one folder each for new, looked up, tagged and kept. Rejected because every boundary is another move, and one status line mixes two separate facts: where a file is and how far its tags are.
- **The user moves the file by hand and crater finds it again**: rejected because crater shows a missing file until it finds the new path, and finding it depends on a content hash that is not settled yet.
