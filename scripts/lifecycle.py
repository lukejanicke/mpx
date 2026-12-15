#!/usr/bin/env python3
"""Prepare, test, install and clean one identifiable local mpx candidate."""
import argparse
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time

import workflow_support as support
from app_staging import bundle_digest as app_digest
from libmpv_build import pkgconfig_path
import package

PROJECT = Path(__file__).resolve().parent.parent
DEVELOPMENT = PROJECT / 'build/development.noindex'
INSTALLATION = Path('/Applications/mpx.app')
BUNDLE_ID = 'com.lukejanicke.mpx'
LSREGISTER = Path('/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister')
spec = importlib.util.spec_from_file_location('verify_package', PROJECT / 'scripts/verify-package.py')
verifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verifier)


def read_json(path):
    if path.is_symlink():
        raise RuntimeError(f'Refusing symlink: {path}')
    return json.loads(path.read_text())


def app_info(app):
    with (app / 'Contents/Info.plist').open('rb') as stream:
        info = plistlib.load(stream)
    if info.get('CFBundleIdentifier') != BUNDLE_ID or info.get('CFBundleExecutable') != 'mpx-app':
        raise RuntimeError(f'Unexpected app identity: {app}')
    return info


def running_pids(app):
    binary = app / 'Contents/MacOS/mpx-app'
    if not binary.exists():
        return []
    result = subprocess.run(['/usr/sbin/lsof', '-t', str(binary)], text=True,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if result.returncode not in (0, 1) or (result.returncode == 1 and result.stderr.strip()):
        raise RuntimeError(f'Cannot check active app: {app}: {result.stderr.strip()}')
    return sorted(set(int(pid) for pid in result.stdout.split()))


def require_stopped(app):
    if running_pids(app):
        raise RuntimeError(f'Quit {app} before continuing; no running app will be replaced or deleted.')


def quit_app(app):
    if not running_pids(app):
        return
    # Cocoa's normal quit event saves playback history. Never force-kill.
    command = 'tell application ' + json.dumps(str(app)) + ' to quit'
    try:
        support.run(['/usr/bin/osascript', '-e', command], check=True, timeout=20,
                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    except (subprocess.SubprocessError, OSError) as error:
        raise RuntimeError(f'Please quit {app}, then retry.') from error
    for _ in range(40):
        if not running_pids(app):
            return
        time.sleep(0.25)
    require_stopped(app)


def verify_app(app, digest=None):
    app_info(app)
    verifier.verify_app(app)
    actual = app_digest(app)
    if digest is not None and actual != digest:
        raise RuntimeError(f'App differs from the recorded candidate: {app}')
    return actual


def verify_installed_app(app, digest):
    # Moving a bundle out of Documents can carry Finder metadata with it.
    # Normalize only those two attributes on the installed copy, preserving
    # payload, signature and quarantine, then require a direct strict check.
    if app_digest(app) != digest:
        raise RuntimeError(f'App differs from the recorded candidate: {app}')
    for attribute in ('com.apple.ResourceFork', 'com.apple.FinderInfo'):
        support.run(['/usr/bin/xattr', '-drs', attribute, str(app)], check=True)
    support.run(['codesign', '--verify', '--deep', '--strict', str(app)],
                check=True, capture_output=True)
    return verify_app(app, digest)


def sync_app(app):
    """Persist the copied payload before publishing its replacement journal."""
    for path in app.rglob('*'):
        if path.is_file() and not path.is_symlink():
            with path.open('rb') as stream:
                os.fsync(stream.fileno())
    for path in sorted((p for p in app.rglob('*') if p.is_dir() and not p.is_symlink()),
                       key=lambda p: len(p.parts), reverse=True):
        support.sync_directory(path)
    support.sync_directory(app)


def unregister_app(app):
    support.unregister_app(app)


def remove_app(app, expected=None, transaction=None):
    if not app.exists() and not app.is_symlink():
        return
    if app.is_symlink() or not app.is_dir():
        raise RuntimeError(f'Refusing unexpected app path: {app}')
    identity = {'device': app.stat().st_dev, 'inode': app.stat().st_ino}
    started = transaction.get('deleting', {}).get(str(app)) if transaction else None
    if started is not None:
        if started != identity:
            raise RuntimeError(f'App directory changed during interrupted cleanup: {app}')
    elif expected is not None and app_digest(app) != expected:
        raise RuntimeError(f'Refusing to delete changed app: {app}')
    require_stopped(app)
    if started is None:
        unregister_app(app)
    if transaction is not None and started is None:
        transaction.setdefault('deleting', {})[str(app)] = identity
        save_transaction(transaction)
    shutil.rmtree(app)
    support.sync_directory(app.parent)


def launch_app(app, files=()):
    verify_app(app)
    arguments = ['/usr/bin/open', *([] if running_pids(app) else ['-n']), '-a', str(app)]
    if files:
        arguments += ['--', *map(str, files)]
    support.run(arguments, check=True)
    for _ in range(40):
        pids = running_pids(app)
        if pids:
            time.sleep(1)
            if set(pids).intersection(running_pids(app)):
                return
        time.sleep(0.25)
    raise RuntimeError(f'Launch did not produce a stable process at {app}')


def candidate_receipt():
    receipt = read_json(DEVELOPMENT / 'candidate.json')
    if receipt.get('schema') != 1:
        raise RuntimeError('Unsupported candidate receipt')
    verify_app(DEVELOPMENT / 'mpx.app', receipt['sha256'])
    return receipt


def save_transaction(value):
    support.atomic_json(DEVELOPMENT / 'transaction.json', value)


def complete_candidate(transaction):
    verify_app(DEVELOPMENT / 'mpx.app', transaction['new_digest'])
    support.atomic_json(DEVELOPMENT / 'candidate.json', transaction['receipt'])
    remove_app(DEVELOPMENT / 'previous.app', transaction['old_digest'], transaction)
    remove_app(DEVELOPMENT / 'incoming.app', transaction=transaction)
    (DEVELOPMENT / 'transaction.json').unlink()
    support.sync_directory(DEVELOPMENT)


def remove_transient_root():
    """Remove only our fixed metadata after all apps/scratch have been removed."""
    support.recover_scratch()
    registry = DEVELOPMENT / support.REGISTRY_NAME
    if registry.exists() and read_json(registry).get('entries'):
        raise RuntimeError('Scratch is still owned by an active operation; cleanup must wait')
    known_files = {'.mpx-workflow-owner.json', '.scratch-registry.json', 'candidate.json',
                   'transaction.json', '.DS_Store'}
    for path in DEVELOPMENT.iterdir():
        if path.is_symlink():
            raise RuntimeError(f'Refusing symlink during final cleanup: {path}')
        if path.name == 'scratch' and path.is_dir():
            path.rmdir()  # Never sweep unregistered contents.
        elif path.name in known_files and path.is_file():
            continue
        else:
            raise RuntimeError(f'Unrecognised artifact prevents cleanup: {path}')
    # Keep ownership and journal until the last possible moment for retries.
    for name in ('candidate.json', '.DS_Store', '.scratch-registry.json', 'transaction.json',
                 '.mpx-workflow-owner.json'):
        (DEVELOPMENT / name).unlink(missing_ok=True)
    DEVELOPMENT.rmdir()
    support.sync_directory(DEVELOPMENT.parent)


def finish_install(transaction):
    verify_installed_app(INSTALLATION, transaction['new_digest'])
    clean_legacy()
    remove_app(DEVELOPMENT / 'previous.app', transaction['old_digest'], transaction)
    remove_app(DEVELOPMENT / 'incoming.app', transaction=transaction)
    remove_app(DEVELOPMENT / 'mpx.app', transaction['new_digest'], transaction)
    # Outside the transient root: a small installation receipt, never a spare app.
    record = {**transaction['receipt'], 'installed_path': str(INSTALLATION), 'cleanup_complete': False}
    support.atomic_json(PROJECT / 'build/.mpx-last-install.json', record)
    remove_transient_root()
    record['cleanup_complete'] = True
    support.atomic_json(PROJECT / 'build/.mpx-last-install.json', record)


def finish_discard(transaction):
    remove_app(DEVELOPMENT / 'mpx.app', transaction['new_digest'], transaction)
    remove_transient_root()


def recover_transaction():
    journal = DEVELOPMENT / 'transaction.json'
    if not journal.exists():
        last_install = PROJECT / 'build/.mpx-last-install.json'
        if last_install.exists():
            record = read_json(last_install)
            if record.get('cleanup_complete') is False:
                if record.get('installed_path') != str(INSTALLATION):
                    raise RuntimeError('Incomplete installation receipt has an unexpected destination')
                verify_installed_app(INSTALLATION, record['sha256'])
                remove_transient_root()
                record['cleanup_complete'] = True
                support.atomic_json(last_install, record)
                return True
        for name in ('previous.app', 'incoming.app'):
            if (DEVELOPMENT / name).exists():
                raise RuntimeError(f'Unjournalled transaction artifact needs inspection: {DEVELOPMENT / name}')
        return False
    transaction = read_json(journal)
    kind = transaction['kind']
    if kind not in ('candidate', 'install', 'discard'):
        raise RuntimeError('Unknown transaction kind; inspect transaction.json')
    target = INSTALLATION if kind == 'install' else DEVELOPMENT / 'mpx.app'
    if transaction['target'] != str(target):
        raise RuntimeError('Transaction destination does not match this workflow')
    if kind == 'discard':
        if transaction['phase'] != 'validated':
            raise RuntimeError('Invalid discard transaction')
        finish_discard(transaction)
        return 'discard'
    if transaction['phase'] == 'validated':
        (complete_candidate if kind == 'candidate' else finish_install)(transaction)
        return kind == 'install'
    backup = DEVELOPMENT / 'previous.app'
    if backup.exists():
        if app_digest(backup) != transaction['old_digest']:
            raise RuntimeError(f'Rollback copy changed: {backup}')
        quit_app(target)
        remove_app(target, transaction['new_digest'], transaction)
        backup.rename(target)
        support.sync_directory(target.parent)
        support.sync_directory(DEVELOPMENT)
    elif target.exists():
        current = app_digest(target)
        if current == transaction['old_digest']:
            pass  # Replacement had not started.
        elif transaction['old_digest'] is None and (current == transaction['new_digest'] or
                                                   str(target) in transaction.get('deleting', {})):
            quit_app(target)
            remove_app(target, transaction['new_digest'], transaction)
        else:
            raise RuntimeError(f'Cannot safely restore interrupted replacement: {target}')
    elif transaction['old_digest'] is not None:
        raise RuntimeError(f'Previous installation and rollback are missing: {target}')
    remove_app(DEVELOPMENT / 'incoming.app', transaction=transaction)
    journal.unlink()
    support.sync_directory(DEVELOPMENT)
    return False


def replace_app(source, kind, receipt):
    """Journal every destructive boundary; recovery rolls back until validated."""
    target = DEVELOPMENT / 'mpx.app' if kind == 'candidate' else INSTALLATION
    incoming, backup = DEVELOPMENT / 'incoming.app', DEVELOPMENT / 'previous.app'
    for path in (target.parent, target, incoming, backup):
        if path.is_symlink():
            raise RuntimeError(f'Refusing symlink: {path}')
    if incoming.exists() or backup.exists():
        raise RuntimeError('Recover the previous transaction before replacing an app')
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.parent.stat().st_dev != DEVELOPMENT.stat().st_dev:
        raise RuntimeError('Installation and project must be on the same filesystem for atomic replacement')
    if target.exists():
        app_info(target)
        require_stopped(target)
    transaction = {'schema': 1, 'kind': kind, 'target': str(target), 'phase': 'copying',
                   'old_digest': app_digest(target) if target.exists() else None,
                   'new_digest': receipt['sha256'], 'receipt': receipt}
    save_transaction(transaction)
    try:
        # An accepted candidate's quarantine and other extended metadata must
        # survive installation. Only the installed copy's Finder metadata is
        # normalized by verify_installed_app; candidate staging stays clean.
        copy_options = (['--rsrc', '--extattr', '--acl', '--qtn'] if kind == 'install'
                        else ['--norsrc', '--noextattr'])
        support.run(['ditto', *copy_options, str(source), str(incoming)], check=True)
        verify_app(incoming, receipt['sha256'])
        sync_app(incoming)
        transaction['phase'] = 'replacing'
        save_transaction(transaction)
        if target.exists():
            target.rename(backup)
            support.sync_directory(target.parent)
            support.sync_directory(DEVELOPMENT)
        incoming.rename(target)
        support.sync_directory(target.parent)
        support.sync_directory(DEVELOPMENT)
        transaction['phase'] = 'validating'
        save_transaction(transaction)
        if kind == 'install':
            verify_installed_app(target, receipt['sha256'])
            launch_app(target)
        else:
            verify_app(target, receipt['sha256'])
        transaction['phase'] = 'validated'
        save_transaction(transaction)
    except BaseException:
        recover_transaction()
        raise
    (complete_candidate if kind == 'candidate' else finish_install)(transaction)


def build_environment():
    env = dict(os.environ)
    env['PATH'] = '/opt/homebrew/bin:' + env.get('PATH', '')
    result = support.run([sys.executable, str(PROJECT / 'scripts/libmpv_build.py')],
                         env=env, text=True, stdout=subprocess.PIPE, check=True)
    prefix = result.stdout.strip()
    env['MPX_LIBMPV_PREFIX'] = prefix
    env['PKG_CONFIG_PATH'] = prefix + '/lib/pkgconfig:' + pkgconfig_path()
    return env


def source_digest():
    paths = [PROJECT / 'Package.swift']
    for folder in ('Sources', 'Resources', 'Tests', 'scripts', 'dependencies/mpv'):
        paths += [p for p in (PROJECT / folder).rglob('*')
                  if p.is_file() and '__pycache__' not in p.parts and p.suffix != '.pyc']
    return hashlib.sha256(json.dumps([(str(p.relative_to(PROJECT)), package.sha256(p))
                                     for p in sorted(paths)]).encode()).hexdigest()


def compile_app(folder, env):
    support.run(['swift', 'build', '-c', 'release'], cwd=PROJECT, env=env, check=True)
    result = support.run(['swift', 'build', '-c', 'release', '--show-bin-path'],
                         cwd=PROJECT, env=env, check=True, text=True, stdout=subprocess.PIPE)
    app = folder / 'raw/mpx.app'
    (app / 'Contents/MacOS').mkdir(parents=True)
    (app / 'Contents/Resources').mkdir()
    shutil.copy2(Path(result.stdout.strip()) / 'mpx-app', app / 'Contents/MacOS/mpx-app')
    shutil.copy2(PROJECT / 'Resources/Info.plist', app / 'Contents/Info.plist')
    icons = folder / 'icons'
    icons.mkdir()
    support.run(['swift', str(PROJECT / 'scripts/make-icon.swift'), str(icons)], env=env, check=True)
    support.run(['iconutil', '-c', 'icns', str(icons / 'AppIcon.iconset'), '-o',
                 str(app / 'Contents/Resources/AppIcon.icns')], check=True)
    support.run(['xattr', '-cr', str(app)], check=True)
    support.run(['codesign', '--force', '--sign', '-', str(app)], check=True)
    support.run(['codesign', '--verify', '--deep', '--strict', str(app)], check=True)
    return app


@contextmanager
def environment(values):
    previous = os.environ.copy()
    os.environ.clear()
    os.environ.update(values)
    try:
        yield
    finally:
        os.environ.clear()
        os.environ.update(previous)


def run_tests(env, scratch, extra=()):
    support.run([sys.executable, '-m', 'unittest', 'discover', '-s', 'Tests/PackagingTests'],
                cwd=PROJECT, env=env, check=True)
    support.run(['swift', 'test', '--scratch-path', str(scratch), *extra], cwd=PROJECT, env=env, check=True)


def prepare():
    require_stopped(DEVELOPMENT / 'mpx.app')
    initial_source = source_digest()
    env = build_environment()
    support.run([str(PROJECT / 'scripts/make-fixtures.sh')], cwd=PROJECT, env=env, check=True)
    env.update(MPX_TEST_VIDEO_PATH=str(PROJECT / 'build/fixtures/h264.mp4'),
               MPX_TEST_FIXTURE_DIRECTORY=str(PROJECT / 'build/fixtures'),
               MPX_EXPECT_AUDIO_OUTPUT='coreaudio')
    # Local acceptance never silently uses the hosted-runner display skips.
    env.pop('MPX_ALLOW_NO_OPENGL_TESTS', None)
    with support.managed_directory('prepare-') as work, support.managed_directory('tests-', external=True, swiftpm=True) as scratch:
        run_tests(env, scratch)
        raw = compile_app(work, env)
        candidate = work / 'candidate/mpx.app'
        with environment(env):
            package.main(raw, candidate_path=candidate)
            archive = work / 'candidate.zip'
            support.run(['ditto', '-c', '-k', '--norsrc', '--noextattr', '--keepParent',
                         str(candidate), str(archive)], check=True)
            verifier.verify(archive, scratch)
        if source_digest() != initial_source:
            raise RuntimeError('Source changed during preparation; prepare again before user testing')
        info = app_info(candidate)
        receipt = {'schema': 1, 'sha256': verify_app(candidate), 'source_sha256': initial_source,
                   'version': info['CFBundleShortVersionString'], 'build': info['CFBundleVersion'],
                   'prepared_at': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime()),
                   'private_prefix': env['MPX_LIBMPV_PREFIX'], 'tests': 'local and bundled-library suites passed'}
        replace_app(candidate, 'candidate', receipt)
    print(f"Ready for user testing: {DEVELOPMENT / 'mpx.app'}\nCandidate SHA-256: {receipt['sha256']}")
    print('Launch with bin/mpx. After acceptance: scripts/install.sh --accepted ' + receipt['sha256'])


def package_release():
    env = build_environment()
    with support.managed_directory('release-') as work, environment(env):
        raw = compile_app(work, env)
        package.main(raw, PROJECT / 'build/release')


def test(extra):
    if any(argument == '--scratch-path' or argument.startswith('--scratch-path=') for argument in extra):
        raise RuntimeError('Use MPX_TEST_SCRATCH_PATH for caller-owned test scratch; '
                           '--scratch-path would bypass managed scratch ownership')
    env = build_environment()
    provided = env.get('MPX_TEST_SCRATCH_PATH')
    if provided:
        supplied = Path(provided).expanduser().absolute()
        if supplied.is_symlink():
            raise RuntimeError(f'Refusing symlink test scratch: {supplied}')
        scratch = supplied.parent.resolve() / supplied.name
        if scratch.is_symlink():
            raise RuntimeError(f'Refusing symlink-routed test scratch: {scratch}')
        run_tests(env, scratch, extra)
        print(f'Caller-owned test scratch retained: {scratch}')
    else:
        with support.managed_directory('tests-', external=True, swiftpm=True) as scratch:
            run_tests(env, scratch, extra)
        print('Temporary test build removed.')


def install(accepted):
    receipt = candidate_receipt()
    if accepted != receipt['sha256']:
        raise RuntimeError('Acceptance does not identify the current candidate; test and accept this candidate first')
    quit_app(DEVELOPMENT / 'mpx.app')
    quit_app(INSTALLATION)
    replace_app(DEVELOPMENT / 'mpx.app', 'install', receipt)
    print(f"Installed {INSTALLATION} (version {receipt['version']}, build {receipt['build']}). Temporary builds removed.")


def legacy_path(value):
    """Explicit adoption only; never discover deletion targets with a glob."""
    supplied = Path(value).expanduser().absolute()
    if supplied.is_symlink():
        raise RuntimeError(f'Refusing symlink legacy artifact: {supplied}')
    path = supplied.parent.resolve() / supplied.name
    build_names = {'mpx.app', 'mpx 2.app', 'mpx.zip', 'AppIcon.iconset',
                   '.mpx-adopted-state.json', '.mpx-adopted-package.log'}
    allowed = path.parent == PROJECT / 'build' and path.name in build_names
    temporary_parents = {Path(tempfile.gettempdir()).resolve(), Path('/private/tmp')}
    if path.parent in temporary_parents:
        allowed |= (path.name.startswith('mpx-tests.') and path.is_dir())
        allowed |= (path.name.startswith('mpx-') and path.suffix == '.log' and path.is_file())
    if not allowed:
        raise RuntimeError(f'Path is outside the supported legacy cleanup scope: {path}')
    return path


def artifact_digest(path):
    return app_digest(path) if path.is_dir() else package.sha256(path)


def track_legacy(paths):
    record_path = PROJECT / 'build/.mpx-owned-legacy.json'
    entries = read_json(record_path) if record_path.exists() else []
    for value in paths:
        path = legacy_path(value)
        entry = {'path': str(path), 'sha256': artifact_digest(path), 'directory': path.is_dir()}
        previous = next((item for item in entries if item['path'] == str(path)), None)
        if previous and previous != entry:
            raise RuntimeError(f'Previously recorded artifact changed: {path}')
        if previous is None:
            entries.append(entry)
    support.atomic_json(record_path, entries)
    print('Recorded explicit legacy artifacts for cleanup after accepted installation.')


def clean_legacy():
    record_path = PROJECT / 'build/.mpx-owned-legacy.json'
    if not record_path.exists():
        return
    entries = read_json(record_path)
    # Validate the entire set before deleting any entry.
    for entry in entries:
        raw = Path(entry['path'])
        if not raw.exists() and not raw.is_symlink():
            continue
        path = legacy_path(raw)
        identity = {'device': path.stat().st_dev, 'inode': path.stat().st_ino}
        started = entry.get('deleting')
        if (path.is_dir() != entry['directory'] or
                (started != identity if started else artifact_digest(path) != entry['sha256'])):
            raise RuntimeError(f'Legacy artifact changed; inspect before cleanup: {path}')
        result = subprocess.run(['/usr/sbin/lsof', '-t', *(['+D'] if path.is_dir() else []), str(path)],
                                capture_output=True, text=True)
        if result.stdout.strip() or result.returncode not in (0, 1) or result.stderr.strip():
            raise RuntimeError(f'Legacy artifact may be in use; retained: {path}')
    for entry in entries:
        path = Path(entry['path'])
        if not path.exists():
            continue
        started = entry.get('deleting')
        if started is None:
            # Unregister before recording deletion intent so retries can handle
            # a bundle whose metadata has already been partially removed.
            if path.suffix == '.app':
                unregister_app(path)
            entry['deleting'] = {'device': path.stat().st_dev, 'inode': path.stat().st_ino}
            support.atomic_json(record_path, entries)
        if path.suffix == '.app':
            require_stopped(path)
            shutil.rmtree(path)
        elif path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink()
        support.sync_directory(path.parent)
    record_path.unlink()
    support.sync_directory(record_path.parent)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('prepare')
    commands.add_parser('package')
    commands.add_parser('test').add_argument('swift_arguments', nargs=argparse.REMAINDER)
    commands.add_parser('launch').add_argument('files', nargs='*', type=Path)
    commands.add_parser('install').add_argument('--accepted', required=True, help='SHA-256 of the user-accepted candidate')
    commands.add_parser('clean').add_argument('--discard', required=True, help='SHA-256 of the candidate explicitly being discarded')
    commands.add_parser('status')
    commands.add_parser('track-legacy').add_argument('paths', nargs='+', type=Path)
    args = parser.parse_args()
    if args.command == 'status' and not DEVELOPMENT.exists():
        last_install = PROJECT / 'build/.mpx-last-install.json'
        if not last_install.exists() or read_json(last_install).get('cleanup_complete') is not False:
            print('No temporary candidate or managed scratch remains.')
            return
    with support.workflow_lock():
        completed_install = recover_transaction()
        if completed_install and args.command in ('install', 'clean', 'status'):
            if completed_install == 'discard':
                print('Recovered candidate discard; temporary artifacts removed.')
            else:
                print(f'Recovered completed installation at {INSTALLATION}; temporary builds removed.')
            return
        if not DEVELOPMENT.exists():
            if args.command == 'status':
                print('Recovered completed installation; temporary builds removed.')
                return
            support.ensure_development()
        if args.command == 'prepare':
            prepare()
        elif args.command == 'package':
            package_release()
        elif args.command == 'test':
            extra = args.swift_arguments
            test(extra[1:] if extra[:1] == ['--'] else extra)
        elif args.command == 'launch':
            candidate_receipt()
            files = [p.expanduser().resolve(strict=True) for p in args.files]
            if any(not p.is_file() for p in files):
                raise RuntimeError('Only local media files may be opened')
            launch_app(DEVELOPMENT / 'mpx.app', files)
            print(f"Running candidate: {DEVELOPMENT / 'mpx.app'}")
        elif args.command == 'install':
            install(args.accepted)
        elif args.command == 'clean':
            receipt = candidate_receipt()
            if receipt['sha256'] != args.discard:
                raise RuntimeError('Discard identity does not match the current candidate')
            transaction = {'schema': 1, 'kind': 'discard', 'phase': 'validated',
                           'target': str(DEVELOPMENT / 'mpx.app'), 'new_digest': args.discard,
                           'old_digest': None, 'receipt': receipt}
            save_transaction(transaction)
            finish_discard(transaction)
            print('Discarded candidate and removed temporary artifacts.')
        elif args.command == 'status':
            receipt = candidate_receipt() if (DEVELOPMENT / 'candidate.json').exists() else None
            print(json.dumps({'candidate': receipt, 'transient_root': str(DEVELOPMENT)}, indent=2))
        elif args.command == 'track-legacy':
            track_legacy(args.paths)


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error))
