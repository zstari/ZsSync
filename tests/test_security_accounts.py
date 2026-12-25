#!/usr/bin/env python3
"""0.5.9 audit regressions, lane A (zssync_accounts only).

Items: 1 restricted really revokes anyone/anonymous, 2 share-cache
expiry + permission re-check + mode invalidation, 11 _api_request
https/allowlist/redirect + thumbnail hosts (29), 13 revoke status
checks + honest invited-remaining signal, 25 restricted default +
root confirmation gate, 27 MEGA e-mail via env/config (2FA plain:
proven against the bundled rclone), 28 disconnect clears the
account's share-links cache, 20 crypt obscured-storage/recovery
texts, 14 cross-account remote overlap helper.

All provider APIs are fake/stateful; no network, no real account.
"""
import inspect
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import zssync_core as core  # noqa: E402
import zssync_accounts as acc  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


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
    def __init__(self, paths):
        self.paths = paths
        self.calls = []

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
            text = (self.paths.rclone_config.read_text(
                encoding="utf-8")
                if self.paths.rclone_config.exists() else "")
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
            return core.Result(0, json.dumps(
                {"total": 1000, "used": 1, "free": 999}), "")
        if cmd[1:2] == ["lsjson"]:
            return core.Result(0, json.dumps(
                {"ID": "FILEID1", "IsDir": False, "Name": "x"}), "")
        if cmd[1:2] == ["lsf"]:
            return core.Result(1, "", "directory not found")
        if cmd[1:2] == ["link"]:
            return core.Result(
                0, "https://example.com/public-link\n", "")
        return core.Result(0, "", "")


class DriveFake:
    """Stateful Drive permissions API."""

    def __init__(self, perms=()):
        self.perms = [dict(p) for p in perms]
        self.calls = []
        self.fail_delete = None
        self.fail_list = None
        self._seq = 0

    def anyone_roles(self):
        return [p["role"] for p in self.perms
                if p["type"] == "anyone"]

    def __call__(self, method, url, token, body, form):
        self.calls.append((method, url, body))
        if "/permissions" in url and method == "GET":
            if self.fail_list:
                return self.fail_list, {"error": {"message": "no"}}
            return 200, {"permissions": [dict(p) for p in self.perms]}
        if "/permissions/" in url and method == "DELETE":
            if self.fail_delete:
                return self.fail_delete, {"error": {"message": "no"}}
            pid = url.split("/permissions/")[1].split("?")[0]
            self.perms = [p for p in self.perms if p["id"] != pid]
            return 204, None
        if "/permissions" in url and method == "POST":
            self._seq += 1
            perm = {"id": f"p{self._seq}", "type": body["type"],
                    "role": body["role"]}
            self.perms.append(perm)
            return 200, dict(perm)
        if method == "GET":  # files.get webViewLink
            return 200, {"id": "FILEID1",
                         "webViewLink": "https://drive.google.com/"
                                        "file/d/FILEID1/view"}
        return 500, {"error": {"message": "unexpected"}}


class OneDriveFake:
    """Stateful Microsoft Graph permissions/createLink API."""

    def __init__(self, perms=()):
        self.perms = [json.loads(json.dumps(p)) for p in perms]
        self.calls = []
        self.fail_delete = None
        self.fail_create = None
        self._seq = 0

    def anon_types(self):
        return [p["link"]["type"] for p in self.perms
                if p.get("link", {}).get("scope") == "anonymous"]

    def __call__(self, method, url, token, body, form):
        self.calls.append((method, url, body))
        if url.endswith("/permissions") and method == "GET":
            return 200, {"value": json.loads(json.dumps(self.perms))}
        if "/permissions/" in url and method == "DELETE":
            if self.fail_delete:
                return self.fail_delete, {"error": {"message": "no"}}
            pid = url.rsplit("/", 1)[1]
            self.perms = [p for p in self.perms if p["id"] != pid]
            return 204, None
        if url.endswith("/createLink") and method == "POST":
            if self.fail_create:
                return self.fail_create, {"error": {"message": "no"}}
            self._seq += 1
            link = {"type": body["type"], "scope": body["scope"],
                    "webUrl": f"https://1drv.ms/link{self._seq}"}
            self.perms.append({"id": f"lp{self._seq}", "link": link})
            return 201, {"link": link}
        if url.endswith("/invite") and method == "POST":
            return 200, {}
        return 500, {"error": {"message": "unexpected"}}


