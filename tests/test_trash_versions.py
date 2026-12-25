#!/usr/bin/env python3
"""0.6.0 trash + version restore backend (zssync_trash only).

Fake manager with fake _access_token / _api_request /
_api_request_bytes; no network, no real account. Covers Drive
trash list/restore + revision list/restore, OneDrive version
list/restoreVersion + restore-by-id, the honest OneDrive
recycle-bin-listing refusal, confirm/overwrite gates, same-name
conflicts, API errors, unsupported providers, and that the token
never lands in a URL, body or activity entry.
"""
import hashlib
import json
import sys
import tempfile
import unittest
import urllib.parse
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import zssync_core as core  # noqa: E402
import zssync_trash as trash  # noqa: E402

TOKEN = "SECRET-TOKEN-do-not-leak"


def account(provider):
    return SimpleNamespace(id=f"acc-{provider}", provider=provider,
                           label=provider, remote=f"remote-{provider}")


class FakeManager:
    """Routes: [(method, substring|predicate, response|callable)].

    A response is (status, dict|None) for JSON calls and
    (status, bytes) for the bytes hook. First match wins.
    """

    def __init__(self, paths, routes=(), bytes_routes=()):
        self.paths = paths
        self.settings = SimpleNamespace(language="hu")
        self.routes = list(routes)
        self.bytes_routes = list(bytes_routes)
        self.calls = []
        self.bytes_calls = []
        self.token_calls = 0
        self.token_value = TOKEN
        self.http = None

    def _access_token(self, acc):
        self.token_calls += 1
        return self.token_value

    @staticmethod
    def _match(pattern, method, url, body):
        if callable(pattern):
            return bool(pattern(method, url, body))
        return pattern in url

    def _dispatch(self, routes, method, url, body):
        for want_method, pattern, response in routes:
            if want_method == method and self._match(
                    pattern, method, url, body):
                if callable(response):
                    return response(method, url, body)
                return response
        raise AssertionError(f"no fake route for {method} {url}")

    def _api_request(self, method, url, token=None, body=None,
                     form=None):
        self.calls.append({"method": method, "url": url,
                           "token": token, "body": body,
                           "form": form})
        return self._dispatch(self.routes, method, url, body)

    def _api_request_bytes(self, method, url, token, body,
                           content_type):
        self.bytes_calls.append({"method": method, "url": url,
                                 "token": token, "body": body,
                                 "content_type": content_type})
        return self._dispatch(self.bytes_routes, method, url, body)

    def activity_text(self):
        path = self.paths.activity_file
        return path.read_text(encoding="utf-8") \
            if path.exists() else ""


class TrashTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        self.paths = core.Paths(
            home=root, config_dir=root / "cfg",
            data_dir=root / "data", cache_dir=root / "cache",
            mount_point=root / "Mount")

    def tearDown(self):
        self._tmp.cleanup()

    def manager(self, routes=(), bytes_routes=()):
        return FakeManager(self.paths, routes, bytes_routes)

    def assert_no_token_leak(self, mgr):
        for call in mgr.calls:
            self.assertNotIn(TOKEN, call["url"])
            self.assertNotIn(TOKEN, json.dumps(call["body"] or {}))
            self.assertEqual(call["token"], TOKEN)  # header channel
        for call in mgr.bytes_calls:
            self.assertNotIn(TOKEN, call["url"])
            self.assertNotIn(TOKEN.encode(), call["body"] or b"")
            self.assertEqual(call["token"], TOKEN)
        self.assertNotIn(TOKEN, mgr.activity_text())


def query_of(url):
    return urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)


