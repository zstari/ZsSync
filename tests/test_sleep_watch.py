"""Item 52: sleep watch must actually subscribe, with reasons."""
import io
import threading
import unittest

import zssync_sleep as sleep_mod


class FakeProc:
    def __init__(self, lines=(), returncode=None, stderr=""):
        self.stdout = io.StringIO("".join(lines))
        self.stderr = io.StringIO(stderr)
        self._rc = returncode
        self.terminated = False

    def poll(self):
        return self._rc

    def terminate(self):
        self.terminated = True
        self._rc = 0


def make_popen(monitor, inhibitor, calls):
    def popen(cmd, **kwargs):
        calls.append(list(cmd))
        return monitor if cmd[0] == "gdbus" else inhibitor
    return popen


class ParseTest(unittest.TestCase):
    def test_parse(self):
        self.assertTrue(sleep_mod.parse_prepare_for_sleep(
            "/org/freedesktop/login1: org.freedesktop.login1."
            "Manager.PrepareForSleep (true,)"))
        self.assertFalse(sleep_mod.parse_prepare_for_sleep(
            "PrepareForSleep (false,)"))
        self.assertIsNone(sleep_mod.parse_prepare_for_sleep(
            "NameAcquired (':1.42',)"))


class WatcherTest(unittest.TestCase):
    def test_start_ok_and_signal_delivered(self):
        got = []
        done = threading.Event()

        def callback(sleeping):
            got.append(sleeping)
            if len(got) == 2:
                done.set()

        monitor = FakeProc([
            "Monitoring signals from all objects owned by "
            "org.freedesktop.login1\n",
            "/org/freedesktop/login1: org.freedesktop.login1."
            "Manager.PrepareForSleep (true,)\n",
            "/org/freedesktop/login1: org.freedesktop.login1."
            "Manager.PrepareForSleep (false,)\n"])
        inhibitor = FakeProc()
        calls = []
        watcher = sleep_mod.SleepWatcher(
            callback, popen=make_popen(monitor, inhibitor, calls),
            which=lambda tool: f"/usr/bin/{tool}")
        ok, reason = watcher.start()
        self.assertTrue(ok, reason)
        self.assertTrue(watcher.active)
        self.assertTrue(done.wait(5))
        self.assertEqual(got, [True, False])
        # Delay, never block; fixed commands, no shell.
        self.assertIn("--mode=delay", calls[1])
        self.assertNotIn("--mode=block", calls[1])
        watcher.release_inhibitor("test")
        self.assertTrue(inhibitor.terminated)
        watcher.stop()

    def test_missing_tool_reason(self):
        watcher = sleep_mod.SleepWatcher(
            lambda sleeping: None, which=lambda tool: None)
        ok, reason = watcher.start()
        self.assertFalse(ok)
        self.assertIn("gdbus", reason)
        self.assertFalse(watcher.active)

    def test_monitor_dies_immediately_reason(self):
        monitor = FakeProc(returncode=1,
                           stderr="Error connecting: No such file")
        watcher = sleep_mod.SleepWatcher(
            lambda sleeping: None,
            popen=make_popen(monitor, FakeProc(), []),
            which=lambda tool: f"/usr/bin/{tool}")
        ok, reason = watcher.start()
        self.assertFalse(ok)
        self.assertIn("exited immediately", reason)
        self.assertIn("No such file", reason)

    def test_inhibitor_failure_reported_watch_still_active(self):
        monitor = FakeProc(["Monitoring signals\n"])
        inhibitor = FakeProc(returncode=1, stderr="Failed to inhibit")
        watcher = sleep_mod.SleepWatcher(
            lambda sleeping: None,
            popen=make_popen(monitor, inhibitor, []),
            which=lambda tool: f"/usr/bin/{tool}")
        ok, reason = watcher.start()
        self.assertTrue(ok)  # watch itself works
        self.assertIn("inhibitor", reason)
        self.assertIn("Failed to inhibit", reason)
        watcher.stop()

    def test_callback_error_releases_inhibitor(self):
        inhibitor = FakeProc()
        monitor = FakeProc(["PrepareForSleep (true,)\n"])
        done = threading.Event()

        def boom(sleeping):
            done.set()
            raise RuntimeError("gui gone")

        watcher = sleep_mod.SleepWatcher(
            boom, popen=make_popen(monitor, inhibitor, []),
            which=lambda tool: f"/usr/bin/{tool}")
        watcher.start()
        self.assertTrue(done.wait(5))
        # Reader releases after callback failure; give it a moment.
        for _ in range(50):
            if inhibitor.terminated:
                break
            threading.Event().wait(0.02)
        self.assertTrue(inhibitor.terminated)
        watcher.stop()


if __name__ == "__main__":
    unittest.main()
