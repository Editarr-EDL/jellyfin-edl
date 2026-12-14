#!/usr/bin/env python3
"""Plan and prepare a Jellyfin EDL plugin release.

Usage:
  release.py version                      print the plugin version and Jellyfin target ABI as JSON
  release.py plan [--publishing]          decide whether a release, a release repair, or a catalog
                                          update is needed; --publishing also fails when an
                                          incomplete release's tag is not the commit being built
  release.py notes VERSION TESTS CHECKS   render the GitHub release notes
  release.py manifest VERSION ZIP PUBLISHED_AT [--dry-run]
                                          add VERSION to manifest.json unless it is already listed
  release.py entry VERSION ZIP PUBLISHED_AT
                                          print the catalog entry for VERSION as JSON
  release.py apply-entry ENTRY_JSON MANIFEST
                                          add the entry in ENTRY_JSON to MANIFEST in version order;
                                          no change if listed identically, an error if listed otherwise
  release.py sums FILE...                 print SHA256SUMS.txt lines for FILE...
  release.py md5 FILE                     print the MD5 of FILE, as the catalog checksum
  release.py test-count TRX               print the passed test count; fail on any failed or skipped test
  release.py reconcile VERSION VERIFIED_DIR PUBLISHED_DIR UPLOAD_DIR
                                          copy into UPLOAD_DIR the assets a release with the assets in
                                          PUBLISHED_DIR still needs; never replaces a published asset
  release.py live-check EVIDENCE_DIR PLUGIN_DIR
                                          print the passed live HTTP check count; fail unless the run
                                          deployed exactly the files in PLUGIN_DIR

`version` and `plan` also write their fields to $GITHUB_OUTPUT when it is set.
Errors exit 1 with a message on stderr.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from datetime import datetime, timezone
from pathlib import Path

from release_assets import DLL_NAME, SUMS_NAME, AssetError, digest, reconcile, sums_lines

ROOT = Path(__file__).resolve().parents[1]
CSPROJ = ROOT / "src" / "Jellyfin.Plugin.Edl" / "Jellyfin.Plugin.Edl.csproj"
MANIFEST = ROOT / "manifest.json"
CHANGELOG = ROOT / "CHANGELOG.md"
PLUGIN_GUID = "8b8e1f77-94f8-4e8f-8eaf-c7a8d8bb8d80"
PLUGIN_NAME = "EDL Sidecar API"
ASSET_PREFIX = "Jellyfin.Plugin.Edl"
DEFAULT_REPO = "Editarr-EDL/jellyfin-edl"
DEPLOYED_DLL_CHECK = "deployed DLL is this build"
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
HEADING_RE = re.compile(r"^##\s+\[?v?(\d+\.\d+\.\d+)\]?(?:\s.*)?$")
BLOCK_START_RE = re.compile(r"^\s*(?:[-*+]\s|\d+\.\s|#|>|\||```|~~~)")


class ReleaseError(Exception):
    """A release precondition failed; the message says what to fix."""


def release_assets(version: str) -> list:
    return [asset_name(version), SUMS_NAME]


def version_tuple(version: str) -> tuple:
    return tuple(int(part) for part in version.split("."))


def asset_name(version: str) -> str:
    return f"{ASSET_PREFIX}-{version}.zip"


def read_project(text: str) -> dict:
    """Return the plugin version, its four-part catalog version, and the Jellyfin target ABI from csproj XML."""
    root = ElementTree.fromstring(text)
    versions = [node.text.strip() for node in root.iter("Version") if node.text]
    if len(versions) != 1 or not VERSION_RE.match(versions[0]):
        raise ReleaseError(f"csproj must have one three-part <Version>, found {versions}")
    controller = [node.get("Version", "") for node in root.iter("PackageReference")
                  if node.get("Include") == "Jellyfin.Controller"]
    if len(controller) != 1 or not re.match(r"^\d+(\.\d+){1,3}$", controller[0]):
        raise ReleaseError(f"csproj must reference one Jellyfin.Controller version, found {controller}")
    parts = controller[0].split(".")
    jellyfin = ".".join((parts + ["0", "0"])[:3])
    return {"version": versions[0], "manifestVersion": versions[0] + ".0",
            "targetAbi": ".".join((parts + ["0"] * 4)[:4]), "jellyfin": jellyfin}


def changelog_sections(text: str) -> dict:
    """Map each `## <version>` heading to its section body, stripped of surrounding blank lines."""
    sections, current, lines = {}, None, []
    for line in text.splitlines() + ["## end-of-file"]:
        if line.startswith("## "):
            if current:
                sections[current] = "\n".join(lines).strip()
            match = HEADING_RE.match(line)
            current, lines = (match.group(1) if match else None), []
            if current in sections:
                raise ReleaseError(f"CHANGELOG.md has two sections for {current}")
        elif current:
            lines.append(line)
    return sections


def paragraphs(markdown: str) -> list:
    """Split markdown into blocks, joining soft-wrapped prose lines so GitHub renders them as one paragraph."""
    blocks = [block.strip("\n") for block in re.split(r"\n\s*\n", markdown.strip()) if block.strip()]
    return [" ".join(line.strip() for line in block.splitlines())
            if not any(BLOCK_START_RE.match(line) for line in block.splitlines()) else block
            for block in blocks]


def section_for(sections: dict, version: str) -> str:
    body = sections.get(version, "")
    if not body:
        raise ReleaseError(f"CHANGELOG.md has no '## {version}' section with text; add one before releasing {version}")
    return body


def catalog_changelog(sections: dict, version: str) -> str:
    """Return the section's first paragraph as the one-line catalog changelog."""
    first = paragraphs(section_for(sections, version))[0]
    if "\n" in first:
        raise ReleaseError(f"the first paragraph of CHANGELOG.md '## {version}' must be prose, not a list or heading")
    return first


