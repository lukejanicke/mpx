# Building, installing and releasing mpx

Local app updates follow **prepare → user test → accept → install → clean**. The user tests a temporary self-contained app, then acceptance triggers installation of that same app and removal of temporary build artifacts. [AGENTS.md](AGENTS.md) makes this lifecycle mandatory for agents working in this repository.

## Local update workflow

The managed commands share an ownership registry and filesystem lock, so concurrent chats cannot replace or clean the same candidate at once. Run them from this checkout:

```sh
scripts/build.sh
bin/mpx
python3 scripts/lifecycle.py status
```

`build.sh` prepares and verifies the candidate. `bin/mpx` launches that exact app for manual testing. After the user explicitly accepts the candidate, use the SHA-256 printed by the build or status command:

```sh
scripts/install.sh --accepted SHA256
```

The identity argument must match the candidate the user accepted. It does not itself establish acceptance. Installation verifies the unchanged app and cleans temporary artifacts after success; it does not publish a GitHub release.

### Locations and ownership

Use `build/development.noindex/` as the transient root in this checkout (`/Users/lukejanicke/Projects/mpx/build/development.noindex/` on the maintainer's Mac). Its user-facing candidate is always `mpx.app`; intermediate compilation output, icons and rollback material also stay beneath this root. Package signing/verification and XCTest use the registered external scratch exception described below. Remove staging when its operation finishes. Do not create accumulating date/version-named development apps or folders such as `mpx 2.app`.

The final installed app is `/Applications/mpx.app`. Reconfirm the existing installation before replacement; an unexpected destination or app identity needs investigation rather than silently installing another copy.

Reusable data may remain separately after finalisation:

| Location | Retained purpose |
| --- | --- |
| `.build/` | Incremental Swift compilation cache. |
| `build/libmpv/` | Current reusable dependency build, its tools and verified inputs; prune obsolete generations only when no retained app, active process or build references them. |
| `build/source-cache/` | Verified dependency source downloads; `provenance/` may retain compact recipes, receipts and checksum indexes when redundant release archives are removed. |
| `build/fixtures/` | Reusable test media. |
| `build/.mpx-workflow.lock` | Stable lock file shared by workflow operations. |
| `build/.mpx-last-install.json` | Small receipt recording the last installation and cleanup result. |
| `build/.mpx-owned-legacy.json` | Exact task-owned legacy artifacts registered for cleanup; removed when consumed. |

These retained locations are not storage for spare app bundles, temporary app ZIPs or installation backups. Remove disposable icon-generation output with the other transient artifacts. A deliberate full cache purge is separate from routine finalisation and makes subsequent builds slower. Public release artifacts follow the separate publishing workflow; do not create local release archives merely to retain a history of development builds.

### Prepare and test

1. Run `scripts/build.sh`. It creates fixtures, runs the local test suites, compiles the app, bundles the pinned libmpv and linked Homebrew libraries, verifies signatures and dependency isolation, and repeats the playback tests against bundled libraries. Local preparation does not enable hosted-runner display skips.
2. The helper replaces the candidate at `build/development.noindex/mpx.app` only after validation succeeds. It records the app version, build number, source identity and app payload SHA-256 in `candidate.json`. The payload hash covers relative paths, file bytes, link targets and modes, excluding filesystem extended metadata. A source change during preparation causes failure rather than an ambiguous candidate. An existing candidate must be stopped before replacement.
3. Run `bin/mpx` to verify the receipt and launch the exact candidate. The launcher reuses that candidate if already running; otherwise it opens a new instance and confirms the executable is running from the candidate path. `bin/mpx '/path/to/video.mkv'` opens a local media file with the candidate.
4. Tell the user the candidate path, identity and what needs manual testing. Wait for explicit acceptance of that candidate. Further changes require another preparation and acceptance.

Intermediate compilation output and icons live under `build/development.noindex/scratch/`. Package signing and package verification use system-temporary scratch because File Provider reattaches Finder metadata while bundled libraries are signed in Documents. XCTest compilation also uses system-temporary scratch to avoid invalid test-bundle signatures. The workflow registers the two SwiftPM lock files associated with each owned test scratch path and removes them with that scratch; shared cache locks remain untouched. The completed candidate is copied to its project-local path. File Provider may reattach Finder metadata after that copy, so verification uses the signature procedure below. The workflow records each allocated scratch path and ownership token before use, removes owned scratch on completion, failure or catchable termination, and recovers abandoned owned scratch on a later invocation. The `.noindex` suffix addresses indexing and is not a signature safeguard; signing and launch checks remain mandatory.

Signature verification first runs strict `codesign` checks on the original app. Only the specific Finder-information/resource-fork metadata error triggers a fallback: create a registered system-temporary copy without extended metadata, confirm its payload hash matches the original, strictly verify its signature, and confirm the original payload has not changed. Other signature failures remain failures. The fallback never re-signs the app or removes metadata, including quarantine, from the original candidate. Launch checks still use the project-local candidate.

### Install and clean after acceptance

Acceptance authorises replacement of the installed app and the following cleanup together. It does not authorise a public release, push or release tag. No additional routine cleanup confirmation is needed.

1. Run `scripts/install.sh --accepted SHA256`. The helper confirms the candidate still matches the accepted identity. It installs the exact app tested without rebuilding, repackaging or changing it.
2. The helper requests a normal quit from running candidate and installed copies, then preserves the previous installed app for rollback and replaces `/Applications/mpx.app`. If an app cannot quit normally, quit it manually and retry. Atomic replacement requires the project and installation directory to be on the same filesystem; the helper refuses a cross-filesystem replacement.
3. The helper verifies the installed app's contents against the candidate, removes only carried-over Finder information/resource-fork attributes from the installed copy, and requires a direct strict signature check. It preserves the payload, signature and quarantine. It then verifies self-contained dependencies and launch from the installed path. If replacement or validation fails, restore the previous installation and report the failure. Retain only material needed for recovery and identify its exact paths.
4. After validation succeeds, the helper unregisters discarded temporary bundles from Launch Services and removes its candidate, temporary packages, test builds, staging and rollback copy. It preserves the installed app, user preferences and playback history. Outputs from the old scripts require the separate scoped cleanup described below.
5. The helper removes the transient root only after checking for unexpected contents and records the result in `build/.mpx-last-install.json`. Report the installed path/version and cleanup result. A cleanup failure leaves finalisation incomplete and must be reported; recovery resumes on the next managed invocation.

Normal completion and catchable termination clean disposable scratch. Forced termination or power loss can prevent cleanup; the next invocation checks the ownership registry and transaction journal, recovers abandoned scratch, and rolls back an unvalidated replacement or completes cleanup after a validated one. Active owners and files in use are preserved. Unrecognised files, including a metadata write interrupted before publication, stop recovery for inspection rather than being adopted for deletion. A shared lock serialises lifecycle operations; there are no detached background cleanup waiters.

Before deleting pre-existing leftovers, inventory them and obtain explicit authorisation for that one-time deletion set. For artifacts already owned by the current task and authorised for cleanup, record the exact paths with `python3 scripts/lifecycle.py track-legacy PATH...`. The helper records their identities in `build/.mpx-owned-legacy.json`; accepted installation can then remove those matching artifacts. It accepts only the defined legacy build paths and narrowly named temporary test/log paths, and does not scan for or adopt unrelated files. Registration is not a substitute for authorisation. Do not use broad deletion patterns across Applications or system temporary directories, follow unexpected symlinks, or remove caller-owned data.

### Status and deliberate discard

`python3 scripts/lifecycle.py status` verifies and displays the current candidate receipt, and performs pending owned recovery when needed. A missing transient root means no managed candidate or scratch remains.

If the user explicitly abandons a candidate, quit it and run:

```sh
python3 scripts/lifecycle.py clean --discard SHA256
```

This removes the matching candidate and owned transient metadata without changing the installed app. Unexpected contents, ownership mismatches or an active app stop cleanup for inspection. Automatically allocated test scratch and its associated SwiftPM lock files are cleaned by `scripts/test.sh`; a caller-supplied `MPX_TEST_SCRATCH_PATH` and its locks remain the caller's responsibility. Forwarding `--scratch-path` to `scripts/test.sh` is rejected; use that environment variable for an explicitly caller-owned build. In particular, the release workflow keeps its test build through bundled-library verification, then removes it in an `always()` cleanup step.

## Versions and releases

Use `MAJOR.MINOR.PATCH` versions and matching Git tags such as `v0.1.5`. The initial public series is `0.x`, indicating an early product. Increment the patch for fixes or small refinements, the minor for new features, and the major for substantial incompatible changes. Move to `1.0.0` when the supported behaviour is considered stable.

`Resources/Info.plist` contains the visible version (`CFBundleShortVersionString`) and a separate integer build number (`CFBundleVersion`). Increase the build number for every released build. Add a dated entry to `CHANGELOG.md` for each version. Published tags and release assets are fixed: ship a new patch version for corrections instead of replacing an existing release.

## Automatic publishing

Pushing an approved `vMAJOR.MINOR.PATCH` tag triggers `.github/workflows/release.yml`. It checks tag/version agreement, builds on GitHub's Apple silicon `xcode-27` runner, runs the tests, packages the app and dependency sources, checks relocation and signatures, and repeats tests against the bundled libraries with reads from `/opt/homebrew` denied. The release is published only after those steps pass.

Hosted macOS VMs may not provide accelerated OpenGL. The workflow explicitly allows display-dependent tests to skip only when creating that display fails; codec decoding, resume/seek, playback errors, geometry logic, overlay layout and timeline tests still run. Other playback/rendering errors remain failures. **Run the complete local test suite and inspect playback on a supported physical Mac before approving a release tag.** The full local suite does not enable these skips by default.

Ordinary commits do not publish an app. Running the workflow manually against `main` performs a preflight: the same build, tests, packaging and checks, with the packages uploaded as workflow artifacts and nothing published. The runner's Homebrew libraries can differ from the local Mac's, so a local package passing does not prove the release build will pass. A pushed tag cannot be reused even if its release fails, so **every release requires a passing preflight on the exact commit to be tagged.**

Release in this order:

1. Update the app version, increment its build number, date the changelog entry, package locally and run the checks in [Verify locally](#verify-locally). Commit with the existing author/signing identity.
2. Push `main` and run the preflight on that commit:

   ```sh
   git push origin main
   gh workflow run release.yml --ref main && sleep 5
   gh run watch "$(gh run list --workflow release.yml --branch main --event workflow_dispatch --limit 1 --json databaseId --jq '.[0].databaseId')" --exit-status
   ```

   If it fails, fix the problem, commit, push and run the preflight again. No version number is consumed.
3. After the preflight passes and the maintainer approves the release, confirm `main` has not moved since the preflight, then create and push the signed tag on that commit:

   ```sh
   git tag -s v0.1.6 -m 'mpx 0.1.6'
   git push origin v0.1.6
   ```

4. Check the workflow result, then download and check the published assets before announcing the release.

The version above is an example; it must match the version in `Info.plist`. If a tagged run still fails before publishing, leave the tag in place and ship the corrections as the next patch version, recording the unpublished version in the changelog.

## Package locally

Requires the normal build tools plus Python 3.12 or later.

```sh
brew install mpv pkgconf python
scripts/package.sh
```

`scripts/package.sh` compiles an intermediate app in managed scratch and writes the self-contained release assets under `build/release/`. It preserves any local test candidate and does not install an app. Release archives are intentional publishing outputs and remain available for verification/upload; the managed scratch, intermediate app and icon output are cleaned. For ordinary local app updates use `scripts/build.sh`, which leaves only the one candidate and its receipt and does not retain release archives.

The package contains mpx's pinned patched libmpv and all linked Homebrew dependencies. Its dependency paths are rewritten to resolve inside `mpx.app/Contents/Frameworks`. Each library and the outer app are ad-hoc signed, and the signature is verified before archiving. No Developer ID certificate or notarisation is configured.

`dependencies/mpv/recipe.json` pins mpv 0.41.0, the installed Homebrew VapourSynth and hotplug backports, the Core Audio patch, Meson and Ninja versions, and build options. `scripts/libmpv_build.py` verifies the inputs and builds into a private generation under `build/libmpv/`. Compilation, tests and packaging select that prefix automatically; candidate and release apps bundle it. Builds require Python 3.12 or later. No installed Homebrew library is replaced.

The builder uses the selected Xcode's Apple Clang, Swift and macOS SDK, plus Homebrew's pkg-config. Its cache records the selected tools, resolved dependency locations and pkg-config file hashes, so a Homebrew revision change creates a new generation even when the upstream version is unchanged. Custom compiler, flag, SDK and dependency-search overrides are rejected with an instruction to unset them; `DEVELOPER_DIR` remains supported for selecting Xcode. The builder constructs `PKG_CONFIG_PATH` from installed Homebrew kegs, replacing any inherited value. The receipt records this build environment, but does not lock every dependency or guarantee byte-identical builds.

Private libmpv source downloads are checksum-verified before publication to the reusable cache. Failed downloads remove their partial files; later invocations recover only the recipe's exact partial paths under the build lock. Changing the standalone builder changes the recipe fingerprint, so the next build creates a new dependency generation even if the library sources are unchanged.

The corresponding-source archive's `mpv/` folder includes the original sources, all three patches, recipe, standalone builder and build receipt. Its README gives the rebuild command. The packager accepts only the verified private libmpv as an exception to its Homebrew dependency rule; other unknown libraries remain errors. Automatic audio selection and the AVFoundation workaround remain in app source. Channel routing, custom speaker assignments and physical device changes need hardware coverage beyond initialization tests.

Exact installed Homebrew recipes identify the bundled dependency versions. The packager downloads their source archives, patches and build resources, verifies supplied SHA-256 hashes, and pins Git-based resources to commit IDs. Source archives are cached under `build/source-cache/`. The corresponding-source archive includes those downloads, recipes, Homebrew installation receipts, a manifest and licences. The app also includes licence/copyright notices.

For known download failures, the packager has exact checksum-gated fallbacks: Debian mirrors uchardet 0.0.8, and `dependencies/source-fallbacks/` holds unmodified dav1d, libplacebo and x264 archives for the specific versions or commit listed there. It records the selected source in the manifest. Cached archives whose retrieval origin was not recorded have `download_url: null`; their declared source URL and verified checksum remain available. Fallbacks cannot relax or replace the expected source checksum.

The five release assets are:

- `mpx-VERSION-macos-arm64.zip`: the runnable app, without a Homebrew dependency.
- `mpx-VERSION-dependency-sources.tar.gz`: bundled-library sources and build recipes.
- `dependency-sources.json`: exact dependency/source versions and checksums.
- `THIRD-PARTY.md`: dependency and licence inventory.
- `SHA256SUMS.txt`: checksums of the other four assets.

The downloaded app needs Apple silicon and macOS 27 or later. The full original encoded frame is preserved. SF Symbols are system-provided assets subject to Apple's licence, including the existing app-icon restriction documented in the README.

## Verify locally

```sh
python3 - <<'PY'
import os
from pathlib import Path
import sys
sys.path.insert(0, 'scripts')
from workflow_support import managed_directory, run

project = Path.cwd()
with managed_directory('release-tests-', external=True, swiftpm=True) as scratch:
    run(['scripts/make-fixtures.sh'], check=True)
    prefix = run([sys.executable, 'scripts/libmpv_build.py'],
                 check=True, capture_output=True, text=True).stdout.strip()
    env = dict(os.environ, MPX_TEST_SCRATCH_PATH=str(scratch),
               MPX_LIBMPV_PREFIX=prefix, MPX_EXPECT_AUDIO_OUTPUT='coreaudio',
               MPX_TEST_VIDEO_PATH=str(project / 'build/fixtures/h264.mp4'),
               MPX_TEST_FIXTURE_DIRECTORY=str(project / 'build/fixtures'))
    run(['scripts/test.sh'], env=env, check=True)
    run([sys.executable, 'scripts/verify-package.py',
         'build/release/mpx-0.1.9-macos-arm64.zip', str(scratch)], env=env, check=True)
    run(['shasum', '-a', '256', '-c', 'SHA256SUMS.txt'], cwd='build/release', check=True)
PY
```

Replace the archive version with the release being checked. This release-verification block owns a new scratch directory and its SwiftPM locks, retains them through both test stages, and removes them on normal exit, failure or catchable termination. Ownership is registered for interruption recovery. It does not delete a caller's existing scratch directory or the release outputs. For local candidate preparation, prefer `scripts/build.sh`.

Verification extracts a temporary copy, checks all binary architectures, signatures and dependency paths, and runs both test bundles against the packaged libraries while sandbox rules deny reads from Homebrew and the selected private libmpv prefix. `MPX_LIBMPV_PREFIX` is required when supplying a test directory. Both test bundles must pass dependency checks before either runs; only system libraries, bundled libraries and the selected Xcode's required test runtimes are allowed. Test subprocesses ignore inherited `DYLD_*` overrides. It leaves the user's Homebrew installation unchanged.
