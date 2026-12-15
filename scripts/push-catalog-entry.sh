#!/usr/bin/env bash
# Add a catalog entry to manifest.json on the remote branch, retrying against concurrent pushes.
# Usage: push-catalog-entry.sh ENTRY_JSON
#
# Run from a clone whose manifest.json may be discarded. Each attempt fetches the branch, resets
# the clone to it, applies the entry with a copy of this checkout's release.py (version order,
# no change if listed identically, an error if listed otherwise), commits, and pushes. A rejected
# push starts another attempt, so concurrent release runs never rebase generated JSON.
# Environment: CATALOG_REMOTE (origin), CATALOG_BRANCH (main), CATALOG_ATTEMPTS (5),
# CATALOG_BACKOFF seconds, multiplied by the attempt number (5).
set -uo pipefail

if [ "$#" -ne 1 ]; then
  echo "usage: $0 ENTRY_JSON" >&2
  exit 64
fi
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REMOTE="${CATALOG_REMOTE:-origin}"
BRANCH="${CATALOG_BRANCH:-main}"
ATTEMPTS="${CATALOG_ATTEMPTS:-5}"
BACKOFF="${CATALOG_BACKOFF:-5}"
TOOLS="$ROOT_DIR/artifacts/catalog-tools"

set -e
ENTRY="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
VERSION="$(python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))["version"])' "$ENTRY")"
# artifacts/ is ignored, so resetting the clone to the remote branch keeps this copy of the tooling.
rm -rf "$TOOLS"
mkdir -p "$TOOLS"
cp "$ROOT_DIR/scripts/release.py" "$ROOT_DIR/scripts/release_assets.py" "$TOOLS/"
set +e

for attempt in $(seq 1 "$ATTEMPTS"); do
  if [ "$attempt" -gt 1 ]; then
    sleep $((BACKOFF * (attempt - 1)))
  fi
  if ! git -C "$ROOT_DIR" fetch --quiet "$REMOTE" "$BRANCH"; then
    echo "Attempt $attempt: could not fetch $REMOTE/$BRANCH." >&2
    continue
  fi
  if ! git -C "$ROOT_DIR" checkout --quiet --force -B "catalog-$VERSION" FETCH_HEAD; then
    echo "Attempt $attempt: could not reset to $REMOTE/$BRANCH." >&2
    continue
  fi
  if ! python3 "$TOOLS/release.py" apply-entry "$ENTRY" "$ROOT_DIR/manifest.json"; then
    echo "The $BRANCH manifest.json cannot take the entry for $VERSION; not retrying." >&2
    exit 1
  fi
  if git -C "$ROOT_DIR" diff --quiet -- manifest.json; then
    echo "$REMOTE/$BRANCH already lists $VERSION."
    exit 0
  fi
  if ! git -C "$ROOT_DIR" commit --quiet -m "Offer plugin $VERSION in the Jellyfin catalog" -- manifest.json; then
    echo "Attempt $attempt: could not commit manifest.json." >&2
    exit 1
  fi
  if git -C "$ROOT_DIR" push --quiet "$REMOTE" "HEAD:refs/heads/$BRANCH"; then
    echo "Pushed the catalog entry for $VERSION to $REMOTE/$BRANCH ($(git -C "$ROOT_DIR" rev-parse HEAD))."
    exit 0
  fi
  echo "Attempt $attempt: push to $REMOTE/$BRANCH was rejected; retrying from the latest $BRANCH." >&2
done
echo "Could not add $VERSION to the catalog on $REMOTE/$BRANCH after $ATTEMPTS attempts." >&2
exit 1
