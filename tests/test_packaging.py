"""0.5.1 phase-3 regression tests: installer, uninstaller, XDG, .deb,
Nemo actions and the headless share guard.

Shell behaviour is proven with a throwaway HOME and fake dependency
binaries on PATH (python3 wrapper that pretends PyQt6 exists, stub
rclone/fusermount3/gio). Nothing here touches the real home, runs apt
or needs a display.
"""
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import zssync_core as core  # noqa: E402
import zssync_sync as sync  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
REAL_PYTHON = sys.executable


class ShellCase(unittest.TestCase):
    """Base: temp HOME + fake dependency bin dir."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zssync-pkg-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.fakebin = self.tmp / "bin"
        self.fakebin.mkdir()
        # python3 wrapper: PyQt6 import succeeds, everything else is
        # the real interpreter (uninstall.sh runs real python code).
        self._stub("python3", f"""#!/bin/sh
if [ "$1" = "-c" ]; then
  case "$2" in *PyQt6*) exit 0;; esac
fi
exec {REAL_PYTHON} "$@"
""")
        self._stub("rclone", "#!/bin/sh\nexit 0\n")
        self._stub("gio", "#!/bin/sh\nexit 0\n")
        # fusermount3 fails only when the test asks for it.
        self._stub("fusermount3", """#!/bin/sh
if [ -n "${ZSSYNC_TEST_FUSERMOUNT_FAIL:-}" ]; then
  echo "fusermount3: failed to unmount" >&2
  exit 1
fi
exit 0
""")

    def _stub(self, name, text):
        path = self.fakebin / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)
        return path

    def env(self, **extra):
        env = {
            "HOME": str(self.home),
            "PATH": f"{self.fakebin}:/usr/bin:/bin",
            "LANG": "en_US.UTF-8",
            "TMPDIR": str(self.tmp),
        }
        env.update(extra)
        return env

    def run_script(self, script, *args, stdin="", **env_extra):
        return subprocess.run(
            ["bash", str(ROOT / script), *args],
            input=stdin, capture_output=True, text=True,
            env=self.env(**env_extra), cwd=str(self.tmp), timeout=120)

    def install(self, *args, **env_extra):
        return self.run_script("install.sh", *args, **env_extra)

    def uninstall(self, *args, **kwargs):
        return self.run_script("uninstall.sh", *args, **kwargs)

    @property
    def app_dir(self):
        return self.home / ".local" / "lib" / "zssync"

    @property
    def launcher(self):
        return self.home / ".local" / "bin" / "zssync"

    def seed_user_data(self):
        config = self.home / ".config" / "zssync"
        config.mkdir(parents=True)
        (config / "rclone.conf").write_text("[remote]\ntoken = SECRET\n",
                                            encoding="utf-8")
        (config / "settings.json").write_text("{}", encoding="utf-8")
        cache = self.home / ".cache" / "zssync"
        cache.mkdir(parents=True)
        (cache / "blob").write_text("cache", encoding="utf-8")
        pinned = (self.home / ".local" / "share" / "zssync" / "pinned"
                  / "acc1")
        pinned.mkdir(parents=True)
        (pinned / "file.txt").write_text("pinned copy", encoding="utf-8")
        return config, cache, pinned


class TestInstaller(ShellCase):
    def test_dry_run_copies_nothing_and_lists_unshare(self):
        res = self.install("--dry-run")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("zssync-unshare.nemo_action", res.stdout)
        self.assertEqual(list(self.home.rglob("*")), [])

    def test_install_twice_idempotent_and_version(self):
        first = self.install()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        tree1 = sorted(str(p.relative_to(self.home))
                       for p in self.home.rglob("*") if p.is_file())
        second = self.install()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertIn("0 files copied", second.stdout)
        tree2 = sorted(str(p.relative_to(self.home))
                       for p in self.home.rglob("*") if p.is_file())
        self.assertEqual(tree1, tree2)
        for action in ("pin", "free", "sync", "share", "unshare"):
            self.assertTrue(
                (self.home / ".local/share/nemo/actions"
                 / f"zssync-{action}.nemo_action").is_file(), action)
        version = subprocess.run([str(self.launcher), "--version"],
                                 capture_output=True, text=True,
                                 env=self.env(), timeout=30)
        self.assertEqual(version.stdout.strip(), "ZsSync 1.0.2")

    def test_symlink_destination_aborts_before_copying(self):
        victim = self.tmp / "victim.txt"
        victim.write_text("do not overwrite", encoding="utf-8")
        self.launcher.parent.mkdir(parents=True)
        self.launcher.symlink_to(victim)
        res = self.install()
        self.assertNotEqual(res.returncode, 0)
        self.assertNotIn("Done.", res.stdout)
        self.assertEqual(victim.read_text(encoding="utf-8"),
                         "do not overwrite")
        self.assertFalse(self.app_dir.exists(),
                         "nothing may be copied on a symlink conflict")

    def test_symlink_directory_component_aborts(self):
        elsewhere = self.tmp / "elsewhere"
        elsewhere.mkdir()
        (self.home / ".local").mkdir()
        (self.home / ".local" / "lib").symlink_to(elsewhere)
        res = self.install()
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_existing_different_file_is_backed_up(self):
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_text("my own launcher\n", encoding="utf-8")
        res = self.install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        backups = list(self.app_dir.glob(".backup-*/*"))
        self.assertTrue(backups, res.stdout)
        contents = [b.read_text(encoding="utf-8") for b in backups]
        self.assertIn("my own launcher\n", contents)
        self.assertIn("zssync.py", self.launcher.read_text(encoding="utf-8"))

    def test_copy_failure_is_honest_and_rerun_finishes(self):
        # Fault injection: cp fails for the desktop entry payload.
        self._stub("cp", f"""#!/bin/sh
