"""1.0.2: update install choice (item 54), About clipping (55),
freeze after update handling (56). Fake GitHub/download only."""
import hashlib
import json
import os
import pathlib
import tempfile
import unittest

import zssync_core as core
import zssync_update as upd

ROOT = pathlib.Path(__file__).resolve().parent.parent
APP_SRC = (ROOT / "zssync_app.py").read_text(encoding="utf-8")
DEB_BYTES = b"!<arch>\n" + b"fake-deb-content" * 64
SHA = hashlib.sha256(DEB_BYTES).hexdigest()
ASSET = {
    "name": "zssync_1.0.2_amd64.deb",
    "url": ("https://github.com/zstari/ZsSync/releases/download/"
            "v1.0.2/zssync_1.0.2_amd64.deb"),
    "size": len(DEB_BYTES), "sha256": SHA, "version": "1.0.2",
}


def release_body(tag="v1.0.2", assets=None):
    if assets is None:
        assets = [{
            "name": "zssync_1.0.2_amd64.deb",
            "browser_download_url": ASSET["url"],
            "size": len(DEB_BYTES), "digest": f"sha256:{SHA}",
        }, {
            "name": "zssync-1.0.2.tar.gz",
            "browser_download_url": ASSET["url"].replace(
                "zssync_1.0.2_amd64.deb", "zssync-1.0.2.tar.gz"),
            "size": 10,
        }]
    return json.dumps({
        "tag_name": tag,
        "html_url": "https://github.com/zstari/ZsSync/releases/tag/"
                    + tag,
        "assets": assets}).encode()


class FakeFetcher:
    def __init__(self, body):
        self.body = body

    def __call__(self, url, headers, timeout, max_bytes):
        return 200, self.body


class AssetSelectionTest(unittest.TestCase):
    def check(self, body, current="1.0.1"):
        return upd.check_for_update(
            current, fetcher=FakeFetcher(body),
            now=1_800_000_000.0, force=True)

    def test_asset_selected_with_digest(self):
        res = self.check(release_body())
        self.assertEqual(res["status"], "update_available")
        self.assertEqual(res["asset"], ASSET)

    def test_manual_check_works_when_auto_disabled(self):
        res = upd.check_for_update(
            "1.0.1", enabled=False, force=True,
            fetcher=FakeFetcher(release_body()),
            now=1_800_000_000.0)
        self.assertEqual(res["status"], "update_available")
        self.assertIsNotNone(res["asset"])

    def test_wrong_version_asset_refused(self):
        body = release_body(assets=[{
            "name": "zssync_9.9.9_amd64.deb",
            "browser_download_url": ASSET["url"].replace(
                "1.0.2", "9.9.9"),
            "size": 10}])
        self.assertIsNone(self.check(body)["asset"])

    def test_foreign_host_asset_refused(self):
        for url in ("https://evil.example/zssync_1.0.2_amd64.deb",
                    "http://github.com/zstari/ZsSync/releases/"
                    "download/v1.0.2/zssync_1.0.2_amd64.deb",
                    "https://github.com/other/repo/releases/download/"
                    "v1.0.2/zssync_1.0.2_amd64.deb"):
            body = release_body(assets=[{
                "name": "zssync_1.0.2_amd64.deb",
                "browser_download_url": url, "size": 10}])
            self.assertIsNone(self.check(body)["asset"], url)

    def test_download_url_allowlist(self):
        self.assertTrue(upd.is_allowed_download_url(ASSET["url"]))
        self.assertTrue(upd.is_allowed_download_url(
            "https://release-assets.githubusercontent.com/x?sig=1"))
        self.assertFalse(upd.is_allowed_download_url(
            "https://objects.githubusercontent.com.evil.example/x"))
        self.assertFalse(upd.is_allowed_download_url(
            "https://user@github.com/x"))


def fake_downloader(content=DEB_BYTES, exc=None):
    def download(url, dest, timeout, max_bytes, progress=None,
                 cancelled=None):
        if exc is not None:
            raise exc
        if cancelled is not None and cancelled():
            raise upd._UpdateError("cancelled")
        pathlib.Path(dest).write_bytes(content)
        if progress:
            progress(len(content), len(content))
        return len(content)
    return download


