#!/usr/bin/env python3
"""0.5.6 regressions: items 29-33 (live 0.5.5).

Item 29: personal OneDrive accounts list internal bookkeeping
drives first; answering config_driveid with the first example made
Microsoft reject the root probe (HTTP 400 ObjectHandle is Invalid)
after a successful browser sign-in. Item 30: tray gear under
Cinnamon, clipped thumbnail warning. Emblems appeared on only a few
files because the depth-first walk spent its budget in subfolders.
Live OneDrive sign-in / Cinnamon tray / Nemo emblems remain
target-machine checks.
"""
import json
import logging
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import zssync_core as core  # noqa: E402
import zssync_accounts as acc  # noqa: E402
import zssync_sync as sync  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent

PERSONAL_DRIVES = [
    {"Value": "b!meta", "Help": "ODCMetadataArchive (personal)"},
    {"Value": "b!bundles", "Help": "Bundles_ab12cd34 (personal)"},
    {"Value": "b!guid",
     "Help": "AEEE102E-CFF8-4E2A-89C6-03841FF83500 (personal)"},
    {"Value": "real-id", "Help": "OneDrive (personal)"},
]
BUSINESS_DRIVES = [
    {"Value": "b!meta", "Help": "ODCMetadataArchive (business)"},
    {"Value": "biz-id", "Help": "Documents (documentLibrary)"},
]


def drive_option(examples):
    return {"Name": "config_driveid", "Type": "string",
            "Exclusive": True, "Examples": examples}


class TestOneDriveDriveChoice(unittest.TestCase):
    def test_personal_picks_real_onedrive_not_internal(self):
        self.assertEqual(
            core.config_answer(drive_option(PERSONAL_DRIVES)), "real-id")

    def test_business_picks_document_library(self):
        self.assertEqual(
            core.config_answer(drive_option(BUSINESS_DRIVES)), "biz-id")

    def test_excluded_drive_is_never_reoffered(self):
        self.assertEqual(
            core.config_answer(drive_option(PERSONAL_DRIVES),
                               exclude=frozenset({"real-id"})),
            "b!bundles")  # next best, still not metadata/GUID first
        with self.assertRaises(core.ZsSyncError):
            core.config_answer(
                drive_option(PERSONAL_DRIVES),
                exclude=frozenset(e["Value"] for e in PERSONAL_DRIVES))

    def test_post_signin_questions_audit(self):
        # Region, confirmation and unknown optional questions.
        self.assertEqual(core.config_answer(
            {"Name": "config_region", "Exclusive": True,
             "Examples": [{"Value": "us"}, {"Value": "global"}]}),
            "global")
        self.assertEqual(core.config_answer(
            {"Name": "config_ok", "Exclusive": True,
             "Examples": [{"Value": "true"}, {"Value": "false"}]}),
            "true")
        self.assertEqual(core.config_answer(
            {"Name": "config_type", "Exclusive": True,
             "Examples": [{"Value": "sharepoint"},
                          {"Value": "onedrive"}]}), "onedrive")
        self.assertEqual(core.config_answer(
            {"Name": "config_team_drive", "DefaultStr": "false"}),
            "false")


class RetryRunner:
    """State machine: first drive answer is rejected by Microsoft
    (ObjectHandle), flow loops back to config_type, second drive
    answer succeeds. Records answers."""

    def __init__(self):
        self.answers = []
        self.step = 0
        self.script = [
            ("choose_type", "config_type",
             [{"Value": "onedrive"}, {"Value": "sharepoint"}], ""),
            ("choose_drive", "config_driveid", PERSONAL_DRIVES, ""),
            ("choose_type", "config_type",
             [{"Value": "onedrive"}, {"Value": "sharepoint"}],
             'Failed to query root for drive "b!meta": HTTP error 400 '
             'invalidRequest ObjectHandle is Invalid'),
            ("choose_drive", "config_driveid", PERSONAL_DRIVES, ""),
            ("", "", [], ""),
        ]

    def __call__(self, cmd, input_text=None, timeout=None, env=None):
        if cmd[1:3] == ["config", "update"]:
            self.answers.append(cmd[cmd.index("--result") + 1])
        state, name, examples, error = self.script[
            min(self.step, len(self.script) - 1)]
        self.step += 1
        opt = {"Name": name, "Type": "string", "Exclusive": True,
               "Examples": examples, "DefaultStr": "", "Required": True,
               "Help": ""}
        return core.Result(0, json.dumps(
            {"State": state, "Option": opt, "Error": error}), "")


