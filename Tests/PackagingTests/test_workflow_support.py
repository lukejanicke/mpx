"""Ownership, interruption recovery and process serialization for local builds."""
import json
import os
from pathlib import Path
import select
import signal
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(SCRIPTS))
import workflow_support as workflow


CHILD_SETUP = """
import os, sys, tempfile
from pathlib import Path
sys.path.insert(0, sys.argv[1])
import workflow_support as workflow
workflow.PROJECT = Path(sys.argv[2])
workflow.DEVELOPMENT = workflow.PROJECT / 'build/development.noindex'
workflow.LSOF = workflow.PROJECT / 'no-lsof'
workflow.LSREGISTER = workflow.PROJECT / 'no-lsregister'
"""


class WorkflowSupportTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve()
        self.development = self.project / "build/development.noindex"
        for mock in (patch.object(workflow, "PROJECT", self.project),
                     patch.object(workflow, "DEVELOPMENT", self.development),
                     patch.object(workflow, "LSOF", self.project / "no-lsof"),
                     patch.object(workflow, "LSREGISTER", self.project / "no-lsregister"),
                     patch.dict(os.environ, {name: value for name, value in os.environ.items()
                                             if name != workflow.LOCK_ENV}, clear=True)):
            mock.start()
            self.addCleanup(mock.stop)

    def child(self, code):
        return [sys.executable, "-c", CHILD_SETUP + code, str(SCRIPTS), str(self.project)]

    def test_refuses_nonempty_unowned_root_without_changing_contents(self):
        self.development.mkdir(parents=True)
        legacy = self.development / "existing.app"
        legacy.mkdir()
        with self.assertRaisesRegex(RuntimeError, "nonempty unowned"):
            workflow.ensure_development()
        self.assertEqual(list(self.development.iterdir()), [legacy])

    def test_refuses_root_parent_and_metadata_symlinks(self):
        outside = self.project / "outside"
        outside.mkdir()
        build = self.project / "build"
        build.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "symlink"):
            workflow.ensure_development()
        build.unlink()
        build.mkdir()
        self.development.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "symlink"):
            workflow.ensure_development()
        self.development.unlink()
        workflow.ensure_development()
        marker = self.development / workflow.OWNER_NAME
        marker.replace(outside / "owner")
        marker.symlink_to(outside / "owner")
        with self.assertRaisesRegex(RuntimeError, "symlink"):
            workflow.ensure_development()

    def test_cleanup_on_failure_and_active_scratch_survives_reentry(self):
        with self.assertRaisesRegex(ValueError, "failed test"):
            with workflow.managed_directory("test") as scratch:
                (scratch / "artifact").write_text("temporary")
                workflow.recover_scratch()
                self.assertTrue(scratch.is_dir())
                raise ValueError("failed test")
        self.assertFalse(scratch.exists())
        registry = json.loads((self.development / workflow.REGISTRY_NAME).read_text())
        self.assertEqual(registry["entries"], [])

    def test_empty_creation_boundary_recovers_but_missing_marker_with_content_does_not(self):
        with workflow.managed_directory("empty") as empty:
            (empty / workflow.SCRATCH_OWNER_NAME).unlink()
        self.assertFalse(empty.exists())
        with self.assertRaisesRegex(RuntimeError, "Missing scratch ownership marker"):
            with workflow.managed_directory("nonempty") as nonempty:
                (nonempty / workflow.SCRATCH_OWNER_NAME).unlink()
                (nonempty / "unknown").write_text("keep")
        self.assertEqual((nonempty / "unknown").read_text(), "keep")

    def test_atomic_metadata_publication_syncs_its_parent_directory(self):
        workflow.ensure_development()
        target = self.development / "durable.json"
        with patch.object(workflow, "sync_directory", wraps=workflow.sync_directory) as sync:
            workflow.atomic_json(target, {"value": 1})
        self.assertEqual(json.loads(target.read_text()), {"value": 1})
        sync.assert_called_once_with(target.parent)

    def test_unregistered_directory_is_never_deleted(self):
        workflow.ensure_development()
        unowned = self.development / "someone-elses-data"
        unowned.mkdir()
        with self.assertRaisesRegex(RuntimeError, "unregistered"):
            workflow.remove_owned(unowned)
        self.assertTrue(unowned.is_dir())

    def test_in_use_scratch_is_retained_with_its_recovery_record(self):
        lsof = self.project / "lsof"
        lsof.touch()
        with patch.object(workflow, "LSOF", lsof), patch.object(workflow, "SCRATCH_BUSY_TIMEOUT", 0), patch.object(
                workflow.subprocess, "run",
                return_value=subprocess.CompletedProcess([], 0, stdout="123\n", stderr="")):
            with self.assertRaisesRegex(RuntimeError, "still in use"):
                with workflow.managed_directory("test") as scratch:
                    (scratch / "artifact").write_text("temporary")
        self.assertTrue(scratch.is_dir())
        registry = json.loads((self.development / workflow.REGISTRY_NAME).read_text())
        self.assertEqual(registry["entries"][0]["path"], str(scratch))

    def test_transient_scanner_handle_is_retried_before_cleanup(self):
        lsof = self.project / "lsof"
        lsof.touch()
        results = [subprocess.CompletedProcess([], 0, stdout="123\n", stderr=""),
                   subprocess.CompletedProcess([], 1, stdout="", stderr="")]
        with patch.object(workflow, "LSOF", lsof), patch.object(workflow.time, "sleep") as pause, patch.object(
                workflow.subprocess, "run", side_effect=results) as command:
            with workflow.managed_directory("test") as scratch:
                (scratch / "artifact").write_text("temporary")
        self.assertEqual(command.call_count, 2)
        pause.assert_called_once()
        self.assertFalse(scratch.exists())

    def test_unregisters_apps_and_does_not_follow_internal_symlinks(self):
        registrar = self.project / "lsregister"
        registrar.touch()
        outside = self.project / "outside.app"
        outside.mkdir()
        (outside / "valuable").write_text("keep")
        with patch.object(workflow, "LSREGISTER", registrar), patch.object(workflow, "run",
                return_value=subprocess.CompletedProcess([], 0, stdout="", stderr="")) as command:
            with workflow.managed_directory("test") as scratch:
                app = scratch / "nested/mpx.app"
                app.mkdir(parents=True)
                (scratch / "linked.app").symlink_to(outside, target_is_directory=True)
            command.assert_called_once()
            self.assertEqual(command.call_args.args[0], [str(registrar), "-u", str(app)])
        self.assertEqual((outside / "valuable").read_text(), "keep")
        self.assertFalse(scratch.exists())

    def test_unregister_failure_preserves_scratch_and_recovery_record(self):
        registrar = self.project / "lsregister"
        registrar.touch()
        with patch.object(workflow, "LSREGISTER", registrar), patch.object(workflow, "run",
                return_value=subprocess.CompletedProcess([], 2, stdout="", stderr="database unavailable")):
            with self.assertRaises(subprocess.CalledProcessError):
                with workflow.managed_directory("test") as scratch:
                    (scratch / "mpx.app").mkdir()
        self.assertTrue((scratch / "mpx.app").is_dir())
        registry = json.loads((self.development / workflow.REGISTRY_NAME).read_text())
        self.assertEqual(registry["entries"][0]["path"], str(scratch))
        workflow.recover_scratch()
        self.assertFalse(scratch.exists())

    def test_already_unregistered_app_does_not_prevent_scratch_cleanup(self):
        registrar = self.project / "lsregister"
        registrar.touch()
        with patch.object(workflow, "LSREGISTER", registrar), patch.object(workflow, "run",
                return_value=subprocess.CompletedProcess([], 1, stdout="", stderr="error -10814")):
            with workflow.managed_directory("test") as scratch:
                (scratch / "mpx.app").mkdir()
        self.assertFalse(scratch.exists())

    def test_swiftpm_locks_are_registered_before_use_and_removed_without_touching_shared_locks(self):
        external = self.project / "external"
        external.mkdir()
        shared = external / "_shared-cache.lock"
        shared.touch()
        with patch.object(workflow.tempfile, "gettempdir", return_value=str(external)):
            with workflow.managed_directory("tests", external=True, swiftpm=True) as scratch:
                locks = workflow.swiftpm_lock_paths(scratch)
                registry = json.loads((self.development / workflow.REGISTRY_NAME).read_text())
                self.assertEqual(registry["entries"][0]["swiftpm_locks"], [str(p) for p in locks])
                self.assertEqual(locks[0].name, str(scratch).replace("/", "_") + ".lock")
                self.assertEqual(locks[1].name, str(scratch).replace("/", "_") + "_workspace-state.json.lock")
                for lock in locks:
                    lock.touch()
        self.assertFalse(scratch.exists())
        self.assertEqual(list(external.iterdir()), [shared])

    def test_swiftpm_lock_cleanup_recovers_after_directory_was_removed(self):
        external = self.project / "external"
        external.mkdir()
        with patch.object(workflow.tempfile, "gettempdir", return_value=str(external)), patch.object(
                workflow, "_remove_swiftpm_locks", side_effect=OSError("interrupted lock cleanup")):
            with self.assertRaisesRegex(OSError, "interrupted lock cleanup"):
                with workflow.managed_directory("tests", external=True, swiftpm=True) as scratch:
                    locks = workflow.swiftpm_lock_paths(scratch)
                    for lock in locks:
                        lock.touch()
        self.assertFalse(scratch.exists())
        self.assertTrue(all(p.exists() for p in locks))
        workflow.recover_scratch()
        self.assertEqual(list(external.iterdir()), [])
        self.assertEqual(json.loads((self.development / workflow.REGISTRY_NAME).read_text())["entries"], [])

    def test_in_use_swiftpm_lock_preserves_scratch_and_record(self):
        external = self.project / "external"
        external.mkdir()
        lsof = self.project / "lsof"
        lsof.touch()
        with patch.object(workflow.tempfile, "gettempdir", return_value=str(external)), patch.object(
                workflow, "LSOF", lsof), patch.object(workflow, "SCRATCH_BUSY_TIMEOUT", 0), patch.object(
                workflow.subprocess, "run",
                return_value=subprocess.CompletedProcess([], 0, stdout="123\n", stderr="")) as command:
            with self.assertRaisesRegex(RuntimeError, "still in use"):
                with workflow.managed_directory("tests", external=True, swiftpm=True) as scratch:
                    locks = workflow.swiftpm_lock_paths(scratch)
                    locks[0].touch()
        self.assertIn(str(locks[0]), command.call_args.args[0])
        self.assertTrue(scratch.is_dir())
        self.assertTrue(locks[0].is_file())

    def test_changed_swiftpm_lock_is_retained_for_inspection(self):
        external = self.project / "external"
        external.mkdir()
        with patch.object(workflow.tempfile, "gettempdir", return_value=str(external)):
            with self.assertRaisesRegex(RuntimeError, "Unexpected SwiftPM lock"):
                with workflow.managed_directory("tests", external=True, swiftpm=True) as scratch:
                    lock = workflow.swiftpm_lock_paths(scratch)[0]
                    lock.write_text("unrecognised content")
        self.assertEqual(lock.read_text(), "unrecognised content")
        self.assertEqual(len(json.loads((self.development / workflow.REGISTRY_NAME).read_text())["entries"]), 1)

    def test_swiftpm_lock_symlink_never_touches_target(self):
        external = self.project / "external"
        external.mkdir()
        target = self.project / "keep"
        target.write_text("keep")
        with patch.object(workflow.tempfile, "gettempdir", return_value=str(external)):
            with self.assertRaisesRegex(RuntimeError, "symlink"):
                with workflow.managed_directory("tests", external=True, swiftpm=True) as scratch:
                    lock = workflow.swiftpm_lock_paths(scratch)[0]
                    lock.symlink_to(target)
        self.assertTrue(lock.is_symlink())
        self.assertEqual(target.read_text(), "keep")

    def test_swiftpm_lock_record_cannot_adopt_an_unrelated_file(self):
        external = self.project / "external"
        external.mkdir()
        outside = self.project / "unrelated.lock"
        outside.touch()
        with patch.object(workflow.tempfile, "gettempdir", return_value=str(external)):
            with self.assertRaisesRegex(RuntimeError, "Unexpected SwiftPM lock ownership"):
                with workflow.managed_directory("tests", external=True, swiftpm=True) as scratch:
                    registry = json.loads((self.development / workflow.REGISTRY_NAME).read_text())
                    registry["entries"][0]["swiftpm_locks"] = [str(outside)]
                    workflow.atomic_json(self.development / workflow.REGISTRY_NAME, registry)
        self.assertTrue(outside.is_file())
        self.assertTrue(scratch.is_dir())

    def test_existing_swiftpm_lock_is_not_adopted_by_a_new_allocation(self):
        external = self.project / "external"
        external.mkdir()
        workflow.ensure_development()
        scratch = external / ("mpx-tests-" + "a" * 32 + ".noindex")
        lock = workflow.swiftpm_lock_paths(scratch)[0]
        lock.touch()
        with patch.object(workflow.tempfile, "gettempdir", return_value=str(external)), patch.object(
                workflow.uuid, "uuid4") as token:
            token.return_value.hex = "a" * 32
            with self.assertRaisesRegex(RuntimeError, "pre-existing SwiftPM locks"):
                with workflow.managed_directory("tests", external=True, swiftpm=True):
                    self.fail("Pre-existing lock was adopted")
        self.assertTrue(lock.is_file())
        self.assertFalse(scratch.exists())
        self.assertFalse((self.development / workflow.REGISTRY_NAME).exists())

    def test_changed_ownership_marker_preserves_contents_and_recovery_record(self):
        with self.assertRaisesRegex(RuntimeError, "ownership changed"):
            with workflow.managed_directory("test") as scratch:
                (scratch / workflow.SCRATCH_OWNER_NAME).write_text("{}")
                (scratch / "valuable").write_text("keep")
        self.assertEqual((scratch / "valuable").read_text(), "keep")
        registry = json.loads((self.development / workflow.REGISTRY_NAME).read_text())
        self.assertEqual(registry["entries"][0]["path"], str(scratch))

    def interrupted_removal(self):
        def interrupt(path):
            (path / workflow.SCRATCH_OWNER_NAME).unlink()
            (path / "first").unlink()
            raise OSError("injected partial removal")
        with patch.object(workflow.shutil, "rmtree", side_effect=interrupt):
            with self.assertRaisesRegex(OSError, "injected partial removal"):
                with workflow.managed_directory("partial") as scratch:
                    (scratch / "first").write_text("temporary")
                    (scratch / "second").write_text("temporary")
        return scratch

    def test_interrupted_removal_resumes_after_marker_was_deleted(self):
        scratch = self.interrupted_removal()
        registry = json.loads((self.development / workflow.REGISTRY_NAME).read_text())
        entry = registry["entries"][0]
        self.assertEqual(entry["state"], "deleting")
        self.assertEqual((entry["device"], entry["inode"]), (scratch.stat().st_dev, scratch.stat().st_ino))
        workflow.recover_scratch()
        self.assertFalse(scratch.exists())
        self.assertEqual(json.loads((self.development / workflow.REGISTRY_NAME).read_text())["entries"], [])

    def test_interrupted_removal_rejects_replaced_directory_inode(self):
        scratch = self.interrupted_removal()
        scratch.rename(self.project / "original-partially-removed")
        scratch.mkdir()
        (scratch / "foreign").write_text("keep")
        with self.assertRaisesRegex(RuntimeError, "changed during deletion"):
            workflow.recover_scratch()
        self.assertEqual((scratch / "foreign").read_text(), "keep")

    def test_recovery_after_process_exit_removes_registered_external_scratch(self):
        external = self.project / "external"
        external.mkdir()
        result = subprocess.run(self.child("""
tempfile.tempdir = str(workflow.PROJECT / 'external')
with workflow.managed_directory('test', external=True) as scratch:
    (scratch / 'artifact').write_text('temporary')
    print(scratch, flush=True)
    os._exit(0)
"""), check=True, capture_output=True, text=True, timeout=10)
        scratch = Path(result.stdout.strip())
        self.assertTrue(scratch.is_dir())
        with workflow.workflow_lock():
            self.assertFalse(scratch.exists())
        self.assertEqual(list(external.iterdir()), [])

    def test_sigterm_cleans_owned_scratch(self):
        child = subprocess.Popen(self.child("""
import signal
with workflow.managed_directory('test') as scratch:
    print(scratch, flush=True)
    signal.pause()
"""), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: child.poll() is None and child.kill())
        scratch = Path(child.stdout.readline().strip())
        self.assertTrue(scratch.is_dir())
        child.terminate()
        stdout, stderr = child.communicate(timeout=10)
        self.assertEqual(child.returncode, 143, stderr)
        self.assertFalse(scratch.exists())

    def test_nested_child_inherits_lock_without_recovering_parent_scratch(self):
        with workflow.managed_directory("parent") as scratch:
            with workflow.workflow_lock():
                result = workflow.run(self.child("""
with workflow.workflow_lock():
    workflow.recover_scratch()
    print('acquired', flush=True)
"""), check=True, capture_output=True, text=True, timeout=10)
                self.assertEqual(result.stdout.strip(), "acquired")
                self.assertTrue(scratch.is_dir())

    def test_timeout_stops_grandchildren_that_ignore_termination(self):
        with workflow.workflow_lock():
            with self.assertRaises(subprocess.TimeoutExpired):
                workflow.run(self.child("""
import json, signal, subprocess, time
grandchild = subprocess.Popen([sys.executable, '-c',
    'import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'],
    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
(workflow.PROJECT / 'grandchild.json').write_text(json.dumps({'pid': grandchild.pid}))
time.sleep(60)
"""), timeout=0.3, check=True, capture_output=True, text=True)
        pid = json.loads((self.project / "grandchild.json").read_text())["pid"]
        state = subprocess.run(["ps", "-p", str(pid), "-o", "stat="], capture_output=True, text=True)
        self.assertTrue(not state.stdout.strip() or state.stdout.strip().startswith("Z"), state.stdout)

    def test_sigterm_stops_threaded_workers_and_prevents_retry_before_cleanup(self):
        child = subprocess.Popen(self.child("""
from concurrent.futures import ThreadPoolExecutor
import signal, subprocess, time
started, retried = workflow.PROJECT / 'worker-started', workflow.PROJECT / 'worker-retried'
def worker():
    try:
        workflow.run([sys.executable, '-c',
            'import pathlib,sys,time; pathlib.Path(sys.argv[1]).touch(); time.sleep(60)', str(started)], check=True)
    except subprocess.CalledProcessError:
        workflow.run([sys.executable, '-c',
            'import pathlib,sys; pathlib.Path(sys.argv[1]).touch()', str(retried)], check=True)
with workflow.managed_directory('workers') as scratch:
    print(scratch, flush=True)
    with ThreadPoolExecutor(max_workers=1) as executor:
        executor.submit(worker)
        while not started.exists():
            time.sleep(0.01)
        print('ready', flush=True)
        signal.pause()
"""), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: child.poll() is None and child.kill())
        scratch = Path(child.stdout.readline().strip())
        self.assertEqual(child.stdout.readline().strip(), "ready")
        child.terminate()
        stdout, stderr = child.communicate(timeout=10)
        self.assertEqual(child.returncode, 143, stderr)
        self.assertFalse((self.project / "worker-retried").exists())
        self.assertFalse(scratch.exists())

    def test_independent_process_waits_until_lock_is_released(self):
        with workflow.workflow_lock():
            child = subprocess.Popen(self.child("""
print('waiting', flush=True)
with workflow.workflow_lock():
    print('acquired', flush=True)
"""), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.addCleanup(lambda: child.poll() is None and child.kill())
            self.assertEqual(child.stdout.readline().strip(), "waiting")
            self.assertFalse(select.select([child.stdout], [], [], 0.15)[0])
        stdout, stderr = child.communicate(timeout=10)
        self.assertEqual(child.returncode, 0, stderr)
        self.assertEqual(stdout.strip(), "acquired")

    def test_rejects_inherited_descriptor_for_different_inode(self):
        workflow.ensure_development()
        other = self.project / "other-lock"
        with other.open("w") as stream:
            with patch.dict(os.environ, {workflow.LOCK_ENV: str(stream.fileno())}):
                with self.assertRaisesRegex(RuntimeError, "does not match"):
                    workflow.ensure_development()

    def test_refuses_symlink_replacement_of_registered_scratch(self):
        outside = self.project / "outside"
        outside.mkdir()
        (outside / "valuable").write_text("keep")
        with self.assertRaisesRegex(RuntimeError, "symlink"):
            with workflow.managed_directory("test") as scratch:
                (scratch / workflow.SCRATCH_OWNER_NAME).unlink()
                scratch.rmdir()
                scratch.symlink_to(outside, target_is_directory=True)
        self.assertEqual((outside / "valuable").read_text(), "keep")


if __name__ == "__main__":
    unittest.main()