class BoxFake:
    def __init__(self, shared_link=None, collaborations=()):
        self.shared_link = shared_link
        self.collaborations = list(collaborations)
        self.calls = []
        self.fail_put = None
        self.lie_about_access = False

    def __call__(self, method, url, token, body, form):
        self.calls.append((method, url, body))
        if url.endswith("/collaborations") and method == "GET":
            return 200, {"entries": self.collaborations}
        if url.endswith("/collaborations") and method == "POST":
            return 201, {"id": "c1"}
        if method == "PUT":
            if self.fail_put:
                return self.fail_put, {"message": "no"}
            self.shared_link = (body or {}).get("shared_link")
            if self.shared_link is not None:
                self.shared_link = dict(self.shared_link)
                self.shared_link.setdefault(
                    "url", "https://app.box.com/s/abc")
                shown = dict(self.shared_link)
                if self.lie_about_access:
                    shown["access"] = "open"
                return 200, {"shared_link": shown}
            return 200, {"shared_link": None}
        if method == "GET":
            return 200, {"shared_link": self.shared_link}
        return 500, {"message": "unexpected"}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.paths = make_paths(self.root)
        self.paths.ensure_private_dirs()
        self.runner = FakeRunner(self.paths)

    def tearDown(self):
        self.tmp.cleanup()

    def account(self, provider="drive", aid=None, **kw):
        aid = aid or f"{provider}-1"
        mount = self.root / f"Mount-{aid}"
        mount.mkdir(exist_ok=True)
        return acc.Account(
            id=aid, provider=provider, label=f"Teszt {aid}",
            remote=f"zssync-{provider}-{aid}",
            mount_point=str(mount), **kw)

    def manager(self, provider="drive", http=None, token=True,
                aid=None, **account_kw):
        account = self.account(provider, aid, **account_kw)
        if token:
            tok = {"access_token": "ya29.FAKE",
                   "refresh_token": "refresh-fake",
                   "expiry": "2999-01-01T00:00:00+00:00"}
            self.paths.rclone_config.parent.mkdir(
                parents=True, exist_ok=True)
            self.paths.rclone_config.write_text(
                f"[{account.remote}]\ntype = {provider}\n"
                f"client_id = fake-id\n"
                f"client_secret = fake-secret\n"
                f"token = {json.dumps(tok)}\n", encoding="utf-8")
            os.chmod(self.paths.rclone_config, 0o600)
        mgr = acc.AccountManager(
            self.paths, core.Settings(language="hu"),
            runner=self.runner, which=lambda n: f"/usr/bin/{n}",
            mounts_text=lambda: "", http=http)
        return mgr, account


