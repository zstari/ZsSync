"""Item 67: font size follows the system and is adjustable.

Live report (1.2.2, 2026-12-25): "betüméretet nem veszi át és nem
is állítható" -- the font size neither followed the system nor
could be set. These tests pin the system detection (both desktop
schemas, family + size + text scale), the Settings percentage
choice, and the scaled stylesheet, without needing a display for
the pure logic.
"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import zssync_core as core  # noqa: E402

APP_SRC = (ROOT / "zssync_app.py").read_text(encoding="utf-8")
CORE_SRC = (ROOT / "zssync_core.py").read_text(encoding="utf-8")

try:
    import zssync_app as app_mod
    HAVE_QT = True
except Exception:
    app_mod = None
    HAVE_QT = False


class TestSettingsFontScale(unittest.TestCase):
    def test_default_follows_system(self):
        self.assertEqual(core.Settings().font_scale_percent, 0)

    def test_valid_percentages(self):
        for value in (0, 80, 100, 120, 150):
            s = core.Settings.from_dict({"font_scale_percent": value})
            self.assertEqual(s.font_scale_percent, value)

    def test_invalid_percentages_rejected(self):
        for value in (-1, 1, 79, 151, 1000, True, "120", 120.5, None):
            with self.assertRaises(ValueError, msg=repr(value)):
                core.Settings.from_dict(
                    {"font_scale_percent": value})


@unittest.skipUnless(HAVE_QT, "PyQt6 not available")
class TestSystemFontDetection(unittest.TestCase):
    def setUp(self):
        # Font cache must never land in the real home during tests.
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self._env = mock.patch.dict(
            os.environ, {"XDG_DATA_HOME": self._tmp.name})
        self._env.start()
        self.addCleanup(self._env.stop)
        self.addCleanup(self._tmp.cleanup)

    def _gsettings(self, values):
        def fake(schema, key):
            return values.get((schema, key))
        return mock.patch.object(app_mod, "_gsettings_get", fake)

    def test_cinnamon_scale_and_font(self):
        values = {
            ("org.cinnamon.desktop.interface",
             "text-scaling-factor"): "1.2",
            ("org.cinnamon.desktop.interface",
             "font-name"): "Ubuntu 10",
        }
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ZSSYNC_FONT_SCALE", None)
            with self._gsettings(values):
                self.assertAlmostEqual(
                    app_mod.system_text_scale(), 1.2)
                self.assertEqual(app_mod.system_font(),
                                 ("Ubuntu", 10.0))
                # 11pt floor x 1.2 system scale.
                self.assertAlmostEqual(
                    app_mod.system_font_size_pt(None), 13.2)

    def test_default_in_one_schema_does_not_mask_the_other(self):
        values = {
            ("org.cinnamon.desktop.interface",
             "text-scaling-factor"): "1.0",
            ("org.gnome.desktop.interface",
             "text-scaling-factor"): "1.25",
        }
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("ZSSYNC_FONT_SCALE", None)
            with self._gsettings(values):
                self.assertAlmostEqual(
                    app_mod.system_text_scale(), 1.25)

    def test_parse_font_name(self):
        self.assertEqual(app_mod.parse_font_name("Ubuntu 11"),
                         ("Ubuntu", 11.0))
        self.assertEqual(
            app_mod.parse_font_name("Noto Sans 10.5"),
            ("Noto Sans", 10.5))
        self.assertEqual(app_mod.parse_font_name(""), (None, None))
        self.assertEqual(app_mod.parse_font_name(None), (None, None))

    def test_percentage_scales_relative_to_system(self):
        with mock.patch.object(app_mod, "system_font_size_pt",
                               return_value=13.2):
            self.assertAlmostEqual(
                app_mod.font_size_pt(None, 0), 13.2)
            self.assertAlmostEqual(
                app_mod.font_size_pt(None, 100), 13.2)
            self.assertAlmostEqual(
                app_mod.font_size_pt(None, 150), 19.8)
            self.assertAlmostEqual(
                app_mod.font_size_pt(None, 80), 10.56)
            # Out-of-range choices are clamped, never tiny/huge.
            self.assertAlmostEqual(
                app_mod.font_size_pt(None, 500), 19.8)

    def test_stylesheet_titles_scale_with_base(self):
        small = app_mod.build_stylesheet(True, 11.0)
        large = app_mod.build_stylesheet(True, 16.0)
        self.assertIn("font-size: 15.9pt", small)   # title 11 x 1.45
        self.assertIn("font-size: 23.2pt", large)   # title 16 x 1.45
        self.assertNotEqual(small, large)
        # Both themes carry the slider styling.
        for sheet in (app_mod.build_stylesheet(False, 13.2),
                      app_mod.build_stylesheet(True, 13.2)):
            self.assertIn("QSlider::handle:horizontal", sheet)


class TestFontSizeWiring(unittest.TestCase):
    def test_settings_dialog_has_slider_and_preview(self):
        for needle in ("font_follow_system", "QSlider",
                       "font_preview", "set_hint_font_size",
                       "font_scale_percent=("):
            self.assertIn(needle, APP_SRC)

    def test_applied_on_startup_and_save(self):
        self.assertIn(
            'apply_system_font(app, getattr(settings, '
            '"font_scale_percent", 0))', APP_SRC)
        self.assertIn("self.window.apply_font_size()", APP_SRC)
        self.assertIn("def apply_font_size(self):", APP_SRC)

    def test_bilingual_texts(self):
        for key in ("set_font_size", "font_follow_system",
                    "font_preview", "set_hint_font_size"):
            self.assertEqual(APP_SRC.count(f'"{key}":'), 2, key)

    def test_version(self):
        self.assertEqual(core.__version__, "1.4.0")
        self.assertIn("font_scale_percent", CORE_SRC)


if __name__ == "__main__":
    unittest.main()
