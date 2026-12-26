# What DJ and music-library tools call a hand-entered track description

Researched 2026-12-21. Question: what word do DJ and music-library tools use for a description a person adds to a track by hand (how it sounds, where it fits in a set), and how is it structured?

## Summary
- **No product read here calls it "Trait".** The word that recurs is **"tag"** ("My Tag", "Custom Tags", "tags"), even where "tag" also means file metadata.
- Grouped words: rekordbox, Lexicon and One Tagger put words inside named categories. Roon and Mixo use user-created tags.
- Numbers: energy is a scale (Lexicon 0 to 10, Mixed In Key 1 to 10); rating is stars.
- Elsewhere the word goes into a repurposed field: Comment, Grouping, colour (Serato, Mixxx, djay, Engine DJ, Traktor; an inference from their field lists).
- "Mood" is a standard ID3v2.4 frame (TMOO), separate from "Genre" and "Content group description" (TIT1).

## By product
| Product | Its word | How it is structured | Confidence | Source |
|---|---|---|---|---|
| rekordbox | "My Tag" (each a "tag", grouped under a "Category name"); also "Rating", "Color", "Comments" | Renameable categories holding renameable words, ticked per track, several at once; "Color" is eight colours, each with an editable comment. Manual says tags describe the track's "features" | Confirmed (7.0.0 manual) | https://cdn.rekordbox.com/files/20240509141437/rekordbox7.0.0_manual_EN.pdf |
| Serato DJ | No dedicated concept. Nearest: "Grouping", "Comment", label colour | Free-text fields usable as Smart Crate rules; one colour per track | Confirmed (fields); Likely (that no mood/energy concept exists) | https://support.serato.com/hc/en-us/articles/203021384-How-to-use-Smart-Crates and https://support.serato.com/hc/en-us/articles/227626448-Coloring-Tracks |
| Traktor Pro | No dedicated concept found. Nearest: "Comment", "Comment2", "Color", "Rating" | Separate fields, all usable as Smartlist filters; one colour per track | Confirmed (fields, Traktor Pro 4 manual); Likely (no dedicated concept) | https://docs.native-instruments.com/pdf-guides/traktor/Traktor-Pro-4-Manual-English-170724.pdf |
| Engine DJ | No dedicated concept found. Nearest: "Comment", "Rating" | Free text (searchable, usable in Smartlist rules); 1 to 5 stars | Confirmed (fields, 4.3.0 guide; 5.0.0 guide exists, not read); Likely (no dedicated concept) | https://cdn.inmusicbrands.com/engine/43/Engine%20DJ%20-%20User%20Guide%20-%20v4.3.0.pdf |
| Lexicon DJ | "Custom Tags" in tag "categories"; separately "Energy", "Danceability", "Happiness", "Popularity" | User words inside user categories (manual's example category: "Mood"; example tag: "Has Vocals"); the four named fields are 0 to 10 numbers | Confirmed | https://www.lexicondj.com/manual/all and https://www.lexicondj.com/manual/find-tags-and-album-art |
| Mixed In Key | "Energy Level" | Fixed 1 to 10 number. Assigned by the software's analysis, so not a hand-entered description; the page read does not say whether it can be edited | Confirmed | https://mixedinkey.com/workflows/use-energy-level-detection/ |
| One Tagger | "Quick Tag": "Energy", "Mood", "Genre", "custom" tags, plus a note | Energy is a number (five key bindings; stored as a rating or a repeated symbol); mood is a word list with colours; custom tags are named groups with word lists (defaults "Vibe", "Situation", "Instruments"); note is comma-separated free text | Confirmed (site and source) | https://onetagger.github.io/ and https://github.com/Marekkon5/onetagger/blob/master/client/src/scripts/settings.ts and https://github.com/Marekkon5/onetagger/blob/master/client/src/scripts/quicktag.ts |
| VirtualDJ | "User 1", "User 2" (hashtags); also "Color", "Rating" | Two renameable fields holding several hashtags; by default User 1 is style or energy, User 2 is event type or venue | Confirmed | https://virtualdj.com/manuals/virtualdj/interface/browser/fileinfo.html |
| Mixxx | No dedicated concept. Nearest: "Color" (manual: "to indicate mood, energy etc."), "comment", "grouping", "Crates", "Rating" | One colour per track; free-text fields; unordered crates; stars | Confirmed | https://manual.mixxx.org/2.5/en/chapters/library |
| djay Pro | No dedicated concept found. Nearest: "Comments", "Grouping", "Color", "Rating" | Fields in the Info tab (Mac) | Confirmed (fields); Likely (no dedicated concept) | https://help.algoriddim.com/user-manual/djay-pro-mac/preparing-your-music/your-collection/editing-metadata |
| beets | "flexible attributes" | Any user-invented field name with a value (example `context=party`); queryable | Confirmed | https://beets.readthedocs.io/en/stable/guides/advanced.html |
| MusicBrainz | "tags" (folksonomy tagging); "genres" are a subset | Flat free-form words, voted on; a tag counts as a genre only if it is on the genre list. Mood is not mentioned on these pages | Confirmed | https://musicbrainz.org/doc/Folksonomy_Tagging and https://musicbrainz.org/doc/Genre |
| MusicBrainz Picard | "mood", "grouping", "genre" file tags | Separate fields: mood maps to TMOO / `MOOD` (filled by the LastFMPlus plugin, not stock Picard); grouping to TIT1 or GRP1 / `GROUPING`; genre to TCON / `GENRE` | Confirmed | https://github.com/metabrainz/picard-docs/blob/master/appendices/tag_mapping.rst |
| ID3v2.4 | "Mood" (TMOO), "Content group description" (TIT1), "Comments" (COMM), "Popularimeter" (POPM, rating) | TMOO is "a few keywords" (spec examples "Romantic", "Sad"); TIT1 is a larger category the sound belongs to; COMM is free text | Confirmed (spec mirror; id3.org returned HTTP 500) | https://mutagen-specs.readthedocs.io/en/latest/id3/id3v2.4.0-frames.html |
| Vorbis comment | No mood or grouping field | The standard names include GENRE and DESCRIPTION; `MOOD` and `GROUPING` are conventions outside the spec | Confirmed | https://xiph.org/vorbis/doc/v-comment.html |
| Apple Music (Mac) | "Grouping" | Free-text field; Apple's example is collecting classical movements into one work | Confirmed | https://support.apple.com/guide/music/change-song-and-cd-information-mus2561f46f8/mac |
| Roon | "Tags" | User-created labels on tracks, albums, artists and more; tags can themselves be tagged | Confirmed | https://help.roonlabs.com/portal/en/kb/articles/tags |
| MusicBee | "Mood", "Occasion", "Grouping", "Custom Tags" (up to 16), "Keywords" | Mood and Occasion have value lists, or you type your own | Likely (community wiki on Fandom) | https://musicbee.fandom.com/wiki/Tagging |
| Mixo (includes "Bridge by Mixo" only if it shares this library; not checked) | "Custom Tags" | User-typed tags applied to tracks | Confirmed (Mixo guide) | https://www.mixo.dj/guides/custom-tags |

## Words in use, counted
- **Tag / tags** as the word for user descriptions (6): rekordbox ("My Tag"), Lexicon ("Custom Tags"), One Tagger ("Quick Tag", custom tags), MusicBrainz, Roon, Mixo. MusicBee also has "Custom Tags" (7, one at "Likely").
- **Category** as the grouping of words (2): rekordbox, Lexicon. One Tagger groups too, under named custom tags.
- **Mood** (5): One Tagger, Picard, ID3v2.4, MusicBee, Lexicon (example category name only).
- **Energy** (3 as its own field): Lexicon ("Energy"), Mixed In Key ("Energy Level"), One Tagger. Mixxx and VirtualDJ mention it as a use of colour and User 1.
- **Grouping** / content group (7 expose the field): Serato, Mixxx, djay, Apple Music, Picard, ID3 (TIT1), MusicBee.
- **Comment(s)** (7): rekordbox, Serato, Traktor, Engine DJ, Mixxx, djay, ID3.
- **Color** (6): rekordbox, Serato, Traktor, VirtualDJ, Mixxx, djay.
- **Rating** (8 rows mention it): rekordbox, Traktor, Engine DJ, VirtualDJ, Mixxx, djay, Serato DJ Lite (0 to 5, https://support.serato.com/hc/en-us/articles/14359483189135-Navigating-and-Managing-your-Library), ID3 ("Popularimeter").
- **Situation** (1 sourced): One Tagger's default custom tag.
- **Vibe** (1): One Tagger's default custom tag.
- **Occasion** (1): MusicBee.
- **Hashtags** (1 as the built-in unit): VirtualDJ.
- **Attribute** (1): beets ("flexible attributes").
- **Keywords** (1): MusicBee. The ID3 spec uses the word to define Mood.
- **Trait** (0).

## Not found
- **rekordbox default My Tag category names** ("Genre", "Components", "Situation" appear on third-party pages): not in the text search of the 7.0.0 manual or a rekordbox.com search. Treat as unsourced.
- **Engine DJ, Traktor, Serato, djay "no such concept"**: absence is inferred from the manuals and help pages read, not stated by the vendors. Traktor's online guide mentions "tags" in the file-metadata sense only.
- **Serato desktop field editing**: support.serato.com refused the page reader (HTTP 403); read through the site's help centre API instead.
- **ID3 spec at id3.org**: HTTP 500; a mirror of the spec text was used.
- **Rekordcloud**: not researched as its own product; lexicondj.com names Rekordcloud as Lexicon's maker (https://www.lexicondj.com/manual/all).
- **Bridge by Mixo**: not checked separately.
