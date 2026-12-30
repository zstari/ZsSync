"""Items 75-79 (1.4.0): network notifications, settings groups,
expanded help, expanded wizard, richer Files view.

Pure helpers always run; Qt parts run offscreen when PyQt6 exists.
No network, no real HOME, no cloud account.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

try:
    from PyQt6.QtWidgets import QApplication
    HAS_PYQT = True
except Exception:
    HAS_PYQT = False

if HAS_PYQT:
    import zssync_core as core
    import zssync_app as app_mod


@unittest.skipUnless(HAS_PYQT, "PyQt6 unavailable")
class TestNetworkNotifier75(unittest.TestCase):
    def test_boot_brief_outage_is_silent(self):
        # Screenshot case: offline at login, back 47 s later.
        n = app_mod.NetworkNotifier(now=0.0)
        self.assertIsNone(n.update(False, 0.0))
        self.assertIsNone(n.update(False, 60.0))
        self.assertIsNone(n.update(True, 107.0))

    def test_sustained_outage_notifies_once_then_back(self):
        n = app_mod.NetworkNotifier(now=0.0)
        self.assertIsNone(n.update(True, 10.0))
        self.assertIsNone(n.update(False, 1000.0))
        self.assertIsNone(n.update(False, 1100.0))
        self.assertEqual(n.update(False, 1200.0), "offline")
        self.assertIsNone(n.update(False, 1300.0))
        self.assertEqual(n.update(True, 1400.0), "back")
        self.assertIsNone(n.update(True, 1500.0))

    def test_wake_grace_suppresses_noise(self):
        n = app_mod.NetworkNotifier(now=0.0)
        n.update(True, 5000.0)
        n.note_wake(5000.0)
        self.assertIsNone(n.update(False, 5060.0))
        self.assertIsNone(n.update(True, 5120.0))

    def test_still_offline_after_boot_grace_notifies(self):
        n = app_mod.NetworkNotifier(now=0.0)
        self.assertIsNone(n.update(False, 0.0))
        self.assertIsNone(n.update(False, 120.0))
        self.assertEqual(n.update(False, 240.0), "offline")


@unittest.skipUnless(HAS_PYQT, "PyQt6 unavailable")
class TestFilesHelpers79(unittest.TestCase):
    def test_validate_new_name(self):
        self.assertTrue(app_mod.validate_new_name("report.pdf"))
        for bad in ("", "  ", "a/b", ".", ".."):
            self.assertFalse(app_mod.validate_new_name(bad), bad)

    def test_breadcrumb_parts(self):
        self.assertEqual(app_mod.breadcrumb_parts(""),
                         [("", "")])
        self.assertEqual(
            app_mod.breadcrumb_parts("Docs/2026"),
            [("", ""), ("Docs", "Docs"), ("2026", "Docs/2026")])

    def test_filter_modes(self):
        pinned = ("a.txt", "a.txt", False, 1, 0, True, True)
        cloud = ("b.txt", "b.txt", False, 1, 0, False, False)
        folder = ("Docs", "Docs", True, 0, 0, False, False)
        self.assertTrue(app_mod.files_row_matches(pinned, "pinned"))
        self.assertFalse(app_mod.files_row_matches(cloud, "pinned"))
        self.assertTrue(app_mod.files_row_matches(cloud, "cloud"))
        self.assertFalse(app_mod.files_row_matches(pinned, "cloud"))
        self.assertTrue(app_mod.files_row_matches(folder, "folders"))
        self.assertTrue(app_mod.files_row_matches(cloud, "files"))
        self.assertTrue(app_mod.files_row_matches(folder, "all"))

    def test_account_search_metadata_only_bounded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "Docs").mkdir()
            (root / "Docs" / "report.pdf").write_bytes(b"x" * 10)
            (root / "Docs" / "photo.jpg").write_bytes(b"y")
            (root / "report-notes.txt").write_bytes(b"z")
            rows = app_mod.search_account_rows(root, "report")
            rels = [row[1] for row in rows]
            self.assertEqual(
                rels, ["Docs/report.pdf", "report-notes.txt"])
            self.assertEqual(
                app_mod.search_account_rows(root, "nothing"), [])
            self.assertEqual(app_mod.search_account_rows(root, ""), [])


@unittest.skipUnless(HAS_PYQT, "PyQt6 unavailable")
class TestTexts140(unittest.TestCase):
    def test_new_keys_bilingual(self):
        keys = [
            "set_group_general_desc", "set_advanced_toggle",
            "wizard_welcome_title", "wizard_welcome_body",
            "wizard_provider_desc_drive", "wizard_provider_desc_nas",
            "wizard_signin_steps_oauth", "wizard_space_title",
            "wizard_summary_body", "help_sec_first_title",
            "help_sec_google_body", "help_sec_faq_body",
            "files_search_account", "files_filter_pinned",
            "files_delete_confirm", "files_drop_hint",
            "files_rename_pinned",
        ]
        for lang in ("hu", "en"):
            for key in keys:
                self.assertNotEqual(app_mod.t(lang, key), key,
                                    (lang, key))

    def test_help_sections_expanded_and_searchable_keys(self):
        titles = [title for title, _body in app_mod.HELP_SECTIONS]
        for expected in ("help_sec_first_title",
                         "help_sec_google_title",
                         "help_sec_onedrive_title",
                         "help_sec_mega_title", "help_sec_box_title",
                         "help_sec_faq_title"):
            self.assertIn(expected, titles)

    def test_version(self):
        self.assertEqual(core.__version__, "1.4.0")


@unittest.skipUnless(HAS_PYQT, "PyQt6 unavailable")
class TestWizardSettingsHelpUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        home = Path(self.tmp.name)
        self.paths = core.Paths(
            home=home,
            config_dir=home / ".config" / "zssync",
            data_dir=home / ".local" / "share" / "zssync",
            cache_dir=home / ".cache" / "zssync",
            mount_point=home / "Google Drive",
            bookmarks_file=home / ".config" / "gtk-3.0" / "bookmarks",
            autostart_file=home / ".config" / "autostart" / "zssync.desktop",
        )
        self.paths.ensure_private_dirs()
        self.settings = core.Settings(language="hu")
        self.settings.wizard_done = True

        class FakeManager:
            def accounts(self):
                return []

            def state(self, account):
                return core.State.CONNECTED

        class FakeStore:
            def list(self):
                return []

        self.window = app_mod.MainWindow(
            self.paths, self.settings, account_manager=FakeManager(),
            sync_store=FakeStore())
        self.app.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.app.processEvents()
        self.tmp.cleanup()

    def test_wizard_pages_and_descriptions(self):
        wizard = app_mod.ConnectWizard(self.window)
        self.assertEqual(len(wizard.pageIds()), 6)
        self.assertIs(wizard.page(wizard.pageIds()[0]),
                      wizard.welcome_page)
        self.assertIs(wizard.page(wizard.pageIds()[-1]),
                      wizard.done_page)
        for provider in app_mod.PROVIDER_IDS:
            self.assertTrue(
                wizard.provider_desc_labels[provider].text())
        wizard.set_provider("mega")
        wizard._refresh_credentials_page()
        self.assertIn("MEGA", wizard.signin_steps.text())
        wizard.set_provider("nas")
        wizard._refresh_credentials_page()
        self.assertIn("NAS", wizard.signin_steps.text())
        wizard.space_gb.setValue(2.0)
        wizard._refresh_summary()
        self.assertIn("2 GB", wizard.done_label.text())
        wizard.close()

    def test_settings_advanced_collapsed(self):
        dialog = app_mod.SettingsDialog(self.window)
        self.assertFalse(dialog.advanced_toggle.isChecked())
        self.assertFalse(
            dialog.advanced_container.isVisibleTo(dialog))
        dialog.advanced_toggle.setChecked(True)
        self.assertTrue(
            dialog.advanced_container.isVisibleTo(dialog))
        dialog.close()

    def test_help_dialog_sections(self):
        dialog = app_mod.HelpDialog(self.window)
        self.assertGreaterEqual(len(dialog.section_cards), 20)
        dialog._filter_sections("MEGA")
        visible = [card for card, _t, _b in dialog.section_cards
                   if card.isVisibleTo(dialog)]
        self.assertTrue(visible)
        dialog.close()

    def test_files_view_widgets(self):
        from PyQt6.QtWidgets import QAbstractItemView
        window = self.window
        self.assertEqual(
            window.files_tree.selectionMode(),
            QAbstractItemView.SelectionMode.ExtendedSelection)
        self.assertEqual(window.files_filter_combo.count(), 5)
        window._files_rel = "Docs/2026"
        window._files_breadcrumb_rebuild()
        labels = []
        for i in range(window.files_breadcrumb_layout.count()):
            widget = window.files_breadcrumb_layout.itemAt(i).widget()
            if widget is not None and hasattr(widget, "text"):
                labels.append(widget.text())
        self.assertIn("Docs", labels)
        self.assertIn("2026", labels)


if __name__ == "__main__":
    unittest.main()
