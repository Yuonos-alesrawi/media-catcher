#!/usr/bin/env bash
# Builds dist/media-catcher-linux-<version>.tar.gz from this repository (no tests, no installer for Windows).
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VERSION="$(sed -n 's/^APP_VERSION = "\([^"]*\)".*/\1/p' "$ROOT/local_app/server.py" | head -n1)"
[ -n "$VERSION" ] || { echo "could not read APP_VERSION from local_app/server.py" >&2; exit 1; }
NAME="media-catcher-linux-$VERSION"
OUT="${DIST_DIR:-$ROOT/dist}"   # DIST_DIR: build somewhere else (the tests do)
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

mkdir -p "$STAGE/$NAME/local_app" "$STAGE/$NAME/linux" "$OUT"
cp "$ROOT"/local_app/*.py "$ROOT/local_app/requirements.txt" "$STAGE/$NAME/local_app/"
cp -r "$ROOT/extension" "$STAGE/$NAME/extension"
cp "$ROOT"/linux/install.sh "$ROOT"/linux/uninstall.sh "$ROOT"/linux/README.md "$STAGE/$NAME/linux/"
cp "$ROOT/README.md" "$ROOT/PRIVACY.md" "$STAGE/$NAME/"
chmod +x "$STAGE/$NAME/linux/"*.sh
find "$STAGE" -name '__pycache__' -prune -exec rm -rf {} +

# Same input -> same archive (fixed time, owner and order)
tar --sort=name --mtime='2020-01-01 00:00:00' --owner=0 --group=0 --numeric-owner \
    -C "$STAGE" -czf "$OUT/$NAME.tar.gz" "$NAME"
# A copy without the version in its name: GitHub's "releases/latest/download/<file>" link (used by the extension's
# welcome page) needs a name that never changes.
cp "$OUT/$NAME.tar.gz" "$OUT/media-catcher-linux.tar.gz"
( cd "$OUT" && sha256sum "$NAME.tar.gz" media-catcher-linux.tar.gz > "$NAME.sha256" )
echo "Created $OUT/$NAME.tar.gz (and media-catcher-linux.tar.gz)"
