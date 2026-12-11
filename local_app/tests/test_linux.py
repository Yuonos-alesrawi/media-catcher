"""Tests for the Linux version: data folders, single-instance lock, autostart, dialogs, notifications,
settings from the command line, and the install / uninstall / tarball scripts.

Run from the local_app folder:   python -m unittest discover -s tests -v
Nothing here touches your real home folder, settings or desktop: every test uses its own temporary folders.
"""
import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

APP_DIR = Path(__file__).resolve().parent.parent
REPO = APP_DIR.parent
sys.path.insert(0, str(APP_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import app  # noqa: E402  (only standard-library imports at the top: no fastapi needed)
from test_media_catcher import server  # noqa: E402  (imports server with stand-ins when fastapi / yt-dlp are missing)

LINUX_ONLY = unittest.skipUnless(sys.platform.startswith("linux"), "Linux only")
HAS_BASH = unittest.skipUnless(shutil.which("bash"), "bash not installed")


def tmp(prefix="mc-linux-") -> Path:
    return Path(tempfile.mkdtemp(prefix=prefix))


# ------------------------------------------------------------------ data folders
class DataDirTests(unittest.TestCase):
    def env(self, **kw):
        base = {k: v for k, v in os.environ.items() if k not in ("LOCALAPPDATA", "XDG_DATA_HOME", "XDG_CONFIG_HOME")}
        return mock.patch.dict(os.environ, {**base, **kw}, clear=True)

    def test_windows_variable_wins(self):
        with self.env(LOCALAPPDATA="/x/Local"):
            self.assertEqual(app.default_data_dir(), Path("/x/Local/MediaCatcher"))
            self.assertEqual(server.default_data_dir(), Path("/x/Local/MediaCatcher"))

    @LINUX_ONLY
    def test_linux_uses_xdg_data_home(self):
        with self.env(XDG_DATA_HOME="/x/share"):
            self.assertEqual(app.default_data_dir(), Path("/x/share/MediaCatcher"))
            self.assertEqual(server.default_data_dir(), Path("/x/share/MediaCatcher"))

    @LINUX_ONLY
    def test_linux_default_is_local_share(self):
        with self.env(HOME="/home/someone"):
            expected = Path("/home/someone/.local/share/MediaCatcher")
            self.assertEqual(app.default_data_dir(), expected)
            self.assertEqual(server.default_data_dir(), expected)  # app.py and server.py must agree


# ------------------------------------------------------------------ single instance
@LINUX_ONLY
class SingleInstanceTests(unittest.TestCase):
    CODE = ("import sys; sys.path.insert(0, {app!r}); import app; "
            "ok = app.acquire_single_instance(); {after}")

    def setUp(self):
        self.base = tmp()
        self.data = self.base / "MediaCatcher"
        self._p = mock.patch.object(app, "DATA_DIR", self.data)
        self._p.start()
        self.env = {**os.environ, "XDG_DATA_HOME": str(self.base)}
        self.env.pop("LOCALAPPDATA", None)

    def tearDown(self):
        app.release_single_instance()
        self._p.stop()

    def other_process(self, after="sys.exit(0 if ok else 3)"):
        code = self.CODE.format(app=str(APP_DIR), after=after)
        return subprocess.run([sys.executable, "-I", "-c", code], env=self.env, capture_output=True, text=True, timeout=30)

    def test_first_instance_gets_the_lock_second_is_refused(self):
        self.assertTrue(app.acquire_single_instance())
        self.assertEqual(self.other_process().returncode, 3)  # refused

    def test_lock_is_free_again_after_release(self):
        self.assertTrue(app.acquire_single_instance())
        app.release_single_instance()
        self.assertEqual(self.other_process().returncode, 0)

    def test_a_crashed_instance_does_not_block_the_next_one(self):
        holder = subprocess.Popen([sys.executable, "-I", "-c", self.CODE.format(
            app=str(APP_DIR), after="print('locked' if ok else 'no', flush=True); import time; time.sleep(60)")],
            env=self.env, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "locked")
            self.assertFalse(app.acquire_single_instance())  # held by the other process
            holder.kill()  # "crash": no cleanup code runs
            holder.wait(10)
            self.assertTrue(app.acquire_single_instance())
        finally:
            holder.kill()
            holder.stdout.close()

    def test_unwritable_data_folder_does_not_block_startup(self):
        with mock.patch.object(app, "DATA_DIR", Path("/proc/nope/MediaCatcher")):
            self.assertTrue(app.acquire_single_instance())


# ------------------------------------------------------------------ autostart (.desktop file)
class DesktopExecTests(unittest.TestCase):
    def test_plain_arguments_are_left_alone(self):
        self.assertEqual(app.desktop_exec(["/usr/bin/python3", "/opt/mc/app.py", "--auto-update"]),
                         "/usr/bin/python3 /opt/mc/app.py --auto-update")

    def test_spaces_get_quotes(self):
        self.assertEqual(app.desktop_exec(["/home/my user/app.py"]), '"/home/my user/app.py"')

    def test_special_characters_are_escaped(self):
        self.assertEqual(app.desktop_exec(['a"b']), '"a\\"b"')
        self.assertEqual(app.desktop_exec(["$HOME x"]), '"\\$HOME x"')
        self.assertEqual(app.desktop_exec(["a`b c"]), '"a\\`b c"')

    def test_backslash_is_escaped_twice(self):
        self.assertEqual(app.desktop_exec(["a\\b"]), '"a\\\\\\\\b"')  # the file format escapes once more

    def test_percent_is_doubled_and_empty_is_quoted(self):
        self.assertEqual(app.desktop_exec(["100%"]), "100%%")
        self.assertEqual(app.desktop_exec([""]), '""')


@LINUX_ONLY
class AutostartTests(unittest.TestCase):
    def setUp(self):
        self.cfg = tmp()
        self._env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.cfg)})
        self._env.start()

    def tearDown(self):
        self._env.stop()

    def test_file_location_follows_xdg(self):
        self.assertEqual(app.autostart_file(), self.cfg / "autostart" / "media-catcher.desktop")

    def test_switch_on_and_off(self):
        self.assertFalse(app.autostart_enabled())
        app.set_autostart(True)
        self.assertTrue(app.autostart_enabled())
        text = app.autostart_file().read_text(encoding="utf-8")
        self.assertIn("[Desktop Entry]", text)
        self.assertIn("Type=Application", text)
        self.assertIn(str(APP_DIR / "app.py"), text)
        self.assertIn("Terminal=false", text)
        app.set_autostart(False)
        self.assertFalse(app.autostart_enabled())
        app.set_autostart(False)  # switching off twice is fine

    def test_auto_update_flag_is_kept_for_the_login_start(self):
        with mock.patch.object(sys, "argv", ["app.py", "--auto-update"]):
            app.set_autostart(True)
        self.assertIn("--auto-update", app.autostart_file().read_text(encoding="utf-8"))

    def test_no_flag_when_started_without_it(self):
        with mock.patch.object(sys, "argv", ["app.py"]):
            app.set_autostart(True)
        self.assertNotIn("--auto-update", app.autostart_file().read_text(encoding="utf-8"))


