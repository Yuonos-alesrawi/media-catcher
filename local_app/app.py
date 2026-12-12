"""
Media Catcher - Browser extension and local helper app for downloading media
Copyright (C) 2026 Yuonos-alesrawi

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program. If not, see <https://www.gnu.org/licenses/>.
"""

"""Media Catcher: local server + tray icon + automatic yt-dlp updates.

    pythonw app.py            normal run on Windows (no window, icon in the system tray)
    python3 app.py            normal run on Linux (installed by linux/install.sh as "media-catcher")
    python  app.py --no-tray  server only, in the console (for testing and development)
    python  app.py --show-config / --set KEY=VALUE   read or change the settings without the tray menu
"""
import argparse
import ctypes
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import traceback
import webbrowser
from pathlib import Path
from typing import Optional

APP_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(APP_DIR))

IS_WIN = os.name == "nt"
IS_LINUX = sys.platform.startswith("linux")
HOST, PORT = "127.0.0.1", 8765
MUTEX_NAME = "MediaCatcherMutex"  # must match AppMutex in setup.iss


def default_data_dir() -> Path:
    """Where settings, state and the log live. Same rule as in server.py (keep them in step)."""
    if os.environ.get("LOCALAPPDATA"):  # Windows
        return Path(os.environ["LOCALAPPDATA"]) / "MediaCatcher"
    if IS_LINUX:  # XDG: ~/.local/share/MediaCatcher
        return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "MediaCatcher"
    return Path.home() / ".media-catcher" / "MediaCatcher"


DATA_DIR = default_data_dir()
LOG_FILE = DATA_DIR / "app.log"
STATE_FILE = DATA_DIR / "state.json"

UPDATE_EVERY = 24 * 3600  # update yt-dlp once a day
RETRY_AFTER = 6 * 3600    # if the update fails (no internet) retry after 6 hours
IDLE_POLL = 5             # seconds between checks that downloads have finished, before updating
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
# Page of the extension in the browser store. Once it is published, put the link here:
# "Advanced > Install the browser extension" then opens it. Empty = open the local extension folder.
EXTENSION_URL = ""
QUALITY_LABELS = [("best", "Best quality"), ("1080", "Up to 1080p"), ("720", "Up to 720p"),
                  ("480", "Up to 480p"), ("360", "Up to 360p"), ("audio", "Audio only (MP3)")]


