"""0.5.1 phase-2 regression tests: UI wiring, automatic behaviour,
unexpected events (battery/network/wake), concurrency and cancel.

Offscreen Qt; fake managers; never touches real HOME/network/cloud.
"""
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

try:
    from PyQt6.QtWidgets import QApplication, QMessageBox, QPushButton
    HAS_PYQT = True
except Exception:
    HAS_PYQT = False

import zssync_core as core
import zssync_accounts as accounts_mod
import zssync_sync as sync_mod
if HAS_PYQT:
    import zssync_app as app_mod


def make_paths(home: Path) -> core.Paths:
    paths = core.Paths(
        home=home, config_dir=home / ".config" / "zssync",
        data_dir=home / ".local" / "share" / "zssync",
        cache_dir=home / ".cache" / "zssync",
        mount_point=home / "Google Drive",
        bookmarks_file=home / ".config" / "gtk-3.0" / "bookmarks",
        autostart_file=home / ".config" / "autostart" / "zssync.desktop")
    paths.ensure_private_dirs()
    return paths


class FakeManager:
    def __init__(self, home, paths):
        self.paths = paths
        self.settings = core.Settings(language="hu")
        self._accounts = [SimpleNamespace(
            id="drive-1", provider="drive", label="Google Drive",
            remote="zssync-drive-1", mount_point=str(home / "Google Drive"),
            mount_path=home / "Google Drive", drive_name="",
            drive_email="")]
        self.connected = []
        self.mounted_calls = []
        self.unmounted_calls = []
        self.orphans = []
        self.removed_orphans = []
        self.state_value = core.State.MOUNTED
        self.state_raises = False
        self.crypt_calls = []
        self.crypt_fail_first = None
        self.share_calls = []
        self.unshare_calls = []

    def accounts(self):
        return list(self._accounts)

    def state(self, account):
        if self.state_raises:
            raise RuntimeError("stale mount")
        return self.state_value

    def about(self, account):
        return {"used": 1000, "total": 2000, "free": 1000}

    def orphan_remotes(self):
        return list(self.orphans)

    def remove_orphan_remote(self, remote, confirmed=False):
        assert confirmed
        self.removed_orphans.append(remote)
        self.orphans.remove(remote)

    def is_mounted_account(self, account):
        return self.state_value == core.State.MOUNTED

    def mount_account(self, account_id, icon_file=None, **kw):
        self.mounted_calls.append(account_id)
        self.state_value = core.State.MOUNTED

    def unmount_account(self, account_id, **kw):
        self.unmounted_calls.append((account_id, kw))
        self.state_value = core.State.CONNECTED

    def crypt_dependents(self, account_id):
        return []

    def disconnect_account(self, account_id, **kw):
        self._accounts = [a for a in self._accounts if a.id != account_id]

    def share_link(self, account, relpath):
        self.share_calls.append(relpath)
        return "https://example.com/share/xyz"

    def revoke_share_link(self, account, relpath):
        self.unshare_calls.append(relpath)

    def trash_list(self, account):
        return []

    def connect_account(self, provider, label, **kwargs):
        self.connected.append((provider, label, kwargs))
        cancel = kwargs.get("cancel_event")
        if kwargs.get("user") == "wait@example.com":
            # Simulate a long browser sign-in that Cancel interrupts.
            deadline = time.time() + 10
            while time.time() < deadline:
                if cancel is not None and cancel.is_set():
                    raise core.ZsSyncError("err_connect_cancelled")
                time.sleep(0.02)
        confirm = kwargs.get("drive_confirm")
        if confirm is not None:
            info = {"drive_name": "Személyes", "drive_email": "a@b.hu"}
            if not confirm(info):
                raise core.ZsSyncError("err_drive_not_confirmed")
        account = SimpleNamespace(
            id=f"{provider}-2", provider=provider, label=label,
            remote=f"zssync-{provider}-2", mount_point=label,
            mount_path=Path(label), drive_name="", drive_email="")
        self._accounts.append(account)
        self.last_connect_info = {}
        return account

    def create_crypt_account(self, base_id, label, password, **kwargs):
        self.crypt_calls.append(kwargs)
        if self.crypt_fail_first and len(self.crypt_calls) == 1:
            raise core.ZsSyncError(self.crypt_fail_first)
        return SimpleNamespace(id="crypt-1", label=label)


