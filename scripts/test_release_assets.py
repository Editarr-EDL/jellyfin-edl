"""Tests for scripts/release_assets.py and scripts/zip-plugin.sh. Run with:
python3 -B -m unittest discover -s scripts -p 'test_*.py'"""
from __future__ import annotations

import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
import zipfile
from datetime import datetime, timezone
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import release_assets  # noqa: E402
from release_assets import SUMS_NAME, AssetError  # noqa: E402

ZIP = "Jellyfin.Plugin.Edl-1.2.3.zip"


def dos_time(epoch: int) -> tuple:
    """The UTC time Info-ZIP stores for epoch: DOS times have two-second resolution, rounded up."""
    return datetime.fromtimestamp(epoch + epoch % 2, timezone.utc).timetuple()[:6]


def plugin_zip(path: Path, dll: bytes, license_text: bytes = b"license") -> Path:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr(release_assets.DLL_NAME, dll)
        archive.writestr("LICENSE", license_text)
    path.write_bytes(buffer.getvalue())
    return path


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        root = Path(directory.name)
        self.verified, self.published, self.upload = root / "verified", root / "published", root / "upload"
        self.verified.mkdir()
        self.published.mkdir()
        plugin_zip(self.verified / ZIP, b"tested dll")
        (self.verified / SUMS_NAME).write_text(release_assets.sums_lines([self.verified / ZIP]))

    def reconcile(self):
        return release_assets.reconcile(ZIP, self.verified, self.published, self.upload)

    def uploaded(self):
        return sorted(path.name for path in self.upload.iterdir()) if self.upload.exists() else []

    def test_an_empty_release_gets_both_verified_files(self):
        self.assertEqual(self.reconcile(), {"upload": [ZIP, SUMS_NAME], "zipSource": "verified"})
        self.assertEqual((self.upload / ZIP).read_bytes(), (self.verified / ZIP).read_bytes())
        self.assertEqual(self.uploaded(), sorted([ZIP, SUMS_NAME]))

    def test_a_published_zip_of_the_tested_dll_gets_sums_derived_from_it(self):
        published = plugin_zip(self.published / ZIP, b"tested dll", b"other zip bytes, same DLL")
        self.assertNotEqual(published.read_bytes(), (self.verified / ZIP).read_bytes())
        self.assertEqual(self.reconcile(), {"upload": [SUMS_NAME], "zipSource": "published"})
        self.assertEqual((self.upload / SUMS_NAME).read_text(), release_assets.sums_lines([published]))
        self.assertEqual(self.uploaded(), [SUMS_NAME])

    def test_a_published_zip_of_another_dll_is_refused(self):
        plugin_zip(self.published / ZIP, b"untested dll")
        with self.assertRaisesRegex(AssetError, "not the tested"):
            self.reconcile()
        self.assertEqual(self.uploaded(), [])

    def test_published_sums_get_the_tested_zip_only_when_they_describe_it(self):
        shutil.copyfile(self.verified / SUMS_NAME, self.published / SUMS_NAME)
        self.assertEqual(self.reconcile(), {"upload": [ZIP], "zipSource": "verified"})
        self.assertEqual(self.uploaded(), [ZIP])

    def test_published_sums_for_another_zip_are_refused(self):
        (self.published / SUMS_NAME).write_text(f"{'0' * 64}  {ZIP}\n")
        with self.assertRaisesRegex(AssetError, "does not describe"):
            self.reconcile()
        (self.published / SUMS_NAME).write_text(f"{'0' * 64}  other.zip\n")
        with self.assertRaisesRegex(AssetError, "no line for"):
            self.reconcile()
        self.assertEqual(self.uploaded(), [])

    def test_a_complete_release_needs_nothing_if_consistent(self):
        plugin_zip(self.published / ZIP, b"published dll")
        (self.published / SUMS_NAME).write_text(release_assets.sums_lines([self.published / ZIP]))
        self.assertEqual(self.reconcile(), {"upload": [], "zipSource": "published"})
        (self.published / SUMS_NAME).write_text(f"{'0' * 64} *{ZIP}\n")
        with self.assertRaisesRegex(AssetError, "does not match"):
            self.reconcile()

    def test_parse_sums_accepts_text_and_binary_markers(self):
        self.assertEqual(release_assets.parse_sums("AB  a.zip\n\ncd *b.zip\n"), {"a.zip": "ab", "b.zip": "cd"})


@unittest.skipUnless(shutil.which("zip") and shutil.which("git"), "needs zip and git")
class ZipPluginTests(unittest.TestCase):
    """scripts/zip-plugin.sh gives the same bytes for the same files, whatever their metadata."""

    files = {"b.dll": b"dll", "a.json": b"{}", "LICENSE": b"license"}

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)

    def package(self, name: str, order: list, mode: int, mtime: float, env: dict) -> bytes:
        stage = self.root / name
        stage.mkdir()
        for file_name in order:
            (stage / file_name).write_bytes(self.files[file_name])
            os.chmod(stage / file_name, mode)
            os.utime(stage / file_name, (mtime, mtime))
        output = self.root / f"{name}.zip"
        subprocess.run([str(SCRIPTS / "zip-plugin.sh"), str(stage), str(output)], check=True,
                       env={**os.environ, **env})
        return output.read_bytes()

    def test_same_files_give_the_same_zip(self):
        epoch = "1765689207"
        first = self.package("one", ["b.dll", "a.json", "LICENSE"], 0o600, 1_000_000_000,
                             {"SOURCE_DATE_EPOCH": epoch, "TZ": "America/Chicago"})
        second = self.package("two", ["LICENSE", "a.json", "b.dll"], 0o755, time.time(),
                              {"SOURCE_DATE_EPOCH": epoch, "TZ": "Asia/Tokyo"})
        self.assertEqual(first, second)
        with zipfile.ZipFile(io.BytesIO(first)) as archive:
            infos = archive.infolist()
        stamp = dos_time(int(epoch))
        self.assertEqual([info.filename for info in infos], ["LICENSE", "a.json", "b.dll"])
        for info in infos:
            self.assertEqual((info.date_time, info.external_attr >> 16, info.extra), (stamp, 0o100644, b""))

    def test_without_source_date_epoch_the_head_commit_time_is_used(self):
        environment = {key: value for key, value in os.environ.items() if key != "SOURCE_DATE_EPOCH"}
        head = int(subprocess.run(["git", "-C", str(SCRIPTS), "log", "-1", "--format=%ct"],
                                  capture_output=True, text=True, check=True).stdout)
        with unittest.mock.patch.dict(os.environ, environment, clear=True):
            data = self.package("head", ["LICENSE"], 0o644, time.time(), {})
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            self.assertEqual(archive.infolist()[0].date_time, dos_time(head))


if __name__ == "__main__":
    unittest.main()
