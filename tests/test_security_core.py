"""ZsSync 0.5.9 core regressions (audit 2026-12-23, lane C).

Items: 12 RCLONE_* env, 6 dirty cache, 7 secret denylist,
21 umask/permissions, 22 intermediate symlinks, 23 rclone checksum,
26 redaction, 5 error classification, 10/45 instance lock +
duplicate/orphan mounts, 30 desktop Exec + atomic writes.
"""
import json
import logging
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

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


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.paths = make_paths(self.root)
        self.paths.ensure_private_dirs()

    def tearDown(self):
        self._tmp.cleanup()


class TestEnv12(Base):
    def test_every_inherited_rclone_var_dropped(self):
        base = {
            "PATH": "/usr/bin", "HOME": "/home/u",
            "RCLONE_RC": "true", "RCLONE_RC_ADDR": "127.0.0.1:5572",
            "RCLONE_RC_NO_AUTH": "true", "RCLONE_DUMP_HEADERS": "true",
            "RCLONE_DUMP_BODIES": "true", "RCLONE_DRY_RUN": "true",
            "RCLONE_CONFIG": "/tmp/evil.conf",
            "RCLONE_CONFIG_REMOTE_TOKEN": "x",
            "RCLONE_DRIVE_CLIENT_ID": "inherited",
            "RCLONE_DRIVE_TOKEN": "x", "RCLONE_LOG_LEVEL": "DEBUG",
            "RCLONE_ANYTHING_AT_ALL": "1", "rclone_lowercase": "1",
        }
        env = core.sanitized_rclone_env(base=base)
        self.assertEqual(env, {"PATH": "/usr/bin", "HOME": "/home/u"})

    def test_only_zssync_own_oauth_vars_pass_in_extra(self):
        env = core.sanitized_rclone_env(
            {"GOGC": "50",
             "RCLONE_DRIVE_CLIENT_ID": "own-id",
             "RCLONE_DRIVE_CLIENT_SECRET": "own-secret",
             "RCLONE_RC": "true", "RCLONE_DRY_RUN": "true",
             "RCLONE_CONFIG": "/tmp/evil.conf"},
            base={"PATH": "/usr/bin"})
        self.assertEqual(env["RCLONE_DRIVE_CLIENT_ID"], "own-id")
        self.assertEqual(env["RCLONE_DRIVE_CLIENT_SECRET"], "own-secret")
        self.assertEqual(env["GOGC"], "50")
        for key in ("RCLONE_RC", "RCLONE_DRY_RUN", "RCLONE_CONFIG"):
            self.assertNotIn(key, env)


class TestDirtyCache6(Base):
    def _cache(self, dirty=True, meta_text=None):
        base = self.paths.cache_dir / "drive-1"
        meta = base / "vfsMeta" / "zssync-drive-1" / "doc.txt.json"
        meta.parent.mkdir(parents=True)
        meta.write_text(meta_text if meta_text is not None
                        else json.dumps({"Dirty": dirty, "Size": 3}),
                        encoding="utf-8")
        cached = base / "vfs" / "zssync-drive-1" / "doc.txt"
        cached.parent.mkdir(parents=True)
        cached.write_text("new", encoding="utf-8")
        return base, cached

    def test_dirty_cache_never_cleared(self):
        _base, cached = self._cache(dirty=True)
        self.assertEqual(
            core.dirty_cache_entries(self.paths, "drive-1"), ["doc.txt"])
        self.assertTrue(
            core.cache_file_is_dirty(self.paths, "drive-1", "doc.txt"))
        with self.assertRaises(core.ZsSyncError) as ctx:
            core.clear_account_cache(self.paths, "drive-1")
        self.assertEqual(ctx.exception.key, "err_cache_dirty")
        self.assertEqual(ctx.exception.fmt["count"], 1)
        self.assertTrue(cached.exists())  # only copy untouched
        for lang in ("hu", "en"):
            text = core.tr(lang, "err_cache_dirty", count=1)
            self.assertNotIn("{", text)

    def test_corrupt_meta_counts_as_dirty(self):
        self._cache(meta_text="{not json")
        with self.assertRaises(core.ZsSyncError):
            core.clear_account_cache(self.paths, "drive-1")

    def test_clean_cache_still_clears(self):
        _base, cached = self._cache(dirty=False)
        freed = core.clear_account_cache(self.paths, "drive-1")
        self.assertGreater(freed, 0)
        self.assertFalse(cached.exists())


