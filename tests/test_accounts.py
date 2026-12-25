#!/usr/bin/env python3
"""Unit tests for zssync_accounts with a fake rclone runner."""
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import zssync_core as core  # noqa: E402
import zssync_accounts as acc  # noqa: E402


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


class FakeRunner:
    """Simulates rclone config/about/link/lsjson + gio + fusermount."""

    def __init__(self, paths, mounts):
        self.paths = paths
        self.mounts = mounts
        self.calls = []
        self.fail_connect = False
        self.wrong_type = False

    def _config_text(self):
        f = self.paths.rclone_config
        return f.read_text(encoding="utf-8") if f.exists() else ""

    def __call__(self, cmd, input_text=None, timeout=None, env=None):
        self.calls.append((list(cmd), input_text, env))
        if cmd[1:2] == ["obscure"]:
            return core.Result(0, "obscuredvalue\n", "")
        if cmd[1:3] in (["config", "create"], ["config", "update"]):
            remote = cmd[3]
            backend = cmd[4] if cmd[2] == "create" else "drive"
            if self.wrong_type:
                backend = "s3"
            if cmd[2] == "create":
                self.paths.rclone_config.parent.mkdir(parents=True, exist_ok=True)
                with open(self.paths.rclone_config, "a", encoding="utf-8") as fh:
                    fh.write(f"[{remote}]\ntype = {backend}\n"
                             "token = {\"access_token\":\"ya29.SECRET\"}\n")
            if self.fail_connect:
                return core.Result(1, "", "config failed")
            return core.Result(0, json.dumps(
                {"State": "", "Option": None, "Error": ""}), "")
        if cmd[1:3] == ["config", "delete"]:
            remote = cmd[3]
            kept, skip = [], False
            for line in self._config_text().splitlines():
                if line.startswith("["):
                    skip = line.strip() == f"[{remote}]"
                if not skip:
                    kept.append(line)
            self.paths.rclone_config.write_text("\n".join(kept) + "\n",
                                                encoding="utf-8")
            return core.Result(0, "", "")
        if cmd[1:2] == ["about"]:
            return core.Result(0, json.dumps(
                {"total": 1000, "used": 400, "free": 600}), "")
        if cmd[1:2] == ["link"]:
            return core.Result(0, "some notice\nhttps://example.com/share/abc\n", "")
        if cmd[1:2] == ["lsjson"]:
            return core.Result(0, json.dumps(
                [{"Name": "old.txt", "Path": "old.txt", "Size": 3,
                  "IsDir": False}]), "")
        if "fusermount" in cmd[0]:
            self.mounts[0] = ""
            return core.Result(0, "", "")
        return core.Result(0, "", "")


class FakePopen:
    def __init__(self, mounts):
        self.mounts = mounts
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        mount_point = cmd[3]
        escaped = mount_point.replace(" ", chr(92) + "040")
        self.mounts[0] = f"remote: {escaped} fuse.rclone rw 0 0\n"
        return self

    def poll(self):
        return None


class AccountsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = make_paths(self.root)
        self.paths.ensure_private_dirs()
        self.mounts = [""]
        self.runner = FakeRunner(self.paths, self.mounts)
        self.popen = FakePopen(self.mounts)
        self.mgr = acc.AccountManager(
            self.paths, core.Settings(language="hu"), runner=self.runner,
            popen=self.popen, which=lambda name: f"/usr/bin/{name}",
            mounts_text=lambda: self.mounts[0])

    def tearDown(self):
        self.tmp.cleanup()

    # connect_plan (non-interactive state machine, 0.5.3) ----------------
    def test_connect_plan_all_providers(self):
        drive = acc.connect_plan("drive", "r1", client_id="cid",
                                 client_secret="sekret")
        self.assertEqual(drive["params"], {"scope": "drive"})
        self.assertEqual(drive["env"]["RCLONE_DRIVE_CLIENT_SECRET"],
                         "sekret")
        self.assertEqual(drive["persist"]["client_secret"], "sekret")
        self.assertEqual(acc.connect_plan("onedrive", "r2")["params"],
                         {"region": "global"})
        self.assertEqual(acc.connect_plan("box", "r3")["params"],
                         {"box_sub_type": "user"})
        mega = acc.connect_plan("mega", "r4", user="u@example.hu",
                                password="pw123", twofa="123456")
        self.assertEqual(mega["params"], {})  # audit 27: e-mail via env, not argv
        self.assertEqual(mega["env"]["RCLONE_MEGA_USER"], "u@example.hu")
        self.assertEqual(mega["obscure"], {"pass": "pw123"})
        self.assertEqual(mega["persist"]["2fa"], "123456")
        crypt = acc.connect_plan("crypt", "r5", password="longenough",
                                 base_remote="base1")
        self.assertEqual(crypt["params"]["remote"], "base1:ZsSyncVault")
        self.assertEqual(crypt["obscure"], {"password": "longenough"})
        crypt2 = acc.connect_plan("crypt", "r5", password="longenough",
                                  password2="saltpw", base_remote="base1",
                                  vault_path="Vault")
        self.assertEqual(crypt2["obscure"]["password2"], "saltpw")
        for plan in (drive, mega, crypt):
            self.assertNotIn("sekret", str(plan["params"]))
            self.assertNotIn("pw123", str(plan["params"]))

    def test_connect_plan_invalid(self):
        with self.assertRaises(ValueError):
            acc.connect_plan("nope", "r1")
        with self.assertRaises(ValueError):
            acc.connect_plan("drive", "bad:name")
        with self.assertRaises(ValueError):
            acc.connect_plan("drive", "r1", client_id="only")
        with self.assertRaises(ValueError):
            acc.connect_plan("mega", "r1", user="u@example.hu")
        with self.assertRaises(ValueError):
            acc.connect_plan("crypt", "r1", password="longenough",
                             base_remote="b", vault_path="../escape")
        with self.assertRaises(ValueError):
            acc.connect_plan("mega", "r1", user="u", password="a\nb")

    def test_providers_table(self):
        self.assertEqual(set(acc.PROVIDERS),
                         {"drive", "onedrive", "mega", "box", "crypt", "nas"})
        for info in acc.PROVIDERS.values():
            self.assertIn("hu", info["label"])
            self.assertIn("en", info["label"])
            for key in ("backend", "oauth", "web_url", "trash_url",
                        "share_supported", "about_supported"):
                self.assertIn(key, info)

    # store + migration -----------------------------------------------------
    def test_store_roundtrip_and_permissions(self):
        store = acc.AccountStore(self.paths)
        account = acc.Account(id="a1", provider="drive", label="Drive",
                              remote="zssync-drive-a1",
                              mount_point=str(self.root / "Drive"),
                              created=123.0)
        store.add(account)
        self.assertEqual(store.get("a1").label, "Drive")
        self.assertEqual(len(store.list()), 1)
        mode = stat.S_IMODE(os.stat(self.paths.accounts_file).st_mode)
        self.assertEqual(mode, 0o600)
        with self.assertRaises(core.ZsSyncError):
            store.add(account)
        self.assertTrue(store.remove("a1"))
        self.assertFalse(store.remove("a1"))
        self.assertEqual(store.list(), [])

    def test_legacy_migration(self):
        store = acc.AccountStore(self.paths)
        self.assertIsNone(store.migrate_legacy())
        self.paths.rclone_config.write_text(
            "[zssync-gdrive]\ntype = drive\n", encoding="utf-8")
        migrated = store.migrate_legacy()
        self.assertIsNotNone(migrated)
        self.assertEqual(migrated.provider, "drive")
        self.assertEqual(migrated.remote, "zssync-gdrive")
        self.assertEqual(migrated.mount_point,
                         str(self.root / "Google Drive"))
        self.assertIsNone(store.migrate_legacy())  # only once
        self.assertEqual(len(self.mgr.accounts()), 1)

    def test_slugify_and_unique_id(self):
        self.assertEqual(acc.slugify("Céges Drive Ő"), "ceges-drive-o")
        store = acc.AccountStore(self.paths)
        store.add(acc.Account(id="drive", provider="drive", label="Drive",
                              remote="r", mount_point="/tmp/x"))
        self.assertEqual(acc.unique_account_id(store, "drive", "Drive"),
                         "drive-2")

    # connect / disconnect flow ---------------------------------------------
    def test_connect_mount_unmount_disconnect(self):
        account = self.mgr.connect_account(
            "drive", "Google Drive", client_id="cid",
            client_secret="GOCSPX-secret")
        self.assertEqual(account.remote, "zssync-drive-google-drive")
        self.assertEqual(account.mount_point, str(self.root / "Google Drive"))
        for cmd, _inp, *_rest in self.runner.calls:
            self.assertNotIn("GOCSPX-secret", " ".join(cmd))
        envs = [env for _cmd, _inp, env in self.runner.calls if env]
        self.assertTrue(any("GOCSPX-secret" in env.values() for env in envs))
        config_text = self.paths.rclone_config.read_text(encoding="utf-8")
        self.assertIn("client_secret = GOCSPX-secret", config_text)
        self.assertEqual(self.mgr.state(account), core.State.CONNECTED)
        # 0.5.5 (item 17): no GTK bookmark duplicate; the Devices
        # entry is the single sidebar entry.
        if self.paths.bookmarks_file.exists():
            self.assertNotIn(
                "Google%20Drive",
                self.paths.bookmarks_file.read_text(encoding="utf-8"))
        mode = stat.S_IMODE(os.stat(self.paths.rclone_config).st_mode)
        self.assertEqual(mode, 0o600)

        self.mgr.mount_account(account.id)
        self.assertTrue(self.mgr.is_mounted_account(account))
        self.assertEqual(self.mgr.state(account), core.State.MOUNTED)
        mount_cmd = self.popen.calls[-1]
        self.assertIn(str(self.paths.cache_dir / account.id), mount_cmd)
        self.assertIn(f"rclone-{account.id}.log", " ".join(mount_cmd))
        self.mgr.mount_account(account.id)  # no double mount
        self.assertEqual(len(self.popen.calls), 1)

        self.mgr.unmount_account(account.id)
        self.assertFalse(self.mgr.is_mounted_account(account))

        # pinned copies survive disconnect
        pinned = self.paths.pinned_dir / account.id / "keep.txt"
        pinned.parent.mkdir(parents=True, exist_ok=True)
        pinned.write_text("offline", encoding="utf-8")
        self.mgr.disconnect_account(account.id)
        self.assertEqual(self.mgr.accounts(), [])
        self.assertTrue(pinned.exists())
        if self.paths.bookmarks_file.exists():
            self.assertNotIn(
                "Google",
                self.paths.bookmarks_file.read_text(encoding="utf-8"))
        self.assertFalse(core.remote_exists(self.paths.rclone_config,
                                            account.remote, None))

    def test_connect_duplicate_label_refused(self):
        self.mgr.connect_account("drive", "Drive")
        with self.assertRaises(core.ZsSyncError) as ctx:
            self.mgr.connect_account("onedrive", "drive")
        self.assertEqual(ctx.exception.key, "err_account_exists")

    def test_connect_failure_cleans_partial_remote(self):
        self.runner.wrong_type = True
        with self.assertRaises(core.ZsSyncError) as ctx:
            self.mgr.connect_account("box", "Box")
        self.assertEqual(ctx.exception.key, "err_connect_failed")
        self.assertEqual(self.mgr.accounts(), [])
        delete_calls = [c for c, _i, *_r in self.runner.calls
                        if c[1:3] == ["config", "delete"]]
        self.assertTrue(delete_calls)

    def test_connect_mega_secret_never_in_argv(self):
        account = self.mgr.connect_account(
            "mega", "MEGA", user="u@example.hu", password="mega-pw-123")
        for cmd, _inp, *_rest in self.runner.calls:
            self.assertNotIn("mega-pw-123", " ".join(cmd))
        self.assertEqual(account.provider, "mega")

    def test_mount_command_per_account(self):
        account = acc.Account(id="a1", provider="box", label="Box",
                              remote="zssync-box-a1",
                              mount_point=str(self.root / "Box"))
        cmd = acc.build_account_mount_command(
            "/usr/bin/rclone", self.paths, core.Settings(), account, 5)
        joined = " ".join(cmd)
        self.assertIn("zssync-box-a1:", joined)
        self.assertIn("--vfs-cache-max-size 5G", joined)
        self.assertIn(str(self.paths.cache_dir / "a1"), joined)
        self.assertIn("rclone-a1.log", joined)

    # about / share / trash ---------------------------------------------------
    def test_about_share_trash(self):
        account = self.mgr.connect_account("drive", "Google Drive")
        about = self.mgr.about(account)
        self.assertEqual(about["free"], 600)
        url = self.mgr.share_link(account, "Documents/report.pdf", "public_view")
        self.assertEqual(url, "https://example.com/share/abc")
        trash = self.mgr.trash_list(account)
        self.assertEqual(trash[0]["Name"], "old.txt")
        link_calls = [c for c, _i, *_r in self.runner.calls if c[1:2] == ["link"]]
        self.assertIn(f"{account.remote}:Documents/report.pdf", link_calls[0])

    def test_share_and_trash_unsupported(self):
        mega = self.mgr.connect_account("mega", "MEGA", user="u@example.hu",
                                        password="pw123456")
        with self.assertRaises(core.ZsSyncError) as ctx:
            self.mgr.share_link(mega, "file.txt")
        self.assertEqual(ctx.exception.key, "err_share_unsupported")
        with self.assertRaises(core.ZsSyncError) as ctx:
            self.mgr.trash_list(mega)
        self.assertEqual(ctx.exception.key, "err_trash_unsupported")

    def test_share_relpath_traversal_refused(self):
        account = self.mgr.connect_account("drive", "Google Drive")
        with self.assertRaises(core.ZsSyncError):
            self.mgr.share_link(account, "../secret")

    # crypt -------------------------------------------------------------------
    def test_crypt_gates(self):
        base = self.mgr.connect_account("drive", "Google Drive")
        with self.assertRaises(core.ZsSyncError) as ctx:
            self.mgr.create_crypt_account(base.id, "Titkos", "longenough")
        self.assertEqual(ctx.exception.key, "err_crypt_confirm")
        with self.assertRaises(core.ZsSyncError) as ctx:
            self.mgr.create_crypt_account(base.id, "Titkos", "short",
                                          confirmed=True)
        self.assertEqual(ctx.exception.key, "err_crypt_password_short")
        crypt = self.mgr.create_crypt_account(
            base.id, "Titkos", "longenough", confirmed=True)
        self.assertEqual(crypt.provider, "crypt")
        for cmd, _inp, *_rest in self.runner.calls:
            self.assertNotIn("longenough", " ".join(cmd))
        self.assertIsNone(self.mgr.about(crypt))


if __name__ == "__main__":
    unittest.main()
