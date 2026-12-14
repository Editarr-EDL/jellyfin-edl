# jellyfin-edl

Jellyfin plugin that serves each signed-in user's EDL or MCF for a video, or the
item's default file when that user has none. A server API key gets only the
default file. EDL and MCF have separate routes and are selected independently.

## What It Does

Given a Jellyfin library item ID and optional media source ID, the plugin:

1. Takes the user from the request's Jellyfin session, or treats a server API key
   as the server, even when the request names a user. Requests with neither are
   refused before any lookup.
2. Resolves the item through Jellyfin's access rules for that user, or across
   every library for an API key, then the requested version among the item's
   media sources.
3. For a user, reads that version's personal file in the requested format and,
   only when it is absent, the default. For an API key, reads only the default.
4. Validates the file as that format and returns its exact bytes.

For `/media/Movies/Movie/Movie.mkv` and a user whose Jellyfin ID is `<id>`
(32 lowercase hex digits):

| Scope | EDL | MCF |
| --- | --- | --- |
| Personal | `/media/Movies/Movie/edl/<id>/Movie.user-<id>.edl` | `/media/Movies/Movie/mcf/<id>/Movie.user-<id>.mcf` |
| Default | `/media/Movies/Movie/edl/Movie.edl` | `/media/Movies/Movie/mcf/Movie.mcf` |
| Legacy, never read | `/media/Movies/Movie/Movie.edl` | `/media/Movies/Movie/Movie.mcf` |

An invalid or unreadable personal file is reported and never replaced by the
default. A symbolic link or directory at either file path counts as invalid.
Only the final file is checked: `edl/`, `mcf/`, and the `<id>/` folders inside
them may be symbolic links to folders elsewhere.

An API key's response depends only on the default file. It never reads a personal
file, so it neither returns personal bytes nor reveals whether personal files exist.

This plugin never serves an adjacent `Movie.edl` or `Movie.mcf`, which earlier
releases used. Those files stay on disk. To make one available, copy it to
`edl/Movie.edl` or `mcf/Movie.mcf`, or export it again from Editarr. A copy keeps
the original for an earlier plugin build until you upgrade.

### Install in Jellyfin

1. As a Jellyfin administrator, open **Dashboard → Plugins → Repositories**
   and add a repository named **Editarr EDL** with this URL.

   ```text
   https://raw.githubusercontent.com/Editarr-EDL/jellyfin-edl/main/manifest.json
   ```

2. Open **Plugins → Catalog**, select **EDL Sidecar API**, and click **Install**.
3. Restart Jellyfin and confirm that **EDL Sidecar API** appears under
   **My Plugins**.

