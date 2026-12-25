#!/usr/bin/env python3
"""Unit tests for zssync_pinned_refresh (0.6.0), fake rclone runner.

Real PinStore/manifests in a tmp HOME; the cloud is a dict the fake
runner serves via lsjson --stat / --recursive and copy/copyto.
"""
import hashlib
import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import zssync_core as core  # noqa: E402
import zssync_accounts as acc  # noqa: E402
import zssync_sync as sync  # noqa: E402
import zssync_pinned_refresh as refresh  # noqa: E402
from test_accounts import make_paths  # noqa: E402

BASE_TS = 1_700_000_000.0


def iso(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(
        ).replace("+00:00", "Z")


def as_bytes(content) -> bytes:
    return content if isinstance(content, bytes) \
        else str(content).encode("utf-8")


class FakeCloudRunner:
    """cloud: {rel: {"content", "modtime", "hash"} for files,
    {"is_dir": True, "files": {sub: {...}}} for folders}."""

    def __init__(self):
        self.cloud = {}
        self.stat_errors = {}     # rel -> (rc, stderr)
        self.copy_errors = {}     # rel -> (rc, stderr)
        self.calls = []

    def _entry(self, info, path):
        data = as_bytes(info["content"])
        entry = {"Path": path, "Name": path.rsplit("/", 1)[-1],
                 "Size": len(data), "IsDir": False,
                 "ModTime": iso(info.get("modtime", BASE_TS - 3600))}
        if info.get("hash"):
            entry["Hashes"] = {"sha-256": hashlib.sha256(data).hexdigest()}
        return entry

    def __call__(self, cmd, input_text=None, timeout=None):
        self.calls.append(list(cmd))
        verb = cmd[1] if len(cmd) > 1 else ""
        source = cmd[2] if len(cmd) > 2 else ""
        rel = source.split(":", 1)[1] if ":" in source else source
        if verb == "lsjson" and "--stat" in cmd:
            if rel in self.stat_errors:
                rc, err = self.stat_errors[rel]
                return core.Result(rc, "", err)
            info = self.cloud.get(rel)
            if info is None:
                return core.Result(
                    1, "", "Failed to lsjson: directory not found")
            if info.get("is_dir"):
                return core.Result(0, json.dumps(
                    {"Path": rel, "IsDir": True, "Size": -1,
                     "ModTime": iso(BASE_TS - 3600)}), "")
            return core.Result(0, json.dumps(self._entry(info, rel)), "")
        if verb == "lsjson" and "--recursive" in cmd:
            info = self.cloud.get(rel)
            if info is None:
                return core.Result(
                    1, "", "Failed to lsjson: directory not found")
            listing = [self._entry(sub_info, sub)
                       for sub, sub_info in
                       sorted((info.get("files") or {}).items())]
            return core.Result(0, json.dumps(listing), "")
        if verb in ("copy", "copyto"):
            if rel in self.copy_errors:
                rc, err = self.copy_errors[rel]
                return core.Result(rc, "", err)
            info = self.cloud.get(rel)
            if info is None:
                return core.Result(
                    1, "", "Failed to copy: object not found")
            dest = Path(cmd[3])
            if verb == "copy":
                dest.mkdir(parents=True, exist_ok=True)
                for sub, sub_info in (info.get("files") or {}).items():
                    target = dest / sub
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(as_bytes(sub_info["content"]))
            else:
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(as_bytes(info["content"]))
            return core.Result(0, "", "")
        return core.Result(0, "", "")

    def copy_calls(self):
        return [c for c in self.calls if c[1] in ("copy", "copyto")]


class ManagerStub:
    """The manager surface refresh_pinned needs, nothing more."""

    def __init__(self, paths, settings, runner):
        self.paths = paths
        self.settings = settings
        self.runner = runner

    def rclone_bin(self):
        return "rclone"


class PinnedRefreshTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = make_paths(self.root)
        self.paths.ensure_private_dirs()
        self.settings = core.Settings(language="hu", cache_max_gb=20.0)
        self.runner = FakeCloudRunner()
        self.mgr = ManagerStub(self.paths, self.settings, self.runner)
        self.account = acc.Account(
            id="google-drive", provider="drive", label="Google Drive",
            remote="zssync-drive-google-drive",
            mount_point=str(self.root / "Google Drive"), created=1.0)
        self.store = sync.PinStore(self.paths)

    def tearDown(self):
        self.tmp.cleanup()

    # helpers ------------------------------------------------------------
    def dest(self, rel):
        return self.paths.pinned_dir / self.account.id / rel

    def pin_local(self, rel, content, ts=BASE_TS):
        """Pinned copy + complete manifest stamped at ts.

        content: str/bytes for a file, {sub: content} for a folder.
        """
        dest = self.dest(rel)
        if isinstance(content, dict):
            dest.mkdir(parents=True, exist_ok=True)
            for sub, sub_content in content.items():
                target = dest / sub
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(as_bytes(sub_content))
        else:
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(as_bytes(content))
        manifest = sync._pinned_manifest(dest)
        self.store.add(self.account.id, rel, manifest=manifest,
                       complete=True)
        data = json.loads(self.paths.pins_file.read_text(encoding="utf-8"))
        data["manifests"][self.account.id][rel]["ts"] = ts
        self.paths.pins_file.write_text(json.dumps(data), encoding="utf-8")
        return dest

    def run_refresh(self):
        return refresh.refresh_pinned(
            self.mgr, self.account, self.settings, now=BASE_TS + 7200)

    def activity_kinds(self):
        return [e["kind"] for e in core.read_activity(self.paths)]

    # tests --------------------------------------------------------------
    def test_no_pins_no_calls(self):
        summary = self.run_refresh()
        self.assertEqual(summary, {"updated": [], "unchanged": [],
                                   "conflicts": [], "cloud_deleted": [],
                                   "errors": [], "skipped_limit": []})
        self.assertEqual(self.runner.calls, [])

    def test_updated_to_new_cloud_version(self):
        dest = self.pin_local("doc.txt", "old")
        self.runner.cloud["doc.txt"] = {
            "content": "newer and longer", "modtime": BASE_TS + 3600}
        summary = self.run_refresh()
        self.assertEqual(summary["updated"], ["doc.txt"])
        self.assertEqual(summary["errors"], [])
        self.assertEqual(dest.read_text(encoding="utf-8"),
                         "newer and longer")
        self.assertTrue(self.store.verify(self.account.id, "doc.txt"))
        self.assertIn("pin_refreshed", self.activity_kinds())
        # Downloaded to a temp place, never straight onto the copy.
        copies = self.runner.copy_calls()
        self.assertEqual(len(copies), 1)
        self.assertEqual(copies[0][1], "copyto")
        self.assertNotEqual(Path(copies[0][3]), dest)
        self.assertIn(".zssync-refresh-", copies[0][3])
        # No temp leftovers in the pinned store.
        leftovers = [p.name for p in
                     (self.paths.pinned_dir / self.account.id).iterdir()
                     if p.name.startswith(".zssync-refresh-")]
        self.assertEqual(leftovers, [])

    def test_unchanged_does_not_download(self):
        dest = self.pin_local("doc.txt", "same")
        self.runner.cloud["doc.txt"] = {
            "content": "same", "modtime": BASE_TS - 3600}
        summary = self.run_refresh()
        self.assertEqual(summary["unchanged"], ["doc.txt"])
        self.assertEqual(self.runner.copy_calls(), [])
        self.assertEqual(dest.read_text(encoding="utf-8"), "same")

    def test_hash_proof_beats_newer_modtime(self):
        self.pin_local("doc.txt", "same")
        self.runner.cloud["doc.txt"] = {
            "content": "same", "modtime": BASE_TS + 3600, "hash": True}
        summary = self.run_refresh()
        self.assertEqual(summary["unchanged"], ["doc.txt"])
        self.assertEqual(self.runner.copy_calls(), [])

    def test_hash_difference_same_size_updates(self):
        dest = self.pin_local("doc.txt", "aaaa")
        self.runner.cloud["doc.txt"] = {
            "content": "bbbb", "modtime": BASE_TS - 3600, "hash": True}
        summary = self.run_refresh()
        self.assertEqual(summary["updated"], ["doc.txt"])
        self.assertEqual(dest.read_text(encoding="utf-8"), "bbbb")

    def test_local_modification_is_never_overwritten(self):
        dest = self.pin_local("doc.txt", "old")
        dest.write_text("my local edit", encoding="utf-8")
        self.runner.cloud["doc.txt"] = {
            "content": "cloud newer version", "modtime": BASE_TS + 3600}
        summary = self.run_refresh()
        self.assertEqual(summary["conflicts"], ["doc.txt"])
        self.assertEqual(summary["updated"], [])
        self.assertEqual(dest.read_text(encoding="utf-8"), "my local edit")
        self.assertEqual(self.runner.copy_calls(), [])
        self.assertIn("pin_conflict", self.activity_kinds())

    def test_cloud_deleted_keeps_copy_and_pin(self):
        dest = self.pin_local("doc.txt", "keep me")
        summary = self.run_refresh()      # cloud has nothing
        self.assertEqual(summary["cloud_deleted"], ["doc.txt"])
        self.assertEqual(dest.read_text(encoding="utf-8"), "keep me")
        self.assertEqual(self.store.pins(self.account.id), ["doc.txt"])
        self.assertIn("pin_cloud_deleted", self.activity_kinds())

    def test_conflict_and_cloud_deleted_both_reported(self):
        dest = self.pin_local("doc.txt", "old")
        dest.write_text("edited locally", encoding="utf-8")
        summary = self.run_refresh()
        self.assertEqual(summary["conflicts"], ["doc.txt"])
        self.assertEqual(summary["cloud_deleted"], ["doc.txt"])
        self.assertEqual(dest.read_text(encoding="utf-8"), "edited locally")

    def test_network_error_does_not_stop_the_round(self):
        self.pin_local("a.txt", "old a")
        dest_b = self.pin_local("b.txt", "old b")
        self.runner.stat_errors["a.txt"] = (
            1, "dial tcp: lookup drive.example: no such host")
        self.runner.cloud["b.txt"] = {
            "content": "new b, longer", "modtime": BASE_TS + 3600}
        summary = self.run_refresh()
        # "no such host" is a network error, not a cloud deletion.
        self.assertEqual(summary["cloud_deleted"], [])
        self.assertEqual([e["path"] for e in summary["errors"]], ["a.txt"])
        self.assertIn("hu", summary["errors"][0]["message"])
        self.assertIn("en", summary["errors"][0]["message"])
        self.assertEqual(summary["updated"], ["b.txt"])
        self.assertEqual(dest_b.read_text(encoding="utf-8"), "new b, longer")

    def test_download_failure_keeps_old_copy(self):
        dest = self.pin_local("doc.txt", "old")
        self.runner.cloud["doc.txt"] = {
            "content": "newer and longer", "modtime": BASE_TS + 3600}
        self.runner.copy_errors["doc.txt"] = (
            1, "connection reset by peer")
        summary = self.run_refresh()
        self.assertEqual([e["path"] for e in summary["errors"]], ["doc.txt"])
        self.assertEqual(summary["updated"], [])
        self.assertEqual(dest.read_text(encoding="utf-8"), "old")
        self.assertTrue(self.store.verify(self.account.id, "doc.txt"))

    def test_limit_skips_and_dirty_cache_untouched(self):
        dest = self.pin_local("doc.txt", "old!")
        dirty = (self.paths.cache_dir / self.account.id / "vfs"
                 / self.account.remote / "doc.txt")
        dirty.parent.mkdir(parents=True, exist_ok=True)
        dirty.write_bytes(b"dirtycache")          # 10 bytes, un-uploaded
        self.settings.cache_max_gb = 50 / 1024 ** 3   # 50-byte limit
        self.runner.cloud["doc.txt"] = {
            "content": "x" * 100, "modtime": BASE_TS + 3600}
        summary = self.run_refresh()
        self.assertEqual(summary["skipped_limit"], ["doc.txt"])
        self.assertEqual(summary["updated"], [])
        self.assertEqual(self.runner.copy_calls(), [])
        self.assertEqual(dest.read_text(encoding="utf-8"), "old!")
        self.assertEqual(dirty.read_bytes(), b"dirtycache")

    def test_missing_local_copy_is_restored(self):
        dest = self.pin_local("doc.txt", "same")
        dest.unlink()
        self.runner.cloud["doc.txt"] = {
            "content": "same", "modtime": BASE_TS - 3600}
        summary = self.run_refresh()
        self.assertEqual(summary["updated"], ["doc.txt"])
        self.assertEqual(dest.read_text(encoding="utf-8"), "same")
        self.assertTrue(self.store.verify(self.account.id, "doc.txt"))

    def test_folder_pin_updates_file_by_file(self):
        dest = self.pin_local("Photos", {"a.txt": "old a",
                                         "b.txt": "gone soon"})
        self.runner.cloud["Photos"] = {"is_dir": True, "files": {
            "a.txt": {"content": "new a, longer",
                      "modtime": BASE_TS + 3600},
            "c.txt": {"content": "brand new",
                      "modtime": BASE_TS + 3600},
        }}
        summary = self.run_refresh()
        self.assertEqual(summary["updated"], ["Photos"])
        self.assertEqual((dest / "a.txt").read_text(encoding="utf-8"),
                         "new a, longer")
        self.assertEqual((dest / "c.txt").read_text(encoding="utf-8"),
                         "brand new")
        self.assertFalse((dest / "b.txt").exists())
        self.assertTrue(self.store.verify(self.account.id, "Photos"))
        self.assertEqual([c[1] for c in self.runner.copy_calls()], ["copy"])

    def test_folder_unchanged_and_folder_conflict(self):
        dest = self.pin_local("Photos", {"a.txt": "same"})
        self.runner.cloud["Photos"] = {"is_dir": True, "files": {
            "a.txt": {"content": "same", "modtime": BASE_TS - 3600}}}
        summary = self.run_refresh()
        self.assertEqual(summary["unchanged"], ["Photos"])
        self.assertEqual(self.runner.copy_calls(), [])
        # Local edit inside the folder: conflict, never overwritten,
        # even though the cloud also moved on.
        (dest / "a.txt").write_text("local edit", encoding="utf-8")
        self.runner.cloud["Photos"]["files"]["a.txt"] = {
            "content": "cloud edit, longer", "modtime": BASE_TS + 3600}
        summary = self.run_refresh()
        self.assertEqual(summary["conflicts"], ["Photos"])
        self.assertEqual((dest / "a.txt").read_text(encoding="utf-8"),
                         "local edit")
        self.assertEqual(self.runner.copy_calls(), [])

    def test_rclone_bin_as_plain_string(self):
        self.mgr.rclone_bin = "rclone"    # attribute, not a method
        self.pin_local("doc.txt", "same")
        self.runner.cloud["doc.txt"] = {
            "content": "same", "modtime": BASE_TS - 3600}
        summary = self.run_refresh()
        self.assertEqual(summary["unchanged"], ["doc.txt"])

    def test_messages_bilingual_and_activity_kinds(self):
        for key, entry in refresh.PINNED_REFRESH_MESSAGES.items():
            self.assertEqual(set(entry), {"hu", "en"}, key)
            self.assertTrue(entry["hu"].strip(), key)
            self.assertTrue(entry["en"].strip(), key)
        self.assertEqual(
            refresh.ACTIVITY_KINDS,
            ("pin_refreshed", "pin_conflict", "pin_cloud_deleted"))
        self.assertIn("doc.txt", refresh.pinned_refresh_message(
            "hu", "conflict", path="doc.txt"))
        self.assertIn("doc.txt", refresh.pinned_refresh_message(
            "en", "cloud_deleted", path="doc.txt"))


if __name__ == "__main__":
    unittest.main()