def manifest_plugin(manifest: list) -> dict:
    matches = [plugin for plugin in manifest if plugin.get("guid") == PLUGIN_GUID]
    if len(matches) != 1:
        raise ReleaseError(f"manifest.json must list plugin {PLUGIN_GUID} once")
    return matches[0]


def manifest_versions(manifest: list) -> list:
    return [entry["version"] for entry in manifest_plugin(manifest).get("versions", [])]


def tag_versions(tags: list) -> list:
    return [tag[1:] for tag in tags if re.match(r"^v\d+\.\d+\.\d+$", tag)]


def plan(version: str, tags: list, listed: list, sections: dict, release: dict | None = None,
         tag_commit: str | None = None, head: str | None = None, publishing: bool = False,
         ancestors: list | None = None, parent: str | None = None) -> dict:
    """Decide what publishing must do for VERSION.

    tags are all git tag names, listed the manifest's four-part versions, sections the CHANGELOG
    sections, release the GitHub release for v<version> as {"assets": [names], "isDraft": bool}
    or None, tag_commit the commit the tag points at, head the commit being built, ancestors the
    tags on head's history (all tags when None), and parent the <Version> of head's first parent.

    A new version must be above every version tagged in head's history and listed in head's
    manifest, and must not be below parent. Tags on later commits are ignored, so a delayed run
    for 1.0.2 still publishes after 1.0.3; the catalog keeps versions in order.

    A release is needed when the tag, the published release, or one of its two assets is missing.
    A draft, which another run creates while it uploads assets, still needs a release; publishing
    waits for it. A new tag requires a CHANGELOG section. An existing tag whose release is incomplete is repaired only from its own commit,
    so with publishing a tag elsewhere fails. A complete release needs nothing, whichever commit
    its tag names, so a later commit with the same version only adds a missing catalog entry. A
    manifest update is needed whenever the catalog lacks the version.
    """
    tag = f"v{version}"
    tagged = tag in tags
    draft = release is not None and bool(release.get("isDraft"))
    if release is not None and not draft and not tagged:
        raise ReleaseError(f"release {tag} is published but tag {tag} is missing even after fetching it; "
                           "fix the release by hand")
    missing = [name for name in release_assets(version) if release is None or name not in release.get("assets", [])]
    in_manifest = f"{version}.0" in listed
    tag_at_head = tagged and tag_commit is not None and tag_commit == head
    result = {"version": version, "tag": tag, "tagExists": tagged, "tagCommit": tag_commit or "",
              "tagAtHead": tag_at_head, "releaseExists": release is not None and not draft,
              "releaseDraft": draft, "missingAssets": missing,
              "manifestHasVersion": in_manifest, "changelogHasVersion": bool(sections.get(version)),
              "releaseNeeded": bool(missing) or release is None or draft, "manifestNeeded": not in_manifest}
    result["releaseRepair"] = tagged and result["releaseNeeded"]
    if result["releaseNeeded"] or not in_manifest:
        section_for(sections, version)
    if not tagged:
        history = tag_versions(tags if ancestors is None else ancestors)
        previous = [(version_tuple(v), f"tag v{v}") for v in history]
        previous += [(version_tuple(v)[:3], f"manifest {v}") for v in listed]
        newer = [label for value, label in previous if value >= version_tuple(version)]
        if newer:
            raise ReleaseError(f"version {version} has no tag but is not above {', '.join(sorted(newer))} "
                               "in this commit's history; bump <Version> in the csproj")
        if parent and version_tuple(version) < version_tuple(parent):
            raise ReleaseError(f"<Version> {version} is below the parent commit's {parent}; bump it instead")
    if publishing and result["releaseRepair"] and not tag_at_head:
        state = f"is missing {', '.join(missing)}" if release is not None else "does not exist"
        raise ReleaseError(f"tag {tag} points at {tag_commit or 'an unknown commit'}, not the commit being built "
                           f"({head}), and its release {state}; the files tested here do not belong to that tag. "
                           "Complete the release by hand or bump <Version>")
    result["publishNeeded"] = result["releaseNeeded"] or result["manifestNeeded"]
    return result


