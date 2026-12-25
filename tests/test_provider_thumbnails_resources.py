#!/usr/bin/env python3
"""0.5.8 regressions: items 41-44 (live 0.5.7).

41 one-click thumbnail switch failed live (current Nemo removed
the per-folder enum value), 42 provider thumbnails instead of
whole-file downloads, 43 every file showed a green tick,
44 resource use (146 MB Python + ~360 MB rclone live).
Live Nemo/thumbnail/emblem/memory behaviour stays a target
check; everything provable here is proven here.
"""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import zssync_core as core  # noqa: E402
import zssync_accounts as acc  # noqa: E402
import zssync_sync as sync  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
APP_SRC = (ROOT / "zssync_app.py").read_text(encoding="utf-8")
JPEG = b"\xff\xd8\xff\xe0" + b"x" * 100


def make_paths(root: Path) -> core.Paths:
    paths = core.Paths(
        home=root, config_dir=root / ".config" / "zssync",
        data_dir=root / ".local" / "share" / "zssync",
        cache_dir=root / ".cache" / "zssync",
        mount_point=root / "Mount",
        bookmarks_file=root / ".config" / "gtk-3.0" / "bookmarks",
        autostart_file=root / ".config" / "autostart" / "zssync.desktop")
    paths.ensure_private_dirs()
    return paths


class FakeGsettings:
    """gsettings with a configurable allowed-enum set."""

    def __init__(self, allowed):
        self.allowed = allowed
        self.values = {}
        self.calls = []

    def runner(self, cmd, input_text=None, timeout=None, env=None):
        self.calls.append(list(cmd))
        action = cmd[1]
        key = cmd[3]
        if action == "range":
            out = "enum\n" + "\n".join(f"'{v}'" for v in self.allowed)
            return core.Result(0, out + "\n", "")
        if action == "set":
            value = cmd[4].strip("'")
            if key == "show-image-thumbnails" \
                    and value not in self.allowed:
                return core.Result(
                    1, "", f"invalid enum value: {value}")
            self.values[key] = value
            return core.Result(0, "", "")
        if action == "get":
            return core.Result(0, self.values.get(key, "false") + "\n", "")
        return core.Result(1, "", "?")


class TestThumbnailSwitch41(unittest.TestCase):
    def test_current_nemo_without_per_folder_uses_inherit(self):
        # Live 0.5.7 failure: enum is always/local-only/never only.
        fake = FakeGsettings(("always", "local-only", "never"))
        ok, mode = core.set_nemo_thumbnails_cloud_safe(
            runner=fake.runner, which=lambda n: "/usr/bin/gsettings")
        self.assertTrue(ok)
        self.assertEqual(mode, "inherit")
        self.assertEqual(fake.values.get("inherit-show-thumbnails"),
                         "true")
        # Never even tries the removed value.
        self.assertFalse(any("per-folder" in c for c in fake.calls))

    def test_older_nemo_with_per_folder_sets_it_quoted(self):
        fake = FakeGsettings(
            ("always", "local-only", "never", "per-folder"))
        ok, mode = core.set_nemo_thumbnails_cloud_safe(
            runner=fake.runner, which=lambda n: "/usr/bin/gsettings")
        self.assertTrue(ok)
        self.assertEqual(mode, "per-folder")
        self.assertEqual(fake.values.get("show-image-thumbnails"),
                         "per-folder")
        self.assertTrue(any(c[-1] == "'per-folder'"
                            for c in fake.calls if c[1] == "set"))

    def test_failure_is_honest_and_logged(self):
        def runner(cmd, input_text=None, timeout=None, env=None):
            return core.Result(1, "", "boom")
        ok, mode = core.set_nemo_thumbnails_cloud_safe(
            runner=runner, which=lambda n: "/usr/bin/gsettings")
        self.assertFalse(ok)
        self.assertEqual(mode, "")

    def test_range_parser(self):
        self.assertEqual(
            core.parse_gsettings_range(
                "enum\n'always'\n'local-only'\n'never'\n"),
            ("always", "local-only", "never"))

    def test_ui_uses_helper_both_places(self):
        self.assertEqual(
            APP_SRC.count("set_nemo_thumbnails_cloud_safe"), 2)
        self.assertNotIn('"show-image-thumbnails", "per-folder"',
                         APP_SRC)
        for lang in ("hu", "en"):
            for key in ("thumb_fix_text", "set_thumbnail_done",
                        "set_thumbnail_failed", "thumb_pref_inherit"):
                self.assertNotEqual(core.tr(lang, key), key)


