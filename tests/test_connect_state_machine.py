#!/usr/bin/env python3
"""0.5.3 regressions: non-interactive connect state machine + locks.

Transcripts recorded from the bundled rclone v1.76.1 on 2026-12-23:
drive (shared client) asks config_shared_client_id ->
config_is_local -> team-drive; with an own client_id the warning
question is skipped. OneDrive asks config_is_local -> type/drive
choice; Box asks config_is_local; MEGA/crypt ask nothing.
"""
import json
import os
import sys
import tempfile
import threading
import time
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


def state_json(state, name=None, **option):
    opt = None
    if name:
        opt = {"Name": name, "Type": option.pop("Type", "bool"),
               "DefaultStr": option.pop("DefaultStr", "true"),
               "Examples": option.pop("Examples", []),
               "Exclusive": option.pop("Exclusive", False),
               "Required": option.pop("Required", False),
               "Help": option.pop("Help", "")}
        opt.update(option)
    return json.dumps({"State": state, "Option": opt, "Error": ""})


# (state, option_name, option_kwargs) sequences per provider, as the
# real rclone asks them; the last step returns State "".
TRANSCRIPTS = {
    "drive": [
        ("client_id_warning", "config_shared_client_id",
         {"DefaultStr": "false"}),
        ("*oauth-islocal,teamdrive,oauth,", "config_is_local", {}),
        ("teamdrive", "config_team_drive", {"DefaultStr": "false"}),
    ],
    "drive_own": [
        ("*oauth-islocal,teamdrive,oauth,", "config_is_local", {}),
        ("teamdrive", "config_team_drive", {"DefaultStr": "false"}),
    ],
    "onedrive": [
        ("*oauth-islocal,choose_type,,", "config_is_local", {}),
        ("choose_type", "config_type",
         {"Type": "string", "Exclusive": True,
          "Examples": [{"Value": "onedrive"}, {"Value": "sharepoint"}]}),
        ("choose_drive", "config_driveid",
         {"Type": "string", "Exclusive": True,
          "Examples": [{"Value": "drive-1"}, {"Value": "drive-2"}]}),
    ],
    "box": [("*oauth-islocal,,,", "config_is_local", {})],
    "mega": [],
    "crypt": [],
}


class TranscriptRunner:
    """Replays a recorded rclone state machine; records answers."""

    def __init__(self, paths, transcript, backend):
        self.paths = paths
        self.transcript = list(transcript)
        self.backend = backend
        self.answers = []
        self.calls = []
        self.step = 0

    def __call__(self, cmd, input_text=None, timeout=None, env=None):
        self.calls.append((list(cmd), input_text, env))
        if cmd[1:2] == ["obscure"]:
            return core.Result(0, "obscuredvalue\n", "")
        if cmd[1:3] == ["config", "create"]:
            remote = cmd[3]
            self.paths.rclone_config.parent.mkdir(parents=True,
                                                  exist_ok=True)
            with open(self.paths.rclone_config, "a", encoding="utf-8") as fh:
                fh.write(f"[{remote}]\ntype = {self.backend}\n"
                         'token = {"access_token":"x"}\n')
            return self._next()
        if cmd[1:3] == ["config", "update"]:
            self.answers.append(cmd[cmd.index("--result") + 1])
            return self._next()
        if cmd[1:3] == ["config", "delete"]:
            remote = cmd[3]
            text = self.paths.rclone_config.read_text(encoding="utf-8") \
                if self.paths.rclone_config.exists() else ""
            kept, skip = [], False
            for line in text.splitlines():
                if line.startswith("["):
                    skip = line.strip() == f"[{remote}]"
                if not skip:
                    kept.append(line)
            self.paths.rclone_config.write_text("\n".join(kept) + "\n",
                                                encoding="utf-8")
            return core.Result(0, "", "")
        if cmd[1:2] == ["about"]:
            return core.Result(0, json.dumps(
                {"total": 1000, "used": 1, "free": 999}), "")
        if cmd[1:2] == ["backend"]:
            return core.Result(0, "Name: Personal\nuser@example.hu\n", "")
        if cmd[1:2] in (["lsd"], ["mkdir"], ["lsf"]):
            return core.Result(0, "", "")
        return core.Result(0, "", "")

    def _next(self):
        if self.step >= len(self.transcript):
            return core.Result(0, state_json(""), "")
        state, name, kwargs = self.transcript[self.step]
        self.step += 1
        return core.Result(0, state_json(state, name, **kwargs), "")