def render_notes(version: str, sections: dict, tests: int, checks: int, jellyfin: str) -> str:
    """Render release notes: the CHANGELOG section, install steps, and the verification summary."""
    summary = "\n\n".join(paragraphs(section_for(sections, version)))
    asset = asset_name(version)
    return f"""{summary}

### Install on Jellyfin

**From the plugin catalog:** if you added the **Editarr EDL** repository, open **Dashboard → Plugins → Catalog**, install or update **{PLUGIN_NAME}** to {version}, and restart Jellyfin.

**Manually:**
1. Stop Jellyfin and download `{asset}`.
2. Extract it into the `Jellyfin.Plugin.Edl` folder under your Jellyfin data directory's `plugins` folder, replacing any existing plugin files.
3. Start Jellyfin and confirm **{PLUGIN_NAME}** {version} appears under **Dashboard → Plugins**.

The ZIP was tested on Jellyfin {jellyfin}. All {tests} .NET tests passed, and the packaged ZIP passed all {checks} HTTP checks on a disposable Jellyfin server. `SHA256SUMS.txt` contains the download checksum.
"""


def utc_timestamp(value: str) -> str:
    """Normalize an ISO 8601 time with a zone, such as GitHub's publishedAt, to UTC with a Z suffix."""
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ReleaseError(f"timestamp {value!r} has no time zone")
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def add_manifest_entry(text: str, entry: dict) -> tuple:
    """Return (new manifest text, changed) with entry added to versions, which stay newest first.

    The entry goes before the first listed version below it, so releases that finish out of order
    still list in version order. An identical entry already listed changes nothing; a different
    entry for the same version raises ReleaseError instead of replacing what the catalog serves.
    """
    manifest = json.loads(text)
    versions = manifest_plugin(manifest).setdefault("versions", [])
    for existing in versions:
        if existing.get("version") == entry["version"]:
            if existing != entry:
                raise ReleaseError(f"manifest.json already lists {entry['version']} with different data: "
                                   f"{json.dumps(existing)} instead of {json.dumps(entry)}")
            return text, False
    key = version_tuple(entry["version"])
    at = next((i for i, existing in enumerate(versions) if version_tuple(existing["version"]) < key), len(versions))
    versions.insert(at, entry)
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", True