class TestDenylist7(Base):
    def test_case_insensitive_twins_present(self):
        for plain in (".env", "*.key", "rclone.conf", ".ssh/**",
                      ".envrc", ".git-credentials", "token.json"):
            self.assertIn(plain, core.MANDATORY_EXCLUDES)
            self.assertIn(core._ci_glob(plain), core.MANDATORY_EXCLUDES)
        self.assertEqual(core.MOUNT_EXCLUDES, core.MANDATORY_EXCLUDES)
        self.assertEqual(core.SECRET_DENYLIST_EXCLUDES,
                         core.MANDATORY_EXCLUDES)

    def test_is_secret_name_any_case(self):
        for name in (".ENV", "sub/RCLONE.CONF", "X.KEY", ".SSH/id_rsa",
                     "a/.envrc", "a/.git-credentials", "token.json",
                     "sub/Token.JSON", "id_ed25519", "x.PEM"):
            self.assertTrue(core.is_secret_name(name), name)
        for name in ("doc.txt", "photos/env.jpg", "keyboard.txt"):
            self.assertFalse(core.is_secret_name(name), name)

    def test_mount_command_excludes_denylist_and_umask(self):
        cmd = core.build_mount_command("rclone", self.paths,
                                       core.Settings())
        joined = " ".join(cmd)
        self.assertIn("--umask 077", joined)
        excluded = [cmd[i + 1] for i, a in enumerate(cmd)
                    if a == "--exclude"]
        self.assertEqual(excluded, core.MOUNT_EXCLUDES)

    def test_real_rclone_filter_blocks_uppercase_secrets(self):
        rclone = core.bundled_rclone_path()
        if not rclone.is_file():
            self.skipTest("bundled rclone missing")
        src = self.root / "src"
        (src / "sub" / ".SSH").mkdir(parents=True)
        for rel in (".ENV", "X.KEY", "keep.txt", "sub/RCLONE.CONF",
                    "sub/.SSH/id_rsa", "sub/ok.txt", ".envrc",
                    "token.json"):
            (src / rel).write_text("x", encoding="utf-8")
        cmd = [str(rclone), "lsf", "-R", "--files-only",
               "--config", "/dev/null"]
        for pattern in core.MOUNT_EXCLUDES:
            cmd += ["--exclude", pattern]
        cmd.append(str(src))
        res = subprocess.run(cmd, capture_output=True, text=True,
                             timeout=60,
                             env=core.sanitized_rclone_env())
        self.assertEqual(res.returncode, 0, res.stderr)
        listed = set(res.stdout.split())
        self.assertEqual(listed, {"keep.txt", "sub/ok.txt"})


class TestPermissions21(Base):
    def test_private_dirs_umask_independent(self):
        root = self.root / "fresh"
        paths = make_paths(root)
        old = os.umask(0)
        try:
            paths.ensure_private_dirs()
            core.save_settings(paths, core.Settings())
        finally:
            os.umask(old)
        for d in (paths.config_dir, paths.data_dir, paths.cache_dir,
                  paths.log_dir):
            self.assertEqual(stat.S_IMODE(d.stat().st_mode), 0o700, d)
        self.assertEqual(
            stat.S_IMODE(paths.settings_file.stat().st_mode), 0o600)

    def test_created_mount_point_and_atomic_parent_modes(self):
        old = os.umask(0)
        try:
            mount = self.root / "Cloud"
            core.ensure_dir(mount, 0o700, base=self.root)
            target = self.root / "a" / "b" / "state.json"
            core._atomic_write(target, "{}\n", 0o600, base=self.root)
            public = self.root / "c" / "entry.desktop"
            core._atomic_write(public, "x\n", 0o644, base=self.root)
        finally:
            os.umask(old)
        self.assertEqual(stat.S_IMODE(mount.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(target.parent.stat().st_mode),
                         0o700)
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(public.stat().st_mode), 0o644)

    def test_existing_user_dir_not_rechmodded(self):
        existing = self.root / "mine"
        existing.mkdir()
        os.chmod(existing, 0o755)
        core.ensure_dir(existing, 0o700, base=self.root)
        self.assertEqual(stat.S_IMODE(existing.stat().st_mode), 0o755)


