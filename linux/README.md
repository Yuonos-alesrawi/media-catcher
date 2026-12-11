# Media Catcher for Linux

The same helper app as on Windows: a local server (FastAPI + yt-dlp) with a tray icon, started by the browser
extension's downloads. It installs **for your user only** (no root) from a tar.gz.

## Install
```
tar xzf media-catcher-linux.tar.gz
cd media-catcher-linux-*/
./linux/install.sh
```
Needs Python 3.10+ (with `venv`) and internet (pip downloads yt-dlp and the other packages; deno is downloaded
for YouTube). The script prints the few optional system packages still missing, with the command for your distro.

| Option | Meaning |
|---|---|
| `--no-autostart` | do not start when you log in |
| `--no-deno` | do not download deno |
| `--prefix DIR` / `--bin-dir DIR` | install somewhere else |
| `--skip-deps` | copy files only (packagers, tests) |

Where things go:

| | |
|---|---|
| `~/.local/share/media-catcher/app` | the app |
| `~/.local/share/media-catcher/venv` | its Python packages (yt-dlp updates itself here, once a day) |
| `~/.local/share/media-catcher/bin` | deno |
| `~/.local/bin/media-catcher` | the command that starts it |
| `~/.local/share/MediaCatcher` | settings, state, log (`settings.json`, `app.log`) |
| `~/Downloads/MediaCatcher` | downloads (change in Settings) |

Run `media-catcher`, or start **Media Catcher** from the application menu. Remove it with `./linux/uninstall.sh`
(`--purge-settings` also deletes the settings; downloads are never touched).

## The browser extension
`install.sh` creates two ready-to-load copies (the plain `extension/` folder lists both a service worker and
background scripts, so Chrome and Firefox each warn about the other's key):

- Chrome / Chromium / Edge / Brave: `chrome://extensions` -> Developer mode -> **Load unpacked** ->
  `~/.local/share/media-catcher/extension-chromium`
- Firefox: `about:debugging#/runtime/this-firefox` -> **Load Temporary Add-on** ->
  `~/.local/share/media-catcher/extension-firefox/manifest.json` (temporary until the add-on is published)

Browsers installed as Snap or Flatpak can reach the app at `127.0.0.1:8765` normally.

## Tray icon, notifications, dialogs
- **Tray**: KDE, XFCE, MATE, Cinnamon and others work. GNOME needs the *AppIndicator and KStatusNotifierItem
  Support* extension (Ubuntu ships it). For the AppIndicator backend install your distro's PyGObject and
  `libayatana-appindicator` (the installer prints the command). The environment is created with
  `--system-site-packages` so it can see them.
- **Notifications**: `notify-send` (package `libnotify`). **Folder dialog**: `zenity` or `kdialog`.
- **ffmpeg** (from your package manager) is needed to merge video and audio and for audio-only downloads.

## Settings without a tray
Everything in the tray's Settings menu also works from a terminal:
```
media-catcher --show-config
media-catcher --set download_dir=$HOME/Videos/MC --set default_quality=720
media-catcher --set notify=off
```
Keys: `download_dir`, `default_quality`, `notify`. If the app is
running, quit it and start it again for a change to apply.

## Troubleshooting
- Log: `~/.local/share/MediaCatcher/app.log` (also under **Advanced -> View log** in the tray menu).
- Run it in a terminal to see everything: `media-catcher --no-tray`.
- "Port 8765 is used by another program": another copy is running (`pkill -f media-catcher/app/app.py`).
- YouTube fails with HTTP 403: check `deno` is installed (`~/.local/share/media-catcher/bin/deno --version`).

## Building the tar.gz (maintainers)
```
./linux/make_tarball.sh        # creates dist/media-catcher-linux-<version>.tar.gz and media-catcher-linux.tar.gz
```
Upload `media-catcher-linux.tar.gz` to the GitHub release: the extension's welcome page links to
`releases/latest/download/media-catcher-linux.tar.gz`.