The catalog release targets Jellyfin 12.0. If you use an older version of the
plugin with Editarr, follow the upgrade order in [Compatibility](#compatibility).

## Compatibility

- Jellyfin 12.0. The plugin builds against `Jellyfin.Controller` and
  `Jellyfin.Model` 12.0.0 on .NET 10. The live checks run the
  `jellyfin/jellyfin:12.0.0` image pinned by digest
  `sha256:baba630419915985442f315f08b0cf46d9f4c8a0cc4bd38e94a6d35751dd5ef5`.
- Editarr with multi-user support. Both sides follow the export layout contract
  `editarr-export-layout-1`. Its shared cases live in the
  `tests/fixtures/export-layout-v1/` directory. The verified pair is this
  plugin at `9127daf` with Editarr `a617b836`, both on their
  `multi-user/implementation` branches. The Editarr wave 17 combined run tested
  this plugin with Editarr `f8122834`. That run passed the Editarr `verify.mjs
  auth --plugin-interop` journey, which drives this repository's `verify.py
  matrix`, and this repository's helper unit tests.
  `a617b836` changes only formatting in Editarr test, script, and verifier
  files. The commits after the pair in both repositories change only
  documentation and task records.
- MCF 1.1.1 needs plugin 1.0.1 or later. Editarr writes a 1.1.1 header when an
  exported cue uses one of the nine 1.1.1 categories, and otherwise writes 1.1.0.
  Plugin 1.0.0 rejects 1.1.1 files with `422` and `MCF version is not supported`,
  so upgrade the plugin before or with an Editarr release that exports 1.1.1.
- An Editarr release from before multi-user support writes only the adjacent
  `Movie.edl`, which this plugin never reads. Earlier plugin builds read only that
  adjacent file. To keep EDL playback without a gap, stop Editarr, copy the
  files into the new layout while the earlier plugin still serves the adjacent
  files, upgrade Editarr, and then install this plugin. If you install this
  plugin first, players get no EDL until each file is in the new layout. No file
  is lost in either order. Editarr's multi-user guide gives the full procedure
  and a copy script that never replaces an existing file.

## API Contract

- Routes: `GET /Plugins/Edl/ByItem/{itemId}?mediaSourceId={versionId}` for EDL and
  `GET /Plugins/Edl/Mcf/ByItem/{itemId}?mediaSourceId={versionId}` for MCF. Both
  follow the rules below. `mediaSourceId` is optional and defaults to the item's
  own file. It must be one of the item's media sources visible to the requester.
- Auth: a signed-in user's access token, or a server API key. The user always
  comes from the token; the routes take no user parameter, and `userId` in the
  query is ignored.
- `200 OK`: the file's exact bytes, as `text/plain; charset=utf-8` for EDL or
  `text/vtt; charset=utf-8` for MCF (an MCF document is a WebVTT file), with an
  `ETag` that differs for each user or API key, item, version, and format.
- `304 Not Modified`: `If-None-Match` matches that same response's `ETag`. A
  user's `ETag` never matches an API key's response, or the reverse, and an EDL
  `ETag` never matches an MCF response, or the reverse.
- `401 Unauthorized`: no token.
- `403 Forbidden`: an authenticated request with neither a user nor an API key.
- `404 Not Found`: no item, version, or local file visible to the requester, or no
  personal or default file in the requested format. For an API key, no default
  file, whatever personal files exist.
- `422 Unprocessable Entity`: the selected file is invalid for its format, with
  JSON diagnostics.
- `500 Internal Server Error`: the selected file exists but cannot be read.
- Every response except Jellyfin's own 401 carries `Cache-Control: private, no-cache`.

Example 422 response shapes:

```json
{
	"Diagnostics": [
		{
			"LineNumber": 3,
			"Message": "Unsupported action 'skip'"
		}
	]
}
```

```json
{
	"Diagnostics": [
		{
			"LineNumber": 1,
			"Message": "MCF version is not supported"
		}
	]
}
```

## Supported EDL Variants

The validator currently supports:

- Whitespace-delimited rows with at least 3 fields: `start end action`
- Numeric actions: `0`, `1`, `2`, `3`
- Named actions: `cut`, `mute`, `scene`, `commercial`
- Comment lines starting with `#`, `;`, or `//`
- Blank lines

Validation rules:

- The file is at most 1 MiB, as in Editarr's EDL parser. The plugin reads at
  most one byte past that limit from either format's file, so a larger file is
  reported as invalid without being read whole.
- `start` and `end` must parse as invariant-culture numbers.
- `end` must be greater than `start`.
- Action token must be in the supported action set.

## Supported MCF Versions

The MCF route accepts MovieContentFilter 1.0.0, 1.1.0, and 1.1.1 documents by the
rules of Editarr's strict MCF parser (`scanner/formats/mcf_parser.py`, run without a media
duration). It never rewrites a file. A valid file is served byte for byte, and the
first problem in an invalid file is reported with Editarr's message and line
number (0 when the problem has no line).

- At most 1 MiB, UTF-8 without a byte order mark, every line ending in LF or CRLF,
  and at most 4096 code points per line.
- The header `WEBVTT MovieContentFilter 1.0.0`, `1.1.0`, or `1.1.1`, then a blank
  line. Any other version is rejected.
- In 1.1.0 and 1.1.1 only, an optional `NOTE` metadata block of `TITLE`, `YEAR`, `TYPE`,
  `SEASON`, `EPISODE`, `SOURCE`, `IMDB`, `RELEASE`, and `COMMENT` lines in that
  order, each at most once, with a value that has no leading or trailing
  whitespace. `YEAR` is a non-negative and `SEASON` and `EPISODE` positive 64-bit
  integers without leading zeros. `TYPE` is `movie`, `series`, or `episode`.
  `SOURCE` and `IMDB` are `http` or `https` URLs with an authority, and `IMDB`
  names `imdb.com` or a subdomain of it.
- A required `NOTE` block with `START` and `END` timestamps, `START` at or above 0
  and below `END`.
- Cues of a `HH:MM:SS.mmm --> HH:MM:SS.mmm` line (two or more hour digits) with
  start below end, then one or more payload lines, separated by single blank
  lines. A payload is `category=severity` or `category=severity=channel`, with an
  optional ` # comment` that is not empty and has no `-->`. The category is one of
  the 97 tokens of Editarr's MCF registry, the severity `low`, `medium`, or `high`,
  and the channel `both`, `video`, or `audio`. At most 10,000 payloads.
- MCF 1.1.1 is Editarr's extension of 1.1.0 (Editarr `docs/mcf-1.1.1.md`). It
  follows the 1.1.0 rules and also accepts nine categories: `gore`, `abuse`,
  `innuendo`, `immodesty`, `sexualRape`, `sizeism`, `ableism`, `ageism`, and
  `other`. A 1.0.0 or 1.1.0 file that names one of them is invalid with
  `MCF category <token> requires version 1.1.1` on that payload's line.

Every number is ASCII digits, as in Editarr's parser. The plugin is looser than
that parser only in `SOURCE` and `IMDB` URLs, where it skips two `urlsplit`
checks, measured on a shared corpus. These are the NFKC check of a non-ASCII
authority and the check of a bracketed IPv6 or IPvFuture host. A URL that only
those checks reject is accepted. The plugin does not compare cue times with the
media's runtime.

## Project Layout