# ------------------------------------------------------------------ dialogs and notifications
def completed(returncode=0, stdout=""):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr="")


@LINUX_ONLY
class DialogTests(unittest.TestCase):
    def with_tool(self, tool):
        return mock.patch.object(app, "dialog_tool", return_value=tool)

    def test_dialog_tool_prefers_zenity_then_kdialog(self):
        with mock.patch.object(shutil, "which", side_effect=lambda t: "/usr/bin/" + t if t in ("zenity", "kdialog") else None):
            self.assertEqual(app.dialog_tool(), "zenity")
        with mock.patch.object(shutil, "which", side_effect=lambda t: "/usr/bin/kdialog" if t == "kdialog" else None):
            self.assertEqual(app.dialog_tool(), "kdialog")
        with mock.patch.object(shutil, "which", return_value=None):
            self.assertIsNone(app.dialog_tool())

    def test_confirm_follows_the_button(self):
        with self.with_tool("zenity"), mock.patch.object(subprocess, "run", return_value=completed(0)):
            self.assertTrue(app.confirm("Quit?"))
        with self.with_tool("zenity"), mock.patch.object(subprocess, "run", return_value=completed(1)):
            self.assertFalse(app.confirm("Quit?"))

    def test_confirm_without_a_dialog_program_does_not_block_quitting(self):
        with self.with_tool(None):
            self.assertTrue(app.confirm("Quit?"))

    def test_zenity_text_is_not_treated_as_markup(self):
        with self.with_tool("zenity"), mock.patch.object(subprocess, "run", return_value=completed(0)) as run, \
                contextlib.redirect_stdout(io.StringIO()):
            app.message_box("a <b>&</b>")
        self.assertIn("--no-markup", run.call_args.args[0])

    def test_message_box_never_raises(self):
        with self.with_tool("zenity"), mock.patch.object(subprocess, "run", side_effect=OSError("gone")), \
                contextlib.redirect_stdout(io.StringIO()):
            app.message_box("hello")

    def test_folder_picker_zenity(self):
        with self.with_tool("zenity"), mock.patch.object(subprocess, "run", return_value=completed(0, "/home/me/Videos\n")) as run:
            self.assertEqual(app.choose_folder("/home/me/Downloads"), "/home/me/Videos")
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[:3], ["zenity", "--file-selection", "--directory"])
        self.assertIn("--filename=/home/me/Downloads/", cmd)

    def test_folder_picker_kdialog(self):
        with self.with_tool("kdialog"), mock.patch.object(subprocess, "run", return_value=completed(0, "/srv/x\n")) as run:
            self.assertEqual(app.choose_folder("/home/me"), "/srv/x")
        self.assertIn("--getexistingdirectory", run.call_args.args[0])

    def test_folder_picker_cancel_and_missing_tool(self):
        with self.with_tool("zenity"), mock.patch.object(subprocess, "run", return_value=completed(1, "")):
            self.assertIsNone(app.choose_folder("/home/me"))
        with self.with_tool("zenity"), mock.patch.object(subprocess, "run", return_value=completed(0, "")):
            self.assertIsNone(app.choose_folder("/home/me"))  # OK pressed with nothing chosen
        with self.with_tool(None):
            self.assertIsNone(app.choose_folder("/home/me"))
            self.assertFalse(app.folder_picker_available())
        with self.with_tool("zenity"):
            self.assertTrue(app.folder_picker_available())

    def test_folder_picker_survives_a_crashing_tool(self):
        with self.with_tool("zenity"), mock.patch.object(subprocess, "run", side_effect=OSError("boom")), \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(app.choose_folder("/home/me"))


