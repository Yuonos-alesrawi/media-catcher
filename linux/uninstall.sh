#!/usr/bin/env bash
# Media Catcher - Linux uninstaller. Removes what install.sh created. Your downloads are never touched.
#
#   ./uninstall.sh                  remove the app, keep your settings
#   ./uninstall.sh --purge-settings also delete settings, state and the log
set -euo pipefail

DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
PREFIX="$DATA_HOME/media-catcher"
BIN_DIR="$HOME/.local/bin"
PURGE=0

while [ $# -gt 0 ]; do
  case "$1" in
    --prefix)          PREFIX="$2"; shift 2 ;;
    --bin-dir)         BIN_DIR="$2"; shift 2 ;;
    --purge-settings)  PURGE=1; shift ;;
    -h|--help)         sed -n '2,6p' "$0"; exit 0 ;;
    *)                 echo "unknown option: $1" >&2; exit 1 ;;
  esac
done

# Stop it first (only the copy that runs from this install)
pkill -f "$PREFIX/app/app.py" 2>/dev/null || true

rm -f "$BIN_DIR/media-catcher" \
      "$DATA_HOME/applications/media-catcher.desktop" \
      "$CONFIG_HOME/autostart/media-catcher.desktop" \
      "$DATA_HOME/icons/hicolor/256x256/apps/media-catcher.png"
rm -rf "$PREFIX"
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$DATA_HOME/applications" >/dev/null 2>&1 || true

if [ "$PURGE" = 1 ]; then
  rm -rf "$DATA_HOME/MediaCatcher"
  echo "Settings, state and log deleted."
else
  echo "Settings kept in $DATA_HOME/MediaCatcher (use --purge-settings to delete them)."
fi
echo "Media Catcher was removed. Remove the extension from your browser separately."