class CapabilityTest(TrashTestCase):
    def test_supported_matrix(self):
        self.assertTrue(trash.supported("drive"))
        self.assertTrue(trash.supported("onedrive"))
        for provider in ("box", "mega", "crypt", "", "dropbox"):
            self.assertFalse(trash.supported(provider), provider)

    def test_capabilities_honest_split(self):
        drive = trash.capabilities("drive")
        self.assertTrue(drive["trash_list"])
        self.assertTrue(drive["version_restore_new_file"])
        one = trash.capabilities("onedrive")
        self.assertFalse(one["trash_list"])
        self.assertTrue(one["trash_restore_known_id_only"])
        self.assertTrue(one["versions_list"])
        self.assertTrue(one["version_restore_overwrite_only"])
        self.assertEqual(one["web_trash_url"],
                         trash.TRASH_WEB_URLS["onedrive"])
        for provider in ("box", "mega"):
            caps = trash.capabilities(provider)
            self.assertFalse(caps["supported"])
            self.assertTrue(caps["web_trash_url"].startswith(
                "https://"))

    def test_messages_bilingual_parity(self):
        for key, entry in trash.TRASH_MESSAGES.items():
            self.assertEqual(set(entry), {"hu", "en"}, key)
            self.assertTrue(entry["hu"].strip(), key)
            self.assertTrue(entry["en"].strip(), key)
        self.assertEqual(trash.message("conflict", "hu"),
                         trash.TRASH_MESSAGES["conflict"]["hu"])
        self.assertEqual(trash.message("conflict", "xx"),
                         trash.TRASH_MESSAGES["conflict"]["en"])


class ListTrashTest(TrashTestCase):
    def test_drive_trash_list_paginated_and_fields_limited(self):
        def listing(method, url, body):
            q = query_of(url)
            self.assertEqual(q["q"], ["trashed = true"])
            self.assertIn("trashedTime", q["fields"][0])
            self.assertNotIn("thumbnailLink", q["fields"][0])
            if "pageToken" not in q:
                return 200, {"files": [{
                    "id": "T1", "name": "old.txt", "size": "12",
                    "modifiedTime": "2026-12-01T10:00:00Z",
                    "trashedTime": "2026-12-20T10:00:00Z",
                    "mimeType": "text/plain", "parents": ["P1"]}],
                    "nextPageToken": "page2"}
            self.assertEqual(q["pageToken"], ["page2"])
            return 200, {"files": [{
                "id": "T2", "name": "Folder",
                "modifiedTime": "2026-11-01T10:00:00Z",
                "mimeType":
                    "application/vnd.google-apps.folder",
                "parents": []}]}

        mgr = self.manager(routes=[("GET", "/drive/v3/files?",
                                    listing)])
        items = trash.list_trash(mgr, account("drive"), limit=2)
        self.assertEqual([i["id"] for i in items], ["T1", "T2"])
        self.assertEqual(items[0]["size"], 12)
        self.assertEqual(items[0]["deleted_at"],
                         "2026-12-20T10:00:00Z")
        self.assertFalse(items[0]["is_dir"])
        self.assertIsNone(items[0]["original_path"])
        self.assertEqual(items[0]["parent_ids"], ["P1"])
        self.assertTrue(items[1]["is_dir"])
        self.assertIsNone(items[1]["size"])
        self.assert_no_token_leak(mgr)

    def test_onedrive_trash_list_honestly_unsupported(self):
        mgr = self.manager()
        with self.assertRaises(trash.TrashError) as ctx:
            trash.list_trash(mgr, account("onedrive"))
        self.assertEqual(ctx.exception.code,
                         "onedrive_trash_list_unsupported")
        self.assertEqual(ctx.exception.web_url,
                         trash.TRASH_WEB_URLS["onedrive"])
        self.assertIn("hu", ctx.exception.messages)
        self.assertEqual(mgr.calls, [])
        self.assertEqual(mgr.token_calls, 0)

    def test_unsupported_providers_everywhere(self):
        for provider in ("box", "mega", "crypt"):
            mgr = self.manager()
            for call in (
                    lambda: trash.list_trash(mgr, account(provider)),
                    lambda: trash.list_versions(
                        mgr, account(provider), "a.txt"),
                    lambda: trash.restore_trash_item(
                        mgr, account(provider), "X1", confirm=True),
                    lambda: trash.restore_version(
                        mgr, account(provider), "a.txt", "v1",
                        confirm=True, overwrite=True)):
                with self.assertRaises(trash.TrashError) as ctx:
                    call()
                self.assertEqual(ctx.exception.code,
                                 "unsupported_provider", provider)
            self.assertEqual(mgr.calls, [], provider)
            self.assertEqual(mgr.token_calls, 0, provider)

    def test_token_unavailable_no_api_call(self):
        mgr = self.manager()
        mgr.token_value = None
        with self.assertRaises(trash.TrashError) as ctx:
            trash.list_trash(mgr, account("drive"))
        self.assertEqual(ctx.exception.code, "token_unavailable")
        self.assertEqual(mgr.calls, [])


