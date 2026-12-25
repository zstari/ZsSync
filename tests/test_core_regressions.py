#!/usr/bin/env python3
"""Regression tests for the 0.5.1 core fixes (bug hunt 2026-12-23).

Each test names the bug it guards. Fake runners only; the real-rclone
bisync/crypt flow lives in test_bisync_real.py.
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import zssync_core as core  # noqa: E402
import zssync_accounts as acc  # noqa: E402
import zssync_sync as sync  # noqa: E402
from test_accounts import make_paths  # noqa: E402


class FakeRunner:
    """Config/about/lsf/backend/bisync/lsjson/copy/link simulator."""

    def __init__(self, paths):
        self.paths = paths
        self.calls = []
        self.about_rc = 0
        self.about_out = json.dumps({"total": 1000, "used": 1, "free": 999})
        self.vault_listing = ""
        self.vault_rc = 0
        self.bisync_rc = 0
        self.bisync_out = "NOTICE: a.txt: Copied (new)\n"
        self.delete_rc = 0
        self.copy_rc = 0
        self.remote_files = []  # lsjson recursive result

    def _append_remote(self, remote, backend):
        self.paths.rclone_config.parent.mkdir(parents=True, exist_ok=True)
        with open(self.paths.rclone_config, "a", encoding="utf-8") as fh:
            fh.write(f"[{remote}]\ntype = {backend}\n"
                     'token = {"access_token":"ya29.SECRET"}\n')

    def __call__(self, cmd, input_text=None, timeout=None, env=None):
        self.calls.append((list(cmd), input_text, env))
        verb = cmd[1] if len(cmd) > 1 else ""
        if verb == "obscure":
            return core.Result(0, "obscuredvalue\n", "")
        if cmd[1:3] in (["config", "create"], ["config", "update"]):
            if cmd[2] == "create":
                self._append_remote(cmd[3], cmd[4])
            return core.Result(0, json.dumps(
                {"State": "", "Option": None, "Error": ""}), "")
        if cmd[1:3] == ["config", "delete"]:
            if self.delete_rc:
                return core.Result(self.delete_rc, "", "delete failed")
            remote = cmd[3]
            kept, skip = [], False
            text = self.paths.rclone_config.read_text(encoding="utf-8") \
                if self.paths.rclone_config.exists() else ""
            for line in text.splitlines():
                if line.startswith("["):
                    skip = line.strip() == f"[{remote}]"
                if not skip:
                    kept.append(line)
            self.paths.rclone_config.write_text("\n".join(kept) + "\n",
                                                encoding="utf-8")
            return core.Result(0, "", "")
        if verb == "about":
            return core.Result(self.about_rc, self.about_out,
                               "login failed" if self.about_rc else "")
        if verb == "backend":
            return core.Result(0, "Name: Personal\n"
                               "user@example.hu\n", "")
        if verb == "lsf":
            return core.Result(self.vault_rc, self.vault_listing,
                               "directory not found" if self.vault_rc else "")
        if verb == "lsd":
            return core.Result(0, "", "")
        if verb == "mkdir":
            return core.Result(0, "", "")
        if verb == "lsjson":
            if "--stat" in cmd:
                return core.Result(0, json.dumps(
                    {"IsDir": False, "Size": 14}), "")
            return core.Result(0, json.dumps(self.remote_files), "")
        if verb in ("copy", "copyto"):
            if self.copy_rc:
                return core.Result(self.copy_rc, "",
                                   "quota exceeded client_secret: abc123")
            dest = Path(cmd[3])
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text("pinned content", encoding="utf-8")
            return core.Result(0, "", "")
        if verb == "bisync":
            return core.Result(self.bisync_rc, self.bisync_out, "")
        if "fusermount" in cmd[0]:
            return core.Result(0, "", "")
        return core.Result(0, "", "")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = make_paths(self.root)
        self.paths.ensure_private_dirs()
        self.settings = core.Settings(language="hu", notifications=False)
        self.runner = FakeRunner(self.paths)
        self.mounts = [""]
        self.mgr = acc.AccountManager(
            self.paths, self.settings, runner=self.runner,
            which=lambda name: f"/usr/bin/{name}",
            mounts_text=lambda: self.mounts[0])
        self.account = acc.Account(
            id="google-drive", provider="drive", label="Google Drive",
            remote="zssync-drive-google-drive",
            mount_point=str(self.root / "Google Drive"), created=1.0)
        self.mgr.store.add(self.account)
        Path(self.account.mount_point).mkdir(parents=True, exist_ok=True)
        self.paths.rclone_config.write_text(
            "[zssync-drive-google-drive]\ntype = drive\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def make_folder(self, name="Documents", remote="Documents"):
        local = self.root / name
        local.mkdir(parents=True, exist_ok=True)
        return sync.add_sync_folder(self.paths, sync.SyncFolderStore(self.paths),
                                    [self.account], local,
                                    self.account.id, remote)


class CoreFixesTest(Base):
    def test_redact_all_shapes(self):  # magas 11
        samples = [
            "client_secret: abc123 keep=1",
            "client_secret=abc123",
            '{"client_secret":"abc123","token":{"access_token":"AAA",'
            '"refresh_token":"BBB"}}',
            "Authorization: Basic dXNlcjpwYXNz",
            "Authorization: Bearer abc.def.ghi",
            "password: hunter2 password2=xyz pass: qqq",
            "https://user:p4ss@example.com/?token=zzz&ok=1",
            "cookie: sessionid=abc123",
            "api_key: AKIA1234567890ABCDEF",
        ]
        for sample in samples:
            out = core.redact(sample)
            for secret in ("abc123", "AAA", "BBB", "dXNlcjpwYXNz",
                           "abc.def.ghi", "hunter2", "xyz", "qqq", "p4ss",
                           "zzz", "AKIA1234567890ABCDEF"):
                self.assertNotIn(secret, out, sample)
        self.assertIn("keep=1", core.redact(samples[0]))
        # error details + notifications are redacted at the source
        err = core.ZsSyncError("err_sync_failed",
                               detail="client_secret: abc123")
        self.assertNotIn("abc123", err.fmt["detail"])

    def test_atomic_write_fsync_and_symlink_refusal(self):
        target = self.root / "state.json"
        core._atomic_write(target, "{}\n", 0o600)
        self.assertEqual(target.read_text(encoding="utf-8"), "{}\n")
        link = self.root / "link.json"
        link.symlink_to(target)
        with self.assertRaises(OSError):
            core._atomic_write(link, "evil", 0o600)
        self.assertEqual(target.read_text(encoding="utf-8"), "{}\n")

    def test_settings_salvage_and_update_only_after_save(self):
        self.paths.settings_file.write_text(
            '{"language": "hu", "cache_max_gb": "broken", '
            '"poll_interval_minutes": 9}', encoding="utf-8")
        loaded = core.load_settings(self.paths)
        self.assertEqual(loaded.language, "hu")          # valid field kept
        self.assertEqual(loaded.poll_interval_minutes, 9)
        self.assertEqual(loaded.cache_max_gb, 20.0)     # broken -> default
        self.assertTrue(list(self.paths.config_dir.glob(
            "settings.json.corrupt-*")))
        current = core.Settings(cache_max_gb=5)
        with self.assertRaises(ValueError):
            core.update_settings(self.paths, current, cache_max_gb=0)
        self.assertEqual(current.cache_max_gb, 5)        # untouched
        updated = core.update_settings(self.paths, current, cache_max_gb=7)
        self.assertEqual(updated.cache_max_gb, 7)
        self.assertEqual(current.cache_max_gb, 5)
        self.assertEqual(core.load_settings(self.paths).cache_max_gb, 7)

    def test_classify_error_keys_bilingual(self):
        self.assertEqual(core.classify_error("quota exceeded"),
                         "err_cloud_full")
        self.assertEqual(core.classify_error("invalid_grant"),
                         "err_token_expired")
        self.assertEqual(core.classify_error("no space left on device"),
                         "err_disk_full")
        self.assertEqual(core.classify_error("must run --resync"),
                         "err_resync_needed")
        self.assertEqual(core.classify_error("dial tcp: no such host"),
                         "err_network")
        for key in ("err_cloud_full", "err_auth_expired", "err_disk_full",
                    "err_resync_needed", "err_network", "err_max_delete",
                    "err_preview_stale", "err_sync_folder_forbidden"):
            self.assertIn(key, core.STRINGS["hu"])
            self.assertIn(key, core.STRINGS["en"])

    def test_kill_process_group_no_orphan(self):  # magas 9
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(60)"],
            start_new_session=True)
        self.assertTrue(core.kill_process_group(proc, grace_seconds=2))
        self.assertIsNotNone(proc.poll())

    def test_log_rotation_and_global_cache_limit(self):  # magas 10
        log = self.paths.log_dir / "rclone-x.log"
        log.write_text("x" * 2000, encoding="utf-8")
        self.assertTrue(core.rotate_log_file(log, max_bytes=1000))
        self.assertTrue((self.paths.log_dir / "rclone-x.log.1").exists())
        settings = core.Settings(cache_max_gb=20)
        self.assertEqual(core.cache_limit_per_account_gb(settings, 4), 5.0)
        self.assertEqual(core.cache_limit_per_account_gb(settings, 1), 20.0)

    def test_remote_option_whitelist(self):
        self.paths.rclone_config.write_text(
            "[r1]\ntype = crypt\nremote = base:Vault\n"
            "password = secret\n", encoding="utf-8")
        self.assertEqual(core.remote_option(self.paths.rclone_config,
                                            "r1", "remote"), "base:Vault")
        with self.assertRaises(ValueError):
            core.remote_option(self.paths.rclone_config, "r1", "password")
        self.assertEqual(core.remote_section_names(self.paths.rclone_config),
                         ["r1"])


class AccountFixesTest(Base):
    def test_connect_never_deletes_preexisting_remote(self):  # kritikus 3
        self.paths.rclone_config.write_text(
            "[zssync-box-box]\ntype = box\ntoken = keepme\n",
            encoding="utf-8")
        account = self.mgr.connect_account("box", "Box")
        # stepped aside to a fresh remote; orphan reported, untouched
        self.assertEqual(account.remote, "zssync-box-box-2")
        self.assertEqual(self.mgr.last_connect_info["orphan_remote"],
                         "zssync-box-box")
        self.assertIn("keepme",
                      self.paths.rclone_config.read_text(encoding="utf-8"))
        self.assertIn("zssync-box-box", self.mgr.orphan_remotes())
        with self.assertRaises(core.ZsSyncError):  # needs confirmation
            self.mgr.remove_orphan_remote("zssync-box-box")
        self.mgr.remove_orphan_remote("zssync-box-box", confirmed=True)
        self.assertNotIn("keepme",
                         self.paths.rclone_config.read_text(encoding="utf-8"))

    def test_wrong_mega_password_creates_no_account(self):  # magas 13
        self.runner.about_rc = 1
        with self.assertRaises(core.ZsSyncError) as ctx:
            self.mgr.connect_account("mega", "MEGA", user="u@example.hu",
                                     password="wrong-password")
        self.assertEqual(ctx.exception.key, "err_connect_validation")
        self.assertEqual([a.id for a in self.mgr.store.load()],
                         ["google-drive"])
        self.assertNotIn("zssync-mega-mega",
                         core.remote_section_names(self.paths.rclone_config))

    def test_onedrive_drive_info_and_confirmation(self):  # magas 13
        seen = {}

        def confirm(info):
            seen.update(info)
            return False

        with self.assertRaises(core.ZsSyncError) as ctx:
            self.mgr.connect_account("onedrive", "OneDrive",
                                     drive_confirm=confirm)
        self.assertEqual(ctx.exception.key, "err_drive_not_confirmed")
        self.assertEqual(seen.get("drive_email"), "user@example.hu")
        self.assertEqual(seen.get("drive_name"), "Personal")
        self.assertNotIn("zssync-onedrive-onedrive",
                         core.remote_section_names(self.paths.rclone_config))
        account = self.mgr.connect_account(
            "onedrive", "OneDrive", drive_confirm=lambda info: True)
        self.assertEqual(account.drive_email, "user@example.hu")

    def test_disconnect_honest_and_legacy_no_resurrection(self):  # magas 8
        self.runner.delete_rc = 1
        with self.assertRaises(core.ZsSyncError) as ctx:
            self.mgr.disconnect_account(self.account.id)
        self.assertEqual(ctx.exception.key, "err_disconnect_failed")
        self.assertIsNotNone(self.mgr.store.get(self.account.id))  # kept
        self.runner.delete_rc = 0
        self.mgr.disconnect_account(self.account.id)
        self.assertIsNone(self.mgr.store.get(self.account.id))
        # legacy remote reappearing must not resurrect an account
        self.paths.rclone_config.write_text(
            "[zssync-gdrive]\ntype = drive\n", encoding="utf-8")
        self.mgr.store.save([])
        core._atomic_write(self.paths.legacy_tombstone_file, "x\n", 0o600)
        self.assertIsNone(self.mgr.store.migrate_legacy())
        self.assertEqual(self.mgr.accounts(), [])

    def test_crypt_traps(self):  # magas 12
        crypt = self.mgr.create_crypt_account(
            self.account.id, "Titkos", "longenough", confirmed=True)
        self.assertEqual(crypt.base_account_id, self.account.id)
        self.assertEqual(crypt.vault_path, "ZsSyncVault")
        with self.assertRaises(core.ZsSyncError) as ctx:  # same vault
            self.mgr.create_crypt_account(
                self.account.id, "Titkos2", "longenough", confirmed=True)
        self.assertEqual(ctx.exception.key, "err_crypt_vault_exists")
        with self.assertRaises(core.ZsSyncError) as ctx:  # base in use
            self.mgr.disconnect_account(self.account.id)
        self.assertEqual(ctx.exception.key, "err_crypt_base_in_use")
        self.runner.vault_listing = "existing.txt\n"      # non-empty vault
        with self.assertRaises(core.ZsSyncError) as ctx:
            self.mgr.create_crypt_account(
                self.account.id, "Titkos3", "longenough", confirmed=True,
                vault_path="OtherVault")
        self.assertEqual(ctx.exception.key, "err_crypt_vault_not_empty")
        allowed = self.mgr.create_crypt_account(
            self.account.id, "Titkos3", "longenough", confirmed=True,
            vault_path="OtherVault", allow_nonempty_vault=True)
        self.assertEqual(allowed.vault_path, "OtherVault")

    def test_mount_timeout_kills_process(self):  # magas 9
        killed = []

        class FakeProc:
            pid = 999999

            def poll(self):
                return None

            def terminate(self):
                killed.append("terminate")

            def kill(self):
                killed.append("kill")

            def wait(self, timeout=None):
                raise subprocess.TimeoutExpired("rclone", timeout)

        self.mgr.popen = lambda cmd, **kw: FakeProc()
        with self.assertRaises(core.ZsSyncError) as ctx:
            self.mgr.mount_account(self.account.id, wait_seconds=0.3)
        self.assertEqual(ctx.exception.key, "err_mount_timeout")
        self.assertTrue(killed)
        self.assertNotIn(self.account.id, self.mgr._mount_procs)

    def test_tampered_accounts_salvaged_elementwise(self):  # magas 18
        good = self.account.to_dict()
        bad = dict(good, id="../escape", label="Evil")
        self.paths.accounts_file.write_text(
            json.dumps({"accounts": [bad, good]}), encoding="utf-8")
        loaded = self.mgr.store.load()
        self.assertEqual([a.id for a in loaded], ["google-drive"])
        self.assertTrue(list(self.paths.config_dir.glob(
            "accounts.json.corrupt-*")))


class SyncFolderFixesTest(Base):
    def test_forbidden_sync_folders(self):  # kritikus 1+2
        store = sync.SyncFolderStore(self.paths)
        candidates = [
            self.paths.config_dir,                 # tokens!
            self.paths.data_dir,
            self.paths.cache_dir,
            self.root,                             # home root
            self.root / ".config",                 # ancestor of config
            Path(self.account.mount_point),        # the mount itself
        ]
        (self.root / ".ssh").mkdir(exist_ok=True)
        candidates.append(self.root / ".ssh")
        inside_mount = Path(self.account.mount_point) / "sub"
        inside_mount.mkdir(exist_ok=True)
        candidates.append(inside_mount)
        for candidate in candidates:
            candidate.mkdir(parents=True, exist_ok=True)
            with self.assertRaises(core.ZsSyncError, msg=str(candidate)):
                sync.add_sync_folder(self.paths, store, [self.account],
                                     candidate, self.account.id, "X")
        # symlink into the mount / config
        link = self.root / "innocent"
        link.symlink_to(self.paths.config_dir)
        with self.assertRaises(core.ZsSyncError) as ctx:
            sync.add_sync_folder(self.paths, store, [self.account], link,
                                 self.account.id, "X")
        self.assertEqual(ctx.exception.key, "err_sync_folder_symlink")

    def test_nested_local_and_remote_rejected(self):  # kritikus 2
        self.make_folder()
        store = sync.SyncFolderStore(self.paths)
        other_local = self.root / "Other"
        other_local.mkdir()
        with self.assertRaises(core.ZsSyncError) as ctx:
            sync.add_sync_folder(self.paths, store, [self.account],
                                 other_local, self.account.id,
                                 "Documents/sub")
        self.assertEqual(ctx.exception.key,
                         "err_sync_folder_remote_overlap")
        with self.assertRaises(core.ZsSyncError):
            sync.add_sync_folder(self.paths, store, [self.account],
                                 other_local, self.account.id, "documents")

    def test_folder_swapped_for_symlink_refused_at_run(self):
        folder = self.make_folder()
        local = Path(folder.local_path)
        local.rmdir()
        local.symlink_to(self.paths.config_dir)
        with self.assertRaises(core.ZsSyncError) as ctx:
            sync.preview_sync(self.mgr, folder, self.account)
        self.assertEqual(ctx.exception.key, "err_sync_folder_symlink")

    def test_preview_token_binding_and_stale_detection(self):  # kritikus 4
        folder = self.make_folder()
        (Path(folder.local_path) / "a.txt").write_text("a", encoding="utf-8")
        with self.assertRaises(core.ZsSyncError):  # approved alone is not enough
            sync.run_sync(self.mgr, folder, self.account, approved=True)
        preview = sync.preview_sync(self.mgr, folder, self.account)
        self.assertTrue(preview["ok"])
        self.assertTrue(preview["preview_token"])
        self.assertEqual(preview["counts"]["copy"], 1)
        (Path(folder.local_path) / "b.txt").write_text("b", encoding="utf-8")
        with self.assertRaises(core.ZsSyncError) as ctx:  # changed meanwhile
            sync.run_sync(self.mgr, folder, self.account, approved=True,
                          preview_token=preview["preview_token"])
        self.assertEqual(ctx.exception.key, "err_preview_stale")
        preview = sync.preview_sync(self.mgr, folder, self.account)
        result = sync.run_sync(self.mgr, folder, self.account, approved=True,
                               preview_token=preview["preview_token"])
        self.assertTrue(result["ok"])

    def test_failed_preview_not_approvable(self):
        folder = self.make_folder()
        self.runner.bisync_rc = 1
        self.runner.bisync_out = "quota exceeded\n"
        preview = sync.preview_sync(self.mgr, folder, self.account)
        self.assertFalse(preview["ok"])
        self.assertIsNone(preview["preview_token"])
        self.assertEqual(preview["error_key"], "err_cloud_full")
        with self.assertRaises(core.ZsSyncError):
            sync.run_sync(self.mgr, folder, self.account, approved=True,
                          preview_token="whatever")

    def test_interrupted_marker_requires_preview_recovery(self):
        folder = self.make_folder()
        folder.first_sync_done = True
        sync.SyncFolderStore(self.paths).save([folder])
        state = sync._load_sync_state(self.paths, folder)
        state["in_progress"] = {"started": time.time() - 60, "pid": 1}
        sync._save_sync_state(self.paths, folder, state)
        self.assertIsNotNone(sync.detect_interrupted_sync(self.paths, folder))
        with self.assertRaises(core.ZsSyncError) as ctx:
            sync.run_sync(self.mgr, folder, self.account)
        self.assertEqual(ctx.exception.key, "err_preview_required")
        preview = sync.preview_sync(self.mgr, folder, self.account)
        self.assertTrue(preview["interrupted"])
        self.assertTrue(preview["resync"])
        result = sync.run_sync(self.mgr, folder, self.account, approved=True,
                               preview_token=preview["preview_token"])
        self.assertTrue(result["ok"])
        self.assertIsNone(sync.detect_interrupted_sync(self.paths, folder))

    def test_empty_local_side_needs_preview(self):
        folder = self.make_folder()
        folder.first_sync_done = True
        sync.SyncFolderStore(self.paths).save([folder])
        self.runner.remote_files = [{"Path": "keep.txt", "Size": 3}]
        with self.assertRaises(core.ZsSyncError) as ctx:
            sync.run_sync(self.mgr, folder, self.account)
        self.assertEqual(ctx.exception.key, "err_preview_required")
        preview = sync.preview_sync(self.mgr, folder, self.account)
        self.assertEqual(preview["empty_side"], "local")
        self.assertTrue(preview["resync"])

    def test_max_delete_is_proportional_percent(self):
        folder = self.make_folder()
        cmd = sync.build_bisync_command("/usr/bin/rclone", self.paths,
                                        self.settings, folder, self.account)
        self.assertEqual(cmd[cmd.index("--max-delete") + 1], "50")
        folder.first_sync_done = True
        sync.SyncFolderStore(self.paths).save([folder])
        self.runner.bisync_rc = 1
        self.runner.bisync_out = "Failed: --max-delete exceeded\n"
        result = sync.run_sync(self.mgr, folder, self.account)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_key"], "err_max_delete")
        self.assertTrue(result["requires_preview"])

    def test_filename_traps_block_preview(self):
        folder = self.make_folder()
        local = Path(folder.local_path)
        (local / "trailing.txt ").write_text("x", encoding="utf-8")
        (local / "Report.txt").write_text("x", encoding="utf-8")
        (local / "report.txt").write_text("x", encoding="utf-8")
        nfd = unicodedata.normalize("NFD", "árvíz.txt")
        nfc = unicodedata.normalize("NFC", "árvíz.txt")
        if nfd != nfc:
            (local / nfd).write_text("x", encoding="utf-8")
            (local / nfc).write_text("x", encoding="utf-8")
        preview = sync.preview_sync(self.mgr, folder, self.account)
        self.assertFalse(preview["ok"])
        self.assertEqual(preview["error_key"], "err_filename_traps")
        kinds = {i["kind"] for i in preview["issues"]}
        self.assertIn("filename-trap", kinds)
        self.assertIn("name-collision", kinds)

    def test_excludes_mandatory_secrets(self):
        folder = self.make_folder()
        folder.excludes = ["*.tmp"]  # user removed everything else
        dest = sync.write_excludes_file(self.paths, folder)
        text = dest.read_text(encoding="utf-8")
        for pattern in (".env", "*.key", "*.pem", "id_rsa*", ".ssh/**"):
            self.assertIn(pattern, text)
        self.assertIn(".env", core.DEFAULT_EXCLUDES)

    def test_backup_versions_prune_and_restore_newest(self):
        folder = self.make_folder()
        root = sync.local_backup_dir(folder)
        for stamp, content in (("20260101-000000-001", "old"),
                               ("20260102-000000-001", "mid"),
                               ("20260103-000000-001", "new")):
            version = root / stamp
            version.mkdir(parents=True)
            (version / "doc.txt").write_text(content, encoding="utf-8")
        backups = sync.list_backups(self.paths, folder)
        self.assertEqual([b["version"] for b in backups],
                         ["20260101-000000-001", "20260102-000000-001",
                          "20260103-000000-001"])
        restored = sync.restore_backup(self.paths, folder, "doc.txt")
        self.assertEqual(restored.read_text(encoding="utf-8"), "new")
        settings = core.Settings(backup_keep_versions=1,
                                 backup_max_age_days=3650)
        result = sync.prune_backups(self.paths, folder, settings)
        self.assertEqual(len(result["removed"]), 2)
        self.assertEqual(result["kept"], ["20260103-000000-001"])

    def test_restore_and_pin_symlink_refused(self):
        folder = self.make_folder()
        root = sync.local_backup_dir(folder)
        root.mkdir(parents=True)
        (root / "evil.txt").symlink_to("/etc/passwd")
        with self.assertRaises(core.ZsSyncError):
            sync.restore_backup(self.paths, folder, "evil.txt")
        with self.assertRaises(ValueError):
            sync.pinned_local_path(self.paths, self.account, "../escape")
        bad_account = acc.Account(id="../x", provider="drive", label="X",
                                  remote="r", mount_point="/tmp/x")
        with self.assertRaises(ValueError):
            sync.cache_file_for(self.paths, bad_account, "a.txt")

    def test_pin_partial_verify_and_free_honest(self):
        store = sync.PinStore(self.paths)
        self.runner.copy_rc = 1
        with self.assertRaises(core.ZsSyncError):
            sync.pin_path(self.mgr, self.account, "doc.txt")
        self.assertEqual(store.pin_state(self.account.id, "doc.txt"),
                         "partial")
        self.assertFalse(store.is_pinned(self.account.id, "doc.txt"))
        self.runner.copy_rc = 0
        dest = sync.pin_path(self.mgr, self.account, "doc.txt")
        self.assertTrue(store.is_pinned(self.account.id, "doc.txt"))
        self.assertTrue(store.verify(self.account.id, "doc.txt"))
        dest.write_text("tampered longer content", encoding="utf-8")
        self.assertFalse(store.verify(self.account.id, "doc.txt"))
        result = sync.free_space(self.mgr, self.account, "doc.txt")
        self.assertTrue(result["pinned_removed"])
        self.assertEqual(store.pin_state(self.account.id, "doc.txt"), "none")
        # vanished copy is not a false green tick
        store.add(self.account.id, "ghost.txt")
        self.assertEqual(store.pin_state(self.account.id, "ghost.txt"),
                         "missing")
        self.assertEqual(sync.emblem_state(
            pinned=False, cached=False, syncing=False, error=False,
            partial=True), "error")

    def test_storage_report_pinned_separate(self):
        cache = sync.cache_file_for(self.paths, self.account, "a.txt")
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(b"x" * 100)
        pinned = sync.pinned_local_path(self.paths, self.account, "b.txt")
        pinned.parent.mkdir(parents=True, exist_ok=True)
        pinned.write_bytes(b"y" * 50)
        report = sync.storage_report(self.paths, self.settings,
                                     [self.account])
        self.assertEqual(report["cache_total_bytes"], 100)
        self.assertEqual(report["pinned_total_bytes"], 50)
        self.assertFalse(report["pinned_counts_toward_cache_limit"])

    def test_user_conflict_named_file_not_eternal(self):
        folder = self.make_folder()
        local = Path(folder.local_path)
        (local / "report.txt.conflict1").write_text("mine", encoding="utf-8")
        self.assertEqual(sync.find_conflicts([folder], paths=self.paths), [])
        (local / "report.txt.zssync-conflict1").write_text(
            "bisync", encoding="utf-8")
        conflicts = sync.find_conflicts([folder], paths=self.paths)
        self.assertEqual([c["relpath"] for c in conflicts],
                         ["report.txt.zssync-conflict1"])
        with self.assertRaises(core.ZsSyncError):  # tampered dict
            sync.resolve_conflict(
                self.paths,
                {"original": "/etc/passwd",
                 "conflict_copy": str(local / "report.txt.zssync-conflict1")},
                "conflict", folders=[folder])

    def test_tampered_sync_folders_salvaged(self):
        folder = self.make_folder()
        good = folder.to_dict()
        bad = dict(good, id="bad/id", local_path="/etc")
        self.paths.sync_folders_file.write_text(
            json.dumps({"folders": [bad, good]}), encoding="utf-8")
        loaded = sync.SyncFolderStore(self.paths).load()
        self.assertEqual([f.id for f in loaded], [folder.id])


if __name__ == "__main__":
    unittest.main()
