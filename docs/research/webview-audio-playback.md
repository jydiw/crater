# Can a webview play MP3, FLAC and AIFF with seeking?

Research for issue 32. Date of research: 2026-12-20. No test was run; everything below comes from documents and source code.

## Summary

- MP3 and FLAC: playback in Safari and Chrome is documented (MDN, Chromium source). WKWebView shares Safari's media stack, so it is expected to match; no WKWebView-specific statement was found.
- AIFF: WebKit's source lists `audio/aiff` and `audio/x-aiff` as container types handed to AVFoundation, so Safari/WKWebView should play it (likely). Chrome's decoder allow-list leaves AIFF out, so Chrome should not play it (likely).
- Seeking in Safari/WKWebView needs a server that answers `Range` with 206 plus a valid `Content-Range`. A WebKit engineer says so in a bug; Safari does not fall back to a 200 reply (bug still open).
- pywebview's built-in server uses Bottle's `static_file`, which supports ranges, but it only serves files under the common path of the local URLs it was given, so library files elsewhere need a custom WSGI app or route.
- Autoplay: audible playback needs a user gesture in Safari; an in-app Play button satisfies that. WKWebView-specific defaults were not retrievable (Apple pages are script-rendered).
- Nothing was found on 10-minute or 100 MB+ AIFF seeking; that needs a hands-on test.

## Table

Engine rows are the columns of the issue's matrix; cells are plays / does not play / not found, with confidence.

