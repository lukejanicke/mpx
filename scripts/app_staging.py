"""Owned signing scratch and signature checks for File Provider locations."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
from workflow_support import managed_directory


def temporary_app_directory(prefix, external=True):
    # File Provider reattaches FinderInfo while bundled libraries are signed.
    # The registry owns this external exception and recovers interrupted runs.
    return managed_directory(prefix, external=external)


def bundle_digest(app):
    """Hash payload names, bytes, links and modes; exclude filesystem metadata."""
    app = Path(app)
    if app.is_symlink() or not app.is_dir():
        raise RuntimeError(f'Expected a real app directory: {app}')
    entries = []
    for path in sorted(app.rglob('*')):
        relative = str(path.relative_to(app))
        mode = stat.S_IMODE(path.lstat().st_mode)
        if path.is_symlink():
            if not path.resolve().is_relative_to(app.resolve()):
                raise RuntimeError(f'External app symlink: {path}')
            entries.append((relative, mode, 'link', os.readlink(path)))
        elif path.is_file():
            with path.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            entries.append((relative, mode, 'file', digest))
        elif path.is_dir():
            entries.append((relative, mode, 'directory'))
        else:
            raise RuntimeError(f'Unexpected app entry: {path}')
    return hashlib.sha256(json.dumps(entries, separators=(',', ':')).encode()).hexdigest()


def verify_signature(app):
    """Strictly verify the payload even if File Provider adds Finder metadata.

    The fallback copies without extended attributes and verifies equal payload
    identities before checking the signature. It never resigns or changes the
    original app, and never clears its quarantine or other security metadata.
    """
    app = Path(app)
    command = ['codesign', '--verify', '--deep', '--strict', str(app)]
    try:
        subprocess.run(command, check=True, capture_output=True)
        return
    except subprocess.CalledProcessError as error:
        detail = error.stderr or b''
        if isinstance(detail, bytes):
            detail = detail.decode(errors='replace')
        if 'resource fork, Finder information, or similar detritus not allowed' not in detail:
            raise
    digest = bundle_digest(app)
    with temporary_app_directory('signature-check-') as staging:
        clean = Path(staging) / 'mpx.app'
        subprocess.run(['ditto', '--norsrc', '--noextattr', str(app), str(clean)], check=True)
        if bundle_digest(clean) != digest:
            raise RuntimeError('Signature-check copy does not match the candidate payload')
        subprocess.run(['codesign', '--verify', '--deep', '--strict', str(clean)],
                       check=True, capture_output=True)
        if bundle_digest(app) != digest:
            raise RuntimeError('Candidate changed during signature verification')
