"""Item 80 (1.4.0): unmount must not fail on a free mount.

Live 2026-12-29: quitting ZsSync 1.3.0 failed with "a program is
probably still using the folder" although nothing was using the
Google Drive mount -- ``fuser -m`` was empty and a manual
``fusermount3 -u`` succeeded at once. The old code made three
quick fusermount attempts and then only polled /proc/mounts until
the deadline, so a holder releasing the mount a few seconds in
(file manager listing, emblem/thumbnail scan, GVFS metadata) was
never retried and failure was guaranteed. The graceful attempt
now repeats for the whole budget, our own cwd inside the mount is
released first, fusermount runs from a neutral cwd, and the lazy
detach keeps a reserved slice where the caller allows it.
"""
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import zssync_core as core  # noqa: E402
import zssync_accounts as accounts  # noqa: E402


def make_paths(root):
    return core.Paths(home=root, config_home=root / "cfg",
                      data_home=root / "data",
                      cache_home=root / "cache")


class UnmountRetryTest(unittest.TestCase):
    def _manager(self, root, runner):
        paths = make_paths(root)
        paths.ensure_private_dirs()
        mgr = accounts.AccountManager(
            paths, core.Settings(), runner=runner,
            which=lambda name: f"/usr/bin/{name}",
            mounts_text=lambda: "")
        account = accounts.Account(
            id="google-drive", provider="drive",
            label="Google Drive", remote="zssync-drive-google-drive",
            mount_point=str(root / "Google Drive"))
        mgr.store.save([account])
        return mgr, account

    def test_holder_releasing_after_old_three_attempts(self):
        # The live failure shape: busy for the first attempts,
        # free afterwards. Old code stopped after 3 attempts and
        # only polled, so this raised err_unmount_failed.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = {"mounted": True, "calls": 0}

            def runner(cmd, timeout=None, cwd=None):
                state["calls"] += 1
                if state["calls"] <= 5:
                    return core.Result(
                        1, "", "fusermount3: failed to unmount: "
                               "Device or resource busy")
                state["mounted"] = False
                return core.Result(0, "", "")

            mgr, account = self._manager(root, runner)
            with mock.patch.object(
                    core, "is_mounted",
                    side_effect=lambda mp, text=None:
                    state["mounted"]):
                mgr.unmount_account(account.id, keep_remembered=True,
                                    wait_seconds=6)
            self.assertEqual(state["calls"], 6)
            self.assertFalse(state["mounted"])

    def test_own_cwd_inside_mount_is_released(self):
        # A process sitting inside the mount holds it busy, and a
        # fusermount child inherits that cwd. Both must move out.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            mount = root / "Google Drive"
            mount.mkdir()
            state = {"mounted": True}
            seen = {}

            def runner(cmd, timeout=None, cwd=None):
                seen["cwd_arg"] = cwd
                seen["process_cwd"] = os.getcwd()
                state["mounted"] = False
                return core.Result(0, "", "")

            mgr, account = self._manager(root, runner)
            original_cwd = os.getcwd()
            os.chdir(mount)
            try:
                with mock.patch.object(
                        core, "is_mounted",
                        side_effect=lambda mp, text=None:
                        state["mounted"]):
                    mgr.unmount_account(
                        account.id, keep_remembered=True,
                        wait_seconds=5)
                after = Path(os.getcwd())
            finally:
                os.chdir(original_cwd)
            self.assertEqual(seen["cwd_arg"], "/")
            self.assertFalse(
                core.is_within(Path(seen["process_cwd"]), mount))
            self.assertFalse(core.is_within(after, mount))
            self.assertFalse(state["mounted"])

    def test_genuinely_busy_still_fails_honestly(self):
        # A mount that never frees up: keep retrying for the
        # budget, then the understandable error -- no lazy detach
        # without the caller's permission, no silent success.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            calls = []

            def runner(cmd, timeout=None, cwd=None):
                calls.append(list(cmd))
                return core.Result(1, "", "Device or resource busy")

            mgr, account = self._manager(root, runner)
            started = time.monotonic()
            with mock.patch.object(core, "is_mounted",
                                   return_value=True):
                with self.assertRaises(core.ZsSyncError) as ctx:
                    mgr.unmount_account(account.id,
                                        keep_remembered=True,
                                        wait_seconds=1.2)
            elapsed = time.monotonic() - started
            self.assertEqual(ctx.exception.key, "err_unmount_failed")
            self.assertGreaterEqual(len(calls), 4)
            self.assertTrue(all("-z" not in cmd for cmd in calls))
            self.assertGreaterEqual(elapsed, 1.0)
            self.assertLess(elapsed, 3.0)

    def test_lazy_fallback_keeps_reserved_slice(self):
        # Sleep/forced stop: graceful retries must not starve the
        # lazy detach; it still runs inside the budget.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = {"mounted": True}
            calls = []

            def runner(cmd, timeout=None, cwd=None):
                calls.append(list(cmd))
                if "-z" in cmd:
                    state["mounted"] = False
                    return core.Result(0, "", "")
                return core.Result(1, "", "Device or resource busy")

            mgr, account = self._manager(root, runner)
            started = time.monotonic()
            with mock.patch.object(
                    core, "is_mounted",
                    side_effect=lambda mp, text=None:
                    state["mounted"]):
                mgr.unmount_account(account.id, force=True,
                                    keep_remembered=True,
                                    wait_seconds=2)
            elapsed = time.monotonic() - started
            self.assertFalse(state["mounted"])
            self.assertTrue(any("-z" in cmd for cmd in calls))
            # Graceful attempts came first, lazy was not first.
            self.assertNotIn("-z", calls[0])
            self.assertLess(elapsed, 3.0)

    def test_old_style_runner_without_cwd_still_works(self):
        # Injected runners from before item 80 take no cwd kwarg.
        def runner(cmd, timeout=None):
            return core.Result(0, "", "")

        res = core.run_unmount_command(
            runner, ["fusermount3", "-u", "/mnt/x"], timeout=5)
        self.assertEqual(res.returncode, 0)

    def test_release_cwd_outside_mount_is_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            original_cwd = os.getcwd()
            os.chdir(root)
            try:
                moved = core.release_cwd_from(root / "Google Drive")
                self.assertFalse(moved)
                self.assertEqual(Path(os.getcwd()),
                                 Path(os.path.realpath(root)))
            finally:
                os.chdir(original_cwd)


if __name__ == "__main__":
    unittest.main()
