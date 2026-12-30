#!/usr/bin/env python3
"""0.5.7 regressions: items 34-39 (live 0.5.6).

34 thumbnails downloaded whole files (wrong metadata key),
35 Files tab was a raw text list, 36 English Yes/No + wizard over
main window, 37 Files buttons silent, 38 web delete written back,
39 user hicolor index.theme shadowed the system index and broke
other tray icons. Live Nemo/Cinnamon behaviour stays a target
check; everything provable here is proven here.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import zssync_core as core  # noqa: E402
import zssync_accounts as acc  # noqa: E402
import zssync_sync as sync  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
APP_SRC = (ROOT / "zssync_app.py").read_text(encoding="utf-8")


class TestThumbnails34(unittest.TestCase):
    def test_correct_metadata_key_written(self):
        cmds = core.gio_metadata_commands("gio", Path("/tmp/mount"))
        flat = [" ".join(c) for c in cmds]
        self.assertTrue(any("metadata::show-thumbnails false" in f
                            for f in flat), flat)
        self.assertTrue(any("nemo-default-view" in f
                            and "List_View" in f for f in flat))

    def test_emblem_walk_sets_thumbnail_optout_per_folder(self):
        src = (ROOT / "zssync_sync.py").read_text(encoding="utf-8")
        self.assertIn('"metadata::show-thumbnails", "false"', src)
        self.assertIn("OAFIID:Nemo_File_Manager_List_View", src)

    def test_one_click_offer_texts_bilingual(self):
        for lang in ("hu", "en"):
            for key in ("thumb_fix_title", "thumb_fix_text",
                        "thumb_fix_yes", "thumb_fix_no"):
                self.assertNotEqual(core.tr(lang, key), key)
        self.assertIn("_maybe_offer_thumbnail_fix", APP_SRC)
        self.assertIn('"per-folder"', APP_SRC)


class TestFilesTab35And37(unittest.TestCase):
    def test_tree_columns_search_navigation(self):
        for needle in ("QTreeWidget", "files_col_name",
                       "files_col_size", "files_col_modified",
                       "files_col_state", "files_state_cloud",
                       "files_state_synced", "files_state_pinned", "_files_activated",
                       "_files_filter", "_files_up", "_files_home",
                       "itemDoubleClicked"):
            self.assertIn(needle, APP_SRC)

    def test_buttons_give_feedback(self):
        for needle in ("files_refreshing", "files_refreshed",
                       "files_syncing", "files_sync_no_folder",
                       "files_opened", "files_open_failed",
                       "files_status_label"):
            self.assertIn(needle, APP_SRC)
        for lang in ("hu", "en"):
            for key in ("files_col_name", "files_state_cloud",
                        "files_refreshed", "files_sync_no_folder",
                        "files_search", "files_up"):
                self.assertNotEqual(core.tr(lang, key), key)


class TestYesNoAndWizard36(unittest.TestCase):
    def test_no_untranslated_question_boxes(self):
        self.assertNotIn("QMessageBox.question(", APP_SRC)
        self.assertIn("def ask_yes_no(", APP_SRC)
        self.assertEqual(core.tr("hu", "btn_yes"), "Igen")
        self.assertEqual(core.tr("hu", "btn_no"), "Nem")
        self.assertEqual(core.tr("en", "btn_yes"), "Yes")

    def test_wizard_hides_main_window(self):
        self.assertIn("was_visible = self.isVisible()", APP_SRC)
        self.assertIn("self.hide()", APP_SRC)


class TestPoll38(unittest.TestCase):
    def test_fast_poll_and_short_dir_cache(self):
        tuning = core.mount_tuning(core.Settings(), "onedrive")
        self.assertEqual(tuning["poll_seconds"], 30)
        self.assertLessEqual(tuning["dir_cache_minutes"], 5)
        tuning = core.mount_tuning(core.Settings(), "drive")
        self.assertEqual(tuning["poll_seconds"], 30)

    def test_user_longer_interval_respected(self):
        settings = core.Settings(poll_interval_minutes=30)
        tuning = core.mount_tuning(settings, "onedrive")
        self.assertEqual(tuning["poll_seconds"], 1800)

    def test_mount_command_uses_seconds_and_immediate_writeback(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = core.Paths(home=Path(tmp))
            cmd = core.build_mount_command(
                "rclone", paths, core.Settings(), provider="onedrive")
            joined = " ".join(cmd)
            self.assertIn("--poll-interval 30s", joined)
            self.assertIn("--dir-cache-time 5m", joined)
            self.assertIn("--vfs-write-back 0s", joined)
            account = SimpleNamespace(
                id="onedrive-1", provider="onedrive",
                remote="zssync-onedrive-1",
                mount_path=Path(tmp) / "OneDrive")
            cmd = acc.build_account_mount_command(
                "rclone", paths, core.Settings(), account)
            joined = " ".join(cmd)
            self.assertIn("--poll-interval 30s", joined)
            self.assertIn("--vfs-write-back 0s", joined)


class TestHicolor39(unittest.TestCase):
    def test_zssync_index_removed_user_index_kept(self):
        with tempfile.TemporaryDirectory() as tmp:
            hicolor = Path(tmp) / "hicolor"
            hicolor.mkdir(parents=True)
            index = hicolor / "index.theme"
            index.write_text(
                "[Icon Theme]\nName=Hicolor\n"
                "Comment=User icons (ZsSync)\nDirectories=48x48/apps\n")
            (hicolor / "icon-theme.cache").write_bytes(b"stale")
            sync._ensure_hicolor_index(hicolor)
            self.assertFalse(index.exists())
            self.assertFalse((hicolor / "icon-theme.cache").exists())
            # A user's own index is never touched.
            index.write_text("[Icon Theme]\nName=Mine\n")
            sync._ensure_hicolor_index(hicolor)
            self.assertEqual(index.read_text(),
                             "[Icon Theme]\nName=Mine\n")

    def test_no_shadow_index_created_when_system_exists(self):
        if not Path("/usr/share/icons/hicolor/index.theme").is_file():
            self.skipTest("no system hicolor index on this machine")
        with tempfile.TemporaryDirectory() as tmp:
            hicolor = Path(tmp) / "hicolor"
            hicolor.mkdir(parents=True)
            sync._ensure_hicolor_index(hicolor)
            self.assertFalse((hicolor / "index.theme").exists())


try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication, QTreeWidget  # noqa
    HAS_PYQT = True
except Exception:
    HAS_PYQT = False


@unittest.skipUnless(HAS_PYQT, "PyQt6 not available")
class TestFilesTabUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_files_tab_is_tree_with_headers_and_feedback(self):
        import zssync_app as app_mod
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            mount = home / "Google Drive"
            (mount / "Fotók").mkdir(parents=True)
            (mount / "táblázat.xlsx").write_text("x")
            paths = core.Paths(
                home=home, config_dir=home / ".config" / "zssync",
                data_dir=home / ".local" / "share" / "zssync",
                cache_dir=home / ".cache" / "zssync",
                mount_point=mount,
                bookmarks_file=home / "bookmarks",
                autostart_file=home / "autostart.desktop")
            paths.ensure_private_dirs()
            account = SimpleNamespace(
                id="drive-1", provider="drive", label="Google Drive",
                remote="zssync-drive-1", mount_path=mount,
                mount_point=str(mount))

            class Mgr:
                paths = None

                def accounts(self):
                    return [account]

                def state(self, _acc):
                    return core.State.MOUNTED

                def about(self, _acc):
                    return None

            Mgr.paths = paths
            window = app_mod.MainWindow(
                paths, core.Settings(language="hu", wizard_done=True),
                account_manager=Mgr(),
                sync_store=SimpleNamespace(list=lambda: []))
            try:
                window._state_cache["drive-1"] = core.State.MOUNTED
                window._refresh_files_tab(feedback=True)
                for _ in range(100):
                    self.app.processEvents()
                    if not window._files_worker_running:
                        break
                    import time
                    time.sleep(0.02)
                self.assertIsInstance(window.files_tree, QTreeWidget)
                headers = [window.files_tree.headerItem().text(i)
                           for i in range(4)]
                self.assertEqual(headers, ["Név", "Állapot", "Méret",
                                           "Módosítva"])
                names = [window.files_tree.topLevelItem(i).text(0)
                         for i in range(
                             window.files_tree.topLevelItemCount())]
                self.assertIn("Fotók", names)
                self.assertIn("táblázat.xlsx", names)
                self.assertIn("Frissítve",
                              window.files_status_label.text())
                # Account-wide search (1.4.0, debounced) filters
                # without downloading anything.
                window.files_search.setText("fotó")
                window._files_search_timer.stop()
                window._files_search_changed()
                for _ in range(100):
                    self.app.processEvents()
                    if not window._files_worker_running:
                        break
                    import time
                    time.sleep(0.02)
                visible = [window.files_tree.topLevelItem(i).text(0)
                           for i in range(
                               window.files_tree.topLevelItemCount())
                           if not window.files_tree.topLevelItem(
                               i).isHidden()]
                self.assertEqual(visible, ["Fotók"])
                # Sync now with no sync folder: visible feedback.
                window._files_sync_now()
                self.assertIn("nincs szinkronmappa",
                              window.files_status_label.text())
            finally:
                # Let startup workers finish before interpreter exit,
                # otherwise Qt aborts with a running QThread.
                import time
                for _ in range(100):
                    self.app.processEvents()
                    time.sleep(0.02)
                window._quitting = True
                window.close()
                window.deleteLater()
                self.app.processEvents()


if __name__ == "__main__":
    unittest.main()


class TestProviderIcons40(unittest.TestCase):
    def test_provider_icon_names_and_assets(self):
        for provider in ("drive", "onedrive", "mega", "box", "crypt"):
            self.assertEqual(core.provider_icon_name(provider),
                             f"zssync-{provider}")
            self.assertTrue((ROOT / "assets"
                             / f"zssync-{provider}.svg").is_file())
            self.assertTrue((ROOT / "assets"
                             / f"zssync-{provider}-64.png").is_file())
            self.assertIsNotNone(core.find_provider_icon(provider))

    def test_custom_icon_metadata_commands(self):
        cmds = core.gio_metadata_commands(
            "gio", Path("/tmp/mount"), Path("/tmp/icon.png"),
            provider="onedrive")
        flat = [" ".join(c) for c in cmds]
        self.assertTrue(any("metadata::custom-icon file://" in f
                            for f in flat))
        self.assertTrue(any(
            "metadata::custom-icon-name zssync-onedrive" in f
            for f in flat))
