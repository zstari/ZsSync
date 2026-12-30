#!/usr/bin/env python3
"""0.5.5 regressions: items 9-25 from the live 0.5.4 test.

Covers mount tuning, emblem prefix + migration, duplicate Nemo
actions/sidebar, activity from mount logs, thumbnail opt-out, own
icons, Files tab data, share picker/options, trash bounds, grouped
settings, connect error logging, no phantom rclone.log, and sharing
permissions + e-mail invitations (items 24-25) via fake provider
APIs. Live FUSE/Nemo/tray/OneDrive sign-in remain target-machine
checks; nothing here claims otherwise.
"""
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import zssync_core as core  # noqa: E402
import zssync_accounts as acc  # noqa: E402
import zssync_sync as sync  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"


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


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = make_paths(self.root)
        self.paths.ensure_private_dirs()

    def tearDown(self):
        self.tmp.cleanup()

    def account(self, provider="drive", aid="drive-1"):
        mount = self.root / "Mount"
        mount.mkdir(exist_ok=True)
        return acc.Account(
            id=aid, provider=provider, label="Teszt fiók",
            remote=f"zssync-{provider}-1", mount_point=str(mount))


class TestMountTuning(Base):
    def test_poll_capable_providers(self):
        for provider in ("drive", "onedrive"):
            tuning = core.mount_tuning(core.Settings(), provider)
            self.assertEqual(tuning["poll_minutes"], 1, provider)
            self.assertEqual(tuning["dir_cache_minutes"], 5, provider)  # 0.5.7 item 38

    def test_other_providers_keep_user_interval(self):
        tuning = core.mount_tuning(
            core.Settings(poll_interval_minutes=7), "box")
        self.assertEqual(tuning["poll_minutes"], 7)
        self.assertEqual(tuning["dir_cache_minutes"], 7)

    def test_user_longer_poll_respected_on_drive(self):
        tuning = core.mount_tuning(
            core.Settings(poll_interval_minutes=15), "drive")
        self.assertEqual(tuning["poll_minutes"], 15)

    def test_account_mount_command_tuning(self):
        cmd = acc.build_account_mount_command(
            "/usr/bin/rclone", self.paths, core.Settings(),
            self.account(), 5)
        joined = " ".join(cmd)
        for flag in ("--poll-interval 30s", "--dir-cache-time 5m",
                     "--attr-timeout 1s", "--vfs-write-back 0s"):
            self.assertIn(flag, joined)


