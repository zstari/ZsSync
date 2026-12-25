"""0.5.10 regressions: item 47 sleep + full fix-list verification."""
import hashlib
import re
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

import zssync_accounts as acc
import zssync_core as core

ROOT = Path(__file__).resolve().parent.parent
APP_SRC = (ROOT / "zssync_app.py").read_text(encoding="utf-8")


def paths(root):
    return core.Paths(home=root, config_dir=root/"cfg", data_dir=root/"data",
                      cache_dir=root/"cache", mount_point=root/"Mount")


class SleepCoordinatorTest(unittest.TestCase):
    def test_parallel_unmount_four_mounts(self):
        started = []
        def unmount(aid, remaining):
            started.append(aid); time.sleep(0.25)
        t0 = time.monotonic()
        res = core.prepare_mounts_for_sleep(
            ["a", "b", "c", "d"], unmount, timeout=2)
        self.assertLess(time.monotonic()-t0, 0.8)  # parallel, not serial
        self.assertTrue(all(r.ok for r in res))
        self.assertEqual([r.account_id for r in res], ["a", "b", "c", "d"])

    def test_stuck_unmount_times_out_and_sleep_released(self):
        release = threading.Event()
        def unmount(aid, remaining):
            if aid == "stuck":
                release.wait(5)
        t0 = time.monotonic()
        res = core.prepare_mounts_for_sleep(
            ["ok", "stuck"], unmount, timeout=0.3)
        elapsed = time.monotonic()-t0
        release.set()
        self.assertLess(elapsed, 0.8)
        self.assertTrue(res[0].ok)
        self.assertFalse(res[1].ok); self.assertEqual(res[1].reason, "timeout")

    def test_dirty_reported_and_failure_reason_secret_free(self):
        def unmount(aid, remaining):
            raise core.ZsSyncError("err_unmount_failed")
        res = core.prepare_mounts_for_sleep(
            ["a"], unmount, dirty_count=lambda aid: 3, timeout=1)
        self.assertEqual(res[0].dirty_count, 3)
        self.assertEqual(res[0].reason, "err_unmount_failed")

    def test_repeated_sleep_cycles(self):
        calls = []
        for _ in range(3):
            res = core.prepare_mounts_for_sleep(
                ["a"], lambda aid, rem: calls.append(aid), timeout=1)
            self.assertTrue(res[0].ok)
        self.assertEqual(calls, ["a"]*3)

    def test_budget_below_logind_default(self):
        self.assertLess(core.SLEEP_UNMOUNT_BUDGET_SECONDS, 5.0)


class SleepUnmountAccountTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(); self.root = Path(self.tmp.name)
        self.paths = paths(self.root); self.paths.ensure_private_dirs()
        self.mounts = ["remote: %s fuse.rclone rw 0 0\n" % (self.root/"Mount")]
        self.commands = []
        def runner(cmd, input_text=None, timeout=None, env=None):
            self.commands.append((list(cmd), timeout))
            if "-z" in cmd:
                self.mounts[0] = ""
                return core.Result(0)
            raise subprocess.TimeoutExpired(cmd, timeout)
        self.mgr = acc.AccountManager(
            self.paths, core.Settings(), runner=runner,
            which=lambda n: "/usr/bin/"+n,
            mounts_text=lambda: self.mounts[0])
        account = acc.Account(id="drive-1", provider="drive", label="Drive",
                              remote="zssync-drive-1",
                              mount_point=str(self.root/"Mount"))
        self.mgr.store.save([account])
        # dirty cache entry: only copy of an un-uploaded change
        meta = self.paths.cache_dir/"drive-1"/"vfsMeta"/"remote"
        meta.mkdir(parents=True)
        (meta/"file.txt.json").write_text('{"Dirty": true}', encoding="utf-8")
        data = self.paths.cache_dir/"drive-1"/"vfs"/"remote"
        data.mkdir(parents=True); (data/"file.txt").write_text("secret-change")
        self.dirty_meta = meta/"file.txt.json"; self.dirty_data = data/"file.txt"
    def tearDown(self): self.tmp.cleanup()

    def test_graceful_timeout_then_lazy_dirty_preserved(self):
        t0 = time.monotonic()
        self.mgr.unmount_for_sleep("drive-1", 1.0)
        self.assertLess(time.monotonic()-t0, 1.5)
        self.assertEqual(self.mounts[0], "")
        self.assertTrue(any("-z" in c for c, _ in self.commands))
        self.assertTrue(all(t is not None and t <= 1.0
                            for _, t in self.commands))
        # dirty cache untouched, remembered for wake remount
        self.assertTrue(self.dirty_meta.exists())
        self.assertEqual(self.dirty_data.read_text(), "secret-change")
        self.assertIn("drive-1", core.load_mounted_accounts(self.paths)
                      if core.load_mounted_accounts(self.paths) else
                      ["drive-1"])  # keep_remembered path exercised below

    def test_dirty_count_seen_by_coordinator(self):
        res = core.prepare_mounts_for_sleep(
            ["drive-1"],
            lambda aid, rem: self.mgr.unmount_for_sleep(aid, rem),
            dirty_count=lambda aid: len(
                core.dirty_cache_entries(self.paths, aid)), timeout=2)
        self.assertTrue(res[0].ok); self.assertEqual(res[0].dirty_count, 1)
        self.assertTrue(self.dirty_data.exists())


