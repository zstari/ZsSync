#!/usr/bin/env python3
"""1.2.1 regressions: item 65, thumbnails on every provider.

Live report 2026-12-25: "nem csak boxnal, onedrive, gdrive
mindel problema van a kiskeppe" -- most files showed no real
thumbnail in Nemo on Drive and OneDrive too, only a few files
were good. Root causes proven/fixed here: expired token never
refreshed before the thumbnail lookup, Drive thumbnailLink
fetched without Authorization (403 for private files), OneDrive
$select/host allowlist rejecting real thumbnail URLs, and failed
files blocking the prefetch queue head forever. MEGA/NAS have no
provider preview: only already-downloaded copies preview.
"""
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import zssync_core as core  # noqa: E402
import zssync_accounts as acc  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
APP_SRC = (ROOT / "zssync_app.py").read_text(encoding="utf-8")
JPEG = b"\xff\xd8\xff\xe0" + b"x" * 100
PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 100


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


def make_manager(root, provider):
    paths = make_paths(root)
    mgr = acc.AccountManager(paths, core.Settings())
    account = acc.Account(
        id=f"{provider}-1", provider=provider, label="Teszt",
        remote=f"zssync-{provider}-1",
        mount_point=str(root / "Mount"))
    return paths, mgr, account


class DriveThumbnail65(unittest.TestCase):
    def test_thumbnail_link_fetched_with_authorization(self):
        with tempfile.TemporaryDirectory() as tmp:
            _p, mgr, account = make_manager(Path(tmp), "drive")
            mgr._access_token = lambda a: "SECRET-TOKEN"
            mgr._item_stat = lambda a, rel: {"ID": "file123"}
            mgr.http = lambda *a: (200, {
                "thumbnailLink":
                "https://lh3.googleusercontent.com/abc=s220",
                "hasThumbnail": True})
            seen = {}

            def fetch(url, headers):
                seen["url"] = url
                seen["headers"] = headers
                return JPEG
            mgr.http_bytes = fetch
            self.assertEqual(
                mgr.provider_thumbnail(account, "foto.jpg"), JPEG)
            self.assertEqual(
                seen["headers"].get("Authorization"),
                "Bearer SECRET-TOKEN")
            self.assertNotIn("SECRET-TOKEN", seen["url"])

    def test_expired_token_refreshed_via_rclone_stat(self):
        # Built-in OAuth client: no client_id, _access_token
        # cannot refresh; the rclone stat refreshes + persists.
        with tempfile.TemporaryDirectory() as tmp:
            _p, mgr, account = make_manager(Path(tmp), "onedrive")
            state = {"token": None, "stats": 0}

            def access(_a):
                return state["token"]

            def stat(_a, _rel):
                state["stats"] += 1
                state["token"] = "FRESH-TOKEN"
                return {"ID": "x"}
            mgr._access_token = access
            mgr._item_stat = stat
            mgr.http = lambda *a: (200, {"value": [{"small": {
                "url": "https://public.dm.files.1drv.com/t.jpg"}}]})
            mgr.http_bytes = lambda url, headers=None: JPEG
            self.assertEqual(
                mgr.provider_thumbnail(account, "foto.jpg"), JPEG)
            self.assertGreaterEqual(state["stats"], 1)

    def test_401_retries_once_after_refresh(self):
        with tempfile.TemporaryDirectory() as tmp:
            _p, mgr, account = make_manager(Path(tmp), "drive")
            tokens = iter(["STALE", "FRESH", "FRESH"])
            mgr._access_token = lambda a: next(tokens, "FRESH")
            mgr._item_stat = lambda a, rel: {"ID": "file123"}
            calls = []

            def http(method, url, token, body, form):
                calls.append(token)
                if token == "STALE":
                    return 401, None
                return 200, {"thumbnailLink":
                             "https://lh3.googleusercontent.com/a=s220"}
            mgr.http = http
            mgr.http_bytes = lambda url, headers=None: JPEG
            self.assertEqual(
                mgr.provider_thumbnail(account, "foto.jpg"), JPEG)
            self.assertEqual(calls, ["STALE", "FRESH"])