@LINUX_ONLY
class NotifyTests(unittest.TestCase):
    def controller(self, icon=None):
        c = object.__new__(app.Controller)
        c.icon = icon
        return c

    def test_notify_send_is_used_when_installed(self):
        with mock.patch.object(shutil, "which", return_value="/usr/bin/notify-send"), \
                mock.patch.object(subprocess, "run", return_value=completed(0)) as run:
            self.controller().notify("Download finished: a.mp4")
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[0], "notify-send")
        self.assertEqual(cmd[-1], "Download finished: a.mp4")

    def test_falls_back_to_the_tray_icon_popup(self):
        icon = mock.Mock()
        with mock.patch.object(shutil, "which", return_value=None):
            self.controller(icon).notify("hello")
        icon.notify.assert_called_once()

    def test_falls_back_when_notify_send_fails(self):
        icon = mock.Mock()
        with mock.patch.object(shutil, "which", return_value="/usr/bin/notify-send"), \
                mock.patch.object(subprocess, "run", side_effect=OSError("no dbus")):
            self.controller(icon).notify("hello")
        icon.notify.assert_called_once()

    def test_empty_message_and_no_icon_do_nothing(self):
        with mock.patch.object(subprocess, "run") as run:
            self.controller().notify("")
            run.assert_not_called()
        with mock.patch.object(shutil, "which", return_value=None):
            self.controller(None).notify("hello")  # no icon, no notify-send: silently nothing


# ------------------------------------------------------------------ "Show in folder"
@LINUX_ONLY
class RevealTests(unittest.TestCase):
    def setUp(self):
        self.file = tmp() / "My Video.mp4"
        self.file.write_bytes(b"x")

    def test_file_manager_selects_the_file_via_dbus(self):
        with mock.patch.object(subprocess, "run", return_value=completed(0)) as run, \
                mock.patch.object(subprocess, "Popen") as popen:
            server.reveal_in_folder(self.file)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[0], "dbus-send")
        self.assertIn("org.freedesktop.FileManager1.ShowItems", cmd)
        self.assertIn("array:string:" + self.file.as_uri(), cmd)
        self.assertIn("%20", self.file.as_uri())  # the space is encoded
        popen.assert_not_called()

    def test_falls_back_to_opening_the_folder(self):
        for failure in (dict(return_value=completed(1)), dict(side_effect=FileNotFoundError("dbus-send"))):
            with mock.patch.object(subprocess, "run", **failure), mock.patch.object(subprocess, "Popen") as popen:
                server.reveal_in_folder(self.file)
            popen.assert_called_once_with(["xdg-open", str(self.file.parent)])


