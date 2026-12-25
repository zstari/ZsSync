"""1.1.2 interface refresh (item 58): sidebar, account cards,
Files columns, light/dark theme. Static checks always run; live
widget checks run only where PyQt6 is available (the VM has no
libEGL, so there the look is proven on the target machine)."""
import os
import sys
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))
APP_SRC = (PROJECT / "zssync_app.py").read_text(encoding="utf-8")
CORE_SRC = (PROJECT / "zssync_core.py").read_text(encoding="utf-8")

try:
    from PyQt6.QtWidgets import QApplication  # noqa: F401
    HAS_PYQT = True
except Exception:
    HAS_PYQT = False


class StaticRefreshTests(unittest.TestCase):
    def test_version(self):
        import zssync_core as core
        self.assertEqual(core.__version__, "1.2.3")

    def test_sidebar_and_header(self):
        for needle in ('setObjectName("sidebar")', "self.nav_list",
                       "self.logo_label", '"app_subtitle"',
                       "self.tabs.tabBar().hide()",
                       "nav_list.currentRowChanged"):
            self.assertIn(needle, APP_SRC)

    def test_account_cards_real_data_only(self):
        for needle in ("def _account_card", "provider_qicon",
                       "QProgressBar", '"storage_percent_used"',
                       '"card_last_sync"', "def _add_service_card",
                       '"add_service_hint"'):
            self.assertIn(needle, APP_SRC)
        # No invented provider/button from the mockup.
        self.assertNotIn("Dropbox", APP_SRC)
        self.assertNotIn("Új feltöltés", APP_SRC)

    def test_files_columns_and_pinned_state(self):
        self.assertIn('"files_state_pinned"', APP_SRC)
        self.assertIn("PinStore(paths).pins(acc.id)", APP_SRC)
        headers = APP_SRC.index('"files_col_name"')
        order = [APP_SRC.index(k, headers) for k in (
            '"files_col_state"', '"files_col_size"',
            '"files_col_modified"')]
        self.assertEqual(order, sorted(order))

    def test_theme_follows_system(self):
        self.assertIn("def is_dark_theme", APP_SRC)
        self.assertIn("def build_stylesheet", APP_SRC)
        self.assertIn("build_stylesheet(dark, base_pt", APP_SRC)
        self.assertIn("is_dark_theme()", APP_SRC)

    def test_no_overlap_or_hscroll_item59(self):
        # Card items carry no drawn text/icon behind the card widget.
        self.assertIn('item = QListWidgetItem("")', APP_SRC)
        self.assertIn('add_item = QListWidgetItem("")', APP_SRC)
        self.assertIn("UserRole + 3", APP_SRC)
        self.assertNotIn("item.setIcon(provider_qicon(acc.provider))",
                         APP_SRC)
        # No horizontal scrolling on cards, settings, bottom status.
        self.assertGreaterEqual(
            APP_SRC.count("ScrollBarAlwaysOff"), 4)
        self.assertIn('setObjectName("cards")', APP_SRC)
        self.assertIn("QListWidget.ResizeMode.Adjust", APP_SRC)
        self.assertIn("QSize(0, card.sizeHint().height())", APP_SRC)

    def test_contrast_and_settings_groups_item59(self):
        self.assertIn("QGroupBox {{", APP_SRC)
        self.assertIn("QGroupBox::title", APP_SRC)
        self.assertIn("layout.setSpacing(18)", APP_SRC)
        self.assertIn("form.setVerticalSpacing(10)", APP_SRC)
        # Sidebar subtitle wraps and can shrink.
        self.assertIn("self.subtitle_label.setWordWrap(True)", APP_SRC)

    def test_theme_switch_and_thumbnailer_caps(self):
        for key in ("set_theme", "theme_auto", "theme_light",
                    "theme_dark", "set_hint_theme"):
            self.assertGreaterEqual(APP_SRC.count(f'"{key}"'), 2, key)
        self.assertIn("def apply_theme", APP_SRC)
        self.assertIn("theme=self.theme.currentData()", APP_SRC)
        # Thumbnailer helper: image-only, size/time caps, magic check.
        self.assertIn("MAX_BYTES = 2 * 1024 * 1024", APP_SRC)
        self.assertIn("signal.alarm(25)", APP_SRC)
        self.assertIn("IMAGE_EXTS", APP_SRC)
        self.assertIn("_is_image(data)", APP_SRC)

    def test_new_texts_both_languages(self):
        for key in ("app_subtitle", "accounts_heading",
                    "accounts_subheading", "accounts_search",
                    "add_service", "add_service_hint",
                    "storage_percent_used", "card_last_sync",
                    "card_never_synced", "card_mounted",
                    "card_not_mounted", "files_state_pinned",
                    "files_state_synced"):
            self.assertGreaterEqual(APP_SRC.count(f'"{key}"'), 2, key)


@unittest.skipUnless(HAS_PYQT, "PyQt6 not available")
class LiveRefreshTests(unittest.TestCase):
    def test_stylesheet_light_and_dark_differ(self):
        import zssync_app as app_mod
        light = app_mod.build_stylesheet(False)
        dark = app_mod.build_stylesheet(True)
        self.assertNotEqual(light, dark)
        self.assertIn("#sidebar", light)
        self.assertIn("#card", dark)


if __name__ == "__main__":
    unittest.main()


class PremiumPolishTests(unittest.TestCase):
    """1.1.2: premium polish, no cramped columns, readable footer."""

    def test_app_wide_theme_and_palette(self):
        self.assertIn("app.setStyleSheet(sheet)", APP_SRC)
        self.assertIn("app.setPalette(palette)", APP_SRC)
        self.assertIn("QScrollArea > QWidget > QWidget", APP_SRC)
        self.assertIn("QFrame#footer", APP_SRC)
        self.assertIn("QFrame#toolbar", APP_SRC)

    def test_groupbox_title_not_clipped(self):
        self.assertIn("subcontrol-origin: border", APP_SRC)
        self.assertIn("margin-top: 20px", APP_SRC)

    def test_action_toolbar_replaces_side_column(self):
        self.assertIn("def _action_toolbar", APP_SRC)
        self.assertIn("self._action_toolbar([", APP_SRC)
        self.assertNotIn("layout.addWidget(self._button_column([",
                         APP_SRC)

    def test_version_112(self):
        self.assertIn('__version__ = "1.2.3"', CORE_SRC)