class TestSymlinkComponents22(Base):
    def test_intermediate_symlink_refused_on_write(self):
        outside = self.root / "outside"
        outside.mkdir()
        link_parent = self.paths.config_dir / "sub"
        link_parent.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(OSError):
            core._atomic_write(link_parent / "state.json", "{}\n", 0o600,
                               base=self.paths.config_home)
        self.assertFalse((outside / "state.json").exists())

    def test_symlinked_private_dir_refused(self):
        root = self.root / "fresh2"
        paths = make_paths(root)
        paths.config_home.mkdir(parents=True)
        (root / "elsewhere").mkdir()
        paths.config_dir.symlink_to(root / "elsewhere",
                                    target_is_directory=True)
        with self.assertRaises(OSError):
            paths.ensure_private_dirs()

    def test_symlinked_cache_base_refused(self):
        outside = self.root / "cache-outside"
        outside.mkdir()
        (outside / "doc.txt").write_text("x", encoding="utf-8")
        (self.paths.cache_dir / "drive-1").symlink_to(
            outside, target_is_directory=True)
        with self.assertRaises(OSError):
            core.clear_account_cache(self.paths, "drive-1")
        self.assertTrue((outside / "doc.txt").exists())

    def test_activity_symlink_not_followed(self):
        outside = self.root / "victim.txt"
        outside.write_text("keep\n", encoding="utf-8")
        self.paths.activity_file.symlink_to(outside)
        core.log_activity(self.paths, "test", "hello")
        self.assertEqual(outside.read_text(encoding="utf-8"), "keep\n")


class TestRcloneChecksum23(Base):
    def test_bundled_checksum_matches_recorded(self):
        bundled = core.bundled_rclone_path()
        if not bundled.is_file():
            self.skipTest("bundled rclone missing")
        self.assertTrue(core.verify_bundled_rclone())
        sums = (bundled.parent / "SHA256SUMS").read_text(
            encoding="utf-8")
        self.assertIn(core.BUNDLED_RCLONE_SHA256, sums)

    def test_tampered_binary_refused(self):
        fake = self.root / "rclone"
        fake.write_text("#!/bin/sh\necho rclone v1.76.1\n",
                        encoding="utf-8")
        fake.chmod(0o755)
        self.assertFalse(core.verify_bundled_rclone(fake))
        link = self.root / "rclone-link"
        link.symlink_to(fake)
        self.assertFalse(core.verify_bundled_rclone(link))

    def test_no_system_fallback(self):
        with mock.patch.object(core, "bundled_rclone_path",
                               return_value=self.root / "missing"), \
                mock.patch.object(core.shutil, "which",
                                  side_effect=lambda n: f"/usr/bin/{n}"):
            self.assertIsNone(core.find_binary("rclone"))
            self.assertEqual(core.find_binary("gio"), "/usr/bin/gio")

    def test_resolve_refuses_checksum_mismatch(self):
        fake = self.root / "vendor" / "rclone" / "rclone"
        fake.parent.mkdir(parents=True)
        fake.write_text("tampered", encoding="utf-8")
        fake.chmod(0o755)
        owner = object.__new__(type("Owner", (), {}))
        with mock.patch.object(core, "bundled_rclone_path",
                               return_value=fake):
            with self.assertRaises(core.ZsSyncError) as ctx:
                core.resolve_rclone_bin(lambda n: str(fake),
                                        core._default_runner, owner)
        self.assertEqual(ctx.exception.key, "err_rclone_checksum")
        for lang in ("hu", "en"):
            self.assertIn("ZsSync", core.tr(lang, "err_rclone_checksum"))


class TestRedact26(Base):
    def test_2fa_and_spaced_password(self):
        samples = [
            "2fa = 123456", "2FA: 654321", "two_factor = 111222",
            'password = "correct horse battery staple"',
            "password: correct horse battery staple",
            "passwd='my secret phrase' next=1",
        ]
        for sample in samples:
            out = core.redact(sample)
            for secret in ("123456", "654321", "111222", "correct",
                           "horse", "battery", "staple", "secret phrase"):
                self.assertNotIn(secret, out, sample)
        self.assertIn("keep=1",
                      core.redact("client_secret: abc123 keep=1"))

    def test_traceback_and_notification_redacted(self):
        try:
            raise RuntimeError("login failed password: hunter2 2fa=999888")
        except RuntimeError as exc:
            text = core.format_exception_redacted(exc)
        self.assertIn("RuntimeError", text)
        self.assertNotIn("hunter2", text)
        self.assertNotIn("999888", text)
        title, body = core.redact_notification(
            "ZsSync", "token: abcdef password: correct horse")
        self.assertNotIn("abcdef", body)
        self.assertNotIn("correct", body)
        self.assertEqual(title, "ZsSync")

    def test_log_filter_redacts_exc_info(self):
        record = logging.LogRecord(
            "zssync", logging.ERROR, __file__, 1, "failed", (), None)
        try:
            raise ValueError("password: hunter2")
        except ValueError:
            import sys as _sys
            record.exc_info = _sys.exc_info()
        self.assertTrue(core._RedactFilter().filter(record))
        self.assertIsNone(record.exc_info)
        self.assertNotIn("hunter2", record.exc_text)


