#!/usr/bin/env python3
"""Unit tests for zssync_sync + core 0.5.0 additions, fake runner."""
import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import zssync_core as core  # noqa: E402
import zssync_accounts as acc  # noqa: E402
import zssync_sync as sync  # noqa: E402
from test_accounts import make_paths  # noqa: E402


class FakeRunner:
    def __init__(self):
        self.calls = []
        self.bisync_rc = 0
        self.is_dir = False

    def __call__(self, cmd, input_text=None, timeout=None):
        self.calls.append((list(cmd), input_text))
        verb = cmd[1] if len(cmd) > 1 else ""
        if verb == "lsjson":
            return core.Result(0, json.dumps({"IsDir": self.is_dir}), "")
        if verb in ("copy", "copyto"):
            dest = Path(cmd[3])
            if verb == "copy":
                dest.mkdir(parents=True, exist_ok=True)
                (dest / "inside.txt").write_text("x", encoding="utf-8")
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text("pinned content", encoding="utf-8")
            return core.Result(0, "", "")
        if verb == "bisync":
            return core.Result(self.bisync_rc,
                               "\x1b[32mNOTICE: synced\x1b[0m\n", "")
        if verb == "link":
            return core.Result(0, "https://example.com/share/xyz\n", "")
        return core.Result(0, "", "")


class SyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = make_paths(self.root)
        self.paths.ensure_private_dirs()
        self.settings = core.Settings(language="hu")
        self.runner = FakeRunner()
        self.mounts = [""]
        self.mgr = acc.AccountManager(
            self.paths, self.settings, runner=self.runner,
            which=lambda name: f"/usr/bin/{name}",
            mounts_text=lambda: self.mounts[0])
        self.account = acc.Account(
            id="google-drive", provider="drive", label="Google Drive",
            remote="zssync-drive-google-drive",
            mount_point=str(self.root / "Google Drive"), created=1.0)
        self.mgr.store.add(self.account)
        Path(self.account.mount_point).mkdir(parents=True, exist_ok=True)
        self.paths.rclone_config.write_text(
            "[zssync-drive-google-drive]\ntype = drive\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def make_folder(self, name="Documents", remote="Documents"):
        local = self.root / name
        local.mkdir(parents=True, exist_ok=True)
        store = sync.SyncFolderStore(self.paths)
        return sync.add_sync_folder(self.paths, store, [self.account],
                                    local, self.account.id, remote)

    # core 0.5.0 additions --------------------------------------------------
    def test_core_version_and_defaults(self):
        self.assertEqual(core.__version__, "1.0.1")
        self.assertIn("node_modules/**", core.DEFAULT_EXCLUDES)
        s = core.Settings()
        self.assertTrue(s.notifications)
        self.assertFalse(s.wizard_done)
        self.assertEqual(s.excludes, core.DEFAULT_EXCLUDES)
        s.excludes.append("*.log")
        self.assertNotIn("*.log", core.DEFAULT_EXCLUDES)  # copy, not alias
        with self.assertRaises(ValueError):
            core.Settings(excludes=["bad\npattern"]).validate()
        with self.assertRaises(ValueError):
            core.Settings(notifications="yes").validate()

    def test_core_paths_and_remote_type(self):
        self.assertEqual(self.paths.accounts_file.name, "accounts.json")
        self.assertEqual(self.paths.pins_file.name, "pins.json")
        self.assertEqual(self.paths.sync_folders_file.name,
                         "sync_folders.json")
        self.assertEqual(self.paths.activity_file.name, "activity.jsonl")
        self.assertEqual(self.paths.shared_file.name, "shared.json")
        self.assertEqual(self.paths.pinned_dir,
                         self.paths.data_dir / "pinned")
        self.assertTrue(str(self.paths.nemo_actions_dir).endswith(
            ".local/share/nemo/actions"))
        self.assertTrue(str(self.paths.emblems_dir).endswith(
            "icons/hicolor/scalable/emblems"))
        cfg = self.paths.rclone_config
        self.assertEqual(core.remote_type(cfg, self.account.remote), "drive")
        self.assertIsNone(core.remote_type(cfg, "missing"))
        self.assertTrue(core.remote_exists(cfg, self.account.remote, None))
        self.assertFalse(core.remote_exists(cfg, self.account.remote, "box"))

    def test_redact_passwords(self):
        out = core.redact("password = hunter2 pass: abc password2 = xyz "
                          '{"password":"jsonpw"}')
        for secret in ("hunter2", "abc", "xyz", "jsonpw"):
            self.assertNotIn(secret, out)

    def test_activity_log_redaction_and_rotation(self):
        core.log_activity(self.paths, "test", "password = hunter2 done",
                         "a1")
        entries = core.read_activity(self.paths)
        self.assertEqual(entries[0]["kind"], "test")
        self.assertNotIn("hunter2", entries[0]["detail"])
        self.assertEqual(entries[0]["account_id"], "a1")
        mode = stat.S_IMODE(os.stat(self.paths.activity_file).st_mode)
        self.assertEqual(mode, 0o600)
        # rotation: grow past 1 MB, then one more entry keeps last 500
        with open(self.paths.activity_file, "a", encoding="utf-8") as fh:
            for i in range(600):
                fh.write(json.dumps({"ts": i, "kind": "bulk",
                                     "detail": "x" * 2000,
                                     "account_id": None}) + "\n")
        core.log_activity(self.paths, "after", "rotation")
        lines = self.paths.activity_file.read_text(
            encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 500)
        self.assertEqual(core.read_activity(self.paths, 1)[0]["kind"],
                         "after")

    def test_translation_keys_match_and_new_keys_present(self):
        self.assertEqual(set(core.STRINGS["hu"]), set(core.STRINGS["en"]))
        for key in ("tab_accounts", "btn_pin", "err_first_sync_approval",
                    "err_crypt_confirm", "nemo_action_pin",
                    "notify_conflict_body", "window_title2",
                    "storage_used_free", "conflict_item"):
            self.assertIn(key, core.STRINGS["hu"])
            self.assertIn(key, core.STRINGS["en"])

    # pin / free --------------------------------------------------------------
    def test_pin_and_free_file(self):
        dest = sync.pin_path(self.mgr, self.account, "Documents/report.pdf")
        self.assertTrue(dest.exists())
        self.assertEqual(dest, self.paths.pinned_dir / self.account.id
                         / "Documents" / "report.pdf")
        store = sync.PinStore(self.paths)
        self.assertTrue(store.is_pinned(self.account.id,
                                        "Documents/report.pdf"))
        self.assertGreater(sync.pinned_size(self.paths, self.account), 0)
        verbs = [c[1] for c, _i in self.runner.calls]
        self.assertIn("copyto", verbs)
        sync.free_space(self.mgr, self.account, "Documents/report.pdf")
        self.assertFalse(dest.exists())
        self.assertFalse(store.is_pinned(self.account.id,
                                         "Documents/report.pdf"))

    def test_pin_folder_and_parent_pin_covers_child(self):
        self.runner.is_dir = True
        dest = sync.pin_path(self.mgr, self.account, "Photos")
        self.assertTrue((dest / "inside.txt").exists())
        verbs = [c[1] for c, _i in self.runner.calls]
        self.assertIn("copy", verbs)
        store = sync.PinStore(self.paths)
        self.assertTrue(store.is_pinned(self.account.id, "Photos/a.jpg"))

    def test_pin_traversal_refused(self):
        with self.assertRaises(ValueError):
            sync.pinned_local_path(self.paths, self.account, "../escape")
        with self.assertRaises(ValueError):
            sync.pin_path(self.mgr, self.account, "../../etc/passwd")

    def test_free_space_clears_cache_only_when_unmounted(self):
        sync.pin_path(self.mgr, self.account, "a.txt")
        cached = sync.cache_file_for(self.paths, self.account, "a.txt")
        cached.parent.mkdir(parents=True, exist_ok=True)
        cached.write_text("cache", encoding="utf-8")
        self.assertTrue(sync.is_cached(self.paths, self.account, "a.txt"))
        # mounted: cache untouched
        escaped = self.account.mount_point.replace(" ", chr(92) + "040")
        self.mounts[0] = f"r: {escaped} fuse.rclone rw 0 0\n"
        sync.free_space(self.mgr, self.account, "a.txt")
        self.assertTrue(cached.exists())
        # unmounted: cache entry removed
        self.mounts[0] = ""
        sync.free_space(self.mgr, self.account, "a.txt")
        self.assertFalse(cached.exists())

    # emblems + nemo actions --------------------------------------------------
    def test_emblem_state_order(self):
        self.assertEqual(sync.emblem_state(pinned=True, cached=True,
                                           syncing=True, error=True),
                         "error")
        self.assertEqual(sync.emblem_state(pinned=True, cached=False,
                                           syncing=True, error=False),
                         "sync")
        self.assertEqual(sync.emblem_state(pinned=True, cached=False,
                                           syncing=False, error=False), "ok")
        self.assertEqual(sync.emblem_state(pinned=False, cached=True,
                                           syncing=False, error=False), "ok")
        self.assertEqual(sync.emblem_state(pinned=False, cached=False,
                                           syncing=False, error=False),
                         "cloud")

    def test_apply_emblems(self):
        mount = Path(self.account.mount_point)
        (mount / "pinned.txt").write_text("x", encoding="utf-8")
        (mount / "cloud.txt").write_text("x", encoding="utf-8")
        (mount / "shared.txt").write_text("x", encoding="utf-8")
        pinned_copy = sync.pinned_local_path(self.paths, self.account,
                                             "pinned.txt")
        pinned_copy.parent.mkdir(parents=True, exist_ok=True)
        pinned_copy.write_text("x", encoding="utf-8")
        sync.PinStore(self.paths).add(self.account.id, "pinned.txt")
        updated = sync.apply_emblems(
            self.paths, self.account, runner=self.runner,
            which=lambda name: f"/usr/bin/{name}",
            shared=frozenset({"shared.txt"}))
        self.assertEqual(updated, 3)
        gio_calls = [c for c, _i in self.runner.calls if "gio" in c[0]]
        by_file = {Path(c[4]).name: c[6:] for c in gio_calls
                   if "metadata::emblems" in c and c[1:2] == ["set"]}
        self.assertEqual(by_file["pinned.txt"], ["emblem-zssync-ok"])
        self.assertEqual(by_file["cloud.txt"], ["emblem-zssync-cloud"])
        self.assertEqual(by_file["shared.txt"],
                         ["emblem-zssync-cloud", "emblem-zssync-shared"])

    def test_install_emblem_icons_and_nemo_actions(self):
        assets = self.root / "assets"
        assets.mkdir()
        (assets / "emblem-zssync-ok.svg").write_text("<svg/>",
                                                     encoding="utf-8")
        (assets / "emblem-zssync-cloud.svg").write_text("<svg/>",
                                                        encoding="utf-8")
        installed = sync.install_emblem_icons(self.paths, assets)
        self.assertEqual({p.name for p in installed},
                         {"emblem-zssync-ok.svg", "emblem-zssync-cloud.svg"})
        self.assertTrue((self.paths.emblems_dir / "emblem-zssync-ok.svg").exists())

        actions = sync.install_nemo_actions(self.paths, "/home/u/bin/zssync")
        self.assertEqual(len(actions), 5)  # +unshare (0.5.1)
        pin_text = (self.paths.nemo_actions_dir
                    / "zssync-pin.nemo_action").read_text(encoding="utf-8")
        self.assertIn("Name[hu]=", pin_text)
        self.assertIn("Comment[hu]=", pin_text)
        self.assertIn("Exec=/home/u/bin/zssync --action pin %F", pin_text)
        self.assertIn("Quote=double", pin_text)
        self.assertIn("Selection=any", pin_text)
        self.assertIn("Extensions=any", pin_text)
        self.assertIn("Icon-Name=zssync", pin_text)
        self.assertEqual(sync.remove_nemo_actions(self.paths), 5)
        self.assertEqual(sync.remove_nemo_actions(self.paths), 0)

    # sync folders --------------------------------------------------------------
    def test_validate_remote_path(self):
        self.assertEqual(sync.validate_remote_path("Docs/2026/"), "Docs/2026")
        for bad in ("", "/abs", "../up", "a/../b", ".", ".zssync-backup/x"):
            with self.assertRaises(ValueError):
                sync.validate_remote_path(bad)

    def test_add_sync_folder_validations(self):
        folder = self.make_folder()
        self.assertEqual(folder.remote_path, "Documents")
        self.assertIn("node_modules/**", folder.excludes)
        store = sync.SyncFolderStore(self.paths)
        # overlap: child of existing
        child = self.root / "Documents" / "sub"
        child.mkdir()
        with self.assertRaises(core.ZsSyncError) as ctx:
            sync.add_sync_folder(self.paths, store, [self.account], child,
                                 self.account.id, "Other")
        self.assertEqual(ctx.exception.key, "err_sync_folder_overlap")
        # inside mount
        inside = Path(self.account.mount_point) / "local"
        inside.mkdir()
        with self.assertRaises(core.ZsSyncError) as ctx:
            sync.add_sync_folder(self.paths, store, [self.account], inside,
                                 self.account.id, "Other2")
        self.assertEqual(ctx.exception.key, "err_sync_folder_inside_mount")
        # missing local folder
        with self.assertRaises(core.ZsSyncError):
            sync.add_sync_folder(self.paths, store, [self.account],
                                 self.root / "nope", self.account.id, "X")
        # store roundtrip + permissions
        loaded = store.get(folder.id)
        self.assertEqual(loaded.local_path, folder.local_path)
        mode = stat.S_IMODE(os.stat(self.paths.sync_folders_file).st_mode)
        self.assertEqual(mode, 0o600)

    def test_build_bisync_command(self):
        folder = self.make_folder()
        cmd = sync.build_bisync_command("/usr/bin/rclone", self.paths,
                                        core.Settings(bwlimit_mbps=2),
                                        folder, self.account)
        joined = " ".join(cmd)
        self.assertEqual(cmd[1], "bisync")
        self.assertEqual(cmd[2], folder.local_path)
        self.assertEqual(cmd[3], f"{self.account.remote}:Documents")
        for fragment in ("--resilient", "--recover",
                         "--conflict-resolve none", "--max-delete 50",
                         "--bwlimit 2M", "--exclude-from", "--workdir",
                         "--log-file"):
            self.assertIn(fragment, joined)
        self.assertIn(f".zssync-backup-{folder.id}", joined)
        self.assertIn(f"{self.account.remote}:.zssync-backup/{folder.id}",
                      joined)
        self.assertNotIn("--dry-run", cmd)
        cmd2 = sync.build_bisync_command("/usr/bin/rclone", self.paths,
                                         self.settings, folder, self.account,
                                         dry_run=True, resync=True)
        self.assertIn("--dry-run", cmd2)
        self.assertIn("--resync", cmd2)
        self.assertNotIn("--bwlimit", " ".join(cmd2))

    def test_preview_copies_workdir(self):
        folder = self.make_folder()
        folder.first_sync_done = True
        real_workdir = self.paths.bisync_workdir / folder.id
        real_workdir.mkdir(parents=True)
        (real_workdir / "listing.txt").write_text("keep", encoding="utf-8")
        preview = sync.preview_sync(self.mgr, folder, self.account)
        self.assertTrue(preview["ok"])
        self.assertTrue(any("NOTICE" in ln for ln in preview["lines"]))
        self.assertNotIn("\x1b", preview["raw_tail"])  # ANSI stripped
        bisync_cmd = [c for c, _i in self.runner.calls
                      if c[1:2] == ["bisync"]][-1]
        self.assertIn("--dry-run", bisync_cmd)
        self.assertNotIn("--resync", bisync_cmd)
        self.assertNotIn("--log-file", bisync_cmd)
        workdir_arg = bisync_cmd[bisync_cmd.index("--workdir") + 1]
        self.assertNotEqual(workdir_arg, str(real_workdir))  # temp copy
        self.assertTrue((real_workdir / "listing.txt").exists())

    def test_preview_first_sync_uses_resync(self):
        folder = self.make_folder()
        sync.preview_sync(self.mgr, folder, self.account)
        bisync_cmd = [c for c, _i in self.runner.calls
                      if c[1:2] == ["bisync"]][-1]
        self.assertIn("--resync", bisync_cmd)
        self.assertIn("--dry-run", bisync_cmd)

    def test_run_sync_approval_gate_and_state(self):
        folder = self.make_folder()
        with self.assertRaises(core.ZsSyncError) as ctx:
            sync.run_sync(self.mgr, folder, self.account)
        self.assertEqual(ctx.exception.key, "err_first_sync_approval")
        preview = sync.preview_sync(self.mgr, folder, self.account)
        self.assertTrue(preview["ok"], preview)
        result = sync.run_sync(self.mgr, folder, self.account, approved=True,
                               preview_token=preview["preview_token"])
        self.assertTrue(result["ok"])
        self.assertTrue(folder.first_sync_done)
        self.assertEqual(folder.last_result, "ok")
        stored = sync.SyncFolderStore(self.paths).get(folder.id)
        self.assertTrue(stored.first_sync_done)
        self.assertIsNotNone(stored.last_sync)
        # second run needs no approval and no --resync
        sync.run_sync(self.mgr, folder, self.account)
        bisync_cmds = [c for c, _i in self.runner.calls
                       if c[1:2] == ["bisync"]]
        self.assertIn("--resync", bisync_cmds[0])   # preview (dry-run)
        self.assertIn("--resync", bisync_cmds[1])   # approved first sync
        self.assertNotIn("--resync", bisync_cmds[2])
        kinds = [e["kind"] for e in core.read_activity(self.paths)]
        self.assertIn("sync", kinds)

    # conflicts + backups -------------------------------------------------------
    def test_find_and_resolve_conflict_keeps_loser(self):
        folder = self.make_folder()
        local = Path(folder.local_path)
        (local / "report.txt.zssync-conflict1").write_text("version A",
                                                    encoding="utf-8")
        (local / "report.txt.zssync-conflict2").write_text("version B longer",
                                                    encoding="utf-8")
        conflicts = sync.find_conflicts([folder])
        self.assertEqual(len(conflicts), 2)
        first = conflicts[0]
        self.assertEqual(first["relpath"], "report.txt.zssync-conflict1")
        # keep the conflict copy: it becomes the original
        resolved = sync.resolve_conflict(self.paths, first, "conflict")
        self.assertEqual(resolved.read_text(encoding="utf-8"), "version A")
        # now keep original against conflict2; loser goes to backup
        second = sync.find_conflicts([folder])[0]
        sync.resolve_conflict(self.paths, second, "original")
        self.assertEqual(resolved.read_text(encoding="utf-8"), "version A")
        losers = list((self.paths.backup_root / "conflicts").rglob("*"))
        loser_files = [p for p in losers if p.is_file()]
        self.assertEqual(len(loser_files), 1)
        self.assertEqual(loser_files[0].read_text(encoding="utf-8"),
                         "version B longer")

    def test_resolve_conflict_original_missing_is_error(self):
        folder = self.make_folder()
        local = Path(folder.local_path)
        (local / "x.txt.zssync-conflict1").write_text("only", encoding="utf-8")
        conflict = sync.find_conflicts([folder])[0]
        with self.assertRaises(core.ZsSyncError):
            sync.resolve_conflict(self.paths, conflict, "original")
        self.assertTrue((local / "x.txt.zssync-conflict1").exists())

    def test_backup_list_and_restore(self):
        folder = self.make_folder()
        backup_dir = sync.local_backup_dir(folder)
        (backup_dir / "sub").mkdir(parents=True)
        (backup_dir / "sub" / "old.txt").write_text("backup version",
                                                    encoding="utf-8")
        backups = sync.list_backups(self.paths, folder)
        self.assertEqual(backups[0]["relpath"], "sub/old.txt")
        self.assertGreater(backups[0]["size"], 0)
        dest = Path(folder.local_path) / "sub" / "old.txt"
        dest.parent.mkdir(parents=True)
        dest.write_text("current version", encoding="utf-8")
        restored = sync.restore_backup(self.paths, folder, "sub/old.txt")
        self.assertEqual(restored.read_text(encoding="utf-8"),
                         "backup version")
        # the overwritten current version was kept, not deleted
        kept = [p for p in (self.paths.backup_root / "restore").rglob("*")
                if p.is_file()]
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0].read_text(encoding="utf-8"),
                         "current version")
        with self.assertRaises(ValueError):
            sync.restore_backup(self.paths, folder, "../escape")

    # shared / notify / cli -----------------------------------------------------
    def test_shared_marking(self):
        sync.mark_shared(self.paths, self.account.id, "Docs/a.pdf")
        sync.mark_shared(self.paths, self.account.id, "Docs/a.pdf")
        self.assertEqual(sync.shared_paths(self.paths, self.account.id),
                         {"Docs/a.pdf"})
        mode = stat.S_IMODE(os.stat(self.paths.shared_file).st_mode)
        self.assertEqual(mode, 0o600)

    def test_notify(self):
        self.assertTrue(sync.notify(self.settings, "Title", "Body",
                                    runner=self.runner,
                                    which=lambda n: f"/usr/bin/{n}"))
        self.assertFalse(sync.notify(core.Settings(notifications=False),
                                     "T", "B", runner=self.runner,
                                     which=lambda n: f"/usr/bin/{n}"))
        self.assertFalse(sync.notify(self.settings, "T", "B",
                                     runner=self.runner,
                                     which=lambda n: None))

    def test_account_for_path(self):
        found = sync.account_for_path(
            [self.account],
            Path(self.account.mount_point) / "Docs" / "a.pdf")
        self.assertEqual(found[0].id, self.account.id)
        self.assertEqual(found[1], "Docs/a.pdf")
        self.assertIsNone(sync.account_for_path([self.account],
                                                self.root / "elsewhere"))

    def test_cli_action_pin_share_unknown(self):
        mount = Path(self.account.mount_point)
        messages = sync.cli_action(
            "pin", [str(mount / "Docs" / "a.pdf")], self.paths,
            self.settings, runner=self.runner,
            which=lambda n: f"/usr/bin/{n}")
        self.assertEqual(len(messages), 1)
        self.assertIn("a.pdf", messages[0])
        messages = sync.cli_action(
            "share", [str(mount / "Docs" / "a.pdf")], self.paths,
            self.settings, runner=self.runner,
            which=lambda n: f"/usr/bin/{n}")
        # Public-link warning precedes the URL (0.5.1).
        self.assertEqual(messages[-1], "https://example.com/share/xyz")
        self.assertTrue(any("nyilvános" in m or "public" in m
                            for m in messages))
        self.assertIn("Docs/a.pdf",
                      sync.shared_paths(self.paths, self.account.id))
        messages = sync.cli_action(
            "pin", [str(self.root / "random.txt")], self.paths,
            self.settings, runner=self.runner,
            which=lambda n: f"/usr/bin/{n}")
        self.assertIn("random.txt", messages[0])
        with self.assertRaises(core.ZsSyncError):
            sync.cli_action("bogus", [], self.paths, self.settings,
                            runner=self.runner,
                            which=lambda n: f"/usr/bin/{n}")

    def test_cli_action_sync_folder_gate(self):
        folder = self.make_folder()
        target = Path(folder.local_path) / "file.txt"
        target.write_text("x", encoding="utf-8")
        with self.assertRaises(core.ZsSyncError) as ctx:
            sync.cli_action("sync", [str(target)], self.paths, self.settings,
                            runner=self.runner,
                            which=lambda n: f"/usr/bin/{n}")
        self.assertEqual(ctx.exception.key, "err_first_sync_approval")
        folder.first_sync_done = True
        sync.SyncFolderStore(self.paths).save([folder])
        messages = sync.cli_action(
            "sync", [str(target)], self.paths, self.settings,
            runner=self.runner, which=lambda n: f"/usr/bin/{n}")
        self.assertEqual(len(messages), 1)


if __name__ == "__main__":
    unittest.main()
