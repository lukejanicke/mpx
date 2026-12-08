"""Exercise replacement and recovery using isolated apps, never Applications."""
from contextlib import redirect_stdout
import io
import json
import os
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import lifecycle
import workflow_support as support


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name).resolve() / "project"
        self.project.mkdir()
        self.development = self.project / "build/development.noindex"
        self.installation = self.project.parent / "Applications/mpx.app"
        self.commands = []
        self.running = set()
        self.enterContext(redirect_stdout(io.StringIO()))
        self.enterContext(patch.dict(os.environ))
        os.environ.pop(support.LOCK_ENV, None)
        for module in (lifecycle, support):
            self.enterContext(patch.object(module, "PROJECT", self.project))
            self.enterContext(patch.object(module, "DEVELOPMENT", self.development))
            self.enterContext(patch.object(module, "LSREGISTER", self.project / "unavailable-lsregister"))
        self.enterContext(patch.object(support, "LSOF", self.project / "unavailable-lsof"))
        self.enterContext(patch.object(lifecycle, "INSTALLATION", self.installation))
        self.enterContext(patch.object(lifecycle.verifier, "verify_app", return_value={}))
        self.enterContext(patch.object(lifecycle.time, "sleep"))
        self.enterContext(patch.object(lifecycle, "running_pids", side_effect=lambda app: [123] if app in self.running else []))
        self.run = self.enterContext(patch.object(support, "run", side_effect=self.platform_command))
        self.enterContext(support.workflow_lock())

    def platform_command(self, args, **kwargs):
        self.commands.append(args)
        if args[0] == "ditto":
            shutil.copytree(args[-2], args[-1])
        elif args[0] == "/usr/bin/open":
            self.running.add(Path(args[3]))
        elif args[0] == "/usr/bin/osascript":
            app = json.loads(args[-1].removeprefix("tell application ").removesuffix(" to quit"))
            self.running.discard(Path(app))
        elif args[0] in ("/usr/bin/xattr", "codesign"):
            pass
        else:
            self.fail(f"Unexpected platform command: {args}")
        return subprocess.CompletedProcess(args, 0)

    def make_app(self, path, content):
        binary = path / "Contents/MacOS/mpx-app"
        binary.parent.mkdir(parents=True)
        binary.write_bytes(content)
        binary.chmod(0o755)
        (path / "Contents/Info.plist").write_bytes(plistlib.dumps({
            "CFBundleIdentifier": lifecycle.BUNDLE_ID,
            "CFBundleExecutable": "mpx-app",
            "CFBundleShortVersionString": "0.1.9",
            "CFBundleVersion": "10",
        }))
        return lifecycle.app_digest(path)

    def candidate(self, content=b"new app"):
        app = self.development / "mpx.app"
        receipt = {"schema": 1, "sha256": self.make_app(app, content), "version": "0.1.9", "build": "10"}
        support.atomic_json(self.development / "candidate.json", receipt)
        return receipt

    def installed(self):
        return self.make_app(self.installation, b"old installed app")

    def test_installed_copy_gets_only_finder_metadata_removed_and_direct_signature_check(self):
        digest = self.installed()
        lifecycle.verify_installed_app(self.installation, digest)
        self.assertEqual(self.commands, [
            ['/usr/bin/xattr', '-drs', 'com.apple.ResourceFork', str(self.installation)],
            ['/usr/bin/xattr', '-drs', 'com.apple.FinderInfo', str(self.installation)],
            ['codesign', '--verify', '--deep', '--strict', str(self.installation)],
        ])
        self.assertEqual(lifecycle.app_digest(self.installation), digest)

    def test_installed_signature_failure_cannot_use_metadata_copy_fallback(self):
        digest = self.installed()
        def fail_signature(args, **kwargs):
            if args[0] == 'codesign':
                raise subprocess.CalledProcessError(1, args, stderr=b'invalid signature')
            return self.platform_command(args, **kwargs)
        with patch.object(support, 'run', side_effect=fail_signature):
            with self.assertRaises(subprocess.CalledProcessError):
                lifecycle.verify_installed_app(self.installation, digest)

    def transaction(self, phase, old_digest, receipt, kind="install"):
        target = self.development / "mpx.app" if kind == "candidate" else self.installation
        value = {"schema": 1, "kind": kind, "phase": phase, "target": str(target),
                 "old_digest": old_digest, "new_digest": receipt["sha256"], "receipt": receipt}
        lifecycle.save_transaction(value)
        return value

    def assert_restored(self, old_digest, receipt):
        self.assertEqual(lifecycle.app_digest(self.installation), old_digest)
        self.assertEqual(lifecycle.app_digest(self.development / "mpx.app"), receipt["sha256"])
        for name in ("transaction.json", "previous.app", "incoming.app"):
            self.assertFalse((self.development / name).exists(), name)

    def test_digest_changes_with_contents_names_and_modes(self):
        app = self.development / "mpx.app"
        original = self.make_app(app, b"same binary")
        binary = app / "Contents/MacOS/mpx-app"
        binary.write_bytes(b"changed binary")
        self.assertNotEqual(lifecycle.app_digest(app), original)
        binary.write_bytes(b"same binary")
        self.assertEqual(lifecycle.app_digest(app), original)
        binary.chmod(0o644)
        self.assertNotEqual(lifecycle.app_digest(app), original)
        binary.chmod(0o755)
        binary.rename(binary.with_name("other-name"))
        self.assertNotEqual(lifecycle.app_digest(app), original)

    def test_digest_rejects_external_symlink(self):
        app = self.development / "mpx.app"
        self.make_app(app, b"binary")
        foreign = self.project / "foreign"
        foreign.write_bytes(b"keep")
        (app / "external").symlink_to(foreign)
        with self.assertRaisesRegex(RuntimeError, "External app symlink"):
            lifecycle.app_digest(app)
        self.assertEqual(foreign.read_bytes(), b"keep")

    def test_wrong_acceptance_cannot_touch_installed_or_candidate_app(self):
        old = self.installed()
        receipt = self.candidate()
        with self.assertRaisesRegex(RuntimeError, "Acceptance does not identify"):
            lifecycle.install("0" * 64)
        self.assert_restored(old, receipt)
        self.assertEqual(self.commands, [])

    def test_candidate_modified_after_acceptance_is_rejected(self):
        old = self.installed()
        receipt = self.candidate()
        binary = self.development / "mpx.app/Contents/MacOS/mpx-app"
        binary.write_bytes(b"untested change")
        with self.assertRaisesRegex(RuntimeError, "differs from the recorded candidate"):
            lifecycle.install(receipt["sha256"])
        self.assertEqual(lifecycle.app_digest(self.installation), old)
        self.assertEqual(binary.read_bytes(), b"untested change")
        self.assertEqual(self.commands, [])

    def test_successful_install_promotes_exact_candidate_and_cleans_root(self):
        self.installed()
        receipt = self.candidate()
        lifecycle.install(receipt["sha256"])
        self.assertEqual(lifecycle.app_digest(self.installation), receipt["sha256"])
        self.assertFalse(self.development.exists())
        record = json.loads((self.project / "build/.mpx-last-install.json").read_text())
        self.assertTrue(record["cleanup_complete"])
        self.assertEqual(record["sha256"], receipt["sha256"])
        self.assertIn(self.installation, self.running)

    @unittest.skipUnless(sys.platform == "darwin", "Requires macOS extended attributes and ditto")
    def test_install_preserves_candidate_quarantine_and_other_extended_attributes(self):
        self.installed()
        receipt = self.candidate()
        candidate = self.development / "mpx.app"
        quarantine = b"0081;00000000;;"
        custom = b"accepted candidate metadata"
        subprocess.run(["/usr/bin/xattr", "-wx", "com.apple.quarantine", quarantine.hex(), str(candidate)], check=True)
        subprocess.run(["/usr/bin/xattr", "-wx", "com.mpx.test", custom.hex(),
                        str(candidate / "Contents/MacOS/mpx-app")], check=True)
        def copy_with_real_ditto(args, **kwargs):
            if args[0] == "ditto":
                return subprocess.run(args, **kwargs)
            return self.platform_command(args, **kwargs)
        # Explicit preservation must also override ditto's ambient opt-out.
        with patch.dict(os.environ, {"DITTONORSRC": "1"}):
            self.run.side_effect = copy_with_real_ditto
            lifecycle.install(receipt["sha256"])
        for path, attribute, expected in ((self.installation, "com.apple.quarantine", quarantine),
                                          (self.installation / "Contents/MacOS/mpx-app", "com.mpx.test", custom)):
            result = subprocess.run(["/usr/bin/xattr", "-px", attribute, str(path)],
                                    check=True, capture_output=True, text=True)
            self.assertEqual(bytes.fromhex(result.stdout), expected)
        self.assertEqual(lifecycle.app_digest(self.installation), receipt["sha256"])

    def test_copy_failure_preserves_original_app_and_candidate(self):
        old = self.installed()
        receipt = self.candidate()
        def failed_copy(args, **kwargs):
            self.platform_command(args, **kwargs)
            if args[0] == "ditto":
                raise subprocess.CalledProcessError(1, args)
        self.run.side_effect = failed_copy
        with self.assertRaises(subprocess.CalledProcessError):
            lifecycle.install(receipt["sha256"])
        self.assert_restored(old, receipt)

    def test_failure_after_old_app_moved_restores_it(self):
        old = self.installed()
        receipt = self.candidate()
        rename = Path.rename
        def fail_incoming(path, target):
            if path == self.development / "incoming.app":
                raise OSError("injected replacement failure")
            return rename(path, target)
        with patch.object(Path, "rename", fail_incoming):
            with self.assertRaisesRegex(OSError, "injected replacement failure"):
                lifecycle.install(receipt["sha256"])
        self.assert_restored(old, receipt)

    def test_failure_validating_replacement_restores_old_app(self):
        old = self.installed()
        receipt = self.candidate()
        def fail_target(app):
            if app == self.installation:
                raise RuntimeError("injected signature failure")
        lifecycle.verifier.verify_app.side_effect = fail_target
        with self.assertRaisesRegex(RuntimeError, "injected signature failure"):
            lifecycle.install(receipt["sha256"])
        self.assert_restored(old, receipt)

    def test_failed_launch_restores_old_app_and_preserves_candidate(self):
        old = self.installed()
        receipt = self.candidate()
        def failed_launch(args, **kwargs):
            if args[0] == "/usr/bin/open":
                raise subprocess.CalledProcessError(1, args)
            return self.platform_command(args, **kwargs)
        self.run.side_effect = failed_launch
        with self.assertRaises(subprocess.CalledProcessError):
            lifecycle.install(receipt["sha256"])
        self.assert_restored(old, receipt)

    def test_launch_without_stable_process_restores_old_app(self):
        old = self.installed()
        receipt = self.candidate()
        def launch_exits(args, **kwargs):
            if args[0] == "/usr/bin/open":
                return subprocess.CompletedProcess(args, 0)
            return self.platform_command(args, **kwargs)
        self.run.side_effect = launch_exits
        with self.assertRaisesRegex(RuntimeError, "stable process"):
            lifecycle.install(receipt["sha256"])
        self.assert_restored(old, receipt)

    def test_recovery_during_copying_preserves_old_app(self):
        old = self.installed()
        receipt = self.candidate()
        incoming = self.development / "incoming.app"
        incoming.mkdir()
        (incoming / "partial").write_text("incomplete copy")
        self.transaction("copying", old, receipt)
        lifecycle.recover_transaction()
        self.assert_restored(old, receipt)

    def test_recovery_before_old_app_is_moved(self):
        old = self.installed()
        receipt = self.candidate()
        shutil.copytree(self.development / "mpx.app", self.development / "incoming.app")
        self.transaction("replacing", old, receipt)
        lifecycle.recover_transaction()
        self.assert_restored(old, receipt)

    def test_recovery_after_old_app_moved_before_new_app_moves(self):
        old = self.installed()
        receipt = self.candidate()
        self.installation.rename(self.development / "previous.app")
        shutil.copytree(self.development / "mpx.app", self.development / "incoming.app")
        self.transaction("replacing", old, receipt)
        lifecycle.recover_transaction()
        self.assert_restored(old, receipt)

    def test_recovery_after_new_app_moves_before_validation(self):
        for phase in ("replacing", "validating"):
            with self.subTest(phase=phase):
                old = self.installed()
                receipt = self.candidate()
                self.installation.rename(self.development / "previous.app")
                shutil.copytree(self.development / "mpx.app", self.installation)
                self.transaction(phase, old, receipt)
                lifecycle.recover_transaction()
                self.assert_restored(old, receipt)
                shutil.rmtree(self.installation)
                shutil.rmtree(self.development / "mpx.app")

    def test_recovery_after_validated_install_completes_cleanup(self):
        old = self.installed()
        receipt = self.candidate()
        self.installation.rename(self.development / "previous.app")
        shutil.copytree(self.development / "mpx.app", self.installation)
        self.transaction("validated", old, receipt)
        lifecycle.recover_transaction()
        self.assertEqual(lifecycle.app_digest(self.installation), receipt["sha256"])
        self.assertFalse(self.development.exists())

    def test_first_install_failure_removes_only_new_installation(self):
        receipt = self.candidate()
        shutil.copytree(self.development / "mpx.app", self.installation)
        self.transaction("validating", None, receipt)
        lifecycle.recover_transaction()
        self.assertFalse(self.installation.exists())
        self.assertEqual(lifecycle.app_digest(self.development / "mpx.app"), receipt["sha256"])

    def test_changed_rollback_copy_blocks_recovery_without_deletion(self):
        old = self.installed()
        receipt = self.candidate()
        self.installation.rename(self.development / "previous.app")
        shutil.copytree(self.development / "mpx.app", self.installation)
        backup_binary = self.development / "previous.app/Contents/MacOS/mpx-app"
        backup_binary.write_bytes(b"unexpected backup change")
        self.transaction("validating", old, receipt)
        with self.assertRaisesRegex(RuntimeError, "Rollback copy changed"):
            lifecycle.recover_transaction()
        self.assertEqual(lifecycle.app_digest(self.installation), receipt["sha256"])
        self.assertEqual(backup_binary.read_bytes(), b"unexpected backup change")
        self.assertTrue((self.development / "transaction.json").exists())

    def test_mismatched_transaction_destination_cannot_delete_other_app(self):
        old = self.installed()
        receipt = self.candidate()
        transaction = self.transaction("validating", old, receipt)
        transaction["target"] = str(self.project / "foreign.app")
        lifecycle.save_transaction(transaction)
        with self.assertRaisesRegex(RuntimeError, "destination does not match"):
            lifecycle.recover_transaction()
        self.assertEqual(lifecycle.app_digest(self.installation), old)
        self.assertTrue((self.development / "transaction.json").exists())

    def test_candidate_replacement_installs_receipt_and_removes_previous_candidate(self):
        self.candidate(b"previous candidate")
        source = self.project / "staged/mpx.app"
        receipt = {"schema": 1, "sha256": self.make_app(source, b"next candidate"), "version": "0.1.9", "build": "10"}
        lifecycle.replace_app(source, "candidate", receipt)
        self.assertEqual(lifecycle.candidate_receipt(), receipt)
        self.assertFalse((self.development / "previous.app").exists())
        self.assertFalse((self.development / "transaction.json").exists())
        self.assertEqual(lifecycle.app_digest(source), receipt["sha256"])

    def test_validated_candidate_recovery_completes_receipt(self):
        old_receipt = self.candidate(b"previous candidate")
        (self.development / "mpx.app").rename(self.development / "previous.app")
        receipt = {"schema": 1, "sha256": self.make_app(self.development / "mpx.app", b"next candidate"),
                   "version": "0.1.9", "build": "10"}
        self.transaction("validated", old_receipt["sha256"], receipt, "candidate")
        lifecycle.recover_transaction()
        self.assertEqual(lifecycle.candidate_receipt(), receipt)
        self.assertFalse((self.development / "previous.app").exists())

    def test_candidate_validation_failure_restores_previous_candidate_and_receipt(self):
        old_receipt = self.candidate(b"previous candidate")
        source = self.project / "staged/mpx.app"
        receipt = {"schema": 1, "sha256": self.make_app(source, b"next candidate"), "version": "0.1.9", "build": "10"}
        def fail_candidate(app):
            if app == self.development / "mpx.app":
                raise RuntimeError("candidate signature failure")
        lifecycle.verifier.verify_app.side_effect = fail_candidate
        with self.assertRaisesRegex(RuntimeError, "candidate signature failure"):
            lifecycle.replace_app(source, "candidate", receipt)
        self.assertEqual(lifecycle.app_digest(self.development / "mpx.app"), old_receipt["sha256"])
        self.assertEqual(json.loads((self.development / "candidate.json").read_text()), old_receipt)
        self.assertFalse((self.development / "transaction.json").exists())
        self.assertEqual(lifecycle.app_digest(source), receipt["sha256"])

    def test_unjournalled_incoming_app_is_preserved_for_inspection(self):
        app = self.development / "incoming.app"
        digest = self.make_app(app, b"unknown ownership")
        with self.assertRaisesRegex(RuntimeError, "Unjournalled transaction artifact"):
            lifecycle.recover_transaction()
        self.assertEqual(lifecycle.app_digest(app), digest)

    def test_cleanup_refuses_foreign_file_and_keeps_ownership(self):
        foreign = self.development / "keep.txt"
        foreign.write_text("user data")
        with self.assertRaisesRegex(RuntimeError, "Unrecognised artifact"):
            lifecycle.remove_transient_root()
        self.assertEqual(foreign.read_text(), "user data")
        self.assertTrue((self.development / support.OWNER_NAME).exists())

    def test_cleanup_refuses_symlink_without_touching_target(self):
        foreign = self.project / "outside.json"
        foreign.write_text("user data")
        (self.development / "candidate.json").symlink_to(foreign)
        with self.assertRaisesRegex(RuntimeError, "Refusing symlink"):
            lifecycle.remove_transient_root()
        self.assertEqual(foreign.read_text(), "user data")
        self.assertTrue((self.development / support.OWNER_NAME).exists())

    def test_cleanup_preserves_registry_while_external_scratch_is_active(self):
        with support.managed_directory("active-tests-", external=True) as scratch:
            with self.assertRaisesRegex(RuntimeError, "scratch|Scratch"):
                lifecycle.remove_transient_root()
            self.assertTrue(scratch.exists())
            self.assertTrue((self.development / support.REGISTRY_NAME).exists())
        self.assertFalse(scratch.exists())

    def test_cleanup_failure_is_recoverable_without_reinstalling(self):
        self.installed()
        receipt = self.candidate()
        foreign = self.development / "keep.txt"
        foreign.write_text("user data")
        with self.assertRaisesRegex(RuntimeError, "Unrecognised artifact"):
            lifecycle.install(receipt["sha256"])
        self.assertEqual(foreign.read_text(), "user data")
        self.assertEqual(lifecycle.app_digest(self.installation), receipt["sha256"])
        self.assertTrue((self.development / "transaction.json").exists())
        record = json.loads((self.project / "build/.mpx-last-install.json").read_text())
        self.assertFalse(record["cleanup_complete"])
        command_count = len(self.commands)
        foreign.unlink()
        lifecycle.recover_transaction()
        self.assertFalse(self.development.exists())
        self.assertEqual([command[0] for command in self.commands[command_count:]],
                         ['/usr/bin/xattr', '/usr/bin/xattr', 'codesign'])
        record = json.loads((self.project / "build/.mpx-last-install.json").read_text())
        self.assertTrue(record["cleanup_complete"])

    def test_install_cleanup_resumes_after_partial_backup_removal(self):
        self.installed()
        receipt = self.candidate()
        backup = self.development / "previous.app"
        remove_tree = shutil.rmtree
        def partial_removal(path, *args, **kwargs):
            if Path(path) == backup:
                (backup / "Contents/Info.plist").unlink()
                raise OSError("interrupted backup deletion")
            return remove_tree(path, *args, **kwargs)
        with patch.object(lifecycle.shutil, "rmtree", side_effect=partial_removal):
            with self.assertRaisesRegex(OSError, "interrupted backup deletion"):
                lifecycle.install(receipt["sha256"])
        journal = json.loads((self.development / "transaction.json").read_text())
        self.assertEqual(journal["phase"], "validated")
        self.assertEqual(journal["deleting"][str(backup)]["inode"], backup.stat().st_ino)
        self.assertFalse((backup / "Contents/Info.plist").exists())
        lifecycle.recover_transaction()
        self.assertEqual(lifecycle.app_digest(self.installation), receipt["sha256"])
        self.assertFalse(self.development.exists())

    def test_install_cleanup_refuses_replaced_partial_backup_directory(self):
        self.installed()
        receipt = self.candidate()
        backup = self.development / "previous.app"
        remove_tree = shutil.rmtree
        def partial_removal(path, *args, **kwargs):
            if Path(path) == backup:
                (backup / "Contents/Info.plist").unlink()
                raise OSError("interrupted backup deletion")
            return remove_tree(path, *args, **kwargs)
        with patch.object(lifecycle.shutil, "rmtree", side_effect=partial_removal):
            with self.assertRaisesRegex(OSError, "interrupted backup deletion"):
                lifecycle.install(receipt["sha256"])
        backup.rename(self.project / "original-partial-backup")
        foreign_digest = self.make_app(backup, b"foreign app")
        with self.assertRaisesRegex(RuntimeError, "directory changed during interrupted cleanup"):
            lifecycle.recover_transaction()
        self.assertEqual(lifecycle.app_digest(backup), foreign_digest)
        self.assertEqual(lifecycle.app_digest(self.installation), receipt["sha256"])

    def test_test_cli_consumes_separator_before_forwarding_swift_flags(self):
        with patch.object(sys, "argv", ["lifecycle.py", "test", "--", "--filter", "PlayerLogicTests"]):
            with patch.object(lifecycle, "test") as run_test:
                lifecycle.main()
        run_test.assert_called_once_with(["--filter", "PlayerLogicTests"])

    def test_test_command_rejects_scratch_overrides_before_building(self):
        for arguments in (["--scratch-path", "/tmp/untracked"], ["--scratch-path=/tmp/untracked"]):
            with self.subTest(arguments=arguments), patch.object(lifecycle, "build_environment") as build:
                with self.assertRaisesRegex(RuntimeError, "Use MPX_TEST_SCRATCH_PATH"):
                    lifecycle.test(arguments)
                build.assert_not_called()

    def test_test_command_retains_explicit_caller_owned_scratch(self):
        scratch = self.project / "caller-scratch"
        scratch.mkdir()
        (scratch / "caller-data").write_text("keep")
        env = {"MPX_TEST_SCRATCH_PATH": str(scratch)}
        with patch.object(lifecycle, "build_environment", return_value=env):
            with patch.object(lifecycle, "run_tests") as tests:
                lifecycle.test(["--filter", "PlayerLogicTests"])
        tests.assert_called_once_with(env, scratch, ["--filter", "PlayerLogicTests"])
        self.assertEqual((scratch / "caller-data").read_text(), "keep")

    def test_install_cli_recovery_returns_success_after_finishing_prior_install(self):
        old = self.installed()
        receipt = self.candidate()
        self.installation.rename(self.development / "previous.app")
        shutil.copytree(self.development / "mpx.app", self.installation)
        self.transaction("validated", old, receipt)
        with patch.object(sys, "argv", ["lifecycle.py", "install", "--accepted", receipt["sha256"]]):
            lifecycle.main()
        self.assertFalse(self.development.exists())
        self.assertEqual(lifecycle.app_digest(self.installation), receipt["sha256"])

    def test_status_recovers_receipt_when_root_was_removed_before_completion_record(self):
        receipt = self.candidate()
        shutil.copytree(self.development / "mpx.app", self.installation)
        record_path = self.project / "build/.mpx-last-install.json"
        support.atomic_json(record_path, {**receipt, "installed_path": str(self.installation), "cleanup_complete": False})
        shutil.rmtree(self.development)
        with patch.object(sys, "argv", ["lifecycle.py", "status"]):
            lifecycle.main()
        self.assertFalse(self.development.exists())
        self.assertTrue(json.loads(record_path.read_text())["cleanup_complete"])
        self.assertEqual(lifecycle.app_digest(self.installation), receipt["sha256"])

    def test_false_completion_receipt_never_certifies_changed_installation(self):
        receipt = self.candidate()
        self.installed()
        record_path = self.project / "build/.mpx-last-install.json"
        support.atomic_json(record_path, {**receipt, "installed_path": str(self.installation), "cleanup_complete": False})
        shutil.rmtree(self.development)
        with patch.object(sys, "argv", ["lifecycle.py", "status"]):
            with self.assertRaisesRegex(RuntimeError, "differs from the recorded candidate"):
                lifecycle.main()
        self.assertFalse(json.loads(record_path.read_text())["cleanup_complete"])

    def test_legacy_tracking_rejects_arbitrary_paths(self):
        source = self.project / "source.swift"
        source.write_text("user source")
        with self.assertRaisesRegex(RuntimeError, "outside the supported legacy cleanup scope"):
            lifecycle.track_legacy([source])
        self.assertEqual(source.read_text(), "user source")
        self.assertFalse((self.project / "build/.mpx-owned-legacy.json").exists())

    def test_legacy_tracking_rejects_symlink(self):
        foreign = self.project / "keep.zip"
        foreign.write_bytes(b"user data")
        legacy = self.project / "build/mpx.zip"
        legacy.symlink_to(foreign)
        with self.assertRaisesRegex(RuntimeError, "Refusing symlink legacy artifact"):
            lifecycle.track_legacy([legacy])
        self.assertEqual(foreign.read_bytes(), b"user data")

    def test_legacy_tracking_rejects_external_link_inside_directory(self):
        foreign = self.project / "keep.txt"
        foreign.write_text("user data")
        legacy = self.project / "build/AppIcon.iconset"
        legacy.mkdir()
        (legacy / "external").symlink_to(foreign)
        with self.assertRaisesRegex(RuntimeError, "External app symlink"):
            lifecycle.track_legacy([legacy])
        self.assertEqual(foreign.read_text(), "user data")

    def test_legacy_cleanup_validates_entire_set_before_deleting_changed_content(self):
        first = self.project / "build/mpx.zip"
        second = self.project / "build/.mpx-adopted-package.log"
        first.write_bytes(b"old archive")
        second.write_text("old log")
        lifecycle.track_legacy([first, second])
        second.write_text("new user content")
        result = subprocess.CompletedProcess([], 1, stdout="", stderr="")
        with patch.object(lifecycle.subprocess, "run", return_value=result):
            with self.assertRaisesRegex(RuntimeError, "Legacy artifact changed"):
                lifecycle.clean_legacy()
        self.assertEqual(first.read_bytes(), b"old archive")
        self.assertEqual(second.read_text(), "new user content")
        self.assertTrue((self.project / "build/.mpx-owned-legacy.json").exists())

    def test_legacy_cleanup_rejects_replaced_symlink(self):
        legacy = self.project / "build/mpx.zip"
        legacy.write_bytes(b"old archive")
        lifecycle.track_legacy([legacy])
        legacy.unlink()
        foreign = self.project / "keep.zip"
        foreign.write_bytes(b"user data")
        legacy.symlink_to(foreign)
        with self.assertRaisesRegex(RuntimeError, "Refusing symlink legacy artifact"):
            lifecycle.clean_legacy()
        self.assertEqual(foreign.read_bytes(), b"user data")

    def test_legacy_cleanup_retries_after_already_deleted_entry(self):
        first = self.project / "build/mpx.zip"
        second = self.project / "build/.mpx-adopted-package.log"
        first.write_bytes(b"old archive")
        second.write_text("old log")
        lifecycle.track_legacy([first, second])
        first.unlink()
        result = subprocess.CompletedProcess([], 1, stdout="", stderr="")
        with patch.object(lifecycle.subprocess, "run", return_value=result):
            lifecycle.clean_legacy()
        self.assertFalse(first.exists())
        self.assertFalse(second.exists())
        self.assertFalse((self.project / "build/.mpx-owned-legacy.json").exists())

    def test_legacy_cleanup_resumes_partial_directory_deletion(self):
        legacy = self.project / "build/AppIcon.iconset"
        legacy.mkdir()
        (legacy / "first.png").write_bytes(b"first icon")
        (legacy / "second.png").write_bytes(b"second icon")
        lifecycle.track_legacy([legacy])
        result = subprocess.CompletedProcess([], 1, stdout="", stderr="")
        def partial_removal(path, *args, **kwargs):
            self.assertEqual(Path(path), legacy)
            (legacy / "first.png").unlink()
            raise OSError("interrupted legacy deletion")
        with patch.object(lifecycle.subprocess, "run", return_value=result):
            with patch.object(lifecycle.shutil, "rmtree", side_effect=partial_removal):
                with self.assertRaisesRegex(OSError, "interrupted legacy deletion"):
                    lifecycle.clean_legacy()
            record = json.loads((self.project / "build/.mpx-owned-legacy.json").read_text())
            self.assertEqual(record[0]["deleting"]["inode"], legacy.stat().st_ino)
            self.assertFalse((legacy / "first.png").exists())
            lifecycle.clean_legacy()
        self.assertFalse(legacy.exists())
        self.assertFalse((self.project / "build/.mpx-owned-legacy.json").exists())

    def test_legacy_cleanup_refuses_replaced_partial_directory(self):
        legacy = self.project / "build/AppIcon.iconset"
        legacy.mkdir()
        (legacy / "first.png").write_bytes(b"first icon")
        (legacy / "second.png").write_bytes(b"second icon")
        lifecycle.track_legacy([legacy])
        result = subprocess.CompletedProcess([], 1, stdout="", stderr="")
        def partial_removal(path, *args, **kwargs):
            (Path(path) / "first.png").unlink()
            raise OSError("interrupted legacy deletion")
        with patch.object(lifecycle.subprocess, "run", return_value=result):
            with patch.object(lifecycle.shutil, "rmtree", side_effect=partial_removal):
                with self.assertRaisesRegex(OSError, "interrupted legacy deletion"):
                    lifecycle.clean_legacy()
            legacy.rename(self.project / "original-partial-icons")
            legacy.mkdir()
            (legacy / "keep.txt").write_text("user data")
            with self.assertRaisesRegex(RuntimeError, "Legacy artifact changed"):
                lifecycle.clean_legacy()
        self.assertEqual((legacy / "keep.txt").read_text(), "user data")


if __name__ == "__main__":
    unittest.main()
