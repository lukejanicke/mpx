"""Owned, recoverable scratch directories and a shared local-workflow lock."""
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import uuid


PROJECT = Path(__file__).resolve().parent.parent
DEVELOPMENT = PROJECT / "build/development.noindex"
OWNER_NAME = ".mpx-workflow-owner.json"
REGISTRY_NAME = ".scratch-registry.json"
SCRATCH_OWNER_NAME = ".mpx-scratch-owner.json"
LOCK_ENV = "MPX_WORKFLOW_LOCK_FD"
LSREGISTER = Path("/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister")
LSOF = Path("/usr/sbin/lsof")
SCRATCH_BUSY_TIMEOUT = 2.0
SCRATCH_BUSY_POLL = 0.1

_thread_lock = threading.RLock()
_lock_fd = None
_lock_depth = 0
_active_tokens = set()
_process_lock = threading.RLock()
_processes = {}
_cancelled = False
_cancelling = False
_spawning = False
_pending_signal = None
_CANCEL_SIGNALS = (signal.SIGHUP, signal.SIGINT, signal.SIGTERM)


def _no_symlinks(path):
    path = Path(path)
    if not path.is_absolute() or Path(os.path.abspath(path)) != path:
        raise RuntimeError(f"Expected a normal absolute workflow path: {path}")
    for part in [*reversed(path.parents), path]:
        if part.is_symlink():
            raise RuntimeError(f"Refusing symlink in workflow path: {part}")
    return path