class DownloadTest(unittest.TestCase):
    def download(self, asset=None, downloader=None, verifier=None,
                 cancelled=None):
        tmp = tempfile.mkdtemp()
        self.addCleanup(lambda: __import__("shutil").rmtree(
            tmp, ignore_errors=True))
        result = upd.download_update(
            asset or dict(ASSET), tmp,
            downloader=downloader or fake_downloader(),
            verifier=verifier or (lambda p, v: True),
            cancelled=cancelled)
        return result, tmp

    def test_good_download_verified_and_renamed(self):
        result, tmp = self.download()
        self.assertEqual(result["status"], "ok")
        self.assertTrue(os.path.isfile(result["path"]))
        self.assertFalse(os.path.exists(result["path"] + ".part"))
        self.assertEqual(oct(os.stat(tmp).st_mode)[-3:], "700")

    def test_bad_checksum_rejected_and_cleaned(self):
        asset = dict(ASSET, sha256="0" * 64)
        result, tmp = self.download(asset=asset)
        self.assertEqual((result["status"], result["error"]),
                         ("error", "checksum_mismatch"))
        self.assertEqual(os.listdir(tmp), [])

    def test_wrong_package_version_rejected(self):
        result, tmp = self.download(verifier=lambda p, v: False)
        self.assertEqual(result["error"], "package_mismatch")
        self.assertEqual(os.listdir(tmp), [])
        asset = dict(ASSET, name="zssync_1.0.1_amd64.deb")
        result, _ = self.download(asset=asset)
        self.assertEqual(result["error"], "package_mismatch")

    def test_size_mismatch_and_network_error(self):
        result, tmp = self.download(
            downloader=fake_downloader(b"!<arch>\nshort"))
        self.assertEqual(result["error"], "size_mismatch")
        self.assertEqual(os.listdir(tmp), [])
        result, tmp = self.download(
            downloader=fake_downloader(exc=OSError("no route")))
        self.assertEqual(result["error"], "network_error")
        self.assertEqual(os.listdir(tmp), [])

    def test_cancelled_download_cleaned(self):
        result, tmp = self.download(cancelled=lambda: True)
        self.assertEqual(result["error"], "cancelled")
        self.assertEqual(os.listdir(tmp), [])

    def test_verify_package_file_fields(self):
        class Res:
            returncode = 0
            stdout = ("Package: zssync\nVersion: 1.0.2\n"
                      "Architecture: amd64\n")
        seen = {}

        def runner(cmd, **kw):
            seen["cmd"] = cmd
            return Res()
        self.assertTrue(upd.verify_package_file(
            "/tmp/x.deb", "1.0.2", runner=runner,
            which=lambda n: "/usr/bin/" + n))
        self.assertEqual(seen["cmd"][0], "/usr/bin/dpkg-deb")
        self.assertFalse(upd.verify_package_file(
            "/tmp/x.deb", "1.0.1", runner=runner,
            which=lambda n: "/usr/bin/" + n))
        self.assertFalse(upd.verify_package_file(
            "/tmp/x.deb", "1.0.2", runner=runner,
            which=lambda n: None))


class InstallerTest(unittest.TestCase):
    def test_install_command_pkexec_dpkg_only(self):
        cmd = upd.install_command(
            "/tmp/zssync_1.0.2_amd64.deb",
            which=lambda n: "/usr/bin/" + n)
        self.assertEqual(cmd, ["/usr/bin/pkexec", "/usr/bin/dpkg",
                               "-i", "/tmp/zssync_1.0.2_amd64.deb"])
        self.assertIsNone(upd.install_command(
            "/tmp/x.deb", which=lambda n: None))

    def test_launch_installer_detached_and_relaunches(self):
        seen = {}

        def popen(cmd, **kw):
            seen["cmd"], seen["kw"] = cmd, kw
            return object()
        self.assertTrue(upd.launch_installer(
            "/tmp/zssync_1.0.2_amd64.deb", popen=popen,
            which=lambda n: "/usr/bin/" + n))
        script = seen["cmd"][2]
        self.assertIn("pkexec", script)
        self.assertIn("dpkg -i", script)
        self.assertIn("exec zssync", script)
        self.assertNotIn("apt", script)
        self.assertTrue(seen["kw"]["start_new_session"])

    def test_launch_installer_refused_without_pkexec(self):
        self.assertFalse(upd.launch_installer(
            "/tmp/x.deb", popen=lambda *a, **k: object(),
            which=lambda n: None))