class TestRestrictedReallyRevokes(Base):
    """Audit 1."""

    def test_drive_restricted_deletes_anyone_writer(self):
        fake = DriveFake([
            {"id": "any1", "type": "anyone", "role": "writer"},
            {"id": "u1", "type": "user", "role": "reader"},
            {"id": "o1", "type": "user", "role": "owner"}])
        mgr, account = self.manager("drive", fake)
        url = mgr.share_link(account, "Docs/a.pdf", "restricted")
        self.assertIn("FILEID1", url)
        self.assertEqual(fake.anyone_roles(), [])
        deletes = [c for c in fake.calls if c[0] == "DELETE"]
        self.assertEqual(len(deletes), 1)
        self.assertIn("any1", deletes[0][1])
        # Invited user remains, and that is said honestly (HU+EN).
        self.assertEqual(mgr.last_share_info["invited_remaining"], 1)
        self.assertEqual(mgr.last_share_info["message_key"],
                         "share_restricted_invited_remain")
        self.assertIn("meghívott",
                      mgr.last_share_info["message"]["hu"])
        self.assertIn("invited",
                      mgr.last_share_info["message"]["en"])

    def test_drive_restricted_delete_failure_no_link(self):
        fake = DriveFake([
            {"id": "any1", "type": "anyone", "role": "reader"}])
        fake.fail_delete = 403
        mgr, account = self.manager("drive", fake)
        with self.assertRaises(core.ZsSyncError):
            mgr.share_link(account, "Docs/a.pdf", "restricted")
        self.assertEqual(fake.anyone_roles(), ["reader"])

    def test_drive_public_view_downgrades_writer(self):
        fake = DriveFake([
            {"id": "any1", "type": "anyone", "role": "writer"}])
        mgr, account = self.manager("drive", fake)
        mgr.share_link(account, "Docs/a.pdf", "public_view")
        self.assertEqual(fake.anyone_roles(), ["reader"])

    def test_onedrive_restricted_deletes_anonymous(self):
        fake = OneDriveFake([
            {"id": "lp0", "link": {"type": "edit",
                                   "scope": "anonymous",
                                   "webUrl": "https://1drv.ms/old"}},
            {"id": "u1", "roles": ["read"],
             "grantedTo": {"user": {"email": "a@pelda.hu"}}}])
        mgr, account = self.manager("onedrive", fake)
        url = mgr.share_link(account, "Docs/a.pdf", "restricted")
        self.assertTrue(url.startswith("https://"))
        self.assertEqual(fake.anon_types(), [])
        creates = [c for c in fake.calls
                   if c[1].endswith("/createLink")]
        self.assertEqual(creates[0][2]["scope"], "organization")
        self.assertEqual(mgr.last_share_info["invited_remaining"], 1)

    def test_onedrive_restricted_delete_failure_honest(self):
        fake = OneDriveFake([
            {"id": "lp0", "link": {"type": "view",
                                   "scope": "anonymous",
                                   "webUrl": "https://1drv.ms/old"}}])
        fake.fail_delete = 403
        mgr, account = self.manager("onedrive", fake)
        with self.assertRaises(core.ZsSyncError):
            mgr.share_link(account, "Docs/a.pdf", "restricted")
        # No organization link was created/claimed after the failure.
        self.assertFalse(any(c[1].endswith("/createLink")
                             for c in fake.calls))
        self.assertEqual(fake.anon_types(), ["view"])

    def test_onedrive_public_view_deletes_anon_edit(self):
        fake = OneDriveFake([
            {"id": "lp0", "link": {"type": "edit",
                                   "scope": "anonymous",
                                   "webUrl": "https://1drv.ms/edit"}}])
        mgr, account = self.manager("onedrive", fake)
        mgr.share_link(account, "Docs/a.pdf", "public_view")
        self.assertEqual(fake.anon_types(), ["view"])

    def test_box_restricted_access_mismatch_refused(self):
        fake = BoxFake()
        fake.lie_about_access = True
        mgr, account = self.manager("box", fake)
        with self.assertRaises(core.ZsSyncError):
            mgr.share_link(account, "a.pdf", "restricted")


class TestShareCache(Base):
    """Audit 2."""

    def test_edit_then_view_never_returns_editable_as_view(self):
        fake = DriveFake()
        mgr, account = self.manager("drive", fake)
        mgr.share_link(account, "Docs/a.pdf", "public_edit")
        self.assertEqual(fake.anyone_roles(), ["writer"])
        mgr.share_link(account, "Docs/a.pdf", "public_view")
        self.assertEqual(fake.anyone_roles(), ["reader"])
        cache = mgr._share_cache()
        self.assertNotIn(f"{account.id}|Docs/a.pdf|public_edit",
                         cache)
        entry = cache[f"{account.id}|Docs/a.pdf|public_view"]
        self.assertEqual(entry["mode"], "public_view")
        self.assertGreater(entry["expires"], time.time())

    def test_cached_link_rechecked_against_provider(self):
        fake = DriveFake()
        mgr, account = self.manager("drive", fake)
        url = mgr.share_link(account, "Docs/a.pdf", "public_view")
        lists_before = sum(1 for c in fake.calls if c[0] == "GET"
                           and "/permissions" in c[1])
        again = mgr.share_link(account, "Docs/a.pdf", "public_view")
        self.assertEqual(again, url)
        lists_after = sum(1 for c in fake.calls if c[0] == "GET"
                          and "/permissions" in c[1])
        self.assertGreater(lists_after, lists_before,
                           "cache hit must re-check permissions")

    def test_external_upgrade_invalidates_cached_view(self):
        fake = DriveFake()
        mgr, account = self.manager("drive", fake)
        mgr.share_link(account, "Docs/a.pdf", "public_view")
        # Someone makes it editable on the web afterwards.
        for perm in fake.perms:
            if perm["type"] == "anyone":
                perm["role"] = "writer"
        mgr.share_link(account, "Docs/a.pdf", "public_view")
        self.assertEqual(fake.anyone_roles(), ["reader"],
                         "editable link must not pass as view-only")

    def test_expired_and_legacy_cache_entries_ignored(self):
        fake = DriveFake()
        mgr, account = self.manager("drive", fake)
        mgr._share_cache_put(account, "a.pdf", "public_view",
                             "https://example.com/old")
        cache = mgr._share_cache()
        cache[f"{account.id}|a.pdf|public_view"]["expires"] = \
            time.time() - 1
        mgr._write_share_cache(cache)
        self.assertIsNone(
            mgr._share_cache_get(account, "a.pdf", "public_view"))
        # Legacy plain-string entry: untrusted, never returned.
        mgr._write_share_cache(
            {f"{account.id}|a.pdf|public_view":
             "https://example.com/legacy"})
        self.assertIsNone(
            mgr._share_cache_get(account, "a.pdf", "public_view"))
        url = mgr.share_link(account, "a.pdf", "public_view")
        self.assertIn("FILEID1", url)
        self.assertEqual(fake.anyone_roles(), ["reader"])