class ListVersionsTest(TrashTestCase):
    def _drive_routes(self):
        def listing(method, url, body):
            q = query_of(url)["q"][0]
            if "name = 'Docs'" in q:
                return 200, {"files": [{
                    "id": "F1", "name": "Docs",
                    "mimeType":
                        "application/vnd.google-apps.folder"}]}
            if "name = 'report.txt'" in q and "'F1' in parents" in q:
                return 200, {"files": [{
                    "id": "FILE1", "name": "report.txt",
                    "mimeType": "text/plain"}]}
            return 200, {"files": []}

        return [
            ("GET", "/revisions?", (200, {"revisions": [
                {"id": "rev1", "modifiedTime": "2026-12-01T09:00:00Z",
                 "size": "10", "mimeType": "text/plain"},
                {"id": "rev2", "modifiedTime": "2026-12-10T09:00:00Z",
                 "size": "14", "mimeType": "text/plain",
                 "keepForever": True}]})),
            ("GET", "/files/FILE1?", (200, {
                "id": "FILE1", "name": "report.txt",
                "mimeType": "text/plain", "parents": ["F1"],
                "headRevisionId": "rev2", "trashed": False})),
            ("GET", "/drive/v3/files?", listing),
        ]

    def test_drive_versions_via_api_walk_newest_first(self):
        mgr = self.manager(routes=self._drive_routes())
        versions = trash.list_versions(mgr, account("drive"),
                                       "Docs/report.txt")
        self.assertEqual([v["version_id"] for v in versions],
                         ["rev2", "rev1"])
        self.assertTrue(versions[0]["is_current"])
        self.assertFalse(versions[1]["is_current"])
        self.assertEqual(versions[1]["size"], 10)
        # Listing never downloads content.
        self.assertEqual(mgr.bytes_calls, [])
        self.assertFalse(any("alt=media" in c["url"]
                             for c in mgr.calls))
        self.assert_no_token_leak(mgr)

    def test_drive_versions_prefers_manager_item_stat(self):
        mgr = self.manager(routes=self._drive_routes())
        mgr._item_stat = lambda acc, rel: {"ID": "FILE1",
                                           "IsDir": False}
        versions = trash.list_versions(mgr, account("drive"),
                                       "Docs/report.txt")
        self.assertEqual(len(versions), 2)
        self.assertFalse(any("/drive/v3/files?" in c["url"]
                             for c in mgr.calls))

    def test_drive_ambiguous_duplicate_names_refused(self):
        mgr = self.manager(routes=[("GET", "/drive/v3/files?",
                                    (200, {"files": [
                                        {"id": "A", "name": "x.txt"},
                                        {"id": "B",
                                         "name": "x.txt"}]}))])
        with self.assertRaises(trash.TrashError) as ctx:
            trash.list_versions(mgr, account("drive"), "x.txt")
        self.assertEqual(ctx.exception.code, "ambiguous_path")

    def test_onedrive_versions_paginated(self):
        def first(method, url, body):
            return 200, {"value": [{
                "id": "1.0", "size": 10,
                "lastModifiedDateTime": "2026-12-01T09:00:00Z"}],
                "@odata.nextLink":
                    "https://graph.microsoft.com/v1.0/me/drive/"
                    "items/X/versions?$skiptoken=abc"}

        mgr = self.manager(routes=[
            ("GET", "$skiptoken=abc", (200, {"value": [{
                "id": "2.0", "size": 14,
                "lastModifiedDateTime":
                    "2026-12-10T09:00:00Z"}]})),
            ("GET", "/versions?", first),
            ("GET", "report.txt:?", (200, {
                "id": "X", "name": "report.txt",
                "file": {"mimeType": "text/plain"}})),
        ])
        versions = trash.list_versions(mgr, account("onedrive"),
                                       "Docs/report.txt")
        self.assertEqual([v["version_id"] for v in versions],
                         ["2.0", "1.0"])
        self.assertIsNone(versions[0]["is_current"])
        self.assertTrue(any(
            "/me/drive/root:/Docs/report.txt:/versions?" in c["url"]
            for c in mgr.calls))
        self.assert_no_token_leak(mgr)

    def test_onedrive_evil_next_link_refused(self):
        mgr = self.manager(routes=[
            ("GET", "/versions?", (200, {
                "value": [],
                "@odata.nextLink": "https://evil.example/steal"})),
            ("GET", "report.txt:?", (200, {"id": "X",
                                           "file": {}})),
        ])
        with self.assertRaises(trash.TrashError) as ctx:
            trash.list_versions(mgr, account("onedrive"),
                                "report.txt")
        self.assertEqual(ctx.exception.code, "api_failed")
        self.assertFalse(any("evil.example" in c["url"]
                             for c in mgr.calls))

    def test_invalid_paths_and_ids(self):
        mgr = self.manager()
        for bad in ("../etc.txt", "a//b.txt", "a\\b.txt", ""):
            with self.assertRaises(trash.TrashError):
                trash.list_versions(mgr, account("drive"), bad)
        with self.assertRaises(trash.TrashError) as ctx:
            trash.restore_trash_item(mgr, account("drive"), "a/b",
                                     confirm=True)
        self.assertEqual(ctx.exception.code, "invalid_id")
        self.assertEqual(mgr.calls, [])


