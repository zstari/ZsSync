#!/usr/bin/env python3
"""0.5.9 regressions, D lane (app/install/packaging).

Audit 9/10/13/19/21/22/24/25 + items 45-46. The VM has no PyQt6,
FUSE or Nemo, so: pure logic is extracted from zssync_app.py and
executed directly, shell behaviour is proven with a throwaway HOME
and a fake /proc, the thumbnailer helper is run for real against a
fake system thumbnailer, and UI tests skip without PyQt6. Live
Nemo/FUSE behaviour stays a target-machine check.
"""
import ast
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
APP_SRC = (ROOT / "zssync_app.py").read_text(encoding="utf-8")
INSTALL_SRC = (ROOT / "install.sh").read_text(encoding="utf-8")
UNINSTALL_SRC = (ROOT / "uninstall.sh").read_text(encoding="utf-8")
BUILD_SRC = (ROOT / "packaging" / "build_deb.sh").read_text(
    encoding="utf-8")
LICENSE_SRC = (ROOT / "LICENSE").read_text(encoding="utf-8")
REAL_PYTHON = sys.executable
JPEG = b"\xff\xd8\xff\xe0" + b"x" * 100


def load_app_logic():
    """Exec the pure helpers from zssync_app.py without PyQt6."""
    tree = ast.parse(APP_SRC)
    wanted = {
        "CRYPT_MIN_PASSWORD", "_CRYPT_COMMON", "_APP_TEXT",
        "THUMBNAILER_MIMES", "THUMBNAILER_HELPER_SRC", "_IMAGE_MAGIC",
        "crypt_password_weak", "validate_crypt_fields",
        "default_share_mode", "share_confirm_default_no",
        "_argv_basename", "classify_process", "scan_zssync_processes",
        "find_duplicate_processes", "stop_processes",
        "stop_bisync_processes", "app_prefs_file", "load_app_prefs",
        "_write_private_file", "save_app_prefs", "_image_suffix",
        "custom_icon_state_file", "apply_custom_icons",
        "_custom_icon_digest", "THUMBNAIL_RETRY_SECONDS",
        "thumbnail_attempts_file", "_load_json_dict",
        "record_thumbnail_attempts", "custom_icon_bytes",
        "missing_custom_icon_rows", "scan_mount_image_rows",
        "remove_custom_icons", "thumbnailer_dir",
        "thumbnailer_registration", "install_thumbnailer",
        "remove_thumbnailer", "account_mount_path",
        "acquire_instance_lock",
    }
    nodes = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.name in wanted:
            nodes.append(node)
        elif isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id in wanted
                for t in node.targets):
            nodes.append(node)
        elif isinstance(node, ast.AnnAssign) and isinstance(
                node.target, ast.Name) and node.target.id in wanted:
            nodes.append(node)
    import hashlib
    import logging
    import signal
    import time
    namespace = {
        "os": os, "json": json, "shutil": shutil,
        "subprocess": subprocess, "hashlib": hashlib,
        "signal": signal, "time": time, "Path": Path,
        "log": logging.getLogger("test059"),
        "__file__": str(ROOT / "zssync_app.py"),
        "core": SimpleNamespace(),
    }
    code = compile(ast.Module(body=nodes, type_ignores=[]),
                   "zssync_app-logic", "exec")
    exec(code, namespace)  # noqa: S102 - our own source, extracted
    return SimpleNamespace(**namespace)


logic = load_app_logic()