def manifest_entry(project: dict, version: str, zip_path: Path, published_at: str, changelog: str, repo: str) -> dict:
    if version != project["version"]:
        raise ReleaseError(f"version {version} does not match csproj <Version> {project['version']}")
    return {"version": project["manifestVersion"], "targetAbi": project["targetAbi"],
            "sourceUrl": f"https://github.com/{repo}/releases/download/v{version}/{asset_name(version)}",
            "checksum": digest(zip_path, "md5"), "timestamp": utc_timestamp(published_at),
            "changelog": changelog}


def release_entry(project: dict, version: str, zip_path: str, published_at: str) -> dict:
    """Build VERSION's catalog entry from this checkout's CHANGELOG and csproj and the published ZIP."""
    changelog = catalog_changelog(changelog_sections(CHANGELOG.read_text()), version)
    return manifest_entry(project, version, Path(zip_path), published_at, changelog,
                          os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPO))


def trx_passed(text: str) -> int:
    """Return the passed count from a TRX file, failing unless every executed test passed and none was skipped."""
    counters = next((node for node in ElementTree.fromstring(text).iter() if node.tag.endswith("Counters")), None)
    if counters is None:
        raise ReleaseError("TRX file has no Counters element")
    total, passed = int(counters.get("total", 0)), int(counters.get("passed", 0))
    if total == 0 or passed != total:
        raise ReleaseError(f"expected every test to pass, TRX reports {passed} of {total} passed")
    return passed


def live_checks(evidence_dir: Path, plugin_dir: Path) -> int:
    """Return the passed live check count, failing unless the run deployed exactly the files in plugin_dir.

    run.json must record a prebuilt deployment of plugin_dir whose file hashes equal those files, doctor
    must have found that DLL inside the server, and every drive check must have passed.
    """
    run = json.loads((evidence_dir / "run.json").read_text())
    files = {path.name: digest(path, "sha256") for path in sorted(plugin_dir.iterdir())}
    if run.get("pluginSource") != "prebuilt" or Path(run.get("pluginDir", "")).resolve() != plugin_dir.resolve():
        raise ReleaseError(f"the live check did not deploy {plugin_dir}; run verify.py with --plugin-dir")
    if run.get("pluginFiles") != files:
        raise ReleaseError(f"the live check deployed {run.get('pluginFiles')}, not the files in {plugin_dir}: {files}")
    doctor = json.loads((evidence_dir / "doctor.json").read_text())
    deployed = next((check for check in doctor.get("checks", []) if check.get("check") == DEPLOYED_DLL_CHECK), {})
    detail = deployed.get("detail") or [""]
    if not deployed.get("ok") or detail[0] != files[DLL_NAME]:
        raise ReleaseError(f"doctor did not find {DLL_NAME} {files[DLL_NAME]} deployed: {deployed or 'no check'}")
    drive = json.loads((evidence_dir / "drive.json").read_text())
    checks = drive.get("checks", [])
    if not drive.get("ok") or not checks or not all(check.get("ok") for check in checks):
        raise ReleaseError(f"drive.json in {evidence_dir} does not report every check passing")
    return len(checks)


def git(*args: str, cwd: Path = ROOT) -> str:
    return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, check=True).stdout.strip()


def github_release(tag: str, repo: str) -> dict | None:
    """Look up the GitHub release for tag with gh; None when it does not exist."""
    result = subprocess.run(["gh", "release", "view", tag, "-R", repo, "--json", "assets,isDraft"],
                            capture_output=True, text=True)
    if result.returncode != 0:
        if "release not found" in result.stderr.lower():
            return None
        raise ReleaseError(f"could not look up release {tag}: {result.stderr.strip()}")
    data = json.loads(result.stdout)
    return {"assets": [asset["name"] for asset in data.get("assets", [])], "isDraft": bool(data.get("isDraft"))}


def git_tags(cwd: Path = ROOT, merged: str | None = None) -> list:
    """Return local v* tags, or only those on merged's history."""
    return git("tag", "--list", "v*", *(["--merged", merged] if merged else []), cwd=cwd).split()


