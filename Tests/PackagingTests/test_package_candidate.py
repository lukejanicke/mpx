"""Local candidates retain provenance checks without accumulating release archives."""
from contextlib import redirect_stdout
import io
from pathlib import Path
import plistlib
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import package


class CandidatePackagingTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.source = self.root / "input/mpx.app"
        self.executable = self.source / "Contents/MacOS/mpx-app"
        self.executable.parent.mkdir(parents=True)
        self.executable.write_bytes(b"app binary")
        (self.source / "Contents/Resources").mkdir()
        (self.source / "Contents/Info.plist").write_bytes(plistlib.dumps({
            "CFBundleExecutable": "mpx-app", "CFBundleShortVersionString": "0.1.9"}))
        self.library = self.root / "prefix/libmpv.2.dylib"
        self.library.parent.mkdir()
        self.library.write_bytes(b"verified libmpv")
        self.project = self.root / "project"
        self.project.mkdir()
        (self.project / "LICENSE").write_text("app licence")
        self.brew = self.root / "homebrew"
        self.brew.mkdir()
        (self.brew / "LICENSE.txt").write_text("brew licence")
        self.staging = self.root / "staging"
        self.staging.mkdir()
        self.candidate = self.root / "development/mpx.app"
        self.output = self.root / "release"
        self.commands = []
        self.enterContext(patch.object(package, "__file__", str(self.project / "scripts/package.py")))
        self.enterContext(patch.dict(package.os.environ, {"MPX_LIBMPV_PREFIX": str(self.library.parent)}))
        self.enterContext(patch.object(package, "run", side_effect=self.command_output))
        self.enterContext(patch.object(package.subprocess, "run", side_effect=self.run_command))
        staging = self.enterContext(patch.object(package, "temporary_app_directory"))
        staging.return_value.__enter__.return_value = self.staging
        self.prefix = self.enterContext(patch.object(package, "verify_prefix", return_value=(self.library, {})))
        self.enterContext(patch.object(package, "inventory", return_value=(
            {self.executable: {str(self.library): self.library}, self.library: {}}, [self.library])))
        self.enterContext(patch.object(package, "formula_metadata", return_value=[]))
        self.sources = self.enterContext(patch.object(package, "collect_sources", return_value=[]))
        self.lib_sources = self.enterContext(patch.object(package, "collect_libmpv", return_value={
            "name": "mpv", "version": "0.41.0", "license": "GPL-3.0-or-later", "sources": []}))
        self.enterContext(patch.object(package, "dependencies", return_value=[]))
        self.enterContext(redirect_stdout(io.StringIO()))

    def command_output(self, *args):
        if args[0] == "lipo":
            return "arm64"
        if args == ("brew", "--repository"):
            return str(self.brew)
        self.fail(f"Unexpected output command: {args}")

    def run_command(self, args, **kwargs):
        self.commands.append(args)
        if args[0] == "ditto":
            shutil.copytree(args[-2], args[-1])

    def test_candidate_keeps_notices_and_provenance_without_release_outputs(self):
        result = package.main(self.source, self.output, candidate_path=self.candidate)
        self.assertEqual(result, self.candidate)
        self.prefix.assert_called_once()
        self.sources.assert_called_once()
        self.lib_sources.assert_called_once()
        self.assertEqual((self.candidate / "Contents/Frameworks/libmpv.2.dylib").read_bytes(), b"verified libmpv")
        self.assertEqual((self.candidate / "Contents/Resources/LICENSE").read_text(), "app licence")
        self.assertTrue((self.candidate / "Contents/Resources/dependency-sources.json").is_file())
        self.assertFalse(self.output.exists())
        self.assertFalse(list(self.root.rglob("*.zip")))
        self.assertFalse(list(self.root.rglob("*.tar.gz")))
        self.assertEqual(self.commands[-2], ["ditto", "--norsrc", "--noextattr", str(self.staging / "mpx.app"), str(self.candidate)])
        self.assertEqual(self.commands[-1], ["codesign", "--verify", "--deep", "--strict", str(self.candidate)])

    def test_existing_candidate_is_never_merged_or_overwritten(self):
        self.candidate.mkdir(parents=True)
        (self.candidate / "keep").write_text("accepted candidate")
        with self.assertRaisesRegex(RuntimeError, "already exists"):
            package.main(self.source, candidate_path=self.candidate)
        self.assertEqual((self.candidate / "keep").read_text(), "accepted candidate")
        self.prefix.assert_not_called()
        self.assertEqual(self.commands, [])

    def test_symlink_destination_is_rejected_before_packaging(self):
        self.candidate.parent.symlink_to(self.source.parent, target_is_directory=True)
        with self.assertRaisesRegex(RuntimeError, "must not use symlinks"):
            package.main(self.source, candidate_path=self.candidate)
        self.prefix.assert_not_called()
        self.assertEqual(self.commands, [])


if __name__ == "__main__":
    unittest.main()