| Format | WKWebView | Safari | Chrome |
|---|---|---|---|
| MP3 | plays, likely (shared engine with Safari; no WKWebView-specific source) | plays, confirmed (MDN: Safari 3.1) | plays, confirmed (MDN; Chromium registers `audio/mpeg`) |
| FLAC | plays, likely (shared engine; WebKit source handles `flac`/`fLaC`) | plays, confirmed (MDN: Safari 11) | plays, confirmed (MDN; Chromium registers `audio/flac`) |
| AIFF | plays, likely (WebKit source lists `audio/aiff`, `audio/x-aiff`; no first-party playback statement) | plays, likely (same) | does not play, likely (not in Chromium's demuxer allow-list or MIME table; no explicit "unsupported" statement) |

Confidence here uses the labels "confirmed (official source)", "likely (code or community source)", "not found". Per-cell rating is given in words above.

## 1. Does WKWebView play MP3, FLAC and AIFF through `<audio>` or Web Audio?

**Answer:** Probably yes for all three; confirmed only for MP3 and FLAC in Safari, not for WKWebView by name.
**Confidence:** MP3/FLAC in Safari: confirmed (official source, MDN is high-trust secondary). AIFF, and WKWebView generally: likely (code or community source). Web Audio specifically for these three: not found.

- MDN's audio codec guide lists MP3 as supported from Safari 3.1 and FLAC from Safari 11, and both as supported in Chrome. https://developer.mozilla.org/en-US/docs/Web/Media/Guides/Formats/Audio_codecs
- MDN's container guide says FLAC "is not supported by macOS without additional software installed" in its own flattened text. That sentence concerns the OS's native players and conflicts with the Safari 11 row in the codec guide. Treat the codec table as the browser answer, and test (see last section). https://developer.mozilla.org/en-US/docs/Web/Media/Guides/Formats/Containers
- WebKit's `AVAssetMIMETypeCache.mm` hard-codes `audio/aiff` and `audio/x-aiff` (and `audio/mpeg`, `audio/mp3`, `audio/wav`) in its static container list, and fills the rest of its cache from AVFoundation's `audiovisualMIMETypes`. The same file rewrites a `flac` codec string to `fLaC` before asking AVFoundation, so FLAC is handled. Source: https://raw.githubusercontent.com/WebKit/WebKit/main/Source/WebCore/platform/graphics/avfoundation/objc/AVAssetMIMETypeCache.mm
- WKWebView and Safari both use WebKit's media code (the file above). No Apple or WebKit page states WKWebView's format list separately; this is an inference.
- `canPlayType()` can lie in Safari: WebKit bug 234840 reports an empty string for PCM WAV in Safari 15.2 while the file played in `<audio>` and Web Audio; closed as fixed by a configuration change (fixed in Safari 17 per a WebKit engineer's comment). Bug 229799 reports the same for WebM. Do not gate playback on `canPlayType()` for AIFF; try playing and catch the error. https://bugs.webkit.org/show_bug.cgi?id=234840 and https://bugs.webkit.org/show_bug.cgi?id=229799 (lower trust: bug-tracker reports, not specs)
- No source found on Web Audio `decodeAudioData` for FLAC or AIFF in WKWebView. For a 10-minute or larger file, `decodeAudioData` loads the whole decoded PCM into memory; that is general Web Audio behaviour, not something a source here states. Prefer `<audio>` for auditioning.

## 2. Does seeking work on long files (10+ minutes, AIFF of 100 MB+), and what must the server support?

**Answer:** Seeking depends on the server answering byte-range requests. Safari/WebKit needs 206 with a correct `Content-Range`. The HTML spec allows a browser to fetch the whole file instead, and Chrome is expected to cope without ranges, but the 10-minute and 100 MB+ AIFF cases were not found in any source.
**Confidence:** Server requirement for Safari: likely (code or community source: WebKit engineer comment in a bug report). Long-file and AIFF-size behaviour: not found.

- The HTML spec lets the browser pick the byte range per request ("implementation-defined"), and says if the browser can seek anywhere, e.g. because "the user agent and the server support HTTP Range requests", `seekable` covers the whole duration. It adds that a browser without ranges could only seek to the start, which it calls a poor implementation. https://html.spec.whatwg.org/multipage/media.html
- The spec's fetch step adds a `Range` header when it requests less than the whole resource, so a server must read it. Same URL as above.
- MDN: servers signal support with `Accept-Ranges: bytes`, answer with `206 Partial Content` and a `Content-Range` header; a server without support sends the full body with `200`. https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Range_requests
- WebKit bug 211323, Jer Noble (WebKit): a range-capable server replies "206 response with a Content-Range: response header" and Safari's media frameworks do not support servers that lack range support. The bug remains REOPENED (last modified 2024-12-11); an outside commenter (an RFC 7233 co-author) argues clients must accept a 200. **Sources disagree:** the spec and RFC 7233 treat range support as optional; WebKit does not do the fallback. https://bugs.webkit.org/show_bug.cgi?id=211323
- WebKit bug 232076: a 206 reply to an open-ended `Range: bytes=N-` request without a valid `Content-Range` stopped playback and seeking in Safari/iOS. So open-ended ranges must be answered correctly too. https://bugs.webkit.org/show_bug.cgi?id=232076
- Chrome's ffmpeg glue sets `AVFMT_FLAG_FAST_SEEK` "for MP3" (fast but inaccurate seeks). Expect MP3 seeks in Chrome to land slightly off the requested time; this affects Chrome only as far as this source shows. https://raw.githubusercontent.com/chromium/chromium/main/media/filters/ffmpeg_glue.cc
- Chrome range handling: not found. The Chromium media/blink source files that handle ranges could not be fetched (404 on the raw paths tried).
- Seek-point accuracy for VBR MP3 without a Xing/seek table, and FLAC seek tables: not found in any source. Hands-on.

## 3. Limits when served from localhost versus loaded directly by pywebview: file access, autoplay

**Answer:** Serve from pywebview's HTTP server (or any `http://127.0.0.1` server) rather than `file://`. That server supports ranges but only serves files below one root folder. Autoplay needs a user gesture in Safari; a Play button covers it.
**Confidence:** pywebview server behaviour: confirmed from source (pywebview's own code, treated as "likely (code)" under the label scheme because no docs page was reachable). `file://` access for WKWebView: not found (Apple documentation page not retrievable). Autoplay in WKWebView: not found; Safari rule is confirmed.

pywebview server (source of `webview/http.py` at master; the docs site pages tried returned 404):
- Local relative paths start a built-in server; `file://`, `http://` and `https://` URLs do not (`is_local_url`). https://raw.githubusercontent.com/r0x0r/pywebview/master/webview/util.py
- The server is Python's `wsgiref`, threaded, bound to `127.0.0.1` on a free port, serving a Bottle app with one route `/<file:path>` that calls `bottle.static_file(file, root=server.root_path)`. `root_path` is the common path of the local URLs passed in. Files outside it are not reachable. https://raw.githubusercontent.com/r0x0r/pywebview/master/webview/http.py
- It rejects any request whose `Host` header is not `127.0.0.1` or `localhost` with the right port (403). Same file. A plain-browser dev tab at `http://localhost:PORT` is fine; another host name or a proxy is not.
- It adds `Cache-Control: no-cache, no-store` to every file response. Same file. This stops the browser caching the audio bytes, so every seek re-requests from the server.
- Bottle's `static_file` sends `Accept-Ranges: bytes`, parses `Range`, answers 206 with `Content-Range` and `Content-Length`, and 416 for an unsatisfiable range. It uses only the first range of a multi-range request. Its `Content-Type` comes from Python's `mimetypes`. https://raw.githubusercontent.com/bottlepy/bottle/master/bottle.py
- Python's `mimetypes` (3.x on the research machine) gave `audio/mpeg` for `.mp3`, `audio/x-flac` for `.flac`, `audio/x-aiff` for `.aif`/`.aiff`. Chromium's MIME table lists `audio/flac`, not `audio/x-flac`, and has no AIFF entry (below). Whether the wrong type blocks playback is not found; hands-on.
- pywebview accepts a WSGI app as the URL instead (its code skips the file-serving route when `is_app(url)`), so the app can serve library files from arbitrary paths with its own range handling.
- pywebview's macOS code builds a plain `WKWebViewConfiguration` and sets only `allowFileAccessFromFileURLs` (from the `ALLOW_FILE_URLS` setting, default False). It does not set `mediaTypesRequiringUserActionForPlayback`, so WebKit's default applies. https://raw.githubusercontent.com/r0x0r/pywebview/master/webview/platforms/cocoa.py
- Because pages are loaded from `http://127.0.0.1`, `file://` read-access rules do not apply to audio fetched from the same origin. Apple's `loadFileURL(_:allowingReadAccessTo:)` page could not be read; the file-scheme rules for WKWebView are not confirmed here.

Autoplay:
- WebKit's macOS policy post: Safari blocks audible autoplay by default; developers "should assume" any `<audio>` needs a user click. The post does not mention WKWebView. https://webkit.org/blog/7734/auto-play-policy-changes-for-macos/
- MDN: Safari needs a user gesture for audible autoplay and has no engagement score; Chrome allows it after interaction or with a high Media Engagement Index; `play()` rejects with `NotAllowedError` when blocked. https://developer.mozilla.org/en-US/docs/Web/Media/Guides/Autoplay
- Apple's `mediaTypesRequiringUserActionForPlayback` page was not retrievable; its default and whether it applies on macOS are not found.
- For the app, every play starts from a click or key press, so none of this should block auditioning. Auto-advancing to the next track after `ended` is the case to test.

## 4. The same three formats in Safari and Chrome (dev mode in a plain tab)

**Answer:** Safari: same as WKWebView above. Chrome: MP3 and FLAC play; AIFF most likely does not.
**Confidence:** Chrome MP3/FLAC: confirmed (official source, MDN plus Chromium source). Chrome AIFF "no": likely (code or community source), from absence in source, not from an explicit statement.

- MDN: Chrome supports MP3 and FLAC. https://developer.mozilla.org/en-US/docs/Web/Media/Guides/Formats/Audio_codecs
- Chromium's `mime_util_internal.cc` registers `audio/wav`, `audio/x-wav`, `audio/flac`, `audio/mpeg`, `audio/mp3`, `audio/x-mp3`, `audio/mp4` and Ogg/WebM types. It has no `audio/aiff` or `audio/x-aiff`. https://raw.githubusercontent.com/chromium/chromium/main/media/base/mime_util_internal.cc
- Chromium's `ffmpeg_glue.cc` limits demuxers to `"ogg,matroska,wav,flac,mp3,mov"` (plus `aac` in proprietary builds) and notes the list must match the ffmpeg build. AIFF is not in it. The ffmpeg config for the mac x64 build has `CONFIG_AIFF_DEMUXER 0`. https://raw.githubusercontent.com/chromium/chromium/main/media/filters/ffmpeg_glue.cc and https://chromium.googlesource.com/chromium/third_party/ffmpeg/+/refs/heads/master/chromium/config/Chrome/mac/x64/config_components.h
- The same mac config shows `CONFIG_FLAC_DECODER 0` and `CONFIG_MP3_DECODER 0` for that file's component list. This does not contradict MDN: that config appears to cover ffmpeg's own decoder components while Chromium uses its own decoders for those. This reading is unconfirmed; treat as a conflict to test.
- Chromium's own format list names FLAC, MP3 (proprietary, Chrome-branded builds only) and WAV, and does not mention AIFF. https://www.chromium.org/audio-video/ (the page is old; lower trust)
- Consequence for the plain-tab dev mode: AIFF tracks should be skipped or transcoded in Chrome. Use Safari for the dev tab if AIFF auditioning is needed, or confirm by test.

## Needs a hands-on check

Setup used by all tests: put one short MP3, one FLAC, one AIFF (and for tests 3 and 4 a 10+ minute MP3/FLAC and a 100 MB+ AIFF) in a scratch folder with this page, then run `python3 -m http.server 8000` there and open `http://localhost:8000/t.html`. Note that `http.server` in Python 3.13 does not support ranges; use test 2 to check, and for the range tests use a small Bottle or pywebview `static_file` server instead (the app's own server is the real target).

`t.html` (one file):
```html
<audio id="a" controls preload="metadata"></audio>
<input id="f" value="a.mp3"> <button onclick="load()">load</button>
<pre id="o"></pre>
<script>
const a=document.getElementById('a'), o=document.getElementById('o');
function log(s){o.textContent+=s+'\n'}
function load(){a.src=document.getElementById('f').value;
 for(const t of ['audio/mpeg','audio/flac','audio/x-flac','audio/aiff','audio/x-aiff'])log(t+' -> "'+a.canPlayType(t)+'"');}
for(const e of ['loadedmetadata','error','seeking','seeked','stalled','ended'])a.addEventListener(e,()=>log(e+' dur='+a.duration+' t='+a.currentTime+' err='+(a.error&&a.error.code)+' seekable='+(a.seekable.length?a.seekable.end(0):'none')));
</script>
```

1. **Per-format playback, per engine (5 min).** Open `t.html` in Safari and Chrome; load each of the three files; press play. Look for: sound, `loadedmetadata` with a real `duration`, no `error` event. Repeat in the pywebview window (point it at the same page). Fills every table cell. Record the `canPlayType` lines too, since Safari's can disagree with real playback.
2. **Does the server answer ranges? (2 min).** `curl -s -D - -o /dev/null -H "Range: bytes=100-199" http://localhost:8000/a.flac`. Look for `206`, `Content-Range: bytes 100-199/<size>`, `Accept-Ranges: bytes`. Then `-H "Range: bytes=100-"`; the open-ended form must also return 206 with `Content-Range` (WebKit bug 232076). A plain `200` means Safari seeking is expected to fail.
3. **Seek on a long file (5 min).** With a 10+ minute file and a range-capable server, play, then drag to 90% and click the middle. Look for: `seeked` fires, `currentTime` is within ~1 s of the target, no `stalled`/`error`. In the server log, check requests are 206 with new offsets, not a re-download from byte 0. Run for MP3 (CBR and VBR if available), FLAC and the 100 MB+ AIFF, in Safari, Chrome and the pywebview window. Time the seek (stopwatch or `performance.now()` between `seeking` and `seeked`) for the AIFF; PCM at 100 MB+ is the case with no source.
4. **Same test against a server that ignores ranges (3 min).** Use `python3 -m http.server` (no ranges). Load the long file in Safari and Chrome; check `seekable` and whether dragging works. Settles the Safari-vs-spec disagreement for current Safari and shows whether Chrome copes.
5. **MIME type effect (3 min).** Serve a `.flac` once as `audio/x-flac` (Python's default) and once as `audio/flac` (Bottle `static_file(..., mimetype='audio/flac')`); same for AIFF as `audio/x-aiff` and `audio/aiff`. Compare playback in Chrome. Settles the `mimetypes` mismatch above.
6. **Autoplay on track end (3 min).** In the pywebview window, add `a.onended=()=>{a.src='b.mp3';a.play().catch(e=>log(e.name))}`; click Play on a short first track and let it end. Look for `NotAllowedError` (blocked) or sound (allowed). Repeat in Safari and Chrome. Also test `a.play()` from a button after a `fetch`/timer delay.
7. **Chrome MP3/FLAC decoder question (2 min).** Run test 1 in Chrome for MP3 and FLAC; if both play, the `CONFIG_*_DECODER 0` lines in the ffmpeg config are irrelevant (Chromium uses its own decoders).
8. **Web Audio (5 min, only if the app will use it).** `fetch` the 100 MB+ AIFF, call `new AudioContext().decodeAudioData(buf)`; watch memory (Activity Monitor) and time to decode, and whether it throws in WKWebView and Chrome.
