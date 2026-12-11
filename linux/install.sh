#!/usr/bin/env bash
# Media Catcher - Linux installer. Installs for the current user only; no root needed.
#
#   ./linux/install.sh                 install (or update) and start-on-login
#   ./linux/install.sh --no-autostart  do not start on login
#   ./linux/install.sh --help
#
# Result (default locations):
#   ~/.local/share/media-catcher/app/      the app (python files + extension)
#   ~/.local/share/media-catcher/venv/     its own Python packages (yt-dlp, fastapi, ...)
#   ~/.local/share/media-catcher/bin/      deno (the JavaScript runtime yt-dlp needs for YouTube)
#   ~/.local/bin/media-catcher             the command that starts it
#   application menu entry + (optional) autostart entry + icon
set -euo pipefail

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
PREFIX="$DATA_HOME/media-catcher"
BIN_DIR="$HOME/.local/bin"
AUTOSTART=1
WANT_DENO=1
WANT_DEPS=1

say()  { printf '%s\n' "$*"; }
warn() { printf 'Warning: %s\n' "$*" >&2; }
die()  { printf 'Error: %s\n' "$*" >&2; exit 1; }

usage() {
  cat <<'USAGE'
Usage: install.sh [options]
  --prefix DIR      install here instead of ~/.local/share/media-catcher
  --bin-dir DIR     put the "media-catcher" command here instead of ~/.local/bin
  --no-autostart    do not start Media Catcher when you log in
  --no-deno         do not download deno (YouTube may not work without a JavaScript runtime)
  --skip-deps       copy files only: no virtual environment, no pip, no downloads (for packagers and tests)
  -h, --help        show this help
USAGE
}

while [ $# -gt 0 ]; do
  case "$1" in
    --prefix)       [ $# -ge 2 ] || die "--prefix needs a folder"; PREFIX="$2"; shift 2 ;;
    --bin-dir)      [ $# -ge 2 ] || die "--bin-dir needs a folder"; BIN_DIR="$2"; shift 2 ;;
    --no-autostart) AUTOSTART=0; shift ;;
    --no-deno)      WANT_DENO=0; shift ;;
    --skip-deps)    WANT_DEPS=0; WANT_DENO=0; shift ;;
    -h|--help)      usage; exit 0 ;;
    *)              usage >&2; die "unknown option: $1" ;;
  esac
done

[ -f "$SRC_DIR/local_app/app.py" ] || die "run this script from an unpacked Media Catcher folder (local_app/app.py not found next to linux/)."
[ "$(id -u)" -ne 0 ] || warn "running as root installs for root only. Run it as your normal user instead."

# ---------------------------------------------------------------- Python
PY3="$(command -v python3 || true)"
[ -n "$PY3" ] || die "python3 not found. Install Python 3.10 or newer."
"$PY3" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' \
  || die "Python 3.10 or newer is required (found: $("$PY3" -V 2>&1))."

