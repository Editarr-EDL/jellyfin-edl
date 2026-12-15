"""scripts/publish-release.sh beside other release runs, with a fake gh and a local bare repo.

Run with: python3 -B -m unittest discover -s scripts -p 'test_*.py'
"""
from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import release_assets  # noqa: E402

VERSION = "1.0.2"
TAG = f"v{VERSION}"
ZIP = f"Jellyfin.Plugin.Edl-{VERSION}.zip"
SUMS = "SHA256SUMS.txt"
ENV = {"GIT_AUTHOR_NAME": "bot", "GIT_AUTHOR_EMAIL": "bot@example.com", "GIT_COMMITTER_NAME": "bot",
       "GIT_COMMITTER_EMAIL": "bot@example.com", "RELEASE_WAIT_SECONDS": "0", "RELEASE_WAIT_ATTEMPTS": "5"}

# Stands in for gh release view/create/download/upload, keeping the release in a JSON state file.
FAKE_GH = r'''#!/usr/bin/env python3
import json, os, shutil, subprocess, sys
path = os.environ["FAKE_GH_STATE"]
state = json.load(open(path))
args = sys.argv[1:]
state["log"].append(args)
def save():
    json.dump(state, open(path, "w"))
def option(name):
    return args[args.index(name) + 1]
release = state["release"]
action = args[1]
if action == "view":
    if release is None:
        save(); sys.stderr.write("release not found\n"); sys.exit(1)
    if option("--json") == "isDraft":
        draft = release["draft"]
        if draft and state.get("draftViews", 0) > 0:
            state["draftViews"] -= 1
            release["draft"] = state["draftViews"] > 0
        save(); print(json.dumps({"isDraft": draft})); sys.exit(0)
    save(); print("\n".join(release["assets"])); sys.exit(0)
if action == "create":
    if state.get("onCreate") == "collide":
        state["release"] = state["collideWith"]
        remote, ref, commit = state["collideTag"]
        subprocess.run(["git", "--git-dir", remote, "update-ref", ref, commit], check=True)
        save(); sys.stderr.write("HTTP 422: Validation Failed (already_exists)\n"); sys.exit(1)
    files = []
    for a in args[3:]:
        if a.startswith("--"):
            break
        files.append(a)
    state["release"] = {"draft": False, "assets": {os.path.basename(f): f for f in files}}
    save(); sys.exit(0)
if action == "download":
    name = option("--pattern")
    shutil.copyfile(release["assets"][name], os.path.join(option("--dir"), name))
    save(); sys.exit(0)
if action == "upload":
    for f in args[3:]:
        name = os.path.basename(f)
        if name in release["assets"]:
            save(); sys.stderr.write(f"asset {name} already exists\n"); sys.exit(1)
        kept = os.path.join(os.path.dirname(path), "uploaded-" + name)
        shutil.copyfile(f, kept)
        release["assets"][name] = kept
    save(); sys.exit(0)
sys.exit(2)
'''


def plugin_zip(path: Path, dll: bytes, extra: bytes = b"") -> Path:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        archive.writestr("Jellyfin.Plugin.Edl.dll", dll)
        archive.writestr("LICENSE", b"license" + extra)
    path.write_bytes(buffer.getvalue())
    return path