# ---------------------------------------------------------------- Logging
def setup_logging() -> None:
    """pythonw runs without a console (stdout and stderr are None), which breaks uvicorn and print, so we redirect them to a file."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    # pythonw (Windows) has no console at all; on Linux a launcher or autostart entry has no terminal either
    headless = sys.stdout is None or sys.stderr is None or (not IS_WIN and not sys.stdout.isatty())
    if headless:
        try:
            if LOG_FILE.exists() and LOG_FILE.stat().st_size > 2_000_000:
                LOG_FILE.unlink()
        except OSError:
            pass
        sys.stdout = sys.stderr = open(LOG_FILE, "a", buffering=1, encoding="utf-8")
    print(f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} start ---")


# ---------------------------------------------------------------- Saved state
def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}


def save_state(**kw) -> None:
    st = load_state()
    st.update(kw)
    try:
        STATE_FILE.write_text(json.dumps(st), encoding="utf-8")
    except OSError:
        pass


def update_due(state: dict, now: float = None) -> bool:
    now = now if now is not None else time.time()
    return now - state.get("last_ok", 0) > UPDATE_EVERY and now - state.get("last_try", 0) > RETRY_AFTER


# ---------------------------------------------------------------- Single instance
_mutex = None
_lock_file = None


def acquire_single_instance() -> bool:
    """Windows: a named mutex. Linux/macOS: an exclusive lock on a file (released by the system if we crash)."""
    global _mutex, _lock_file
    if IS_WIN:
        k = ctypes.windll.kernel32
        k.CreateMutexW.restype = ctypes.c_void_p
        _mutex = k.CreateMutexW(None, False, MUTEX_NAME)
        return k.GetLastError() != 183  # ERROR_ALREADY_EXISTS
    import fcntl
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        f = open(DATA_DIR / "app.lock", "w")
    except OSError:
        return True  # cannot even create the lock file: do not block the app (the port check still protects)
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return False
    _lock_file = f
    return True


def release_single_instance() -> None:
    global _mutex, _lock_file
    if IS_WIN and _mutex:
        k = ctypes.windll.kernel32
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        k.CloseHandle(_mutex)
        _mutex = None
    if _lock_file is not None:
        try:
            _lock_file.close()  # closing the file drops the lock
        except OSError:
            pass
        _lock_file = None


def port_busy() -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.settimeout(0.5)
        return s.connect_ex((HOST, PORT)) == 0


def wait_port_free(timeout: float = 15.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if not port_busy():
            return True
        time.sleep(0.3)
    return not port_busy()


# ---------------------------------------------------------------- System helpers
def dialog_tool() -> Optional[str]:
    """Linux: the first available dialog program (zenity for GNOME/GTK, kdialog for KDE)."""
    for tool in ("zenity", "kdialog"):
        if shutil.which(tool):
            return tool
    return None


def message_box(text: str, title: str = "Media Catcher") -> None:
    if IS_WIN:
        ctypes.windll.user32.MessageBoxW(None, text, title, 0x10)  # error icon
        return
    print(f"{title}: {text}")
    tool = dialog_tool() if IS_LINUX else None
    cmd = {"zenity": ["zenity", "--error", "--no-markup", "--title", title, "--text", text],
           "kdialog": ["kdialog", "--title", title, "--error", text]}.get(tool)
    if cmd:
        try:
            subprocess.run(cmd, timeout=600)
        except (OSError, subprocess.SubprocessError):
            pass


def confirm(text: str, title: str = "Media Catcher") -> bool:
    if IS_WIN:
        return ctypes.windll.user32.MessageBoxW(None, text, title, 0x24) == 6  # Yes/No buttons, 6 = Yes
    tool = dialog_tool() if IS_LINUX else None
    cmd = {"zenity": ["zenity", "--question", "--no-markup", "--title", title, "--text", text],
           "kdialog": ["kdialog", "--title", title, "--yesno", text]}.get(tool)
    if not cmd:
        return True  # nothing to ask with: behave as before
    try:
        return subprocess.run(cmd, timeout=600).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return True


def open_path(p) -> None:
    p = str(p)
    try:
        if IS_WIN:
            os.startfile(p)  # noqa: S606
        elif sys.platform == "darwin":
            subprocess.Popen(["open", p])
        else:
            subprocess.Popen(["xdg-open", p])
    except Exception as e:  # noqa: BLE001
        print("open_path failed:", e)


def launch_command() -> str:
    exe = Path(sys.executable)
    pyw = exe.with_name("pythonw.exe")
    return f'"{pyw if pyw.exists() else exe}" "{APP_DIR / "app.py"}"'


# --- Linux autostart: an XDG autostart entry (~/.config/autostart/media-catcher.desktop)
def desktop_exec(args) -> str:
    """Quotes a command line for the Exec= line of a .desktop file (Desktop Entry specification)."""
    out = []
    for a in args:
        a = a.replace("%", "%%")
        if a == "" or re.search(r"[\s\"'\\><~|&;$*?#()`]", a):
            a = '"' + re.sub(r'(["`$])', r"\\\1", a.replace("\\", "\\\\\\\\")) + '"'
        out.append(a)
    return " ".join(out)


def autostart_file() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart" / "media-catcher.desktop"


def linux_launch_args() -> list:
    args = [sys.executable, str(APP_DIR / "app.py")]
    if "--auto-update" in sys.argv:  # the installed build keeps its automatic updates after a login start
        args.append("--auto-update")
    return args


def desktop_entry(exec_line: str) -> str:
    return ("[Desktop Entry]\nType=Application\nName=Media Catcher\n"
            "Comment=Local helper app for the Media Catcher browser extension\n"
            f"Exec={exec_line}\nIcon=media-catcher\nTerminal=false\nCategories=Network;AudioVideo;\n"
            "X-GNOME-Autostart-enabled=true\n")


def autostart_enabled() -> bool:
    if IS_LINUX:
        return autostart_file().exists()
    if not IS_WIN:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
            winreg.QueryValueEx(k, "MediaCatcher")
        return True
    except OSError:
        return False


def set_autostart(on: bool) -> None:
    if IS_LINUX:
        f = autostart_file()
        if on:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(desktop_entry(desktop_exec(linux_launch_args())), encoding="utf-8")
        else:
            f.unlink(missing_ok=True)
        return
    import winreg
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
        if on:
            winreg.SetValueEx(k, "MediaCatcher", 0, winreg.REG_SZ, launch_command())
        else:
            try:
                winreg.DeleteValue(k, "MediaCatcher")
            except FileNotFoundError:
                pass


def folder_picker_available() -> bool:
    return IS_WIN or (IS_LINUX and dialog_tool() is not None)


def choose_folder(initial: str) -> Optional[str]:
    """Shows a folder picker: PowerShell on Windows (no extra packages), zenity or kdialog on Linux.
    Returns the chosen folder, or None if the user cancelled or no picker exists."""
    title = "Choose where Media Catcher saves downloads"
    if IS_LINUX:
        tool = dialog_tool()
        cmd = {"zenity": ["zenity", "--file-selection", "--directory", f"--title={title}",
                          "--filename=" + initial.rstrip("/") + "/"],
               "kdialog": ["kdialog", "--title", title, "--getexistingdirectory", initial]}.get(tool)
        if not cmd:
            return None
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        except (OSError, subprocess.SubprocessError) as e:
            print("folder picker failed:", e)
            return None
        return (r.stdout or "").strip() or None if r.returncode == 0 else None
    if not IS_WIN:
        return None
    script = ("[Console]::OutputEncoding = [System.Text.Encoding]::UTF8;"
              "Add-Type -AssemblyName System.Windows.Forms;"
              "$owner = New-Object System.Windows.Forms.Form; $owner.TopMost = $true;"
              "$d = New-Object System.Windows.Forms.FolderBrowserDialog;"
              "$d.Description = 'Choose where Media Catcher saves downloads';"
              "$d.SelectedPath = $env:MC_INITIAL;"
              "if ($d.ShowDialog($owner) -eq [System.Windows.Forms.DialogResult]::OK) { [Console]::Out.Write($d.SelectedPath) }")
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-STA", "-Command", script], capture_output=True, text=True,
                           encoding="utf-8", timeout=600, env=dict(os.environ, MC_INITIAL=initial),
                           creationflags=subprocess.CREATE_NO_WINDOW)
    except Exception as e:  # noqa: BLE001
        print("folder picker failed:", e)
        return None
    return (r.stdout or "").strip() or None


def make_icon_image():
    """Tray icon: a blue square with a white download arrow (drawn in code, no image files)."""
    from PIL import Image, ImageDraw
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((2, 2, 62, 62), radius=14, fill=(37, 99, 235, 255))
    d.polygon([(32, 46), (17, 30), (27, 30), (27, 13), (37, 13), (37, 30), (47, 30)], fill="white")
    d.rectangle((16, 50, 48, 54), fill="white")
    return img


# ---------------------------------------------------------------- yt-dlp updates
def pip_python() -> str:
    exe = Path(sys.executable)
    py = exe.with_name("python.exe")  # we need python.exe (not pythonw) so pip's output can be captured
    return str(py if py.exists() else exe)


def update_ytdlp() -> tuple:
    """Updates yt-dlp (and its components) with pip. Returns (succeeded, version_changed)."""
    cmd = [pip_python(), "-m", "pip", "install", "-U", "--disable-pip-version-check",
           "--no-warn-script-location", "--no-cache-dir", "--timeout", "10", "--retries", "1",
           "yt-dlp[default]"]
    flags = subprocess.CREATE_NO_WINDOW if IS_WIN else 0
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=120, creationflags=flags)
    except Exception as e:  # noqa: BLE001
        print("update failed:", e)
        return False, False
    out = (r.stdout or "") + (r.stderr or "")
    print("pip output (tail):", out[-400:])
    ok = r.returncode == 0
    return ok, ok and "Successfully installed" in out


# ---------------------------------------------------------------- Server
class ServerThread:
    def __init__(self):
        import uvicorn
        import server  # imported here so PATH and yt-dlp are ready after any update
        self.mod = server
        cfg = uvicorn.Config(server.app, host=HOST, port=PORT, log_level="warning")
        self.uv = uvicorn.Server(cfg)
        self.thread = threading.Thread(target=self.uv.run, name="uvicorn", daemon=True)

    def start(self, timeout: float = 20.0) -> None:
        self.thread.start()
        end = time.time() + timeout
        while time.time() < end:
            if self.uv.started:
                return
            if not self.thread.is_alive():
                raise RuntimeError("The local server failed to start (see app.log)")
            time.sleep(0.1)
        raise RuntimeError("Timed out waiting for the local server to start")

    def alive(self) -> bool:
        return self.thread.is_alive()

    def stop(self, timeout: float = 8.0) -> None:
        self.uv.should_exit = True
        self.thread.join(timeout)


def restart_app(srv: "ServerThread") -> None:
    print("restarting...")
    srv.stop()
    release_single_instance()
    flags = (0x00000008 | 0x00000200) if IS_WIN else 0  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen([sys.executable, str(APP_DIR / "app.py"), *sys.argv[1:]],
                     close_fds=True, creationflags=flags, cwd=str(APP_DIR), start_new_session=not IS_WIN)
    os._exit(0)


# ---------------------------------------------------------------- Tray icon and menu
class Controller:
    def __init__(self, srv: ServerThread, auto_update: bool):
        self.srv = srv
        self.auto_update = auto_update
        self.icon = None
        self._update_lock = threading.Lock()
        srv.mod.job_listeners.append(self._on_job)  # tray notification when a download ends

    # -- info
    @property
    def version(self) -> str:
        return self.srv.mod.APP_VERSION

    def status_text(self) -> str:
        n = self.srv.mod.active_jobs()
        return f"Active downloads: {n}" if n else "Ready"

    def notify(self, msg: str) -> None:
        if not msg:
            return
        if IS_LINUX and shutil.which("notify-send"):  # works on every desktop, unlike the tray backends' own popups
            try:
                subprocess.run(["notify-send", "--app-name=Media Catcher", "--icon=media-catcher", "Media Catcher", msg[:250]],
                               timeout=5)
                return
            except (OSError, subprocess.SubprocessError):
                pass
        if self.icon is None:
            return
        try:
            self.icon.notify(msg[:250], "Media Catcher")
        except Exception as e:  # noqa: BLE001
            print("notify failed:", e)

    # -- menu commands (pystray expects the (icon, item) signature)
    def open_downloads(self, icon=None, item=None):
        open_path(self.srv.mod.DOWNLOAD_DIR)

    def open_extension(self, icon=None, item=None):
        if EXTENSION_URL:
            webbrowser.open(EXTENSION_URL)
        else:
            open_path(APP_DIR / "extension")

    def open_log(self, icon=None, item=None):
        if LOG_FILE.exists():
            open_path(LOG_FILE)

    def toggle_autostart(self, icon=None, item=None):
        try:
            set_autostart(not autostart_enabled())
        except Exception as e:  # noqa: BLE001
            print("autostart failed:", e)

    # -- settings
    def change_folder(self, icon=None, item=None):
        threading.Thread(target=self._change_folder, daemon=True).start()  # the dialog must not block the tray

    def _change_folder(self) -> None:
        mod = self.srv.mod
        if not folder_picker_available():
            self.notify("No folder picker found. Install zenity or kdialog, or run: media-catcher --set download_dir=/your/folder")
            return
        picked = choose_folder(str(mod.DOWNLOAD_DIR))
        if not picked:
            return
        try:
            mod.set_settings(download_dir=picked)
        except ValueError as e:
            self.notify(str(e))
            return
        self.notify(f"Downloads will now be saved to {picked}")

    def quality_action(self, value: str):
        def action(icon, item):
            self.srv.mod.set_settings(default_quality=value)
        return action

    def quality_checked(self, value: str):
        return lambda item: self.srv.mod.get_settings()["default_quality"] == value

    def toggle_notify(self, icon=None, item=None):
        self.srv.mod.set_settings(notify=not self.srv.mod.get_settings()["notify"])

    def _on_job(self, job_id: str, job: dict) -> None:
        if not self.srv.mod.get_settings().get("notify", True):
            return
        if job.get("status") == "done":
            self.notify(f"Download finished: {job.get('file') or 'file'}")
        elif job.get("status") == "error":
            self.notify(f"Download failed: {job.get('error') or 'unknown error'}")

    def manual_update(self, icon=None, item=None):
        threading.Thread(target=self.run_update, args=(True,), daemon=True).start()

    def quit(self, icon=None, item=None):
        if self.srv.mod.active_jobs() and not confirm("Downloads are in progress. Quit and cancel them?"):
            return
        if self.icon is not None:
            self.icon.stop()

    # -- updates
    def run_update(self, manual: bool) -> None:
        if not self._update_lock.acquire(blocking=False):
            return
        mod = self.srv.mod
        try:
            if mod.active_jobs():
                self.notify("The yt-dlp update will start when the current downloads finish.")
                while mod.active_jobs():
                    time.sleep(IDLE_POLL)
            elif manual:
                self.notify("Checking for a yt-dlp update...")
            mod.accepting.clear()  # no new jobs while files are being replaced
            ok, changed = update_ytdlp()
            now = time.time()
            save_state(last_try=now, **({"last_ok": now} if ok else {}))
            if ok and changed:
                self.notify("yt-dlp was updated. Restarting the app...")
                time.sleep(2)
                restart_app(self.srv)  # never returns
            mod.accepting.set()
            if manual:
                self.notify("yt-dlp is already up to date." if ok else "The update failed. Check your internet connection.")
        finally:
            self._update_lock.release()

    def auto_update_loop(self) -> None:
        time.sleep(60)
        while True:
            if update_due(load_state()):
                self.run_update(False)
            time.sleep(3600)

    # -- running
    def run_tray(self) -> None:
        import pystray
        Item = pystray.MenuItem
        Menu = pystray.Menu
        quality_items = [Item(label, self.quality_action(value), checked=self.quality_checked(value), radio=True)
                         for value, label in QUALITY_LABELS]
        menu = Menu(
            Item(lambda i: f"Media Catcher v{self.version}", None, enabled=False),
            Item(lambda i: self.status_text(), None, enabled=False),
            Menu.SEPARATOR,
            Item("Open downloads folder", self.open_downloads, default=True),
            Item("Start with Windows" if IS_WIN else "Start when I log in", self.toggle_autostart,
                 checked=lambda i: autostart_enabled(), visible=IS_WIN or IS_LINUX),
            Item("Update yt-dlp now", self.manual_update),
            Menu.SEPARATOR,
            Item("Settings", Menu(
                Item("Change download folder...", self.change_folder),
                Menu.SEPARATOR,
                Item("Default quality", None, enabled=False),
                *quality_items,
                Menu.SEPARATOR,
                Item("Notify when a download finishes", self.toggle_notify,
                     checked=lambda i: self.srv.mod.get_settings()["notify"]),
            )),
            Item("Advanced", Menu(
                Item("Install the browser extension", self.open_extension),
                Item("View log", self.open_log),
            )),
            Menu.SEPARATOR,
            Item("Quit", self.quit),
        )
        self.icon = pystray.Icon("MediaCatcher", make_icon_image(), "Media Catcher", menu)

        def setup(icon):
            icon.visible = True
            if not load_state().get("welcomed"):  # only once: tells the user where the icon is
                time.sleep(1.5)
                self.notify("Media Catcher is running in the background. " + (
                    "Its icon is in the system tray (on GNOME you need the AppIndicator extension; "
                    "settings also work from a terminal: media-catcher --show-config)." if IS_LINUX else
                    "Its icon is next to the clock (it may be hidden under the ^ arrow)."))
                save_state(welcomed=True)
            if self.auto_update:
                threading.Thread(target=self.auto_update_loop, daemon=True).start()

        self.icon.run(setup)  # returns when the user clicks "Quit"


# ---------------------------------------------------------------- Settings from the command line
# For desktops without a tray (GNOME without the AppIndicator extension) and for scripts.
CONFIG_KEYS = {"download_dir": str, "default_quality": str, "notify": bool}
_TRUE, _FALSE = {"1", "true", "yes", "on"}, {"0", "false", "no", "off"}


def parse_config_pairs(pairs) -> dict:
    """['notify=off', 'default_quality=720'] -> {'notify': False, 'default_quality': '720'}. Raises ValueError."""
    changes = {}
    for pair in pairs:
        key, sep, value = pair.partition("=")
        key = key.strip()
        if not sep or key not in CONFIG_KEYS:
            raise ValueError(f"Unknown setting in {pair!r}. Use KEY=VALUE with KEY one of: {', '.join(CONFIG_KEYS)}")
        if CONFIG_KEYS[key] is bool:
            v = value.strip().lower()
            if v not in _TRUE | _FALSE:
                raise ValueError(f"{key} needs on or off, not {value!r}")
            changes[key] = v in _TRUE
        else:
            changes[key] = value.strip()
    return changes


def config_cli(pairs, mod=None) -> int:
    """Shows or changes the saved settings (the same ones as the tray menu) and exits."""
    try:
        changes = parse_config_pairs(pairs)
        if mod is None:
            import server as mod  # noqa: PLC0415
        if changes:
            mod.set_settings(**changes)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    for k in CONFIG_KEYS:
        print(f"{k} = {mod.get_settings().get(k)}")
    if changes and port_busy():
        print("Media Catcher is running: quit it and start it again for the change to apply.")
    return 0


# ---------------------------------------------------------------- Entry point
def main(argv=None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-tray", action="store_true", help="server only (no tray icon)")
    ap.add_argument("--no-update", action="store_true", help="disable automatic updates")
    ap.add_argument("--auto-update", action="store_true",
                    help="keep yt-dlp up to date (always on in the Windows installer; the Linux launcher passes it)")
    ap.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                    help="change a setting and exit, e.g. --set notify=off --set default_quality=720")
    ap.add_argument("--show-config", action="store_true", help="print the settings and exit")
    args = ap.parse_args(argv)

    if args.set or args.show_config:
        return config_cli(args.set)

    setup_logging()
    if not acquire_single_instance():
        print("Media Catcher is already running.")
        return 0
    if port_busy() and not wait_port_free(15):
        message_box(f"Port {PORT} is used by another program, so Media Catcher cannot start.")
        return 1

    # Automatic updates only in an installed build (Windows: it has a python folder; Linux: started with --auto-update),
    # not in a dev environment.
    # Never waited for at startup: it runs in the background and, without internet, fails silently and is retried later.
    auto_update = ((APP_DIR / "python").is_dir() or args.auto_update) and not args.no_update

    print("starting server...")
    try:
        srv = ServerThread()
        srv.start()
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        message_box(f"Could not start the local server:\n{e}\n\nDetails: {LOG_FILE}")
        return 1
    print(f"server ready on http://{HOST}:{PORT}")

    use_tray = not args.no_tray
    if use_tray:
        try:
            import pystray  # noqa: F401
        except Exception as e:  # noqa: BLE001
            print("tray unavailable:", e)
            use_tray = False

    quit_from_tray = False
    if use_tray:
        print("starting tray icon...")
        try:
            Controller(srv, auto_update).run_tray()
            quit_from_tray = True  # returned normally = the user clicked "Quit"
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            message_box(f"Could not show the tray icon, but Media Catcher keeps running in the background.\nDetails: {LOG_FILE}")

    if not quit_from_tray:
        try:
            while srv.alive():
                time.sleep(1)
        except KeyboardInterrupt:
            pass
    srv.stop()
    release_single_instance()
    return 0


def run() -> int:
    """Catches any unexpected error so the app never dies silently (pythonw shows nothing when it crashes)."""
    try:
        return main()
    except SystemExit:
        raise
    except BaseException:  # noqa: BLE001
        tb = traceback.format_exc()
        try:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            with open(LOG_FILE, "a", encoding="utf-8") as f:
                f.write("FATAL:\n" + tb + "\n")
        except OSError:
            pass
        message_box("An unexpected error occurred:\n\n" + tb[-700:] + f"\n\nDetails: {LOG_FILE}")
        return 1


if __name__ == "__main__":
    sys.exit(run())
