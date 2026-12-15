"""Tests for deploying a prebuilt plugin folder with --plugin-dir instead of building the checkout."""

from __future__ import annotations

import contextlib
import hashlib
import io
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import instance
import library
import verify


class Stop(Exception):
    """Ends a launch once the plugin is staged, before any container starts."""


class PrebuiltPluginTests(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name).resolve()
        self.plugin = self.root / "plugin"
        self.plugin.mkdir()
        for name in (*instance.PLUGIN_FILES, "LICENSE"):
            (self.plugin / name).write_bytes(f"bytes of {name}".encode())

    def test_accepts_a_folder_of_regular_files_with_every_plugin_file(self):
        self.assertEqual(instance.prebuilt_files(self.plugin), sorted([*instance.PLUGIN_FILES, "LICENSE"]))
        self.assertEqual(instance.plugin_dir(str(self.plugin)), self.plugin)

    def test_refuses_a_missing_file_a_link_a_subfolder_or_a_linked_folder(self):
        (self.root / "linked").symlink_to(self.plugin)
        with self.assertRaisesRegex(ValueError, "symbolic link"):
            instance.plugin_dir(str(self.root / "linked"))
        with self.assertRaisesRegex(ValueError, "missing"):
            instance.plugin_dir(str(self.root / "missing"))
        (self.plugin / "sub").mkdir()
        with self.assertRaisesRegex(ValueError, "only regular files"):
            instance.plugin_dir(str(self.plugin))
        (self.plugin / "sub").rmdir()
        (self.plugin / "extra.dll").symlink_to(self.plugin / "LICENSE")
        with self.assertRaisesRegex(ValueError, "only regular files"):
            instance.plugin_dir(str(self.plugin))
        (self.plugin / "extra.dll").unlink()
        (self.plugin / instance.PLUGIN_FILES[0]).unlink()
        with self.assertRaisesRegex(ValueError, "lacks"):
            instance.plugin_dir(str(self.plugin))

    def test_stages_every_file_byte_for_byte(self):
        scratch = self.root / "scratch"
        scratch.mkdir()
        staged = instance.stage_prebuilt(self.plugin, scratch)
        self.assertEqual(staged, scratch / "config-seed" / "plugins" / instance.PLUGIN_DIR)
        self.assertEqual({p.name: p.read_bytes() for p in staged.iterdir()},
                         {p.name: p.read_bytes() for p in self.plugin.iterdir()})

    def test_a_prebuilt_launch_deploys_the_folder_without_the_sdk_or_a_build(self):
        scratch = self.root / "scratch"
        scratch.mkdir()
        evidence_dir = self.root / "evidence"
        evidence_dir.mkdir()
        images = []

        def generate_video(*_):
            raise Stop()

        def build_plugin(*_):
            raise AssertionError("a prebuilt launch must not build")

        run = {"runId": "r1", "pluginDir": str(self.plugin)}
        with unittest.mock.patch.object(instance, "preflight", lambda found: images.extend(found) or {}), \
                unittest.mock.patch.object(instance, "new_scratch", lambda run_id: scratch), \
                unittest.mock.patch.object(instance, "build_plugin", build_plugin), \
                unittest.mock.patch.object(instance, "generate_video", generate_video), \
                unittest.mock.patch.object(library, "load_manifest", lambda fixture: {}):
            with self.assertRaises(Stop):
                verify.launch(evidence_dir, run)
        dll = (self.plugin / instance.PLUGIN_FILES[0]).read_bytes()
        self.assertEqual(images, [instance.JELLYFIN_IMAGE])
        self.assertEqual(run["pluginSource"], "prebuilt")
        self.assertEqual(run["pluginSha256"], hashlib.sha256(dll).hexdigest())
        self.assertEqual(sorted(run["pluginFiles"]), sorted([*instance.PLUGIN_FILES, "LICENSE"]))

    def test_an_invalid_plugin_dir_is_usage_before_any_evidence(self):
        with unittest.mock.patch.object(verify, "EVIDENCE_ROOT", self.root / "verify"), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(verify.main(["run", "--plugin-dir", str(self.root / "missing")]), 64)
            self.assertEqual(verify.main(["launch", "--plugin-dir", str(self.root / "missing")]), 64)
            self.assertEqual(verify.main(["launch", "--plugin-dir"]), 64)
        self.assertFalse((self.root / "verify").exists())


if __name__ == "__main__":
    unittest.main()