# ---------------------------------------------------------------- Copy the app
say "Copying the app to $PREFIX ..."
mkdir -p "$PREFIX/app" "$BIN_DIR"
rm -rf "$PREFIX/app/extension"
cp "$SRC_DIR"/local_app/*.py "$SRC_DIR/local_app/requirements.txt" "$PREFIX/app/"
cp -r "$SRC_DIR/extension" "$PREFIX/app/extension"
for f in README.md PRIVACY.md; do [ -f "$SRC_DIR/$f" ] && cp "$SRC_DIR/$f" "$PREFIX/" || true; done

# The extension folder has one manifest for all browsers (it lists both a service worker and background scripts).
# Chrome/Edge and Firefox each complain about the other's key, so make a clean copy for each.
"$PY3" - "$PREFIX/app/extension" "$PREFIX" <<'PY'
import json, shutil, sys
from pathlib import Path
src, prefix = Path(sys.argv[1]), Path(sys.argv[2])
manifest = json.loads((src / "manifest.json").read_text(encoding="utf-8"))
for name, make in (("extension-chromium", lambda m: (m.update(background={"service_worker": "background.js"}), m.pop("browser_specific_settings", None))),
                   ("extension-firefox", lambda m: m.update(background={"scripts": ["background.js"]},
                                                          browser_specific_settings={"gecko": {"id": "media-catcher@local"}}))):
    dst = prefix / name
    shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst)
    m = json.loads(json.dumps(manifest))
    make(m)
    (dst / "manifest.json").write_text(json.dumps(m, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
PY

# ---------------------------------------------------------------- Virtual environment + packages
VENV_PY="$PREFIX/venv/bin/python"
if [ "$WANT_DEPS" = 1 ]; then
  if [ ! -x "$VENV_PY" ]; then
    say "Creating the Python environment ..."
    # --system-site-packages lets the tray icon use the system's PyGObject (AppIndicator); packages below still win
    "$PY3" -m venv --system-site-packages "$PREFIX/venv" \
      || die "could not create a virtual environment. On Debian/Ubuntu: sudo apt install python3-venv"
  fi
  say "Installing packages (yt-dlp, fastapi, pystray, ...) - this needs internet ..."
  "$VENV_PY" -m pip install -U --disable-pip-version-check -r "$PREFIX/app/requirements.txt" \
    || die "pip could not install the packages. Check your internet connection and run this script again."
else
  VENV_PY="$PY3"
fi

# ---------------------------------------------------------------- deno
if [ "$WANT_DENO" = 1 ] && ! command -v deno >/dev/null 2>&1 && [ ! -x "$PREFIX/bin/deno" ]; then
  case "$(uname -m)" in
    x86_64|amd64)  DENO_TARGET="x86_64-unknown-linux-gnu" ;;
    aarch64|arm64) DENO_TARGET="aarch64-unknown-linux-gnu" ;;
    *)             DENO_TARGET="" ;;
  esac
  if [ -z "$DENO_TARGET" ]; then
    warn "no deno build for $(uname -m). Install deno (or node) yourself; YouTube needs a JavaScript runtime."
  else
    say "Downloading deno (JavaScript runtime for YouTube) ..."
    "$VENV_PY" - "https://github.com/denoland/deno/releases/latest/download/deno-$DENO_TARGET.zip" "$PREFIX/bin" <<'PY' \
      || warn "could not download deno. YouTube may fail until you install deno (https://deno.com)."
import io, os, sys, urllib.request, zipfile
url, dest = sys.argv[1:3]
os.makedirs(dest, exist_ok=True)
data = urllib.request.urlopen(url, timeout=120).read()
with zipfile.ZipFile(io.BytesIO(data)) as z:
    z.extract("deno", dest)  # zipfile drops the executable bit
os.chmod(os.path.join(dest, "deno"), 0o755)
PY
  fi
fi

# ---------------------------------------------------------------- Launcher command
LAUNCHER="$BIN_DIR/media-catcher"
{
  printf '#!/bin/sh\n'
  printf '# Starts Media Catcher (written by install.sh)\n'
  printf 'PREFIX=%q\n' "$PREFIX"
  printf 'PY="$PREFIX/venv/bin/python"\n'
  printf '[ -x "$PY" ] || PY=python3\n'
  printf 'exec "$PY" "$PREFIX/app/app.py" --auto-update "$@"\n'
} > "$LAUNCHER"
chmod +x "$LAUNCHER"

# ---------------------------------------------------------------- Icon, menu entry, autostart
ICON="applications-multimedia"
ICON_FILE="$DATA_HOME/icons/hicolor/256x256/apps/media-catcher.png"
if [ "$WANT_DEPS" = 1 ]; then
  mkdir -p "$(dirname "$ICON_FILE")"
  if "$VENV_PY" - "$PREFIX/app" "$ICON_FILE" <<'PY' 2>/dev/null
import sys
sys.path.insert(0, sys.argv[1])
import app  # only defines functions; nothing starts
app.make_icon_image().resize((256, 256)).save(sys.argv[2])
PY
  then ICON="media-catcher"; else warn "could not create the icon (the generic one is used)."; fi
fi

desktop_entry() {
  cat <<DESKTOP
[Desktop Entry]
Type=Application
Name=Media Catcher
Comment=Local helper app for the Media Catcher browser extension
Exec="$LAUNCHER"
Icon=$ICON
Terminal=false
Categories=Network;AudioVideo;
DESKTOP
}
mkdir -p "$DATA_HOME/applications"
desktop_entry > "$DATA_HOME/applications/media-catcher.desktop"
if [ "$AUTOSTART" = 1 ]; then
  mkdir -p "$CONFIG_HOME/autostart"
  { desktop_entry; echo "X-GNOME-Autostart-enabled=true"; } > "$CONFIG_HOME/autostart/media-catcher.desktop"
else
  rm -f "$CONFIG_HOME/autostart/media-catcher.desktop"
fi
command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$DATA_HOME/applications" >/dev/null 2>&1 || true

# ---------------------------------------------------------------- What is still missing (optional pieces)
distro="$( . /etc/os-release 2>/dev/null && printf '%s %s' "${ID:-}" "${ID_LIKE:-}" )"
pkg_hint() {  # $1 = debian/ubuntu names, $2 = fedora, $3 = arch
  case " $distro " in
    *" debian "*|*" ubuntu "*) printf 'sudo apt install %s' "$1" ;;
    *" fedora "*|*" rhel "*)   printf 'sudo dnf install %s' "$2" ;;
    *" arch "*)                printf 'sudo pacman -S %s' "$3" ;;
    *" suse "*|*" opensuse"*)  printf 'use zypper to install: %s' "$2" ;;
    *)                         printf 'install with your package manager: %s' "$1" ;;
  esac
}
MISSING=0
if ! command -v ffmpeg >/dev/null 2>&1; then
  MISSING=1; say; say "ffmpeg is missing (needed to merge video and audio, and for audio-only downloads):"
  say "  $(pkg_hint ffmpeg ffmpeg-free ffmpeg)"
fi
if ! "$PY3" -c 'import gi' >/dev/null 2>&1; then
  MISSING=1; say; say "Optional, for the tray icon on GNOME/Ubuntu/Cinnamon (without it the icon may not show):"
  say "  $(pkg_hint 'python3-gi gir1.2-ayatanaappindicator3-0.1' 'python3-gobject libayatana-appindicator-gtk3' 'python-gobject libayatana-appindicator')"
  say "  GNOME also needs the 'AppIndicator and KStatusNotifierItem Support' extension. Settings work without a tray:"
  say "  media-catcher --show-config   /   media-catcher --set notify=off"
fi
if ! command -v notify-send >/dev/null 2>&1 || { ! command -v zenity >/dev/null 2>&1 && ! command -v kdialog >/dev/null 2>&1; }; then
  MISSING=1; say; say "Optional, for notifications and the 'Change download folder' dialog:"
  say "  $(pkg_hint 'libnotify-bin zenity' 'libnotify zenity' 'libnotify zenity')"
fi

# ---------------------------------------------------------------- Done
say
say "Media Catcher is installed."
case ":$PATH:" in *":$BIN_DIR:"*) ;; *) say "Note: $BIN_DIR is not in your PATH; use $LAUNCHER to start it." ;; esac
say
say "1. Start it:  media-catcher   (or find \"Media Catcher\" in your application menu)"
say "2. Install the extension:"
say "     Chrome / Chromium / Edge / Brave: open chrome://extensions, switch on Developer mode,"
say "       click \"Load unpacked\" and choose:  $PREFIX/extension-chromium"
say "     Firefox: open about:debugging#/runtime/this-firefox, click \"Load Temporary Add-on\" and choose:"
say "       $PREFIX/extension-firefox/manifest.json   (temporary: Firefox forgets it on restart until it is published)"
say "3. Open a page with a video, play it for a few seconds, click the extension icon and press Download."
[ "$AUTOSTART" = 1 ] && say "It will start automatically when you log in (turn this off in the tray menu, or run install.sh --no-autostart)."
[ "$MISSING" = 1 ] && say "(See the optional packages listed above.)"
exit 0