class TestClassify5(Base):
    def test_classes(self):
        cases = {
            "Fatal error: max delete limit reached": "err_max_delete",
            "too many deletes, aborting": "err_max_delete",
            "write /x: no space left on device": "err_disk_full",
            "ENOSPC: not enough disk space": "err_disk_full",
            "storageQuotaExceeded": "err_cloud_full",
            "quotaLimitReached": "err_cloud_full",
            "storage_limit_exceeded": "err_cloud_full",
            "invalid_grant: token expired": "err_token_expired",
            "oauth token has been expired or revoked":
                "err_token_expired",
            "401 unauthorized": "err_auth_expired",
            "authentication failed": "err_auth_expired",
            "must run --resync": "err_resync_needed",
            "dial tcp: no such host": "err_network",
            "something else": "err_sync_failed",
        }
        for text, key in cases.items():
            self.assertEqual(core.classify_error(text), key, text)
            self.assertIn(key, core.STRINGS["hu"])
            self.assertIn(key, core.STRINGS["en"])

    def test_non_retryable_set(self):
        for key in ("err_max_delete", "err_disk_full", "err_cloud_full",
                    "err_token_expired", "err_auth_expired"):
            self.assertFalse(core.is_retryable_error(key), key)
        self.assertTrue(core.is_retryable_error("err_network"))
        self.assertTrue(core.is_retryable_error("err_sync_failed"))