class TestCryptDialog9(unittest.TestCase):
    def test_salt_is_not_confirmation_and_mismatch_rejected(self):
        v = logic.validate_crypt_fields
        strong = "correct horse battery staple 42!"
        self.assertIsNone(v(strong, strong, ""))
        self.assertEqual(v(strong, strong + "x", ""),
                         "err_crypt_password_mismatch")
        # The old trap: re-typing the password into the salt field.
        self.assertEqual(v(strong, strong, strong),
                         "err_crypt_salt_equals_password")
        self.assertIsNone(v(strong, strong, "separate-salt-9"))

    def test_stronger_minimum_and_weak_warning(self):
        v = logic.validate_crypt_fields
        self.assertEqual(v("12345678", "12345678", ""),
                         "err_crypt_password_short")
        self.assertEqual(v("abcdefghijkl", "abcdefghijkl", ""),
                         "err_crypt_weak_unconfirmed")
        self.assertIsNone(v("abcdefghijkl", "abcdefghijkl", "",
                            weak_ack=True))
        for weak in ("password123456", "123456789012", "aaaaaaaaaaaa",
                     "jelszo123456", "qwerty123456"):
            self.assertTrue(logic.crypt_password_weak(weak), weak)
        self.assertFalse(logic.crypt_password_weak(
            "correct horse battery staple 42!"))

    def test_recovery_of_old_vault_still_possible(self):
        v = logic.validate_crypt_fields
        # Old 8-char password, salt == password (old trap): recovery
        # mode must still let the owner back in.
        self.assertIsNone(v("oldpass8", "oldpass8", "oldpass8",
                            recovery=True))
        self.assertEqual(v("oldpass8", "nope", "", recovery=True),
                         "err_crypt_password_mismatch")

    def test_dialog_fields_and_texts(self):
        self.assertIn("self.password_confirm", APP_SRC)
        self.assertIn('"crypt_salt"', APP_SRC)
        self.assertNotIn("Second password", APP_SRC)
        self.assertNotIn("Jelszó újra (nem kötelező", APP_SRC)
        for lang in ("hu", "en"):
            text = logic._APP_TEXT[lang]
            self.assertIn("12", text["crypt_password"])
            self.assertIn("obfuszkált" if lang == "hu" else "obscured",
                          text["crypt_obscured_hint"])
            self.assertIn("só" if lang == "hu" else "salt",
                          text["crypt_salt_hint"].casefold())


class TestShareDefaults25And13(unittest.TestCase):
    def test_restricted_default_no_public_preselect(self):
        self.assertEqual(logic.default_share_mode(
            ("public_view", "public_edit", "restricted")),
            "restricted")
        self.assertIsNone(logic.default_share_mode(("public_view",)))
        self.assertIn("default_share_mode(caps", APP_SRC)
        self.assertNotIn('self.mode = "public_view"', APP_SRC)

    def test_public_confirm_defaults_to_no_root_real_yes_no(self):
        self.assertTrue(logic.share_confirm_default_no("public_view"))
        self.assertTrue(logic.share_confirm_default_no("public_edit"))
        self.assertFalse(logic.share_confirm_default_no("restricted"))
        # Root second confirmation is ask_yes_no(default_no=True),
        # not the old OK-only QMessageBox.warning that always passed.
        self.assertNotIn('QMessageBox.warning(\n                self, t(self.lang, "btn_share_link"),\n                t(self.lang, "share_root_confirm"))',
                         APP_SRC)
        self.assertGreaterEqual(
            APP_SRC.count('"share_root_confirm"),\n'
                          '                    default_no=True)'), 1)

    def test_unshare_warns_invitees_keep_access_bilingual(self):
        for lang in ("hu", "en"):
            for key in ("unshare_confirm", "unshare_done"):
                text = logic._APP_TEXT[lang][key].casefold()
                self.assertIn("e-mail", text)
                self.assertTrue("meghív" in text or "invit" in text)