class TestApiRequestAndThumbnails(Base):
    """Audit 11 + 29."""

    def test_api_url_validation(self):
        mgr, _a = self.manager("drive", None)
        for bad in ("http://www.googleapis.com/x",
                    "https://evil.example/x",
                    "https://user:pw@www.googleapis.com/x",
                    "https://www.googleapis.com:8443/x",
                    "https://www.googleapis.com.evil.example/x"):
            with self.assertRaises(core.ZsSyncError, msg=bad):
                mgr._api_request("GET", bad, token="t")

    def _redirect(self, handler, newurl):
        req = urllib.request.Request(
            "https://www.googleapis.com/drive/v3/files/x",
            headers={"Authorization": "Bearer SECRET"},
            method="GET")
        return handler.redirect_request(
            req, None, 302, "Found", {}, newurl)

    def test_redirect_to_foreign_or_http_refused(self):
        mgr, _a = self.manager("drive", None)
        handler = mgr._api_redirect_handler(
            "https://www.googleapis.com/drive/v3/files/x")
        for bad in ("https://evil.example/steal",
                    "http://www.googleapis.com/x"):
            with self.assertRaises(core.ZsSyncError, msg=bad):
                self._redirect(handler, bad)

    def test_redirect_cross_host_strips_authorization(self):
        mgr, _a = self.manager("drive", None)
        handler = mgr._api_redirect_handler(
            "https://www.googleapis.com/drive/v3/files/x")
        new = self._redirect(
            handler, "https://oauth2.googleapis.com/token")
        self.assertNotIn("Authorization", new.headers)
        same = self._redirect(
            handler, "https://www.googleapis.com/drive/v3/files/y")
        self.assertEqual(same.headers.get("Authorization"),
                         "Bearer SECRET")

    def test_thumbnail_host_list_narrow(self):
        ok = ("https://lh3.googleusercontent.com/thumb",
              "https://abc.files.1drv.com/thumb",
              "https://pelda-my.sharepoint.com/thumb",
              "https://westeurope1-mediap.svc.ms/transform/thumb")
        bad = ("https://login.microsoft.com/thumb",
               "https://onedrive.live.com/thumb",
               "https://tenant.sharepoint.com/thumb",
               "https://res.office.net/thumb",
               "https://svc.ms/thumb",
               "https://evil.svc.ms/thumb",
               "http://lh3.googleusercontent.com/thumb",
               "https://evil.example/thumb")
        for url in ok:
            self.assertTrue(
                acc.AccountManager._is_thumbnail_url(url), url)
        for url in bad:
            self.assertFalse(
                acc.AccountManager._is_thumbnail_url(url), url)

    def test_thumbnail_redirect_rechecked_and_fetch_refuses(self):
        mgr, _a = self.manager("drive", None)
        handler = mgr._thumbnail_redirect_handler()
        req = urllib.request.Request(
            "https://lh3.googleusercontent.com/thumb", method="GET")
        with self.assertRaises(core.ZsSyncError):
            handler.redirect_request(
                req, None, 302, "Found", {},
                "https://evil.example/track")
        called = []
        mgr.http_bytes = lambda url: called.append(url) or b""
        self.assertIsNone(mgr._fetch_thumbnail_bytes(
            "https://tenant.sharepoint.com/thumb"))
        self.assertEqual(called, [])