class TestEmblemsAndActions(Base):
    def test_emblem_names_prefixed(self):
        self.assertTrue(all(v.startswith("emblem-zssync-")
                            for v in sync.EMBLEMS.values()))

    def test_install_emblems_png_svg_and_migration(self):
        self.paths.emblems_dir.mkdir(parents=True)
        old = self.paths.emblems_dir / "zssync-ok.svg"
        old.write_text("old", encoding="utf-8")
        installed = sync.install_emblem_icons(
            self.paths, ASSETS, which=lambda n: None)
        names = {p.name for p in installed}
        self.assertIn("emblem-zssync-ok.svg", names)
        self.assertIn("emblem-zssync-ok.png", names)
        self.assertFalse(old.exists(), "old unprefixed emblem removed")
        png = (self.paths.emblems_dir.parent.parent
               / "48x48" / "emblems" / "emblem-zssync-ok.png")
        self.assertTrue(png.is_file())

    def test_apply_emblems_stringv_and_thumbnail_optout(self):
        account = self.account()
        mount = Path(account.mount_point)
        (mount / "a.txt").write_text("x", encoding="utf-8")
        (mount / "Photos").mkdir()
        (mount / "Photos" / "p.jpg").write_text("x", encoding="utf-8")
        calls = []

        def runner(cmd, input_text=None, timeout=None, env=None):
            calls.append(cmd)
            return core.Result(0, "", "")

        sync.apply_emblems(self.paths, account, runner=runner,
                           which=lambda n: "/usr/bin/gio",
                           shared=frozenset())
        emblem_calls = [c for c in calls
                        if "metadata::emblems" in c
                        and c[1:2] == ["set"]]
        self.assertTrue(emblem_calls)
        for call in emblem_calls:
            self.assertIn("-t", call)
            self.assertIn("stringv", call)
            self.assertTrue(all(
                v.startswith("emblem-zssync-") for v in call[6:]))
        thumb = [c for c in calls
                 if "metadata::nemo-show-thumbnails" in c]
        self.assertTrue(any(c[-1] == "false" for c in thumb))

    def test_duplicate_user_actions_removed_when_system_present(self):
        sync.install_nemo_actions(
            self.paths, "/usr/bin/zssync",
            system_dir=self.root / "no-system")
        self.assertEqual(
            len(list(self.paths.nemo_actions_dir.glob("*.nemo_action"))),
            5)
        system_dir = self.root / "system-actions"
        system_dir.mkdir()
        (system_dir / "zssync-pin.nemo_action").write_text(
            "x", encoding="utf-8")
        installed = sync.install_nemo_actions(
            self.paths, "/usr/bin/zssync", system_dir=system_dir)
        self.assertEqual(installed, [])
        self.assertEqual(
            list(self.paths.nemo_actions_dir.glob("*.nemo_action")), [])

    def test_sidebar_bookmark_migration_keeps_others(self):
        account = self.account()
        bm = self.paths.bookmarks_file
        bm.parent.mkdir(parents=True, exist_ok=True)
        core.add_bookmark(bm, account.mount_path)
        bm.write_text(bm.read_text(encoding="utf-8")
                      + "file:///home/u/Docs Docs\n", encoding="utf-8")
        mgr = acc.AccountManager(
            self.paths, core.Settings(),
            runner=lambda *a, **k: core.Result(0, "", ""),
            which=lambda n: "/usr/bin/gio")
        mgr.ensure_sidebar(account)
        text = bm.read_text(encoding="utf-8")
        self.assertNotIn("Mount", text)
        self.assertIn("Docs", text)


class TestActivityAndErrors(Base):
    def test_parse_mount_log_transfers(self):
        log = "\n".join([
            "2026/12/23 20:41:01 INFO  : tabla.xlsx: vfs cache: "
            "upload succeeded",
            "2026/12/23 20:42:00 INFO  : kep.jpg: vfs cache: "
            "downloaded",
            "2026/12/23 20:43:00 INFO  : regi.txt: Deleted",
            "2026/12/23 20:44:00 INFO  : random line",
        ])
        events = core.parse_rclone_mount_log(log, "drive-1")
        kinds = sorted(e["kind"] for e in events)
        self.assertEqual(kinds, ["deleted", "download", "upload"])
        self.assertIn("tabla.xlsx", [e["detail"] for e in events])

    def test_err_generic_names_no_log_file(self):
        for lang in ("hu", "en"):
            text = core.tr(lang, "err_generic")
            self.assertNotIn("rclone.log", text)
            self.assertNotIn("{log}", text)

    def test_connect_failure_logged_before_start(self):
        mgr = acc.AccountManager(
            self.paths, core.Settings(),
            runner=lambda *a, **k: core.Result(0, "", ""),
            which=lambda n: f"/usr/bin/{n}")
        with self.assertLogs("zssync", level="INFO") as logs:
            with self.assertRaises(core.ZsSyncError):
                mgr.connect_account("onedrive", "x" * 200)
        self.assertTrue(any("connect onedrive" in line
                            for line in logs.output), logs.output)

    def test_trash_bounded_and_honest_error(self):
        seen = {}

        def runner(cmd, input_text=None, timeout=None, env=None):
            seen["cmd"] = cmd
            seen["timeout"] = timeout
            return core.Result(1, "", "boom token=SECRETVALUE")

        mgr = acc.AccountManager(
            self.paths, core.Settings(), runner=runner,
            which=lambda n: f"/usr/bin/{n}")
        with self.assertRaises(core.ZsSyncError) as ctx:
            mgr.trash_list(self.account())
        self.assertEqual(ctx.exception.key, "err_trash_failed")
        self.assertIn("--max-depth", seen["cmd"])
        self.assertNotIn("--recursive", seen["cmd"])
        self.assertLessEqual(seen["timeout"], 30)
        self.assertNotIn("SECRETVALUE",
                         str(ctx.exception.fmt))