class ConfirmGateTest(TrashTestCase):
    def test_restore_without_confirm_is_pure_noop(self):
        for provider in ("drive", "onedrive"):
            for confirm in (False, None, "yes", 1):
                mgr = self.manager()
                with self.assertRaises(ValueError) as ctx:
                    trash.restore_trash_item(
                        mgr, account(provider), "ITEM1",
                        confirm=confirm)
                self.assertEqual(ctx.exception.code,
                                 "confirm_required")
                with self.assertRaises(ValueError):
                    trash.restore_version(
                        mgr, account(provider), "a.txt", "v1",
                        confirm=confirm, overwrite=True)
                self.assertEqual(mgr.calls, [])
                self.assertEqual(mgr.bytes_calls, [])
                self.assertEqual(mgr.token_calls, 0)

    def test_onedrive_version_needs_overwrite_too(self):
        mgr = self.manager()
        with self.assertRaises(trash.TrashError) as ctx:
            trash.restore_version(mgr, account("onedrive"),
                                  "a.txt", "2.0", confirm=True)
        self.assertEqual(ctx.exception.code, "overwrite_required")
        self.assertEqual(mgr.calls, [])
        self.assertEqual(mgr.token_calls, 0)


class RestoreTrashTest(TrashTestCase):
    def _drive_mgr(self, conflict_files=(), parent_trashed=False,
                   item_trashed=True):
        def metadata(method, url, body):
            if "/files/T1?" in url:
                return 200, {"id": "T1", "name": "old.txt",
                             "mimeType": "text/plain",
                             "parents": ["P1"],
                             "trashed": item_trashed}
            if "/files/P1?" in url:
                return 200, {"id": "P1", "name": "Docs",
                             "mimeType":
                                 "application/vnd.google-apps.folder",
                             "trashed": parent_trashed}
            raise AssertionError(url)

        return self.manager(routes=[
            ("PATCH", "/files/T1?", (200, {
                "id": "T1", "name": "old.txt", "trashed": False,
                "parents": ["P1"]})),
            ("GET", "/drive/v3/files?", (200, {
                "files": list(conflict_files)})),
            ("GET", "/files/", metadata),
        ])

    def test_drive_restore_success_and_activity(self):
        mgr = self._drive_mgr()
        result = trash.restore_trash_item(mgr, account("drive"),
                                          "T1", confirm=True)
        self.assertEqual(result["status"], "restored")
        self.assertTrue(result["restored"])
        patch = [c for c in mgr.calls if c["method"] == "PATCH"]
        self.assertEqual(len(patch), 1)
        self.assertEqual(patch[0]["body"], {"trashed": False})
        activity = [json.loads(line) for line in
                    mgr.activity_text().splitlines() if line]
        self.assertEqual(activity[-1]["kind"], "trash_restored")
        self.assertEqual(activity[-1]["detail"], "old.txt")
        self.assert_no_token_leak(mgr)

    def test_drive_conflict_no_write(self):
        mgr = self._drive_mgr(conflict_files=[
            {"id": "LIVE1", "name": "old.txt",
             "mimeType": "text/plain"}])
        result = trash.restore_trash_item(mgr, account("drive"),
                                          "T1", confirm=True)
        self.assertEqual(result["status"], "conflict")
        self.assertFalse(result["restored"])
        self.assertEqual(result["conflicts"][0]["id"], "LIVE1")
        self.assertEqual(result["message_key"], "conflict")
        self.assertFalse(any(c["method"] == "PATCH"
                             for c in mgr.calls))
        self.assertEqual(mgr.activity_text(), "")

    def test_drive_restore_with_new_name(self):
        mgr = self._drive_mgr()
        # PATCH reply name is the fake's; body is what matters.
        result = trash.restore_trash_item(
            mgr, account("drive"), "T1", confirm=True,
            new_name="old-2.txt")
        self.assertTrue(result["restored"])
        patch = [c for c in mgr.calls if c["method"] == "PATCH"][0]
        self.assertEqual(patch["body"],
                         {"trashed": False, "name": "old-2.txt"})

    def test_drive_parent_trashed_and_not_trashed(self):
        mgr = self._drive_mgr(parent_trashed=True)
        result = trash.restore_trash_item(mgr, account("drive"),
                                          "T1", confirm=True)
        self.assertEqual(result["status"], "parent_trashed")
        self.assertFalse(any(c["method"] == "PATCH"
                             for c in mgr.calls))
        mgr = self._drive_mgr(item_trashed=False)
        result = trash.restore_trash_item(mgr, account("drive"),
                                          "T1", confirm=True)
        self.assertEqual(result["status"], "not_trashed")
        self.assertFalse(result["restored"])

    def test_onedrive_restore_by_id_success(self):
        mgr = self.manager(routes=[
            ("POST", "/items/ITEM1/restore", (200, {
                "id": "ITEM1", "name": "old.txt"})),
            ("GET", "/items/PAR/children?", (200, {"value": []})),
            ("GET", "/items/ITEM1?", (200, {
                "id": "ITEM1", "name": "old.txt",
                "parentReference": {"id": "PAR"},
                "deleted": {"state": "deleted"}})),
        ])
        result = trash.restore_trash_item(mgr, account("onedrive"),
                                          "ITEM1", confirm=True)
        self.assertEqual(result["status"], "restored")
        self.assertIn('"trash_restored"', mgr.activity_text())
        self.assert_no_token_leak(mgr)

    def test_onedrive_restore_conflict_precheck_and_409(self):
        mgr = self.manager(routes=[
            ("GET", "/items/PAR/children?", (200, {"value": [
                {"id": "LIVE1", "name": "old.txt"}]})),
            ("GET", "/items/ITEM1?", (200, {
                "id": "ITEM1", "name": "old.txt",
                "parentReference": {"id": "PAR"}})),
        ])
        result = trash.restore_trash_item(mgr, account("onedrive"),
                                          "ITEM1", confirm=True)
        self.assertEqual(result["status"], "conflict")
        self.assertFalse(any(c["method"] == "POST"
                             for c in mgr.calls))
        mgr = self.manager(routes=[
            ("POST", "/items/ITEM1/restore",
             (409, {"error": {"code": "nameAlreadyExists"}})),
            ("GET", "/items/ITEM1?",
             (404, {"error": {"message": "gone"}})),
        ])
        result = trash.restore_trash_item(mgr, account("onedrive"),
                                          "ITEM1", confirm=True)
        self.assertEqual(result["status"], "conflict")
        self.assertFalse(result["restored"])