class TestProviderThumbnails42(unittest.TestCase):
    def _manager(self, root, provider):
        paths = make_paths(root)
        mgr = acc.AccountManager(paths, core.Settings())
        account = acc.Account(
            id=f"{provider}-1", provider=provider, label="Teszt",
            remote=f"zssync-{provider}-1",
            mount_point=str(root / "Mount"))
        mgr._access_token = lambda a: "SECRET-TOKEN"
        return mgr, account

    def test_drive_thumbnail_small_no_token_in_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr, account = self._manager(Path(tmp), "drive")
            mgr._item_stat = lambda a, rel: {"ID": "file123"}
            seen = {}

            def http(method, url, token, body, form):
                seen["url"] = url
                seen["token"] = token
                return 200, {"thumbnailLink":
                             "https://lh3.googleusercontent.com/abc=s220"}
            mgr.http = http
            fetched = {}
            mgr.http_bytes = lambda url: fetched.setdefault(
                "url", url) and JPEG
            data = mgr.provider_thumbnail(account, "foto.jpg")
            self.assertEqual(data, JPEG)
            self.assertIn("thumbnailLink", seen["url"])
            self.assertNotIn("SECRET-TOKEN", seen["url"])
            self.assertTrue(fetched["url"].endswith("=s128"))
            self.assertNotIn("SECRET-TOKEN", fetched["url"])

    def test_onedrive_thumbnail(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr, account = self._manager(Path(tmp), "onedrive")

            def http(method, url, token, body, form):
                self.assertIn("/thumbnails", url)
                self.assertNotIn("SECRET-TOKEN", url)
                return 200, {"value": [{"small": {
                    "url": "https://abc.1drv.com/thumb.jpg"}}]}
            mgr.http = http
            mgr.http_bytes = lambda url: JPEG
            self.assertEqual(
                mgr.provider_thumbnail(account, "mappa/foto.jpg"), JPEG)

    def test_refuses_foreign_host_and_non_image(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr, account = self._manager(Path(tmp), "drive")
            mgr._item_stat = lambda a, rel: {"ID": "x"}
            mgr.http = lambda *a: (200, {
                "thumbnailLink": "https://evil.example.com/x=s220"})
            fetched = []
            mgr.http_bytes = lambda url, headers=None: \
                fetched.append(url) or JPEG
            # The foreign thumbnailLink is never fetched; the
            # Drive fallback endpoint (item 66) may still answer.
            self.assertEqual(
                mgr.provider_thumbnail(account, "f.jpg"), JPEG)
            self.assertTrue(fetched)
            self.assertTrue(all(
                "evil.example.com" not in u for u in fetched))
            self.assertTrue(any(
                u.startswith("https://drive.google.com/thumbnail?")
                for u in fetched))
            mgr.http = lambda *a: (200, {
                "thumbnailLink":
                "https://lh3.googleusercontent.com/x=s220"})
            mgr.http_bytes = lambda url: b"<html>not image</html>"
            self.assertIsNone(mgr.provider_thumbnail(account, "f.jpg"))
            mgr.http_bytes = lambda url: JPEG + b"x" * 300_000
            self.assertIsNone(mgr.provider_thumbnail(account, "f.jpg"))

    def test_other_providers_and_extensions_honest_none(self):
        with tempfile.TemporaryDirectory() as tmp:
            mgr, account = self._manager(Path(tmp), "mega")
            self.assertIsNone(mgr.provider_thumbnail(account, "f.jpg"))
            mgr2, drive = self._manager(Path(tmp), "drive")
            self.assertIsNone(mgr2.provider_thumbnail(drive, "f.txt"))

    def test_files_tab_fetches_thumbnails(self):
        self.assertIn("_files_fetch_thumbnails", APP_SRC)
        self.assertIn("provider_thumbnails", APP_SRC)
        for lang in ("hu", "en"):
            self.assertNotEqual(core.tr(lang, "files_intro"),
                                "files_intro")


class TestEmblemState43(unittest.TestCase):
    def test_partial_cache_is_not_cached(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = make_paths(root)
            account = acc.Account(
                id="drive-1", provider="drive", label="Teszt",
                remote="zssync-drive-1",
                mount_point=str(root / "Mount"))
            cached = sync.cache_file_for(paths, account, "video.mp4")
            cached.parent.mkdir(parents=True)
            cached.write_bytes(b"x" * 100)  # partial download
            self.assertFalse(sync.is_cached(
                paths, account, "video.mp4", expected_size=10_000))
            self.assertTrue(sync.is_cached(
                paths, account, "video.mp4", expected_size=100))
            self.assertFalse(sync.is_cached(
                paths, account, "missing.mp4", expected_size=100))

    def test_emblems_cloud_for_partial_green_for_full(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = make_paths(root)
            mount = root / "Mount"
            mount.mkdir(parents=True)
            (mount / "full.jpg").write_bytes(b"x" * 50)
            (mount / "partial.mp4").write_bytes(b"x" * 5000)
            (mount / "cloud.pdf").write_bytes(b"x" * 60)
            account = acc.Account(
                id="drive-1", provider="drive", label="Teszt",
                remote="zssync-drive-1", mount_point=str(mount))
            for name, size in (("full.jpg", 50), ("partial.mp4", 100)):
                cached = sync.cache_file_for(paths, account, name)
                cached.parent.mkdir(parents=True, exist_ok=True)
                cached.write_bytes(b"x" * size)
            seen = {}

            def runner(cmd, input_text=None, timeout=None, env=None):
                if cmd[1:2] == ["info"]:
                    return core.Result(
                        0, "metadata::emblems: [emblem-zssync-cloud]", "")
                if "metadata::emblems" in cmd:
                    seen[Path(cmd[cmd.index("metadata::emblems")
                                   - 1]).name] = cmd[-1]
                return core.Result(0, "", "")
            sync.apply_emblems(paths, account, runner=runner,
                               which=lambda n: "/usr/bin/gio")
            self.assertEqual(seen["full.jpg"], "emblem-zssync-ok")
            self.assertEqual(seen["partial.mp4"],
                             "emblem-zssync-cloud")
            self.assertEqual(seen["cloud.pdf"], "emblem-zssync-cloud")


class TestResources44(unittest.TestCase):
    def test_mount_command_lean(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = make_paths(Path(tmp))
            for cmd in (
                    core.build_mount_command(
                        "rclone", paths, core.Settings()),
                    acc.build_account_mount_command(
                        "rclone", paths, core.Settings(),
                        acc.Account(id="drive-1", provider="drive",
                                    label="T", remote="zssync-drive-1",
                                    mount_point=str(Path(tmp) / "M")),
                        2.0)):
                joined = " ".join(cmd)
                self.assertIn("--buffer-size 2M", joined)
                self.assertIn("--vfs-read-chunk-size 16M", joined)
                self.assertIn("--vfs-read-chunk-size-limit 64M", joined)
                self.assertIn("--transfers 2", joined)
                self.assertIn("--checkers 4", joined)

    def test_ui_memory_caps_and_timer(self):
        self.assertIn("QPixmapCache.setCacheLimit(2048)", APP_SRC)
        self.assertIn("release_unused_memory", APP_SRC)
        self.assertIn("self._timer.start(30_000)", APP_SRC)
        accounts_src = (ROOT / "zssync_accounts.py").read_text(
            encoding="utf-8")
        self.assertIn('"GOGC": "50"', accounts_src)

    def test_version_058(self):
        self.assertEqual(core.__version__, "1.2.2")


if __name__ == "__main__":
    unittest.main()
