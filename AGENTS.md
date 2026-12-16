# Working on mpx

mpx is a native Swift/AppKit video player for Apple silicon and macOS 27 or later, backed by a pinned patched libmpv. Read [README.md](README.md) for app behaviour and [PACKAGING.md](PACKAGING.md) before building, testing, installing or releasing. Consult the local `DESIGN.md`, when present, for interface decisions.

Inspect the relevant source and scripts before changing them. Preserve existing conventions and unrelated working-tree changes. Keep fixes focused and verify behaviour with the relevant tests. Use clear Markdown for project documentation.

## Required update lifecycle

Every app update must follow **prepare → user test → accept → install → clean**. Documentation-only work does not require an app build or installation.

1. Run `scripts/build.sh` to prepare one self-contained candidate at `build/development.noindex/mpx.app`. This runs the local and bundled-library test suites and records the app version, build number and payload SHA-256 in `candidate.json`. The payload identity covers paths, bytes, links and modes, excluding filesystem extended metadata. Use the recorded identity when presenting the candidate for acceptance.
2. Launch that exact candidate with `bin/mpx` and state its path. The launcher verifies the recorded app and checks the running executable location. Keep the current installed app until the user accepts the candidate. Quit a running candidate cleanly before replacing it; do not accumulate additional named copies or background cleanup waiters.
3. Wait for explicit user acceptance. Acceptance of the identified candidate authorises replacing `/Applications/mpx.app` and cleaning the workflow's temporary artifacts as one operation. Do not ask separately for routine installation or cleanup already covered by that acceptance. If the user requests more changes, prepare a new candidate for testing.
4. Run `scripts/install.sh --accepted SHA256` with the identity explicitly accepted by the user. The helper verifies that candidate, quits running copies cleanly, replaces `/Applications/mpx.app`, and checks the installed contents, signature, dependencies and launch. It retains the old installation until validation succeeds and restores it if replacement fails. Do not rebuild, repackage or modify the accepted candidate, or force-quit processes without authorisation.
5. After successful installation, unregister discarded temporary apps from Launch Services and remove the workflow's temporary apps, archives, test builds, staging and rollback material. Verify `build/development.noindex/` is empty or absent and any recorded external scratch paths are gone. Report the installed path/version and cleanup result. An update is not finalised while this cleanup remains incomplete.

The commands, cache policy and recovery behaviour are documented in [PACKAGING.md](PACKAGING.md#local-update-workflow). Use the managed helpers rather than ad hoc build/install commands. Check status with `python3 scripts/lifecycle.py status`; discard a candidate only when authorised, using `python3 scripts/lifecycle.py clean --discard SHA256`. An identity argument identifies an artifact; it does not substitute for the user’s acceptance or discard instruction.

## Artifact ownership and recovery

- Keep the candidate, intermediate compilation output, icons and rollback material under `build/development.noindex/`. Maintain one current candidate. Registered external scratch is limited to package signing/verification and XCTest; staging or rollback copies may exist only while their operation needs them.
- Retain only the reusable caches and test inputs described in `PACKAGING.md`; prune obsolete dependency generations only when no retained app, active process or build references them. Do not retain spare app bundles or temporary app archives as caches.
- Package signing and verification use registered system-temporary scratch, as does XCTest. File Provider can reattach Finder metadata while signing or after copying into Documents; `.noindex` does not prevent this. Signature checks try the original app first. Only a Finder/resource-fork metadata error permits checking an equal-payload, metadata-free temporary copy; the helper then confirms the original payload is unchanged. It never re-signs the candidate or removes the original app’s metadata or quarantine. Keep signature and launch verification enabled. Ownership records drive cleanup on normal completion, failure and catchable termination, with abandoned owned scratch recovered on the next invocation.
- Do not delete caller-provided test scratch that this workflow does not own. Workflow-owned scratch shared between tests and packaged-library verification must survive until both finish, then be removed with its registered SwiftPM lock files by the owning workflow. Preserve shared compilation-cache locks.
- Scope deletion to verified workflow-owned paths. Guard against unexpected paths, symlinks and active processes. Never sweep unrelated system temporary files, installed apps, source files, preferences or playback history.
- Inventory leftovers from the old scripts before a one-time cleanup and obtain explicit authorisation for the identified deletion set. Record already-authorised, task-owned leftovers with `python3 scripts/lifecycle.py track-legacy PATH...` so accepted installation also cleans those exact artifacts. The helpers refuse nonempty unowned staging directories and do not sweep legacy builds automatically.
- If recovery or cleanup fails, report the exact remaining paths and required action. Never report successful finalisation while retaining unexplained temporary copies.

## Verification and publication

Compilation and tests use the private libmpv prefix and Homebrew. The managed candidate and installed app bundle their playback libraries. Do not install a raw executable or dependency-bound intermediate app. Preserve the pinned recipe, bundled libraries, source provenance and licence notices.

Run checks appropriate to the change. A public release also requires the full local test suite and playback inspection on a supported physical Mac; hosted-runner display skips do not replace that coverage. Before tagging, push `main` and require a passing manual run of the release workflow on the exact commit to be tagged, as described in `PACKAGING.md`; a pushed tag cannot be reused. Follow the version and changelog rules in `PACKAGING.md`.

User acceptance for local installation does not authorise GitHub publication. Verify repository ownership, effective Git author, signing identity and GitHub authentication as required by the user's Git instructions. Preserve existing remotes and identity configuration; do not change global Git configuration. Do not push, publish, create a pull request or push a release tag without explicit authorisation.

## No names

Do not refer to the repository owner by name, username or email address in files, commit messages, branch names, pull requests, issues or code comments, and omit tool-generated lines such as "Requested by". Use the passive voice instead, for example "Fixed after a report that the export failed"; where a sentence needs an actor, write "the maintainer". Use short kebab-case branch names that describe the change. You may prefix the name with a GitHub issue number, as in `12-fix-panel-roles`.