class RestoreVersionTest(TrashTestCase):
    CONTENT = b"old-content"

    def _drive_mgr(self, mime="text/plain", rev_size=None,
                   rev_md5=None, conflict_files=()):
        if rev_size is None:
            rev_size = len(self.CONTENT)
        if rev_md5 is None:
            rev_md5 = hashlib.md5(self.CONTENT).hexdigest()

        def listing(method, url, body):
            q = query_of(url)["q"][0]
            if "name = 'report.txt'" in q:
                return 200, {"files": [{
                    "id": "FILE1", "name": "report.txt",
                    "mimeType": mime}]}
            return 200, {"files": list(conflict_files)}

        routes = [
            ("GET", "/revisions/rev1?", (200, {
                "id": "rev1", "modifiedTime": "2026-12-01T09:00:00Z",
                "size": str(rev_size), "mimeType": mime,
                "md5Checksum": rev_md5})),
            ("GET", "/files/FILE1?", (200, {
                "id": "FILE1", "name": "report.txt",
                "mimeType": mime, "parents": ["P1"],
                "headRevisionId": "rev2", "trashed": False})),
            ("GET", "/drive/v3/files?", listing),
        ]
        bytes_routes = [
            ("GET", "alt=media", (200, self.CONTENT)),
            ("POST", "/upload/drive/v3/files?", (201, json.dumps({
                "id": "NEW1",
                "name": "report (visszaállított 2026-12-01).txt",
            }).encode())),
            ("PATCH", "/upload/drive/v3/files/FILE1?",
             (200, json.dumps({"id": "FILE1",
                               "name": "report.txt"}).encode())),
        ]
        return self.manager(routes=routes, bytes_routes=bytes_routes)

    def test_drive_restore_as_new_file(self):
        mgr = self._drive_mgr()
        result = trash.restore_version(mgr, account("drive"),
                                       "report.txt", "rev1",
                                       confirm=True)
        self.assertEqual(result["status"], "restored")
        self.assertEqual(result["mode"], "new_file")
        self.assertEqual(
            result["name"],
            "report (visszaállított 2026-12-01).txt")
        upload = [c for c in mgr.bytes_calls
                  if c["method"] == "POST"][0]
        self.assertIn(self.CONTENT, upload["body"])
        self.assertIn("visszaállított 2026-12-01".encode(),
                      upload["body"])
        self.assertIn(b'"parents": ["P1"]', upload["body"])
        self.assertIn("multipart/related", upload["content_type"])
        self.assertIn('"version_restored"', mgr.activity_text())
        self.assert_no_token_leak(mgr)

    def test_drive_restore_overwrite(self):
        mgr = self._drive_mgr()
        result = trash.restore_version(mgr, account("drive"),
                                       "report.txt", "rev1",
                                       confirm=True, overwrite=True)
        self.assertEqual(result["mode"], "overwrite")
        self.assertEqual(result["id"], "FILE1")
        methods = [c["method"] for c in mgr.bytes_calls]
        self.assertEqual(methods, ["GET", "PATCH"])
        self.assert_no_token_leak(mgr)

    def test_drive_too_large_and_native_refused_before_download(self):
        mgr = self._drive_mgr(
            rev_size=trash.MAX_VERSION_RESTORE_BYTES + 1)
        with self.assertRaises(trash.TrashError) as ctx:
            trash.restore_version(mgr, account("drive"),
                                  "report.txt", "rev1", confirm=True)
        self.assertEqual(ctx.exception.code, "version_too_large")
        self.assertEqual(mgr.bytes_calls, [])
        mgr = self._drive_mgr(
            mime="application/vnd.google-apps.document")
        with self.assertRaises(trash.TrashError) as ctx:
            trash.restore_version(mgr, account("drive"),
                                  "report.txt", "rev1", confirm=True)
        self.assertEqual(ctx.exception.code,
                         "native_workspace_unsupported")
        self.assertEqual(mgr.bytes_calls, [])

    def test_drive_checksum_mismatch_uploads_nothing(self):
        mgr = self._drive_mgr(rev_md5="0" * 32)
        with self.assertRaises(trash.TrashError) as ctx:
            trash.restore_version(mgr, account("drive"),
                                  "report.txt", "rev1", confirm=True)
        self.assertEqual(ctx.exception.code,
                         "version_checksum_mismatch")
        self.assertEqual([c["method"] for c in mgr.bytes_calls],
                         ["GET"])

    def test_injected_transport_not_bypassed(self):
        mgr = self._drive_mgr()
        mgr._api_request_bytes = None  # shadow the hook away
        mgr.http = object()            # injected JSON transport
        with self.assertRaises(trash.TrashError) as ctx:
            trash.restore_version(mgr, account("drive"),
                                  "report.txt", "rev1", confirm=True)
        self.assertEqual(ctx.exception.code,
                         "transport_unavailable")

    def test_onedrive_restore_version_overwrite(self):
        mgr = self.manager(routes=[
            ("POST", "/restoreVersion", (204, None))])
        result = trash.restore_version(mgr, account("onedrive"),
                                       "Docs/report.txt", "2.0",
                                       confirm=True, overwrite=True)
        self.assertEqual(result["mode"], "overwrite")
        url = mgr.calls[0]["url"]
        self.assertIn("/me/drive/root:/Docs/report.txt:/versions/"
                      "2.0/restoreVersion", url)
        self.assertIn('"version_restored"', mgr.activity_text())
        self.assert_no_token_leak(mgr)