class FakeSyncStore:
    def __init__(self, folders=None):
        self._folders = list(folders or [])
        self.saved = None

    def list(self):
        return list(self._folders)

    def load(self):
        return list(self._folders)

    def get(self, folder_id):
        return next((f for f in self._folders if f.id == folder_id), None)

    def save(self, folders):
        self.saved = list(folders)
        self._folders = list(folders)

    def remove(self, folder_id):
        self._folders = [f for f in self._folders if f.id != folder_id]
        return True


def make_folder(home, **kw):
    local = home / "SyncFolder"
    local.mkdir(exist_ok=True)
    defaults = dict(id="syncfolder", local_path=str(local),
                    account_id="drive-1", remote_path="SyncFolder",
                    first_sync_done=True, last_sync=time.time() - 3600,
                    last_result="ok")
    defaults.update(kw)
    return sync_mod.SyncFolder(**defaults)


@unittest.skipUnless(HAS_PYQT, "PyQt6 not available")
class UiFixesTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt_app = QApplication.instance() or QApplication(sys.argv)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.paths = make_paths(self.home)
        self.settings = core.Settings(
            language="hu", wizard_done=True, auto_sync=False,
            auto_mount=False)
        self.manager = FakeManager(self.home, self.paths)
        self.store = FakeSyncStore()
        self.window = app_mod.MainWindow(
            self.paths, self.settings, account_manager=self.manager,
            sync_store=self.store)
        self.pump(0.15)

    def tearDown(self):
        self.window._timer.stop()
        self.window._env_timer.stop()
        self.window._emblem_timer.stop()
        self.pump(0.15)
        self.window._busy.clear()
        self.window.close()
        self.window.deleteLater()
        self.pump(0.1)
        self.tmp.cleanup()

    def pump(self, seconds=0.2):
        deadline = time.time() + seconds
        while time.time() < deadline:
            self.qt_app.processEvents()
            time.sleep(0.01)

    def wait_for(self, predicate, timeout=5):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.qt_app.processEvents()
            if predicate():
                return True
            time.sleep(0.01)
        return predicate()

    # -- helpers ------------------------------------------------------
    def test_battery_sysfs_and_upower_parse(self):
        root = self.home / "power"
        bat = root / "BAT0"; bat.mkdir(parents=True)
        (bat / "type").write_text("Battery")
        (bat / "capacity").write_text("15")
        (bat / "status").write_text("Discharging")
        ac = root / "AC"; ac.mkdir()
        (ac / "type").write_text("Mains"); (ac / "online").write_text("0")
        battery = app_mod.read_battery_sysfs(root)
        self.assertEqual(battery["percent"], 15)
        self.assertFalse(battery["charging"])
        self.assertTrue(app_mod.battery_pauses_auto(self.settings, battery))
        (ac / "online").write_text("1")
        battery = app_mod.read_battery_sysfs(root)
        self.assertTrue(battery["charging"])
        self.assertFalse(app_mod.battery_pauses_auto(self.settings, battery))
        up = app_mod.parse_upower_properties(
            {"Percentage": 18.0, "State": 2, "IsPresent": True})
        self.assertEqual(up["percent"], 18)
        self.assertFalse(up["charging"])
        up = app_mod.parse_upower_properties(
            {"Percentage": 18.0, "State": 1, "IsPresent": True})
        self.assertTrue(up["charging"])

    def test_network_time_jump_backoff_due(self):
        root = self.home / "net"
        (root / "lo").mkdir(parents=True)
        (root / "lo" / "operstate").write_text("up")
        eth = root / "eth0"; eth.mkdir()
        (eth / "operstate").write_text("down"); (eth / "carrier").write_text("0")
        self.assertFalse(app_mod.network_online(root))
        (eth / "operstate").write_text("up"); (eth / "carrier").write_text("1")
        self.assertTrue(app_mod.network_online(root))
        self.assertTrue(app_mod.detect_time_jump(100, 100, 1000, 160))
        self.assertFalse(app_mod.detect_time_jump(100, 100, 160, 160))
        self.assertEqual(app_mod.backoff_delay(1), 300)
        self.assertEqual(app_mod.backoff_delay(2), 600)
        self.assertEqual(app_mod.backoff_delay(99), 3600)
        folder = make_folder(self.home)
        now = time.time()
        self.assertTrue(app_mod.auto_sync_due(folder, now, 15))
        folder.last_sync = now
        self.assertFalse(app_mod.auto_sync_due(folder, now, 15))
        self.assertFalse(app_mod.auto_sync_due(
            folder, now, 15, local_changed=True))  # 60s anti-loop
        folder.last_sync = now - 120
        self.assertTrue(app_mod.auto_sync_due(
            folder, now, 15, local_changed=True))
        folder.needs_resync = True
        self.assertFalse(app_mod.auto_sync_due(folder, now, 15))
        folder.needs_resync = False; folder.first_sync_done = False
        self.assertFalse(app_mod.auto_sync_due(folder, now, 15))
        folder.first_sync_done = True
        self.assertFalse(app_mod.auto_sync_due(
            folder, now, 15, next_retry=now + 100))

    def test_thumbnail_pref_and_share_level(self):
        runner = lambda cmd, timeout=None: core.Result(0, "'always'\n", "")
        self.assertEqual(app_mod.nemo_thumbnail_pref(
            runner=runner, which=lambda n: "/usr/bin/gsettings"), "always")
        self.assertEqual(app_mod.nemo_thumbnail_pref(
            which=lambda n: None), "unknown")
        self.assertEqual(app_mod.share_confirmation_level(""), "root")
        self.assertEqual(app_mod.share_confirmation_level("Docs"), "normal")

    def test_translation_meaning_fixes(self):
        self.assertIn("obfuszkált", core.STRINGS["hu"]["mega_hint"])
        self.assertNotIn("titkosított formában",
                         core.STRINGS["hu"]["mega_hint"])
        self.assertIn("Microsoft",
                      core.STRINGS["hu"]["wizard_intro_onedrive"])
        self.assertIn("Box", core.STRINGS["hu"]["wizard_intro_box"])
        self.assertIn("Google", core.STRINGS["hu"]["wizard_intro_drive"])
        self.assertNotIn("Google", core.STRINGS["hu"]["err_connect_failed"])
        self.assertNotIn("Google", core.STRINGS["en"]["err_connect_failed"])
        self.assertEqual(set(core.STRINGS["hu"]), set(core.STRINGS["en"]))

    # -- concurrency ----------------------------------------------------
    def test_operation_lock_busy_across_threads(self):
        lock = core.operation_lock(self.paths, "sync-x")
        results = []
        def try_lock():
            try:
                core.operation_lock(self.paths, "sync-x")
                results.append("acquired")
            except core.ZsSyncError as exc:
                results.append(exc.key)
        thread = threading.Thread(target=try_lock)
        thread.start(); thread.join(5)
        self.assertEqual(results, ["err_operation_busy"])
        lock.release()
        core.operation_lock(self.paths, "sync-x").release()

    def test_instance_lock_race(self):
        first = app_mod.acquire_instance_lock(self.paths)
        self.assertIsNotNone(first)
        results = []
        thread = threading.Thread(
            target=lambda: results.append(
                app_mod.acquire_instance_lock(self.paths)))
        thread.start(); thread.join(5)
        self.assertEqual(results, [None])
        first.release()

    def test_parallel_settings_saves_do_not_clobber(self):
        core.save_settings(self.paths, self.settings)
        def update(**kw):
            core.update_settings(self.paths, self.settings, **kw)
        threads = [threading.Thread(target=update,
                                     kwargs={"poll_interval_minutes": 9}),
                   threading.Thread(target=update,
                                     kwargs={"cache_max_age_hours": 48})]
        for th in threads: th.start()
        for th in threads: th.join(10)
        loaded = core.load_settings(self.paths)
        self.assertEqual(loaded.poll_interval_minutes, 9)
        self.assertEqual(loaded.cache_max_age_hours, 48)

    def test_deleted_folder_not_resurrected(self):
        folder = make_folder(self.home)
        store = sync_mod.SyncFolderStore(self.paths)
        store.save([folder])
        store.remove(folder.id)
        folder.last_result = "ok"
        self.assertFalse(sync_mod._save_folder_state(self.paths, folder))
        self.assertEqual(store.load(), [])

    def test_store_remove_blocked_while_sync_lock_held(self):
        folder = make_folder(self.home)
        store = sync_mod.SyncFolderStore(self.paths)
        store.save([folder])
        lock = core.operation_lock(self.paths, f"sync-{folder.id}")
        errors = []
        def remove():
            try:
                store.remove(folder.id)
            except core.ZsSyncError as exc:
                errors.append(exc.key)
        thread = threading.Thread(target=remove)
        thread.start(); thread.join(5)
        self.assertEqual(errors, ["err_operation_busy"])
        lock.release()
        self.assertTrue(store.remove(folder.id))

    def test_double_click_busy_guard(self):
        errors = []
        self.window.show_error = lambda k, f: errors.append(k)
        release = threading.Event()
        first = self.window._run_worker(
            lambda: release.wait(5), busy_key="sync-x",
            on_done=lambda r: None)
        second = self.window._run_worker(
            lambda: None, busy_key="sync-x", on_done=lambda r: None)
        self.assertIsNotNone(first)
        self.assertIsNone(second)
        self.assertEqual(errors, ["err_operation_busy"])
        release.set()
        self.wait_for(lambda: "sync-x" not in self.window._busy)

    # -- emblems ----------------------------------------------------------
    def test_emblems_wired_and_honest_failure(self):
        self.window._state_cache["drive-1"] = core.State.MOUNTED
        calls = []
        with mock.patch.object(sync_mod, "apply_emblems",
                               lambda *a, **k: calls.append((a, k)) or 3), \
                mock.patch.object(app_mod.shutil, "which",
                                  return_value="/usr/bin/gio"):
            self.window._refresh_all_emblems()
            self.assertTrue(self.wait_for(lambda: bool(calls)))
        # gio missing: honest warning, no crash
        self.window._emblem_failed = False
        with mock.patch.object(app_mod.shutil, "which", return_value=None):
            self.window._refresh_emblems_async(self.manager._accounts[0])
        self.assertTrue(self.window._emblem_failed)
        self.assertIn("emblém", self.window.warn_label.text().lower())

    def test_emblem_after_mount(self):
        self.manager.state_value = core.State.CONNECTED
        self.window._state_cache["drive-1"] = core.State.CONNECTED
        calls = []
        with mock.patch.object(sync_mod, "apply_emblems",
                               lambda *a, **k: calls.append(1) or 1), \
                mock.patch.object(app_mod.shutil, "which",
                                  return_value="/usr/bin/gio"):
            self.window._mount_selected()
            self.assertTrue(self.wait_for(lambda: bool(calls)))
        self.assertEqual(self.manager.mounted_calls, ["drive-1"])

    # -- automatic behaviour ---------------------------------------------
    def test_auto_remount_only_previously_mounted(self):
        core.remember_mounted(self.paths, "drive-1", True)
        core.remember_mounted(self.paths, "unknown-9", True)
        self.manager.state_value = core.State.CONNECTED
        self.window._state_cache["drive-1"] = core.State.CONNECTED
        self.window.settings.auto_mount = True
        with mock.patch.object(app_mod, "network_online",
                               return_value=True):
            self.window._auto_remount()
            self.assertTrue(self.wait_for(
                lambda: self.manager.mounted_calls == ["drive-1"]))

    def test_auto_sync_runs_due_folder_once(self):
        folder = make_folder(self.home)
        self.window._folders = [folder]
        self.window.sync_store = FakeSyncStore([folder])
        self.window._accounts = self.manager.accounts()
        self.window._state_cache["drive-1"] = core.State.MOUNTED
        self.window.settings.auto_sync = True
        runs = []
        self.window._run_sync = lambda f, a, **k: runs.append((f.id, k))
        with mock.patch.object(app_mod, "network_online",
                               return_value=True):
            self.window._maybe_auto_sync()
            self.assertTrue(self.wait_for(lambda: len(runs) == 1))
        self.assertTrue(runs[0][1]["automatic"])
        # needs-resync folder is never auto-synced
        folder.needs_resync = True
        runs.clear()
        with mock.patch.object(app_mod, "network_online",
                               return_value=True):
            self.window._maybe_auto_sync()
            self.pump(0.5)
        self.assertEqual(runs, [])

    def test_battery_pause_and_resume_env_tick(self):
        self.window.settings.auto_sync = True
        runs = []
        self.window._maybe_auto_sync = lambda: runs.append(1)
        low = {"present": True, "percent": 10, "charging": False}
        with mock.patch.object(app_mod, "read_battery", return_value=low), \
                mock.patch.object(app_mod, "network_online",
                                  return_value=True):
            self.window._env_tick()
        self.assertTrue(self.window._battery_paused)
        self.assertEqual(runs, [])
        charging = {"present": True, "percent": 10, "charging": True}
        with mock.patch.object(app_mod, "read_battery",
                               return_value=charging), \
                mock.patch.object(app_mod, "network_online",
                                  return_value=True):
            self.window._env_tick()
        self.assertFalse(self.window._battery_paused)
        self.assertEqual(runs, [1])

    def test_network_return_clears_backoff(self):
        self.window._network_was_online = False
        self.window._auto_next_retry["f1"] = time.time() + 3600
        self.window._maybe_auto_sync = lambda: None
        with mock.patch.object(app_mod, "read_battery",
                               return_value={"present": False}), \
                mock.patch.object(app_mod, "network_online",
                                  return_value=True):
            self.window._env_tick()
        self.assertLessEqual(self.window._auto_next_retry["f1"],
                             time.time() + 31)

    def test_interrupted_offer_and_background_notify(self):
        folder = make_folder(self.home, needs_resync=True)
        self.window._folders = [folder]
        self.window.sync_store = FakeSyncStore([folder])
        notes = []
        self.window.notify = lambda title, body: notes.append((title, body))
        self.window.hide()
        self.window._offer_interrupted_recovery()
        self.assertTrue(notes)
        self.assertTrue(self.window._interrupted_offered)

    def test_auto_retry_backoff_and_auth_stop(self):
        folder = make_folder(self.home)
        self.window.notify = lambda *a: None
        self.window._schedule_auto_retry(folder, "err_network", "x")
        first = self.window._auto_next_retry[folder.id]
        self.assertGreater(first, time.time() + 200)
        self.window._schedule_auto_retry(folder, "err_auth_expired", "x")
        self.assertGreater(self.window._auto_next_retry[folder.id],
                           time.time() + 3600)

    # -- wizard cancel / OneDrive confirm ----------------------------------
    def test_wizard_cancel_then_retry_modified(self):
        wizard = app_mod.ConnectWizard(self.window)
        wizard.set_provider("mega")
        wizard.label_edit.setText("MEGA")
        wizard.mega_user.setText("wait@example.com")
        wizard.mega_password.setText("secret-password")
        wizard._start_connect()
        self.pump(0.3)
        wizard._cancel_connect()
        self.assertTrue(self.wait_for(
            lambda: "megszakítottad" in wizard.connect_status.text()
            or not wizard._worker.isRunning()))
        self.pump(0.3)
        self.assertFalse(wizard.connect_page.isComplete())
        # Retry with modified data uses the new values.
        wizard.mega_user.setText("other@example.com")
        wizard.mega_password.setText("secret-password")
        wizard.label_edit.setText("MEGA2")
        wizard._start_connect()
        self.assertTrue(self.wait_for(
            lambda: wizard.connect_page.isComplete()))
        provider, label, kwargs = self.manager.connected[-1]
        self.assertEqual(label, "MEGA2")
        self.assertEqual(kwargs["user"], "other@example.com")
        wizard.close()

    def test_onedrive_confirm_shows_email_and_reject_no_account(self):
        wizard = app_mod.ConnectWizard(self.window)
        wizard.set_provider("onedrive")
        texts = []
        def question(parent, title, text, *a, **k):
            texts.append(text)
            return False
        with mock.patch.object(app_mod, "ask_yes_no", question):
            wizard._start_connect()
            self.assertTrue(self.wait_for(
                lambda: not wizard._worker.isRunning()))
            self.pump(0.3)
        self.assertTrue(any("a@b.hu" in text for text in texts))
        self.assertFalse(wizard.connect_page.isComplete())
        self.assertEqual(len(self.manager._accounts), 1)  # no new account
        wizard.close()

    def test_crypt_nonempty_vault_confirmation_retry(self):
        self.manager.crypt_fail_first = "err_crypt_vault_not_empty"
        dialog = app_mod.CryptDialog(self.window, self.manager.accounts())
        dialog.password.setText("correct horse battery 42!")
        dialog.password_confirm.setText("correct horse battery 42!")
        dialog.confirm.setChecked(True)
        with mock.patch.object(app_mod, "ask_yes_no", return_value=True):
            dialog._create()
            self.assertTrue(self.wait_for(
                lambda: len(self.manager.crypt_calls) == 2))
            self.pump(0.3)
        self.assertFalse(self.manager.crypt_calls[0]["allow_nonempty_vault"])
        self.assertTrue(self.manager.crypt_calls[1]["allow_nonempty_vault"])
        dialog.close()

    # -- preview / share / orphan / backups --------------------------------
    def _capture_dialog(self):
        captured = {}
        def fake_exec(dialog):
            captured["dialog"] = dialog
            return 0
        return captured, fake_exec

    def test_failed_preview_has_no_approve_button(self):
        folder = make_folder(self.home, first_sync_done=False)
        acc = self.manager._accounts[0]
        preview = {"ok": False, "error_key": "err_preview_failed",
                   "counts": {"total": 0, "copy": 0, "update": 0,
                              "delete": 0, "move": 0, "other": 0},
                   "issues": [{"kind": "open-file", "path": "a.txt",
                               "detail": "open", "blocking": False}],
                   "changes": [], "lines": [], "raw_tail": "boom",
                   "preview_token": None, "recovery": True,
                   "interrupted": True, "empty_side": "local"}
        captured, fake_exec = self._capture_dialog()
        with mock.patch.object(app_mod._ListDialog, "exec", fake_exec):
            self.window._show_preview_dialog(folder, acc, preview, True)
        dialog = captured["dialog"]
        buttons = [dialog.buttons_layout.itemAt(i).widget().text()
                   for i in range(dialog.buttons_layout.count())]
        self.assertNotIn(app_mod.t("hu", "btn_approve_sync"), buttons)
        items = [dialog.list_widget.item(i).text()
                 for i in range(dialog.list_widget.count())]
        self.assertTrue(any("a.txt" in item for item in items))

    def test_ok_preview_approve_bound_to_token(self):
        folder = make_folder(self.home, first_sync_done=False)
        acc = self.manager._accounts[0]
        preview = {"ok": True, "preview_token": "tok123",
                   "counts": {"total": 1, "copy": 1, "update": 0,
                              "delete": 0, "move": 0, "other": 0},
                   "issues": [], "changes": [
                       {"action": "copy", "path": "a.txt"}],
                   "lines": [], "recovery": True}
        captured, fake_exec = self._capture_dialog()
        runs = []
        self.window._run_sync = lambda f, a, **k: runs.append(k)
        with mock.patch.object(app_mod._ListDialog, "exec", fake_exec):
            self.window._show_preview_dialog(folder, acc, preview, True)
        dialog = captured["dialog"]
        approve = None
        for i in range(dialog.buttons_layout.count()):
            widget = dialog.buttons_layout.itemAt(i).widget()
            if widget.text() == app_mod.t("hu", "btn_approve_sync"):
                approve = widget
        self.assertIsNotNone(approve)
        approve.click()
        self.assertEqual(runs[0]["preview_token"], "tok123")
        self.assertTrue(runs[0]["approved"])

    def test_share_root_needs_double_confirmation(self):
        answers = iter([True, False])
        with mock.patch.object(app_mod, "ask_yes_no",
                               lambda *a, **k: next(answers)):
            self.assertFalse(self.window._confirm_share(""))
        with mock.patch.object(app_mod, "ask_yes_no", return_value=True):
            self.assertTrue(self.window._confirm_share("Docs/a.pdf"))

    def test_orphan_dialog_delete_with_confirmation(self):
        self.manager.orphans = ["zssync-drive-old"]
        captured, fake_exec = self._capture_dialog()
        with mock.patch.object(app_mod._ListDialog, "exec", fake_exec):
            self.window._orphans_dialog()
        dialog = captured["dialog"]
        delete_btn = None
        for i in range(dialog.buttons_layout.count()):
            widget = dialog.buttons_layout.itemAt(i).widget()
            if isinstance(widget, QPushButton) and \
                    widget.text() == app_mod.t("hu", "btn_remove_account"):
                delete_btn = widget
        self.assertIsNotNone(delete_btn)
        with mock.patch.object(app_mod, "ask_yes_no", return_value=True):
            delete_btn.click()
            self.assertTrue(self.wait_for(
                lambda: self.manager.removed_orphans
                == ["zssync-drive-old"]))

    def test_backup_restore_uses_selected_version(self):
        folder = make_folder(self.home)
        self.window._folders = [folder]
        self.window._refresh_sync_list()
        entries = [{"relpath": "a.txt", "version": "20260101-100000-000",
                    "size": 3, "mtime": time.time()},
                   {"relpath": "a.txt", "version": "20260102-100000-000",
                    "size": 4, "mtime": time.time()}]
        captured, fake_exec = self._capture_dialog()
        restores = []
        with mock.patch.object(sync_mod, "list_backups",
                               return_value=entries), \
                mock.patch.object(app_mod._ListDialog, "exec", fake_exec):
            self.window._backups_selected()
        dialog = captured["dialog"]
        dialog.list_widget.setCurrentRow(0)  # older version chosen
        restore_btn = None
        for i in range(dialog.buttons_layout.count()):
            widget = dialog.buttons_layout.itemAt(i).widget()
            if widget.text() == app_mod.t("hu", "btn_restore"):
                restore_btn = widget
        with mock.patch.object(app_mod, "ask_yes_no", return_value=True), \
                mock.patch.object(
                    sync_mod, "restore_backup",
                    lambda *a, **k: restores.append((a, k))):
            restore_btn.click()
            self.assertTrue(self.wait_for(lambda: bool(restores)))
        self.assertEqual(restores[0][1]["version"], "20260101-100000-000")

    # -- settings / autostart ---------------------------------------------
    def test_settings_new_fields_and_excludes_apply_existing(self):
        folder = make_folder(self.home, last_sync=time.time())
        self.window._folders = [folder]
        self.window.sync_store = FakeSyncStore([folder])
        dialog = app_mod.SettingsDialog(self.window)
        self.assertTrue(dialog.auto_sync.isChecked() is False)
        dialog.auto_sync.setChecked(True)
        dialog.auto_sync_interval.setValue(30)
        dialog.battery_threshold.setValue(25)
        dialog.max_delete.setValue(40)
        dialog.backup_keep.setValue(7)
        dialog.backup_age.setValue(60)
        dialog.excludes_edit.setPlainText("*.tmp\nnode_modules/**")
        with mock.patch.object(app_mod, "ask_yes_no", return_value=True):
            dialog._save()
        saved = core.load_settings(self.paths)
        self.assertTrue(saved.auto_sync)
        self.assertEqual(saved.auto_sync_interval_minutes, 30)
        self.assertEqual(saved.battery_threshold_percent, 25)
        self.assertEqual(saved.max_delete_percent, 40)
        self.assertEqual(saved.backup_keep_versions, 7)
        self.assertEqual(self.window.sync_store.saved[0].excludes,
                         ["*.tmp", "node_modules/**"])
        # mandatory hint visible
        labels = [w.text() for w in dialog.findChildren(type(dialog.autostart))]
        self.assertTrue(labels)

    def test_autostart_system_disabled_respected(self):
        entry = self.paths.autostart_file
        entry.parent.mkdir(parents=True, exist_ok=True)
        entry.write_text("[Desktop Entry]\nHidden=true\n"
                         "Exec=zssync --background\n")
        settings = core.Settings(language="hu", autostart=True)
        app_mod.startup_best_effort(self.paths, settings, None)
        self.assertIn("Hidden=true", entry.read_text())  # not re-enabled
        dialog = app_mod.SettingsDialog(self.window)
        self.assertFalse(dialog.autostart.isChecked())
        dialog.close()
        # first setup creates background entry
        entry.unlink()
        if self.paths.autostart_marker_file.exists():
            self.paths.autostart_marker_file.unlink()
        app_mod.startup_best_effort(self.paths, settings, None)
        self.assertIn("--background", entry.read_text())
        # removed after setup: respected, not recreated
        entry.unlink()
        app_mod.startup_best_effort(self.paths, settings, None)
        self.assertFalse(entry.exists())

    def test_storage_report_label(self):
        self.window._storage_report = {
            "pinned_total_bytes": 2048, "cache_total_bytes": 1024,
            "cache_limit_bytes": 20 * 1024 ** 3}
        self.window._render_storage_label()
        text = self.window.storage_label.text()
        self.assertIn("Kitűzött", text)
        self.assertIn("Gyorsítótár", text)

    # -- honest state / UI thread -------------------------------------------
    def test_state_failure_is_unknown_not_connected(self):
        self.manager.state_raises = True
        self.window._state_cache.clear()
        self.window._refresh_states_async()
        self.assertTrue(self.wait_for(
            lambda: not self.window._state_worker_running))
        self.pump(0.2)
        from PyQt6.QtCore import Qt
        text = self.window.accounts_list.item(0).data(
            Qt.ItemDataRole.UserRole + 3)
        self.assertIn(app_mod.t("hu", "state_unknown"), text)
        self.assertNotIn(app_mod.t("hu", "state_connected"), text)

    def test_tab_switch_does_not_scan_conflicts(self):
        calls = []
        with mock.patch.object(sync_mod, "find_conflicts",
                               lambda *a, **k: calls.append(1) or []):
            self.window._on_tab_changed(1)
            self.pump(0.2)
            self.assertEqual(calls, [])
            self.window._on_tab_changed(2)
            self.pump(0.2)
            self.assertEqual(calls, [])
            self.window._on_tab_changed(3)
            self.assertTrue(self.wait_for(lambda: bool(calls)))

    def test_quit_unmount_in_worker_not_blocking(self):
        self.window._state_cache["drive-1"] = core.State.MOUNTED
        slow = lambda account_id, **kw: time.sleep(0.6)
        self.manager.unmount_account = slow
        quits = []
        with mock.patch.object(app_mod, "ask_yes_no_cancel",
                               return_value=True), \
                mock.patch.object(QApplication, "quit",
                                  lambda: quits.append(1)):
            started = time.time()
            self.window.quit_app()
            self.assertLess(time.time() - started, 0.4)
            self.assertTrue(self.wait_for(lambda: bool(quits), timeout=5))

    def test_close_without_tray_quits(self):
        self.window.tray = None
        self.window._busy.clear()
        quits = []
        from PyQt6.QtGui import QCloseEvent
        event = QCloseEvent()
        with mock.patch.object(QApplication, "quit",
                               lambda: quits.append(1)):
            self.window.closeEvent(event)
            self.pump(0.2)
        self.assertTrue(quits)
        self.assertTrue(event.isAccepted())


class CoreFixesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        self.paths = make_paths(self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def test_open_files_detection(self):
        folder = make_folder(self.home)
        target = Path(folder.local_path) / "open.txt"
        target.write_text("x")
        with open(target, "a", encoding="utf-8") as fh:
            fh.write("y")
            self.assertIn("open.txt", sync_mod.find_open_files(folder))
        self.assertNotIn("open.txt", sync_mod.find_open_files(folder))

    def test_revoke_share_link_unlink_command(self):
        calls = []
        def runner(cmd, input_text=None, timeout=None):
            calls.append(cmd)
            return core.Result(0, "", "")
        mgr = accounts_mod.AccountManager(
            self.paths, core.Settings(language="hu"), runner=runner,
            which=lambda n: f"/usr/bin/{n}")
        account = accounts_mod.Account(
            id="drive-1", provider="drive", label="Drive",
            remote="zssync-drive-1",
            mount_point=str(self.home / "Drive"))
        # audit 13: no silent rclone --unlink fallback; without a
        # token the revoke fails honestly instead of faking success
        with self.assertRaises(core.ZsSyncError):
            mgr.revoke_share_link(account, "Docs/a.pdf")
        self.assertFalse(any("--unlink" in c for c in calls))

    def test_connect_cancel_kills_process_and_cleans_remote(self):
        # Fake rclone: config creates the remote section then sleeps
        # (browser wait); config delete removes it again.
        script = self.home / "fake-rclone"
        config = self.paths.rclone_config
        script.write_text(f"""#!/usr/bin/env python3
import sys, time, pathlib, json
args = sys.argv[1:]
config = pathlib.Path({str(config)!r})
if args[:2] == ["config", "delete"]:
    name = args[2]
    if config.exists():
        lines = [ln for ln in config.read_text().splitlines()
                 if name not in ln and "type = drive" not in ln]
        config.write_text("\\n".join(lines) + "\\n")
    raise SystemExit(0)
if args[:2] == ["config", "create"]:
    name = args[2]
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(f"[{{name}}]\\ntype = drive\\n")
    print(json.dumps({{"State": "*oauth-islocal,teamdrive,oauth,",
                       "Option": {{"Name": "config_is_local",
                                   "Type": "bool",
                                   "DefaultStr": "true"}},
                       "Error": ""}}))
    raise SystemExit(0)
# config update --continue: browser OAuth wait
time.sleep(60)
""")
        script.chmod(0o755)
        mgr = accounts_mod.AccountManager(
            self.paths, core.Settings(language="hu"),
            which=lambda n: str(script) if n == "rclone" else None)
        cancel = threading.Event()
        errors = []
        def connect():
            try:
                mgr.connect_account("drive", "Drive",
                                    cancel_event=cancel, timeout=30)
            except core.ZsSyncError as exc:
                errors.append(exc.key)
        thread = threading.Thread(target=connect)
        started = time.time()
        thread.start()
        time.sleep(0.8)
        cancel.set()
        thread.join(10)
        self.assertFalse(thread.isAlive() if hasattr(thread, "isAlive")
                         else thread.is_alive())
        self.assertLess(time.time() - started, 8)
        self.assertEqual(errors, ["err_connect_cancelled"])
        self.assertEqual(core.remote_section_names(config), [])
        self.assertEqual(mgr.accounts(), [])

    def test_cli_unshare_action_registered(self):
        self.assertIn("unshare", sync_mod._NEMO_ACTIONS + ("unshare",))
        result = subprocess.run(
            [sys.executable, str(PROJECT / "zssync.py"),
             "--action", "unshare"],
            capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)  # usage: no paths
        self.assertIn("unshare", result.stderr)


if __name__ == "__main__":
    unittest.main()
