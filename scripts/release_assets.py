"""Hash release assets and decide how to complete a release that lacks one of them."""
from __future__ import annotations

import hashlib
import shutil
import zipfile
from pathlib import Path

SUMS_NAME = "SHA256SUMS.txt"
DLL_NAME = "Jellyfin.Plugin.Edl.dll"


class AssetError(Exception):
    """A published asset cannot be reconciled with the verified files; the message says why."""


def digest(path: Path, algorithm: str) -> str:
    hasher = hashlib.new(algorithm)
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def sums_lines(paths: list) -> str:
    """Return lines in `shasum -a 256` format: digest, two spaces, file name."""
    return "".join(f"{digest(Path(path), 'sha256')}  {Path(path).name}\n" for path in paths)


def parse_sums(text: str) -> dict:
    """Map file names to SHA-256 digests from `shasum -a 256` lines, accepting the binary `*` marker."""
    sums = {}
    for line in text.splitlines():
        if line.strip():
            value, name = line.split(None, 1)
            sums[name.strip().lstrip("*")] = value.lower()
    return sums


def zip_member_sha256(zip_path: Path, name: str) -> str:
    with zipfile.ZipFile(zip_path) as archive:
        try:
            return hashlib.sha256(archive.read(name)).hexdigest()
        except KeyError:
            raise AssetError(f"{zip_path.name} has no {name}") from None


def reconcile(zip_name: str, verified: Path, published: Path, upload: Path) -> dict:
    """Decide which assets to upload to a release that may already hold some of them.

    verified holds the tested ZIP and its SHA256SUMS.txt, published the assets already on the
    release, and upload receives the files to add. Existing assets are never replaced:
    - neither published: upload both verified files;
    - only the ZIP: derive SHA256SUMS.txt from the published ZIP, if its DLL is the tested DLL;
    - only SHA256SUMS.txt: upload the verified ZIP, if it has the published checksum;
    - both: upload nothing, if they agree.
    Returns {"upload": [names], "zipSource": "verified" or "published"}.
    """
    tested_zip, published_zip, published_sums = verified / zip_name, published / zip_name, published / SUMS_NAME
    upload.mkdir(parents=True, exist_ok=True)
    if published_sums.exists():
        expected = parse_sums(published_sums.read_text()).get(zip_name)
        if not expected:
            raise AssetError(f"the published {SUMS_NAME} has no line for {zip_name}")
        if published_zip.exists():
            if digest(published_zip, "sha256") != expected:
                raise AssetError(f"the published {zip_name} does not match the published {SUMS_NAME}")
            return {"upload": [], "zipSource": "published"}
        actual = digest(tested_zip, "sha256")
        if actual != expected:
            raise AssetError(f"the tested {zip_name} has SHA-256 {actual}, but the published {SUMS_NAME} "
                             f"lists {expected}; not uploading a ZIP its checksum file does not describe")
        shutil.copyfile(tested_zip, upload / zip_name)
        return {"upload": [zip_name], "zipSource": "verified"}
    if published_zip.exists():
        tested, found = zip_member_sha256(tested_zip, DLL_NAME), zip_member_sha256(published_zip, DLL_NAME)
        if tested != found:
            raise AssetError(f"the published {zip_name} holds {DLL_NAME} {found}, not the tested {tested}; "
                             f"not publishing a {SUMS_NAME} for an untested build")
        (upload / SUMS_NAME).write_text(sums_lines([published_zip]))
        return {"upload": [SUMS_NAME], "zipSource": "published"}
    for name in (zip_name, SUMS_NAME):
        shutil.copyfile(verified / name, upload / name)
    return {"upload": [zip_name, SUMS_NAME], "zipSource": "verified"}
