#!/usr/bin/env bash
set -euo pipefail

SOURCE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/astrbot_plugin_moyin" && pwd)"
DEST_DIR="${1:-${ASTRBOT_DATA_DIR:-../../AstrBot/data}/plugins/astrbot_plugin_moyin}"

mkdir -p "$DEST_DIR"
cp -R "$SOURCE_DIR"/. "$DEST_DIR"/
printf 'Installed astrbot_plugin_moyin to %s\n' "$DEST_DIR"