# ------------------------------------------------------------------ settings from the command line
class ConfigCliTests(unittest.TestCase):
    def test_parse_good_values(self):
        self.assertEqual(app.parse_config_pairs(["default_quality=720", "notify=No", "download_dir=/a b/c"]),
                         {"default_quality": "720", "notify": False, "download_dir": "/a b/c"})
        self.assertEqual(app.parse_config_pairs(["notify=1"]), {"notify": True})
        self.assertEqual(app.parse_config_pairs(["notify=OFF"]), {"notify": False})
        self.assertEqual(app.parse_config_pairs([]), {})

    def test_value_may_contain_an_equals_sign(self):
        self.assertEqual(app.parse_config_pairs(["download_dir=/data/a=b"]), {"download_dir": "/data/a=b"})

    def test_parse_rejects_bad_input(self):
        for bad in (["nope=1"], ["notify"], ["notify=maybe"], ["=x"], ["subtitles=on"]):  # removed settings are unknown
            with self.assertRaises(ValueError, msg=bad):
                app.parse_config_pairs(bad)

    def fake_mod(self, error=None):
        m = mock.Mock()
        m.get_settings.return_value = {k: "v" for k in app.CONFIG_KEYS}
        if error:
            m.set_settings.side_effect = error
        return m

    def run_cli(self, pairs, mod):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), mock.patch.object(app, "port_busy", return_value=False):
            code = app.config_cli(pairs, mod)
        return code, out.getvalue(), err.getvalue()

    def test_set_applies_and_prints_everything(self):
        mod = self.fake_mod()
        code, out, _ = self.run_cli(["notify=off", "default_quality=480"], mod)
        self.assertEqual(code, 0)
        mod.set_settings.assert_called_once_with(notify=False, default_quality="480")
        for key in app.CONFIG_KEYS:
            self.assertIn(f"{key} = ", out)

    def test_show_only_changes_nothing(self):
        mod = self.fake_mod()
        code, out, _ = self.run_cli([], mod)
        self.assertEqual(code, 0)
        mod.set_settings.assert_not_called()

    def test_bad_input_is_an_error_and_changes_nothing(self):
        mod = self.fake_mod()
        code, _, err = self.run_cli(["notify=maybe"], mod)
        self.assertEqual(code, 2)
        self.assertIn("on or off", err)
        mod.set_settings.assert_not_called()

    def test_rejected_value_from_the_server_is_reported(self):
        mod = self.fake_mod(error=ValueError("Unknown quality."))
        code, _, err = self.run_cli(["default_quality=4k-ultra"], mod)
        self.assertEqual(code, 2)
        self.assertIn("Unknown quality", err)

    def test_running_app_is_told_to_restart(self):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch.object(app, "port_busy", return_value=True):
            app.config_cli(["notify=off"], self.fake_mod())
        self.assertIn("start it again", out.getvalue())

    def test_main_runs_the_cli_without_starting_the_app(self):
        with mock.patch.object(app, "config_cli", return_value=0) as cli, \
                mock.patch.object(app, "setup_logging", side_effect=AssertionError("must not start")), \
                mock.patch.object(app, "acquire_single_instance", side_effect=AssertionError("must not lock")):
            self.assertEqual(app.main(["--set", "notify=off", "--set", "default_quality=720"]), 0)
            cli.assert_called_once_with(["notify=off", "default_quality=720"])
            self.assertEqual(app.main(["--show-config"]), 0)

    def test_every_setting_key_exists_on_the_server(self):
        current = server.get_settings()
        for key in app.CONFIG_KEYS:
            self.assertIn(key, current)