class TestIcons(Base):
    def test_app_icon_png_sizes_exist(self):
        for size in (16, 22, 24, 32, 48, 64, 128, 256):
            self.assertTrue(
                (ASSETS / f"zssync-{size}.png").is_file(), size)
        icon = core.find_app_icon()
        self.assertIsNotNone(icon)
        self.assertEqual(icon.suffix, ".png")

    def test_install_app_icons(self):
        installed = sync.install_app_icons(
            self.paths, ASSETS, which=lambda n: None)
        self.assertTrue(any(p.name == "zssync.svg" for p in installed))
        self.assertTrue(any(p.name == "zssync.png" for p in installed))

    def test_notify_uses_own_icon(self):
        calls = []

        def runner(cmd, input_text=None, timeout=None, env=None):
            calls.append(cmd)
            return core.Result(0, "", "")

        ok = sync.notify(core.Settings(notifications=True),
                         "ZsSync", "hiba", runner=runner,
                         which=lambda n: "/usr/bin/notify-send")
        self.assertTrue(ok)
        self.assertTrue(any(str(a).startswith("--icon=")
                            and a.endswith(".png")
                            for a in calls[0]))


class FakeHTTP:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, url, token, body, form):
        self.calls.append((method, url, token, body, form))
        return self.responses.pop(0)


