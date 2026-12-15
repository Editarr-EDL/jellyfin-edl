"""Unit tests for scripts/release.py. Run with: python3 -B -m unittest scripts/test_release.py"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import release  # noqa: E402

CSPROJ = """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <TargetFramework>net10.0</TargetFramework>
    <Version>1.2.3</Version>
  </PropertyGroup>
  <ItemGroup>
    <PackageReference Include="Jellyfin.Controller" Version="12.0.0" ExcludeAssets="runtime" />
    <PackageReference Include="Jellyfin.Model" Version="12.0.0" ExcludeAssets="runtime" />
  </ItemGroup>
</Project>
"""

CHANGELOG = """# Changelog

Intro text that belongs to no release.

## 1.2.3

Fixes the thing for
everyone.

Longer explanation
over two lines.

- a list item
- another

## [1.2.2] - 2026-01-01

Older change.

## Unreleased notes

Ignored.
"""

MANIFEST = [{
    "guid": release.PLUGIN_GUID, "name": "EDL Sidecar API", "category": "General",
    "versions": [{"version": "1.2.2.0", "targetAbi": "12.0.0.0", "sourceUrl": "https://example/1.2.2.zip",
                  "checksum": "0" * 32, "timestamp": "2026-01-01T00:00:00Z", "changelog": "Older change."}],
}]


class ParsingTests(unittest.TestCase):
    def test_reads_version_and_target_abi(self):
        self.assertEqual(release.read_project(CSPROJ), {
            "version": "1.2.3", "manifestVersion": "1.2.3.0", "targetAbi": "12.0.0.0", "jellyfin": "12.0.0"})

    def test_pads_two_part_controller_version(self):
        project = release.read_project(CSPROJ.replace('Controller" Version="12.0.0"', 'Controller" Version="12.1"'))
        self.assertEqual((project["targetAbi"], project["jellyfin"]), ("12.1.0.0", "12.1.0"))

    def test_rejects_four_part_or_missing_version(self):
        with self.assertRaisesRegex(release.ReleaseError, "three-part"):
            release.read_project(CSPROJ.replace("1.2.3", "1.2.3.0"))
        with self.assertRaisesRegex(release.ReleaseError, "three-part"):
            release.read_project(CSPROJ.replace("<Version>1.2.3</Version>", ""))

    def test_rejects_missing_controller_reference(self):
        with self.assertRaisesRegex(release.ReleaseError, "Jellyfin.Controller"):
            release.read_project(CSPROJ.replace("Jellyfin.Controller", "Other"))

    def test_changelog_sections_and_catalog_line(self):
        sections = release.changelog_sections(CHANGELOG)
        self.assertEqual(sorted(sections), ["1.2.2", "1.2.3"])
        self.assertEqual(sections["1.2.2"], "Older change.")
        self.assertEqual(release.catalog_changelog(sections, "1.2.3"), "Fixes the thing for everyone.")

    def test_duplicate_changelog_section_fails(self):
        with self.assertRaisesRegex(release.ReleaseError, "two sections"):
            release.changelog_sections(CHANGELOG + "\n## 1.2.3\n\nAgain.\n")

    def test_catalog_line_must_be_prose(self):
        sections = {"1.0.0": "- only a list\n- of items"}
        with self.assertRaisesRegex(release.ReleaseError, "must be prose"):
            release.catalog_changelog(sections, "1.0.0")

    def test_repository_changelog_covers_released_versions(self):
        sections = release.changelog_sections(release.CHANGELOG.read_text())
        for version in ("1.0.0", "1.0.1"):
            self.assertNotIn("\n", release.catalog_changelog(sections, version))


COMPLETE = {"assets": ["Jellyfin.Plugin.Edl-1.0.1.zip", "SHA256SUMS.txt"], "isDraft": False}
HEAD = "a" * 40


class PlanTests(unittest.TestCase):
    sections = {"1.0.1": "Fix.", "1.0.0": "Initial."}

    def released(self, github=COMPLETE, listed=("1.0.0.0",), tag_commit=HEAD, publishing=False, sections=None):
        """Plan 1.0.1 with tag v1.0.1 at tag_commit and its GitHub release github, building HEAD."""
        return release.plan("1.0.1", ["v1.0.0", "v1.0.1"], list(listed),
                            self.sections if sections is None else sections, github, tag_commit, HEAD, publishing)

    def test_new_version_needs_release_and_manifest(self):
        result = release.plan("1.0.1", ["v1.0.0"], ["1.0.0.0"], self.sections)
        self.assertTrue(result["releaseNeeded"] and result["manifestNeeded"] and result["publishNeeded"])
        self.assertEqual(result["tag"], "v1.0.1")

    def test_new_version_lists_both_assets_as_missing(self):
        result = release.plan("1.0.1", ["v1.0.0"], ["1.0.0.0"], self.sections)
        self.assertEqual(result["missingAssets"], ["Jellyfin.Plugin.Edl-1.0.1.zip", "SHA256SUMS.txt"])
        self.assertFalse(result["releaseExists"] or result["releaseRepair"] or result["tagExists"])

    def test_released_but_unlisted_heals_manifest_only(self):
        result = self.released(tag_commit="b" * 40, publishing=True)
        self.assertFalse(result["releaseNeeded"] or result["releaseRepair"])
        self.assertTrue(result["manifestNeeded"] and result["publishNeeded"])

    def test_released_and_listed_needs_nothing(self):
        result = self.released(listed=("1.0.1.0", "1.0.0.0"), tag_commit="b" * 40, publishing=True, sections={})
        self.assertFalse(result["publishNeeded"])
        self.assertFalse(result["changelogHasVersion"])

    def test_tag_without_release_is_repaired_from_its_own_commit(self):
        result = self.released(github=None, publishing=True)
        self.assertTrue(result["releaseNeeded"] and result["releaseRepair"] and result["tagAtHead"])
        self.assertFalse(result["releaseExists"])
        self.assertEqual(result["missingAssets"], ["Jellyfin.Plugin.Edl-1.0.1.zip", "SHA256SUMS.txt"])

    def test_release_missing_an_asset_is_repaired_from_its_own_commit(self):
        for present, missing in ((["SHA256SUMS.txt"], ["Jellyfin.Plugin.Edl-1.0.1.zip"]),
                                 (["Jellyfin.Plugin.Edl-1.0.1.zip", "notes.txt"], ["SHA256SUMS.txt"])):
            result = self.released(github={"assets": present, "isDraft": False},
                                   listed=("1.0.1.0", "1.0.0.0"), publishing=True)
            self.assertEqual(result["missingAssets"], missing)
            self.assertTrue(result["releaseRepair"] and result["publishNeeded"])
            self.assertFalse(result["manifestNeeded"])

    def test_incomplete_release_on_another_commit_fails_only_when_publishing(self):
        result = self.released(github=None, tag_commit="b" * 40)
        self.assertTrue(result["releaseRepair"])
        self.assertFalse(result["tagAtHead"])
        with self.assertRaisesRegex(release.ReleaseError, "release does not exist; the files tested here"):
            self.released(github=None, tag_commit="b" * 40, publishing=True)
        with self.assertRaisesRegex(release.ReleaseError, "is missing SHA256SUMS.txt"):
            self.released(github={"assets": ["Jellyfin.Plugin.Edl-1.0.1.zip"], "isDraft": False},
                          tag_commit="b" * 40, publishing=True)

    def test_repair_requires_a_changelog_section(self):
        with self.assertRaisesRegex(release.ReleaseError, "no '## 1.0.1' section"):
            self.released(github=None, listed=("1.0.1.0",), sections={})

    def test_a_published_release_without_its_tag_fails(self):
        with self.assertRaisesRegex(release.ReleaseError, "tag v1.0.1 is missing even after fetching"):
            release.plan("1.0.1", ["v1.0.0"], ["1.0.0.0"], self.sections, COMPLETE)

    def test_a_draft_another_run_is_publishing_still_needs_a_release(self):
        draft = {"assets": ["Jellyfin.Plugin.Edl-1.0.1.zip"], "isDraft": True}
        result = release.plan("1.0.1", ["v1.0.0"], ["1.0.0.0"], self.sections, draft, None, HEAD, True)
        self.assertTrue(result["releaseDraft"] and result["releaseNeeded"] and result["publishNeeded"])
        self.assertFalse(result["releaseExists"] or result["releaseRepair"])

    def test_two_commits_with_the_same_new_version_both_plan_a_release(self):
        # Commit X bumps to 1.0.1 and commit Y follows before X's run publishes; both runs plan
        # the release, and publishing lets whichever finishes second find the complete release.
        for head in ("x" * 40, "y" * 40):
            result = release.plan("1.0.1", ["v1.0.0"], ["1.0.0.0"], self.sections, None, None, head, True)
            self.assertTrue(result["releaseNeeded"] and not result["tagExists"])

    def test_a_later_commit_finds_the_complete_release_and_only_lists_it(self):
        # Commit Y planned after commit X published v1.0.1: its tag names X, not Y.
        result = self.released(tag_commit="x" * 40, publishing=True)
        self.assertFalse(result["tagAtHead"] or result["releaseNeeded"] or result["releaseRepair"])
        self.assertTrue(result["manifestNeeded"])
        listed = self.released(tag_commit="x" * 40, listed=("1.0.1.0", "1.0.0.0"), publishing=True)
        self.assertFalse(listed["publishNeeded"])

    def test_a_delayed_bump_ignores_versions_tagged_on_later_commits(self):
        # 1.0.3 was published from a later commit before this 1.0.2 commit's run planned.
        sections = {"1.0.2": "Two."}
        result = release.plan("1.0.2", ["v1.0.1", "v1.0.3"], ["1.0.1.0"], sections,
                              ancestors=["v1.0.1"], parent="1.0.1", head=HEAD, publishing=True)
        self.assertTrue(result["releaseNeeded"] and result["manifestNeeded"])
        with self.assertRaisesRegex(release.ReleaseError, "not above tag v1.0.3 in this commit's history"):
            release.plan("1.0.2", ["v1.0.1", "v1.0.3"], ["1.0.1.0"], sections,
                         ancestors=["v1.0.1", "v1.0.3"], parent="1.0.1")

    def test_version_must_not_drop_below_the_parent_commit(self):
        sections = {"1.0.2": "Two.", "1.0.3": "Three."}
        result = release.plan("1.0.3", ["v1.0.1"], ["1.0.1.0"], sections, ancestors=["v1.0.1"], parent="1.0.3")
        self.assertTrue(result["releaseNeeded"])
        with self.assertRaisesRegex(release.ReleaseError, "below the parent commit's 1.0.3"):
            release.plan("1.0.2", ["v1.0.1"], ["1.0.1.0"], sections, ancestors=["v1.0.1"], parent="1.0.3")

    def test_bump_without_changelog_fails(self):
        with self.assertRaisesRegex(release.ReleaseError, "no '## 1.0.2' section"):
            release.plan("1.0.2", ["v1.0.1"], ["1.0.1.0"], self.sections)

    def test_version_not_above_latest_tag_fails(self):
        with self.assertRaisesRegex(release.ReleaseError, "not above tag v1.1.0"):
            release.plan("1.0.1", ["v1.0.0", "v1.1.0"], ["1.0.0.0"], self.sections)

    def test_version_already_listed_without_tag_fails(self):
        with self.assertRaisesRegex(release.ReleaseError, "manifest 1.0.1.0"):
            release.plan("1.0.1", ["v1.0.0"], ["1.0.1.0", "1.0.0.0"], self.sections)

    def test_version_ordering_is_numeric(self):
        sections = {"1.0.10": "Ten."}
        result = release.plan("1.0.10", ["v1.0.9", "not-a-version"], ["1.0.9.0"], sections)
        self.assertTrue(result["releaseNeeded"])


class NotesTests(unittest.TestCase):
    def test_notes_include_summary_install_and_verification(self):
        notes = release.render_notes("1.2.3", release.changelog_sections(CHANGELOG), 289, 207, "12.0.0")
        self.assertTrue(notes.startswith("Fixes the thing for everyone.\n\nLonger explanation over two lines.\n\n"
                                         "- a list item\n- another\n\n### Install on Jellyfin\n"))
        self.assertIn("update **EDL Sidecar API** to 1.2.3", notes)
        self.assertIn("download `Jellyfin.Plugin.Edl-1.2.3.zip`", notes)
        self.assertIn("**EDL Sidecar API** 1.2.3 appears", notes)
        self.assertIn("tested on Jellyfin 12.0.0. All 289 .NET tests passed, and the packaged ZIP passed all 207 HTTP checks",
                      notes)
        self.assertTrue(notes.endswith("checksum.\n"))

    def test_notes_require_changelog(self):
        with self.assertRaisesRegex(release.ReleaseError, "no '## 9.9.9' section"):
            release.render_notes("9.9.9", {}, 1, 1, "12.0.0")


class ManifestTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.zip = Path(directory.name) / "plugin.zip"
        self.zip.write_bytes(b"plugin bytes")
        self.project = release.read_project(CSPROJ)

    def entry(self, published="2026-12-14T05:13:27Z"):
        return release.manifest_entry(self.project, "1.2.3", self.zip, published, "Fixes it.", "Owner/repo")

    def test_entry_fields(self):
        self.assertEqual(self.entry(), {
            "version": "1.2.3.0", "targetAbi": "12.0.0.0",
            "sourceUrl": "https://github.com/Owner/repo/releases/download/v1.2.3/Jellyfin.Plugin.Edl-1.2.3.zip",
            "checksum": "f9ed6e9b9d2d4eac0f87be8dfa3be47d", "timestamp": "2026-12-14T05:13:27Z",
            "changelog": "Fixes it."})

    def test_timestamp_is_normalized_to_utc(self):
        self.assertEqual(self.entry("2026-12-13T23:13:27-06:00")["timestamp"], "2026-12-14T05:13:27Z")
        with self.assertRaisesRegex(release.ReleaseError, "no time zone"):
            self.entry("2026-12-14T05:13:27")

    def test_entry_version_must_match_csproj(self):
        with self.assertRaisesRegex(release.ReleaseError, "does not match"):
            release.manifest_entry(self.project, "1.2.4", self.zip, "2026-12-14T05:13:27Z", "x", "o/r")

    def test_insert_first_with_repository_format_and_idempotent(self):
        original = json.dumps(MANIFEST, indent=2) + "\n"
        text, changed = release.add_manifest_entry(original, self.entry())
        self.assertTrue(changed)
        self.assertTrue(text.endswith("}\n]\n"))
        self.assertIn('\n    "versions": [\n      {\n        "version": "1.2.3.0",', text)
        self.assertEqual([v["version"] for v in json.loads(text)[0]["versions"]], ["1.2.3.0", "1.2.2.0"])
        again, changed_again = release.add_manifest_entry(text, self.entry())
        self.assertFalse(changed_again)
        self.assertEqual(again, text)

    def test_repository_manifest_round_trips_byte_for_byte(self):
        text = release.MANIFEST.read_text()
        listed = release.manifest_versions(json.loads(text))
        entry = json.loads(text)[0]["versions"][0]
        self.assertEqual(entry["version"], listed[0])
        self.assertEqual(release.add_manifest_entry(text, entry), (text, False))
        self.assertEqual(json.dumps(json.loads(text), indent=2, ensure_ascii=False) + "\n", text)

    def test_entries_stay_newest_first_whatever_order_releases_finish(self):
        def entry(version):
            return {"version": version, "targetAbi": "12.0.0.0", "changelog": version}

        start = json.dumps([{"guid": release.PLUGIN_GUID, "versions": [entry("1.0.0.0")]}], indent=2) + "\n"
        orders = (["1.0.2.0", "1.0.1.0", "1.0.10.0"], ["1.0.1.0", "1.0.10.0", "1.0.2.0"],
                  ["1.0.10.0", "1.0.2.0", "1.0.1.0"])
        results = set()
        for order in orders:
            text = start
            for version in order:
                text, changed = release.add_manifest_entry(text, entry(version))
                self.assertTrue(changed)
            self.assertEqual([v["version"] for v in json.loads(text)[0]["versions"]],
                             ["1.0.10.0", "1.0.2.0", "1.0.1.0", "1.0.0.0"])
            results.add(text)
        self.assertEqual(len(results), 1)
        older, changed = release.add_manifest_entry(start, entry("0.9.0.0"))
        self.assertEqual([v["version"] for v in json.loads(older)[0]["versions"]], ["1.0.0.0", "0.9.0.0"])

    def test_a_listed_version_with_different_data_is_a_conflict(self):
        text, _ = release.add_manifest_entry(json.dumps(MANIFEST, indent=2) + "\n", self.entry())
        changed_entry = {**self.entry(), "checksum": "0" * 32}
        with self.assertRaisesRegex(release.ReleaseError, "already lists 1.2.3.0 with different data"):
            release.add_manifest_entry(text, changed_entry)

    def test_unknown_plugin_fails(self):
        with self.assertRaisesRegex(release.ReleaseError, "must list plugin"):
            release.add_manifest_entry("[]", self.entry())


class DigestAndEvidenceTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.dir = Path(directory.name)

    def test_sums_match_shasum_format(self):
        path = self.dir / "a.zip"
        path.write_bytes(b"abc")
        self.assertEqual(release.sums_lines([str(path)]),
                         "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad  a.zip\n")
        self.assertEqual(release.digest(path, "md5"), "900150983cd24fb0d6963f7d28e17f72")

    def test_trx_counts(self):
        trx = ('<TestRun xmlns="http://microsoft.com/schemas/VisualStudio/TeamTest/2010"><ResultSummary>'
               '<Counters total="{t}" executed="{t}" passed="{p}" failed="0" /></ResultSummary></TestRun>')
        self.assertEqual(release.trx_passed(trx.format(t=289, p=289)), 289)
        with self.assertRaisesRegex(release.ReleaseError, "288 of 289"):
            release.trx_passed(trx.format(t=289, p=288))
        with self.assertRaisesRegex(release.ReleaseError, "0 of 0"):
            release.trx_passed(trx.format(t=0, p=0))

    def live_evidence(self, **changes):
        plugin = self.dir / "plugin"
        plugin.mkdir(exist_ok=True)
        (plugin / "Jellyfin.Plugin.Edl.dll").write_bytes(b"dll")
        (plugin / "LICENSE").write_bytes(b"license")
        dll = release.digest(plugin / "Jellyfin.Plugin.Edl.dll", "sha256")
        files = {"Jellyfin.Plugin.Edl.dll": dll, "LICENSE": release.digest(plugin / "LICENSE", "sha256")}
        records = {
            "run.json": {"pluginSource": "prebuilt", "pluginDir": str(plugin), "pluginFiles": files},
            "doctor.json": {"ok": True, "checks": [{"check": "deployed DLL is this build", "ok": True,
                                                    "detail": [dll, "/config/plugins/x/Jellyfin.Plugin.Edl.dll"]}]},
            "drive.json": {"ok": True, "checks": [{"ok": True}] * 207},
        }
        for name, change in changes.items():
            change(records[name + ".json"])
        for name, record in records.items():
            (self.dir / name).write_text(json.dumps(record))
        return plugin

    def test_live_check_counts_a_run_of_the_packaged_files(self):
        plugin = self.live_evidence()
        self.assertEqual(release.live_checks(self.dir, plugin), 207)

    def test_live_check_rejects_a_run_that_did_not_test_the_packaged_files(self):
        cases = {
            "did not deploy": {"run": lambda r: r.update(pluginSource="build")},
            "deployed {": {"run": lambda r: r["pluginFiles"].update(LICENSE="0" * 64)},
            "doctor did not find": {"doctor": lambda d: d["checks"][0].update(detail=["0" * 64])},
            "no check": {"doctor": lambda d: d.update(checks=[])},
            "every check": {"drive": lambda d: d.update(ok=False)},
        }
        for message, change in cases.items():
            with self.subTest(message):
                plugin = self.live_evidence(**change)
                with self.assertRaisesRegex(release.ReleaseError, message):
                    release.live_checks(self.dir, plugin)

    def test_outputs_written_for_github(self):
        output = self.dir / "out"
        os.environ["GITHUB_OUTPUT"] = str(output)
        self.addCleanup(os.environ.pop, "GITHUB_OUTPUT")
        release.write_outputs({"publishNeeded": True, "version": "1.2.3", "missingAssets": ["a.zip", "b.txt"]})
        self.assertEqual(output.read_text(), "publishNeeded=true\nversion=1.2.3\nmissingAssets=a.zip,b.txt\n")


if __name__ == "__main__":
    unittest.main()
