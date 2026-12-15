"""Two release runs add catalog entries through scripts/push-catalog-entry.sh against a local bare repo.

Run with: python3 -B -m unittest discover -s scripts -p 'test_*.py'
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
GUID = "8b8e1f77-94f8-4e8f-8eaf-c7a8d8bb8d80"
IDENTITY = {"GIT_AUTHOR_NAME": "bot", "GIT_AUTHOR_EMAIL": "bot@example.com",
            "GIT_COMMITTER_NAME": "bot", "GIT_COMMITTER_EMAIL": "bot@example.com", "CATALOG_BACKOFF": "0"}


def entry(version: str, checksum: str = "0" * 32) -> dict:
    return {"version": version, "targetAbi": "12.0.0.0", "sourceUrl": f"https://example/{version}.zip",
            "checksum": checksum, "timestamp": "2026-12-14T00:00:00Z", "changelog": f"Release {version}."}


@unittest.skipUnless(shutil.which("git"), "needs git")
class PushCatalogEntryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.env = {**os.environ, **IDENTITY}
        self.remote = self.root / "remote.git"
        self.git(self.root, "init", "--quiet", "--bare", "--initial-branch=main", str(self.remote))
        seed = self.root / "seed"
        self.git(self.root, "clone", "--quiet", str(self.remote), str(seed))
        (seed / "scripts").mkdir()
        for name in ("release.py", "release_assets.py", "push-catalog-entry.sh"):
            shutil.copy2(SCRIPTS / name, seed / "scripts" / name)
        (seed / ".gitignore").write_text("artifacts/\n")
        (seed / "manifest.json").write_text(json.dumps([{"guid": GUID, "versions": [entry("1.0.0.0")]}], indent=2) + "\n")
        self.git(seed, "add", ".")
        self.git(seed, "commit", "--quiet", "-m", "seed")
        self.git(seed, "push", "--quiet", "origin", "HEAD:main")
        self.writers = {name: self.clone(name) for name in ("a", "b")}

    def git(self, cwd: Path, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=cwd, env=self.env, capture_output=True, text=True,
                              check=True).stdout.strip()

    def clone(self, name: str) -> Path:
        path = self.root / name
        self.git(self.root, "clone", "--quiet", str(self.remote), str(path))
        return path

    def push(self, writer: str, data: dict) -> subprocess.CompletedProcess:
        clone = self.writers[writer]
        (clone / "artifacts").mkdir(exist_ok=True)
        (clone / "artifacts" / "entry.json").write_text(json.dumps(data))
        return subprocess.run([str(clone / "scripts" / "push-catalog-entry.sh"), "artifacts/entry.json"], cwd=clone,
                              env=self.env, capture_output=True, text=True)

    def remote_versions(self) -> list:
        text = self.git(self.root, "--git-dir", str(self.remote), "show", "main:manifest.json")
        return [item["version"] for item in json.loads(text)[0]["versions"]]

    def commit_count(self) -> int:
        return int(self.git(self.root, "--git-dir", str(self.remote), "rev-list", "--count", "main"))

    def test_a_push_that_loses_the_race_reapplies_its_entry_on_the_latest_main(self):
        # Writer b's first push is rejected because writer a pushes from b's pre-push hook,
        # after b committed an entry on the main that b fetched.
        a, b = self.writers["a"], self.writers["b"]
        (a / "artifacts").mkdir()
        (a / "artifacts" / "entry.json").write_text(json.dumps(entry("1.0.2.0")))
        hook = b / ".git" / "hooks" / "pre-push"
        hook.write_text(f"""#!/bin/sh
unset $(git rev-parse --local-env-vars)
if [ ! -e "{self.root}/raced" ]; then
  touch "{self.root}/raced"
  (cd "{a}" && scripts/push-catalog-entry.sh artifacts/entry.json) >/dev/null || exit 1
fi
""")
        hook.chmod(0o755)
        result = self.push("b", entry("1.0.1.0"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Attempt 1: push to origin/main was rejected", result.stderr)
        self.assertEqual(self.remote_versions(), ["1.0.2.0", "1.0.1.0", "1.0.0.0"])
        self.assertEqual(self.commit_count(), 3)

    def test_parallel_writers_both_land_in_version_order(self):
        clones = {name: self.writers[name] for name in ("a", "b")}
        processes = []
        for name, version in (("a", "1.0.1.0"), ("b", "1.0.2.0")):
            (clones[name] / "artifacts").mkdir()
            (clones[name] / "artifacts" / "entry.json").write_text(json.dumps(entry(version)))
            processes.append(subprocess.Popen([str(clones[name] / "scripts" / "push-catalog-entry.sh"),
                                               "artifacts/entry.json"], cwd=clones[name], env=self.env,
                                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True))
        for process in processes:
            _, error = process.communicate(timeout=60)
            self.assertEqual(process.returncode, 0, error)
        self.assertEqual(self.remote_versions(), ["1.0.2.0", "1.0.1.0", "1.0.0.0"])

    def test_an_identical_entry_is_a_no_op_and_a_different_one_fails_without_pushing(self):
        self.assertEqual(self.push("a", entry("1.0.1.0")).returncode, 0)
        commits = self.commit_count()
        again = self.push("b", entry("1.0.1.0"))
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("already lists 1.0.1.0", again.stdout)
        conflict = self.push("b", entry("1.0.1.0", checksum="1" * 32))
        self.assertEqual(conflict.returncode, 1)
        self.assertIn("with different data", conflict.stderr)
        self.assertIn("not retrying", conflict.stderr)
        self.assertEqual(self.commit_count(), commits)
        self.assertEqual(self.remote_versions(), ["1.0.1.0", "1.0.0.0"])


if __name__ == "__main__":
    unittest.main()
