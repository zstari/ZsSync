"""Items 70-73 (1.3.0): file managers, update unmount, About, font.

70: update install failed on a busy mount with a generic message.
71: right-click actions, emblems and sidebar in Nemo, Nautilus
    (GNOME) and Dolphin (KDE), without breaking Nemo.
72: About was stale ("bundled with ZsSync 0.5.2", long licence).
73: font size came back small after restart/update.
Positioning: not only Mint, the major distributions with a .deb.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import zssync_core as core  # noqa: E402
import zssync_sync as sync  # noqa: E402
import zssync_accounts as accounts  # noqa: E402

APP_SRC = (ROOT / "zssync_app.py").read_text(encoding="utf-8")
CORE_SRC = (ROOT / "zssync_core.py").read_text(encoding="utf-8")
SYNC_SRC = (ROOT / "zssync_sync.py").read_text(encoding="utf-8")
BUILD_SRC = (ROOT / "packaging/build_deb.sh").read_text(
    encoding="utf-8")

try:
    import zssync_app as app_mod
    HAVE_QT = True
except Exception:
    app_mod = None
    HAVE_QT = False


def make_paths(root):
    return core.Paths(home=root, config_home=root / "cfg",
                      data_home=root / "data",
                      cache_home=root / "cache")


class TestFileManagerIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.paths = make_paths(self.root)

    def test_all_three_managers_install(self):
        installed = sync.install_file_manager_integrations(
            self.paths, "/usr/bin/zssync", "hu")
        names = {str(p.relative_to(self.root)) for p in installed}
        # Nemo unchanged: five actions.
        for action in ("pin", "free", "sync", "share", "unshare"):
            self.assertIn(
                f"data/nemo/actions/zssync-{action}.nemo_action",
                names)
        # Nautilus: extension + five scripts, executable.
        self.assertIn(
            "data/nautilus-python/extensions/zssync_nautilus.py",
            names)
        scripts = list(
            (self.paths.nautilus_scripts_dir / "ZsSync").iterdir())
        self.assertEqual(len(scripts), 5)
        for script in scripts:
            self.assertTrue(os.access(script, os.X_OK), script)
            self.assertIn("--action", script.read_text(
                encoding="utf-8"))
        # Dolphin: Plasma 6 and Plasma 5 menus, executable.
        for directory in (self.paths.dolphin_servicemenus_dir,
                          self.paths.dolphin_servicemenus_legacy_dir):
            menu = directory / "zssync.desktop"
            self.assertTrue(menu.is_file())
            self.assertTrue(os.access(menu, os.X_OK), menu)
            text = menu.read_text(encoding="utf-8")
            self.assertIn("X-KDE-Submenu=ZsSync", text)
            self.assertIn("Name[hu]=", text)
            for action in ("pin", "free", "sync", "share",
                           "unshare"):
                self.assertIn(f"Exec=/usr/bin/zssync --action "
                              f"{action} %F", text)

    def test_nautilus_extension_compiles_and_filters(self):
        sync.install_nautilus_integration(
            self.paths, "/usr/bin/zssync", "en")
        ext = (self.paths.nautilus_python_dir
               / "zssync_nautilus.py").read_text(encoding="utf-8")
        compile(ext, "zssync_nautilus.py", "exec")
        self.assertIn("Nautilus.MenuProvider", ext)
        self.assertIn("get_file_items", ext)
        self.assertIn("get_background_items", ext)
        self.assertIn("accounts.json", ext)
        # Both languages are in the extension, no shell anywhere.
        self.assertIn("Mindig elérhető legyen", ext)
        self.assertIn("Always keep on this device", ext)
        self.assertNotIn("shell=True", ext)

    def test_nautilus_script_language_switch_removes_stale(self):
        sync.install_nautilus_integration(
            self.paths, "/usr/bin/zssync", "hu")
        sync.install_nautilus_integration(
            self.paths, "/usr/bin/zssync", "en")
        names = {p.name for p in
                 (self.paths.nautilus_scripts_dir / "ZsSync")
                 .iterdir()}
        self.assertIn("Always keep on this device", names)
        self.assertNotIn("Mindig elérhető legyen", names)
        self.assertEqual(len(names), 5)

    def test_dolphin_system_menu_suppresses_user_copy(self):
        sync.install_dolphin_actions(self.paths, "/usr/bin/zssync",
                                     system_file=self.root / "none")
        self.assertTrue(
            (self.paths.dolphin_servicemenus_dir
             / "zssync.desktop").is_file())
        system = self.root / "system-zssync.desktop"
        system.write_text("[Desktop Entry]\n", encoding="utf-8")
        installed = sync.install_dolphin_actions(
            self.paths, "/usr/bin/zssync", system_file=system)
        self.assertEqual(installed, [])
        self.assertFalse(
            (self.paths.dolphin_servicemenus_dir
             / "zssync.desktop").exists())

    def test_remove_only_own_files(self):
        sync.install_file_manager_integrations(
            self.paths, "/usr/bin/zssync", "en")
        foreign = (self.paths.nautilus_scripts_dir / "ZsSync"
                   / "my own script")
        foreign.write_text("#!/bin/sh\n", encoding="utf-8")
        self.assertEqual(
            sync.remove_nautilus_integration(self.paths), 6)
        self.assertEqual(sync.remove_dolphin_actions(self.paths), 2)
        self.assertTrue(foreign.is_file())

    def test_sidebar_places(self):
        # KDE place: added once, others preserved, removed cleanly.
        places = self.paths.kde_places_file
        places.parent.mkdir(parents=True, exist_ok=True)
        places.write_text(
            '<?xml version="1.0"?><xbel version="1.0">'
            '<bookmark href="file:///home/u/Documents">'
            "<title>Docs</title></bookmark></xbel>",
            encoding="utf-8")
        mount = self.root / "Google Drive"
        self.assertTrue(core.add_kde_place(
            places, mount, "Google Drive", "zssync-drive"))
        self.assertTrue(core.add_kde_place(
            places, mount, "Google Drive", "zssync-drive"))
        text = places.read_text(encoding="utf-8")
        self.assertEqual(text.count("Google%20Drive"), 1)
        self.assertIn("Docs", text)
        self.assertIn('name="zssync-drive"', text)
        self.assertTrue(core.remove_kde_place(places, mount))
        text = places.read_text(encoding="utf-8")
        self.assertNotIn("Google", text)
        self.assertIn("Docs", text)

    def test_corrupt_kde_places_never_overwritten(self):
        places = self.paths.kde_places_file
        places.parent.mkdir(parents=True, exist_ok=True)
        places.write_text("not xml at all", encoding="utf-8")
        self.assertFalse(core.add_kde_place(
            places, self.root / "Drive", "Drive"))
        self.assertEqual(places.read_text(encoding="utf-8"),
                         "not xml at all")

    def test_gnome_detection(self):
        self.assertTrue(core.desktop_is_gnome(
            {"XDG_CURRENT_DESKTOP": "GNOME"}))
        self.assertTrue(core.desktop_is_gnome(
            {"XDG_CURRENT_DESKTOP": "ubuntu:GNOME"}))
        self.assertFalse(core.desktop_is_gnome(
            {"XDG_CURRENT_DESKTOP": "X-Cinnamon"}))
        self.assertFalse(core.desktop_is_gnome(
            {"XDG_CURRENT_DESKTOP": "KDE"}))
        self.assertFalse(core.desktop_is_gnome({}))

    def test_deb_ships_dolphin_menu_and_suggests(self):
        self.assertIn("/usr/share/kio/servicemenus/zssync.desktop",
                      BUILD_SRC)
        self.assertIn("chmod 0755 \"$STAGE/usr/share/kio/"
                      "servicemenus/zssync.desktop\"", BUILD_SRC)
        self.assertIn("Suggests: nemo, nautilus, dolphin, "
                      "python3-nautilus", BUILD_SRC)
        # File managers are never pulled in as hard dependencies.
        self.assertNotIn("Depends: python3 (>= 3.10), "
                         "python3-pyqt6, fuse3, libglib2.0-bin, nemo",
                         BUILD_SRC)


class TestUpdateUnmountBusy(unittest.TestCase):
    """Item 70: busy mount retries, reason logged, clear message."""

    def _manager(self, root, runner, mounts):
        paths = make_paths(root)
        paths.ensure_private_dirs()
        mgr = accounts.AccountManager(
            paths, core.Settings(), runner=runner,
            which=lambda name: f"/usr/bin/{name}",
            mounts_text=lambda: mounts())
        account = accounts.Account(
            id="google-drive", provider="drive",
            label="Google Drive", remote="zssync-drive-google-drive",
            mount_point=str(root / "Google Drive"))
        mgr.store.save([account])
        return mgr, account

    def test_busy_mount_retries_then_succeeds(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            state = {"mounted": True, "calls": 0}

            def runner(cmd, timeout=None):
                state["calls"] += 1
                if state["calls"] < 3:
                    return core.Result(
                        1, "", "fusermount3: failed to unmount: "
                               "Device or resource busy")
                state["mounted"] = False
                return core.Result(0, "", "")

            def mounts():
                return (f"rclone {root}/Google\\040Drive fuse.rclone"
                        if state["mounted"] else "")

            mgr, account = self._manager(root, runner, mounts)
            with mock.patch.object(
                    core, "is_mounted",
                    side_effect=lambda mp, text=None:
                    state["mounted"]):
                mgr.unmount_account(account.id, keep_remembered=True,
                                    wait_seconds=10)
            self.assertEqual(state["calls"], 3)
            self.assertFalse(state["mounted"])

    def test_busy_mount_failure_is_honest(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            def runner(cmd, timeout=None):
                return core.Result(1, "", "Device or resource busy")

            mgr, account = self._manager(
                root, runner, lambda: "mounted")
            with mock.patch.object(core, "is_mounted",
                                   return_value=True):
                with self.assertRaises(core.ZsSyncError) as ctx:
                    mgr.unmount_account(account.id,
                                        keep_remembered=True,
                                        wait_seconds=2)
            self.assertEqual(ctx.exception.key, "err_unmount_failed")

    def test_update_dialog_offers_retry_bilingual(self):
        self.assertEqual(APP_SRC.count('"update_unmount_busy":'), 2)
        self.assertIn("update_unmount_busy", APP_SRC)
        self.assertIn("self._install_downloaded_update(package_path)",
                      APP_SRC)
        # The generic failure is no longer the busy-mount message.
        self.assertIn("nyitott fájl", APP_SRC)
        self.assertIn("open file or program", APP_SRC)


class TestAboutShort(unittest.TestCase):
    def test_no_stale_rclone_line(self):
        self.assertNotIn("bundled with ZsSync 0.5.2", APP_SRC)
        self.assertNotIn("bundled with ZsSync 0.5.2", CORE_SRC)
        self.assertIn("rclone\\s+(v[0-9]", APP_SRC)

    def test_about_texts_short_bilingual(self):
        for lang in ("hu", "en"):
            self.assertIn("Zsolt Tari",
                          core.STRINGS[lang]["about_license"])
            self.assertLess(
                len(core.STRINGS[lang]["about_license"]), 60)
            self.assertIn("NAS",
                          core.STRINGS[lang]["about_description"])
            self.assertIn("Nautilus",
                          core.STRINGS[lang]["about_description"])
            self.assertIn("Dolphin",
                          core.STRINGS[lang]["about_description"])
        self.assertEqual(APP_SRC.count('"about_author":'), 2)


@unittest.skipUnless(HAVE_QT, "PyQt6 not available")
class TestFontSurvivesRestart(unittest.TestCase):
    """Item 73: unreadable system scale reuses the last known one."""

    def test_cache_used_only_when_read_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = {"XDG_DATA_HOME": tmp}
            with mock.patch.dict(os.environ, env):
                os.environ.pop("ZSSYNC_FONT_SCALE", None)
                with mock.patch.object(
                        app_mod, "_gsettings_get",
                        side_effect=lambda s, k:
                        "1.2" if k == "text-scaling-factor"
                        else "Ubuntu 10"):
                    self.assertAlmostEqual(
                        app_mod.system_text_scale(), 1.2)
                # Restart with an unreadable desktop: last known
                # scale wins over shrinking to 1.0.
                with mock.patch.object(app_mod, "_gsettings_get",
                                       return_value=None):
                    self.assertAlmostEqual(
                        app_mod.system_text_scale(), 1.2)
                    family, size = app_mod.system_font()
                    self.assertEqual(size, 10.0)
                # An explicit system reset to 1.0 still wins.
                with mock.patch.object(
                        app_mod, "_gsettings_get",
                        side_effect=lambda s, k:
                        "1.0" if k == "text-scaling-factor"
                        else "Ubuntu 10"):
                    self.assertAlmostEqual(
                        app_mod.system_text_scale(), 1.0)

    def test_kde_font_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "kdeglobals").write_text(
                "[General]\nfont=Noto Sans,11,-1,5,50,0,0,0,0,0\n",
                encoding="utf-8")
            with mock.patch.dict(os.environ,
                                 {"XDG_CONFIG_HOME": tmp}):
                self.assertEqual(app_mod._kde_system_font(),
                                 ("Noto Sans", 11.0))

    def test_periodic_font_recheck_wired(self):
        self.assertIn("_applied_font_key", APP_SRC)
        self.assertIn("font: system font changed, re-applying",
                      APP_SRC)


class TestPositioning(unittest.TestCase):
    def test_major_distributions_everywhere(self):
        for name in ("README.md", "README.hu.md"):
            text = (ROOT / name).read_text(encoding="utf-8")
            self.assertTrue(
                "major Linux distributions" in text
                or "nagy Linux disztribúció" in text, name)
            self.assertIn("Kubuntu", text)
            self.assertIn("Nautilus", text)
            self.assertIn("Dolphin", text)
            self.assertIn("zssync_1.4.0_amd64.deb", text)
        self.assertIn("major Linux distributions", APP_SRC)
        self.assertIn("nagy Linux disztribúciókon", APP_SRC)
        self.assertIn("major Linux", BUILD_SRC)
        self.assertIn("nagy Linux disztribúciókra", BUILD_SRC)
        install = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn("major Linux distributions", install)
        self.assertIn("nagy Linux disztribúciókon", install)

    def test_version(self):
        self.assertEqual(core.__version__, "1.4.0")


if __name__ == "__main__":
    unittest.main()
