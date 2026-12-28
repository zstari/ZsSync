"""0.5.2 regression tests: bundled rclone, readable type, no clipping,
sign-in error details, ZsSync display name, visible language switch.

Background (the first target-machine test, 2026-12-23): Mint's
system rclone v1.60.1 silently broke Google sign-in before the
browser even opened; letters were far too small (Qt ignores
Cinnamon's 1.2 text scaling); buttons/text clipped at the window
edge; the failure showed only a generic message.
"""
import hashlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

import zssync_accounts as acc  # noqa: E402
import zssync_core as core  # noqa: E402

try:
    from PyQt6.QtWidgets import QApplication
    HAS_PYQT = True
except Exception:
    HAS_PYQT = False

if HAS_PYQT:
    import zssync_app as app_mod


def make_paths(root: Path) -> core.Paths:
    return core.Paths(
        home=root,
        config_dir=root / ".config" / "zssync",
        data_dir=root / ".local" / "share" / "zssync",
        cache_dir=root / ".cache" / "zssync",
        mount_point=root / "Google Drive",
        bookmarks_file=root / ".config" / "gtk-3.0" / "bookmarks",
        autostart_file=root / ".config" / "autostart" / "zssync.desktop",
    )


class TestBundledRclone(unittest.TestCase):
    def test_bundled_binary_present_executable_checksum_recorded(self):
        bundled = core.bundled_rclone_path()
        self.assertTrue(bundled.is_file(), bundled)
        self.assertTrue(os.access(bundled, os.X_OK))
        digest = hashlib.sha256(bundled.read_bytes()).hexdigest()
        sums = (bundled.parent / "SHA256SUMS").read_text(encoding="utf-8")
        self.assertIn(digest, sums)
        self.assertIn("76e009a1d5d9325eeec3f9e0f6140c48f7b06a8cc66cec4"
                      "d8ce8f1024ffa6c31", sums)  # official zip SHA256
        licence = (bundled.parent / "LICENSE").read_text(encoding="utf-8")
        self.assertIn("Permission is hereby granted", licence)
        version_txt = (bundled.parent / "VERSION.txt").read_text(
            encoding="utf-8")
        self.assertIn(core.BUNDLED_RCLONE_VERSION, version_txt)
        self.assertIn("downloads.rclone.org", version_txt)

    def test_find_binary_prefers_bundled_over_system(self):
        with mock.patch.object(core.shutil, "which",
                               side_effect=lambda n: f"/usr/bin/{n}"):
            self.assertEqual(core.find_binary("rclone"),
                             str(core.bundled_rclone_path()))
            self.assertEqual(core.find_binary("gio"), "/usr/bin/gio")

    def test_parse_and_check_version(self):
        self.assertEqual(
            core.parse_rclone_version("rclone v1.60.1-DEV\n- os: linux"),
            (1, 60, 1))
        self.assertEqual(
            core.parse_rclone_version("rclone v1.76.1"), (1, 76, 1))
        self.assertIsNone(core.parse_rclone_version("no version here"))

        def old_runner(cmd, input_text=None, timeout=None):
            return core.Result(0, "rclone v1.60.1-DEV\n", "")

        with self.assertRaises(core.ZsSyncError) as ctx:
            core.check_rclone_version("/usr/bin/rclone", old_runner)
        self.assertEqual(ctx.exception.key, "err_rclone_too_old")
        self.assertEqual(ctx.exception.fmt["version"], "1.60.1")
        # The message exists, understandably, in both languages.
        for lang in ("hu", "en"):
            text = core.tr(lang, "err_rclone_too_old").format(
                **ctx.exception.fmt)
            self.assertIn("1.60.1", text)
            self.assertNotIn("{", text)

        def new_runner(cmd, input_text=None, timeout=None):
            return core.Result(0, "rclone v1.76.1\n", "")

        self.assertEqual(
            core.check_rclone_version("/x/rclone", new_runner), "1.76.1")

    def test_resolve_refuses_old_system_rclone(self):
        # The exact Mint failure: only an ancient system rclone exists.
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "rclone"
            fake.write_text("#!/bin/sh\necho 'rclone v1.60.1-DEV'\n")
            fake.chmod(0o755)
            owner = object.__new__(type("Owner", (), {}))
            with self.assertRaises(core.ZsSyncError) as ctx:
                core.resolve_rclone_bin(lambda n: str(fake),
                                        core._default_runner, owner)
            self.assertEqual(ctx.exception.key, "err_rclone_too_old")

    def test_missing_rclone_error_is_bilingual_and_honest(self):
        for lang in ("hu", "en"):
            text = core.tr(lang, "err_rclone_missing")
            self.assertIn("ZsSync", text)
            self.assertNotIn("prototype", text.lower())

    def test_connect_failure_carries_redacted_detail(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = make_paths(Path(tmp))
            paths.ensure_private_dirs()

            def runner(cmd, input_text=None, timeout=None):
                return core.Result(
                    1, "No remotes found, make a new one?\n"
                       "token = ya29.SECRETVALUE\n", "")

            mgr = acc.AccountManager(
                paths, core.Settings(language="en"), runner=runner,
                which=lambda name: f"/usr/bin/{name}",
                mounts_text=lambda: "")
            with self.assertRaises(core.ZsSyncError) as ctx:
                mgr.connect_account("drive", "Google Drive")
            self.assertEqual(ctx.exception.key, "err_connect_failed")
            detail = ctx.exception.fmt.get("detail", "")
            self.assertIn("No remotes found", detail)
            self.assertNotIn("SECRETVALUE", detail)


class TestDisplayName(unittest.TestCase):
    def test_visible_name_is_zssync_everywhere(self):
        self.assertEqual(core.APP_NAME, "ZsSync")
        for lang in ("hu", "en"):
            self.assertEqual(core.tr(lang, "window_title2"), "ZsSync")
            self.assertTrue(
                core.tr(lang, "wizard_title").startswith("ZsSync"))
            self.assertTrue(
                core.tr(lang, "settings_title").startswith("ZsSync"))
        for name in ("install.sh", "packaging/build_deb.sh"):
            text = (PROJECT / name).read_text(encoding="utf-8")
            self.assertIn("Name=ZsSync", text, name)
            self.assertNotIn("\nName=zssync", text, name)
        deb = (PROJECT / "packaging" / "build_deb.sh").read_text(
            encoding="utf-8")
        self.assertIn("Description: ZsSync", deb)
        self.assertIn("Architecture: amd64", deb)
        depends = [ln for ln in deb.splitlines()
                   if ln.startswith("Depends:")][0]
        self.assertNotIn("rclone", depends)


@unittest.skipUnless(HAS_PYQT, "PyQt6 not available")
class TestReadableUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt_app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.paths = make_paths(Path(self.tmp.name))
        self.paths.ensure_private_dirs()
        self.settings = core.Settings(language="en")
        self.settings.wizard_done = True

    def _window(self):
        window = app_mod.MainWindow(self.paths, self.settings,
                                    account_manager=None, sync_store=None)
        self.addCleanup(window.close)
        return window

    def test_font_follows_desktop_text_scale_with_floor(self):
        with mock.patch.dict(os.environ, {"ZSSYNC_FONT_SCALE": "1.2"}):
            self.assertAlmostEqual(app_mod.system_text_scale(), 1.2)
            font = app_mod.apply_system_font(self.qt_app)
            # 11pt floor x 1.2 desktop scale (a 1.2 Mint setting).
            self.assertGreaterEqual(font.pointSizeF(), 13.0)
        with mock.patch.dict(os.environ, {"ZSSYNC_FONT_SCALE": "1.0"}):
            font = app_mod.apply_system_font(self.qt_app)
            self.assertGreaterEqual(font.pointSizeF(), 11.0)
        with mock.patch.dict(os.environ, {"ZSSYNC_FONT_SCALE": "bogus"}):
            self.assertGreaterEqual(app_mod.system_text_scale(), 0.8)

    def test_windows_fit_and_do_not_clip(self):
        # Isolate from the font-scale test above: measure at 1.0
        # with an empty font cache, at the window minimum width.
        import tempfile
        with tempfile.TemporaryDirectory() as data_home:
            with mock.patch.dict(
                    os.environ,
                    {"ZSSYNC_FONT_SCALE": "1.0",
                     "XDG_DATA_HOME": data_home}):
                app_mod.apply_system_font(self.qt_app)
                window = self._window()
                window.resize(800, 600)
        window.show()
        for _ in range(20):
            self.qt_app.processEvents()
            import time
            time.sleep(0.02)
        avail = self.qt_app.primaryScreen().availableGeometry()
        self.assertLessEqual(window.width(), avail.width())
        self.assertLessEqual(window.height(), avail.height())
        self.assertGreaterEqual(window.minimumWidth(), 700)
        # Button column keeps room for the longest label.
        for btn in (window.add_account_btn, window.remove_account_btn):
            self.assertGreaterEqual(btn.width() + 2,
                                    btn.sizeHint().width() - 2)
        wizard = app_mod.ConnectWizard(window)
        self.addCleanup(wizard.close)
        self.assertTrue(wizard.isModal())
        self.assertGreaterEqual(wizard.minimumWidth(), 600)
        wizard.show()
        self.qt_app.processEvents()
        self.assertLessEqual(wizard.width(), avail.width())
        self.assertLessEqual(wizard.height(), avail.height())
        # Wizard title carries the display name.
        self.assertTrue(wizard.windowTitle().startswith("ZsSync"))

    def test_wizard_failure_shows_details_button(self):
        window = self._window()
        wizard = app_mod.ConnectWizard(window)
        self.addCleanup(wizard.close)
        wizard.show()
        wizard._connect_failed(
            "err_connect_failed",
            {"detail": "No remotes found, make a new one?"})
        self.qt_app.processEvents()
        self.assertFalse(wizard.details_btn.isHidden())
        self.assertIn("No remotes found",
                      wizard.details_text.toPlainText())
        self.assertTrue(wizard.details_text.isHidden())
        wizard.details_btn.click()
        self.assertFalse(wizard.details_text.isHidden())
        self.assertEqual(wizard.details_btn.text(),
                         core.tr("en", "btn_details"))

    def test_language_switch_visible_and_works(self):
        window = self._window()
        dialog = app_mod.SettingsDialog(window)
        self.addCleanup(dialog.close)
        values = [dialog.language.itemData(i)
                  for i in range(dialog.language.count())]
        self.assertEqual(values, ["auto", "hu", "en"])
        self.assertEqual(dialog.language.itemText(1), "Magyar")
        # Switching to Hungarian retranslates the main window.
        self.settings.language = "hu"
        window.apply_language()
        self.assertEqual(window.tabs.tabText(0),
                         core.tr("hu", "tab_accounts"))
        self.assertEqual(window.windowTitle(), "ZsSync")


if __name__ == "__main__":
    unittest.main()