class TestSharing(Base):
    def manager(self, provider, http, stat_id="FILEID1",
                is_dir=False):
        account = self.account(provider, f"{provider}-1")
        token = {"access_token": "ya29.FAKE",
                 "refresh_token": "refresh-fake",
                 "expiry": "2999-01-01T00:00:00+00:00"}
        self.paths.rclone_config.parent.mkdir(
            parents=True, exist_ok=True)
        self.paths.rclone_config.write_text(
            f"[{account.remote}]\ntype = {provider}\n"
            f"client_id = fake-id\nclient_secret = fake-secret\n"
            f"token = {json.dumps(token)}\n", encoding="utf-8")
        os.chmod(self.paths.rclone_config, 0o600)

        def runner(cmd, input_text=None, timeout=None, env=None):
            if cmd[1:2] == ["lsjson"]:
                return core.Result(0, json.dumps(
                    {"ID": stat_id, "IsDir": is_dir,
                     "Name": "x"}), "")
            if cmd[1:2] == ["link"]:
                return core.Result(
                    0, "https://example.com/public\n", "")
            return core.Result(0, "", "")

        mgr = acc.AccountManager(
            self.paths, core.Settings(), runner=runner,
            which=lambda n: f"/usr/bin/{n}", http=http)
        return mgr, account

    def test_capabilities_honest(self):
        caps = acc.AccountManager.share_capabilities
        self.assertIn("public_edit", caps("drive")["modes"])
        self.assertNotIn("public_edit", caps("box")["modes"])
        self.assertTrue(caps("box")["invite"])
        self.assertEqual(caps("mega")["modes"], ())
        self.assertFalse(caps("mega")["invite"])

    def test_drive_public_edit_and_cache(self):
        writer = {"permissions": [{"id": "p1", "type": "anyone",
                                   "role": "writer"}]}
        http = FakeHTTP([(200, {"permissions": []}),
                         (200, {"id": "p1"}),
                         (200, writer),
                         (200, {"id": "FILEID1",
                                "webViewLink":
                                "https://drive.google.com/file/d/"
                                "FILEID1/view"}),
                         (200, writer)])
        mgr, account = self.manager("drive", http)
        url = mgr.share_link(account, "Docs/a.pdf", "public_edit")
        self.assertIn("FILEID1", url)
        posts = [c for c in http.calls if c[0] == "POST"]
        self.assertEqual(posts[0][3],
                         {"type": "anyone", "role": "writer"})
        self.assertNotIn("ya29.FAKE", posts[0][1])
        # Cached link is only returned after permission re-check
        # (audit 2), never blindly.
        again = mgr.share_link(account, "Docs/a.pdf", "public_edit")
        self.assertEqual(again, url)
        self.assertEqual(len(http.calls), 5)
        cache_file = self.paths.config_dir / "share-links.json"
        self.assertEqual(
            stat.S_IMODE(os.stat(cache_file).st_mode), 0o600)

    def test_drive_restricted_no_anyone_permission(self):
        http = FakeHTTP([(200, {"permissions": []}),
                         (200, {"id": "FILEID1",
                                "webViewLink":
                                "https://drive.google.com/file/d/"
                                "FILEID1/view"})])
        mgr, account = self.manager("drive", http)
        mgr.share_link(account, "Docs/a.pdf", "restricted")
        # audit 1: permissions are listed (and anyone removed) first
        self.assertEqual(http.calls[0][0], "GET")
        self.assertIn("/permissions", http.calls[0][1])

    def test_drive_invite_email_edit(self):
        http = FakeHTTP([(200, {"id": "p2"})])
        mgr, account = self.manager("drive", http)
        mgr.invite_by_email(account, "Docs", "barat@pelda.hu", "edit")
        _m, url, _t, body, _f = http.calls[0]
        self.assertIn("sendNotificationEmail=true", url)
        self.assertEqual(body["emailAddress"], "barat@pelda.hu")
        self.assertEqual(body["role"], "writer")
        activity = ""
        for f in self.paths.data_dir.rglob("*"):
            if f.is_file():
                activity += f.read_text(
                    encoding="utf-8", errors="ignore")
        self.assertNotIn("barat@pelda.hu", activity)

    def test_invite_invalid_email_refused(self):
        mgr, account = self.manager("drive", FakeHTTP([]))
        for bad in ("", "nem-email", "a@b", "a b@pelda.hu"):
            with self.assertRaises(core.ZsSyncError) as ctx:
                mgr.invite_by_email(account, "Docs", bad)
            self.assertEqual(ctx.exception.key,
                             "err_share_email_invalid")

    def test_onedrive_link_and_invite(self):
        http = FakeHTTP([
            (200, {"value": []}),
            (201, {"link": {"webUrl": "https://1drv.ms/x"}}),
            (200, {})])
        mgr, account = self.manager("onedrive", http)
        url = mgr.share_link(account, "Docs/a.pdf", "public_edit")
        self.assertEqual(url, "https://1drv.ms/x")
        self.assertEqual(http.calls[1][3],
                         {"type": "edit", "scope": "anonymous"})
        mgr.invite_by_email(account, "Docs/a.pdf",
                            "barat@pelda.hu", "view")
        self.assertTrue(http.calls[2][1].endswith("/invite"))
        self.assertEqual(http.calls[2][3]["roles"], ["read"])
        self.assertTrue(http.calls[2][3]["sendInvitation"])

    def test_box_public_edit_refused_invite_ok(self):
        http = FakeHTTP([(201, {"id": "c1"})])
        mgr, account = self.manager("box", http, stat_id="12345")
        with self.assertRaises(core.ZsSyncError) as ctx:
            mgr.share_link(account, "a.pdf", "public_edit")
        self.assertEqual(ctx.exception.key,
                         "err_share_mode_unsupported")
        mgr.invite_by_email(account, "a.pdf", "barat@pelda.hu",
                            "edit")
        self.assertEqual(http.calls[0][3]["role"], "editor")
        self.assertEqual(http.calls[0][3]["item"],
                         {"type": "file", "id": "12345"})

    def test_mega_invite_unsupported_honest(self):
        mgr, account = self.manager("mega", FakeHTTP([]))
        with self.assertRaises(core.ZsSyncError) as ctx:
            mgr.invite_by_email(account, "a.pdf", "barat@pelda.hu")
        self.assertEqual(ctx.exception.key,
                         "err_share_mode_unsupported")

    def test_revoke_drive_deletes_anyone_and_clears_cache(self):
        http = FakeHTTP([
            (200, {"permissions": [
                {"id": "any1", "type": "anyone"},
                {"id": "user1", "type": "user"}]}),
            (204, None),
            (200, {"permissions": [
                {"id": "user1", "type": "user"}]})])
        mgr, account = self.manager("drive", http)
        mgr._share_cache_put(account, "a.pdf", "public_view",
                             "https://example.com/x")
        mgr.revoke_share_link(account, "a.pdf")
        deletes = [c for c in http.calls if c[0] == "DELETE"]
        self.assertEqual(len(deletes), 1)
        self.assertIn("any1", deletes[0][1])
        self.assertEqual(mgr._share_cache(), {})

    def test_api_host_allowlist(self):
        mgr, _account = self.manager("drive", None)
        mgr.http = None
        with self.assertRaises(core.ZsSyncError):
            mgr._api_request("GET", "https://evil.example/x")