class TestProcesses45(unittest.TestCase):
    def _mount(self, pid, remote="zssync-drive-1",
               mount="/home/u/Google Drive"):
        return {"pid": pid, "kind": "mount", "remote": remote,
                "mount_point": mount, "argv": []}

    def test_classify_strict(self):
        c = logic.classify_process
        self.assertEqual(c(10, ["python3", "/x/zssync.py"])["kind"],
                         "gui")
        self.assertIsNone(c(10, ["python3", "/x/zssync.py",
                                 "--action", "share", "/f"]))
        self.assertIsNone(c(10, ["gedit", "/x/zssync_app.py"]))
        self.assertIsNone(c(10, ["python3", "/x/zssync.py"],
                            own_pid=10))
        mount = c(11, ["/x/vendor/rclone/rclone", "mount",
                       "zssync-drive-1:", "/home/u/Google Drive",
                       "--config", "/home/u/.config/zssync/rclone.conf"])
        self.assertEqual(mount["kind"], "mount")
        # The user's own rclone mount is not ours.
        self.assertIsNone(c(12, ["rclone", "mount", "myremote:",
                                 "/mnt/x", "--config", "/home/u/r.conf"]))

    def test_duplicate_and_orphan_detection(self):
        acc = SimpleNamespace(
            id="drive-1", remote="zssync-drive-1",
            mount_point="/home/u/Google Drive")
        normal = [self._mount(100)]
        self.assertEqual(
            logic.find_duplicate_processes(normal, [acc]), [])
        dup = [self._mount(100), self._mount(200),
               {"pid": 50, "kind": "gui", "argv": []},
               self._mount(300, remote="zssync-drive-9",
                           mount="/home/u/Other")]
        flagged = logic.find_duplicate_processes(dup, [acc])
        by_pid = {f["pid"]: f["flag"] for f in flagged}
        self.assertEqual(by_pid[50], "old_gui")
        self.assertEqual(by_pid[100], "duplicate_mount")
        self.assertNotIn(200, by_pid)  # newest kept
        self.assertEqual(by_pid[300], "orphan_mount")

    def test_scan_and_stop_with_fake_proc(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            for pid, argv in (
                    (4242, ["python3", "/old/zssync.py"]),
                    (4243, ["rclone", "mount", "zssync-drive-1:",
                            "/home/u/Google Drive", "--config",
                            "/home/u/.config/zssync/rclone.conf"])):
                folder = proc / str(pid)
                folder.mkdir()
                (folder / "cmdline").write_bytes(
                    b"\0".join(a.encode() for a in argv) + b"\0")
            found = logic.scan_zssync_processes(
                proc, uid=os.getuid(), own_pid=1)
            self.assertEqual({p["pid"] for p in found}, {4242, 4243})
            killed = []
            items = [dict(p, flag="old_gui") for p in found
                     if p["kind"] == "gui"]
            stopped, remaining = logic.stop_processes(
                items, proc_root=proc, uid=os.getuid(), grace=0,
                kill=lambda pid, sig: killed.append((pid, sig)))
            self.assertEqual([k[0] for k in killed], [4242])
            # PID-reuse guard: a stale item with wrong mount is safe.
            killed.clear()
            stale = [dict(found[1], mount_point="/elsewhere")]
            logic.stop_processes(
                stale, proc_root=proc, uid=os.getuid(), grace=0,
                kill=lambda pid, sig: killed.append(pid))
            self.assertEqual(killed, [])

    def test_instance_lock_fail_closed(self):
        class BoomLock:
            def __init__(self, *a, **k):
                pass

            def acquire(self):
                raise OSError("disk gone")

        paths = SimpleNamespace(
            ensure_private_dirs=lambda: None)
        logic.acquire_instance_lock.__globals__["core"] = \
            SimpleNamespace(FileLock=BoomLock)
        self.assertIs(logic.acquire_instance_lock(paths), False)
        self.assertIn("instance_lock is False", APP_SRC)
        self.assertIn("instance_lock_failed", APP_SRC)

    def test_startup_offer_and_no_remount_of_duplicate(self):
        self.assertIn("_check_duplicates", APP_SRC)
        self.assertIn("duplicate_offer", APP_SRC)
        self.assertIn("not in self._duplicate_mounts", APP_SRC)
        self.assertIn("default_no=True", APP_SRC)


class TestBatterySleep19(unittest.TestCase):
    def test_stop_bisync_only_ours(self):
        with tempfile.TemporaryDirectory() as tmp:
            proc = Path(tmp)
            for pid, argv in (
                    (5001, ["rclone", "bisync", "/home/u/Docs",
                            "zssync-drive-1:Docs", "--config",
                            "/home/u/.config/zssync/rclone.conf"]),
                    (5002, ["rclone", "bisync", "/home/u/Other",
                            "myremote:x", "--config", "/home/u/r.conf"])):
                folder = proc / str(pid)
                folder.mkdir()
                (folder / "cmdline").write_bytes(
                    b"\0".join(a.encode() for a in argv) + b"\0")
            killed = []
            n = logic.stop_bisync_processes(
                "/home/u/Docs", "zssync-drive-1", proc_root=proc,
                kill=lambda pid, sig: killed.append(pid))
            self.assertEqual((n, killed), (1, [5001]))

    def test_ui_wiring(self):
        self.assertIn("_stop_running_syncs(\"sleep\")", APP_SRC)
        self.assertIn("_stop_running_syncs(\"battery\", "
                      "automatic_only=True)", APP_SRC)
        self.assertIn("cancel_event", APP_SRC)
        for lang in ("hu", "en"):
            self.assertIn("sync_stopped_battery",
                          logic._APP_TEXT[lang])
            self.assertIn("sync_stopped_sleep",
                          logic._APP_TEXT[lang])


class TestNemoPreview46(unittest.TestCase):
    def _paths(self, root):
        paths = SimpleNamespace(
            home=root, config_dir=root / ".config" / "zssync",
            data_dir=root / ".local" / "share" / "zssync",
            cache_dir=root / ".cache" / "zssync",
            data_home=root / ".local" / "share")
        return paths

    def test_prefs_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths = self._paths(Path(tmp))
            prefs = logic.load_app_prefs(paths)
            # custom-icon scoped to mounts: on. Thumbnailer is
            # system-wide per MIME: off until explicit opt-in.
            self.assertTrue(prefs["nemo_custom_icon"])
            self.assertFalse(prefs["nemo_thumbnailer"])
            self.assertTrue(logic.save_app_prefs(paths, prefs))
            mode = stat.S_IMODE(
                logic.app_prefs_file(paths).stat().st_mode)
            self.assertEqual(mode, 0o600)

    def test_custom_icon_scoped_and_removable(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = self._paths(root)
            mount = root / "Google Drive"
            mount.mkdir()
            acc = SimpleNamespace(id="drive-1", provider="drive",
                                  mount_point=str(mount))
            rows = [("foto.jpg", "foto.jpg", False, 123, 456.0, False),
                    ("evil.jpg", "../evil.jpg", False, 1, 1.0, False)]
            calls = []

            def runner(cmd, **kwargs):
                calls.append(list(cmd))
                return SimpleNamespace(returncode=0)

            applied = logic.apply_custom_icons(
                paths, acc, rows,
                {"foto.jpg": JPEG, "../evil.jpg": JPEG},
                runner=runner, which=lambda n: "/usr/bin/gio")
            self.assertEqual(applied, 1)
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][2], str(mount / "foto.jpg"))
            self.assertIn("metadata::custom-icon", calls[0])
            # Idempotent: same size/mtime is not re-set.
            self.assertEqual(logic.apply_custom_icons(
                paths, acc, rows, {"foto.jpg": JPEG},
                runner=runner, which=lambda n: "/usr/bin/gio"), 0)
            removed = logic.remove_custom_icons(
                paths, runner=runner, which=lambda n: "/usr/bin/gio")
            self.assertEqual(removed, 1)
            self.assertIn("unset", calls[-1])

    def test_thumbnailer_install_remove_marked_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = self._paths(root)
            acc = SimpleNamespace(id="drive-1", provider="drive",
                                  mount_point=str(root / "Mount"))
            self.assertTrue(logic.install_thumbnailer(paths, [acc]))
            reg = logic.thumbnailer_registration(paths)
            text = reg.read_text(encoding="utf-8")
            self.assertIn("X-ZsSync=1", text)
            self.assertIn("image/jpeg", text)
            helper = logic.thumbnailer_dir(paths) \
                / "zssync-thumbnailer.py"
            self.assertTrue(helper.is_file())
            self.assertTrue(logic.remove_thumbnailer(paths))
            self.assertFalse(reg.exists())
            # A foreign registration is never overwritten/removed.
            reg.parent.mkdir(parents=True, exist_ok=True)
            reg.write_text("[Thumbnailer Entry]\nExec=other %i %o\n",
                           encoding="utf-8")
            self.assertFalse(logic.install_thumbnailer(paths, [acc]))
            logic.remove_thumbnailer(paths)
            self.assertTrue(reg.exists())

    def test_helper_delegates_local_and_refuses_cloud(self):
        """Real helper run: local file -> system thumbnailer;
        cloud file with unsupported provider -> exit 1, no read."""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = self._paths(root)
            mount = root / "Mount"
            mount.mkdir()
            (mount / "foto.jpg").write_bytes(b"cloud-bytes")
            acc = SimpleNamespace(id="mega-1", provider="mega",
                                  mount_point=str(mount))
            self.assertTrue(logic.install_thumbnailer(paths, [acc]))
            helper = logic.thumbnailer_dir(paths) \
                / "zssync-thumbnailer.py"
            # Fake system thumbnailer for local files.
            sysdir = root / "sys-thumb"
            sysdir.mkdir()
            fake = root / "fake-thumb.sh"
            fake.write_text(
                "#!/bin/sh\nprintf 'PNGDATA' > \"$2\"\n",
                encoding="utf-8")
            fake.chmod(0o755)
            (sysdir / "gdk-pixbuf.thumbnailer").write_text(
                "[Thumbnailer Entry]\n"
                f"Exec={fake} %i %o %s\n"
                "MimeType=image/jpeg;image/png;\n", encoding="utf-8")
            env = dict(os.environ)
            env["HOME"] = str(root)
            env["XDG_DATA_DIRS"] = str(root)
            # Helper looks in $XDG_DATA_DIRS/thumbnailers; place it.
            (root / "thumbnailers").mkdir()
            shutil.copy(sysdir / "gdk-pixbuf.thumbnailer",
                        root / "thumbnailers" / "gdk-pixbuf.thumbnailer")
            local = root / "local.jpg"
            local.write_bytes(JPEG)
            out = root / "out.png"
            res = subprocess.run(
                [REAL_PYTHON, str(helper), str(local), str(out),
                 "128"], capture_output=True, text=True, env=env,
                timeout=30)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(out.read_bytes(), b"PNGDATA")
            # Inside the mount (MEGA: no provider thumbnail) the
            # helper must refuse, never read/download the file.
            out2 = root / "out2.png"
            res = subprocess.run(
                [REAL_PYTHON, str(helper), str(mount / "foto.jpg"),
                 str(out2), "128"], capture_output=True, text=True,
                env=env, timeout=30)
            self.assertEqual(res.returncode, 1)
            self.assertFalse(out2.exists())


