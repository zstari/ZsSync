"""UI tests (offscreen). Skipped entirely when PyQt6 is unavailable.

Fake account/sync managers are injected, so these tests pass whether or
not zssync_accounts / zssync_sync are present, and never touch the real
HOME, the network, or a cloud account.
"""
import os
import subprocess
import sys
import tempfile
import time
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


class FakeAccountManager:
    def __init__(self, home):
        self._accounts = [SimpleNamespace(
            id="drive-1", provider="drive", label="Google Drive",
            remote="zssync-drive-1", mount_point=str(home / "Google Drive"),
            mount_path=home / "Google Drive")]
        self.connected = []

    def accounts(self):
        return list(self._accounts)

    def state(self, account):
        return core.State.MOUNTED

    def about(self, account):
        return {"used": 1000, "total": 2000, "free": 1000}

    def connect_account(self, provider, label, **kwargs):
        self.connected.append((provider, label, kwargs))
        account = SimpleNamespace(
            id=f"{provider}-2", provider=provider, label=label,
            remote=f"zssync-{provider}-2", mount_point=label,
            mount_path=Path(label))
        self._accounts.append(account)
        return account


class FakeSyncStore:
    def list(self):
        return []

    def get(self, folder_id):
        return None

    def remove(self, folder_id):
        pass


@unittest.skipUnless(HAS_PYQT, "PyQt6 not available")
class UiTestCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt_app = QApplication.instance() or QApplication(sys.argv)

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
        self.settings.notifications = True
        self.settings.excludes = list(getattr(core, "DEFAULT_EXCLUDES", ["*.tmp"]))
        self.settings.wizard_done = True
        self.manager = FakeAccountManager(home)
        self.window = app_mod.MainWindow(
            self.paths, self.settings, account_manager=self.manager,
            sync_store=FakeSyncStore())
        self.qt_app.processEvents()

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.qt_app.processEvents()
        self.tmp.cleanup()

    def test_window_has_four_tabs(self):
        self.assertEqual(self.window.tabs.count(), 4)
        titles = [self.window.tabs.tabText(i) for i in range(4)]
        self.assertTrue(all(titles))
        self.assertEqual(self.window.activity_tabs.count(), 2)

    def test_account_list_shows_fake_account(self):
        # 1 account card + the add-service card (1.1.2).
        self.assertEqual(self.window.accounts_list.count(), 2)
        item = self.window.accounts_list.item(0)
        # Item 59: card widget only, no item text drawn behind it.
        self.assertEqual(item.text(), "")
        from PyQt6.QtCore import Qt
        self.assertIn("Google Drive",
                      item.data(Qt.ItemDataRole.UserRole + 3))

    def test_language_switch_relabels(self):
        hu_titles = [self.window.tabs.tabText(i) for i in range(4)]
        self.settings.language = "en"
        self.window.apply_language()
        en_titles = [self.window.tabs.tabText(i) for i in range(4)]
        self.assertNotEqual(hu_titles, en_titles)
        self.assertIn("Accounts", en_titles[0])
        self.settings.language = "hu"
        self.window.apply_language()
        self.assertEqual([self.window.tabs.tabText(i) for i in range(4)], hu_titles)

    def test_settings_dialog_has_notifications_and_excludes(self):
        dialog = app_mod.SettingsDialog(self.window)
        self.assertTrue(dialog.notifications.isChecked())
        self.assertIn("*.tmp", dialog.excludes_edit.toPlainText())
        dialog.close()

    def test_wizard_pages_and_provider_choice(self):
        wizard = app_mod.ConnectWizard(self.window)
        self.assertEqual(len(wizard.pageIds()), 6)
        self.assertEqual(wizard.selected_provider(), "drive")
        wizard.set_provider("mega")
        self.assertEqual(wizard.selected_provider(), "mega")
        wizard._refresh_credentials_page()
        self.assertTrue(wizard.mega_group.isVisibleTo(wizard.credentials_page)
                        or not wizard.oauth_group.isVisibleTo(wizard.credentials_page))
        wizard.set_provider("onedrive")
        self.assertEqual(wizard.selected_provider(), "onedrive")
        wizard.close()

    def test_wizard_shows_own_vs_shared_client(self):
        # 0.5.4: the credentials page always states whether sign-in
        # will use the user's own OAuth client or rclone's shared one.
        wizard = app_mod.ConnectWizard(self.window)
        self.assertEqual(
            wizard.client_mode_label.text(),
            core.tr(wizard.lang, "wizard_client_shared"))
        wizard.client_id.setText("fake-id")
        self.assertEqual(
            wizard.client_mode_label.text(),
            core.tr(wizard.lang, "wizard_client_shared"))
        wizard.client_secret.setText("fake-secret")
        self.assertEqual(
            wizard.client_mode_label.text(),
            core.tr(wizard.lang, "wizard_client_own"))
        wizard.client_id.clear()
        wizard.client_secret.clear()
        self.assertEqual(
            wizard.client_mode_label.text(),
            core.tr(wizard.lang, "wizard_client_shared"))
        wizard.close()

    def test_wizard_connects_via_worker(self):
        wizard = app_mod.ConnectWizard(self.window)
        wizard.set_provider("mega")
        wizard.mega_user.setText("user@example.com")
        wizard.mega_password.setText("secret-password")
        wizard._start_connect()
        deadline = time.time() + 10
        while wizard._worker is not None and wizard._worker.isRunning() \
                and time.time() < deadline:
            self.qt_app.processEvents()
            time.sleep(0.02)
        self.qt_app.processEvents()
        self.assertEqual(len(self.manager.connected), 1)
        provider, _label, kwargs = self.manager.connected[0]
        self.assertEqual(provider, "mega")
        self.assertEqual(kwargs["user"], "user@example.com")
        self.assertTrue(wizard.connect_page.isComplete())
        # Secrets are cleared from the form after connecting.
        self.assertEqual(wizard.mega_password.text(), "")
        wizard.close()

    def test_crypt_dialog_requires_confirmation(self):
        dialog = app_mod.CryptDialog(self.window, self.manager.accounts())
        dialog.password.setText("correct horse battery 42!")
        dialog.password_confirm.setText("correct horse battery 42!")
        self.assertFalse(dialog.create_btn.isEnabled())
        dialog.confirm.setChecked(True)
        self.assertTrue(dialog.create_btn.isEnabled())
        dialog.close()


class CliTestCase(unittest.TestCase):
    def run_cli(self, *args):
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        return subprocess.run(
            [sys.executable, str(PROJECT / "zssync.py"), *args],
            capture_output=True, text=True, timeout=60, env=env)

    def test_version(self):
        result = self.run_cli("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("ZsSync", result.stdout)

    def test_action_without_paths_fails(self):
        result = self.run_cli("--action", "pin")
        self.assertNotEqual(result.returncode, 0)

    def test_unknown_action_fails(self):
        result = self.run_cli("--action", "bogus", "/tmp")
        self.assertNotEqual(result.returncode, 0)


if __name__ == "__main__":
    unittest.main()
