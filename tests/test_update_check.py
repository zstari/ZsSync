"""1.0.0 update notification backend: no network, fake fetcher only."""
import json
import unittest
import urllib.error
import urllib.request

import zssync_update as upd

NOW = 1_800_000_000.0
DAY = upd.CHECK_INTERVAL_SECONDS
GOOD_URL = "https://github.com/zstari/ZsSync/releases/tag/v1.0.0"


def release_body(tag="v1.0.0", url=GOOD_URL):
    return json.dumps({"tag_name": tag, "html_url": url}).encode()


class FakeFetcher:
    """Records calls; returns a canned (status, body) or raises."""

    def __init__(self, status=200, body=None, exc=None):
        self.status = status
        self.body = release_body() if body is None else body
        self.exc = exc
        self.calls = []

    def __call__(self, url, headers, timeout, max_bytes):
        self.calls.append((url, dict(headers), timeout, max_bytes))
        if self.exc is not None:
            raise self.exc
        return self.status, self.body


class VersionTest(unittest.TestCase):
    def test_numeric_not_lexicographic(self):
        self.assertGreater(upd.compare_versions("0.5.10", "0.5.9"), 0)
        self.assertLess(upd.compare_versions("0.5.9", "0.5.10"), 0)
        self.assertGreater(upd.compare("1.0.0", "0.9.9"), 0)
        # The 1.0.0 release must be seen as newer than 0.5.10.
        self.assertGreater(upd.compare_versions("1.0.0", "0.5.10"), 0)
        self.assertGreater(upd.compare_versions("v1.0.0", "0.5.10"), 0)
        self.assertLess(upd.compare_versions("0.5.10", "1.0.0"), 0)

    def test_v_prefix_and_padding(self):
        self.assertEqual(upd.parse_version("v1.0.0"), (1, 0, 0))
        self.assertEqual(upd.parse_version("V1.0"), (1, 0, 0))
        self.assertEqual(upd.compare_versions("v1.0", "1.0.0"), 0)
        self.assertEqual(upd.format_version((1, 0, 0)), "1.0.0")

    def test_invalid_versions_rejected(self):
        for bad in ("", None, "abc", "1.0.x", "1.0.0-beta", "1..2",
                    "v", "1.0.0.0.1", "-1.0.0", "1.0.0; rm"):
            with self.assertRaises(ValueError, msg=repr(bad)):
                upd.parse_version(bad)


class CheckTest(unittest.TestCase):
    def check(self, fetcher, current="0.5.10", **kw):
        kw.setdefault("now", NOW)
        return upd.check_for_update(current, fetcher=fetcher, **kw)

    def test_update_available(self):
        fake = FakeFetcher()
        res = self.check(fake)
        self.assertEqual(res["status"], "update_available")
        self.assertEqual(res["latest_version"], "1.0.0")
        self.assertEqual(res["current_version"], "0.5.10")
        self.assertEqual(res["release_url"], GOOD_URL)
        self.assertEqual(res["checked_at"], NOW)
        self.assertIsNone(res["error"])
        self.assertEqual(res["message_key"], "update_available")
        # Exactly one GET to the fixed endpoint, telemetry-free.
        self.assertEqual(len(fake.calls), 1)
        url, headers, timeout, max_bytes = fake.calls[0]
        self.assertEqual(url, upd.LATEST_RELEASE_API_URL)
        self.assertEqual(headers["User-Agent"], "ZsSync/0.5.10")
        self.assertNotIn("Authorization", headers)
        self.assertEqual(timeout, upd.REQUEST_TIMEOUT_SECONDS)
        self.assertEqual(max_bytes, upd.MAX_RESPONSE_BYTES)

    def test_up_to_date_equal_and_older_latest(self):
        for tag in ("v0.5.10", "v0.5.9"):
            res = self.check(FakeFetcher(body=release_body(tag)))
            self.assertEqual(res["status"], "up_to_date", tag)
            self.assertEqual(res["message_key"], "update_up_to_date")

    def test_network_error_and_timeout_never_raise(self):
        cases = [
            (urllib.error.URLError("no route"), "network_error"),
            (OSError("boom"), "network_error"),
            (TimeoutError("slow"), "timeout"),
            (RuntimeError("fetcher bug"), "network_error"),
        ]
        for exc, code in cases:
            res = self.check(FakeFetcher(exc=exc))
            self.assertEqual(res["status"], "error", exc)
            self.assertEqual(res["error"], code, exc)
            self.assertIsNone(res["latest_version"])
            self.assertIsNone(res["release_url"])
            # A failed attempt still counts for the daily limit.
            self.assertEqual(res["checked_at"], NOW)

    def test_http_error_status(self):
        res = self.check(FakeFetcher(status=403, body=b"rate limited"))
        self.assertEqual((res["status"], res["error"], res["http_status"]),
                         ("error", "http_error", 403))

    def test_bad_json_and_bad_shape(self):
        for body, code in [
                (b"not json{", "invalid_json"),
                (b"\xff\xfe{}", "invalid_json"),
                (b"[1, 2]", "invalid_response"),
                (b"{}", "invalid_version"),
                (release_body(tag="nightly"), "invalid_version")]:
            res = self.check(FakeFetcher(body=body))
            self.assertEqual((res["status"], res["error"]),
                             ("error", code), body)

    def test_oversized_response_rejected(self):
        big = b"x" * (upd.MAX_RESPONSE_BYTES + 1)
        res = self.check(FakeFetcher(body=big))
        self.assertEqual((res["status"], res["error"]),
                         ("error", "response_too_large"))

    def test_untrusted_release_url_never_echoed(self):
        for url in ("https://evil.example/zstari/ZsSync/releases",
                    "http://github.com/zstari/ZsSync/releases/tag/v1.0.0",
                    "https://github.com/someone-else/ZsSync/releases",
                    "https://github.com/zstari/ZsSyncEvil/releases",
                    "https://user:pw@github.com/zstari/ZsSync/releases",
                    "https://github.com:8443/zstari/ZsSync/releases",
                    "javascript:alert(1)", "", None):
            res = self.check(FakeFetcher(body=release_body(url=url)))
            self.assertEqual(res["status"], "update_available", url)
            self.assertEqual(res["release_url"], upd.RELEASES_PAGE_URL,
                             url)

    def test_disabled_makes_no_request(self):
        fake = FakeFetcher()
        res = self.check(fake, enabled=False, last_check_ts=NOW - DAY)
        self.assertEqual(res["status"], "disabled")
        self.assertEqual(fake.calls, [])
        # checked_at echoes the old value: safe to persist blindly.
        self.assertEqual(res["checked_at"], NOW - DAY)

    def test_daily_throttle(self):
        fake = FakeFetcher()
        res = self.check(fake, last_check_ts=NOW - 3600)
        self.assertEqual(res["status"], "throttled")
        self.assertEqual(fake.calls, [])
        self.assertEqual(res["checked_at"], NOW - 3600)
        # Exactly 24 h later the automatic check runs again.
        res = self.check(fake, last_check_ts=NOW - DAY)
        self.assertEqual(res["status"], "update_available")
        self.assertEqual(len(fake.calls), 1)
        # Never checked (None / settings default 0.0): runs.
        for last in (None, 0.0):
            res = self.check(FakeFetcher(), last_check_ts=last)
            self.assertEqual(res["status"], "update_available")
        # Clock moved backwards: stay quiet, do not check early.
        res = self.check(FakeFetcher(), last_check_ts=NOW + 3600)
        self.assertEqual(res["status"], "throttled")

    def test_force_bypasses_throttle_and_disabled(self):
        # Manual check inside the 24 h window.
        fake = FakeFetcher()
        res = self.check(fake, last_check_ts=NOW - 60, force=True)
        self.assertEqual(res["status"], "update_available")
        self.assertEqual(len(fake.calls), 1)
        # Manual check while the automatic check is switched off:
        # the button press is the consent for this one request.
        fake = FakeFetcher()
        res = self.check(fake, enabled=False, force=True)
        self.assertEqual(res["status"], "update_available")
        self.assertEqual(len(fake.calls), 1)

    def test_invalid_current_version_no_request(self):
        fake = FakeFetcher()
        res = self.check(fake, current="not-a-version")
        self.assertEqual((res["status"], res["error"]),
                         ("error", "invalid_current_version"))
        self.assertEqual(fake.calls, [])


