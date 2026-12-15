#!/usr/bin/env bash
# Zip every regular file in a staged plugin folder into a byte-reproducible archive.
# Usage: zip-plugin.sh STAGE_DIR OUTPUT_ZIP
# Entries are sorted, carry no directory entries or extra fields, and get mode 0644 and the
# time SOURCE_DATE_EPOCH, or the HEAD commit time when it is unset.
set -euo pipefail

if [ "$#" -ne 2 ]; then
  echo "usage: $0 STAGE_DIR OUTPUT_ZIP" >&2
  exit 64
fi
STAGE_DIR="$1"
OUTPUT="$(cd "$(dirname "$2")" && pwd)/$(basename "$2")"
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

epoch="${SOURCE_DATE_EPOCH:-$(git -C "$ROOT_DIR" log -1 --format=%ct)}"
# touch -t is POSIX; GNU date takes -d @EPOCH and BSD date takes -r EPOCH.
stamp="$(date -u -d "@$epoch" +%Y%m%d%H%M.%S 2>/dev/null || date -u -r "$epoch" +%Y%m%d%H%M.%S)"

cd "$STAGE_DIR"
export LC_ALL=C
files=()
for name in *; do
  if [ -f "$name" ] && [ ! -L "$name" ]; then
    files+=("$name")
  fi
done
if [ "${#files[@]}" -eq 0 ]; then
  echo "no files to zip in $STAGE_DIR" >&2
  exit 1
fi

chmod 0644 "${files[@]}"
TZ=UTC touch -t "$stamp" "${files[@]}"
rm -f "$OUTPUT"
TZ=UTC zip -q -X -D "$OUTPUT" "${files[@]}"