class UiWiringTest(unittest.TestCase):
    def test_version_and_bilingual_strings(self):
        self.assertEqual(core.__version__, "1.1.1")
        for lang, install, not_now in (
                ("hu", "Telepítés", "Most nem"),
                ("en", "Install", "Not now")):
            self.assertEqual(core.tr(lang, "update_install"), install)
            self.assertEqual(core.tr(lang, "update_not_now"), not_now)
            self.assertEqual(upd.tr(lang, "update_install"), install)

    def test_install_choice_and_background_download(self):
        for needle in ("_offer_update_install",
                       "_confirm_update_install",
                       "_start_update_install",
                       "download_update",
                       "launch_installer",
                       "update_install_btn",
                       "update_dismiss_btn",
                       "cancel.set"):
            self.assertIn(needle, APP_SRC, needle)
        # Download runs through the worker, never inline in a slot.
        start = APP_SRC.index("def _start_update_install")
        self.assertIn("_run_worker", APP_SRC[start:start + 2500])

    def test_modal_parent_prevents_freeze(self):
        self.assertIn("def modal_parent", APP_SRC)
        self.assertIn("activeModalWidget", APP_SRC)
        # Update result boxes are modal-parented, not main-window.
        check = APP_SRC.index("def check_for_updates")
        segment = APP_SRC[check:check + 6000]
        self.assertIn("modal_parent(self)", segment)
        self.assertNotIn(
            'QMessageBox.information(self, "ZsSync", text)', segment)
        # notify-send never blocks the GUI thread.
        notify = APP_SRC.index("    def notify(self")
        self.assertIn("_run_worker", APP_SRC[notify:notify + 1500])

    def test_about_dialog_scrollable(self):
        about = APP_SRC.index("class AboutDialog")
        segment = APP_SRC[about:about + 3500]
        self.assertIn("QScrollArea", segment)
        self.assertIn("setWidgetResizable(True)", segment)
        self.assertIn("ScrollBarAlwaysOff", segment)
        self.assertIn("setMinimumSize(420, 360)", segment)


if __name__ == "__main__":
    unittest.main()


class SleepRemountRetryTest(unittest.TestCase):
    def test_retry_backoff_and_reason_logging(self):
        self.assertIn("def _mount_with_retry", APP_SRC)
        seg = APP_SRC[APP_SRC.index("def _mount_with_retry"):]
        seg = seg[:3000]
        self.assertIn("attempts=4", seg)
        self.assertIn("time.sleep((2, 5, 10)", seg)
        self.assertIn("unmount_for_sleep", seg)
        self.assertIn("failed: %s", seg)
        # Sleep + auto remount both go through the retry helper,
        # so transient wake failures never notify the user.
        self.assertGreaterEqual(APP_SRC.count("_mount_with_retry("), 3)

    def test_mounted_ids_union_and_logged(self):
        seg = APP_SRC[APP_SRC.index("def _mounted_ids_for_sleep"):]
        seg = seg[:1800]
        self.assertIn("mounted or cached", seg)
        self.assertIn("mounts to stop", seg)

class MainWindowClippingTest(unittest.TestCase):
    def test_main_window_labels_shrink_and_wrap(self):
        self.assertIn("self.summary_label.setMinimumWidth(0)", APP_SRC)
        self.assertIn("self.warn_label, self.update_label", APP_SRC)
        self.assertIn("QSizePolicy.Policy.Ignored", APP_SRC)