class TestRevoke(Base):
    """Audit 13."""

    def test_drive_revoke_delete_failure_no_false_success(self):
        fake = DriveFake([
            {"id": "any1", "type": "anyone", "role": "reader"}])
        fake.fail_delete = 403
        mgr, account = self.manager("drive", fake)
        with self.assertRaises(core.ZsSyncError):
            mgr.revoke_share_link(account, "a.pdf")
        self.assertEqual(fake.anyone_roles(), ["reader"])

    def test_onedrive_revoke_links_and_invited_signal(self):
        fake = OneDriveFake([
            {"id": "lp1", "link": {"type": "view",
                                   "scope": "anonymous",
                                   "webUrl": "https://1drv.ms/a"}},
            {"id": "lp2", "link": {"type": "view",
                                   "scope": "organization",
                                   "webUrl": "https://1drv.ms/b"}},
            {"id": "u1", "roles": ["read"],
             "grantedTo": {"user": {"email": "a@pelda.hu"}}}])
        mgr, account = self.manager("onedrive", fake)
        result = mgr.revoke_share_link(account, "a.pdf")
        self.assertTrue(result["revoked"])
        self.assertEqual(result["invited_remaining"], 1)
        self.assertEqual(result["message_key"],
                         "share_revoked_invited_remain")
        self.assertIn("megmaradt", result["message"]["hu"])
        self.assertIn("keep their access", result["message"]["en"])
        self.assertEqual([p["id"] for p in fake.perms], ["u1"])

    def test_box_revoke_status_checked_and_verified(self):
        fake = BoxFake(shared_link={"access": "open",
                                    "url": "https://app.box.com/s/x"},
                       collaborations=[{"id": "c1"}])
        mgr, account = self.manager("box", fake)
        result = mgr.revoke_share_link(account, "a.pdf")
        self.assertIsNone(fake.shared_link)
        self.assertEqual(result["invited_remaining"], 1)
        fake2 = BoxFake(shared_link={"access": "open",
                                     "url": "https://app.box.com/s/x"})
        fake2.fail_put = 500
        mgr2, account2 = self.manager("box", fake2, aid="box-2")
        with self.assertRaises(core.ZsSyncError):
            mgr2.revoke_share_link(account2, "a.pdf")

    def test_revoke_without_token_honest_no_unlink_fallback(self):
        mgr, account = self.manager("drive", None, token=False)
        with self.assertRaises(core.ZsSyncError):
            mgr.revoke_share_link(account, "a.pdf")
        self.assertFalse(any(c[1:2] == ["link"]
                             for c, _i, _e in self.runner.calls))


class TestDefaultsAndRoot(Base):
    """Audit 25."""

    def test_default_mode_restricted_everywhere(self):
        sig = inspect.signature(acc.AccountManager.share_link)
        self.assertEqual(sig.parameters["mode"].default, "restricted")
        for provider in ("drive", "onedrive", "box"):
            self.assertEqual(
                acc.AccountManager.share_capabilities(provider)
                ["default_mode"], "restricted")

    def test_share_link_default_actually_restricted(self):
        fake = DriveFake([
            {"id": "any1", "type": "anyone", "role": "writer"}])
        mgr, account = self.manager("drive", fake)
        mgr.share_link(account, "Docs/a.pdf")  # no mode given
        self.assertEqual(fake.anyone_roles(), [])

    def test_root_share_needs_explicit_confirmation(self):
        fake = DriveFake()
        mgr, account = self.manager("drive", fake)
        with self.assertRaises(core.ZsSyncError):
            mgr.share_link(account, "", "public_view")
        self.assertEqual(fake.calls, [],
                         "unconfirmed root share must do nothing")
        url = mgr.share_link(account, "", "public_view",
                             root_confirmed=True)
        self.assertTrue(url.startswith("https://"))
        self.assertEqual(fake.anyone_roles(), ["reader"])

    def test_root_invite_needs_explicit_confirmation(self):
        fake = DriveFake()
        mgr, account = self.manager("drive", fake)
        with self.assertRaises(core.ZsSyncError):
            mgr.invite_by_email(account, "", "barat@pelda.hu")
        self.assertEqual(fake.calls, [])