try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    import zssync_app as app_mod
    HAS_QT = True
except Exception:
    HAS_QT = False


@unittest.skipUnless(HAS_QT, "PyQt6 unavailable")
class TestUi055(Base):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def make_window(self):
        account = self.account()
        mount = Path(account.mount_point)
        (mount / "tabla.xlsx").write_text("x", encoding="utf-8")
        (mount / "Photos").mkdir(exist_ok=True)

        class FakeMgr:
            def __init__(self):
                self._account = account

            def accounts(self):
                return [account]

            def state(self, acc):
                return core.State.MOUNTED

            def share_capabilities(self, provider):
                return acc.AccountManager.share_capabilities(provider)

            def valid_invite_email(self, email):
                return acc.AccountManager.valid_invite_email(email)

        settings = core.Settings(language="hu")
        window = app_mod.MainWindow(
            self.paths, settings, account_manager=FakeMgr())
        window.show()
        self.qt.processEvents()
        def _close():
            window.close()
            window.deleteLater()
            self.qt.processEvents()
        self.addCleanup(_close)
        return window, account

    def test_four_tabs_and_window_minimums(self):
        window, _ = self.make_window()
        self.assertEqual(window.tabs.count(), 4)
        self.assertEqual(window.tabs.tabText(1),
                         core.tr("hu", "tab_files"))
        self.assertGreaterEqual(window.minimumWidth(), 700)
        self.assertGreaterEqual(window.minimumHeight(), 580)

    def test_files_tab_lists_contents(self):
        window, _ = self.make_window()
        window.tabs.setCurrentIndex(1)
        self.qt.processEvents()
        import time
        deadline = time.time() + 5
        texts = []
        while time.time() < deadline:
            self.qt.processEvents()
            texts = [window.files_tree.topLevelItem(i).text(0)
                     for i in range(
                         window.files_tree.topLevelItemCount())]
            if any("tabla.xlsx" in t for t in texts):
                break
            time.sleep(0.05)
        self.assertTrue(any("tabla.xlsx" in t for t in texts), texts)
        self.assertIn("Utolsó", window.files_times_label.text())

    def test_settings_grouped_with_hints(self):
        window, _ = self.make_window()
        dialog = app_mod.SettingsDialog(window)
        from PyQt6.QtWidgets import QGroupBox, QLabel
        groups = [g.title() for g in dialog.findChildren(QGroupBox)]
        self.assertGreaterEqual(len(groups), 5)
        labels = " ".join(lbl.text()
                          for lbl in dialog.findChildren(QLabel))
        self.assertIn(core.tr("hu", "set_hint_cache_gb"), labels)
        dialog.close()

    def test_share_options_box_disables_public_edit(self):
        window, _ = self.make_window()
        box_account = self.account("box", "box-1")
        dialog = app_mod.ShareOptionsDialog(
            window, box_account, "a.pdf")
        self.assertFalse(
            dialog.mode_radios["public_edit"].isEnabled())
        self.assertTrue(dialog.mode_radios["invite"].isEnabled())
        dialog.mode_radios["invite"].setChecked(True)
        self.assertFalse(dialog.ok_btn.isEnabled())
        dialog.email_edit.setText("barat@pelda.hu")
        self.assertTrue(dialog.ok_btn.isEnabled())
        dialog.close()

    def test_share_picker_selection(self):
        window, account = self.make_window()
        picker = app_mod.SharePickerDialog(window, account)
        names = [picker.list_widget.item(i).text()
                 for i in range(picker.list_widget.count())]
        self.assertTrue(any("tabla.xlsx" in n for n in names))
        picker._pick_root()
        self.assertEqual(picker.selected_relpath, "")
        picker.close()