class TestOneDriveRetryAndLog(unittest.TestCase):
    def test_rejected_drive_retried_with_next_and_reason_logged(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = core.Paths(
                home=root, config_dir=root / ".config" / "zssync",
                data_dir=root / ".local" / "share" / "zssync",
                cache_dir=root / ".cache" / "zssync",
                mount_point=root / "OneDrive",
                bookmarks_file=root / ".config" / "gtk-3.0" / "bookmarks",
                autostart_file=root / ".config" / "autostart"
                / "zssync.desktop")
            paths.ensure_private_dirs()
            records = []

            class Capture(logging.Handler):
                def emit(self, record):
                    records.append(record.getMessage())

            logger = logging.getLogger("zssync-test-056")
            logger.handlers = [Capture()]
            logger.setLevel(logging.DEBUG)
            logger.propagate = False
            runner = RetryRunner()
            # Force the first answer to be the internal drive by
            # excluding the real one is not possible here; instead
            # the script rejects whatever was answered first, and
            # the retry must offer a different drive.
            core.run_rclone_config_create(
                "/usr/bin/rclone", paths, "zssync-onedrive-1",
                "onedrive", runner=runner, timeout=60, logger=logger)
            drive_answers = [a for a in runner.answers
                             if a not in ("onedrive", "sharepoint")]
            self.assertEqual(len(drive_answers), 2)
            self.assertEqual(drive_answers[0], "real-id")
            self.assertNotEqual(drive_answers[0], drive_answers[1])
            joined = "\n".join(records)
            self.assertIn("ObjectHandle is Invalid", joined)
            self.assertIn("drive choice", joined)


class TestEmblemCoverage(unittest.TestCase):
    def test_breadth_first_root_entries_all_get_emblems(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = core.Paths(
                home=root, config_dir=root / ".config" / "zssync",
                data_dir=root / ".local" / "share" / "zssync",
                cache_dir=root / ".cache" / "zssync",
                mount_point=root / "Mount",
                bookmarks_file=root / ".config" / "gtk-3.0" / "bookmarks",
                autostart_file=root / ".config" / "autostart"
                / "zssync.desktop")
            paths.ensure_private_dirs()
            mount = root / "Mount"
            # First subfolder alone could eat a small budget depth-first.
            big = mount / "aaa-big"
            big.mkdir(parents=True)
            for i in range(30):
                (big / f"f{i:02d}.txt").write_text("x")
            for name in ("zzz-file.txt", "yyy-file.txt"):
                (mount / name).write_text("x")
            (mount / "zzz-dir").mkdir()
            account = acc.Account(
                id="drive-1", provider="drive", label="Teszt",
                remote="zssync-drive-1", mount_point=str(mount))
            seen = []

            def runner(cmd, input_text=None, timeout=None, env=None):
                if cmd[1:2] == ["info"]:
                    return core.Result(
                        0, "metadata::emblems: [emblem-zssync-cloud]", "")
                if "metadata::emblems" in cmd:
                    seen.append(cmd[cmd.index("metadata::emblems") - 1])
                return core.Result(0, "", "")

            updated = sync.apply_emblems(
                paths, account, runner=runner,
                which=lambda name: "/usr/bin/gio", max_entries=10)
            self.assertEqual(updated, 10)
            # All root entries covered before deep files.
            for name in ("aaa-big", "yyy-file.txt", "zzz-dir",
                         "zzz-file.txt"):
                self.assertIn(str(mount / name), seen)


class TestEmblemHonestFailure(unittest.TestCase):
    def _setup(self, root):
        paths = core.Paths(
            home=root, config_dir=root / ".config" / "zssync",
            data_dir=root / ".local" / "share" / "zssync",
            cache_dir=root / ".cache" / "zssync",
            mount_point=root / "Mount",
            bookmarks_file=root / ".config" / "gtk-3.0" / "bookmarks",
            autostart_file=root / ".config" / "autostart"
            / "zssync.desktop")
        paths.ensure_private_dirs()
        mount = root / "Mount"
        mount.mkdir(parents=True, exist_ok=True)
        (mount / "a.txt").write_text("x")
        account = acc.Account(
            id="drive-1", provider="drive", label="Teszt",
            remote="zssync-drive-1", mount_point=str(mount))
        return paths, account

    def test_all_gio_sets_failing_raises_not_silent_zero(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths, account = self._setup(Path(tmp))

            def runner(cmd, input_text=None, timeout=None, env=None):
                return core.Result(1, "", "not supported")

            with self.assertRaises(core.ZsSyncError):
                sync.apply_emblems(paths, account, runner=runner,
                                   which=lambda n: "/usr/bin/gio")

    def test_readback_empty_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            paths, account = self._setup(Path(tmp))

            def runner(cmd, input_text=None, timeout=None, env=None):
                if cmd[1:2] == ["info"]:
                    return core.Result(0, "attributes:\n", "")
                return core.Result(0, "", "")

            with self.assertRaises(core.ZsSyncError):
                sync.apply_emblems(paths, account, runner=runner,
                                   which=lambda n: "/usr/bin/gio")

    def test_hicolor_index_created_not_overwritten(self):
        # 0.5.7 item 39: no shadow index when a system index exists;
        # a user's own index is never overwritten.
        with tempfile.TemporaryDirectory() as tmp:
            hicolor = Path(tmp) / "icons" / "hicolor"
            hicolor.mkdir(parents=True)
            sync._ensure_hicolor_index(hicolor)
            if Path("/usr/share/icons/hicolor/index.theme").is_file():
                self.assertFalse((hicolor / "index.theme").exists())
            (hicolor / "index.theme").write_text("mine")
            sync._ensure_hicolor_index(hicolor)
            self.assertEqual((hicolor / "index.theme").read_text(),
                             "mine")


class TestTrayAndWarningSource(unittest.TestCase):
    def test_tray_theme_icon_and_desktop_name(self):
        src = (ROOT / "zssync_app.py").read_text(encoding="utf-8")
        self.assertIn('QIcon.fromTheme("zssync")', src)
        self.assertIn('app.setDesktopFileName("zssync")', src)

    def test_bottom_warning_in_scroll_area(self):
        src = (ROOT / "zssync_app.py").read_text(encoding="utf-8")
        self.assertIn("_bottom_scroll", src)
        self.assertIn("bottom_layout.addWidget(self.warn_label)", src)


class TestLockFilesAndActivity(unittest.TestCase):
    def test_lock_patterns_mandatory_and_mount_excluded(self):
        for pat in (".~lock.*#", "**/.~lock.*#", "~$*"):
            self.assertIn(pat, core.MANDATORY_EXCLUDES)
            self.assertIn(pat, core.DEFAULT_EXCLUDES)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = core.Paths(
                home=root, config_dir=root / ".config" / "zssync",
                data_dir=root / ".local" / "share" / "zssync",
                cache_dir=root / ".cache" / "zssync",
                mount_point=root / "Mount",
                bookmarks_file=root / ".config" / "gtk-3.0" / "bookmarks",
                autostart_file=root / ".config" / "autostart"
                / "zssync.desktop")
            cmd = core.build_mount_command(
                "rclone", paths, core.Settings())
            joined = " ".join(cmd)
            self.assertIn("--exclude .~lock.*#", joined)
            self.assertIn("--exclude **/~$*", joined)
            account = acc.Account(
                id="drive-1", provider="drive", label="Teszt",
                remote="zssync-drive-1",
                mount_point=str(root / "Mount"))
            cmd2 = acc.build_account_mount_command(
                "rclone", paths, core.Settings(), account)
            self.assertIn("--exclude .~lock.*#", " ".join(cmd2))

    def test_is_temp_lock_name(self):
        self.assertTrue(core.is_temp_lock_name(".~lock.doc.xlsx#"))
        self.assertTrue(core.is_temp_lock_name("sub/~$doc.docx"))
        self.assertFalse(core.is_temp_lock_name("doc.xlsx"))
        self.assertFalse(core.is_temp_lock_name("lock.txt"))

    def test_real_rclone_exclude_hides_lock_files(self):
        rclone = ROOT / "vendor" / "rclone" / "rclone"
        if not rclone.is_file():
            self.skipTest("bundled rclone missing")
        import subprocess
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "doc.xlsx").write_text("x")
            (root / ".~lock.doc.xlsx#").write_text("x")
            (root / "~$doc.docx").write_text("x")
            cmd = [str(rclone), "lsf", str(root)]
            for pat in core.TEMP_LOCK_EXCLUDES:
                cmd += ["--exclude", pat]
            res = subprocess.run(cmd, capture_output=True, text=True,
                                 timeout=30)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("doc.xlsx", res.stdout)
            self.assertNotIn("lock", res.stdout)
            self.assertNotIn("~$", res.stdout)

    def test_lock_cleanup_deletes_only_lock_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = core.Paths(
                home=root, config_dir=root / ".config" / "zssync",
                data_dir=root / ".local" / "share" / "zssync",
                cache_dir=root / ".cache" / "zssync",
                mount_point=root / "Mount",
                bookmarks_file=root / ".config" / "gtk-3.0" / "bookmarks",
                autostart_file=root / ".config" / "autostart"
                / "zssync.desktop")
            paths.ensure_private_dirs()
            calls = []

            def runner(cmd, input_text=None, timeout=None, env=None):
                calls.append(cmd)
                if cmd[1:2] == ["lsf"]:
                    return core.Result(
                        0, ".~lock.a.xlsx#\nsub/~$b.docx\nreal.txt\n",
                        "")
                return core.Result(0, "", "")

            mgr = acc.AccountManager(
                paths, core.Settings(), runner=runner,
                which=lambda n: "/usr/bin/rclone",
                mounts_text=lambda: "")
            account = acc.Account(
                id="drive-1", provider="drive", label="Teszt",
                remote="zssync-drive-1",
                mount_point=str(root / "Mount"))
            found = mgr.find_temp_lock_files(account)
            self.assertEqual(found, [".~lock.a.xlsx#", "sub/~$b.docx"])
            deleted = mgr.delete_temp_lock_files(
                account, found + ["real.txt", "../.~lock.x#"])
            self.assertEqual(deleted, 2)
            delete_calls = [c for c in calls if "deletefile" in c]
            self.assertEqual(len(delete_calls), 2)

    def test_activity_labels_human_both_languages(self):
        hu = core.activity_label(
            "hu", {"kind": "mounted", "detail": "Google Drive"})
        self.assertEqual(hu, "csatolva: Google Drive")
        en = core.activity_label(
            "en", {"kind": "share_link", "detail": "a.txt"})
        self.assertEqual(en, "share link created: a.txt")
        self.assertNotIn("share_link", en)


class TestCacheBreakdown(unittest.TestCase):
    def _paths(self, root):
        paths = core.Paths(
            home=root, config_dir=root / ".config" / "zssync",
            data_dir=root / ".local" / "share" / "zssync",
            cache_dir=root / ".cache" / "zssync",
            mount_point=root / "Mount",
            bookmarks_file=root / ".config" / "gtk-3.0" / "bookmarks",
            autostart_file=root / ".config" / "autostart"
            / "zssync.desktop")
        paths.ensure_private_dirs()
        return paths

    def test_breakdown_largest_and_clear_keeps_pinned(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = self._paths(root)
            big = (paths.cache_dir / "drive-1" / "vfs"
                   / "zssync-drive-1" / "video.mp4")
            big.parent.mkdir(parents=True)
            big.write_bytes(b"x" * 5000)
            small = big.parent / "a.txt"
            small.write_bytes(b"x" * 10)
            pinned = paths.pinned_dir / "drive-1" / "keep.txt"
            pinned.parent.mkdir(parents=True, exist_ok=True)
            pinned.write_bytes(b"y" * 100)
            info = core.cache_breakdown(paths, ["drive-1"])
            self.assertEqual(info["total"], 5010)
            self.assertEqual(info["pinned"], 100)
            self.assertEqual(info["largest"][0][0], 5000)
            self.assertIn("video.mp4", info["largest"][0][1])
            freed = core.clear_account_cache(paths, "drive-1")
            self.assertEqual(freed, 5010)
            self.assertFalse(big.exists())
            self.assertTrue(pinned.exists())

    def test_clear_refused_while_mounted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            paths = self._paths(root)
            mgr = acc.AccountManager(
                paths, core.Settings(),
                runner=lambda *a, **k: core.Result(0, "", ""),
                which=lambda n: "/usr/bin/rclone",
                mounts_text=lambda: "")
            account = acc.Account(
                id="drive-1", provider="drive", label="Teszt",
                remote="zssync-drive-1",
                mount_point=str(root / "Mount"))
            mgr.is_mounted_account = lambda a: True
            with self.assertRaises(core.ZsSyncError):
                mgr.clear_cache(account)


if __name__ == "__main__":
    unittest.main()