@unittest.skipUnless(shutil.which("git") and shutil.which("jq"), "needs git and jq")
class PublishReleaseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        (bin_dir / "gh").write_text(FAKE_GH)
        (bin_dir / "gh").chmod(0o755)
        self.state_path = self.root / "gh-state.json"
        self.env = {**os.environ, **ENV, "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                    "FAKE_GH_STATE": str(self.state_path), "GITHUB_OUTPUT": str(self.root / "output")}
        self.env.pop("GH_TOKEN", None)
        remote = self.root / "remote.git"
        self.git(self.root, "init", "--quiet", "--bare", str(remote))
        self.repo = self.root / "repo"
        self.git(self.root, "clone", "--quiet", str(remote), str(self.repo))
        (self.repo / "scripts").mkdir()
        for name in ("publish-release.sh", "release.py", "release_assets.py"):
            shutil.copy2(SCRIPTS / name, self.repo / "scripts" / name)
        self.git(self.repo, "add", ".")
        self.git(self.repo, "commit", "--quiet", "-m", "X")
        self.git(self.repo, "push", "--quiet", "origin", "HEAD:refs/heads/main")
        self.commit_x = self.git(self.repo, "rev-parse", "HEAD")
        self.dist = self.root / "dist"
        self.dist.mkdir()
        plugin_zip(self.dist / ZIP, b"tested dll")
        (self.dist / SUMS).write_text(self.sums(self.dist / ZIP))
        (self.dist / "release-notes.md").write_text("notes\n")

    def git(self, cwd: Path, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=cwd, env=self.env, capture_output=True, text=True,
                              check=True).stdout.strip()

    @staticmethod
    def sums(path: Path) -> str:
        return release_assets.sums_lines([path])

    def tag_x(self):
        self.git(self.repo, "push", "--quiet", "origin", f"{self.commit_x}:refs/tags/{TAG}")

    def published(self, *names: str, extra: bytes = b"other build", draft: bool = False) -> dict:
        """A release another run published: same DLL, different ZIP bytes, with the named assets."""
        folder = self.root / "other"
        folder.mkdir(exist_ok=True)
        plugin_zip(folder / ZIP, b"tested dll", extra)
        (folder / SUMS).write_text(self.sums(folder / ZIP))
        return {"draft": draft, "assets": {name: str(folder / name) for name in names}}

    def run_publish(self, release=None, built=None, **state) -> subprocess.CompletedProcess:
        self.state_path.write_text(json.dumps({"release": release, "log": [], **state}))
        env = {**self.env, "GITHUB_SHA": built or self.commit_x}
        result = subprocess.run([str(self.repo / "scripts" / "publish-release.sh"), VERSION, str(self.dist)],
                                cwd=self.repo, env=env, capture_output=True, text=True)
        self.state = json.loads(self.state_path.read_text())
        return result

    def output(self) -> str:
        path = self.root / "output"
        return path.read_text() if path.exists() else ""

    def calls(self, action: str) -> list:
        return [call for call in self.state["log"] if call[1] == action]

    def test_no_release_creates_one_for_this_commit(self):
        result = self.run_publish()
        self.assertEqual(result.returncode, 0, result.stderr)
        [create] = self.calls("create")
        self.assertEqual(create[create.index("--target") + 1], self.commit_x)
        self.assertEqual(sorted(self.state["release"]["assets"]), [ZIP, SUMS])
        self.assertIn("zipSource=verified", self.output())

    def test_losing_the_create_race_to_a_complete_release_publishes_nothing(self):
        # Commit Y's run finds no release, then X's run publishes v1.0.2 before Y's create.
        result = self.run_publish(built="y" * 40, onCreate="collide", collideWith=self.published(ZIP, SUMS),
                                  collideTag=[str(self.root / "remote.git"), f"refs/tags/{TAG}", self.commit_x])
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"already complete (tag at {self.commit_x})", result.stdout)
        self.assertIn("another run created it", result.stderr)
        self.assertEqual(self.calls("upload"), [])
        self.assertIn("zipSource=published", self.output())

    def test_a_draft_from_another_run_is_awaited_then_left_alone(self):
        self.tag_x()
        result = self.run_publish(self.published(ZIP, SUMS, draft=True), built="y" * 40, draftViews=2)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("is a draft", result.stderr)
        self.assertEqual(self.calls("create") + self.calls("upload"), [])

    def test_a_draft_that_never_publishes_fails(self):
        result = self.run_publish(self.published(ZIP, draft=True), draftViews=99)
        self.assertEqual(result.returncode, 1)
        self.assertIn("stayed a draft", result.stderr)

    def test_an_incomplete_release_for_another_commit_fails_without_uploading(self):
        self.tag_x()
        result = self.run_publish(self.published(ZIP), built="y" * 40)
        self.assertEqual(result.returncode, 1)
        self.assertIn("is incomplete and its tag names", result.stderr)
        self.assertEqual(self.calls("upload"), [])

    def test_an_incomplete_release_for_this_commit_is_completed_from_its_zip(self):
        self.tag_x()
        result = self.run_publish(self.published(ZIP))
        self.assertEqual(result.returncode, 0, result.stderr)
        [upload] = self.calls("upload")
        self.assertEqual([Path(f).name for f in upload[3:]], [SUMS])
        self.assertIn("zipSource=published", self.output())

    def test_a_tag_without_a_release_for_another_commit_fails_without_creating(self):
        self.tag_x()
        result = self.run_publish(built="y" * 40)
        self.assertEqual(result.returncode, 1)
        self.assertIn("has no release", result.stderr)
        self.assertEqual(self.calls("create"), [])


if __name__ == "__main__":
    unittest.main()