class UrlGuardTest(unittest.TestCase):
    def test_api_url_allowlist(self):
        self.assertTrue(upd.is_allowed_api_url(upd.LATEST_RELEASE_API_URL))
        for url in ("http://api.github.com/repos/zstari/ZsSync",
                    "https://evil.example/repos/zstari/ZsSync",
                    "https://api.github.com.evil.example/x",
                    "https://user:pw@api.github.com/x",
                    "https://api.github.com:8443/x",
                    "", None):
            self.assertFalse(upd.is_allowed_api_url(url), url)

    def test_release_url_allowlist(self):
        self.assertTrue(upd.is_allowed_release_url(GOOD_URL))
        self.assertTrue(upd.is_allowed_release_url(upd.RELEASES_PAGE_URL))
        self.assertFalse(upd.is_allowed_release_url(
            "https://github.com/zstari/ZsSync"))  # no trailing path

    def test_redirect_handler_pins_host(self):
        handler = upd._redirect_handler()
        req = urllib.request.Request(upd.LATEST_RELEASE_API_URL)
        with self.assertRaises(upd._UpdateError):
            handler.redirect_request(
                req, None, 302, "Found", {},
                "https://evil.example/steal")
        with self.assertRaises(upd._UpdateError):
            handler.redirect_request(
                req, None, 302, "Found", {},
                "http://api.github.com/downgrade")
        # Same-host redirect is followed.
        new = handler.redirect_request(
            req, None, 301, "Moved", {},
            "https://api.github.com/repositories/1/releases/latest")
        self.assertIsNotNone(new)

    def test_read_capped(self):
        class Resp:
            headers = {}
            def __init__(self, body):
                self.body = body
            def read(self, n):
                return self.body[:n]
        self.assertEqual(upd._read_capped(Resp(b"ok"), 10), b"ok")
        with self.assertRaises(upd._UpdateError):
            upd._read_capped(Resp(b"x" * 11), 10)
        resp = Resp(b"ok")
        resp.headers = {"Content-Length": "999999"}
        with self.assertRaises(upd._UpdateError):
            upd._read_capped(resp, 10)


class MessagesTest(unittest.TestCase):
    def test_hu_en_keys_match_and_format(self):
        self.assertEqual(set(upd.MESSAGES["hu"]), set(upd.MESSAGES["en"]))
        for key in ("update_available", "update_up_to_date",
                    "update_check_failed", "update_checking",
                    "btn_check_update", "set_update_check",
                    "set_hint_update_check", "update_open_release"):
            self.assertIn(key, upd.MESSAGES["hu"])
            self.assertIn(key, upd.MESSAGES["en"])
        self.assertIn("1.0.0", upd.tr(
            "hu", "update_available", version="1.0.0", current="0.5.10"))
        self.assertIn("1.0.0", upd.tr(
            "en", "update_available", version="1.0.0", current="0.5.10"))
        self.assertEqual(upd.tr("xx", "btn_check_update"),
                         upd.MESSAGES["en"]["btn_check_update"])


if __name__ == "__main__":
    unittest.main()