# ------------------------------------------------------------------ install / uninstall / tarball scripts
@LINUX_ONLY
@HAS_BASH
class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.home = tmp("mc-home-")
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        self.env["HOME"] = str(self.home)
        self.prefix = self.home / ".local" / "share" / "media-catcher"

    def sh(self, script, *args, env=None, cwd=None):
        return subprocess.run(["bash", str(REPO / "linux" / script), *args], env=env or self.env, cwd=cwd,
                              capture_output=True, text=True, timeout=120)

    def install(self, *args):
        r = self.sh("install.sh", "--skip-deps", *args)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_installs_everything_the_app_needs(self):
        self.install()
        for name in ("app.py", "server.py", "sitefilter.py", "requirements.txt"):
            self.assertTrue((self.prefix / "app" / name).is_file(), name)
        self.assertTrue((self.prefix / "app" / "extension" / "manifest.json").is_file())
        self.assertFalse((self.prefix / "app" / "tests").exists())
        self.assertTrue(os.access(self.home / ".local" / "bin" / "media-catcher", os.X_OK))
        self.assertTrue((self.home / ".local/share/applications/media-catcher.desktop").is_file())
        self.assertTrue((self.home / ".config/autostart/media-catcher.desktop").is_file())

    def test_every_python_file_the_app_imports_is_installed(self):
        """The Windows build once broke because a new module was not copied: compare with what server.py/app.py import."""
        self.install()
        installed = {p.stem for p in (self.prefix / "app").glob("*.py")}
        for src in ("app.py", "server.py"):
            for line in (APP_DIR / src).read_text(encoding="utf-8").splitlines():
                if line.startswith(("import ", "from ")):
                    module = line.split()[1].split(".")[0]
                    if (APP_DIR / f"{module}.py").exists():
                        self.assertIn(module, installed, f"{src} imports {module} but install.sh does not copy it")

    def test_launcher_starts_the_installed_app(self):
        self.install()
        r = subprocess.run([str(self.home / ".local/bin/media-catcher"), "--help"], env=self.env, capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--show-config", r.stdout)

    def test_launcher_always_passes_auto_update(self):
        self.install()
        text = (self.home / ".local/bin/media-catcher").read_text(encoding="utf-8")
        self.assertIn("--auto-update", text)

    def test_menu_entry_points_at_the_launcher(self):
        self.install()
        text = (self.home / ".local/share/applications/media-catcher.desktop").read_text(encoding="utf-8")
        self.assertIn(f'Exec="{self.home}/.local/bin/media-catcher"', text)
        self.assertIn("Terminal=false", text)

    def test_browser_specific_extension_copies(self):
        self.install()
        chromium = json.loads((self.prefix / "extension-chromium" / "manifest.json").read_text(encoding="utf-8"))
        firefox = json.loads((self.prefix / "extension-firefox" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(chromium["background"], {"service_worker": "background.js"})  # no "scripts": no Chrome warning
        self.assertNotIn("browser_specific_settings", chromium)
        self.assertEqual(firefox["background"], {"scripts": ["background.js"]})  # no "service_worker": no Firefox warning
        self.assertTrue(firefox["browser_specific_settings"]["gecko"]["id"])
        for d in ("extension-chromium", "extension-firefox"):
            self.assertTrue((self.prefix / d / "background.js").is_file())

    def test_no_autostart_option(self):
        self.install("--no-autostart")
        self.assertFalse((self.home / ".config/autostart/media-catcher.desktop").exists())

    def test_rerun_with_no_autostart_removes_the_old_entry(self):
        self.install()
        self.install("--no-autostart")
        self.assertFalse((self.home / ".config/autostart/media-catcher.desktop").exists())

    def test_xdg_folders_are_respected(self):
        data, cfg = tmp("mc-xdg-d-"), tmp("mc-xdg-c-")
        self.env.update(XDG_DATA_HOME=str(data), XDG_CONFIG_HOME=str(cfg))
        self.install()
        self.assertTrue((data / "media-catcher" / "app" / "app.py").is_file())
        self.assertTrue((cfg / "autostart" / "media-catcher.desktop").is_file())

    def test_paths_with_spaces(self):
        prefix, bindir = self.home / "my apps" / "mc", self.home / "my bin"
        self.install("--prefix", str(prefix), "--bin-dir", str(bindir))
        r = subprocess.run([str(bindir / "media-catcher"), "--help"], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('Exec="' + str(bindir / "media-catcher") + '"',
                      (self.home / ".local/share/applications/media-catcher.desktop").read_text(encoding="utf-8"))

    def test_reinstall_replaces_old_files(self):
        self.install()
        stale = self.prefix / "app" / "extension" / "stale.js"
        stale.write_text("old")
        (self.prefix / "app" / "app.py").write_text("# damaged")
        self.install()
        self.assertFalse(stale.exists())
        self.assertIn("argparse", (self.prefix / "app" / "app.py").read_text(encoding="utf-8"))

    def test_unknown_option_fails(self):
        r = self.sh("install.sh", "--bogus")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("unknown option", r.stderr)
        self.assertFalse(self.prefix.exists())

    def test_old_python_is_refused_before_anything_is_copied(self):
        fake = tmp("mc-fakepy-")
        (fake / "python3").write_text("#!/bin/sh\nexit 1\n")  # `python3 -c <version check>` fails
        (fake / "python3").chmod(0o755)
        env = dict(self.env, PATH=f"{fake}:{self.env['PATH']}")
        r = self.sh("install.sh", "--skip-deps", env=env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("3.10", r.stderr)
        self.assertFalse(self.prefix.exists())

    def test_help(self):
        r = self.sh("install.sh", "--help")
        self.assertEqual(r.returncode, 0)
        self.assertIn("--no-autostart", r.stdout)

    def test_uninstall_removes_the_app_but_keeps_settings(self):
        self.install()
        settings = self.home / ".local/share/MediaCatcher"
        settings.mkdir(parents=True)
        (settings / "settings.json").write_text("{}")
        r = self.sh("uninstall.sh")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.prefix.exists())
        self.assertFalse((self.home / ".local/bin/media-catcher").exists())
        self.assertFalse((self.home / ".local/share/applications/media-catcher.desktop").exists())
        self.assertFalse((self.home / ".config/autostart/media-catcher.desktop").exists())
        self.assertTrue((settings / "settings.json").exists())

    def test_uninstall_purge_removes_settings_too_but_never_downloads(self):
        self.install()
        settings = self.home / ".local/share/MediaCatcher"
        settings.mkdir(parents=True)
        (settings / "settings.json").write_text("{}")
        downloads = self.home / "Downloads" / "MediaCatcher"
        downloads.mkdir(parents=True)
        (downloads / "video.mp4").write_bytes(b"x")
        self.assertEqual(self.sh("uninstall.sh", "--purge-settings").returncode, 0)
        self.assertFalse(settings.exists())
        self.assertTrue((downloads / "video.mp4").exists())

    def test_uninstall_without_install_is_harmless(self):
        self.assertEqual(self.sh("uninstall.sh").returncode, 0)


@LINUX_ONLY
@HAS_BASH
@unittest.skipUnless(shutil.which("tar"), "tar not installed")
class TarballTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = tmp("mc-dist-")
        cls.version = server.APP_VERSION
        cls.build(cls.out)
        cls.archive = cls.out / f"media-catcher-linux-{cls.version}.tar.gz"

    @classmethod
    def build(cls, out):
        r = subprocess.run(["bash", str(REPO / "linux" / "make_tarball.sh")], env=dict(os.environ, DIST_DIR=str(out)),
                           capture_output=True, text=True, timeout=120)
        if r.returncode != 0:
            raise AssertionError(r.stderr)

    def names(self):
        out = subprocess.run(["tar", "-tzf", str(self.archive)], capture_output=True, text=True, check=True).stdout
        return out.splitlines()

    def test_archive_and_unversioned_copy_exist_and_match(self):
        self.assertTrue(self.archive.is_file())
        latest = self.out / "media-catcher-linux.tar.gz"  # the name the extension's "latest" download link needs
        self.assertEqual(latest.read_bytes(), self.archive.read_bytes())
        self.assertTrue((self.out / f"media-catcher-linux-{self.version}.sha256").is_file())

    def test_contains_what_the_installer_needs(self):
        names = self.names()
        top = f"media-catcher-linux-{self.version}/"
        for needed in ("local_app/app.py", "local_app/server.py", "local_app/sitefilter.py",
                       "local_app/requirements.txt", "extension/manifest.json", "linux/install.sh", "linux/uninstall.sh"):
            self.assertIn(top + needed, names)

    def test_leaves_out_tests_caches_and_the_windows_installer(self):
        for n in self.names():
            self.assertNotIn("/tests/", n)
            self.assertNotIn("__pycache__", n)
            self.assertNotIn("/installer/", n)
            self.assertFalse(n.endswith(".pyc"))

    def test_same_input_gives_the_same_archive(self):
        again = tmp("mc-dist2-")
        self.build(again)
        self.assertEqual((again / self.archive.name).read_bytes(), self.archive.read_bytes())

    def test_unpacked_archive_installs(self):
        work, home = tmp("mc-unpack-"), tmp("mc-unpack-home-")
        subprocess.run(["tar", "-xzf", str(self.archive), "-C", str(work)], check=True)
        root = work / f"media-catcher-linux-{self.version}"
        self.assertTrue(os.access(root / "linux" / "install.sh", os.X_OK))
        env = {k: v for k, v in os.environ.items() if not k.startswith("XDG_")}
        env["HOME"] = str(home)
        r = subprocess.run([str(root / "linux" / "install.sh"), "--skip-deps"], env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue((home / ".local/share/media-catcher/app/app.py").is_file())


if __name__ == "__main__":
    unittest.main()