class TestRealRclone(unittest.TestCase):
    def test_bundled_rclone_link_help_and_lsjson_stat(self):
        rclone = ROOT / "vendor" / "rclone" / "rclone"
        if not rclone.is_file():
            self.skipTest("bundled rclone missing")
        help_out = subprocess.run(
            [str(rclone), "link", "--help"],
            capture_output=True, text=True, timeout=30)
        self.assertIn("--unlink", help_out.stdout)
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "a.txt"
            target.write_text("x", encoding="utf-8")
            stat_out = subprocess.run(
                [str(rclone), "lsjson", "--stat", str(target)],
                capture_output=True, text=True, timeout=30)
            self.assertEqual(stat_out.returncode, 0, stat_out.stderr)
            data = json.loads(stat_out.stdout)
            self.assertEqual(data["Name"], "a.txt")


if __name__ == "__main__":
    unittest.main()


class TestCryptRecoveryReal(unittest.TestCase):
    """Item 26: vault recovery on a 'new machine' with real rclone."""

    def _machine(self, root, cloud):
        home = root / "home"
        home.mkdir(parents=True)
        paths = make_paths(home)
        paths.ensure_private_dirs()
        paths.rclone_config.parent.mkdir(parents=True, exist_ok=True)
        paths.rclone_config.write_text(
            "[basecloud]\ntype = local\n", encoding="utf-8")
        os.chmod(paths.rclone_config, 0o600)
        rclone = str(ROOT / "vendor" / "rclone" / "rclone")
        mgr = acc.AccountManager(paths, core.Settings(language="hu"),
                                 which=lambda n: rclone)
        base = acc.Account(id="drive-1", provider="drive",
                           label="Drive", remote="basecloud",
                           mount_point=str(home / "Drive"))
        acc.AccountStore(paths).add(base)
        return mgr, base, paths

    def test_recovery_empty_config_and_wrong_password(self):
        rclone = ROOT / "vendor" / "rclone" / "rclone"
        if not rclone.is_file():
            self.skipTest("bundled rclone missing")
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            cloud = tmp / "cloud"
            cloud.mkdir()
            old_cwd = os.getcwd()
            os.chdir(cloud)
            try:
                mgr1, base1, paths1 = self._machine(tmp / "m1", cloud)
                crypt1 = mgr1.create_crypt_account(
                    base1.id, "Titkosított mappa", "helyes-jelszo-123",
                    vault_path="ZsSyncVault", confirmed=True)
                src = tmp / "titkos.txt"
                src.write_text("titkos tartalom 123\n",
                               encoding="utf-8")
                res = subprocess.run(
                    [str(rclone), "copyto", str(src),
                     f"{crypt1.remote}:dokumentumok/titkos.txt",
                     "--config", str(paths1.rclone_config)],
                    capture_output=True, text=True, timeout=60)
                self.assertEqual(res.returncode, 0, res.stderr)
                # Cloud side holds only encrypted names.
                cloud_names = [p.name for p in cloud.rglob("*")]
                self.assertNotIn("titkos.txt", cloud_names)
                self.assertNotIn("dokumentumok", cloud_names)

                # New machine: empty settings/config, same vault.
                mgr2, base2, paths2 = self._machine(tmp / "m2", cloud)
                with self.assertRaises(core.ZsSyncError) as ctx:
                    mgr2.create_crypt_account(
                        base2.id, "Titkosított mappa",
                        "helyes-jelszo-123", vault_path="ZsSyncVault",
                        confirmed=True)
                self.assertEqual(ctx.exception.key,
                                 "err_crypt_vault_not_empty")
                crypt2 = mgr2.create_crypt_account(
                    base2.id, "Titkosított mappa", "helyes-jelszo-123",
                    vault_path="ZsSyncVault", confirmed=True,
                    allow_nonempty_vault=True)
                out = tmp / "vissza.txt"
                res = subprocess.run(
                    [str(rclone), "copyto",
                     f"{crypt2.remote}:dokumentumok/titkos.txt",
                     str(out), "--config",
                     str(paths2.rclone_config)],
                    capture_output=True, text=True, timeout=60)
                self.assertEqual(res.returncode, 0, res.stderr)
                self.assertEqual(out.read_text(encoding="utf-8"),
                                 "titkos tartalom 123\n")

                # Wrong password: understandable refusal, no account.
                mgr3, base3, paths3 = self._machine(tmp / "m3", cloud)
                with self.assertRaises(core.ZsSyncError) as ctx:
                    mgr3.create_crypt_account(
                        base3.id, "Titkosított mappa",
                        "rossz-jelszo-999", vault_path="ZsSyncVault",
                        confirmed=True, allow_nonempty_vault=True)
                self.assertEqual(ctx.exception.key,
                                 "err_crypt_wrong_password")
                self.assertEqual(
                    [a.provider for a in mgr3.accounts()], ["drive"])
            finally:
                os.chdir(old_cwd)


