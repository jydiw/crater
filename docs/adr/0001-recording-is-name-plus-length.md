# A Recording is name plus length; edits never inherit the original's release

A file is matched to a Recording by its name and its length together, and its Earliest release is searched only among Releases that carry that Recording. We chose this over giving every edit of a mix one shared history because shorter edits usually carry their own name ("radio edit"), and when they do not, a different length is still different audio that came out on a different date. The cost is accepted: a 7:34 album edit named "Armin van Buuren remix" dates to its own 2009 release, not to the 2002 single that carries the 10:20 version.

## Considered Options

- **Mix-level history**: every recording of the same remix shares the earliest release found across all of them. Rejected because it stamps the 2002 single's date, label and catalog number onto audio that was never on that single.
- **Pinning any Release by ID**: letting the user pin a Release that does not carry the Recording. Rejected for the same reason; a Pinned release must carry the Recording.
