"""1.0.0: Google own-client validation/links + new settings."""
import unittest

import zssync_core as core


class GoogleClientValidation(unittest.TestCase):
    def test_empty_pair_allowed_shared(self):
        self.assertIsNone(core.validate_google_client("", ""))
        self.assertIsNone(core.validate_google_client("  ", " "))

    def test_valid_desktop_pair(self):
        self.assertIsNone(core.validate_google_client(
            "123456789-abc123.apps.googleusercontent.com",
            "GOCSPX-1234567890abcdef"))

    def test_half_pair_refused(self):
        self.assertEqual(
            core.validate_google_client(
                "123-abc.apps.googleusercontent.com", ""),
            "err_client_pair")
        self.assertEqual(
            core.validate_google_client("", "GOCSPX-1234567890"),
            "err_client_pair")

    def test_malformed_client_id(self):
        for bad in ("rossz", "123-abc.example.com",
                    "abc.apps.googleusercontent.com",
                    "123-ABC.apps.googleusercontent.com",
                    "123-abc.apps.googleusercontent.com extra"):
            self.assertEqual(
                core.validate_google_client(bad, "GOCSPX-1234567890"),
                "err_client_id_format", bad)

    def test_malformed_secret(self):
        cid = "123-abc.apps.googleusercontent.com"
        self.assertEqual(core.validate_google_client(cid, "short"),
                         "err_client_secret_format")
        self.assertEqual(
            core.validate_google_client(cid, "has space in it ok"),
            "err_client_secret_format")

    def test_console_urls_fixed_https(self):
        self.assertEqual(
            set(core.GOOGLE_CONSOLE_URLS),
            {"project", "api", "consent", "credentials"})
        for url in core.GOOGLE_CONSOLE_URLS.values():
            self.assertTrue(
                url.startswith("https://console.cloud.google.com/"),
                url)

    def test_scope_and_justification(self):
        self.assertEqual(core.GOOGLE_DRIVE_SCOPE,
                         "https://www.googleapis.com/auth/drive")
        self.assertIn("Drive sync client", core.GOOGLE_JUSTIFICATION)
        # Help guide stays in sync with the wizard texts.
        for lang in ("hu", "en"):
            self.assertIn(core.GOOGLE_DRIVE_SCOPE,
                          core.STRINGS[lang]["oauth_guide_body"])


class NewSettings(unittest.TestCase):
    def test_defaults_on(self):
        s = core.Settings()
        self.assertTrue(s.update_check)
        self.assertTrue(s.pin_auto_refresh)
        self.assertEqual(s.last_update_check_ts, 0.0)

    def test_roundtrip_and_old_settings_compatible(self):
        old = {"language": "hu", "cache_max_gb": 2.0}
        s = core.Settings.from_dict(old)
        self.assertEqual(s.cache_max_gb, 2.0)
        self.assertTrue(s.update_check)
        s2 = core.Settings.from_dict(
            {"update_check": False, "pin_auto_refresh": False,
             "last_update_check_ts": 123.0})
        self.assertFalse(s2.update_check)
        self.assertFalse(s2.pin_auto_refresh)
        self.assertEqual(s2.last_update_check_ts, 123.0)

    def test_invalid_rejected(self):
        with self.assertRaises(ValueError):
            core.Settings.from_dict({"update_check": "yes"})
        with self.assertRaises(ValueError):
            core.Settings.from_dict({"last_update_check_ts": -1})

    def test_version_is_1_0_0(self):
        self.assertEqual(core.__version__, "1.2.5")

    def test_new_strings_bilingual(self):
        self.assertEqual(set(core.STRINGS["hu"]),
                         set(core.STRINGS["en"]))
        for key in ("set_update_check", "btn_check_update",
                    "update_available", "set_pin_auto_refresh",
                    "btn_trash_versions", "wizard_google_why",
                    "err_client_id_format",
                    "activity_kind_pin_refreshed",
                    "activity_kind_trash_restored"):
            self.assertIn(key, core.STRINGS["hu"])
            self.assertIn(key, core.STRINGS["en"])


if __name__ == "__main__":
    unittest.main()
