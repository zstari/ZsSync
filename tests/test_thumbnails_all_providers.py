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


class OneDriveMediaHost66(unittest.TestCase):
    """Item 66: live log 2026-12-25, 1.2.1 -- OneDrive Graph
    thumbnail URLs come from *-mediap.svc.ms and were refused."""

    def test_mediap_host_allowed_narrowly(self):
        ok = ("https://westeurope1-mediap.svc.ms/transform/thumbnail"
              "?provider=spo&width=176",
              "https://southcentralus1-mediap.svc.ms/transform/x")
        bad = ("https://svc.ms/transform/x",
               "https://evil.svc.ms/transform/x",
               "https://westeurope1-mediap.svc.ms.evil.example/x",
               "https://westeurope1-mediap.svc.ms@evil.example/x",
               "http://westeurope1-mediap.svc.ms/transform/x",
               "https://westeurope1-mediap.svc.ms:8443/x")
        for url in ok:
            self.assertTrue(
                acc.AccountManager._is_thumbnail_url(url, "onedrive"),
                url)
        for url in bad:
            self.assertFalse(
                acc.AccountManager._is_thumbnail_url(url, "onedrive"),
                url)
        # Provider-scoped: the Microsoft media host is not a
        # Drive/Box thumbnail host.
        self.assertFalse(acc.AccountManager._is_thumbnail_url(
            ok[0], "drive"))

    def test_mediap_thumbnail_fetched_without_token_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            _p, mgr, account = make_manager(Path(tmp), "onedrive")
            mgr._access_token = lambda a: "SECRET-TOKEN"
            mgr.http = lambda *a: (200, {"value": [{"small": {
                "url": "https://westeurope1-mediap.svc.ms/transform/"
                       "thumbnail?provider=spo&tempauth=abc"}}]})
            seen = {}

            def fetch(url, headers):
                seen["url"] = url
                seen["headers"] = headers
                return JPEG
            mgr.http_bytes = fetch
            self.assertEqual(
                mgr.provider_thumbnail(account, "foto.jpg"), JPEG)
            # Pre-authenticated URL: no Authorization header, and
            # the token never appears in the fetched URL.
            self.assertNotIn("Authorization", seen["headers"])
            self.assertNotIn("SECRET-TOKEN", seen["url"])

    def test_mediap_redirect_stays_checked(self):
        with tempfile.TemporaryDirectory() as tmp:
            _p, mgr, account = make_manager(Path(tmp), "onedrive")
            handler = mgr._thumbnail_redirect_handler(
                "onedrive",
                "https://westeurope1-mediap.svc.ms/transform/x")
            import urllib.request
            req = urllib.request.Request(
                "https://westeurope1-mediap.svc.ms/transform/x",
                headers={"Authorization": "Bearer SECRET"},
                method="GET")
            # Redirect to another allowed Microsoft host strips
            # Authorization; redirect off the allowlist is refused.
            new = handler.redirect_request(
                req, None, 302, "Found", {},
                "https://public.dm.files.1drv.com/t.jpg")
            self.assertNotIn("Authorization", new.headers)
            with self.assertRaises(core.ZsSyncError):
                handler.redirect_request(
                    req, None, 302, "Found", {},
                    "https://evil.example/track")



class DriveThumbnail66(unittest.TestCase):
    """Item 66: live Drive photo folder, generic icons only."""

    def test_auth_header_failure_retries_without_header(self):
        with tempfile.TemporaryDirectory() as tmp:
            _p, mgr, account = make_manager(Path(tmp), "drive")
            mgr._access_token = lambda a: "SECRET-TOKEN"
            mgr._item_stat = lambda a, rel: {"ID": "file123"}
            mgr.http = lambda *a: (200, {
                "thumbnailLink":
                "https://lh3.googleusercontent.com/abc=s220"})
            calls = []

            def fetch(url, headers):
                calls.append((url, dict(headers)))
                if "Authorization" in headers:
                    return b"<html>403</html>"
                return JPEG
            mgr.http_bytes = fetch
            self.assertEqual(
                mgr.provider_thumbnail(account, "foto.jpg"), JPEG)
            self.assertEqual(len(calls), 2)
            self.assertIn("Authorization", calls[0][1])
            self.assertNotIn("Authorization", calls[1][1])
            self.assertTrue(all(
                "SECRET-TOKEN" not in u for u, _h in calls))

    def test_fallback_endpoint_when_link_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            _p, mgr, account = make_manager(Path(tmp), "drive")
            mgr._access_token = lambda a: "SECRET-TOKEN"
            mgr._item_stat = lambda a, rel: {"ID": "file123"}
            mgr.http = lambda *a: (200, {"hasThumbnail": False})
            calls = []

            def fetch(url, headers):
                calls.append(url)
                return JPEG
            mgr.http_bytes = fetch
            self.assertEqual(
                mgr.provider_thumbnail(account, "foto.jpg"), JPEG)
            self.assertEqual(len(calls), 1)
            self.assertTrue(calls[0].startswith(
                "https://drive.google.com/thumbnail?id=file123"))

    def test_drive_exact_hosts_only(self):
        ok = ("https://drive.google.com/thumbnail?id=x&sz=w256",
              "https://docs.google.com/feeds/vt?id=x",
              "https://lh3.googleusercontent.com/a=s128")
        bad = ("https://evil.drive.google.com/thumbnail?id=x",
               "https://drive.google.com.evil.example/thumbnail",
               "https://google.com/thumbnail?id=x")
        for url in ok:
            self.assertTrue(
                acc.AccountManager._is_thumbnail_url(url, "drive"),
                url)
        for url in bad:
            self.assertFalse(
                acc.AccountManager._is_thumbnail_url(url, "drive"),
                url)
        # Drive hosts are not OneDrive thumbnail hosts.
        self.assertFalse(acc.AccountManager._is_thumbnail_url(
            ok[0], "onedrive"))