def repository_tags(tag: str, release: dict | None, cwd: Path = ROOT) -> list:
    """Return local tags, first fetching tag when its release is published but the checkout predates it.

    GitHub creates a release's tag when it publishes the release, possibly after this checkout.
    """
    tags = git_tags(cwd)
    if release is not None and not release.get("isDraft") and tag not in tags:
        subprocess.run(["git", "-C", str(cwd), "fetch", "--quiet", "--no-tags", "origin",
                        f"+refs/tags/{tag}:refs/tags/{tag}"], capture_output=True, text=True)
        tags = git_tags(cwd)
    return tags


def parent_version(cwd: Path = ROOT) -> str | None:
    """Return the csproj <Version> of HEAD's first parent, or None without a parent or version."""
    result = subprocess.run(["git", "-C", str(cwd), "show", f"HEAD^:{CSPROJ.relative_to(ROOT).as_posix()}"],
                            capture_output=True, text=True)
    try:
        return read_project(result.stdout)["version"] if result.returncode == 0 else None
    except (ReleaseError, ElementTree.ParseError):
        return None


def write_outputs(values: dict) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            for key, value in values.items():
                if isinstance(value, bool):
                    value = str(value).lower()
                elif isinstance(value, list):
                    value = ",".join(value)
                handle.write(f"{key}={value}\n")


def main(argv: list) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if argv else 64
    command, args = argv[0], argv[1:]
    if command == "apply-entry" and len(args) == 2:
        # apply-entry and reconcile read no project files, so a copy of this script works anywhere.
        manifest = Path(args[1])
        text, changed = add_manifest_entry(manifest.read_text(), json.loads(Path(args[0]).read_text()))
        if changed:
            manifest.write_text(text)
        print(json.dumps({"changed": changed}))
        return 0
    if command == "reconcile" and len(args) == 4:
        result = reconcile(asset_name(args[0]), *(Path(arg) for arg in args[1:]))
        print(json.dumps(result, indent=2))
        write_outputs(result)
        return 0
    project = read_project(CSPROJ.read_text())
    if command == "version" and not args:
        print(json.dumps(project, indent=2))
        write_outputs(project)
    elif command == "plan" and args in ([], ["--publishing"]):
        listed = manifest_versions(json.loads(MANIFEST.read_text()))
        sections = changelog_sections(CHANGELOG.read_text()) if CHANGELOG.exists() else {}
        tag = f"v{project['version']}"
        release = github_release(tag, os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPO))
        tags = repository_tags(tag, release)
        tag_commit = git("rev-list", "-n", "1", f"refs/tags/{tag}") if tag in tags else None
        result = plan(project["version"], tags, listed, sections, release, tag_commit, git("rev-parse", "HEAD"),
                      publishing=bool(args), ancestors=git_tags(merged="HEAD"), parent=parent_version())
        print(json.dumps(result, indent=2))
        write_outputs(result)
    elif command == "notes" and len(args) == 3:
        sections = changelog_sections(CHANGELOG.read_text())
        print(render_notes(args[0], sections, int(args[1]), int(args[2]), project["jellyfin"]), end="")
    elif command == "entry" and len(args) == 3:
        print(json.dumps(release_entry(project, *args), indent=2, ensure_ascii=False))
    elif command == "manifest" and len(args) in (3, 4) and args[3:] in ([], ["--dry-run"]):
        entry = release_entry(project, *args[:3])
        text, changed = add_manifest_entry(MANIFEST.read_text(), entry)
        if changed and not args[3:]:
            MANIFEST.write_text(text)
        print(json.dumps({"changed": changed, "dryRun": bool(args[3:]), "entry": entry}, indent=2))
        write_outputs({"changed": changed})
    elif command == "sums" and args:
        print(sums_lines(args), end="")
    elif command == "md5" and len(args) == 1:
        print(digest(Path(args[0]), "md5"))
    elif command == "test-count" and len(args) == 1:
        print(trx_passed(Path(args[0]).read_text()))
    elif command == "live-check" and len(args) == 2:
        print(live_checks(Path(args[0]), Path(args[1])))
    else:
        print(__doc__, file=sys.stderr)
        return 64
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (ReleaseError, AssetError, OSError, ValueError) as error:
        print(f"release.py: {error}", file=sys.stderr)
        sys.exit(1)
