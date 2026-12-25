#!/usr/bin/env python3
"""Offscreen screenshots for the README (docs/zssync-*.png).

Runs with a throwaway HOME/Paths and fake account/sync data, so it never
touches the real configuration and never downloads anything:

    QT_QPA_PLATFORM=offscreen python3 tools/make_screenshots.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
# Prove readable type at 1.2 desktop text scale (0.5.2).
os.environ.setdefault("ZSSYNC_FONT_SCALE", "1.2")

PROJECT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT))

import zssync_core as core  # noqa: E402
import zssync_app as app_mod  # noqa: E402


class FakeAccountManager:
    def __init__(self, home: Path):
        self._accounts = [
            SimpleNamespace(id="drive-1", provider="drive", label="Google Drive",
                            remote="zssync-drive-1",
                            mount_point=str(home / "Google Drive"),
                            mount_path=home / "Google Drive"),
            SimpleNamespace(id="mega-1", provider="mega", label="MEGA",
                            remote="zssync-mega-1",
                            mount_point=str(home / "MEGA"),
                            mount_path=home / "MEGA"),
        ]

    def accounts(self):
        return list(self._accounts)

    def state(self, account):
        return core.State.MOUNTED if account.provider == "drive" else core.State.CONNECTED

    def share_capabilities(self, provider):
        import zssync_accounts as acc
        return acc.AccountManager.share_capabilities(provider)

    def valid_invite_email(self, email):
        import zssync_accounts as acc
        return acc.AccountManager.valid_invite_email(email)

    def about(self, account):
        if account.provider == "drive":
            return {"used": 5_400_000_000, "total": 15_000_000_000,
                    "free": 9_600_000_000}
        return None


class FakeSyncStore:
    def __init__(self, home: Path):
        self._folders = [SimpleNamespace(
            id="sync-1", local_path=str(home / "Dokumentumok"),
            account_id="drive-1", remote_path="Dokumentumok",
            excludes=list(getattr(core, "DEFAULT_EXCLUDES", [])),
            created=time.time() - 86400, last_sync=time.time() - 3600,
            last_result="ok", first_sync_done=True)]

    def list(self):
        return list(self._folders)

    def get(self, folder_id):
        return next((f for f in self._folders if f.id == folder_id), None)

    def remove(self, folder_id):
        self._folders = [f for f in self._folders if f.id != folder_id]


def main() -> int:
    from PyQt6.QtWidgets import QApplication

    docs = PROJECT / "docs"
    docs.mkdir(parents=True, exist_ok=True)
    tmp = Path(tempfile.mkdtemp(prefix="zssync-screenshots-"))
    home = tmp / "home"
    home.mkdir(parents=True)
    os.environ["HOME"] = str(home)

    paths = core.Paths(
        home=home,
        config_dir=home / ".config" / "zssync",
        data_dir=home / ".local" / "share" / "zssync",
        cache_dir=home / ".cache" / "zssync",
        mount_point=home / "Google Drive",
        bookmarks_file=home / ".config" / "gtk-3.0" / "bookmarks",
        autostart_file=home / ".config" / "autostart" / "zssync.desktop",
    )
    paths.ensure_private_dirs()
    settings = core.Settings(language="hu")
    settings.notifications = True
    settings.excludes = list(getattr(core, "DEFAULT_EXCLUDES",
                                     ["node_modules/**", "*.tmp"]))
    settings.wizard_done = True

    # Fake activity entries (read back through the app's activity reader).
    activity_file = getattr(paths, "activity_file", None) or (
        paths.config_dir / "activity.jsonl")
    activity_file.parent.mkdir(parents=True, exist_ok=True)
    now = time.time()
    # Chronological in the file; the reader returns newest first.
    entries = [
        {"ts": now - 86400, "kind": "connect", "detail": "Google Drive csatlakoztatva",
         "account_id": "drive-1"},
        {"ts": now - 7200, "kind": "mount", "detail": "Google Drive csatolva",
         "account_id": "drive-1"},
        {"ts": now - 3600, "kind": "sync", "detail": "Dokumentumok: kész",
         "account_id": "drive-1"},
    ]
    activity_file.write_text(
        "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in entries),
        encoding="utf-8")

    qt_app = QApplication(sys.argv)
    app_mod.apply_system_font(qt_app)
    window = app_mod.MainWindow(paths, settings,
                                account_manager=FakeAccountManager(home),
                                sync_store=FakeSyncStore(home))
    window.show()  # fitted size from the app itself, no clipping
    qt_app.processEvents()
    # Let the fake "about" worker finish so storage shows in the shot.
    deadline = time.time() + 5
    while window._workers and time.time() < deadline:
        qt_app.processEvents()
        time.sleep(0.02)
    qt_app.processEvents()

    # Fake mounted contents for the Files tab / share picker shots.
    mount = home / "Google Drive"
    mount.mkdir(parents=True, exist_ok=True)
    (mount / "Költségvetés 2026.xlsx").write_text("x" * 24576,
                                                  encoding="utf-8")
    (mount / "Családi fotók").mkdir(exist_ok=True)
    (mount / "Szerződések").mkdir(exist_ok=True)
    (mount / "Bemutató.pdf").write_text("x" * 1048576, encoding="utf-8")
    (mount / "Jegyzetek.docx").write_text("x" * 8192, encoding="utf-8")

    shots = [(0, "zssync-accounts.png"), (1, "zssync-files.png"),
             (2, "zssync-sync-folders.png"),
             (3, "zssync-activity.png")]
    for index, name in shots:
        window.tabs.setCurrentIndex(index)
        deadline = time.time() + 5
        while window._workers and time.time() < deadline:
            qt_app.processEvents()
            time.sleep(0.02)
        qt_app.processEvents()
        ok = window.grab().save(str(docs / name))
        print(f"{name}: {'ok' if ok else 'FAILED'}")

    wizard = app_mod.ConnectWizard(window)
    wizard.show()
    qt_app.processEvents()
    ok = wizard.grab().save(str(docs / "zssync-wizard.png"))
    print(f"zssync-wizard.png: {'ok' if ok else 'FAILED'}")
    wizard.close()

    account = window.account_manager.accounts()[0]
    picker = app_mod.SharePickerDialog(window, account)
    picker.show()
    qt_app.processEvents()
    ok = picker.grab().save(str(docs / "zssync-share-picker.png"))
    print(f"zssync-share-picker.png: {'ok' if ok else 'FAILED'}")
    picker.close()
    options = app_mod.ShareOptionsDialog(
        window, account, "Költségvetés 2026.xlsx")
    options.show()
    qt_app.processEvents()
    ok = options.grab().save(str(docs / "zssync-share-options.png"))
    print(f"zssync-share-options.png: {'ok' if ok else 'FAILED'}")
    options.close()

    help_dialog = app_mod.HelpDialog(window)
    help_dialog.show()
    qt_app.processEvents()
    ok = help_dialog.grab().save(str(docs / "zssync-help.png"))
    print(f"zssync-help.png: {'ok' if ok else 'FAILED'}")
    help_dialog.close()
    about = app_mod.AboutDialog(window)
    about.show()
    qt_app.processEvents()
    ok = about.grab().save(str(docs / "zssync-about.png"))
    print(f"zssync-about.png: {'ok' if ok else 'FAILED'}")
    about.close()

    dialog = app_mod.SettingsDialog(window)
    dialog.show()
    qt_app.processEvents()
    ok = dialog.grab().save(str(docs / "zssync-settings.png"))
    print(f"zssync-settings.png: {'ok' if ok else 'FAILED'}")
    dialog.close()

    # 0.5.2 proof shots: main window + wizard sign-in page, HU and EN,
    # at 1.2 text scale, fitted sizes (nothing clipped).
    for lang in ("hu", "en"):
        settings.language = lang
        window.apply_language()
        window.tabs.setCurrentIndex(0)
        qt_app.processEvents()
        name = f"zssync-main-{lang}.png"
        ok = window.grab().save(str(docs / name))
        print(f"{name}: {'ok' if ok else 'FAILED'}")
        wiz = app_mod.ConnectWizard(window)
        wiz.show()
        wiz.next()  # provider -> sign-in (credentials) page
        qt_app.processEvents()
        name = f"zssync-wizard-signin-{lang}.png"
        ok = wiz.grab().save(str(docs / name))
        print(f"{name}: {'ok' if ok else 'FAILED'}")
        wiz.close()
    window.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