class ShellCase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="zssync-059-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.fakebin = self.tmp / "bin"
        self.fakebin.mkdir()
        self._stub("python3", f"""#!/bin/sh
if [ "$1" = "-c" ]; then
  case "$2" in *PyQt6*) exit 0;; esac
fi
exec {REAL_PYTHON} "$@"
""")
        self._stub("gio", "#!/bin/sh\nexit 0\n")
        self._stub("fusermount3", "#!/bin/sh\nexit 0\n")
        self.proc = self.tmp / "proc"
        self.proc.mkdir()

    def _stub(self, name, text):
        path = self.fakebin / name
        path.write_text(text, encoding="utf-8")
        path.chmod(0o755)

    def env(self, **extra):
        env = {"HOME": str(self.home),
               "PATH": f"{self.fakebin}:/usr/bin:/bin",
               "LANG": "en_US.UTF-8", "TMPDIR": str(self.tmp),
               "ZSSYNC_PROC_DIR": str(self.proc),
               "ZSSYNC_MOUNTS_FILE": str(self.tmp / "mounts")}
        env.update(extra)
        return env

    def run_script(self, script, *args, stdin="", **extra):
        return subprocess.run(
            ["bash", str(ROOT / script), *args], input=stdin,
            capture_output=True, text=True, env=self.env(**extra),
            cwd=str(self.tmp), timeout=120)

    def fake_running(self, pid=4242):
        folder = self.proc / str(pid)
        folder.mkdir()
        (folder / "cmdline").write_bytes(
            b"python3\0/home/u/.local/lib/zssync/zssync.py\0")