class ScanAndEmblemStarvation66(unittest.TestCase):
    """Item 66: caps starved deep photo folders on big drives."""

    def test_scan_reaches_beyond_old_caps(self):
        try:
            import zssync_app as app
        except Exception:
            self.skipTest("PyQt6 unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _p, _mgr, account = make_manager(root, "drive")
            mount = Path(account.mount_point)
            # 350 images in a shallow folder (old cap: 300 rows)
            shallow = mount / "aaa"
            shallow.mkdir(parents=True)
            for i in range(350):
                (shallow / f"f{i:03d}.jpg").write_bytes(b"x")
            deep = mount / "zzz" / "a" / "b" / "c" / "d" / "e"
            deep.mkdir(parents=True)
            (deep / "deep.jpg").write_bytes(b"x")
            rows = app.scan_mount_image_rows(account)
            rels = [row[1] for row in rows]
            self.assertIn("zzz/a/b/c/d/e/deep.jpg", rels)
            self.assertGreater(len(rows), 350)

    def test_emblems_deep_and_cached_skip(self):
        import zssync_sync as sync
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths, _mgr, account = make_manager(root, "drive")
            mount = Path(account.mount_point)
            deep = mount / "a" / "b" / "c" / "d" / "e"
            deep.mkdir(parents=True)
            (deep / "deep.jpg").write_bytes(b"x")
            calls = []

            def runner(cmd, input_text=None, timeout=None, env=None):
                calls.append(cmd)
                if cmd[1:2] == ["info"]:
                    return core.Result(
                        0, "attributes:\n"
                           "  metadata::emblems: "
                           "[emblem-zssync-cloud]\n", "")
                return core.Result(0, "", "")
            updated = sync.apply_emblems(
                paths, account, runner=runner,
                which=lambda n: "/usr/bin/gio", shared=frozenset())
            self.assertGreaterEqual(updated, 6)
            set_calls = [c for c in calls if c[1:2] == ["set"]
                         and "metadata::emblems" in c]
            self.assertTrue(any(
                c[4].endswith("deep.jpg") for c in set_calls))
            # Second round: unchanged entries skip gio entirely.
            calls.clear()
            updated = sync.apply_emblems(
                paths, account, runner=runner,
                which=lambda n: "/usr/bin/gio", shared=frozenset())
            self.assertGreaterEqual(updated, 6)
            self.assertEqual(
                [c for c in calls if c[1:2] == ["set"]], [])

    def test_attempts_from_older_version_retry_now(self):
        try:
            import zssync_app as app
        except Exception:
            self.skipTest("PyQt6 unavailable")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths, _mgr, account = make_manager(root, "drive")
            mount = Path(account.mount_point)
            mount.mkdir(parents=True, exist_ok=True)
            (mount / "foto.jpg").write_bytes(b"x")
            rows = [("foto.jpg", "foto.jpg", False, 1, 1.0)]
            app.record_thumbnail_attempts(
                paths, account, rows, {}, now=1000.0)
            # Same version: backoff applies.
            self.assertEqual(app.missing_custom_icon_rows(
                paths, account, rows, now=1001.0), [])
            # Simulate an attempt recorded by the old version:
            # after the update it must not block for an hour.
            import json as _json
            attempts = _json.loads(
                app.thumbnail_attempts_file(paths).read_text())
            for key in attempts:
                attempts[key] = [1000.0, "0.0.1-old"]
            app.thumbnail_attempts_file(paths).write_text(
                _json.dumps(attempts))
            self.assertEqual(len(app.missing_custom_icon_rows(
                paths, account, rows, now=1001.0)), 1)



if __name__ == "__main__":
    unittest.main()