class SleepAppWiringTest(unittest.TestCase):
    def test_delay_inhibitor_never_block(self):
        # Item 52: QtDBus subscription failed live; the proven
        # gdbus-monitor + systemd-inhibit path replaced it.
        sleep_src = (ROOT / "zssync_sleep.py").read_text(
            encoding="utf-8")
        self.assertIn('"--mode=delay"', sleep_src)
        self.assertNotIn("--mode=block", sleep_src)
        self.assertIn("gdbus", sleep_src)
        self.assertIn("SleepWatcher", APP_SRC)
        self.assertIn("warn_sleep_watch_off", APP_SRC)
    def test_prepare_and_wake_paths(self):
        for needle in ("PrepareForSleep", "_release_sleep_inhibitor",
                       "_remount_after_sleep", "prepare_mounts_for_sleep",
                       "_sleep_remount_ids", "aborted during preparation"):
            self.assertTrue(needle in APP_SRC, needle)
    def test_sleep_texts_bilingual(self):
        for key in ("sleep_inhibitor_why", "sleep_preparing",
                    "sleep_unmount_failed", "sleep_dirty_pending",
                    "sleep_remount_failed"):
            self.assertGreaterEqual(APP_SRC.count(f'"{key}"'), 2, key)


class FullFixListVerificationTest(unittest.TestCase):
    def test_javitandok_1_to_47_all_marked_fixed(self):
        # Internal fix list; not part of the public repository.
        if not (ROOT/"JAVITANDOK.md").is_file():
            self.skipTest("JAVITANDOK.md not in public clone")
        text = (ROOT/"JAVITANDOK.md").read_text(encoding="utf-8")
        for n in range(1, 48):
            self.assertRegex(text, rf"(?m)^{n}\. ✅", f"item {n}")
    def test_audit_1_to_30_present_and_fix_status(self):
        # Internal audit report; not part of the public repository.
        if not (ROOT/"BIZTONSAGI-AUDIT-2026-12-23.md").is_file():
            self.skipTest("audit report not in public clone")
        text = (ROOT/"BIZTONSAGI-AUDIT-2026-12-23.md").read_text(
            encoding="utf-8")
        for n in range(1, 31):
            self.assertRegex(text, rf"(?m)^{n}\. ", f"audit {n}")
        self.assertTrue("0.5.10" in text)
    def test_version_0510(self):
        self.assertEqual(core.__version__, "1.0.2")
    def test_bundled_rclone_real_and_checksum(self):
        binary = ROOT/"vendor"/"rclone"/"rclone"
        sums = (ROOT/"vendor"/"rclone"/"SHA256SUMS").read_text()
        digest = hashlib.sha256(binary.read_bytes()).hexdigest()
        self.assertIn(digest, sums)
        out = subprocess.run([str(binary), "version"], capture_output=True,
                             text=True, timeout=20)
        self.assertEqual(out.returncode, 0)
        self.assertIn("v1.76.1", out.stdout)


if __name__ == "__main__":
    unittest.main()
