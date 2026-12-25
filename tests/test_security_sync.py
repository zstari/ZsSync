#!/usr/bin/env python3
"""ZsSync 0.5.9 audit fixes, lane B (sync): regression tests.

Covers audit items 3-8, 14-19, 25, 30 in zssync_sync.py. Fake-runner
tests plus real-rclone tests against a local-path remote (vendor
rclone if present, else ZSSYNC_TEST_RCLONE).
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import zssync_core as core  # noqa: E402
import zssync_accounts as acc  # noqa: E402
import zssync_sync as sync  # noqa: E402
from test_accounts import make_paths  # noqa: E402

VENDOR_RCLONE = (Path(__file__).resolve().parent.parent
                 / "vendor" / "rclone" / "rclone")
RCLONE = os.environ.get("ZSSYNC_TEST_RCLONE", "") or (
    str(VENDOR_RCLONE) if VENDOR_RCLONE.exists() else "")


class FakeRunner:
    """Configurable rclone stand-in; bisync can write its log file."""

    def __init__(self):
        self.calls = []
        self.bisync_rc = 0
        self.bisync_out = "NOTICE: synced\n"
        self.bisync_log = ""
        self.lsjson = {"IsDir": False}
        self.lsjson_seq = None

    def __call__(self, cmd, input_text=None, timeout=None, env=None):
        self.calls.append(list(cmd))
        verb = cmd[1] if len(cmd) > 1 else ""
        if verb == "lsjson":
            if self.lsjson_seq:
                data = self.lsjson_seq.pop(0) \
                    if len(self.lsjson_seq) > 1 else self.lsjson_seq[0]
            else:
                data = self.lsjson
            return core.Result(0, json.dumps(data), "")
        if verb == "bisync":
            if self.bisync_log and "--log-file" in cmd:
                log = Path(cmd[cmd.index("--log-file") + 1])
                log.parent.mkdir(parents=True, exist_ok=True)
                with open(log, "a", encoding="utf-8") as fh:
                    fh.write(self.bisync_log)
            return core.Result(self.bisync_rc, self.bisync_out, "")
        if verb in ("copy", "copyto"):
            dest = Path(cmd[3])
            if verb == "copy":
                dest.mkdir(parents=True, exist_ok=True)
                (dest / "inside.txt").write_text("x", encoding="utf-8")
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text("pinned content", encoding="utf-8")
            return core.Result(0, "", "")
        if verb == "link":
            return core.Result(0, "https://example.com/share/xyz\n", "")
        return core.Result(0, "", "")

    def bisync_calls(self):
        return [c for c in self.calls if c[1:2] == ["bisync"]]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = make_paths(self.root)
        self.paths.ensure_private_dirs()
        self.settings = core.Settings(language="hu", notifications=False)
        self.runner = FakeRunner()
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

    def make_folder(self, name="Documents", remote="Documents",
                    account=None, first_done=False):
        account = account or self.account
        local = self.root / name
        local.mkdir(parents=True, exist_ok=True)
        store = sync.SyncFolderStore(self.paths)
        folder = sync.add_sync_folder(self.paths, store, [account],
                                      local, account.id, remote)
        if first_done:
            folder.first_sync_done = True
            store.save([f if f.id != folder.id else folder
                        for f in store.load()])
        return folder


class ParseAndClassifyTest(Base):
    def test_skipped_dry_run_lines_counted(self):  # audit 4
        lines = [
            "2026/12/24 10:00:00 NOTICE: f1.txt: Skipped delete as "
            "--dry-run is set (size 3)",
            "2026/12/24 10:00:00 NOTICE: f2.txt: Skipped delete as "
            "--dry-run is set (size 3)",
            "2026/12/24 10:00:00 NOTICE: new.txt: Skipped copy as "
            "--dry-run is set (size 4)",
            "2026/12/24 10:00:00 NOTICE: old.txt: Skipped move into "
            "backup dir as --dry-run is set (size 4)",
            "2026/12/24 10:00:00 NOTICE: keep.txt: Skipped move as "
            "--dry-run is set (size 4)",
            "2026/12/24 10:00:00 INFO  : keep.txt: Copied (new)",
            "2026/12/24 10:00:00 INFO  : gone.txt: Deleted",
        ]
        changes, counts = sync._parse_changes(lines)
        self.assertEqual(counts["delete"], 4)
        self.assertEqual(counts["copy"], 2)
        self.assertEqual(counts["move"], 0)
        self.assertEqual(counts["total"], 6)
        self.assertEqual(len(changes), 6)

    def test_classify_sync_error_classes(self):  # audit 5
        cases = {
            "ERROR : Safety abort: too many deletes (>50%)":
                "err_max_delete",
            "Failed to copy: no space left on device": "err_disk_full",
            "preallocate: file too big for remaining disk space":
                "err_disk_full",
            "googleapi: Error 403: storageQuotaExceeded":
                "err_cloud_full",
            "oauth2: cannot fetch token: invalid_grant":
                "err_token_expired",
            "401 Unauthorized": "err_auth_expired",
            "Bisync aborted. Must run --resync to recover.":
                "err_resync_needed",
            "prior lock file found: /x/y.lck": "err_operation_busy",
            "connection refused": "err_network",
            "something else entirely": "err_sync_failed",
        }
        for text, key in cases.items():
            self.assertEqual(sync.classify_sync_error(text), key, text)
            if key not in ("err_network", "err_sync_failed"):
                self.assertIn(key, sync.NON_RETRYABLE_ERRORS, key)

    def test_bisync_command_max_lock_and_checksum(self):  # audit 3+18
        folder = self.make_folder()
        cmd = sync.build_bisync_command("/usr/bin/rclone", self.paths,
                                        self.settings, folder,
                                        self.account)
        self.assertEqual(cmd[cmd.index("--max-lock") + 1], "2h")
        # cloud account: checksum off by default, on when forced
        self.assertNotIn("--compare", cmd)
        cmd = sync.build_bisync_command(
            "/usr/bin/rclone", self.paths, self.settings, folder,
            self.account, checksum=True)
        self.assertIn("size,modtime,checksum", cmd)
        local_account = acc.Account(
            id="local", provider="drive", label="Local",
            remote=str(self.root / "remote"),
            mount_point=str(self.root / "mount2"), created=1.0)
        cmd = sync.build_bisync_command("/usr/bin/rclone", self.paths,
                                        self.settings, folder,
                                        local_account)
        self.assertIn("size,modtime,checksum", cmd)

    def test_messages_bilingual(self):
        for key, entry in sync.SYNC_MESSAGES.items():
            self.assertEqual(set(entry), {"hu", "en"}, key)
            self.assertNotEqual(entry["hu"], entry["en"], key)


class RelpathAndDenylistTest(Base):
    def test_relpath_space_not_renamed(self):  # audit 30
        for bad in (" a.txt", "a.txt ", "dir/ b.txt", " ", "a.txt."):
            with self.assertRaises(ValueError, msg=bad):
                sync.validate_relpath(bad)
        self.assertEqual(sync.validate_relpath("Docs/a.txt"),
                         "Docs/a.txt")
        self.assertEqual(sync.validate_relpath("/Docs//a.txt/"),
                         "Docs/a.txt")
        self.assertEqual(sync.validate_relpath(""), "")

    def test_denylist_case_insensitive_and_expanded(self):  # audit 7
        folder = self.make_folder()
        folder.excludes = ["*.tmp"]  # user removed everything else
        patterns = sync.effective_excludes(folder)
        for rel in (".ENV", "sub/.Env.Local", "RCLONE.CONF", "X.KEY",
                    ".SSH/id_rsa", "sub/.ssh/config", ".envrc",
                    ".git-credentials", "token.json", "sub/TOKEN.JSON",
                    "credentials.json", "client_secret_1.json",
                    ".aws/credentials", "id_ed25519", "wallet.dat",
                    ".kube/config", "secrets.yaml"):
            self.assertTrue(sync._is_excluded(rel, patterns), rel)
        self.assertFalse(sync._is_excluded("report.txt", patterns))
        dest = sync.write_excludes_file(self.paths, folder)
        text = dest.read_text(encoding="utf-8")
        self.assertIn(".env", text)
        self.assertIn(".[eE][nN][vV]", text)

    def test_scan_surfaces_excluded_secrets(self):  # audit 7
        folder = self.make_folder()
        local = Path(folder.local_path)
        (local / ".ENV").write_text("SECRET=1", encoding="utf-8")
        (local / "ok.txt").write_text("x", encoding="utf-8")
        scan = sync.scan_local_folder(folder, paths=self.paths)
        self.assertNotIn(".ENV", scan["files"])
        kinds = {(i["kind"], i["path"]) for i in scan["issues"]}
        self.assertIn(("secret-excluded", ".ENV"), kinds)
        self.assertFalse(any(i["blocking"] for i in scan["issues"]))

    def test_strict_temp_lock_name(self):  # audit 30
        self.assertTrue(sync.strict_temp_lock_name(".~lock.doc.xlsx#"))
        self.assertTrue(sync.strict_temp_lock_name("~$doc.docx"))
        self.assertTrue(sync.strict_temp_lock_name("#doc.txt#"))
        self.assertFalse(sync.strict_temp_lock_name("#notes#"))
        self.assertFalse(sync.strict_temp_lock_name(".#draft"))
        self.assertFalse(sync.strict_temp_lock_name("lock.txt"))
        self.assertFalse(sync.strict_temp_lock_name("~$"))

    def test_scan_truncated_is_blocking(self):  # audit 30
        folder = self.make_folder()
        local = Path(folder.local_path)
        for i in range(5):
            (local / f"f{i}.txt").write_text("x", encoding="utf-8")
        scan = sync.scan_local_folder(folder, max_entries=2,
                                      paths=self.paths)
        self.assertTrue(scan["truncated"])
        self.assertTrue(any(i["kind"] == "scan-truncated"
                            and i["blocking"] for i in scan["issues"]))

    def test_hardlink_to_secret_blocked(self):  # audit 7
        folder = self.make_folder()
        local = Path(folder.local_path)
        os.link(self.paths.rclone_config, local / "innocent.txt")
        scan = sync.scan_local_folder(folder, paths=self.paths)
        self.assertNotIn("innocent.txt", scan["files"])
        self.assertTrue(any(i["kind"] == "hardlink-secret"
                            and i["blocking"] for i in scan["issues"]))

    def test_bind_mount_subfolder_blocked(self):  # audit 7
        folder = self.make_folder()
        local = Path(folder.local_path)
        (local / "bound").mkdir()
        (local / "bound" / "x.txt").write_text("x", encoding="utf-8")
        with mock.patch.object(sync, "_mountpoints_within",
                               return_value={local / "bound"}):
            scan = sync.scan_local_folder(folder, paths=self.paths)
        self.assertTrue(any(i["kind"] == "bind-mount"
                            and i["blocking"] for i in scan["issues"]))
        self.assertNotIn("bound/x.txt", scan["files"])

    def test_mountinfo_parser(self):  # audit 7
        root = self.root / "syncroot"
        (root / "bound dir").mkdir(parents=True)
        mountinfo = self.root / "mountinfo"
        mountinfo.write_text(
            f"36 25 0:32 / {root} rw - tmpfs tmpfs rw\n"
            f"37 36 0:33 / {root}/bound\\040dir rw - tmpfs tmpfs rw\n"
            "38 25 0:34 / /elsewhere rw - tmpfs tmpfs rw\n",
            encoding="utf-8")
        found = sync._mountpoints_within(root, str(mountinfo))
        self.assertEqual(found, {root / "bound dir"})


class DirtyCacheTest(Base):
    def _dirty_meta(self, rel="doc.txt", content='{"Dirty": true}'):
        meta = (self.paths.cache_dir / self.account.id / "vfsMeta"
                / self.account.remote / rel)
        meta.parent.mkdir(parents=True, exist_ok=True)
        meta.write_text(content, encoding="utf-8")
        cached = sync.cache_file_for(self.paths, self.account, rel)
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_text("only copy", encoding="utf-8")
        return cached

    def test_free_space_refuses_dirty_cache(self):  # audit 6
        sync.pin_path(self.mgr, self.account, "doc.txt")
        cached = self._dirty_meta()
        self.assertEqual(
            sync.dirty_cache_files(self.paths, self.account, "doc.txt"),
            ["doc.txt"])
        with self.assertRaises(core.ZsSyncError) as ctx:
            sync.free_space(self.mgr, self.account, "doc.txt")
        self.assertEqual(ctx.exception.key, "err_cache_dirty")
        self.assertTrue(cached.exists())  # only copy untouched
        self.assertTrue(sync.PinStore(self.paths).is_pinned(
            self.account.id, "doc.txt"))

    def test_free_space_mounted_keeps_dirty_cache(self):  # audit 6
        sync.pin_path(self.mgr, self.account, "doc.txt")
        cached = self._dirty_meta()
        escaped = self.account.mount_point.replace(" ", chr(92) + "040")
        self.mounts[0] = f"r: {escaped} fuse.rclone rw 0 0\n"
        result = sync.free_space(self.mgr, self.account, "doc.txt")
        self.assertTrue(cached.exists())
        self.assertEqual(result["dirty_pending_upload"], ["doc.txt"])

    def test_unparsable_meta_counts_dirty(self):  # audit 6
        self._dirty_meta(content="not json")
        self.assertEqual(
            sync.dirty_cache_files(self.paths, self.account), ["doc.txt"])


class BackupTest(Base):
    def _versions(self, folder, stamps):
        root = sync.local_backup_dir(folder)
        for stamp in stamps:
            version = root / stamp
            version.mkdir(parents=True)
            (version / "doc.txt").write_text(stamp, encoding="utf-8")
        return root

    def test_prune_never_before_30_days(self):  # audit 8
        folder = self.make_folder()
        today = time.strftime("%Y%m%d-%H%M%S")
        stamps = [f"{today}-{i:03d}" for i in range(6)]
        self._versions(folder, stamps)
        settings = core.Settings(backup_keep_versions=1,
                                 backup_max_age_days=30)
        result = sync.prune_backups(self.paths, folder, settings)
        self.assertEqual(result["removed"], [])
        self.assertEqual(len(result["kept"]), 6)

    def test_prune_old_versions_still_works(self):  # audit 8
        folder = self.make_folder()
        self._versions(folder, ["20200101-000000-001",
                                "20200102-000000-001",
                                "20200103-000000-001"])
        settings = core.Settings(backup_keep_versions=1,
                                 backup_max_age_days=3650)
        result = sync.prune_backups(self.paths, folder, settings)
        self.assertEqual(len(result["removed"]), 2)
        self.assertEqual(result["kept"], ["20200103-000000-001"])

    def test_backup_symlink_refused_on_write(self):  # audit 15
        folder = self.make_folder(first_done=True)
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        sync.local_backup_dir(folder).symlink_to(elsewhere)
        with self.assertRaises(core.ZsSyncError) as ctx:
            sync.ensure_backup_root_safe(folder)
        self.assertEqual(ctx.exception.key, "err_sync_folder_symlink")
        with self.assertRaises(core.ZsSyncError):
            sync.run_sync(self.mgr, folder, self.account)
        result = sync.prune_backups(self.paths, folder, self.settings)
        self.assertEqual(result["removed"], [])
        self.assertTrue(result["errors"])


class RemoteOverlapTest(Base):
    def _account(self, aid, provider="drive", email="", base="",
                 vault=""):
        return acc.Account(
            id=aid, provider=provider, label=aid,
            remote=f"remote-{aid}",
            mount_point=str(self.root / f"mount-{aid}"), created=1.0,
            base_account_id=base, vault_path=vault, drive_email=email)

    def test_same_provider_two_accounts_overlap(self):  # audit 14
        self.make_folder()
        other = self._account("drive2")
        local2 = self.root / "Other"
        local2.mkdir()
        with self.assertRaises(core.ZsSyncError) as ctx:
            sync.add_sync_folder(self.paths,
                                 sync.SyncFolderStore(self.paths),
                                 [self.account, other], local2,
                                 other.id, "Documents/sub")
        self.assertEqual(ctx.exception.key,
                         "err_sync_folder_remote_overlap")

    def test_different_provider_and_email_allowed(self):  # audit 14
        self.make_folder()
        onedrive = self._account("onedrive", provider="onedrive")
        local2 = self.root / "Other"
        local2.mkdir()
        folder = sync.add_sync_folder(
            self.paths, sync.SyncFolderStore(self.paths),
            [self.account, onedrive], local2, onedrive.id, "Documents")
        self.assertEqual(folder.remote_path, "Documents")
        # provably different Google accounts may both use "Documents"
        a = self._account("ga", email="a@example.com")
        b = self._account("gb", email="b@example.com")
        fa = sync.SyncFolder(id="fa", local_path=str(self.root / "x"),
                             account_id="ga", remote_path="Documents")
        fb = sync.SyncFolder(id="fb", local_path=str(self.root / "y"),
                             account_id="gb", remote_path="Documents")
        self.assertFalse(sync._remote_folders_overlap(fa, a, fb, b))

    def test_crypt_vault_overlaps_base(self):  # audit 14
        crypt = self._account("crypt", provider="crypt",
                              base=self.account.id, vault="ZsSyncVault")
        base_folder = sync.SyncFolder(
            id="base", local_path=str(self.root / "x"),
            account_id=self.account.id, remote_path="ZsSyncVault")
        crypt_folder = sync.SyncFolder(
            id="crypt", local_path=str(self.root / "y"),
            account_id="crypt", remote_path="Documents")
        self.assertTrue(sync._remote_folders_overlap(
            base_folder, self.account, crypt_folder, crypt))


class PreviewRunGateTest(Base):
    def test_preview_counts_skipped_deletes(self):  # audit 4
        folder = self.make_folder(first_done=True)
        self.runner.bisync_out = (
            "NOTICE: a.txt: Skipped delete as --dry-run is set (size 1)\n"
            "NOTICE: b.txt: Skipped delete as --dry-run is set (size 1)\n"
            "NOTICE: c.txt: Skipped copy as --dry-run is set (size 1)\n")
        preview = sync.preview_sync(self.mgr, folder, self.account)
        self.assertTrue(preview["ok"], preview)
        self.assertEqual(preview["counts"]["delete"], 2)
        self.assertEqual(preview["counts"]["copy"], 1)

    def test_run_counts_from_log_file(self):  # audit 4
        folder = self.make_folder(first_done=True)
        self.runner.bisync_out = ""
        self.runner.bisync_log = (
            "2026/12/24 10:00:00 INFO  : a.txt: Copied (new)\n"
            "2026/12/24 10:00:00 INFO  : b.txt: Deleted\n"
            "2026/12/24 10:00:00 INFO  : c.txt: Deleted\n")
        result = sync.run_sync(self.mgr, folder, self.account)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["counts"]["copy"], 1)
        self.assertEqual(result["counts"]["delete"], 2)

    def test_error_from_log_stops_auto_retry(self):  # audit 5
        folder = self.make_folder(first_done=True)
        self.runner.bisync_rc = 1
        self.runner.bisync_out = ""
        self.runner.bisync_log = (
            "ERROR : Safety abort: too many deletes (>50%, 9 of 10)\n")
        result = sync.run_sync(self.mgr, folder, self.account,
                               automatic=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_key"], "err_max_delete")
        self.assertTrue(result["stop_auto_retry"])
        self.assertTrue(result["requires_preview"])
        calls = len(self.runner.bisync_calls())
        again = sync.run_sync(self.mgr, folder, self.account,
                              automatic=True)
        self.assertFalse(again["ok"])
        self.assertEqual(again["error_key"], "err_max_delete")
        self.assertEqual(len(self.runner.bisync_calls()), calls)

    def test_partial_failure_requires_preview_next(self):  # audit 5
        folder = self.make_folder(first_done=True)
        self.runner.bisync_rc = 1
        self.runner.bisync_log = (
            "INFO  : a.txt: Copied (new)\nERROR : boom\n")
        result = sync.run_sync(self.mgr, folder, self.account)
        self.assertFalse(result["ok"])
        self.assertTrue(folder.needs_resync)
        with self.assertRaises(core.ZsSyncError) as ctx:
            sync.run_sync(self.mgr, folder, self.account)
        self.assertEqual(ctx.exception.key, "err_preview_required")

    def test_cumulative_delete_guard(self):  # audit 8
        folder = self.make_folder(first_done=True)
        local = Path(folder.local_path)
        names = [f"f{i}.txt" for i in range(10)]
        for name in names[:8]:
            (local / name).write_text("x", encoding="utf-8")
        self.runner.lsjson = [{"Path": n, "Size": 1} for n in names]
        state = sync._load_sync_state(self.paths, folder)
        state["baseline_files"] = names
        state["delete_history"] = [
            {"ts": time.time(), "deleted": 4, "known": 10}]
        sync._save_sync_state(self.paths, folder, state)
        result = sync.run_sync(self.mgr, folder, self.account,
                               automatic=True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error_key"], "err_max_delete")
        self.assertEqual(result["counts"]["delete"], 6)
        self.assertEqual(self.runner.bisync_calls(), [])

    def test_open_file_manual_sync_refused(self):  # audit 17
        folder = self.make_folder(first_done=True)
        target = Path(folder.local_path) / "doc.txt"
        target.write_text("v1", encoding="utf-8")
        with open(target, "a", encoding="utf-8") as fh:
            fh.write("half")
            fh.flush()
            with self.assertRaises(core.ZsSyncError) as ctx:
                sync.run_sync(self.mgr, folder, self.account)
            self.assertEqual(ctx.exception.key, "warn_open_files")
            self.assertEqual(self.runner.bisync_calls(), [])
            # automatic sync proceeds but reports the open file
            result = sync.run_sync(self.mgr, folder, self.account,
                                   automatic=True)
            self.assertTrue(result["ok"], result)
            self.assertIn("doc.txt", result["open_files"])

    def test_disk_space_precheck(self):  # audit 19
        folder = self.make_folder(first_done=True)
        (Path(folder.local_path) / "a.txt").write_text(
            "x", encoding="utf-8")
        self.runner.lsjson = [{"Path": "big.bin", "Size": 10 ** 9},
                              {"Path": "a.txt", "Size": 1}]
        usage = shutil.disk_usage(self.root)
        fake = usage._replace(free=1024)
        with mock.patch.object(sync.shutil, "disk_usage",
                               return_value=fake):
            preview = sync.preview_sync(self.mgr, folder, self.account)
            self.assertFalse(preview["ok"])
            self.assertEqual(preview["error_key"], "err_disk_full")
            self.assertFalse(preview["disk_ok"])
            with self.assertRaises(core.ZsSyncError) as ctx:
                sync.run_sync(self.mgr, folder, self.account)
            self.assertEqual(ctx.exception.key, "err_disk_full")

    def test_remote_trap_and_twins_block(self):  # audit 16
        folder = self.make_folder(first_done=True)
        nfc = unicodedata.normalize("NFC", "árvíz.txt")
        nfd = unicodedata.normalize("NFD", "árvíz.txt")
        self.runner.lsjson = [{"Path": nfc, "Size": 1},
                              {"Path": nfd, "Size": 1},
                              {"Path": 'bad"name.txt', "Size": 1}]
        preview = sync.preview_sync(self.mgr, folder, self.account)
        self.assertFalse(preview["ok"])
        self.assertEqual(preview["error_key"], "err_filename_traps")
        kinds = {i["kind"] for i in preview["issues"]}
        self.assertIn("remote-name-collision", kinds)
        self.assertIn("remote-filename-trap", kinds)
        with self.assertRaises(core.ZsSyncError):
            sync.run_sync(self.mgr, folder, self.account)

    def test_post_sync_missing_not_success(self):  # audit 16
        folder = self.make_folder(first_done=True)
        nfc = unicodedata.normalize("NFC", "árvíz.txt")
        nfd = unicodedata.normalize("NFD", "árvíz.txt")
        (Path(folder.local_path) / nfc).write_text("x", encoding="utf-8")
        # pre-sync snapshot fine; post-sync only the NFD twin exists
        self.runner.lsjson_seq = [[{"Path": nfc, "Size": 1}],
                                  [{"Path": nfd, "Size": 1}]]
        result = sync.run_sync(self.mgr, folder, self.account)
        self.assertFalse(result["ok"])
        self.assertEqual(set(result["missing_after"]), {nfc, nfd})
        self.assertTrue(folder.needs_resync)


class LockRecoveryTest(Base):
    def _lock(self, folder, pid):
        workdir = self.paths.bisync_workdir / folder.id
        workdir.mkdir(parents=True, exist_ok=True)
        lock = workdir / "session.lck"
        lock.write_text(json.dumps(
            {"Session": str(workdir / "session"), "PID": str(pid),
             "TimeRenewed": "2026-12-24T10:00:00Z",
             "TimeExpires": "2226-11-06T10:00:00Z"}), encoding="utf-8")
        return workdir, lock

    def test_stale_lock_quarantined(self):  # audit 3
        folder = self.make_folder(first_done=True)
        _workdir, lock = self._lock(folder, 999999)
        result = sync.recover_stale_bisync_lock(self.paths, folder)
        self.assertEqual(len(result["recovered"]), 1)
        self.assertFalse(lock.exists())
        self.assertTrue(list(_workdir.glob("*.lck.stale-*")))
        # and a full sync proceeds, reporting the recovery
        self._lock(folder, 999999)
        run = sync.run_sync(self.mgr, folder, self.account)
        self.assertTrue(run["ok"], run)
        self.assertEqual(len(run["lock_recovered"]), 1)

    def test_live_lock_refused(self):  # audit 3
        folder = self.make_folder(first_done=True)
        workdir = self.paths.bisync_workdir / folder.id
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)",
             "bisync", str(workdir)])
        try:
            _wd, lock = self._lock(folder, proc.pid)
            result = sync.recover_stale_bisync_lock(self.paths, folder)
            self.assertEqual(result["active_pid"], proc.pid)
            self.assertTrue(lock.exists())
            with self.assertRaises(core.ZsSyncError) as ctx:
                sync.run_sync(self.mgr, folder, self.account)
            self.assertEqual(ctx.exception.key, "err_operation_busy")
        finally:
            proc.terminate()
            proc.wait(timeout=10)

    def test_orphan_rclone_terminated(self):  # audit 3
        folder = self.make_folder(first_done=True)
        workdir = self.paths.bisync_workdir / folder.id
        workdir.mkdir(parents=True, exist_ok=True)
        proc = subprocess.Popen(
            [sys.executable, "-c", "import time; time.sleep(30)",
             "bisync", str(workdir)], start_new_session=True)
        try:
            state = {"in_progress": {"pid": 999999,
                                     "rclone_pid": proc.pid}}
            result = sync.recover_stale_bisync_lock(
                self.paths, folder, state)
            self.assertTrue(result["orphan_terminated"])
            proc.wait(timeout=10)
            self.assertIsNotNone(proc.poll())
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=10)

    def test_pdeathsig_child_dies_with_parent(self):  # audit 3
        script = (
            "import subprocess, sys, time\n"
            f"sys.path.insert(0, {str(Path(__file__).resolve().parent.parent)!r})\n"
            "import zssync_sync as sync\n"
            "p = subprocess.Popen(['sleep', '30'],"
            " start_new_session=True,"
            " preexec_fn=sync._pdeathsig_preexec)\n"
            "print(p.pid, flush=True)\n"
            "time.sleep(30)\n")
        parent = subprocess.Popen([sys.executable, "-c", script],
                                  stdout=subprocess.PIPE, text=True)
        try:
            child_pid = int(parent.stdout.readline().strip())
            parent.stdout.close()
            self.assertTrue(sync._pid_alive(child_pid))
            parent.kill()  # kill -9: no cleanup possible
            parent.wait(timeout=10)
            for _ in range(50):
                if not sync._pid_alive(child_pid):
                    break
                time.sleep(0.1)
            self.assertFalse(sync._pid_alive(child_pid))
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait(timeout=10)


class CliShareConfirmTest(Base):
    def test_share_without_dialog_refused(self):  # audit 25
        mount = Path(self.account.mount_point)
        with self.assertRaises(core.ZsSyncError) as ctx:
            sync.cli_action(
                "share", [str(mount / "Docs" / "a.pdf")], self.paths,
                self.settings, runner=self.runner,
                which=lambda name: None, environ={"DISPLAY": ":0"})
        self.assertEqual(ctx.exception.key, "share_cancelled")
        self.assertFalse(any(c[1:2] == ["link"]
                             for c in self.runner.calls))
        self.assertEqual(sync.shared_paths(self.paths, self.account.id),
                         set())

    def test_unshare_without_dialog_refused(self):  # audit 25
        mount = Path(self.account.mount_point)
        with mock.patch.object(acc.AccountManager, "revoke_share_link",
                               return_value={}) as revoke:
            with self.assertRaises(core.ZsSyncError) as ctx:
                sync.cli_action(
                    "unshare", [str(mount / "Docs" / "a.pdf")],
                    self.paths, self.settings, runner=self.runner,
                    which=lambda name: None, environ={"DISPLAY": ":0"})
            self.assertEqual(ctx.exception.key, "unshare_cancelled")
            revoke.assert_not_called()

    def test_share_and_unshare_with_confirmation(self):  # audit 25
        mount = Path(self.account.mount_point)
        messages = sync.cli_action(
            "share", [str(mount / "Docs" / "a.pdf")], self.paths,
            self.settings, runner=self.runner,
            which=lambda name: f"/usr/bin/{name}",
            environ={"DISPLAY": ":0"})
        self.assertEqual(messages[-1], "https://example.com/share/xyz")
        with mock.patch.object(acc.AccountManager, "revoke_share_link",
                               return_value={}) as revoke:
            messages = sync.cli_action(
                "unshare", [str(mount / "Docs" / "a.pdf")], self.paths,
                self.settings, runner=self.runner,
                which=lambda name: f"/usr/bin/{name}",
                environ={"DISPLAY": ":0"})
            revoke.assert_called_once()
            self.assertEqual(len(messages), 1)


@unittest.skipUnless(RCLONE and Path(RCLONE).exists(),
                     "real rclone not available")
class RealRcloneSyncTest(unittest.TestCase):
    """Real bisync, local-path remote: counts, checksum, stale lock."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = make_paths(self.root)
        self.paths.ensure_private_dirs()
        self.paths.rclone_config.write_text("", encoding="utf-8")
        os.chmod(self.paths.rclone_config, 0o600)
        self.settings = core.Settings(language="hu", notifications=False)
        self.mgr = acc.AccountManager(
            self.paths, self.settings,
            which=lambda name: RCLONE if name == "rclone"
            else shutil.which(name))
        self.local = self.root / "local"
        self.remote_root = self.root / "remote"
        (self.remote_root / "data").mkdir(parents=True)
        self.local.mkdir(parents=True)
        self.account = acc.Account(
            id="test-local", provider="drive", label="Test",
            remote=str(self.remote_root),
            mount_point=str(self.root / "mount"), created=1.0)
        store = sync.SyncFolderStore(self.paths)
        self.folder = sync.add_sync_folder(
            self.paths, store, [self.account], self.local,
            self.account.id, "data")
        self.remote_data = self.remote_root / "data"

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, base, rel, text):
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target

    def approved_sync(self):
        preview = sync.preview_sync(self.mgr, self.folder, self.account)
        self.assertTrue(preview["ok"], preview.get("raw_tail"))
        result = sync.run_sync(self.mgr, self.folder, self.account,
                               approved=True,
                               preview_token=preview["preview_token"])
        self.assertTrue(result["ok"], result.get("detail"))
        return preview, result

    def test_preview_and_run_delete_counts_real(self):  # audit 4
        for i in range(7):
            self.write(self.local, f"f{i}.txt", f"content {i}")
        self.approved_sync()
        for i in range(3):
            (self.local / f"f{i}.txt").unlink()
        preview, result = self.approved_sync()
        self.assertEqual(preview["counts"]["delete"], 3, preview)
        self.assertEqual(result["counts"]["delete"], 3, result)
        for i in range(3):
            self.assertFalse((self.remote_data / f"f{i}.txt").exists())
        # local deletions back up on the remote side
        remote_backups = [p for p in
                          (self.remote_root / ".zssync-backup").rglob("*")
                          if p.is_file()]
        self.assertEqual({p.name for p in remote_backups},
                         {"f0.txt", "f1.txt", "f2.txt"})

    def test_checksum_catches_same_size_mtime(self):  # audit 18
        for i in range(5):
            self.write(self.local, f"f{i}.txt", f"data{i}")
        self.approved_sync()
        target = self.local / "f0.txt"
        stamp = (self.remote_data / "f0.txt").stat()
        target.write_text("XXXXX", encoding="utf-8")  # same size
        os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        _preview, _result = self.approved_sync()
        self.assertEqual(
            (self.remote_data / "f0.txt").read_text(encoding="utf-8"),
            "XXXXX")

    def test_stale_lock_recovery_real(self):  # audit 3
        self.write(self.local, "a.txt", "hello")
        self.approved_sync()
        workdir = self.paths.bisync_workdir / self.folder.id
        (workdir / "session.lck").write_text(json.dumps(
            {"Session": str(workdir / "session"), "PID": "999999",
             "TimeRenewed": "2026-12-24T10:00:00Z",
             "TimeExpires": "2226-11-06T10:00:00Z"}), encoding="utf-8")
        self.write(self.local, "b.txt", "world")
        preview, result = self.approved_sync()
        self.assertEqual(len(result["lock_recovered"]), 1)
        self.assertTrue((self.remote_data / "b.txt").exists())

    def test_secret_files_never_upload_real(self):  # audit 7
        self.write(self.local, "ok.txt", "fine")
        self.write(self.local, ".ENV", "SECRET=1")
        self.write(self.local, "token.json", "{}")
        self.write(self.local, ".SSH/id_rsa", "key")
        self.approved_sync()
        uploaded = {p.relative_to(self.remote_data).as_posix()
                    for p in self.remote_data.rglob("*") if p.is_file()}
        self.assertEqual(uploaded, {"ok.txt"})


if __name__ == "__main__":
    unittest.main()