class TestInstanceAndMounts1045(Base):
    def test_instance_lock_held_and_fail_closed(self):
        lock = core.acquire_instance_lock(self.paths)
        self.assertIsNotNone(lock)
        try:
            # Same process/thread re-entry is the registry's job; a
            # second FileLock object in this thread sees the holder.
            other = core.FileLock(self.paths, "instance")
            self.assertTrue(other.acquire())
            other.release()
        finally:
            lock.release()
        # Fail-closed: locks dir replaced by a symlink -> error,
        # never "run anyway".
        locks = self.paths.locks_dir
        for child in locks.iterdir():
            child.unlink()
        locks.rmdir()
        outside = self.root / "locks-outside"
        outside.mkdir()
        locks.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(core.ZsSyncError) as ctx:
            core.acquire_instance_lock(self.paths)
        self.assertEqual(ctx.exception.key, "err_instance_lock_failed")

    def test_instance_lock_across_processes(self):
        script = (
            "import sys, time\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "import zssync_core as core\n"
            "from pathlib import Path\n"
            "root = Path(sys.argv[2])\n"
            "paths = core.Paths(home=root,"
            " config_dir=root/'.config'/'zssync',"
            " data_dir=root/'.local'/'share'/'zssync',"
            " cache_dir=root/'.cache'/'zssync')\n"
            "lock = core.acquire_instance_lock(paths)\n"
            "print('held' if lock else 'none', flush=True)\n"
            "time.sleep(10)\n")
        proc = subprocess.Popen(
            [sys.executable, "-c", script,
             str(Path(core.__file__).resolve().parent), str(self.root)],
            stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(proc.stdout.readline().strip(), "held")
            # Another process holds it: we get None, never a lock.
            self.assertIsNone(core.acquire_instance_lock(self.paths))
        finally:
            proc.terminate()
            proc.wait(timeout=10)
            proc.stdout.close()

    def test_process_parsing_and_old_instance(self):
        procs = core.parse_process_list(
            "  101 /usr/bin/python3 /home/u/.local/lib/zssync/zssync.py\n"
            "  102 /home/u/.local/bin/zssync --background\n"
            "  103 /usr/bin/firefox\n")
        found = core.find_zssync_processes(procs, exclude_pid=101)
        self.assertEqual([p["pid"] for p in found], [102])

    def test_processes_from_proc(self):
        proc = self.root / "proc"
        (proc / "201").mkdir(parents=True)
        (proc / "201" / "cmdline").write_bytes(
            b"/opt/rclone\x00mount\x00remote:\x00/home/u/Drive\x00")
        (proc / "self").mkdir()
        procs = core.processes_from_proc(proc)
        self.assertEqual(len(procs), 1)
        mounts = core.find_rclone_mount_processes(procs)
        self.assertEqual(mounts[0]["remote"], "remote")
        self.assertEqual(mounts[0]["mount_point"], "/home/u/Drive")

    def test_duplicate_and_orphan_mounts(self):
        procs = core.parse_process_list(
            "  201 /opt/rclone mount zssync-drive-1: /home/u/Drive "
            "--config /home/u/.config/zssync/rclone.conf\n"
            "  202 /opt/rclone mount zssync-drive-1: /home/u/Drive2\n"
            "  203 /opt/rclone mount zssync-mega-1: /home/u/Mega\n")
        mounts_text = (
            "zssync-drive-1: /home/u/Drive fuse.rclone rw 0 0\n"
            "zssync-drive-1: /home/u/Drive2 fuse.rclone rw 0 0\n"
            "zssync-old: /home/u/Old fuse.rclone rw 0 0\n")
        report = core.detect_duplicate_mounts(
            procs, mounts_text,
            known_mount_points=["/home/u/Drive", "/home/u/Mega"])
        self.assertIn("zssync-drive-1", report["duplicate_remotes"])
        orphan_points = {o["mount_point"]
                         for o in report["orphan_mounts"]}
        self.assertIn("/home/u/Old", orphan_points)      # no process
        self.assertIn("/home/u/Drive2", orphan_points)   # not owned
        stale = {m["mount_point"] for m in report["stale_processes"]}
        self.assertEqual(stale, {"/home/u/Mega"})


class TestDesktopAndAtomic30(Base):
    def test_exec_injection_refused(self):
        with self.assertRaises(ValueError):
            core.autostart_entry("/home/u/zssync\nExec=evil", "i", "hu")
        with self.assertRaises(ValueError):
            core.autostart_entry("/home/u/zssync", "i\nExec=evil", "hu")
        with self.assertRaises(ValueError):
            core._desktop_quote("a\nb")

    def test_exec_path_with_space_and_semicolon_quoted(self):
        exe = self.root / "my dir;evil" / "zssync"
        exe.parent.mkdir(parents=True)
        exe.write_text("#!/bin/sh\n", encoding="utf-8")
        entry = core.autostart_entry(str(exe), "zssync", "en")
        exec_lines = [ln for ln in entry.splitlines()
                      if ln.startswith("Exec=")]
        self.assertEqual(len(exec_lines), 1)
        self.assertIn(f'"{exe}" --background', exec_lines[0])

    def test_exec_command_line_args_quoted(self):
        entry = core.autostart_entry(
            "/usr/bin/python3 /home/u/my dir/zssync.py", "zssync", "hu")
        # shlex split: the spaced path was two tokens in the input,
        # each token is a separate, safe argument -- no injection.
        self.assertIn("Exec=/usr/bin/python3 /home/u/my dir/zssync.py "
                      "--background", entry)
        entry = core.autostart_entry(
            ["/usr/bin/python3", "/home/u/my dir/zssync.py"],
            "zssync", "hu")
        self.assertIn('Exec=/usr/bin/python3 "/home/u/my dir/zssync.py" '
                      "--background", entry)
        plain = core.autostart_entry("/home/u/.local/bin/zssync",
                                     "zssync", "hu")
        self.assertIn("Exec=/home/u/.local/bin/zssync --background",
                      plain)

    def test_atomic_write_no_partial_or_symlink(self):
        target = self.root / "state.json"
        core.atomic_write(target, "{}\n", 0o600, base=self.root)
        self.assertEqual(target.read_text(encoding="utf-8"), "{}\n")
        self.assertEqual(list(self.root.glob("state.json.*.tmp")), [])
        link = self.root / "link.json"
        link.symlink_to(target)
        with self.assertRaises(OSError):
            core.atomic_write(link, "evil", 0o600, base=self.root)
        self.assertEqual(target.read_text(encoding="utf-8"), "{}\n")


if __name__ == "__main__":
    unittest.main()
