#!/usr/bin/env python3
"""1.2.0: own NAS (WebDAV/SMB/SFTP) + searchable sectioned help."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
APP_SRC = (PROJECT / "zssync_app.py").read_text(encoding="utf-8")
import zssync_core as core  # noqa: E402
import zssync_accounts as acc  # noqa: E402
import zssync_sync as sync  # noqa: E402

try:
    from PyQt6.QtWidgets import QApplication  # noqa: F401
    HAS_PYQT = True
except Exception:
    HAS_PYQT = False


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
    """rclone config/about/lsd/obscure/delete simulation."""

    def __init__(self, paths):
        self.paths = paths
        self.calls = []
        self.about_fails = False
        self.lsd_fails = False

    def __call__(self, cmd, input_text=None, timeout=None, env=None):
        self.calls.append((list(cmd), input_text, env))
        if cmd[1:2] == ["obscure"]:
            return core.Result(0, "obscuredvalue\n", "")
        if cmd[1:3] == ["config", "create"]:
            remote, backend = cmd[3], cmd[4]
            self.paths.rclone_config.parent.mkdir(
                parents=True, exist_ok=True)
            with open(self.paths.rclone_config, "a",
                      encoding="utf-8") as fh:
                fh.write(f"[{remote}]\ntype = {backend}\n")
            return core.Result(0, json.dumps(
                {"State": "", "Option": None, "Error": ""}), "")
        if cmd[1:3] == ["config", "delete"]:
            remote = cmd[3]
            text = self.paths.rclone_config.read_text(encoding="utf-8")
            kept, skip = [], False
            for line in text.splitlines():
                if line.startswith("["):
                    skip = line.strip() == f"[{remote}]"
                if not skip:
                    kept.append(line)
            self.paths.rclone_config.write_text(
                "\n".join(kept) + "\n", encoding="utf-8")
            return core.Result(0, "", "")
        if cmd[1:2] == ["about"]:
            if self.about_fails:
                return core.Result(1, "", "about not supported")
            return core.Result(0, json.dumps(
                {"total": 2000, "used": 500, "free": 1500}), "")
        if cmd[1:2] == ["lsd"]:
            if self.lsd_fails:
                return core.Result(1, "", "login failed")
            return core.Result(0, "          -1 2026-01-01 00:00:00"
                               "        -1 Megosztott\n", "")
        return core.Result(0, "", "")


class NasPlanTests(unittest.TestCase):
    def test_normalize_addresses(self):
        self.assertEqual(
            acc.normalize_nas_address("webdav", "nas.local:5006/dav"),
            ("https://nas.local:5006/dav", 5006))
        self.assertEqual(
            acc.normalize_nas_address("smb", "smb://nas.local"),
            ("nas.local", None))
        self.assertEqual(
            acc.normalize_nas_address("sftp", "nas.local:2222"),
            ("nas.local", 2222))
        for protocol, address in (
                ("webdav", "https://user:pw@nas.local/dav"),
                ("webdav", "ftp://nas.local"),
                ("smb", "nas.local/share"),
                ("sftp", "user@nas.local"),
                ("sftp", "nas.local:99999"),
                ("nope", "nas.local")):
            with self.assertRaises(ValueError):
                acc.normalize_nas_address(protocol, address)

    def test_connect_plan_protocols_no_secret_in_params(self):
        webdav = acc.connect_plan(
            "nas", "r1", user="zsolt", password="titok123",
            nas_protocol="webdav", nas_address="nas.local:5006/dav",
            nas_path="Megosztott")
        self.assertEqual(webdav["params"], {})
        self.assertEqual(webdav["env"]["RCLONE_WEBDAV_URL"],
                         "https://nas.local:5006/dav")
        self.assertEqual(webdav["persist"]["vendor"], "other")
        self.assertEqual(webdav["obscure"], {"pass": "titok123"})
        smb = acc.connect_plan(
            "nas", "r2", user="zsolt", password="titok123",
            nas_protocol="smb", nas_address="nas.local")
        self.assertEqual(smb["env"]["RCLONE_SMB_HOST"], "nas.local")
        sftp = acc.connect_plan(
            "nas", "r3", user="zsolt", password="titok123",
            nas_protocol="sftp", nas_address="nas.local:2222")
        self.assertEqual(sftp["persist"]["port"], "2222")
        self.assertEqual(sftp["persist"]["pin_host_key"], "true")
        sftp_kh = acc.connect_plan(
            "nas", "r3", user="zsolt", password="titok123",
            nas_protocol="sftp", nas_address="nas.local",
            known_hosts_file="/home/x/.ssh/known_hosts")
        self.assertIn("known_hosts_file", sftp_kh["persist"])
        self.assertNotIn("pin_host_key", sftp_kh["persist"])
        for plan in (webdav, smb, sftp):
            self.assertNotIn("titok123", str(plan["params"]))
            self.assertNotIn("titok123", str(plan["env"]))
            self.assertNotIn("zsolt", str(plan["params"]))
        with self.assertRaises(ValueError):
            acc.connect_plan("nas", "r4", user="zsolt",
                             nas_protocol="smb", nas_address="nas.local")
        with self.assertRaises(ValueError):
            acc.connect_plan("nas", "r4", user="zsolt", password="x",
                             nas_protocol="smb", nas_address="nas.local",
                             nas_path="../escape")

    def test_sanitized_env_allows_nas_address_not_password(self):
        env = core.sanitized_rclone_env(
            {"RCLONE_SMB_HOST": "nas.local", "RCLONE_SMB_USER": "zsolt",
             "RCLONE_SMB_PASS": "titok123",
             "RCLONE_WEBDAV_URL": "https://nas.local/dav"},
            base={})
        self.assertEqual(env.get("RCLONE_SMB_HOST"), "nas.local")
        self.assertEqual(env.get("RCLONE_SMB_USER"), "zsolt")
        self.assertNotIn("RCLONE_SMB_PASS", env)


class NasAccountTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = make_paths(self.root)
        self.paths.ensure_private_dirs()
        self.runner = FakeRunner(self.paths)
        self.mgr = acc.AccountManager(
            self.paths, core.Settings(language="hu"), runner=self.runner,
            popen=lambda cmd, **kw: None,
            which=lambda name: f"/usr/bin/{name}",
            mounts_text=lambda: "")

    def tearDown(self):
        self.tmp.cleanup()

    def connect_smb(self):
        return self.mgr.connect_account(
            "nas", "Saját NAS", user="zsolt", password="titok123",
            nas_protocol="smb", nas_address="nas.local",
            nas_path="Megosztott/ZsSync")

    def test_connect_test_and_mount_target(self):
        # Connection test saves nothing.
        self.mgr.test_nas_connection(
            nas_protocol="smb", nas_address="nas.local",
            nas_path="Megosztott", user="zsolt", password="titok123")
        self.assertEqual(self.mgr.store.load(), [])
        config = self.paths.rclone_config.read_text(encoding="utf-8")
        self.assertNotIn("zssync-nas-test", config)
        account = self.connect_smb()
        self.assertEqual(account.provider, "nas")
        self.assertEqual(account.nas_protocol, "smb")
        self.assertEqual(account.nas_address, "nas.local")
        self.assertEqual(account.nas_path, "Megosztott/ZsSync")
        # Stored roundtrip keeps the NAS fields.
        loaded = self.mgr.store.load()[0]
        self.assertEqual(loaded.nas_path, "Megosztott/ZsSync")
        # Mount, pin source and sync-folder side all use the root.
        cmd = acc.build_account_mount_command(
            "/usr/bin/rclone", self.paths, core.Settings(), account)
        self.assertEqual(cmd[2],
                         f"{account.remote}:Megosztott/ZsSync")
        self.assertEqual(acc.account_target(account, "a.txt"),
                         f"{account.remote}:Megosztott/ZsSync/a.txt")
        folder = sync.SyncFolder(
            id="f1", account_id=account.id,
            local_path=str(self.root / "local"),
            remote_path="Dokumentumok")
        path2, backup2 = sync._remote_side(account, folder, "stamp1")
        self.assertTrue(path2.endswith(
            ":Megosztott/ZsSync/Dokumentumok"))
        self.assertIn(":Megosztott/ZsSync/.zssync-backup/", backup2)
        # Secrets never in argv; password obscured in 0600 config.
        for call, _inp, _env in self.runner.calls:
            joined = " ".join(call)
            self.assertNotIn("titok123", joined)
            self.assertNotIn("zsolt", joined)
        config = self.paths.rclone_config.read_text(encoding="utf-8")
        self.assertIn("type = smb", config)
        self.assertIn("host = nas.local", config)
        self.assertIn("pass = obscuredvalue", config)
        self.assertNotIn("titok123", config)
        mode = oct(self.paths.rclone_config.stat().st_mode)[-3:]
        self.assertEqual(mode, "600")
        # About works, share/trash honestly unsupported.
        self.assertEqual(self.mgr.about(account)["total"], 2000)
        with self.assertRaises(core.ZsSyncError):
            self.mgr.revoke_share_link(account, "a.txt")

    def test_about_fallback_to_listing(self):
        self.runner.about_fails = True
        account = self.connect_smb()
        self.assertEqual(account.provider, "nas")

    def test_wrong_password_creates_nothing(self):
        self.runner.about_fails = True
        self.runner.lsd_fails = True
        with self.assertRaises(core.ZsSyncError):
            self.connect_smb()
        self.assertEqual(self.mgr.store.load(), [])
        config = self.paths.rclone_config.read_text(encoding="utf-8")
        self.assertNotIn("type = smb", config)

    def test_sftp_pin_turned_off_after_connect(self):
        account = self.mgr.connect_account(
            "nas", "SFTP NAS", user="zsolt", password="titok123",
            nas_protocol="sftp", nas_address="nas.local:2222")
        self.assertEqual(account.nas_protocol, "sftp")
        config = self.paths.rclone_config.read_text(encoding="utf-8")
        self.assertIn("type = sftp", config)
        self.assertIn("pin_host_key = false", config)

    def test_overlap_same_nas(self):
        a = acc.Account(id="a", provider="nas", label="A", remote="ra",
                        mount_point=str(self.root / "A"),
                        nas_protocol="smb", nas_address="nas.local",
                        nas_path="Megosztott")
        b = acc.Account(id="b", provider="nas", label="B", remote="rb",
                        mount_point=str(self.root / "B"),
                        nas_protocol="smb", nas_address="nas.local",
                        nas_path="")
        c = acc.Account(id="c", provider="nas", label="C", remote="rc",
                        mount_point=str(self.root / "C"),
                        nas_protocol="smb", nas_address="masik.local",
                        nas_path="")
        self.assertTrue(acc.accounts_remote_overlap(
            a, "Dokumentumok", b, "Megosztott", [a, b]))
        self.assertFalse(acc.accounts_remote_overlap(
            a, "Dokumentumok", c, "Megosztott", [a, c]))


class BoxThumbnailTests(unittest.TestCase):
    """Item 64: Box had no provider thumbnail at all."""

    def test_box_thumbnail_via_api(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = make_paths(root)
            mgr = acc.AccountManager(paths, core.Settings())
            account = acc.Account(
                id="box-1", provider="box", label="Box",
                remote="zssync-box-1", mount_point=str(root / "Mount"))
            mgr._access_token = lambda a: "SECRET-TOKEN"
            mgr._item_stat = lambda a, rel: {"ID": "12345",
                                             "IsDir": False}
            seen = {}
            png = b"\x89PNG\r\n\x1a\n" + b"x" * 100

            def fetch(url):
                seen["url"] = url
                return png
            mgr.http_bytes = fetch
            data = mgr.provider_thumbnail(account, "foto.jpg")
            self.assertEqual(data, png)
            self.assertIn("api.box.com/2.0/files/12345/thumbnail.png",
                          seen["url"])
            self.assertNotIn("SECRET-TOKEN", seen["url"])
            mgr.http_bytes = lambda url: b"<html>placeholder</html>"
            self.assertIsNone(mgr.provider_thumbnail(account, "f.jpg"))

    def test_prefetch_helpers_static(self):
        for needle in ("missing_custom_icon_rows",
                       "scan_mount_image_rows",
                       '"drive", "onedrive", "box"'):
            self.assertIn(needle, APP_SRC)


class HelpStaticTests(unittest.TestCase):
    def test_help_sections_bilingual(self):
        for needle in ("HELP_SECTIONS", "class HelpDialog",
                       "_filter_sections", '"help_search"',
                       '"help_sec_nas_title"', '"help_sec_trouble_body"',
                       "ScrollBarAlwaysOff"):
            self.assertIn(needle, APP_SRC)
        # No invented features in help.
        self.assertNotIn("Dropbox", APP_SRC)

    def test_nas_wizard_static(self):
        for needle in ('"nas"', "self.nas_group", "self.nas_protocol",
                       "btn_test_connection", "_test_nas_connection",
                       "test_nas_connection", '"err_nas_fields"',
                       "nas_password"):
            self.assertIn(needle, APP_SRC)


@unittest.skipUnless(HAS_PYQT, "PyQt6 unavailable")
class HelpWidgetTests(unittest.TestCase):
    def test_help_search_filters(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import zssync_app as app
        qt = QApplication.instance() or QApplication([])
        self.assertIsNotNone(qt)

        from PyQt6.QtWidgets import QWidget

        class Window(QWidget):
            lang = "hu"

        window = Window()
        dialog = app.HelpDialog(window)
        total = len(dialog.section_cards)
        self.assertGreaterEqual(total, 14)
        dialog._filter_sections("NAS")
        visible = [c for c, _t, _b in dialog.section_cards
                   if not c.isHidden()]
        self.assertTrue(visible)
        self.assertLess(len(visible), total)
        dialog._filter_sections("ilyen-nincs-xyz")
        self.assertTrue(dialog.no_results.isVisibleTo(dialog)
                        or not dialog.no_results.isHidden())
        dialog.close()


if __name__ == "__main__":
    unittest.main()
