#!/usr/bin/env python3
"""Plan and prepare a Jellyfin EDL plugin release.

Usage:
  release.py version                      print the plugin version and Jellyfin target ABI as JSON
  release.py plan                         decide whether a release or catalog update is needed
  release.py notes VERSION TESTS CHECKS   render the GitHub release notes
  release.py manifest VERSION ZIP PUBLISHED_AT [--dry-run]
                                          add VERSION to manifest.json unless it is already listed
  release.py sums FILE...                 print SHA256SUMS.txt lines for FILE...
  release.py md5 FILE                     print the MD5 of FILE, as the catalog checksum
  release.py test-count TRX               print the passed test count; fail on any failed or skipped test
  release.py check-count EVIDENCE_DIR     print the passed live HTTP check count from drive.json

`version` and `plan` also write their fields to $GITHUB_OUTPUT when it is set.
Errors exit 1 with a message on stderr.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import xml.etree.ElementTree as ElementTree
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CSPROJ = ROOT / "src" / "Jellyfin.Plugin.Edl" / "Jellyfin.Plugin.Edl.csproj"
MANIFEST = ROOT / "manifest.json"
CHANGELOG = ROOT / "CHANGELOG.md"
PLUGIN_GUID = "8b8e1f77-94f8-4e8f-8eaf-c7a8d8bb8d80"
PLUGIN_NAME = "EDL Sidecar API"
ASSET_PREFIX = "Jellyfin.Plugin.Edl"
DEFAULT_REPO = "Editarr-EDL/jellyfin-edl"
VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
HEADING_RE = re.compile(r"^##\s+\[?v?(\d+\.\d+\.\d+)\]?(?:\s.*)?$")
BLOCK_START_RE = re.compile(r"^\s*(?:[-*+]\s|\d+\.\s|#|>|\||```|~~~)")


class ReleaseError(Exception):
    """A release precondition failed; the message says what to fix."""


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


def plan(version: str, tags: list, listed: list, sections: dict) -> dict:
    """Decide what publishing must do for VERSION.

    tags are git tag names, listed the manifest's four-part versions, and sections the CHANGELOG
    sections. A release is needed when tag v<version> is missing; it then requires a CHANGELOG
    section and a version above every tagged and listed one. A manifest update is needed when the
    catalog lacks the version, also after an earlier release whose catalog update never landed.
    """
    tag = f"v{version}"
    released = tag in tags
    in_manifest = f"{version}.0" in listed
    result = {"version": version, "tag": tag, "tagExists": released, "manifestHasVersion": in_manifest,
              "changelogHasVersion": bool(sections.get(version)),
              "releaseNeeded": not released, "manifestNeeded": not in_manifest}
    if not released or not in_manifest:
        section_for(sections, version)
    if not released:
        previous = [(version_tuple(v), f"tag v{v}") for v in tag_versions(tags)]
        previous += [(version_tuple(v)[:3], f"manifest {v}") for v in listed]
        newer = [label for value, label in previous if value >= version_tuple(version)]
        if newer:
            raise ReleaseError(f"version {version} has no tag but is not above {', '.join(sorted(newer))}; "
                               "bump <Version> in the csproj")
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

The ZIP was tested on Jellyfin {jellyfin}. All {tests} .NET tests passed, and the build passed all {checks} HTTP checks on a disposable Jellyfin server. `SHA256SUMS.txt` contains the download checksum.
"""


def utc_timestamp(value: str) -> str:
    """Normalize an ISO 8601 time with a zone, such as GitHub's publishedAt, to UTC with a Z suffix."""
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ReleaseError(f"timestamp {value!r} has no time zone")
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def add_manifest_entry(text: str, entry: dict) -> tuple:
    """Return (new manifest text, changed) with entry first in versions; unchanged if its version is listed."""
    manifest = json.loads(text)
    plugin = manifest_plugin(manifest)
    versions = plugin.setdefault("versions", [])
    if any(existing.get("version") == entry["version"] for existing in versions):
        return text, False
    versions.insert(0, entry)
    return json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", True


