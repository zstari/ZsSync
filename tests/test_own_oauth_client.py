#!/usr/bin/env python3
"""0.5.4 regressions: own OAuth client must actually reach rclone.

Root cause (proven on the target machine + VM, 2026-12-23): the own
client_id/secret travelled as RCLONE_CONFIG_<REMOTE>_* environment
variables, but ZsSync remote names contain hyphens
(zssync-drive-<id>) and rclone does not recognise the per-remote
variable for such names -- it silently fell back to the shared
client and Google rate-limited the sign-in. Backend-level variables
(RCLONE_DRIVE_CLIENT_ID etc.) work; these tests prove it with the
real bundled rclone, hyphenated remote names and fake credentials,
for drive/onedrive/box, plus the MEGA/crypt config-write paths and
inherited-environment sanitisation (targeted audit).
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import zssync_core as core  # noqa: E402
import zssync_accounts as acc  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
RCLONE = ROOT / "vendor" / "rclone" / "rclone"
HAS_RCLONE = RCLONE.is_file() and os.access(RCLONE, os.X_OK)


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


class TestConnectPlanEnv(unittest.TestCase):
    def test_backend_level_env_for_all_oauth_providers(self):
        for provider, backend in (("drive", "DRIVE"),
                                  ("onedrive", "ONEDRIVE"),
                                  ("box", "BOX")):
            plan = acc.connect_plan(
                provider, f"zssync-{provider}-test1",
                client_id="fake-id", client_secret="fake-secret")
            self.assertEqual(
                plan["env"],
                {f"RCLONE_{backend}_CLIENT_ID": "fake-id",
                 f"RCLONE_{backend}_CLIENT_SECRET": "fake-secret"},
                provider)
            self.assertFalse(
                any(k.startswith("RCLONE_CONFIG_") for k in plan["env"]))
            self.assertEqual(plan["persist"]["client_id"], "fake-id")
            self.assertNotIn("fake-secret", str(plan["params"]))

    def test_empty_fields_no_env(self):
        for provider in ("drive", "onedrive", "box"):
            plan = acc.connect_plan(provider, f"zssync-{provider}-test1")
            self.assertEqual(plan["env"], {}, provider)
            self.assertEqual(plan["persist"], {}, provider)

    def test_sanitized_env_drops_inherited_rclone_options(self):
        base = {"PATH": "/usr/bin", "HOME": "/home/x",
                "RCLONE_CONFIG": "/tmp/evil.conf",
                "RCLONE_CONFIG_ZSSYNC_DRIVE_X_CLIENT_ID": "evil",
                "RCLONE_DRIVE_CLIENT_ID": "inherited",
                "RCLONE_DRIVE_TOKEN": "inherited",
                "RCLONE_ONEDRIVE_CLIENT_SECRET": "inherited",
                "RCLONE_BOX_TOKEN": "inherited",
                "RCLONE_MEGA_PASS": "inherited",
                "RCLONE_CRYPT_PASSWORD": "inherited",
                "RCLONE_BWLIMIT": "1M"}
        env = core.sanitized_rclone_env(base=base)
        self.assertEqual(env["PATH"], "/usr/bin")
        self.assertNotIn("RCLONE_BWLIMIT", env)  # audit 12: all RCLONE_* dropped
        for key in base:
            if key not in ("PATH", "HOME"):
                self.assertNotIn(key, env)
        env = core.sanitized_rclone_env(
            {"RCLONE_DRIVE_CLIENT_ID": "own"}, base=base)
        self.assertEqual(env["RCLONE_DRIVE_CLIENT_ID"], "own")

    def test_client_mode_strings_bilingual(self):
        for lang in ("hu", "en"):
            for key in ("wizard_client_own", "wizard_client_shared"):
                self.assertTrue(core.tr(lang, key).strip(), (lang, key))
        self.assertNotEqual(core.tr("hu", "wizard_client_own"),
                            core.tr("en", "wizard_client_own"))

    def test_connect_log_states_own_client(self):
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td))
            mgr = acc.AccountManager(
                paths, core.Settings(language="en"),
                runner=lambda *a, **k: core.Result(0, "", ""),
                which=lambda name: "/bin/true")
            mgr._run_connect = lambda *a, **k: {}
            mgr._finish_new_account = lambda account, icon_file=None: account
            with self.assertLogs("zssync", level="INFO") as logs:
                mgr.connect_account(
                    "drive", "Google Drive", client_id="fake-id",
                    client_secret="fake-secret")
            joined = "\n".join(logs.output)
            self.assertIn("own client_id: True", joined)
            self.assertNotIn("fake-secret", joined)
            self.assertNotIn("fake-id", joined)


@unittest.skipUnless(HAS_RCLONE, "bundled rclone missing")
class TestRealRcloneOwnClient(unittest.TestCase):
    """Real bundled rclone, hyphenated remotes, fake credentials."""

    def _first_question(self, td, provider, plan_env, extra_env=None):
        cfg = Path(td) / "rclone.conf"
        backend = acc.PROVIDERS[provider]["backend"]
        plan = acc.connect_plan(provider, f"zssync-{provider}-test1",
                                **plan_env)
        env = core.sanitized_rclone_env(plan["env"])
        env.update(extra_env or {})
        cmd = [str(RCLONE), "config", "create",
               f"zssync-{provider}-test1", backend]
        cmd += [f"{k}={v}" for k, v in plan["params"].items()]
        cmd += ["--non-interactive", "--config", str(cfg)]
        res = subprocess.run(cmd, env=env, capture_output=True,
                             text=True, timeout=30)
        data = json.loads(res.stdout[res.stdout.find("{"):])
        return data, plan, cfg

    def test_own_client_skips_shared_question_all_providers(self):
        for provider in ("drive", "onedrive", "box"):
            with tempfile.TemporaryDirectory() as td:
                data, _plan, _cfg = self._first_question(
                    td, provider,
                    {"client_id": f"fake-own-{provider}-id",
                     "client_secret": "fake-secret"})
                name = (data.get("Option") or {}).get("Name")
                self.assertNotEqual(name, "config_shared_client_id",
                                    provider)
                self.assertEqual(name, "config_is_local", provider)

    def test_empty_fields_drive_asks_shared_question(self):
        with tempfile.TemporaryDirectory() as td:
            data, _plan, _cfg = self._first_question(td, "drive", {})
            self.assertEqual((data.get("Option") or {}).get("Name"),
                             "config_shared_client_id")

    def test_inherited_env_does_not_override_empty_fields(self):
        # Through the real code path (_run_config_step with the real
        # runner): an inherited RCLONE_DRIVE_CLIENT_ID in the parent
        # environment must be stripped, so empty fields really mean
        # the shared client question.
        with tempfile.TemporaryDirectory() as td:
            paths = make_paths(Path(td))
            paths.ensure_private_dirs()
            cmd = core.build_connect_command(
                str(RCLONE), paths, "zssync-drive-test1", "drive",
                {"scope": "drive"})
            inherited = {"RCLONE_DRIVE_CLIENT_ID": "inherited-fake",
                         "RCLONE_DRIVE_CLIENT_SECRET": "inherited"}
            with mock.patch.dict(os.environ, inherited):
                res = core._run_config_step(
                    cmd, core._default_runner, 30, {}, None)
            data = json.loads(res.stdout[res.stdout.find("{"):])
            self.assertEqual((data.get("Option") or {}).get("Name"),
                             "config_shared_client_id")

    def test_browser_redirect_carries_own_client_id(self):
        # Fake xdg-open captures the local auth URL; fetching it (no
        # redirect follow) shows the provider URL with our fake
        # client_id -- proof the own client is what Google/Microsoft/
        # Box would see.
        for provider in ("drive", "onedrive", "box"):
            with tempfile.TemporaryDirectory() as td:
                td = Path(td)
                bindir = td / "bin"
                bindir.mkdir()
                opened = td / "opened.txt"
                fake = bindir / "xdg-open"
                fake.write_text(f'#!/bin/sh\necho "$@" >> {opened}\n')
                fake.chmod(0o755)
                fake_id = f"fake-own-{provider}-id"
                plan = acc.connect_plan(
                    provider, f"zssync-{provider}-test1",
                    client_id=fake_id, client_secret="fake-secret")
                env = core.sanitized_rclone_env(plan["env"])
                env["PATH"] = f"{bindir}:{env.get('PATH', '')}"
                cfg = td / "rclone.conf"
                backend = acc.PROVIDERS[provider]["backend"]
                remote = f"zssync-{provider}-test1"
                cmd = [str(RCLONE), "config", "create", remote, backend]
                cmd += [f"{k}={v}" for k, v in plan["params"].items()]
                cmd += ["--non-interactive", "--config", str(cfg)]
                res = subprocess.run(cmd, env=env, capture_output=True,
                                     text=True, timeout=30)
                data = json.loads(res.stdout[res.stdout.find("{"):])
                self.assertEqual((data.get("Option") or {}).get("Name"),
                                 "config_is_local", provider)
                cmd = [str(RCLONE), "config", "update", remote,
                       "--continue", "--state", data["State"],
                       "--result", "true"]
                cmd += [f"{k}={v}" for k, v in plan["params"].items()]
                cmd += ["--non-interactive", "--config", str(cfg)]
                proc = subprocess.Popen(
                    cmd, env=env, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE, text=True)
                try:
                    url = ""
                    for _ in range(100):
                        if opened.exists() and opened.read_text().strip():
                            url = opened.read_text().strip().splitlines()[-1]
                            break
                        try:
                            proc.wait(timeout=0.1)
                            break
                        except subprocess.TimeoutExpired:
                            pass
                    self.assertTrue(url, f"{provider}: browser not opened")
                    opener = urllib.request.build_opener(
                        _NoRedirect())
                    try:
                        resp = opener.open(url, timeout=5)
                        loc = resp.headers.get("Location", "")
                        body = resp.read().decode("utf-8", "replace")
                    except urllib.error.HTTPError as exc:
                        loc = exc.headers.get("Location", "")
                        body = exc.read().decode("utf-8", "replace")
                    match = re.search(r"client_id=([^&\"' ]+)", loc + body)
                    self.assertIsNotNone(match, provider)
                    self.assertEqual(match.group(1), fake_id, provider)
                finally:
                    proc.kill()
                    proc.communicate(timeout=10)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


@unittest.skipUnless(HAS_RCLONE, "bundled rclone missing")
class TestRealRcloneConfigWrites(unittest.TestCase):
    """Audit: config-file writes (persist/obscure) with hyphen names."""

    def _run(self, cmd, timeout=30):
        return subprocess.run(
            cmd, env=core.sanitized_rclone_env(),
            capture_output=True, text=True, timeout=timeout)

    def test_persisted_client_id_secret_read_by_rclone(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "rclone.conf"
            res = self._run([str(RCLONE), "config", "create",
                             "zssync-drive-test1", "drive", "scope=drive",
                             "--non-interactive", "--config", str(cfg)])
            self.assertEqual(res.returncode, 0, res.stderr)
            core.set_remote_options(cfg, "zssync-drive-test1", {
                "client_id": "fake-own-drive-id",
                "client_secret": "fake-secret"})
            res = self._run([str(RCLONE), "config", "show",
                             "zssync-drive-test1", "--config", str(cfg)])
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("client_id = fake-own-drive-id", res.stdout)
            self.assertIn("client_secret = fake-secret", res.stdout)
            self.assertEqual(oct(cfg.stat().st_mode & 0o777), "0o600")

    def test_mega_pass_and_2fa_persisted_and_read(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "rclone.conf"
            plan = acc.connect_plan(
                "mega", "zssync-mega-test1", user="fake@example.com",
                password="fake-pass", twofa="123456")
            res = self._run([str(RCLONE), "config", "create",
                             "zssync-mega-test1", "mega",
                             "user=fake@example.com",
                             "--non-interactive", "--config", str(cfg)])
            self.assertEqual(res.returncode, 0, res.stderr)
            persist = dict(plan["persist"])
            for key, value in plan["obscure"].items():
                persist[key] = core.obscure_password(
                    str(RCLONE), core._default_runner, value)
            core.set_remote_options(cfg, "zssync-mega-test1", persist)
            res = self._run([str(RCLONE), "config", "show",
                             "zssync-mega-test1", "--config", str(cfg)])
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn("user = fake@example.com", res.stdout)
            self.assertIn("2fa = 123456", res.stdout)
            # rclone masks the obscured password: it recognised it.
            self.assertIn("pass = *** ENCRYPTED ***", res.stdout)
            self.assertNotIn("fake-pass", cfg.read_text())

    def test_crypt_password_and_salt_roundtrip(self):
        with tempfile.TemporaryDirectory() as td:
            td = Path(td)
            cfg = td / "rclone.conf"
            base = td / "base"
            base.mkdir()
            res = self._run([str(RCLONE), "config", "create",
                             "zssync-local-test1", "local",
                             "--non-interactive", "--config", str(cfg)])
            self.assertEqual(res.returncode, 0, res.stderr)
            plan = acc.connect_plan(
                "crypt", "zssync-crypt-test1", password="fake-crypt-pass",
                password2="fake-salt", base_remote="zssync-local-test1",
                vault_path=str(base / "vault"))
            cmd = [str(RCLONE), "config", "create",
                   "zssync-crypt-test1", "crypt"]
            cmd += [f"{k}={v}" for k, v in plan["params"].items()]
            cmd += ["--non-interactive", "--config", str(cfg)]
            res = self._run(cmd)
            self.assertEqual(res.returncode, 0, res.stderr)
            persist = {k: core.obscure_password(
                str(RCLONE), core._default_runner, v)
                for k, v in plan["obscure"].items()}
            core.set_remote_options(cfg, "zssync-crypt-test1", persist)
            (td / "hello.txt").write_text("titkos tartalom\n")
            res = self._run([str(RCLONE), "copyto", str(td / "hello.txt"),
                             "zssync-crypt-test1:hello.txt",
                             "--config", str(cfg)])
            self.assertEqual(res.returncode, 0, res.stderr)
            res = self._run([str(RCLONE), "cat",
                             "zssync-crypt-test1:hello.txt",
                             "--config", str(cfg)])
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertEqual(res.stdout.strip(), "titkos tartalom")
            # Wrong password must fail: the persisted password is the
            # one actually used.
            core.set_remote_options(cfg, "zssync-crypt-test1", {
                "password": core.obscure_password(
                    str(RCLONE), core._default_runner, "wrong-pass")})
            res = self._run([str(RCLONE), "cat",
                             "zssync-crypt-test1:hello.txt",
                             "--config", str(cfg)])
            self.assertNotEqual(res.returncode, 0)


if __name__ == "__main__":
    unittest.main()
