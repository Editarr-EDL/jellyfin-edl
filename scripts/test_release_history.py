"""release.py's view of git history: tags on the built commit's history, the parent's version, and
fetching a release's tag created after checkout. Uses local repositories.

Run with: python3 -B -m unittest discover -s scripts -p 'test_*.py'
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
sys.path.insert(0, str(SCRIPTS))

import release  # noqa: E402

CSPROJ = release.CSPROJ.relative_to(release.ROOT)
IDENTITY = {"GIT_AUTHOR_NAME": "bot", "GIT_AUTHOR_EMAIL": "bot@example.com",
            "GIT_COMMITTER_NAME": "bot", "GIT_COMMITTER_EMAIL": "bot@example.com"}
PUBLISHED = {"assets": [], "isDraft": False}


@unittest.skipUnless(shutil.which("git"), "needs git")
class HistoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        patcher = unittest.mock.patch.dict(os.environ, IDENTITY)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.remote = self.root / "remote.git"
        self.run_git(self.root, "init", "--quiet", "--bare", str(self.remote))
        self.repo = self.root / "repo"
        self.run_git(self.root, "clone", "--quiet", str(self.remote), str(self.repo))
        self.commits = {}
        for version, tagged in (("1.0.1", True), ("1.0.2", False), ("1.0.3", True)):
            path = self.repo / CSPROJ
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"<Project><PropertyGroup><Version>{version}</Version></PropertyGroup><ItemGroup>"
                            '<PackageReference Include="Jellyfin.Controller" Version="12.0.0" />'
                            "</ItemGroup></Project>\n")
            self.run_git(self.repo, "add", ".")
            self.run_git(self.repo, "commit", "--quiet", "-m", f"Set version {version}")
            self.commits[version] = self.run_git(self.repo, "rev-parse", "HEAD")
            if tagged:
                self.run_git(self.repo, "tag", f"v{version}")
        self.run_git(self.repo, "push", "--quiet", "--tags", "origin", "HEAD:refs/heads/main")

    def run_git(self, cwd: Path, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()

    def test_a_delayed_bump_sees_only_tags_on_its_history(self):
        self.run_git(self.repo, "checkout", "--quiet", self.commits["1.0.2"])
        self.assertEqual(release.git_tags(self.repo), ["v1.0.1", "v1.0.3"])
        ancestors = release.git_tags(self.repo, merged="HEAD")
        self.assertEqual(ancestors, ["v1.0.1"])
        with unittest.mock.patch.object(release, "ROOT", self.repo), \
                unittest.mock.patch.object(release, "CSPROJ", self.repo / CSPROJ):
            parent = release.parent_version(self.repo)
        self.assertEqual(parent, "1.0.1")
        result = release.plan("1.0.2", release.git_tags(self.repo), ["1.0.1.0"], {"1.0.2": "Two."},
                              ancestors=ancestors, parent=parent)
        self.assertTrue(result["releaseNeeded"])

    def test_the_first_commit_has_no_parent_version(self):
        self.run_git(self.repo, "checkout", "--quiet", self.commits["1.0.1"])
        with unittest.mock.patch.object(release, "ROOT", self.repo), \
                unittest.mock.patch.object(release, "CSPROJ", self.repo / CSPROJ):
            self.assertIsNone(release.parent_version(self.repo))

    def test_a_published_releases_tag_created_after_checkout_is_fetched(self):
        clone = self.root / "clone"
        self.run_git(self.root, "clone", "--quiet", str(self.remote), str(clone))
        self.run_git(self.repo, "tag", "v1.0.4")
        self.run_git(self.repo, "push", "--quiet", "origin", "v1.0.4")
        self.assertNotIn("v1.0.4", release.git_tags(clone))
        self.assertNotIn("v1.0.4", release.repository_tags("v1.0.4", None, clone))
        self.assertNotIn("v1.0.4", release.repository_tags("v1.0.4", {"assets": [], "isDraft": True}, clone))
        self.assertIn("v1.0.4", release.repository_tags("v1.0.4", PUBLISHED, clone))

    def test_a_missing_tag_stays_missing_and_the_plan_reports_it(self):
        clone = self.root / "clone"
        self.run_git(self.root, "clone", "--quiet", str(self.remote), str(clone))
        tags = release.repository_tags("v1.0.9", PUBLISHED, clone)
        self.assertNotIn("v1.0.9", tags)
        with self.assertRaisesRegex(release.ReleaseError, "missing even after fetching"):
            release.plan("1.0.9", tags, [], {"1.0.9": "Nine."}, PUBLISHED)


if __name__ == "__main__":
    unittest.main()
