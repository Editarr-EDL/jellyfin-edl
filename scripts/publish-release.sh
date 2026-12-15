#!/usr/bin/env bash
# Create or complete the GitHub release for VERSION from the verified files in DIST_DIR.
# Usage: publish-release.sh VERSION DIST_DIR
#
# Safe beside other release runs for the same version:
# - A draft is another run's release in progress; wait until it is published.
# - With no release, create it for this commit (an existing tag must already name this commit).
#   If creation fails because another run created it first, continue with that release.
# - A complete release needs nothing, whichever commit its tag names.
# - An incomplete release is completed by release.py reconcile only when its tag names this
#   commit; published assets are never replaced.
# Environment: GITHUB_SHA (the built commit), RELEASE_REMOTE (origin), RELEASE_WAIT_ATTEMPTS (12),
# RELEASE_WAIT_SECONDS (10). Writes zipSource=verified|published to $GITHUB_OUTPUT when set.
set -euo pipefail

if [ "$#" -ne 2 ]; then
  echo "usage: $0 VERSION DIST_DIR" >&2
  exit 64
fi
ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$1"
DIST="$(cd "$2" && pwd)"
TAG="v$VERSION"
ZIP="Jellyfin.Plugin.Edl-$VERSION.zip"
REMOTE="${RELEASE_REMOTE:-origin}"
WAIT_ATTEMPTS="${RELEASE_WAIT_ATTEMPTS:-12}"
WAIT_SECONDS="${RELEASE_WAIT_SECONDS:-10}"
WORK="$ROOT_DIR/artifacts/publish-release"
rm -rf "$WORK"
mkdir -p "$WORK/existing" "$WORK/upload"

finish() {
  echo "zipSource=$1" >> "${GITHUB_OUTPUT:-/dev/null}"
  echo "$2"
  exit 0
}

fail() {
  echo "::error::$1" >&2
  exit 1
}

# Print none, draft, or published.
release_state() {
  local json
  if ! json="$(gh release view "$TAG" --json isDraft 2> "$WORK/view.err")"; then
    if grep -qi "release not found" "$WORK/view.err"; then
      echo none
      return
    fi
    cat "$WORK/view.err" >&2
    return 1
  fi
  if [ "$(jq -r .isDraft <<< "$json")" = true ]; then echo draft; else echo published; fi
}

# Print the release state once it is no longer a draft.
settled_state() {
  local attempt state
  for attempt in $(seq 1 "$WAIT_ATTEMPTS"); do
    state="$(release_state)" || return 1
    if [ "$state" != draft ]; then
      echo "$state"
      return
    fi
    echo "Release $TAG is a draft, probably another run uploading it; waiting ($attempt/$WAIT_ATTEMPTS)." >&2
    sleep "$WAIT_SECONDS"
  done
  fail "Release $TAG stayed a draft. If no run is publishing it, delete the draft and run the workflow again."
}

# Print the commit the remote tag names, or nothing when the tag does not exist.
tag_commit() {
  git -C "$ROOT_DIR" ls-remote "$REMOTE" "refs/tags/$TAG" "refs/tags/$TAG^{}" | awk 'END { print $1 }'
}

state="$(settled_state)" || exit 1
if [ "$state" = none ]; then
  commit="$(tag_commit)" || exit 1
  tag_args=(--target "$GITHUB_SHA")
  if [ -n "$commit" ]; then
    [ "$commit" = "$GITHUB_SHA" ] || fail "Tag $TAG names $commit, not $GITHUB_SHA, and has no release; the verified files do not belong to it. Create the release by hand or bump <Version>."
    tag_args=(--verify-tag)
  fi
  if gh release create "$TAG" "$DIST/$ZIP" "$DIST/SHA256SUMS.txt" "${tag_args[@]}" \
      --title "Jellyfin EDL Plugin $TAG" --notes-file "$DIST/release-notes.md"; then
    finish verified "Created release $TAG for $GITHUB_SHA with the verified files."
  fi
  echo "Creating release $TAG failed; checking whether another run created it." >&2
  state="$(settled_state)" || exit 1
  [ "$state" = published ] || fail "Could not create release $TAG."
fi

commit="$(tag_commit)" || exit 1
gh release view "$TAG" --json assets --jq '.assets[].name' > "$WORK/assets.txt"
complete=true
for asset in "$ZIP" SHA256SUMS.txt; do
  if grep -qxF "$asset" "$WORK/assets.txt"; then
    gh release download "$TAG" --pattern "$asset" --dir "$WORK/existing"
  else
    complete=false
  fi
done
if [ "$complete" = false ] && [ "$commit" != "$GITHUB_SHA" ]; then
  fail "Release $TAG is incomplete and its tag names $commit, not $GITHUB_SHA; the verified files do not belong to it. Complete the release by hand or bump <Version>."
fi
result="$(python3 "$ROOT_DIR/scripts/release.py" reconcile "$VERSION" "$DIST" "$WORK/existing" "$WORK/upload")"
source="$(jq -r .zipSource <<< "$result")"
if [ "$complete" = true ]; then
  if cmp -s "$WORK/existing/$ZIP" "$DIST/$ZIP"; then
    source=verified
  fi
  finish "$source" "Release $TAG is already complete (tag at $commit); nothing to publish."
fi
uploaded="$(ls "$WORK/upload")"
if [ -n "$uploaded" ]; then
  gh release upload "$TAG" "$WORK"/upload/*
fi
finish "$source" "Completed release $TAG; uploaded: $(echo "${uploaded:-nothing}" | tr '\n' ' ')"
