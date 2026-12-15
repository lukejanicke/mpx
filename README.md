# mpx

A minimal native macOS video player powered by libmpv. Native windows and menus, simple SF Symbol controls, trackpad zoom and pan, and broad codec support.

Requires **Apple silicon and macOS 27 or later**. Intel Macs and older macOS versions are not supported.

## Download the app

Download the `mpx-…-macos-arm64.zip` asset from [Releases](https://github.com/lukejanicke/mpx/releases/latest), unzip it, and drag `mpx.app` into Applications. The release bundles its playback libraries; Homebrew and Xcode are not needed to run it.

The release is ad-hoc signed, **not Developer ID signed or notarised**. macOS may block its first launch. If you trust this download, follow [Apple’s instructions for opening an app from an unidentified developer](https://support.apple.com/102445): try opening it, then use **System Settings > Privacy & Security > Open Anyway** if that option is available. Managed Macs may prohibit exceptions. Do not disable Gatekeeper system-wide.

`SHA256SUMS.txt` accompanies each release. You can check an app archive against its listed SHA-256 with `shasum -a 256 mpx-…-macos-arm64.zip`.

## Clone and build

For agent-assisted updates, follow [AGENTS.md](AGENTS.md) and the [local update workflow](PACKAGING.md#local-update-workflow): test one temporary self-contained candidate, then install that same app and clean its temporary artifacts after user acceptance. The managed scripts keep the candidate at `build/development.noindex/mpx.app`.

Install Xcode 27 or later with its command-line tools, and [Homebrew](https://brew.sh/). Complete Xcode’s initial setup before building. Then:

```sh
git clone https://github.com/lukejanicke/mpx.git
cd mpx
brew install mpv pkgconf python
scripts/build.sh
bin/mpx
```

The build script compiles the pinned patched libmpv into a private prefix under `build/libmpv`, using existing Homebrew dependencies, then bundles the playback libraries into the candidate. It runs the local tests and repeats playback tests against the bundled libraries. Python 3.12 or later is required; Meson and Ninja are installed in a private build environment. The first build takes longer; later builds reuse verified libraries and source downloads. No Homebrew library is replaced. Temporary build and test artifacts are tracked and cleaned, while the candidate remains for your testing.

Launch from the cloned source directory:

```sh
bin/mpx
bin/mpx '/path/to/video.mkv'
```

The build prints a candidate payload SHA-256, which excludes filesystem extended metadata. After testing and accepting that candidate, run `scripts/install.sh --accepted SHA256` with that value. This replaces `/Applications/mpx.app` with the tested app and removes the temporary candidate and staging. Use `python3 scripts/lifecycle.py status` to inspect the candidate. See [PACKAGING.md](PACKAGING.md) for recovery, deliberate discard and public release packaging.

For the app installed in Applications, use `open -a mpx '/path/to/video.mkv'`.

The development launcher verifies the candidate and opens that exact app, reusing it if already running or checking the new instance before returning. Within an app instance, each file opens in an empty window if one is available; otherwise it opens a new window. Dragging a file onto a video replaces it. File > New Window, File > Open, Open Recent, Finder's Open With, and the Dock are supported.

The app plays on opening and remembers each file's previous position. Completed videos reopen at the beginning. Closing the last window leaves the app running in the Dock; Command–Q quits.

## Controls

The controls are one row of fully opaque white SF Symbols and text on a capsule of dark system glass (`NSGlassEffectView`, dark appearance, black tint at 35%). From left to right: play/pause, elapsed time, the progress line, remaining time, an audio and subtitles button (only when the file has subtitles or more than one audio track), the speaker, and fullscreen. The capsule is 52 points tall, with 4 points of padding around the 44-point row, centred 16 points above the video's bottom edge, and at most 720 points wide; in narrower videos it keeps 16-point side margins, reduced in very narrow windows. The hover timestamp is a small dark capsule above the panel. The overlay appears on mouse movement or playback input and fades away after two seconds. Hovering, interacting, or keyboard focus keeps it visible. The video runs the full height of the window, under the standard title bar. While a file is open in a window, the whole title bar appears over the top of the video and fades with the controls; a faded title bar is hidden so its buttons cannot take clicks, and the pointer resting in it keeps the overlay visible. Empty windows keep their title bar, and macOS manages it in fullscreen. Dragging the video moves the window.

Empty windows are plain black, centred in the screen’s usable area, with 16:9 content at half the screen width. Each window is independent, without tab bars or tab menu options. Opening a file adjusts the window to the video’s display proportions; resizing preserves them, so the video fills the content area without added black bars. Portrait videos fit within the available screen height. The complete encoded frame is preserved; black borders encoded into a video remain visible.

Times use compact clock text, such as `4:17`, adding an hour field only for files an hour or longer. Clicking elapsed time opens Go to Time; clicking remaining time switches between remaining (`−0:30`) and total duration. Back/forward 10 seconds and start/end are keyboard and menu commands, not buttons. The row stays a single line: as the window narrows, remaining time, then the audio and subtitles button, then elapsed time are hidden so the progress line keeps at least 96 points, and the 44 × 44-point button targets never shrink. The cursor remains an arrow over the controls. Buttons have a subtle circular or pill-shaped hover highlight and pressed response. Fullscreen preserves the whole image and may have margins where the screen proportions differ; the controls stay inside the video frame.

| Action | Input |
| --- | --- |
| Play / pause | Single left-click video or Space |
| Back / forward 10 seconds | Tap Left / Right |
| Seek / scrub | Click the progress line / drag its position thumb |
| Muted scan backward / forward | Hold Left / Right |
| Start / end | Option–Left / Option–Right |
| Volume | Up / Down, or scroll over the speaker, in 5% increments |
| Mute / unmute | Click the speaker button or M |
| Fullscreen | Control–Command–F, double-click video, or fullscreen button |
| Leave fullscreen / cancel scan | Escape |
| Zoom | Pinch, or View > Zoom In / Zoom Out |
| Pan enlarged video | Two-finger scrolling |
| Reset zoom and pan to fit | Command–0 |
| Go to a timestamp | Click elapsed time or Shift–Command–G |
| Open file / new window | Command–O / Command–N |
| Close window / quit app | Command–W / Command–Q |

A single left-click on the video toggles playback immediately on release. Double-clicking toggles fullscreen and restores the play/pause state from before the first click; playback briefly pauses or resumes between clicks. The controls appear immediately. The visible controls panel, including its padding, is excluded from video click actions. Dragging does not toggle playback.

The rounded progress line fills the space between the two times, vertically centred in the row, with its hit area covering that full 44-point-high space. It is 3 points thick at rest and 5 points while the pointer is over it or dragging. The played section is opaque white; the unplayed section is white at 32% opacity. An opaque white thumb appears when the pointer approaches the current position and remains visible during dragging. A small timestamp above the pointer previews the seek time on hover and follows dragging, staying inside the window at either endpoint. Clicking the line seeks. Dragging previews frames while paused, then restores the previous play/pause state on release, preserving mute. The elapsed-time display follows the dragged position. The line fades with the other controls and stays visible while hovered or dragged.

The speaker is a clickable mute/unmute button with the same hover highlight and 44 × 44-point target as the other buttons. Scrolling over the speaker changes the volume in 5% steps. Muting preserves the current volume setting. Up while muted unmutes at 5% and saves that as the new volume; subsequent Up/Down presses adjust it in 5% steps. Muted or 0% volume uses `speaker.slash.fill`. The four nonzero ranges are >0–25% (`speaker.fill`), >25–50% (`speaker.wave.1.fill`), >50–75% (`speaker.wave.2.fill`), and >75–100% (`speaker.wave.3.fill`).

Scanning begins after a 0.4-second hold, starting at 2× and increasing to 4×, 8×, then 16× at one-second intervals. Releasing returns to the previous play/pause and mute states. A tap seeks on release. Reverse scanning uses seek previews; smoothness varies by codec and keyframe spacing.

Zoom ranges from fit to 8× and anchors at the pointer. Panning stops at the image edges. The overlay stays fixed. Audio and subtitle tracks are available in native menus; Subtitles > Open Subtitle File supports external subtitles.

## Dependencies and local data

- Xcode / Swift, Python 3.12 or later, and Homebrew's `mpv` and `pkgconf` are needed to build. `brew install mpv pkgconf python` installs the dependencies if absent.
- Compilation and tests use mpx's pinned patched libmpv and Homebrew dependencies. The managed test candidate, installed app and downloadable release apps include their playback libraries inside the app bundle.
- The libmpv patch corrects Core Audio initialization on macOS 27. Audio-output selection remains automatic; AVFoundation retains its per-player volume/mute workaround if selected.
- The renderer uses libmpv's OpenGL render API. OpenGL is deprecated by Apple but remains available on the target Mac. This version targets SDR output; native HDR/extended-dynamic-range output has not been implemented.
- Playback history is local JSON at `~/Library/Application Support/mpx/playback-history.json`. It is saved every five seconds, on file replacement, close, and quit. Replacing a file at the same path resets its stored position. History is limited to 1,000 entries.
- macOS manages Open Recent separately. Audio volume is saved in the app's local preferences.
- No network media opening, mpv configuration loading, scripts, plugins, playlists UI, or playback history service.

File Provider/Finder can attach metadata to app bundles in Documents after signing. The workflow handles that specific signature-check error using an identical-payload temporary copy without modifying or re-signing the original candidate; see the [verification details](PACKAGING.md#prepare-and-test).

## Licence

mpx’s original source code is licensed under **GPLv3-or-later**; see [LICENSE](LICENSE). The release uses GPL-enabled libmpv/FFmpeg and other third-party libraries, with their own upstream licences and notices. Matching dependency sources, patches, Homebrew recipes and checksums are supplied as a separate release asset; licence notices are also included in the app bundle.

Copyright © 2026 Luke Janicke.

SF Symbols are Apple-provided assets under Apple’s SDK licence, not the GPL. The current app icon uses `play.rectangle`; [Apple’s SDK terms, section 2.10](https://www.apple.com/legal/sla/docs/xcode.pdf), prohibit system-provided symbols in app icons. That restriction remains relevant to GitHub distribution.

## Verification

```sh
scripts/make-fixtures.sh
MPX_TEST_VIDEO_PATH="$PWD/build/fixtures/h264.mp4" \
MPX_TEST_FIXTURE_DIRECTORY="$PWD/build/fixtures" scripts/test.sh
```

Tests cover time input, scan acceleration, pointer-centred zoom, pan limits, return to fit, resume-file identity, completed-file handling, decoding, resume autoplay, exact paused seeking, playback error reporting, scan state restoration, saved-history reloading, and rendering after paused window resizing. The window tests verify the centred 16:9 empty-window default, matching content proportions on portrait/ultrawide file replacement, native resize ratio configuration, and rendered content without added margins at constrained sizes. Video-click tests cover immediate single-click playback, double-click fullscreen with play/pause state restoration, overlay exclusions, and click cancellation. Volume tests cover every icon boundary and clicking the speaker to mute/unmute without changing the volume setting. Scrubbing tests cover input clamping, hover-thumb proximity, stable drag position, exact release seeking, pause/mute restoration, and saving the selected position. Overlay tests verify the centred, width-capped glass capsule, the single row’s collapse order without overlapping items, preserved button sizes, the progress line’s placement and hover thickening, hover-time mapping without seeking, and the title bar fading with the controls only while a file is open. The codec fixtures are H.264/MP4, HEVC/MKV, VP9/WebM, AV1/MKV, MPEG-4/AVI, and FFV1/MKV. Packaging tests cover provenance rejection, build-cache invalidation, packaged-test isolation, unknown private libraries, interrupted source-cache metadata and checksum-preserving source fallbacks.

GitHub's hosted runner cannot always create accelerated OpenGL. CI may explicitly skip the display-dependent tests in that environment; the complete suite and playback inspection must pass locally on a supported physical Mac before approving a release.

`scripts/test.sh` records and cleans its automatically allocated XCTest scratch outside Documents to avoid Finder metadata breaking test-bundle signatures, including the two SwiftPM lock files associated with that scratch. A caller-supplied `MPX_TEST_SCRATCH_PATH` and its locks remain that caller's responsibility. Use the [packaged verification example](PACKAGING.md#verify-locally) when a release test build must survive for bundled-library verification; `scripts/build.sh` manages this lifecycle automatically for local candidates. Zoom and pan geometry are tested automatically.

See [PACKAGING.md](PACKAGING.md) for release packaging and verification.