@unittest.skipUnless(HAS_QT, "PyQt6 unavailable")
class TestHelpAbout(Base):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def test_help_and_about_bilingual(self):
        account = self.account()

        class FakeMgr:
            def accounts(self):
                return [account]

            def state(self, acc_):
                return core.State.MOUNTED

        window = app_mod.MainWindow(
            self.paths, core.Settings(language="hu"),
            account_manager=FakeMgr())
        window.show()
        self.qt.processEvents()
        self.assertEqual(window.help_btn.text(), "Súgó")
        self.assertEqual(window.about_btn.text(), "Névjegy")
        help_dialog = app_mod.HelpDialog(window)
        from PyQt6.QtWidgets import QLabel
        body = " ".join(
            title + " " + text
            for _card, title, text in help_dialog.section_cards)
        self.assertIn("Titkosított mappa", body)
        self.assertIn("Rendszerkövetelmény", body)
        help_dialog.close()
        about = app_mod.AboutDialog(window)
        labels = " ".join(lbl.text()
                          for lbl in about.findChildren(QLabel))
        self.assertIn("ZsSync", labels)
        self.assertIn(core.__version__, labels)
        self.assertIn("MIT", labels)
        self.assertIn(app_mod.bundled_rclone_version(), labels)
        about.close()
        window.settings.language = "en"
        window.apply_language()
        self.assertEqual(window.help_btn.text(), "Help")
        self.assertEqual(window.about_btn.text(), "About")
        window.close()
        window.deleteLater()
        self.qt.processEvents()


@unittest.skipUnless(HAS_QT, "PyQt6 unavailable")
class TestOAuthGuide(Base):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def test_guide_bilingual_and_wizard_button(self):
        for lang in ("hu", "en"):
            body = core.tr(lang, "oauth_guide_body")
            for needle in ("rate_limit_exceeded",
                           "https://www.googleapis.com/auth/drive",
                           "Manually add scopes", "Desktop app",
                           "Advanced", "Drive sync client"):
                self.assertIn(needle, body, (lang, needle))
        window = app_mod.MainWindow(
            self.paths, core.Settings(language="hu"),
            account_manager=None, sync_store=None)
        wizard = app_mod.ConnectWizard(window)
        wizard.show()
        wizard.next()  # welcome -> provider (1.4.0)
        wizard.next()  # provider -> credentials
        self.qt.processEvents()
        self.assertTrue(wizard.oauth_guide_btn.isVisible())
        self.assertIn("lépésről lépésre",
                      wizard.oauth_guide_btn.text())
        dialog = app_mod.HelpDialog(wizard, guide_only=True)
        from PyQt6.QtWidgets import QPlainTextEdit
        text = dialog.findChild(QPlainTextEdit).toPlainText()
        self.assertIn("console.cloud.google.com", text)
        dialog.close()
        wizard.close()
        window.close()
        window.deleteLater()
        self.qt.processEvents()
