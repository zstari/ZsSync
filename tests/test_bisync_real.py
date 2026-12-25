#!/usr/bin/env python3
"""Real rclone bisync test: two local folders, no FUSE, no cloud.

The "remote" side is a local directory (account.remote is an absolute
path, which build_bisync_command supports for exactly this test), so
the full preview/approval/sync/conflict/backup flow runs against the
real rclone binary. Set ZSSYNC_TEST_RCLONE to the rclone path;
without it the test skips.

Run: ZSSYNC_TEST_RCLONE=/path/to/rclone python3 -m unittest discover -s tests -v
"""
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import zssync_core as core  # noqa: E402
import zssync_accounts as acc  # noqa: E402
import zssync_sync as sync  # noqa: E402
from test_accounts import make_paths  # noqa: E402

RCLONE = os.environ.get("ZSSYNC_TEST_RCLONE", "")


@unittest.skipUnless(RCLONE and Path(RCLONE).exists(),
                     "ZSSYNC_TEST_RCLONE not set")
class RealBisyncTest(unittest.TestCase):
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

    def write(self, base: Path, rel: str, text: str) -> Path:
        target = base / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        return target

    def run_approved(self):
        preview = sync.preview_sync(self.mgr, self.folder, self.account)
        self.assertTrue(preview["ok"], preview.get("raw_tail"))
        result = sync.run_sync(self.mgr, self.folder, self.account,
                               approved=True,
                               preview_token=preview["preview_token"])
        self.assertTrue(result["ok"], result["detail"])
        return result

    def test_full_bisync_scenario(self):
        # --- first sync: preview + approval gate -------------------------
        self.write(self.local, "hello.txt", "hello local")
        self.write(self.local, "node_modules/pkg/index.js", "excluded")
        self.write(self.remote_data, "remote-only.txt", "from remote")
        with self.assertRaises(core.ZsSyncError) as ctx:
            sync.run_sync(self.mgr, self.folder, self.account)
        self.assertEqual(ctx.exception.key, "err_first_sync_approval")
        preview = sync.preview_sync(self.mgr, self.folder, self.account)
        self.assertTrue(preview["ok"], preview["raw_tail"])
        # preview changed nothing
        self.assertFalse((self.remote_data / "hello.txt").exists())
        self.assertFalse((self.local / "remote-only.txt").exists())

        self.run_approved()
        self.assertTrue(self.folder.first_sync_done)
        self.assertEqual((self.remote_data / "hello.txt").read_text(
            encoding="utf-8"), "hello local")
        self.assertEqual((self.local / "remote-only.txt").read_text(
            encoding="utf-8"), "from remote")
        # excluded folder never syncs
        self.assertFalse((self.remote_data / "node_modules").exists())

        # --- changes both ways -------------------------------------------
        self.write(self.local, "hello.txt", "hello local v2 longer")
        self.write(self.remote_data, "remote-only.txt", "from remote v2")
        self.write(self.local, "new-local.txt", "brand new")
        self.run_approved()
        self.assertEqual((self.remote_data / "hello.txt").read_text(
            encoding="utf-8"), "hello local v2 longer")
        self.assertEqual((self.local / "remote-only.txt").read_text(
            encoding="utf-8"), "from remote v2")
        self.assertTrue((self.remote_data / "new-local.txt").exists())

        # --- conflict: both sides change the same file -------------------
        self.write(self.local, "hello.txt", "local conflict version")
        self.write(self.remote_data, "hello.txt",
                   "remote conflict version, different size")
        result = self.run_approved()
        self.assertTrue(result["conflicts"], result)
        self.assertFalse((self.local / "hello.txt").exists())
        conflicts = sync.find_conflicts([self.folder])
        self.assertEqual(len(conflicts), 2)
        contents = {Path(c["conflict_copy"]).read_text(encoding="utf-8")
                    for c in conflicts}
        self.assertEqual(contents, {"local conflict version",
                                    "remote conflict version, different size"})
        # resolve: keep first conflict copy, then keep original vs second
        sync.resolve_conflict(self.paths, conflicts[0], "conflict")
        self.assertTrue((self.local / "hello.txt").exists())
        remaining = sync.find_conflicts([self.folder])
        self.assertEqual(len(remaining), 1)
        sync.resolve_conflict(self.paths, remaining[0], "original")
        self.assertEqual(sync.find_conflicts([self.folder]), [])
        losers = [p for p in (self.paths.backup_root / "conflicts").rglob("*")
                  if p.is_file()]
        self.assertEqual(len(losers), 1)  # loser kept, never deleted
        self.run_approved()  # resolution propagates cleanly

        # --- deletion goes to backup and is restorable -------------------
        self.write(self.local, "del.txt", "delete me later")
        self.run_approved()
        self.assertTrue((self.remote_data / "del.txt").exists())
        (self.remote_data / "del.txt").unlink()
        self.run_approved()
        self.assertFalse((self.local / "del.txt").exists())
        backups = sync.list_backups(self.paths, self.folder)
        self.assertIn("del.txt", [b["relpath"] for b in backups])
        restored = sync.restore_backup(self.paths, self.folder, "del.txt")
        self.assertEqual(restored.read_text(encoding="utf-8"),
                         "delete me later")


    def test_crypt_account_real_rclone(self):
        """crypt answer sequence against real rclone, local base remote."""
        import subprocess
        base_dir = self.root / "base-cloud"
        base_dir.mkdir()
        subprocess.run([RCLONE, "config", "create", "base-local", "alias",
                        f"remote={base_dir}",
                        "--config", str(self.paths.rclone_config)],
                       check=True, capture_output=True)
        base = acc.Account(id="base", provider="drive", label="Base",
                           remote="base-local",
                           mount_point=str(self.root / "base-mount"),
                           created=1.0)
        self.mgr.store.add(base)
        crypt = self.mgr.create_crypt_account(
            "base", "Titkos", "correct horse battery", confirmed=True)
        self.assertEqual(core.remote_type(self.paths.rclone_config,
                                          crypt.remote), "crypt")
        # password must not be readable in the config (obscured by rclone)
        config_text = self.paths.rclone_config.read_text(encoding="utf-8")
        self.assertNotIn("correct horse battery", config_text)
        # write through the crypt remote, base side sees only ciphertext names
        plain = self.root / "plain.txt"
        plain.write_text("secret content", encoding="utf-8")
        subprocess.run([RCLONE, "copyto", str(plain),
                        f"{crypt.remote}:plain.txt",
                        "--config", str(self.paths.rclone_config)],
                       check=True, capture_output=True)
        base_files = [p.name for p in (base_dir / "ZsSyncVault").rglob("*")
                      if p.is_file()]
        self.assertTrue(base_files)
        self.assertNotIn("plain.txt", base_files)


if __name__ == "__main__":
    unittest.main()
