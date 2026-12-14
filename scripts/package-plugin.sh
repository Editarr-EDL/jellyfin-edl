#!/usr/bin/env bash
# Build the plugin in Release and package it as a byte-reproducible ZIP.
# The same commit and .NET SDK give the same ZIP: the build maps source paths
# (ContinuousIntegrationBuild), and scripts/zip-plugin.sh fixes entry order,
# timestamps (SOURCE_DATE_EPOCH or the HEAD commit time), and modes.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PLUGIN_PROJECT="$ROOT_DIR/src/Jellyfin.Plugin.Edl/Jellyfin.Plugin.Edl.csproj"
BUILD_OUT="$ROOT_DIR/src/Jellyfin.Plugin.Edl/bin/Release/net10.0"
STAGE_DIR="$ROOT_DIR/artifacts/plugins/Jellyfin.Plugin.Edl"
PKG_DIR="$ROOT_DIR/artifacts/packages"
PKG_STAGE="$PKG_DIR/Jellyfin.Plugin.Edl"
PKG_FILE="$PKG_DIR/Jellyfin.Plugin.Edl.zip"
FILES=(Jellyfin.Plugin.Edl.dll Jellyfin.Plugin.Edl.deps.json Jellyfin.Plugin.Edl.pdb Jellyfin.Plugin.Edl.xml)

mkdir -p "$STAGE_DIR" "$PKG_DIR"

if command -v dotnet >/dev/null 2>&1; then
  dotnet build "$PLUGIN_PROJECT" -c Release -p:ContinuousIntegrationBuild=true
else
  docker run --rm -v "$ROOT_DIR:/workspace" -w /workspace \
    mcr.microsoft.com/dotnet/sdk:10.0 \
    dotnet build ./src/Jellyfin.Plugin.Edl/Jellyfin.Plugin.Edl.csproj -c Release -p:ContinuousIntegrationBuild=true
fi

# The Compose harness mounts STAGE_DIR as a live plugin folder, where Jellyfin may add files,
# so the package is assembled in its own folder from the build output alone.
rm -rf "$PKG_STAGE"
mkdir -p "$PKG_STAGE"
for name in "${FILES[@]}"; do
  rm -f "${STAGE_DIR:?}/$name"
  cp "$BUILD_OUT/$name" "$STAGE_DIR/"
  cp "$BUILD_OUT/$name" "$PKG_STAGE/"
done
rm -f "$STAGE_DIR"/LICENSE
cp "$ROOT_DIR"/LICENSE "$STAGE_DIR"/
cp "$ROOT_DIR"/LICENSE "$PKG_STAGE"/

"$ROOT_DIR/scripts/zip-plugin.sh" "$PKG_STAGE" "$PKG_FILE"

echo "Created package: $PKG_FILE"
