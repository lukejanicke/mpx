"""A Finder-metadata exception must never weaken payload signature verification."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import app_staging


class SignatureVerificationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.app = self.root / "project/mpx.app"
        self.binary = self.app / "Contents/MacOS/mpx-app"
        self.binary.parent.mkdir(parents=True)
        self.binary.write_bytes(b"signed executable payload")
        self.binary.chmod(0o755)
        (self.app / "Contents/Info.plist").write_bytes(b"signed plist payload")
        self.staging = self.root / "registered-external-scratch"
        self.staging.mkdir()
        self.clean = self.staging / "mpx.app"
        self.commands = []
        self.error_detail = b"resource fork, Finder information, or similar detritus not allowed"
        self.direct_error = subprocess.CalledProcessError(1, ["codesign"], stderr=self.error_detail)
        self.copy_change = False
        self.source_change = False
        self.clean_error = None
        self.temporary = self.enterContext(patch.object(app_staging, "temporary_app_directory"))
        self.temporary.return_value.__enter__.return_value = self.staging
        self.run = self.enterContext(patch.object(app_staging.subprocess, "run", side_effect=self.command))

    def command(self, args, **kwargs):
        self.commands.append(args)
        if args[0] == "ditto":
            self.assertEqual(args, ["ditto", "--norsrc", "--noextattr", str(self.app), str(self.clean)])
            shutil.copytree(self.app, self.clean)
            if self.copy_change:
                (self.clean / "Contents/MacOS/mpx-app").write_bytes(b"different executable")
        elif args == ["codesign", "--verify", "--deep", "--strict", str(self.app)]:
            if self.direct_error is not None:
                raise self.direct_error
        elif args == ["codesign", "--verify", "--deep", "--strict", str(self.clean)]:
            if self.source_change:
                self.binary.write_bytes(b"concurrent source modification")
            if self.clean_error is not None:
                raise self.clean_error
        else:
            self.fail(f"Unexpected or modifying command: {args}")
        return subprocess.CompletedProcess(args, 0)

    def test_valid_direct_signature_needs_no_copy(self):
        self.direct_error = None
        original = app_staging.bundle_digest(self.app)
        app_staging.verify_signature(self.app)
        self.temporary.assert_not_called()
        self.assertEqual(len(self.commands), 1)
        self.assertEqual(app_staging.bundle_digest(self.app), original)

    def test_metadata_fallback_verifies_identical_payload_without_changing_source(self):
        original = app_staging.bundle_digest(self.app)
        app_staging.verify_signature(self.app)
        self.temporary.assert_called_once_with("signature-check-")
        self.temporary.return_value.__exit__.assert_called_once()
        self.assertEqual(app_staging.bundle_digest(self.clean), original)
        self.assertEqual(app_staging.bundle_digest(self.app), original)
        self.assertEqual(self.commands, [
            ["codesign", "--verify", "--deep", "--strict", str(self.app)],
            ["ditto", "--norsrc", "--noextattr", str(self.app), str(self.clean)],
            ["codesign", "--verify", "--deep", "--strict", str(self.clean)],
        ])

    def test_mutated_copy_is_rejected_before_signature_verification(self):
        self.copy_change = True
        original = app_staging.bundle_digest(self.app)
        with self.assertRaisesRegex(RuntimeError, "copy does not match"):
            app_staging.verify_signature(self.app)
        self.assertEqual(app_staging.bundle_digest(self.app), original)
        self.assertEqual(len(self.commands), 2)
        self.temporary.return_value.__exit__.assert_called_once()

    def test_concurrently_mutated_source_is_rejected_after_clean_verification(self):
        self.source_change = True
        with self.assertRaisesRegex(RuntimeError, "Candidate changed during signature verification"):
            app_staging.verify_signature(self.app)
        self.assertEqual(len(self.commands), 3)
        self.temporary.return_value.__exit__.assert_called_once()

    def test_genuine_signature_failure_does_not_use_metadata_fallback(self):
        failure = subprocess.CalledProcessError(1, ["codesign"], stderr=b"invalid signature (code or signature have been modified)")
        self.direct_error = failure
        original = app_staging.bundle_digest(self.app)
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            app_staging.verify_signature(self.app)
        self.assertIs(caught.exception, failure)
        self.temporary.assert_not_called()
        self.assertEqual(len(self.commands), 1)
        self.assertEqual(app_staging.bundle_digest(self.app), original)

    def test_invalid_clean_signature_propagates_without_resigning(self):
        failure = subprocess.CalledProcessError(1, ["codesign"], stderr=b"a sealed resource is missing or invalid")
        self.clean_error = failure
        original = app_staging.bundle_digest(self.app)
        with self.assertRaises(subprocess.CalledProcessError) as caught:
            app_staging.verify_signature(self.app)
        self.assertIs(caught.exception, failure)
        self.assertEqual(app_staging.bundle_digest(self.app), original)
        self.assertEqual(len(self.commands), 3)
        self.temporary.return_value.__exit__.assert_called_once()


if __name__ == "__main__":
    unittest.main()
