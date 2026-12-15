"""Keep interrupted libmpv downloads out of the verified source cache."""
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import libmpv_build as builder


class LibmpvDownloadTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.recipe = self.root / "recipe"
        self.recipe.mkdir()
        self.downloads = self.root / "build/downloads"
        self.downloads.mkdir(parents=True)
        self.data = b"verified source archive"
        self.item = {"archive": "source.tar.gz", "url": "https://example/source.tar.gz",
                     "sha256": hashlib.sha256(self.data).hexdigest()}
        self.archive = self.downloads / "source.tar.gz"
        self.partial = self.downloads / "source.tar.gz.part"

    def test_failed_or_cancelled_download_leaves_no_partial_or_cache(self):
        for error in (RuntimeError("download failed"), KeyboardInterrupt(), SystemExit(143)):
            with self.subTest(error=type(error).__name__):
                def download(args):
                    Path(args[-1]).write_bytes(b"incomplete")
                    raise error
                with self.assertRaises(type(error)):
                    builder.fetch_source_archive(self.item, self.recipe, self.downloads, download)
                self.assertFalse(self.archive.exists())
                self.assertFalse(self.partial.exists())

    def test_checksum_failure_does_not_publish_cache_and_retry_succeeds(self):
        def download_bad(args):
            Path(args[-1]).write_bytes(b"incorrect bytes")
        with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
            builder.fetch_source_archive(self.item, self.recipe, self.downloads, download_bad)
        self.assertFalse(self.archive.exists())
        self.assertFalse(self.partial.exists())
        def download_good(args):
            Path(args[-1]).write_bytes(self.data)
        result = builder.fetch_source_archive(self.item, self.recipe, self.downloads, download_good)
        self.assertEqual(result, self.archive)
        self.assertEqual(result.read_bytes(), self.data)
        self.assertFalse(self.partial.exists())

    def test_invalid_supplied_archive_is_not_published_or_modified(self):
        supplied = self.recipe / self.item["archive"]
        supplied.write_bytes(b"incorrect supplied source")
        download = Mock()
        with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
            builder.fetch_source_archive(self.item, self.recipe, self.downloads, download)
        download.assert_not_called()
        self.assertEqual(supplied.read_bytes(), b"incorrect supplied source")
        self.assertFalse(self.archive.exists())
        self.assertFalse(self.partial.exists())

    def test_verified_cache_is_preserved_without_redownload(self):
        self.archive.write_bytes(self.data)
        download = Mock()
        result = builder.fetch_source_archive(self.item, self.recipe, self.downloads, download)
        download.assert_not_called()
        self.assertEqual(result.read_bytes(), self.data)

    def test_existing_bad_cache_is_preserved_for_inspection(self):
        self.archive.write_bytes(b"existing bad cache")
        download = Mock()
        with self.assertRaisesRegex(RuntimeError, "checksum mismatch"):
            builder.fetch_source_archive(self.item, self.recipe, self.downloads, download)
        download.assert_not_called()
        self.assertEqual(self.archive.read_bytes(), b"existing bad cache")

    def test_cached_prefix_recovers_only_exact_recipe_partials(self):
        recipe = {"sources": [self.item]}
        (self.recipe / "recipe.json").write_text(json.dumps(recipe))
        self.archive.write_bytes(self.data)
        self.partial.write_bytes(b"abandoned partial")
        unrelated = self.downloads / "unrelated.part"
        unrelated.write_bytes(b"caller-owned")
        inputs = {"recipe_sha256": "test recipe"}
        key = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()[:16]
        prefix = self.downloads.parent / key / "prefix"
        prefix.mkdir(parents=True)
        (prefix / "build-receipt.json").write_text("{}")
        with patch.object(builder.platform, "machine", return_value="arm64"), \
             patch.object(builder.sys, "platform", "darwin"), \
             patch.object(builder, "recipe_hash", return_value="test recipe"), \
             patch.object(builder, "build_inputs", return_value=({}, inputs)), \
             patch.object(builder, "verify_prefix") as verify:
            self.assertEqual(builder.build(self.recipe, self.downloads.parent), prefix)
        verify.assert_called_once_with(prefix, self.recipe)
        self.assertFalse(self.partial.exists())
        self.assertEqual(self.archive.read_bytes(), self.data)
        self.assertEqual(unrelated.read_bytes(), b"caller-owned")

    def test_partial_symlink_is_not_followed_or_deleted(self):
        outside = self.root / "caller-owned"
        outside.write_bytes(b"keep")
        self.partial.symlink_to(outside)
        with self.assertRaisesRegex(RuntimeError, "Unexpected libmpv download path"):
            builder.remove_partial_downloads({"sources": [self.item]}, self.downloads)
        self.assertTrue(self.partial.is_symlink())
        self.assertEqual(outside.read_bytes(), b"keep")

    def test_recipe_cannot_route_partial_cleanup_outside_downloads(self):
        for name in ("../caller-owned", "/tmp/caller-owned", ".", "..", ""):
            with self.subTest(name=name), self.assertRaisesRegex(RuntimeError, "Invalid libmpv source archive name"):
                builder.remove_partial_downloads({"sources": [{**self.item, "archive": name}]}, self.downloads)


if __name__ == "__main__":
    unittest.main()