- `src/Jellyfin.Plugin.Edl/`: plugin implementation
- `tests/Jellyfin.Plugin.Edl.Tests/`: unit tests
- `PLAN.md`: wave-based execution plan

## Build and Test (Docker)

Use Docker if local dotnet is not installed.

Build image:

```bash
docker build -t jellyfin-edl-dev -f Dockerfile.dev .
```

Build plugin project:

```bash
docker run --rm -v "$PWD:/workspace" -w /workspace mcr.microsoft.com/dotnet/sdk:10.0 \
	dotnet build ./src/Jellyfin.Plugin.Edl/Jellyfin.Plugin.Edl.csproj -c Release
```

Run tests:

```bash
docker run --rm -v "$PWD:/workspace" -w /workspace mcr.microsoft.com/dotnet/sdk:10.0 \
	dotnet test ./tests/Jellyfin.Plugin.Edl.Tests/Jellyfin.Plugin.Edl.Tests.csproj -c Release
```

## Integration Harness (Docker Compose)

Stage plugin artifacts and start Jellyfin:

```bash
./scripts/stage-plugin.sh
docker compose up -d
```

Run baseline smoke checks (Jellyfin up, plugin seen in logs, route reachable with auth enforced):

```bash
./scripts/jellyfin-smoke.sh
```

Create local media fixtures for fast API-path checks:

```bash
./scripts/create-fixtures.sh
```

The fixture script creates `dev/media` with valid/missing/invalid default EDL scenarios and a short setup guide.

Run authenticated endpoint checks with a real item ID. Use a signed-in user's access token, for example `AccessToken` from `POST /Users/AuthenticateByName`, to check personal files. An API key gets only the default file.

```bash
JELLYFIN_USER_TOKEN="<user_access_token>" \
JELLYFIN_ITEM_ID="<library_item_guid>" \
EXPECTED_STATUS="200" \
./scripts/jellyfin-smoke.sh
```

Optional negative-path checks:

```bash
JELLYFIN_USER_TOKEN="<user_access_token>" JELLYFIN_ITEM_ID="<guid_without_edl>" EXPECTED_STATUS="404" ./scripts/jellyfin-smoke.sh
JELLYFIN_USER_TOKEN="<user_access_token>" JELLYFIN_ITEM_ID="<guid_with_invalid_edl>" EXPECTED_STATUS="422" ./scripts/jellyfin-smoke.sh
```

Run per-user EDL and MCF cases against an isolated `verify.py launch` with
`./scripts/run-edl-matrix.sh EVIDENCE_DIR CASES_JSON LABEL`. The
[verify-jellyfin-edl skill](.github/skills/verify-jellyfin-edl/SKILL.md) describes the
case format and the paired Editarr journey.

Run the original single-token 200/404/422 matrix in one command:

```bash
JELLYFIN_USER_TOKEN="<user_access_token>" \
JELLYFIN_ITEM_ID_VALID="<valid_guid>" \
JELLYFIN_ITEM_ID_MISSING_EDL="<missing_edl_guid>" \
JELLYFIN_ITEM_ID_INVALID_EDL="<invalid_edl_guid>" \
./scripts/run-edl-matrix.sh
```

Create a distributable plugin zip:

```bash
./scripts/package-plugin.sh
```

This writes output to `artifacts/packages/Jellyfin.Plugin.Edl.zip`.

Stop services:

```bash
docker compose down
```

## Publishing Catalog Updates

Upload the plugin ZIP to a public, versioned GitHub release, then add its entry
at the top of `versions` in [`manifest.json`](manifest.json). Match `version` to
the DLL's four-part assembly version and set `targetAbi` to the Jellyfin ABI
used to build it. Set `sourceUrl` to the tagged release asset and compute
`checksum` from that exact ZIP with `openssl dgst -md5 <plugin-zip>`. Keep the
existing entries so Jellyfin can offer earlier compatible versions.

## Notes and Limitations

- The plugin serves MCF files but does not apply their cues to playback.
- Filesystem path details are logged server-side but not returned in API errors.
- On Linux x64 and arm64 (glibc 2.27 or later, or musl) and on macOS x64 and arm64, the plugin opens an
  export file without following a final symbolic link and without waiting on a named pipe, checks that
  the open file is a regular file, and reads that same open file. A link, directory, or named pipe at
  the export path returns 422, even when it is swapped in during a request. An entry the server cannot
  open returns 500. On Linux the check calls `fstat`, or `__fxstat` on glibc before 2.33, which does
  not export `fstat`.
- Every other platform checks the entry and then opens it by path: Windows on any architecture, Linux
  on Arm32, ppc64le, or s390x, FreeBSD, and any other system .NET runs on. Someone with write access
  inside the library folder can replace an export file with a symbolic link between the check and the
  open, and the plugin then serves the link's target, which can be any file the server can read, such
  as another user's personal EDL or MCF. On the Unix platforms in this list, a named pipe at an export path
  also holds the request open until a writer connects. Windows keeps this behavior by decision; none
  of these platforms is tested.