case "$*" in
  *payload/zssync.desktop*.zssync-install-tmp*)
    echo "cp: simulated failure" >&2; exit 1;;
esac
exec /bin/cp "$@"
""")
        res = self.install()
        self.assertNotEqual(res.returncode, 0)
        self.assertNotIn("Done.", res.stdout)
        self.assertIn("did NOT finish", res.stdout + res.stderr)
        (self.fakebin / "cp").unlink()
        rerun = self.install()
        self.assertEqual(rerun.returncode, 0, rerun.stdout + rerun.stderr)
        self.assertTrue((self.home / ".local/share/applications"
                         / "zssync.desktop").is_file())

    def test_partial_state_and_stale_temp_rerun_clean(self):
        # Simulate a killed install: some files present (one stale),
        # a leftover temp file, the rest missing.
        self.app_dir.mkdir(parents=True)
        (self.app_dir / "zssync_core.py").write_text("stale", encoding="utf-8")
        stale = self.app_dir / ".zssync-install-tmp.abc123"
        stale.write_text("partial", encoding="utf-8")
        res = self.install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(stale.exists())
        self.assertNotEqual(
            (self.app_dir / "zssync_core.py").read_text(encoding="utf-8"),
            "stale")

    def test_custom_xdg_data_home_honoured(self):
        xdg = self.tmp / "xdg-data"
        res = self.install(XDG_DATA_HOME=str(xdg))
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue((xdg / "applications" / "zssync.desktop").is_file())
        self.assertTrue((xdg / "nemo/actions"
                         / "zssync-unshare.nemo_action").is_file())
        self.assertFalse((self.home / ".local/share/applications").exists())

    def test_relative_xdg_data_home_ignored(self):
        res = self.install(XDG_DATA_HOME="relative/data")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertIn("relative", res.stderr)
        self.assertTrue((self.home / ".local/share/applications"
                         / "zssync.desktop").is_file())
        self.assertFalse((self.tmp / "relative").exists(),
                         "nothing may be written relative to the cwd")


class TestUninstaller(ShellCase):
    def setUp(self):
        super().setUp()
        res = self.install()
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def test_yes_alone_never_deletes_token_or_pinned(self):
        config, cache, pinned = self.seed_user_data()
        res = self.uninstall("--yes")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(self.launcher.exists())
        self.assertFalse((self.home / ".local/share/nemo/actions"
                          / "zssync-unshare.nemo_action").exists())
        self.assertTrue((config / "rclone.conf").is_file(),
                        "--yes alone must keep the token")
        self.assertTrue((cache / "blob").is_file())
        self.assertTrue((pinned / "file.txt").is_file())

    def test_purge_data_keeps_pinned_without_own_confirmation(self):
        config, cache, pinned = self.seed_user_data()
        res = self.uninstall("--purge-data", stdin="n\n")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(config.exists())
        self.assertFalse(cache.exists())
        self.assertTrue((pinned / "file.txt").is_file(),
                        "pinned copies need their own confirmation")

    def test_purge_data_yes_deletes_pinned_too(self):
        config, cache, pinned = self.seed_user_data()
        res = self.uninstall("--purge-data", "--yes")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(config.exists())
        self.assertFalse(pinned.exists())

    def test_interactive_no_keeps_everything(self):
        config, cache, pinned = self.seed_user_data()
        res = self.uninstall(stdin="n\n")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue((config / "rclone.conf").is_file())
        self.assertTrue((pinned / "file.txt").is_file())

    def test_dry_run_deletes_nothing(self):
        config, _cache, _pinned = self.seed_user_data()
        res = self.uninstall("--dry-run", "--purge-data", "--yes")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(self.launcher.exists())
        self.assertTrue((config / "rclone.conf").is_file())

    def test_running_instance_stops_and_deletes_nothing(self):
        lock = (self.home / ".local/share/zssync/locks/instance.lock")
        lock.parent.mkdir(parents=True)
        fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            res = self.uninstall("--yes")
        finally:
            os.close(fd)
        self.assertNotEqual(res.returncode, 0)
        self.assertTrue(self.launcher.exists(),
                        "running instance: nothing may be deleted")

    def test_failed_unmount_stops_and_deletes_nothing(self):
        config, _cache, _pinned = self.seed_user_data()
        mount = self.home / "CloudMount"
        mount.mkdir()
        (config / "accounts.json").write_text(json.dumps(
            {"accounts": [{"mount_point": str(mount)}]}), encoding="utf-8")
        mounts = self.tmp / "mounts"
        mounts.write_text(
            f"remote: {mount} fuse.rclone rw,nosuid,nodev 0 0\n",
            encoding="utf-8")
        res = self.uninstall(
            "--yes", ZSSYNC_MOUNTS_FILE=str(mounts),
            ZSSYNC_TEST_FUSERMOUNT_FAIL="1")
        self.assertNotEqual(res.returncode, 0)
        self.assertTrue(self.launcher.exists(),
                        "live mount: nothing may be deleted")
        # And with a working fusermount it proceeds.
        ok = self.uninstall("--yes", ZSSYNC_MOUNTS_FILE=str(mounts))
        self.assertEqual(ok.returncode, 0, ok.stdout + ok.stderr)
        self.assertFalse(self.launcher.exists())

    def test_symlinked_config_dir_refused_on_purge(self):
        victim = self.tmp / "victim-config"
        victim.mkdir()
        (victim / "rclone.conf").write_text("token", encoding="utf-8")
        (self.home / ".config").mkdir(exist_ok=True)
        (self.home / ".config" / "zssync").symlink_to(victim)
        res = self.uninstall("--purge-data", "--yes")
        self.assertNotEqual(res.returncode, 0)
        self.assertTrue((victim / "rclone.conf").is_file(),
                        "purge must never delete through a symlink")

    def test_unknown_file_in_app_dir_kept(self):
        mine = self.app_dir / "my-notes.txt"
        mine.write_text("mine", encoding="utf-8")
        res = self.uninstall("--yes")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(mine.is_file())
        self.assertFalse((self.app_dir / "zssync_core.py").exists())

    def test_relative_xdg_ignored_on_uninstall(self):
        config, _cache, _pinned = self.seed_user_data()
        res = self.uninstall("--yes", XDG_CONFIG_HOME="relative/cfg")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue((config / "rclone.conf").is_file())
        self.assertFalse((self.tmp / "relative").exists())


class TestProgramXdgAndActions(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zssync-xdg-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_relative_xdg_env_falls_back(self):
        env = {"XDG_CONFIG_HOME": "rel/cfg", "XDG_DATA_HOME": "rel/data",
               "XDG_CACHE_HOME": "rel/cache"}
        with mock.patch.dict(os.environ, env):
            paths = core.Paths(home=self.tmp)
        self.assertEqual(paths.config_dir, self.tmp / ".config" / "zssync")
        self.assertEqual(paths.data_dir,
                         self.tmp / ".local" / "share" / "zssync")
        self.assertEqual(paths.cache_dir, self.tmp / ".cache" / "zssync")
        for p in (paths.config_dir, paths.data_dir, paths.cache_dir):
            self.assertTrue(p.is_absolute())

    def test_custom_xdg_env_everywhere(self):
        env = {"XDG_CONFIG_HOME": str(self.tmp / "cfg"),
               "XDG_DATA_HOME": str(self.tmp / "data"),
               "XDG_CACHE_HOME": str(self.tmp / "cache")}
        with mock.patch.dict(os.environ, env):
            paths = core.Paths(home=self.tmp / "home")
        self.assertEqual(paths.config_dir, self.tmp / "cfg" / "zssync")
        self.assertEqual(paths.nemo_actions_dir,
                         self.tmp / "data" / "nemo" / "actions")
        self.assertEqual(paths.emblems_dir,
                         self.tmp / "data" / "icons" / "hicolor"
                         / "scalable" / "emblems")
        self.assertEqual(paths.icons_dir,
                         self.tmp / "data" / "icons" / "hicolor"
                         / "scalable" / "apps")
        self.assertEqual(paths.autostart_file,
                         self.tmp / "cfg" / "autostart" / "zssync.desktop")
        self.assertEqual(paths.bookmarks_file,
                         self.tmp / "cfg" / "gtk-3.0" / "bookmarks")

    def make_paths(self):
        return core.Paths(
            home=self.tmp,
            config_dir=self.tmp / ".config" / "zssync",
            data_dir=self.tmp / ".local" / "share" / "zssync",
            cache_dir=self.tmp / ".cache" / "zssync")

    def test_unshare_action_installed_with_bilingual_text(self):
        paths = self.make_paths()
        installed = sync.install_nemo_actions(paths, "/usr/bin/zssync")
        names = {p.name for p in installed}
        self.assertIn("zssync-unshare.nemo_action", names)
        text = (paths.nemo_actions_dir
                / "zssync-unshare.nemo_action").read_text(encoding="utf-8")
        self.assertIn("Exec=/usr/bin/zssync --action unshare %F", text)
        self.assertIn("Name[hu]=", text)
        self.assertIn("visszavon", text)

    def test_symlinked_action_does_not_block_others(self):
        paths = self.make_paths()
        paths.nemo_actions_dir.mkdir(parents=True)
        victim = self.tmp / "victim"
        victim.write_text("keep", encoding="utf-8")
        (paths.nemo_actions_dir / "zssync-pin.nemo_action").symlink_to(victim)
        installed = sync.install_nemo_actions(paths, "/usr/bin/zssync")
        self.assertEqual(len(installed), 4)
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep")

    def test_emblem_symlink_destination_skipped(self):
        paths = self.make_paths()
        assets = self.tmp / "assets"
        assets.mkdir()
        (assets / "emblem-zssync-ok.svg").write_text("<svg/>",
                                                     encoding="utf-8")
        paths.emblems_dir.mkdir(parents=True)
        victim = self.tmp / "victim.svg"
        victim.write_text("keep", encoding="utf-8")
        (paths.emblems_dir / "emblem-zssync-ok.svg").symlink_to(victim)
        installed = sync.install_emblem_icons(paths, assets)
        self.assertEqual(installed, [])
        self.assertEqual(victim.read_text(encoding="utf-8"), "keep")

    def test_autostart_exec_quoted_for_space_in_home(self):
        spaced = self.tmp / "my home" / "zssync"
        spaced.parent.mkdir()
        spaced.write_text("#!/bin/sh\n", encoding="utf-8")
        entry = core.autostart_entry(str(spaced), "zssync", "en")
        self.assertIn(f'Exec="{spaced}" --background', entry)
        plain = core.autostart_entry("/usr/bin/zssync", "zssync", "en")
        self.assertIn("Exec=/usr/bin/zssync --background", plain)


class FakeResult:
    def __init__(self, returncode=0):
        self.returncode = returncode
        self.stdout = ""
        self.stderr = ""


class TestShareGuard(unittest.TestCase):
    def test_confirm_yes_no_and_tool_choice(self):
        calls = []

        def runner(cmd, input_text=None, timeout=None):
            calls.append(cmd)
            return FakeResult(0)

        which = lambda name: f"/usr/bin/{name}" if name == "zenity" else None
        self.assertTrue(sync.confirm_public_share(
            "en", ["/home/u/Drive/a.pdf"], runner=runner, which=which,
            environ={"DISPLAY": ":0"}))
        self.assertIn("--question", calls[0])
        self.assertTrue(any("public" in arg for arg in calls[0]))

        no = lambda cmd, input_text=None, timeout=None: FakeResult(1)
        self.assertFalse(sync.confirm_public_share(
            "hu", ["/x"], runner=no, which=which, environ={"DISPLAY": ":0"}))

    def test_confirm_none_without_tool_or_display(self):
        self.assertIsNone(sync.confirm_public_share(
            "en", ["/x"], which=lambda name: None,
            environ={"DISPLAY": ":0"}))
        self.assertIsNone(sync.confirm_public_share(
            "en", ["/x"], which=lambda name: f"/usr/bin/{name}",
            environ={}))

    def test_confirm_dialog_error_means_no(self):
        def boom(cmd, input_text=None, timeout=None):
            raise OSError("cannot run")
        self.assertFalse(sync.confirm_public_share(
            "en", ["/x"], runner=boom,
            which=lambda name: "/usr/bin/zenity",
            environ={"DISPLAY": ":0"}))

    def test_clipboard_uses_stdin_not_argv(self):
        seen = {}

        def runner(cmd, input_text=None, timeout=None):
            seen["cmd"] = cmd
            seen["input"] = input_text
            return FakeResult(0)

        which = lambda name: "/usr/bin/xclip" if name == "xclip" else None
        self.assertTrue(sync.copy_to_clipboard(
            "https://example.com/share/xyz", runner=runner, which=which,
            environ={"DISPLAY": ":0"}))
        self.assertEqual(seen["input"], "https://example.com/share/xyz")
        self.assertNotIn("https://example.com/share/xyz", seen["cmd"])
        self.assertFalse(sync.copy_to_clipboard(
            "https://example.com/x", runner=runner,
            which=lambda name: None, environ={"DISPLAY": ":0"}))

    def test_share_notification_warns_with_revoke_path_no_url(self):
        seen = {}

        def runner(cmd, input_text=None, timeout=None):
            seen["cmd"] = cmd
            return FakeResult(0)

        settings = core.Settings()
        ok = sync.notify_share_created(
            settings, "hu", copied=True, runner=runner,
            which=lambda name: "/usr/bin/notify-send")
        self.assertTrue(ok)
        body = seen["cmd"][-1]
        self.assertIn("Visszavonás", body)
        self.assertNotIn("http", body)


class TestVersionAndDeb(unittest.TestCase):
    def test_version_consistent_and_no_email_in_scripts(self):
        self.assertEqual(core.__version__, "1.0.2")
        email_re = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
        for name in ("install.sh", "uninstall.sh", "packaging/build_deb.sh",
                     "zssync.py", "zssync_app.py"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertIn("1.0.2", text, name)
            self.assertIsNone(email_re.search(text), name)

    @unittest.skipUnless(shutil.which("dpkg-deb"), "dpkg-deb missing")
    def test_deb_build_reproducible_neutral_maintainer_prerm(self):
        env = dict(os.environ, SOURCE_DATE_EPOCH="1767225600",
                   LANG="en_US.UTF-8")
        hashes = []
        for _ in range(2):
            res = subprocess.run(
                ["bash", str(ROOT / "packaging" / "build_deb.sh")],
                capture_output=True, text=True, env=env, timeout=180)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            deb = ROOT / "packaging" / "zssync_1.0.2_amd64.deb"
            hashes.append(hashlib.sha256(deb.read_bytes()).hexdigest())
        self.assertEqual(hashes[0], hashes[1],
                         "same SOURCE_DATE_EPOCH must give identical .deb")
        info = subprocess.run(["dpkg-deb", "--info", str(deb)],
                              capture_output=True, text=True, timeout=30)
        self.assertIn("Version: 1.0.2", info.stdout)
        self.assertIn("Maintainer: ZsSync Contributors", info.stdout)
        self.assertNotIn("@", info.stdout.split("Description:")[0]
                         .split("Maintainer:")[1])
        for dep in ("python3", "python3-pyqt6", "fuse3",
                    "libglib2.0-bin"):
            self.assertIn(dep, info.stdout)
        # 0.5.3: bundled rclone, amd64, no system-rclone dependency.
        self.assertIn("Architecture: amd64", info.stdout)
        depends = [ln.strip() for ln in info.stdout.splitlines()
                   if ln.strip().startswith("Depends:")][0]
        self.assertNotIn("rclone", depends)
        self.assertIn("Description: ZsSync", info.stdout)
        contents = subprocess.run(["dpkg-deb", "--contents", str(deb)],
                                  capture_output=True, text=True,
                                  timeout=30)
        for path in ("./usr/bin/zssync",
                     "./usr/share/applications/zssync.desktop",
                     "./usr/share/nemo/actions/zssync-unshare.nemo_action",
                     "./usr/share/nemo/actions/zssync-share.nemo_action",
                     "./usr/share/icons/hicolor/scalable/apps/zssync.svg",
                     "./usr/share/icons/hicolor/scalable/emblems/"
                     "emblem-zssync-ok.svg",
                     "./usr/share/icons/hicolor/48x48/apps/zssync.png",
                     "./usr/share/icons/hicolor/48x48/emblems/"
                     "emblem-zssync-ok.png",
                     "./usr/share/doc/zssync/README.hu.md",
                     "./usr/lib/zssync/vendor/rclone/rclone",
                     "./usr/lib/zssync/vendor/rclone/LICENSE"):
            self.assertIn(path, contents.stdout)

        # prerm: blocks removal AND upgrade while running (audit 10/45).
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            subprocess.run(["dpkg-deb", "-e", str(deb), str(tmp / "ctrl")],
                           check=True, capture_output=True, timeout=30)
            prerm = tmp / "ctrl" / "prerm"
            proc = tmp / "proc"
            (proc / "1234").mkdir(parents=True)
            (proc / "1234" / "cmdline").write_bytes(
                b"python3\x00/usr/lib/zssync/zssync.py\x00--background\x00")
            run_env = dict(os.environ, ZSSYNC_PROC_DIR=str(proc))
            remove = subprocess.run(["sh", str(prerm), "remove"],
                                    capture_output=True, text=True,
                                    env=run_env, timeout=30)
            self.assertEqual(remove.returncode, 1)
            self.assertIn("Quit ZsSync", remove.stderr)
            upgrade = subprocess.run(["sh", str(prerm), "upgrade", "0.5.3"],
                                     capture_output=True, text=True,
                                     env=run_env, timeout=30)
            self.assertEqual(upgrade.returncode, 1)
            (proc / "1234" / "cmdline").write_bytes(b"bash\x00")
            clean = subprocess.run(["sh", str(prerm), "remove"],
                                   capture_output=True, text=True,
                                   env=run_env, timeout=30)
            self.assertEqual(clean.returncode, 0)


if __name__ == "__main__":
    unittest.main()