class Connect053Test(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = make_paths(self.root)
        self.paths.ensure_private_dirs()

    def tearDown(self):
        self.tmp.cleanup()

    def manager(self, transcript, backend):
        runner = TranscriptRunner(self.paths, transcript, backend)
        mgr = acc.AccountManager(
            self.paths, core.Settings(language="hu"), runner=runner,
            which=lambda name: f"/usr/bin/{name}",
            mounts_text=lambda: "")
        return mgr, runner

    def test_config_answer_recorded_questions(self):
        self.assertEqual(core.config_answer(
            {"Name": "config_shared_client_id", "DefaultStr": "false"}),
            "true")
        self.assertEqual(core.config_answer(
            {"Name": "config_is_local", "DefaultStr": "true"}), "true")
        self.assertEqual(core.config_answer(
            {"Name": "config_team_drive", "DefaultStr": "false"}), "false")
        self.assertEqual(core.config_answer(
            {"Name": "config_type", "Exclusive": True,
             "Examples": [{"Value": "sharepoint"},
                          {"Value": "onedrive"}]}), "onedrive")
        with self.assertRaises(core.ZsSyncError):
            core.config_answer({"Name": "mystery", "Required": True,
                                "Help": "???"})

    def test_drive_shared_client_transcript(self):
        mgr, runner = self.manager(TRANSCRIPTS["drive"], "drive")
        account = mgr.connect_account("drive", "Google Drive")
        self.assertEqual(account.provider, "drive")
        # warning accepted, browser auth yes, team drive no
        self.assertEqual(runner.answers, ["true", "true", "false"])

    def test_drive_own_client_skips_warning_and_persists(self):
        mgr, runner = self.manager(TRANSCRIPTS["drive_own"], "drive")
        mgr.connect_account("drive", "Google Drive", client_id="cid",
                            client_secret="sekret")
        self.assertEqual(runner.answers, ["true", "false"])
        for cmd, _inp, _env in runner.calls:
            self.assertNotIn("sekret", " ".join(cmd))
        envs = [env for _c, _i, env in runner.calls if env]
        self.assertTrue(any("sekret" in env.values() for env in envs))
        text = self.paths.rclone_config.read_text(encoding="utf-8")
        self.assertIn("client_secret = sekret", text)

    def test_onedrive_box_mega_transcripts(self):
        mgr, runner = self.manager(TRANSCRIPTS["onedrive"], "onedrive")
        account = mgr.connect_account(
            "onedrive", "OneDrive", drive_confirm=lambda info: True)
        self.assertEqual(account.drive_email, "user@example.hu")
        self.assertEqual(runner.answers, ["true", "onedrive", "drive-1"])

        mgr, runner = self.manager(TRANSCRIPTS["box"], "box")
        mgr.connect_account("box", "Box")
        self.assertEqual(runner.answers, ["true"])

        mgr, runner = self.manager(TRANSCRIPTS["mega"], "mega")
        mgr.connect_account("mega", "MEGA", user="u@example.hu",
                            password="mega-pw-123", twofa="123456")
        self.assertEqual(runner.answers, [])
        text = self.paths.rclone_config.read_text(encoding="utf-8")
        self.assertIn("pass = obscuredvalue", text)
        self.assertNotIn("mega-pw-123", text)

    def test_failed_connect_releases_lock_and_cleans_remote(self):
        mgr, runner = self.manager(TRANSCRIPTS["drive"], "s3")  # wrong type
        with self.assertRaises(core.ZsSyncError):
            mgr.connect_account("drive", "Google Drive")
        self.assertEqual(mgr.accounts(), [])
        self.assertEqual(core.remote_section_names(
            self.paths.rclone_config), [])
        # lock is free again immediately (Try again works)
        with core.operation_lock(self.paths, "connect"):
            pass

    def test_stale_lock_file_never_blocks(self):
        # A leftover lock file from a dead process (upgrade/crash)
        # must not block: flock is released by the OS.
        self.paths.locks_dir.mkdir(parents=True, exist_ok=True)
        (self.paths.locks_dir / "connect.lock").write_text(
            "pid=999999 name=connect\n", encoding="utf-8")
        with core.operation_lock(self.paths, "connect", wait=1):
            pass

    def test_busy_lock_waits_then_refuses_honestly(self):
        held = core.operation_lock(self.paths, "connect")
        errors = []

        def grab():
            try:
                core.operation_lock(self.paths, "connect", wait=0.3)
            except core.ZsSyncError as exc:
                errors.append(exc.key)

        try:
            started = time.monotonic()
            thread = threading.Thread(target=grab)
            thread.start()
            thread.join(5)
            self.assertEqual(errors, ["err_operation_busy"])
            self.assertGreaterEqual(time.monotonic() - started, 0.25)
        finally:
            held.release()
        with core.operation_lock(self.paths, "connect", wait=1):
            pass

    def test_set_remote_options_preserves_other_sections(self):
        cfg = self.paths.rclone_config
        cfg.write_text("[a]\ntype = drive\ntoken = {\"x\":1}\n\n"
                       "[b]\ntype = box\n", encoding="utf-8")
        core.set_remote_options(cfg, "a", {"client_secret": "s3cret"})
        text = cfg.read_text(encoding="utf-8")
        self.assertIn("client_secret = s3cret", text)
        self.assertIn("[b]\ntype = box", text)
        self.assertEqual(oct(os.stat(cfg).st_mode)[-3:], "600")
        with self.assertRaises(ValueError):
            core.set_remote_options(cfg, "a", {"bad-key": "x"})


class RealRcloneBrowserTest(unittest.TestCase):
    """Bundled rclone really opens the browser (fake xdg-open)."""

    def test_drive_connect_opens_browser_then_cancel_cleans_up(self):
        bundled = core.bundled_rclone_path()
        if not bundled.is_file():
            self.skipTest("bundled rclone missing")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = make_paths(root)
            paths.ensure_private_dirs()
            bindir = root / "bin"
            bindir.mkdir()
            opened = root / "opened.log"
            fake = bindir / "xdg-open"
            fake.write_text(f"#!/bin/sh\necho opened >> {opened}\n",
                            encoding="utf-8")
            fake.chmod(0o755)
            old_path = os.environ.get("PATH", "")
            os.environ["PATH"] = f"{bindir}:{old_path}"
            try:
                mgr = acc.AccountManager(
                    paths, core.Settings(language="hu"),
                    which=lambda name: str(bundled) if name == "rclone"
                    else None,
                    mounts_text=lambda: "")
                cancel = threading.Event()
                errors = []

                def connect():
                    try:
                        mgr.connect_account("drive", "Google Drive",
                                            cancel_event=cancel,
                                            timeout=60)
                    except core.ZsSyncError as exc:
                        errors.append(exc.key)

                thread = threading.Thread(target=connect)
                thread.start()
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline and not opened.exists():
                    time.sleep(0.1)
                browser_opened = opened.exists()
                cancel.set()
                thread.join(15)
            finally:
                os.environ["PATH"] = old_path
            self.assertTrue(browser_opened,
                            "rclone never opened the browser")
            self.assertFalse(thread.is_alive())
            self.assertEqual(errors, ["err_connect_cancelled"])
            self.assertEqual(mgr.accounts(), [])
            self.assertEqual(core.remote_section_names(
                paths.rclone_config), [])
            # connect lock released after cancel
            with core.operation_lock(paths, "connect", wait=1):
                pass


if __name__ == "__main__":
    unittest.main()