class TestInstaller059(ShellCase):
    def test_running_instance_refuses_upgrade(self):
        self.fake_running()
        res = self.run_script("install.sh", "--yes")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("currently running", res.stderr)
        self.assertFalse(
            (self.home / ".local" / "lib" / "zssync").exists())
        dry = self.run_script("install.sh", "--dry-run")
        self.assertEqual(dry.returncode, 0, dry.stdout + dry.stderr)
        self.assertIn("would stop", dry.stdout)

    def test_umask_independent_modes_and_license(self):
        res = subprocess.run(
            ["bash", "-c",
             f"umask 000; exec bash {ROOT}/install.sh --yes"],
            capture_output=True, text=True, env=self.env(),
            cwd=str(self.tmp), timeout=120)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        app = self.home / ".local" / "lib" / "zssync"
        for folder in (app, app / "assets", app / "vendor" / "rclone",
                       self.home / ".local" / "bin",
                       self.home / ".local" / "share" / "applications"):
            self.assertEqual(
                stat.S_IMODE(folder.stat().st_mode), 0o755, folder)
        self.assertTrue((app / "LICENSE").is_file())
        self.assertIn("GPLv3", (app / "LICENSE").read_text(
            encoding="utf-8"))

    def test_intermediate_symlink_icon_dir_aborts(self):
        victim = self.tmp / "victim"
        victim.mkdir()
        icons = self.home / ".local" / "share" / "icons" / "hicolor"
        icons.mkdir(parents=True)
        (icons / "48x48").symlink_to(victim)
        res = self.run_script("install.sh", "--yes")
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("symlink", res.stderr)
        self.assertEqual(list(victim.iterdir()), [])


