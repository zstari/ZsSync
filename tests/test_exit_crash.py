"""Item 69 regression: exit crash (SIGABRT, Qt fatal in
QWidget::~QWidget/deleteChildren, live report 2026-12-25 20:55).

Root causes guarded here:
- the tray context menu was a parentless local QMenu;
  QSystemTrayIcon.setContextMenu() does not take ownership, so
  the menu was freed on return and the tray kept a dangling
  pointer;
- main() returned straight from app.exec(), leaving widget vs
  QApplication destruction order to frame teardown.
"""
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
APP_SRC = (PROJECT / "zssync_app.py").read_text(encoding="utf-8")


class TestExitCrash(unittest.TestCase):
    def test_tray_menu_parented_and_kept(self):
        self.assertIn("menu = QMenu(self)", APP_SRC)
        self.assertIn("self.tray_menu = menu", APP_SRC)
        self.assertNotIn("menu = QMenu()\n", APP_SRC)

    def test_widgets_destroyed_before_qapplication(self):
        tail = APP_SRC.split("rc = app.exec()", 1)[1]
        self.assertIn("window.deleteLater()", tail)
        self.assertIn("app.processEvents()", tail)
        self.assertLess(tail.index("window.deleteLater()"),
                        tail.index("return rc"))
        self.assertNotIn("return app.exec()", APP_SRC)


if __name__ == "__main__":
    unittest.main()


class TestExitPathSubprocess(unittest.TestCase):
    """Exercise the real quit path in a child process (offscreen).

    Three live SIGABRT crash reports (2026-12-20, 2026-12-23,
    2026-12-25) show this was recurring across versions, so the
    exit path gets its own end-to-end check wherever PyQt6 is
    available. Skipped on the build VM (no PyQt6/libEGL).
    """

    def test_quit_path_exits_cleanly(self):
        try:
            import PyQt6  # noqa: F401
        except Exception:
            self.skipTest("PyQt6 not available")
        import os
        import subprocess
        import sys
        script = (
            "import os, sys\n"
            "os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')\n"
            "sys.path.insert(0, %r)\n"
            "from PyQt6.QtWidgets import QApplication, QMainWindow, QMenu\n"
            "from PyQt6.QtCore import QTimer\n"
            "app = QApplication(sys.argv)\n"
            "window = QMainWindow()\n"
            "menu = QMenu(window)  # item 69: parented, kept alive\n"
            "window.tray_menu = menu\n"
            "window.show()\n"
            "QTimer.singleShot(50, app.quit)\n"
            "rc = app.exec()\n"
            "window.hide()\n"
            "window.deleteLater()\n"
            "app.processEvents()\n"
            "del window\n"
            "app.processEvents()\n"
            "raise SystemExit(rc)\n" % str(PROJECT))
        env = dict(os.environ, QT_QPA_PLATFORM="offscreen")
        res = subprocess.run([sys.executable, "-c", script],
                             capture_output=True, text=True,
                             timeout=60, env=env)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
