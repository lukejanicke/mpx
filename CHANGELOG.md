# Changelog

## [Unreleased]

## [0.1.11] - 2026-12-10

- Run the video the full height of the window, with the standard title bar appearing over it and fading with the playback controls, staying visible while the pointer rests in it. Drag the video to move the window.
- Toggle play/pause immediately on releasing a single left-click on the video. Double-clicking restores the prior play/pause state and toggles fullscreen, while control-panel interactions remain unchanged.
- Redesign the playback controls as a single-row glass capsule: play/pause, compact elapsed and remaining times around a full-length progress line, an audio and subtitles menu when the file has choices, scrollable volume and fullscreen. Start, end and 10-second skips move to the keyboard and menus.
- Manage local builds, installation and recovery through one verified candidate.
- Read installed Homebrew recipes with Homebrew 7 when collecting dependency sources for packaging.
- Resolve `@rpath` and `@loader_path` library references when packaging, as needed for current Homebrew `brotli`.

## [0.1.10] - 2026-12-10

Tagged but not published: packaging failed on the release runner. Its changes ship in 0.1.11.

## [0.1.9] - 2026-10-08

- Retain the Core Audio initialization fix and automatic audio-output fallback from the 0.1.8 candidate.
- Correct libmpv build-cache invalidation for toolchain and Homebrew dependency changes.
- Require verified library selection and dependency isolation when testing packaged apps.
- Preserve source-download provenance across interrupted cache writes and report unrecorded origins as unknown.