class TestUninstaller059(ShellCase):
    def test_intermediate_symlink_not_deleted_through(self):
        victim = self.tmp / "victim"
        victim.mkdir()
        (victim / "zssync-pin.nemo_action").write_text(
            "keep me", encoding="utf-8")
        nemo = self.home / ".local" / "share" / "nemo"
        nemo.mkdir(parents=True)
        (nemo / "actions").symlink_to(victim)
        res = self.run_script("uninstall.sh", "--yes")
        self.assertNotEqual(res.returncode, 0)
        self.assertEqual(
            (victim / "zssync-pin.nemo_action").read_text(
                encoding="utf-8"), "keep me")

    def test_running_old_instance_stops_uninstall(self):
        self.fake_running()
        app = self.home / ".local" / "lib" / "zssync"
        app.mkdir(parents=True)
        (app / "zssync.py").write_text("# x\n", encoding="utf-8")
        res = self.run_script("uninstall.sh", "--yes")
        self.assertNotEqual(res.returncode, 0)
        self.assertTrue((app / "zssync.py").exists())

    def test_thumbnailer_artefacts_removed_foreign_kept(self):
        reg_dir = self.home / ".local" / "share" / "thumbnailers"
        reg_dir.mkdir(parents=True)
        reg = reg_dir / "zssync-provider.thumbnailer"
        reg.write_text("[Thumbnailer Entry]\nX-ZsSync=1\nExec=x\n",
                       encoding="utf-8")
        helper_dir = (self.home / ".local" / "share" / "zssync"
                      / "thumbnailer")
        helper_dir.mkdir(parents=True)
        (helper_dir / "zssync-thumbnailer.py").write_text(
            "# helper\n", encoding="utf-8")
        res = self.run_script("uninstall.sh", "--yes")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertFalse(reg.exists())
        self.assertFalse(helper_dir.exists())
        reg.write_text("[Thumbnailer Entry]\nExec=other\n",
                       encoding="utf-8")
        res = self.run_script("uninstall.sh", "--yes")
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        self.assertTrue(reg.exists())


