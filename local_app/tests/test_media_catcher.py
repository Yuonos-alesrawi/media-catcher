"""Tests for the local app: settings, site filter, resume and the download flow.

Run from the local_app folder:
    python -m unittest discover -s tests -v        (or:  pytest tests)

Nothing is downloaded and no real settings are touched: yt-dlp is replaced by a small fake, and settings are
written to a temporary folder. If fastapi / pydantic / yt-dlp are not installed, simple stand-ins are used
(only for the missing packages), so the tests also run on a machine without the app's dependencies.
"""
import importlib.util
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP_DIR))
os.environ["LOCALAPPDATA"] = tempfile.mkdtemp(prefix="mc-test-")  # settings.json goes here, not into the real folder
os.environ["HOME"] = os.environ["USERPROFILE"] = os.environ["LOCALAPPDATA"]  # default download folder too


# ------------------------------------------------------------------ stand-ins for missing packages
def _missing(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is None
    except (ImportError, ValueError):
        return True


class FakeYDL:
    """Replaces yt_dlp.YoutubeDL. Tests set `behavior` to decide what a download does."""
    behavior = None  # fn(ydl, info) -> dict returned by process_ie_result
    last_opts = None
    all_opts = []  # options of every yt-dlp pass of the current test
    page = None  # webpage_url reported by extract_info

    def __init__(self, opts):
        self.opts = opts
        FakeYDL.last_opts = opts
        FakeYDL.all_opts.append(opts)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def extract_info(self, url, download=True):
        return {"webpage_url": FakeYDL.page or url, "original_url": url}

    def process_ie_result(self, info, download=True):
        return FakeYDL.behavior(self, info)


def _install_fakes() -> None:
    if _missing("fastapi"):
        class FakeApp:
            def __getattr__(self, _):
                return lambda *a, **k: (lambda f: f)  # @app.get(...) returns the function unchanged

            def add_middleware(self, *a, **k):
                pass

        class HTTPException(Exception):
            def __init__(self, status_code, detail=None):
                super().__init__(detail)
                self.status_code, self.detail = status_code, detail

        fa = types.ModuleType("fastapi")
        fa.FastAPI, fa.HTTPException = FakeApp, HTTPException
        sys.modules["fastapi"] = fa
        for mod, attr in (("fastapi.middleware.cors", "CORSMiddleware"), ("fastapi.responses", "JSONResponse")):
            m = types.ModuleType(mod)
            setattr(m, attr, object)
            sys.modules[mod] = m
        sys.modules["fastapi.middleware"] = types.ModuleType("fastapi.middleware")
    if _missing("pydantic"):
        class BaseModel:
            def __init__(self, **kw):
                defaults = {k: getattr(type(self), k) for k in type(self).__annotations__ if hasattr(type(self), k)}
                for k, v in {**defaults, **kw}.items():
                    setattr(self, k, v)

        pd = types.ModuleType("pydantic")
        pd.BaseModel = BaseModel
        sys.modules["pydantic"] = pd
    # yt-dlp is always replaced: the tests must never touch the network
    yd = types.ModuleType("yt_dlp")
    yd.YoutubeDL = FakeYDL
    yd.version = types.SimpleNamespace(__version__="test")
    sys.modules["yt_dlp"] = yd


_install_fakes()
import server  # noqa: E402  (must come after the stand-ins)
import sitefilter  # noqa: E402

# Importing server starts its real worker thread, which waits on server.tasks and would grab every job the tests
# queue (making queue sizes and run_next_job() depend on timing). Give the tests a queue of their own: the worker
# stays blocked on the old, empty one, and the tests run each job themselves, in this thread.
import queue  # noqa: E402
server.tasks = queue.Queue()

HTTPException = sys.modules["fastapi"].HTTPException


# ------------------------------------------------------------------ settings
class SettingsTests(unittest.TestCase):
    def setUp(self):
        self._backup = server.get_settings()
        self._dir = server.DOWNLOAD_DIR

    def tearDown(self):
        server.set_settings(**{k: self._backup[k] for k in ("download_dir", "default_quality", "notify")})
        server.DOWNLOAD_DIR = self._dir

    def test_defaults_when_there_is_no_file(self):
        server.SETTINGS_FILE.unlink(missing_ok=True)
        s = server._read_settings()
        self.assertEqual(s["default_quality"], "best")
        self.assertTrue(s["notify"])

    def test_set_and_persist(self):
        server.set_settings(default_quality="720", notify=False)
        saved = server._read_settings()
        self.assertEqual(saved["default_quality"], "720")
        self.assertFalse(saved["notify"])

    def test_bad_quality_is_rejected_and_nothing_changes(self):
        before = server.get_settings()
        with self.assertRaises(ValueError):
            server.set_settings(default_quality="4k-ultra")
        self.assertEqual(server.get_settings()["default_quality"], before["default_quality"])

    def test_download_folder_must_be_a_full_path(self):
        with self.assertRaises(ValueError):
            server.set_settings(download_dir="relative/folder")

    def test_corrupt_values_in_the_file_fall_back(self):
        server.SETTINGS_FILE.write_text('{"default_quality": "banana", "notify": "yes"}', encoding="utf-8")
        s = server._read_settings()
        self.assertEqual(s["default_quality"], "best")
        self.assertTrue(s["notify"])

    def test_settings_file_from_a_version_with_subtitles_still_loads(self):
        """Users who ran the version that had subtitles have these keys in settings.json: they must be ignored."""
        server.SETTINGS_FILE.write_text(
            '{"default_quality": "720", "notify": false, "subtitles": true, "subtitle_lang": "ar", "subtitle_embed": true}',
            encoding="utf-8")
        s = server._read_settings()
        self.assertEqual((s["default_quality"], s["notify"]), ("720", False))
        self.assertEqual(set(s), {"download_dir", "default_quality", "notify"})

    def test_settings_endpoint(self):
        self.assertIn("default_quality", server.read_settings())


# ------------------------------------------------------------------ site filter
class SiteFilterTests(unittest.TestCase):
    def blocked(self, url, **kw):
        return sitefilter.check_download(url, **kw) is not None

    def test_known_adult_sites_are_blocked(self):
        for u in ("https://www.pornhub.com/view_video.php?viewkey=1", "https://xvideos.com/a", "https://sub.xnxx.com/b"):
            self.assertTrue(self.blocked(u), u)

    def test_adult_keywords_in_the_name_are_blocked(self):
        self.assertTrue(self.blocked("https://best-xxx-videos.example.com/a.mp4"))
        self.assertTrue(self.blocked("https://sex-videos.example.com/a.mp4"))

    def test_innocent_look_alikes_are_allowed(self):
        for u in ("https://essex.ac.uk/a.mp4", "https://www.youtube.com/watch?v=abc", "https://vimeo.com/123",
                  "https://sussex.example.com/video.mp4"):
            self.assertFalse(self.blocked(u), u)

    def test_unsafe_links_are_blocked(self):
        for u in ("http://192.168.1.5/a.mp4", "http://127.0.0.1:9/a", "http://2130706433/a", "http://localhost/a",
                  "https://youtube.com@evil.example.com/a", "https://xn--pple-43d.com/a", "https://free-videos.tk/a.mp4"):
            self.assertTrue(self.blocked(u), u)

    def test_adult_tab_blocks_a_video_on_a_neutral_cdn(self):
        self.assertTrue(self.blocked("https://cdn.example.com/a.mp4", tab_url="https://pornhub.com/x"))

    def test_adult_referer_blocks(self):
        self.assertTrue(self.blocked("https://cdn.example.com/a.mp4", headers={"Referer": "https://xvideos.com/v"}))

    def test_odd_player_domain_on_an_innocent_page_is_fine(self):
        self.assertFalse(self.blocked("https://www.youtube.com/watch?v=1", page_url="https://player.weird-cdn.top/x"))

    def test_user_lists(self):
        self.assertTrue(self.blocked("https://my-bad-site.example.org/a", extra_blocked={"example.org"}))
        self.assertFalse(self.blocked("https://video.free-videos.tk/a.mp4", allowed={"free-videos.tk"}))
        # "allowed" never overrides a known adult domain
        self.assertTrue(self.blocked("https://pornhub.com/a", allowed={"pornhub.com"}))

    def test_domain_list_file_parsing(self):
        p = Path(tempfile.mkdtemp()) / "list.txt"
        p.write_text("# comment\nExample.COM\n*.foo.org  # inline\nhttps://bar.net/path\n\n", encoding="utf-8")
        self.assertEqual(sitefilter.load_domain_list(p), frozenset({"example.com", "foo.org", "bar.net"}))
        self.assertEqual(sitefilter.load_domain_list(p.parent / "missing.txt"), frozenset())


# ------------------------------------------------------------------ the download flow
def make_req(url="https://good.example.com/v/clip.mp4?sig=A", title="Clip", quality="best", tab=""):
    return server.DownloadReq(url=url, headers={}, title=title, page_url="", tab_url=tab, quality=quality)


def run_next_job(req):
    """Queues the request through the real endpoint, then runs the job in this thread."""
    job_id = server.download(req)["id"]
    item = server.tasks.get_nowait()
    assert item[0] == job_id
    server.run_job(*item)
    return server.jobs[job_id]


def ok_download():
    """A fake download that writes the video file like yt-dlp would."""
    def behavior(ydl, info):
        out = Path(ydl.opts["paths"]["home"]) / "Clip.mp4"
        out.write_bytes(b"video")
        return {"requested_downloads": [{"filepath": str(out), "height": 720, "acodec": "aac"}]}
    return behavior


class ServerTestCase(unittest.TestCase):
    def setUp(self):
        server.accepting.set()
        server.jobs.clear()
        FakeYDL.page = None
        FakeYDL.last_opts = None
        FakeYDL.all_opts = []
        self.dl = Path(tempfile.mkdtemp(prefix="mc-dl-"))
        self._old_dir = server.DOWNLOAD_DIR
        server.DOWNLOAD_DIR = self.dl  # every test downloads into its own temporary folder

    def tearDown(self):
        server.DOWNLOAD_DIR = self._old_dir
        while not server.tasks.empty():
            server.tasks.get_nowait()


class SiteBlockingTests(ServerTestCase):
    def test_adult_link_is_refused_before_queueing(self):
        with self.assertRaises(HTTPException) as cm:
            server.download(make_req(url="https://www.pornhub.com/view_video.php?viewkey=1"))
        self.assertEqual(cm.exception.status_code, 403)
        self.assertTrue(server.tasks.empty())
        self.assertEqual(server.jobs, {})

    def test_unsafe_link_is_refused(self):
        with self.assertRaises(HTTPException):
            server.download(make_req(url="http://192.168.0.10/a.mp4"))

    def test_adult_tab_is_refused(self):
        with self.assertRaises(HTTPException):
            server.download(make_req(tab="https://xvideos.com/video1"))

    def test_non_http_links_are_refused(self):
        with self.assertRaises(HTTPException) as cm:
            server.download(make_req(url="file:///etc/passwd"))
        self.assertEqual(cm.exception.status_code, 400)

    def test_page_resolved_by_ytdlp_is_checked_too(self):
        FakeYDL.page = "https://xvideos.com/video123"  # neutral-looking link that belongs to an adult page
        FakeYDL.behavior = ok_download()
        job = run_next_job(make_req(url="https://cdn.example.net/v.mp4"))
        self.assertEqual(job["status"], "error")
        self.assertIn("adult", job["error"])
        self.assertEqual(list(self.dl.glob("*.mp4")), [])


class ResumeTests(ServerTestCase):
    def test_failed_download_keeps_partial_file_and_next_try_resumes(self):
        calls = {"n": 0}

        def behavior(ydl, info):
            wd = Path(ydl.opts["paths"]["home"])
            calls["n"] += 1
            part = wd / "Clip.mp4.part"
            if calls["n"] == 1:
                part.write_bytes(b"x" * 100)
                raise RuntimeError("Connection reset by peer")
            self.assertTrue(part.exists(), "the partial file of the first try was lost")
            out = wd / "Clip.mp4"
            out.write_bytes(part.read_bytes() + b"y")
            return {"requested_downloads": [{"filepath": str(out), "height": 720, "acodec": "aac"}]}

        FakeYDL.behavior = behavior
        first = run_next_job(make_req(url="https://good.example.com/v/clip.mp4?sig=AAA"))
        self.assertEqual(first["status"], "error")
        self.assertFalse(first["resumed"])
        self.assertEqual(len(list((self.dl / ".tmp").rglob("*.part"))), 1)

        second = run_next_job(make_req(url="https://good.example.com/v/clip.mp4?sig=BBB"))  # new signature
        self.assertEqual(second["status"], "done")
        self.assertTrue(second["resumed"])
        self.assertEqual((self.dl / "Clip.mp4").stat().st_size, 101)
        self.assertFalse((self.dl / ".tmp").exists())  # cleaned after success

    def test_other_quality_does_not_pick_up_the_partial_file(self):
        self.assertNotEqual(server.resume_key(make_req(quality="best"), "best"), server.resume_key(make_req(), "720"))

    def test_same_video_with_a_new_signature_has_the_same_key(self):
        a = server.resume_key(make_req(url="https://h.example.com/a/b.mp4?sig=1"), "best")
        b = server.resume_key(make_req(url="https://h.example.com/a/b.mp4?sig=2"), "best")
        self.assertEqual(a, b)

    def test_page_links_differ_by_video_id(self):
        a = server.resume_key(make_req(url="https://www.youtube.com/watch?v=AAA", title=""), "best")
        b = server.resume_key(make_req(url="https://www.youtube.com/watch?v=BBB", title=""), "best")
        self.assertNotEqual(a, b)

    def test_pressing_download_twice_while_running_returns_the_same_job(self):
        first = server.download(make_req())
        again = server.download(make_req(url="https://good.example.com/v/clip.mp4?sig=ZZZ"))
        self.assertEqual(again["id"], first["id"])
        self.assertTrue(again.get("existing"))
        self.assertEqual(server.tasks.qsize(), 1)

    def test_cancelled_download_is_not_kept(self):
        def behavior(ydl, info):
            (Path(ydl.opts["paths"]["home"]) / "Clip.mp4.part").write_bytes(b"x")
            raise server.Cancelled()

        FakeYDL.behavior = behavior
        job_id = server.download(make_req())["id"]
        server.jobs[job_id]["cancel"] = True
        job = server.jobs[job_id]
        server.tasks.get_nowait()
        server.run_job(job_id, make_req())  # cancelled while waiting
        self.assertEqual(job["status"], "cancelled")

    def test_old_partial_folders_are_cleaned_up(self):
        old = self.dl / ".tmp" / "oldjob"
        old.mkdir(parents=True)
        (old / "x.part").write_bytes(b"x")
        past = os.path.getmtime(old) - (server.RESUME_KEEP_DAYS + 1) * 86400
        os.utime(old, (past, past))
        fresh = self.dl / ".tmp" / "fresh"
        fresh.mkdir()
        server.cleanup_old_partials()
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())


if __name__ == "__main__":
    unittest.main()