class TestMega(Base):
    """Audit 27."""

    def test_connect_plan_email_via_env_not_argv_params(self):
        plan = acc.connect_plan(
            "mega", "r1", user="u@example.hu",
            password="mega-pw-123", twofa="123456")
        self.assertEqual(plan["params"], {})
        self.assertEqual(plan["env"],
                         {"RCLONE_MEGA_USER": "u@example.hu"})
        self.assertEqual(plan["persist"]["user"], "u@example.hu")
        self.assertEqual(plan["obscure"], {"pass": "mega-pw-123"})
        # 2FA plain: rclone does not de-obscure it (proven below).
        self.assertEqual(plan["persist"]["2fa"], "123456")

    def test_connect_mega_secrets_and_email_never_in_argv(self):
        mgr, _a = self.manager("mega", None, token=False)
        mgr.connect_account("mega", "MEGA", user="u@example.hu",
                            password="mega-pw-123", twofa="123456")
        for cmd, _inp, _env in self.runner.calls:
            joined = " ".join(cmd)
            self.assertNotIn("u@example.hu", joined)
            self.assertNotIn("mega-pw-123", joined)
            self.assertNotIn("123456", joined)
        envs = [env for _c, _i, env in self.runner.calls if env]
        self.assertTrue(any(
            env.get("RCLONE_MEGA_USER") == "u@example.hu"
            for env in envs))
        config = self.paths.rclone_config.read_text(encoding="utf-8")
        self.assertIn("user = u@example.hu", config)
        self.assertIn("pass = obscuredvalue", config)
        self.assertIn("2fa = 123456", config)
        self.assertEqual(
            mgr.last_connect_info["mega_2fa_notice"]["message_key"],
            "mega_2fa_plain_storage")

    @unittest.skipUnless((ROOT / "vendor" / "rclone" / "rclone")
                         .exists(), "bundled rclone unavailable")
    def test_real_rclone_2fa_not_obscured_env_user_works(self):
        """Proof with the bundled rclone v1.76.1 (audit 27).

        --mega-pass is marked obscured, --mega-2fa is not, so an
        obscured 2FA value would be sent as-is and break sign-in.
        Env-only user: config create succeeds, writes no user, so
        persisting it afterwards is required (and sufficient).
        """
        rclone = str(ROOT / "vendor" / "rclone" / "rclone")
        help_text = subprocess.run(
            [rclone, "help", "backend", "mega"],
            capture_output=True, text=True, timeout=30).stdout
        pass_section = help_text.split("--mega-pass")[1] \
            .split("####")[0]
        twofa_section = help_text.split("--mega-2fa")[1] \
            .split("####")[0]
        self.assertIn("must be obscured", pass_section)
        self.assertNotIn("obscured", twofa_section)
        config = self.root / "probe.conf"
        env = dict(os.environ,
                   RCLONE_MEGA_USER="probe@example.invalid")
        res = subprocess.run(
            [rclone, "config", "create", "probe-mega", "mega",
             "--non-interactive", "--config", str(config)],
            capture_output=True, text=True, timeout=30, env=env)
        self.assertEqual(res.returncode, 0, res.stderr)
        text = config.read_text(encoding="utf-8")
        self.assertIn("type = mega", text)
        self.assertNotIn("probe@example.invalid", text)