class TestLicence24(unittest.TestCase):
    def test_license_bilingual_pyqt_gpl_rclone_mit(self):
        for needle in ("MIT License", "PyQt6 (GPLv3)",
                       "python3-pyqt6", "Distribution condition",
                       "Terjesztési feltétel", "rclone (MIT)",
                       "vendor/rclone/LICENSE", "not legal advice",
                       "nem jogi tanács"):
            self.assertIn(needle, LICENSE_SRC)

    def test_deb_copyright_and_prerm_upgrade(self):
        self.assertIn("License: GPL-3", BUILD_SRC)
        self.assertIn("Riverbank Computing", BUILD_SRC)
        self.assertIn("remove|deconfigure|upgrade", BUILD_SRC)
        self.assertNotIn("restart it after the upgrade", BUILD_SRC)
        self.assertIn('VERSION="1.3.0"', BUILD_SRC)
        self.assertIn('VERSION="1.3.0"', INSTALL_SRC)


class TestPrermUpgrade45(unittest.TestCase):
    def test_prerm_refuses_upgrade_while_running(self):
        start = BUILD_SRC.index("cat > \"$STAGE/DEBIAN/prerm\" <<'EOF'")
        body = BUILD_SRC[start:].split("\n", 1)[1].split("\nEOF\n", 1)[0]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prerm = root / "prerm"
            prerm.write_text(body + "\n", encoding="utf-8")
            proc = root / "proc" / "4242"
            proc.mkdir(parents=True)
            (proc / "cmdline").write_bytes(
                b"python3\0/usr/lib/zssync/zssync.py\0")
            env = dict(os.environ, ZSSYNC_PROC_DIR=str(root / "proc"))
            for action in ("upgrade", "remove"):
                res = subprocess.run(
                    ["sh", str(prerm), action, "0.5.9"],
                    capture_output=True, text=True, env=env,
                    timeout=30)
                self.assertEqual(res.returncode, 1, action)
                self.assertIn("ZsSync is running", res.stderr)
                self.assertIn("A ZsSync fut", res.stderr)
            (proc / "cmdline").write_bytes(b"python3\0other.py\0")
            res = subprocess.run(["sh", str(prerm), "upgrade", "0.5.9"],
                                 capture_output=True, text=True,
                                 env=env, timeout=30)
            self.assertEqual(res.returncode, 0, res.stderr)


class TestBilingualParity(unittest.TestCase):
    def test_app_text_keys_match(self):
        self.assertEqual(set(logic._APP_TEXT["hu"]),
                         set(logic._APP_TEXT["en"]))
        for lang, table in logic._APP_TEXT.items():
            for key, text in table.items():
                self.assertTrue(text.strip(), f"{lang}:{key}")


try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication  # noqa: F401
    HAS_PYQT = True
except Exception:
    HAS_PYQT = False


@unittest.skipUnless(HAS_PYQT, "PyQt6 not available")
class TestUi059(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT))
        cls.qt_app = QApplication.instance() or QApplication(sys.argv)

    def test_crypt_dialog_fields(self):
        import zssync_app as app_mod
        import zssync_core as core
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            paths = core.Paths(
                home=home, config_dir=home / ".config" / "zssync",
                data_dir=home / ".local" / "share" / "zssync",
                cache_dir=home / ".cache" / "zssync")
            from PyQt6.QtWidgets import QWidget

            class Window(QWidget):
                lang = "hu"

                def __init__(self):
                    super().__init__()
                    self.paths = paths

                def show_error(self, *a):
                    return None

            window = Window()
            acc = SimpleNamespace(id="drive-1", provider="drive",
                                  label="Drive")
            dialog = app_mod.CryptDialog(window, [acc])
            self.assertTrue(hasattr(dialog, "password_confirm"))
            dialog.confirm.setChecked(True)
            dialog.password.setText("correct horse battery 42!")
            dialog.password_confirm.setText("different")
            self.assertFalse(dialog.create_btn.isEnabled())
            dialog.password_confirm.setText(
                "correct horse battery 42!")
            dialog.password2.setText("correct horse battery 42!")
            self.assertFalse(dialog.create_btn.isEnabled())
            dialog.password2.setText("")
            self.assertTrue(dialog.create_btn.isEnabled())
            dialog.close()


if __name__ == "__main__":
    unittest.main()