class OneDriveThumbnail65(unittest.TestCase):
    def test_sharepoint_host_and_medium_fallback_no_select(self):
        with tempfile.TemporaryDirectory() as tmp:
            _p, mgr, account = make_manager(Path(tmp), "onedrive")
            mgr._access_token = lambda a: "SECRET-TOKEN"
            seen = {}

            def http(method, url, token, body, form):
                seen["url"] = url
                return 200, {"value": [{"medium": {"url":
                    "https://tenant-my.sharepoint.com/personal/x"
                    "/_layouts/15/getpreview.ashx?tempauth=abc"}}]}
            mgr.http = http
            mgr.http_bytes = lambda url, headers=None: JPEG
            self.assertEqual(
                mgr.provider_thumbnail(account, "mappa/foto.jpg"),
                JPEG)
            self.assertNotIn("$select", seen["url"])

    def test_foreign_host_still_refused(self):
        self.assertFalse(acc.AccountManager._is_thumbnail_url(
            "https://evil.example.com/x.jpg", "onedrive"))
        self.assertFalse(acc.AccountManager._is_thumbnail_url(
            "https://lh3.googleusercontent.com/x=s128", "onedrive"))
        self.assertTrue(acc.AccountManager._is_thumbnail_url(
            "https://tenant-my.sharepoint.com/x.jpg", "onedrive"))
        # Audit 29 stays: a bare tenant SharePoint host is not
        # a personal-drive thumbnail host and stays refused.
        self.assertFalse(acc.AccountManager._is_thumbnail_url(
            "https://tenant.sharepoint.com/x.jpg", "onedrive"))
        self.assertTrue(acc.AccountManager._is_thumbnail_url(
            "https://lh3.googleusercontent.com/x=s128", "drive"))


class PrefetchQueue65(unittest.TestCase):
    """App-side queue: failure backoff + changed-file refetch."""

    def _app(self):
        try:
            import zssync_app as app
        except Exception:
            self.skipTest("PyQt6 unavailable")
        return app

    def test_failed_file_does_not_block_queue(self):
        app = self._app()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths, _mgr, account = make_manager(root, "drive")
            rows = [("a.jpg", "a.jpg", False, 10, 1.0),
                    ("b.jpg", "b.jpg", False, 10, 1.0)]
            app.record_thumbnail_attempts(
                paths, account, rows[:1], {}, now=1000.0)
            missing = app.missing_custom_icon_rows(
                paths, account, rows, now=1000.0)
            self.assertEqual([r[1] for r in missing], ["b.jpg"])
            # After the backoff the failed file is retried.
            missing = app.missing_custom_icon_rows(
                paths, account, rows,
                now=1000.0 + app.THUMBNAIL_RETRY_SECONDS + 1)
            self.assertEqual([r[1] for r in missing],
                             ["a.jpg", "b.jpg"])

    def test_applied_icon_reused_until_file_changes(self):
        app = self._app()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths, _mgr, account = make_manager(root, "box")
            mount = Path(account.mount_point)
            mount.mkdir(parents=True)
            (mount / "a.jpg").write_bytes(JPEG)
            rows = [("a.jpg", "a.jpg", False, 10, 1.0)]
            applied = app.apply_custom_icons(
                paths, account, rows, {"a.jpg": PNG},
                runner=lambda *a, **k: core.Result(0, "", ""),
                which=lambda name: "/usr/bin/gio")
            self.assertEqual(applied, 1)
            self.assertEqual(app.missing_custom_icon_rows(
                paths, account, rows), [])
            self.assertEqual(
                app.custom_icon_bytes(paths, account, "a.jpg"), PNG)
            changed = [("a.jpg", "a.jpg", False, 20, 2.0)]
            self.assertEqual(
                [r[1] for r in app.missing_custom_icon_rows(
                    paths, account, changed)], ["a.jpg"])

    def test_scan_reaches_deep_photo_folder(self):
        app = self._app()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _paths, _mgr, account = make_manager(root, "mega")
            deep = Path(account.mount_point) / "a" / "b" / "c" / "d"
            deep.mkdir(parents=True)
            (deep / "foto.jpg").write_bytes(JPEG)
            rows = app.scan_mount_image_rows(account)
            self.assertIn("a/b/c/d/foto.jpg", [r[1] for r in rows])

    def test_prefetch_covers_all_providers_static(self):
        for needle in ("local_preview_bytes",
                       "record_thumbnail_attempts",
                       "THUMBNAIL_RETRY_SECONDS",
                       "thumbnail prefetch provider="):
            self.assertIn(needle, APP_SRC)
        # MEGA/NAS honest limitation is stated in help, both
        # languages, and no whole-file download is promised.
        self.assertIn("MEGA és NAS esetén", APP_SRC)
        self.assertIn("MEGA and NAS offer no provider preview",
                      APP_SRC)


class ParallelThumbnails65(unittest.TestCase):
    def test_provider_thumbnails_bounded_and_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            _p, mgr, account = make_manager(Path(tmp), "drive")
            mgr._access_token = lambda a: "SECRET-TOKEN"
            mgr._item_stat = lambda a, rel: {"ID": "x"}
            mgr.http = lambda *a: (200, {"thumbnailLink":
                "https://lh3.googleusercontent.com/a=s220"})
            mgr.http_bytes = lambda url, headers=None: JPEG
            rels = [f"f{i}.jpg" for i in range(20)]
            out = mgr.provider_thumbnails(account, rels)
            self.assertEqual(len(out), 20)
            out = mgr.provider_thumbnails(account, rels, limit=5)
            self.assertEqual(len(out), 5)


if __name__ == "__main__":
    unittest.main()