class TestDisconnectCache(Base):
    """Audit 28."""

    def test_disconnect_clears_only_that_account(self):
        mgr, account = self.manager("drive", None, token=False)
        other = self.account("box", "box-9")
        mgr.store.add(account)
        mgr.store.add(other)
        self.paths.rclone_config.write_text(
            f"[{account.remote}]\ntype = drive\n"
            f"[{other.remote}]\ntype = box\n", encoding="utf-8")
        mgr._share_cache_put(account, "a.pdf", "public_view",
                             "https://example.com/a")
        mgr._share_cache_put(other, "b.pdf", "public_view",
                             "https://example.com/b")
        mgr.disconnect_account(account.id)
        cache = mgr._share_cache()
        self.assertFalse(any(k.startswith(f"{account.id}|")
                             for k in cache))
        self.assertTrue(any(k.startswith(f"{other.id}|")
                            for k in cache))
        info = mgr.last_disconnect_info
        self.assertTrue(info["had_cached_share_links"])
        self.assertTrue(info["share_links_may_remain_at_provider"])
        self.assertIn("élhetnek", info["message"]["hu"])
        self.assertIn("may still live", info["message"]["en"])
        # Last account's links gone -> cache file itself deleted.
        mgr._share_cache_clear_account(other.id)
        self.assertFalse(
            (self.paths.config_dir / "share-links.json").exists())


class TestCryptTexts(Base):
    """Audit 20."""

    def test_bilingual_obscured_and_recovery_texts(self):
        for key, entry in acc.ACCOUNT_MESSAGES.items():
            self.assertTrue(entry.get("hu"), key)
            self.assertTrue(entry.get("en"), key)
            self.assertNotEqual(entry["hu"], entry["en"], key)
        obscured = acc.ACCOUNT_MESSAGES["crypt_obscured_storage"]
        self.assertIn("obscured", obscured["hu"])
        self.assertIn("visszafejthető", obscured["hu"])
        self.assertIn("reversible", obscured["en"])
        limit = acc.ACCOUNT_MESSAGES["crypt_recovery_limit"]
        self.assertIn("standard", limit["hu"])
        self.assertIn("könyvtárnév", limit["hu"])
        self.assertIn("directory-name", limit["en"])

    def test_crypt_plan_standard_settings_obscured_passwords(self):
        plan = acc.connect_plan(
            "crypt", "r1", password="longenough",
            password2="saltpw", base_remote="base1")
        self.assertEqual(plan["params"]["filename_encryption"],
                         "standard")
        self.assertEqual(plan["params"]["directory_name_encryption"],
                         "true")
        self.assertEqual(plan["obscure"],
                         {"password": "longenough",
                          "password2": "saltpw"})


class TestRemoteOverlap(Base):
    """Audit 14 (helper for the sync-folder check in zssync_sync)."""

    def test_same_account_and_root_overlap(self):
        a = self.account("drive", "drive-1")
        self.assertTrue(acc.accounts_remote_overlap(
            a, "Docs", a, "Docs/Sub", [a]))
        self.assertTrue(acc.accounts_remote_overlap(
            a, "", a, "Anything", [a]))
        self.assertFalse(acc.accounts_remote_overlap(
            a, "Docs", a, "Photos", [a]))

    def test_crypt_view_overlaps_base_vault(self):
        base = self.account("drive", "drive-1")
        crypt = self.account(
            "crypt", "crypt-1", base_account_id=base.id,
            vault_path="ZsSyncVault")
        self.assertTrue(acc.accounts_remote_overlap(
            crypt, "Docs", base, "ZsSyncVault", [base, crypt]))
        self.assertTrue(acc.accounts_remote_overlap(
            crypt, "", base, "ZsSyncVault/Docs", [base, crypt]))
        self.assertFalse(acc.accounts_remote_overlap(
            crypt, "Docs", base, "Photos", [base, crypt]))

    def test_same_onedrive_email_two_accounts(self):
        a = self.account("onedrive", "od-1",
                         drive_email="U@Pelda.hu")
        b = self.account("onedrive", "od-2",
                         drive_email="u@pelda.hu")
        self.assertTrue(acc.accounts_remote_overlap(
            a, "Docs", b, "Docs/Sub", [a, b]))

    def test_unknown_identity_not_claimed(self):
        # Drive/Box/MEGA store no identity: same cloud account
        # twice cannot be recognised -- helper must not guess.
        a = self.account("drive", "drive-1")
        b = self.account("drive", "drive-2")
        self.assertFalse(acc.accounts_remote_overlap(
            a, "Docs", b, "Docs", [a, b]))


if __name__ == "__main__":
    unittest.main()
