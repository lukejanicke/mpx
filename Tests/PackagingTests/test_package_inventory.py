"""Dependency inventory resolves install names the way dyld does."""
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import package


class InventoryTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name).resolve()
        self.executable = root / "app/mpx"
        self.decoder = root / "Cellar/brotli/1.2.1/lib/libbrotlidec.1.2.1.dylib"
        self.common = root / "Cellar/brotli/1.2.1/lib/libbrotlicommon.1.2.1.dylib"
        for path in (self.executable, self.decoder, self.common):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"binary")
        # The versioned name dyld loads is a link to the real file, as in Homebrew kegs.
        (self.common.parent / "libbrotlicommon.1.dylib").symlink_to(self.common.name)
        self.links = {
            self.executable: [str(self.decoder), "/usr/lib/libSystem.B.dylib"],
            self.decoder: [str(self.decoder), "@rpath/libbrotlicommon.1.dylib"],
            self.common: [str(self.common)],
        }
        self.rpaths = {self.decoder: ["@loader_path/../lib"]}

    def inventory(self):
        with patch.object(package, "dependencies", lambda binary: self.links[binary]), \
             patch.object(package, "runpaths", lambda binary: self.rpaths.get(binary, [])):
            return package.inventory(self.executable)

    def test_rpath_dependency_resolves_through_loader_relative_runpath(self):
        graph, libraries = self.inventory()
        self.assertEqual(libraries, sorted([self.decoder, self.common]))
        # The original install name stays the key, so relocation rewrites it.
        self.assertEqual(graph[self.decoder], {"@rpath/libbrotlicommon.1.dylib": self.common})

    def test_rpath_dependency_without_a_matching_runpath_is_rejected(self):
        self.rpaths = {}
        with self.assertRaisesRegex(RuntimeError, "Unresolved dependency in libbrotlidec.1.2.1.dylib"):
            self.inventory()

    def test_loader_path_dependency_resolves_relative_to_the_library(self):
        self.links[self.decoder] = [str(self.decoder), "@loader_path/libbrotlicommon.1.dylib"]
        graph, _ = self.inventory()
        self.assertEqual(graph[self.decoder], {"@loader_path/libbrotlicommon.1.dylib": self.common})


if __name__ == "__main__":
    unittest.main()