class ApiErrorTest(TrashTestCase):
    def test_api_error_detail_redacted(self):
        mgr = self.manager(routes=[("GET", "/drive/v3/files?",
                                    (500, {"error": {"message":
                                          f"boom {TOKEN}"}}))])
        with self.assertRaises(trash.TrashError) as ctx:
            trash.list_trash(mgr, account("drive"))
        self.assertEqual(ctx.exception.code, "api_failed")
        self.assertEqual(ctx.exception.http_status, 500)
        self.assertNotIn(TOKEN, str(ctx.exception))
        self.assertNotIn(TOKEN, ctx.exception.detail)

    def test_rate_limited_and_not_found(self):
        mgr = self.manager(routes=[("GET", "/drive/v3/files?",
                                    (429, {"error": {}}))])
        with self.assertRaises(trash.TrashError) as ctx:
            trash.list_trash(mgr, account("drive"))
        self.assertEqual(ctx.exception.code, "rate_limited")
        mgr = self.manager(routes=[("GET", "/files/NOPE?",
                                    (404, {"error": {
                                        "message": "not found"}}))])
        with self.assertRaises(trash.TrashError) as ctx:
            trash.restore_trash_item(mgr, account("drive"), "NOPE",
                                     confirm=True)
        self.assertEqual(ctx.exception.code, "not_found")
        self.assertEqual(ctx.exception.http_status, 404)


if __name__ == "__main__":
    unittest.main()