def manifest_entry(project: dict, version: str, zip_path: Path, published_at: str, changelog: str, repo: str) -> dict:
    if version != project["version"]:
        raise ReleaseError(f"version {version} does not match csproj <Version> {project['version']}")
    return {"version": project["manifestVersion"], "targetAbi": project["targetAbi"],
            "sourceUrl": f"https://github.com/{repo}/releases/download/v{version}/{asset_name(version)}",
            "checksum": digest(zip_path, "md5"), "timestamp": utc_timestamp(published_at),
            "changelog": changelog}


def digest(path: Path, algorithm: str) -> str:
    hasher = hashlib.new(algorithm)
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def sums_lines(paths: list) -> str:
    """Return lines in `shasum -a 256` format: digest, two spaces, file name."""
    return "".join(f"{digest(Path(path), 'sha256')}  {Path(path).name}\n" for path in paths)


def trx_passed(text: str) -> int:
    """Return the passed count from a TRX file, failing unless every executed test passed and none was skipped."""
    counters = next((node for node in ElementTree.fromstring(text).iter() if node.tag.endswith("Counters")), None)
    if counters is None:
        raise ReleaseError("TRX file has no Counters element")
    total, passed = int(counters.get("total", 0)), int(counters.get("passed", 0))
    if total == 0 or passed != total:
        raise ReleaseError(f"expected every test to pass, TRX reports {passed} of {total} passed")
    return passed


def drive_checks(evidence_dir: Path) -> int:
    drive = json.loads((evidence_dir / "drive.json").read_text())
    checks = drive.get("checks", [])
    if not drive.get("ok") or not checks or not all(check.get("ok") for check in checks):
        raise ReleaseError(f"drive.json in {evidence_dir} does not report every check passing")
    return len(checks)


def git_tags() -> list:
    return subprocess.run(["git", "-C", str(ROOT), "tag", "--list", "v*"],
                          capture_output=True, text=True, check=True).stdout.split()


def write_outputs(values: dict) -> None:
    path = os.environ.get("GITHUB_OUTPUT")
    if path:
        with open(path, "a", encoding="utf-8") as handle:
            for key, value in values.items():
                handle.write(f"{key}={str(value).lower() if isinstance(value, bool) else value}\n")


def main(argv: list) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0 if argv else 64
    command, args = argv[0], argv[1:]
    project = read_project(CSPROJ.read_text())
    if command == "version" and not args:
        print(json.dumps(project, indent=2))
        write_outputs(project)
    elif command == "plan" and not args:
        listed = manifest_versions(json.loads(MANIFEST.read_text()))
        sections = changelog_sections(CHANGELOG.read_text()) if CHANGELOG.exists() else {}
        result = plan(project["version"], git_tags(), listed, sections)
        print(json.dumps(result, indent=2))
        write_outputs(result)
    elif command == "notes" and len(args) == 3:
        sections = changelog_sections(CHANGELOG.read_text())
        print(render_notes(args[0], sections, int(args[1]), int(args[2]), project["jellyfin"]), end="")
    elif command == "manifest" and len(args) in (3, 4) and args[3:] in ([], ["--dry-run"]):
        changelog = catalog_changelog(changelog_sections(CHANGELOG.read_text()), args[0])
        entry = manifest_entry(project, args[0], Path(args[1]), args[2], changelog,
                               os.environ.get("GITHUB_REPOSITORY", DEFAULT_REPO))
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
    elif command == "check-count" and len(args) == 1:
        print(drive_checks(Path(args[0])))
    else:
        print(__doc__, file=sys.stderr)
        return 64
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except (ReleaseError, OSError, ValueError) as error:
        print(f"release.py: {error}", file=sys.stderr)
        sys.exit(1)
