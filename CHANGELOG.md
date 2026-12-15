# Changelog

Each release has a `## <version>` section matching `<Version>` in
`src/Jellyfin.Plugin.Edl/Jellyfin.Plugin.Edl.csproj`. The first paragraph is the
one-line changelog shown in the Jellyfin plugin catalog. The whole section is the
summary at the top of the GitHub release notes.

## 1.0.1

Accepts every MovieContentFilter version Editarr writes, including MCF 1.1.1 and its nine newer categories, by checking only the structure of MCF files.

Plugin 1.0.0 rejected MCF 1.1.1 files, which Editarr writes when a cue uses one
of the nine newer categories (gore, abuse, innuendo, immodesty, sexualRape,
sizeism, ableism, ageism, other), so users with those files got no MCF filter.

The plugin now checks only the structure of an MCF file, not its version or
category names, so later MCF additions in Editarr need no plugin update. Size,
encoding, and file-path safety checks are unchanged, and an invalid personal
file still returns `422` instead of falling back to the default.

## 1.0.0

Initial catalog release with per-user and default EDL and MCF exports for Jellyfin 12.0.

The plugin serves personal EDL and Movie Content Filter (MCF) exports from
Editarr. When a user has no personal export, it serves the item's default.
Server API keys can read default exports only.

If upgrading from a build that served EDL files directly beside videos, follow
the [Editarr upgrade guide](https://github.com/Editarr-EDL/Editarr/blob/main/docs/multi-user-guide.md#upgrade-a-single-user-installation)
to copy them into the new export folders before switching plugins.