def sync_directory(path):
    """Persist directory-entry changes after publishing or removing metadata."""
    path = _no_symlinks(Path(path))
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def atomic_json(path, data):
    """Replace a JSON file atomically without following a destination symlink."""
    path = _no_symlinks(Path(path))
    if not path.parent.is_dir():
        raise RuntimeError(f"Missing workflow metadata directory: {path.parent}")
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            os.chmod(temporary, 0o600)
            json.dump(data, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        _no_symlinks(path)
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        if temporary.exists():
            temporary.unlink()
            sync_directory(path.parent)


def _read_json(path):
    _no_symlinks(path)
    try:
        with path.open(encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError, ValueError) as error:
        raise RuntimeError(f"Cannot read workflow ownership metadata: {path}") from error


def _ensure_development():
    root = _no_symlinks(DEVELOPMENT)
    if not root.exists():
        root.mkdir()
        sync_directory(root.parent)
    marker = _no_symlinks(root / OWNER_NAME)
    if not marker.exists():
        if any(root.iterdir()):
            raise RuntimeError(f"Refusing nonempty unowned workflow directory: {root}")
        atomic_json(marker, {"schema": 1, "project": str(PROJECT), "token": uuid.uuid4().hex})
    owner = _read_json(marker)
    if (not isinstance(owner, dict) or owner.get("schema") != 1
            or owner.get("project") != str(PROJECT)
            or not re.fullmatch(r"[0-9a-f]{32}", str(owner.get("token", "")))):
        raise RuntimeError(f"Workflow directory belongs to another owner: {root}")
    return owner


def ensure_development():
    """Initialize an empty root, or validate this checkout's existing root."""
    with workflow_lock():
        _ensure_development()
        return DEVELOPMENT


def _lock_path():
    project = _no_symlinks(PROJECT)
    if not project.is_dir():
        raise RuntimeError(f"Missing project directory: {project}")
    build = _no_symlinks(project / "build")
    if not build.exists():
        build.mkdir()
        sync_directory(project)
    return _no_symlinks(build / ".mpx-workflow.lock")


def _validate_lock_fd(fd, path):
    try:
        opened, named = os.fstat(fd), path.stat(follow_symlinks=False)
    except OSError as error:
        raise RuntimeError("Invalid inherited workflow lock descriptor") from error
    if (not stat.S_ISREG(opened.st_mode) or not stat.S_ISREG(named.st_mode)
            or opened.st_uid != os.getuid()
            or (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino)):
        raise RuntimeError("Inherited workflow lock does not match this checkout")


@contextmanager
def _termination_signals():
    global _cancelled, _cancelling
    if threading.current_thread() is not threading.main_thread():
        yield
        return

    def terminate(signum, frame):
        global _cancelled, _cancelling, _pending_signal
        if _cancelling:
            return
        if _spawning:
            _cancelled, _pending_signal = True, signum
            return
        _cancelled, _cancelling = True, True
        try:
            with _process_lock:
                active = list(_processes.values())
            _terminate_processes(active)
        finally:
            _cancelling = False
        if signum == signal.SIGINT:
            raise KeyboardInterrupt
        raise SystemExit(128 + signum)

    previous_cancelled = _cancelled
    _cancelled = False
    previous = {sig: signal.getsignal(sig) for sig in _CANCEL_SIGNALS}
    try:
        for sig in previous:
            signal.signal(sig, terminate)
        yield
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        _cancelled = previous_cancelled


@contextmanager
def workflow_lock():
    """Serialize operations; nested children share the same inherited flock."""
    global _lock_fd, _lock_depth
    with _thread_lock:
        if _lock_depth:
            _validate_lock_fd(_lock_fd, _lock_path())
            _lock_depth += 1
            try:
                yield
            finally:
                _lock_depth -= 1
            return
        path = _lock_path()
        inherited = os.environ.get(LOCK_ENV)
        owned = inherited is None
        fd = None
        try:
            if owned:
                fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
                _validate_lock_fd(fd, path)
                fcntl.flock(fd, fcntl.LOCK_EX)
                _validate_lock_fd(fd, path)
            else:
                try:
                    fd = int(inherited)
                except (TypeError, ValueError) as error:
                    raise RuntimeError("Invalid inherited workflow lock descriptor") from error
                _validate_lock_fd(fd, path)
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as error:
                    raise RuntimeError("Inherited descriptor does not hold the workflow lock") from error
            _lock_fd, _lock_depth = fd, 1
            with _termination_signals():
                _ensure_development()
                if owned:
                    _recover_scratch()
                yield
        finally:
            _lock_fd, _lock_depth = None, 0
            if owned and fd is not None:
                # Closing, rather than explicitly unlocking, preserves the lock
                # if a still-running subprocess inherited the open description.
                os.close(fd)


def _process_alive_in_group(process, grouped):
    process.poll()  # Reap an exited group leader before checking descendants.
    if not grouped:
        return process.returncode is None
    try:
        os.killpg(process.pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # macOS can transiently report EPERM while a terminated group exits.
        # Confirm membership rather than assuming it is safe to discard files.
        result = subprocess.run(["/bin/ps", "-g", str(process.pid), "-o", "pid=,stat="],
                                capture_output=True, text=True)
        if result.returncode not in (0, 1) or result.stderr.strip():
            raise RuntimeError(f"Cannot inspect owned command group {process.pid}")
        return any(len(fields := line.split()) >= 2 and not fields[1].startswith("Z")
                   for line in result.stdout.splitlines())


def _signal_process(process, grouped, signum):
    try:
        if grouped:
            os.killpg(process.pid, signum)
        elif process.poll() is None:
            process.send_signal(signum)
    except ProcessLookupError:
        pass
    except PermissionError:
        if _process_alive_in_group(process, grouped):
            raise


def _terminate_processes(processes):
    """Stop owned command groups before their scratch directories are removed."""
    for process, grouped in processes:
        _signal_process(process, grouped, signal.SIGTERM)
    deadline = time.monotonic() + 2
    while any(_process_alive_in_group(*item) for item in processes) and time.monotonic() < deadline:
        time.sleep(0.02)
    for process, grouped in processes:
        if _process_alive_in_group(process, grouped):
            _signal_process(process, grouped, signal.SIGKILL)
        process.wait(timeout=2)


def run(args, **kwargs):
    """subprocess.run semantics with inherited locking and owned process groups.

    Cancelling a workflow stops all registered command groups, including worker
    threads, before executor shutdown or scratch cleanup can wait on them.
    """
    global _spawning, _pending_signal
    requested_environment = kwargs.pop("env", None)
    environment = dict(os.environ if requested_environment is None else requested_environment)
    fd = _lock_fd
    if fd is None and LOCK_ENV in os.environ:
        try:
            fd = int(os.environ[LOCK_ENV])
        except ValueError as error:
            raise RuntimeError("Invalid inherited workflow lock descriptor") from error
    if fd is not None:
        _validate_lock_fd(fd, _lock_path())
        environment[LOCK_ENV] = str(fd)
        kwargs["pass_fds"] = tuple(set(kwargs.get("pass_fds", ())) | {fd})
    else:
        environment.pop(LOCK_ENV, None)
    input_value = kwargs.pop("input", None)
    timeout = kwargs.pop("timeout", None)
    check = kwargs.pop("check", False)
    capture = kwargs.pop("capture_output", False)
    if input_value is not None:
        if kwargs.get("stdin") is not None:
            raise ValueError("stdin and input arguments may not both be used")
        kwargs["stdin"] = subprocess.PIPE
    if capture:
        if kwargs.get("stdout") is not None or kwargs.get("stderr") is not None:
            raise ValueError("stdout/stderr cannot be combined with capture_output")
        kwargs["stdout"] = kwargs["stderr"] = subprocess.PIPE
    if "process_group" not in kwargs:
        kwargs.setdefault("start_new_session", True)
    grouped = kwargs.get("start_new_session", False) or kwargs.get("process_group") == 0
    process = None
    try:
        with _process_lock:
            if _cancelled and threading.current_thread() is not threading.main_thread():
                raise RuntimeError("Workflow cancelled; no additional worker commands will start")
            main_thread = threading.current_thread() is threading.main_thread()
            if main_thread:
                _spawning = True
            try:
                process = subprocess.Popen(args, env=environment, **kwargs)
                _processes[process.pid] = (process, grouped)
            finally:
                if main_thread:
                    _spawning = False
            if main_thread and _pending_signal is not None:
                pending, _pending_signal = _pending_signal, None
                signal.raise_signal(pending)
        stdout, stderr = process.communicate(input_value, timeout=timeout)
        # A successful command must not leave detached build workers behind.
        if _process_alive_in_group(process, grouped):
            _terminate_processes([(process, grouped)])
        if check and process.returncode:
            raise subprocess.CalledProcessError(process.returncode, args, output=stdout, stderr=stderr)
        return subprocess.CompletedProcess(args, process.returncode, stdout, stderr)
    except BaseException:
        if process is not None:
            _terminate_processes([(process, grouped)])
        raise
    finally:
        if process is not None:
            with _process_lock:
                _processes.pop(process.pid, None)
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    stream.close()


def _registry(owner):
    path = _no_symlinks(DEVELOPMENT / REGISTRY_NAME)
    if not path.exists():
        return {"schema": 1, "owner": owner["token"], "entries": []}
    registry = _read_json(path)
    if (not isinstance(registry, dict) or registry.get("schema") != 1
            or registry.get("owner") != owner["token"]
            or not isinstance(registry.get("entries"), list)
            or any(not isinstance(entry, dict) for entry in registry["entries"])):
        raise RuntimeError(f"Invalid scratch registry: {path}")
    return registry


def _save_registry(registry):
    atomic_json(DEVELOPMENT / REGISTRY_NAME, registry)


def _validate_entry(entry, owner):
    if not isinstance(entry, dict):
        raise RuntimeError("Invalid scratch ownership entry")
    token = entry.get("token")
    if not isinstance(token, str) or not re.fullmatch(r"[0-9a-f]{32}", token):
        raise RuntimeError("Invalid scratch ownership token")
    path = _no_symlinks(Path(entry.get("path", "")))
    if (not path.name.startswith("mpx-") or not path.name.endswith(f"-{token}.noindex")
            or not isinstance(entry.get("pid"), int) or entry["pid"] <= 0
            or entry.get("owner") != owner["token"]):
        raise RuntimeError(f"Invalid scratch ownership record: {path}")
    if not entry.get("external") and path.parent != DEVELOPMENT / "scratch":
        raise RuntimeError(f"Scratch directory is outside the owned root: {path}")
    if entry.get("external") and str(path.parent) != entry.get("parent"):
        raise RuntimeError(f"External scratch parent does not match its record: {path}")
    if "swiftpm_locks" in entry and (not entry.get("external") or
            entry["swiftpm_locks"] != [str(p) for p in swiftpm_lock_paths(path)]):
        raise RuntimeError(f"Unexpected SwiftPM lock ownership record: {path}")
    if entry.get("state") not in (None, "deleting"):
        raise RuntimeError(f"Unexpected scratch recovery state: {path}")
    if entry.get("state") == "deleting" and any(
            type(entry.get(field)) is not int for field in ("device", "inode")):
        raise RuntimeError(f"Missing scratch deletion identity: {path}")
    return path


def swiftpm_lock_paths(scratch):
    """SwiftPM's two scratch-specific locks, excluding shared cache locks.

    TSCBasic.FileLock.prepareLock flattens the resource path into the temporary
    directory and keeps its final NAME_MAX UTF-8 bytes. External test scratch
    shares that temporary parent. These names include our unique scratch token.
    """
    scratch = Path(scratch)
    paths = (scratch, scratch / "workspace-state.json")
    return [scratch.parent / ((str(path).replace("/", "_").replace(":", "_") + ".lock")
                              .encode()[-255:].decode(errors="ignore")) for path in paths]


def unregister_app(app):
    """Unregister a discarded bundle; only an already-absent entry is benign."""
    if not LSREGISTER.is_file():
        return
    result = run([str(LSREGISTER), "-u", str(app)], capture_output=True, text=True)
    if result.returncode and not (result.returncode == 1 and "-10814" in result.stderr):
        raise subprocess.CalledProcessError(result.returncode, result.args,
                                            output=result.stdout, stderr=result.stderr)


def _remove_swiftpm_locks(entry):
    for value in entry.get("swiftpm_locks", []):
        path = _no_symlinks(Path(value))
        if not path.exists():
            continue
        descriptor = os.open(path, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            identity = os.fstat(descriptor)
            if (not stat.S_ISREG(identity.st_mode) or identity.st_uid != os.getuid()
                    or identity.st_size != 0 or identity.st_nlink != 1):
                raise RuntimeError(f"Unexpected SwiftPM lock file; retained: {path}")
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise RuntimeError(f"SwiftPM lock is still in use; retained: {path}") from error
            if LSOF.is_file():
                result = subprocess.run([str(LSOF), "-t", str(path)], capture_output=True,
                                        text=True, timeout=SCRATCH_BUSY_TIMEOUT)
                if (result.returncode not in (0, 1) or result.stderr.strip()
                        or any(pid != str(os.getpid()) for pid in result.stdout.split())):
                    raise RuntimeError(f"SwiftPM lock may be in use; retained: {path}")
            current = path.stat(follow_symlinks=False)
            if (current.st_dev, current.st_ino) != (identity.st_dev, identity.st_ino):
                raise RuntimeError(f"SwiftPM lock changed before deletion; retained: {path}")
            path.unlink()
            sync_directory(path.parent)
        finally:
            os.close(descriptor)


def _process_alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _remove_entry(entry, owner):
    path = _validate_entry(entry, owner)
    if not path.exists():
        _remove_swiftpm_locks(entry)
        return
    if not path.is_dir():
        raise RuntimeError(f"Owned scratch path is no longer a directory: {path}")
    identity = path.stat(follow_symlinks=False)
    deleting = entry.get("state") == "deleting"
    if deleting and (identity.st_dev, identity.st_ino) != (entry["device"], entry["inode"]):
        raise RuntimeError(f"Scratch directory changed during deletion; retained: {path}")
    marker_path = _no_symlinks(path / SCRATCH_OWNER_NAME)
    if not marker_path.exists() and not deleting:
        # The registry predates mkdir. Recover the creation boundary only with
        # rmdir, which cannot remove any subsequently added or unowned content.
        try:
            path.rmdir()
        except OSError as error:
            raise RuntimeError(f"Missing scratch ownership marker; retained for inspection: {path}") from error
        sync_directory(path.parent)
        _remove_swiftpm_locks(entry)
        return
    expected = {"schema": 1, "project": str(PROJECT), "owner": owner["token"], "token": entry["token"]}
    if marker_path.exists() and _read_json(marker_path) != expected:
        raise RuntimeError(f"Scratch ownership changed; refusing cleanup: {path}")
    if LSOF.is_file():
        deadline = time.monotonic() + SCRATCH_BUSY_TIMEOUT
        while True:
            try:
                locks = [p for p in entry.get("swiftpm_locks", []) if Path(p).exists()]
                result = subprocess.run([str(LSOF), "-t", "+D", str(path), *locks], capture_output=True,
                                        text=True, timeout=max(0.001, deadline - time.monotonic()))
            except subprocess.TimeoutExpired as error:
                raise RuntimeError(f"Timed out checking active scratch; retained for recovery: {path}") from error
            if result.returncode not in (0, 1) or result.stderr.strip():
                raise RuntimeError(f"Cannot check whether scratch directory is in use: {path}")
            if not result.stdout.strip():
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError(f"Scratch directory is still in use; retained for recovery: {path}")
            # Finder/File Provider scanners can retain a handle briefly after
            # an operation ends. Bound the wait; never remove a busy directory.
            time.sleep(min(SCRATCH_BUSY_POLL, remaining))
    if LSREGISTER.is_file():
        for folder, dirs, _ in os.walk(path, followlinks=False):
            for name in dirs:
                app = Path(folder) / name
                if name.endswith(".app") and not app.is_symlink():
                    unregister_app(app)
    _no_symlinks(path)
    current = path.stat(follow_symlinks=False)
    if (current.st_dev, current.st_ino) != (identity.st_dev, identity.st_ino):
        raise RuntimeError(f"Scratch directory changed before deletion; retained: {path}")
    if not deleting:
        entry.update(state="deleting", device=identity.st_dev, inode=identity.st_ino)
        registry = _registry(owner)
        matches = [index for index, item in enumerate(registry["entries"])
                   if item.get("path") == str(path) and item.get("token") == entry["token"]]
        if len(matches) != 1:
            raise RuntimeError(f"Scratch ownership record changed before deletion: {path}")
        registry["entries"][matches[0]] = entry
        # rmtree may remove the marker before it is interrupted. The durable
        # deletion intent and directory inode authorize only that same retry.
        _save_registry(registry)
    shutil.rmtree(path)
    sync_directory(path.parent)
    _remove_swiftpm_locks(entry)


def remove_owned(path):
    """Remove only a registered scratch directory with matching ownership."""
    path = _no_symlinks(Path(path))
    with workflow_lock():
        owner = _ensure_development()
        registry = _registry(owner)
        matches = [entry for entry in registry["entries"] if entry.get("path") == str(path)]
        if len(matches) != 1:
            if not matches and not path.exists():
                return
            raise RuntimeError(f"Refusing cleanup of unregistered directory: {path}")
        _remove_entry(matches[0], owner)
        registry["entries"].remove(matches[0])
        _save_registry(registry)


def _recover_scratch():
    owner = _ensure_development()
    registry = _registry(owner)
    for entry in list(registry["entries"]):
        _validate_entry(entry, owner)
        if entry["token"] in _active_tokens:
            continue
        if entry["pid"] != os.getpid() and _process_alive(entry["pid"]):
            continue
        _remove_entry(entry, owner)
        registry["entries"].remove(entry)
        _save_registry(registry)


def recover_scratch():
    """Recover abandoned registered scratch, preserving live owners."""
    with workflow_lock():
        _recover_scratch()


@contextmanager
def managed_directory(prefix, external=False, swiftpm=False):
    """Allocate, record and clean a directory owned by this workflow."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", prefix):
        raise ValueError("Scratch prefix must contain only letters, digits, '.', '_' or '-'")
    if swiftpm and not external:
        raise ValueError("SwiftPM lock tracking requires external test scratch")
    with workflow_lock():
        owner = _ensure_development()
        parent = Path(tempfile.gettempdir()).resolve() if external else DEVELOPMENT / "scratch"
        _no_symlinks(parent)
        if not parent.exists():
            parent.mkdir()
            sync_directory(parent.parent)
        token = uuid.uuid4().hex
        name = f"mpx-{prefix.removeprefix('mpx-').rstrip('-')}-{token}.noindex"
        path = parent / name
        entry = {"path": str(path), "parent": str(parent), "token": token,
                 "owner": owner["token"], "pid": os.getpid(), "external": bool(external)}
        if swiftpm:
            locks = swiftpm_lock_paths(path)
            if any(p.exists() or p.is_symlink() for p in locks):
                raise RuntimeError(f"Refusing pre-existing SwiftPM locks for new scratch: {path}")
            entry["swiftpm_locks"] = [str(p) for p in locks]
        registry = _registry(owner)
        registry["entries"].append(entry)
        # Persist the exact path before creating or using any scratch content.
        _save_registry(registry)
        _active_tokens.add(token)
        created = False
        try:
            path.mkdir(mode=0o700)
            created = True
            sync_directory(parent)
            atomic_json(path / SCRATCH_OWNER_NAME,
                        {"schema": 1, "project": str(PROJECT), "owner": owner["token"], "token": token})
            yield path
        finally:
            _active_tokens.discard(token)
            if created:
                remove_owned(path)
            else:
                # A failed mkdir grants no ownership of an existing path.
                registry = _registry(owner)
                registry["entries"] = [item for item in registry["entries"] if item["token"] != token]
                _save_registry(registry)
