#!/usr/bin/env python3
"""Unit tests for the ZsSync core. Run: python3 -m unittest discover -s tests -v"""
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import zssync_core as core  # noqa: E402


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
    """Records commands; simulates rclone config/mount bookkeeping."""

    def __init__(self, paths, mounts):
        self.paths = paths
        self.mounts = mounts  # list holding current /proc/mounts text
        self.calls = []

    def __call__(self, cmd, input_text=None, timeout=None, env=None):
        self.calls.append((list(cmd), input_text, env))
        if cmd[1:3] in (["config", "create"], ["config", "update"]):
            self.paths.rclone_config.parent.mkdir(parents=True, exist_ok=True)
            self.paths.rclone_config.write_text(
                "[zssync-gdrive]\ntype = drive\nscope = drive\n"
                'token = {"access_token":"x"}\n', encoding="utf-8")
            return core.Result(0, json.dumps(
                {"State": "", "Option": None, "Error": ""}), "")
        if cmd[1:3] == ["config", "delete"]:
            if self.paths.rclone_config.exists():
                self.paths.rclone_config.write_text("", encoding="utf-8")
            return core.Result(0, "", "")
        if "fusermount" in cmd[0]:
            self.mounts[0] = ""
            return core.Result(0, "", "")
        if cmd[1:2] == ["get"]:  # gsettings
            return core.Result(0, "'local-only'\n", "")
        return core.Result(0, "", "")


class FakePopen:
    def __init__(self, mounts, mount_point):
        self.mounts = mounts
        self.mount_point = mount_point
        self.calls = []

    def __call__(self, cmd, **kwargs):
        self.calls.append(list(cmd))
        self.mounts[0] = f"zssync-gdrive: {str(self.mount_point).replace(' ', chr(92)+'040')} fuse.rclone rw 0 0\n"
        return self

    def poll(self):
        return None


class CoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = make_paths(self.root)
        self.paths.ensure_private_dirs()
        self.mounts = [""]
        self.runner = FakeRunner(self.paths, self.mounts)
        self.popen = FakePopen(self.mounts, self.paths.mount_point)
        self.manager = core.ZsSyncManager(
            self.paths, core.Settings(), runner=self.runner, popen=self.popen,
            which=lambda name: f"/usr/bin/{name}",
            mounts_text=lambda: self.mounts[0])

    def tearDown(self):
        self.tmp.cleanup()

    # translations -------------------------------------------------------
    def test_translation_keys_match(self):
        self.assertEqual(set(core.STRINGS["hu"]), set(core.STRINGS["en"]))

    def test_resolve_language(self):
        self.assertEqual(core.resolve_language("auto", {"LANG": "hu_HU.UTF-8"}), "hu")
        self.assertEqual(core.resolve_language("auto", {"LANG": "en_US.UTF-8"}), "en")
        self.assertEqual(core.resolve_language("hu", {"LANG": "en_US"}), "hu")
        self.assertEqual(core.resolve_language("auto", {}), "en")

    # settings ------------------------------------------------------------
    def test_settings_roundtrip_and_permissions(self):
        s = core.Settings(language="hu", cache_max_gb=5, autostart=False)
        core.save_settings(self.paths, s)
        loaded = core.load_settings(self.paths)
        self.assertEqual(loaded.language, "hu")
        self.assertEqual(loaded.cache_max_gb, 5)
        self.assertFalse(loaded.autostart)
        mode = stat.S_IMODE(os.stat(self.paths.settings_file).st_mode)
        self.assertEqual(mode, 0o600)
        mode = stat.S_IMODE(os.stat(self.paths.config_dir).st_mode)
        self.assertEqual(mode, 0o700)

    def test_settings_defaults(self):
        s = core.load_settings(self.paths)
        self.assertEqual(s.cache_max_gb, 20.0)
        self.assertEqual(s.poll_interval_minutes, 5)
        self.assertTrue(s.autostart)

    def test_corrupt_settings_set_aside(self):
        self.paths.settings_file.write_text("{not json", encoding="utf-8")
        s = core.load_settings(self.paths)
        self.assertEqual(s.cache_max_gb, 20.0)
        leftovers = list(self.paths.config_dir.glob("settings.json.corrupt-*"))
        self.assertEqual(len(leftovers), 1)

    def test_settings_validation(self):
        with self.assertRaises(ValueError):
            core.Settings(cache_max_gb=0).validate()
        with self.assertRaises(ValueError):
            core.Settings(language="de").validate()

    # redaction -------------------------------------------------------------
    def test_redact(self):
        text = ('token = {"access_token":"ya29.ABC123","refresh_token":"1//XYZ789"} '
                'client_secret = GOCSPX-verysecret Authorization: Bearer abc.def')
        out = core.redact(text)
        for secret in ("ya29.ABC123", "1//XYZ789", "GOCSPX-verysecret", "abc.def"):
            self.assertNotIn(secret, out)

    # mounts parsing ---------------------------------------------------------
    def test_parse_mounts_with_space(self):
        text = "zssync-gdrive: /home/u/Google\\040Drive fuse.rclone rw,nosuid 0 0\n"
        self.assertTrue(core.is_mounted(Path("/home/u/Google Drive"), text))
        self.assertFalse(core.is_mounted(Path("/home/u/Other"), text))

    # command building ---------------------------------------------------------
    def test_mount_command(self):
        cmd = core.build_mount_command("/usr/bin/rclone", self.paths, core.Settings())
        self.assertEqual(cmd[:4], ["/usr/bin/rclone", "mount", "zssync-gdrive:",
                                   str(self.paths.mount_point)])
        joined = " ".join(cmd)
        self.assertIn("--vfs-cache-mode full", joined)
        self.assertIn("--vfs-cache-max-size 20G", joined)
        self.assertIn("--poll-interval 30s", joined)  # 0.5.7 item 38
        self.assertIn("--dir-cache-time 5m", joined)
        self.assertIn("--attr-timeout 1s", joined)
        self.assertNotIn("--bwlimit", joined)
        cmd2 = core.build_mount_command("/usr/bin/rclone", self.paths,
                                        core.Settings(bwlimit_mbps=2.5, cache_max_gb=3))
        self.assertIn("--bwlimit 2.5M", " ".join(cmd2))
        self.assertIn("--vfs-cache-max-size 3G", " ".join(cmd2))

    def test_connect_no_secret_in_argv(self):
        cmd = core.build_connect_command(
            "/usr/bin/rclone", self.paths, "zssync-gdrive", "drive",
            {"scope": "drive"})
        self.assertNotIn("GOCSPX-secret", " ".join(cmd))
        self.assertIn("--non-interactive", cmd)
        cont = core.build_connect_continue_command(
            "/usr/bin/rclone", self.paths, "zssync-gdrive",
            "client_id_warning", "true", {"scope": "drive"})
        self.assertIn("--continue", cont)
        self.assertNotIn("GOCSPX-secret", " ".join(cont))

    # bookmarks ---------------------------------------------------------------
    def test_bookmark_preserves_others_no_duplicates(self):
        bm = self.paths.bookmarks_file
        bm.parent.mkdir(parents=True, exist_ok=True)
        bm.write_text("file:///home/u/Documents Documents\nfile:///home/u/Pictures Pictures\n",
                      encoding="utf-8")
        self.assertTrue(core.add_bookmark(bm, self.paths.mount_point))
        self.assertFalse(core.add_bookmark(bm, self.paths.mount_point))  # idempotent
        text = bm.read_text(encoding="utf-8")
        self.assertIn("Documents", text)
        self.assertIn("Pictures", text)
        self.assertEqual(text.count("Google%20Drive"), 1)
        self.assertTrue(core.remove_bookmark(bm, self.paths.mount_point))
        text = bm.read_text(encoding="utf-8")
        self.assertIn("Documents", text)
        self.assertNotIn("Google", text)
        self.assertFalse(core.remove_bookmark(bm, self.paths.mount_point))

    # gio metadata ---------------------------------------------------------------
    def test_gio_commands(self):
        cmds = core.gio_metadata_commands("/usr/bin/gio", self.paths.mount_point,
                                          Path("/tmp/zssync.svg"))
        flat = [" ".join(c) for c in cmds]
        self.assertTrue(any("nemo-show-thumbnails" in c for c in flat))
        self.assertTrue(any("custom-icon" in c for c in flat))
        self.assertFalse(any("gsettings" in c for c in flat))  # no global rewrite

    def test_thumbnail_pref_parse(self):
        self.assertEqual(core.parse_nemo_thumbnail_pref("'per-folder'\n"), "per-folder")
        self.assertEqual(core.parse_nemo_thumbnail_pref("garbage"), "unknown")

    # manager flow with fake rclone ---------------------------------------------
    def test_connect_mount_unmount_disconnect(self):
        self.assertEqual(self.manager.state(), core.State.NOT_CONNECTED)
        self.manager.connect("cid", "GOCSPX-secret")
        self.assertEqual(self.manager.state(), core.State.CONNECTED)
        # secret went via env, never in argv
        for cmd, _inp, *_rest in self.runner.calls:
            self.assertNotIn("GOCSPX-secret", " ".join(cmd))
        mode = stat.S_IMODE(os.stat(self.paths.rclone_config).st_mode)
        self.assertEqual(mode, 0o600)
        # item 17: no bookmark duplicate
        if self.paths.bookmarks_file.exists():
            self.assertNotIn(
                "Google%20Drive",
                self.paths.bookmarks_file.read_text(encoding="utf-8"))

        self.manager.mount()
        self.assertEqual(self.manager.state(), core.State.MOUNTED)
        self.assertEqual(len(self.popen.calls), 1)
        self.manager.mount()  # already mounted: no double mount
        self.assertEqual(len(self.popen.calls), 1)

        self.manager.unmount()
        self.assertEqual(self.manager.state(), core.State.CONNECTED)

        self.manager.disconnect()
        self.assertEqual(self.manager.state(), core.State.NOT_CONNECTED)
        if self.paths.bookmarks_file.exists():
            self.assertNotIn(
                "Google",
                self.paths.bookmarks_file.read_text(encoding="utf-8"))

    def test_connect_client_pair_validation(self):
        with self.assertRaises(core.ZsSyncError) as ctx:
            self.manager.connect("only-id", "")
        self.assertEqual(ctx.exception.key, "err_client_pair")

    def test_mount_point_busy_refused(self):
        self.manager.connect()
        self.paths.mount_point.mkdir(parents=True, exist_ok=True)
        (self.paths.mount_point / "important.txt").write_text("x", encoding="utf-8")
        with self.assertRaises(core.ZsSyncError) as ctx:
            self.manager.mount()
        self.assertEqual(ctx.exception.key, "err_mount_point_busy")
        self.assertEqual(len(self.popen.calls), 0)

    def test_missing_rclone_error_key(self):
        mgr = core.ZsSyncManager(self.paths, core.Settings(),
                                 which=lambda name: None)
        with self.assertRaises(core.ZsSyncError) as ctx:
            mgr.connect()
        self.assertEqual(ctx.exception.key, "err_rclone_missing")

    def test_remote_exists_ignores_other_remotes(self):
        self.paths.rclone_config.write_text(
            "[other]\ntype = drive\ntoken = secret\n", encoding="utf-8")
        self.assertFalse(core.remote_exists(self.paths.rclone_config))
        self.paths.rclone_config.write_text(
            "[other]\ntype = s3\n[zssync-gdrive]\ntype = drive\n", encoding="utf-8")
        self.assertTrue(core.remote_exists(self.paths.rclone_config))

    def test_autostart_entry(self):
        core.set_autostart(self.paths, True, "/home/u/.local/bin/zssync",
                           "/tmp/zssync.svg", "hu")
        text = self.paths.autostart_file.read_text(encoding="utf-8")
        self.assertIn("Exec=/home/u/.local/bin/zssync", text)
        self.assertIn("Name=ZsSync", text)
        core.set_autostart(self.paths, False, "x", "y", "hu")
        self.assertFalse(self.paths.autostart_file.exists())

    def test_human_size(self):
        self.assertEqual(core.human_size(0), "0 B")
        self.assertEqual(core.human_size(2048), "2.0 KB")


if __name__ == "__main__":
    unittest.main()
