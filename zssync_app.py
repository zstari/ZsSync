#!/usr/bin/env python3
"""ZsSync PyQt6 interface (1.4.0).

All logic lives in zssync_core / zssync_accounts / zssync_sync; this file
only presents it. Every visible string comes from the core translation
table via ``t()`` (Hungarian/English); a small built-in fallback table
covers the 0.5.0 keys so the window stays readable even if it is ever
paired with an older core. The window never freezes on network work
(worker threads), only one instance runs, and a missing system tray
(headless test) must not crash the app. Nothing is downloaded on its own:
every transfer starts from an explicit user action here.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from PyQt6.QtCore import (QMimeData, QObject, QSize, Qt, QThread,
                          QTimer, QUrl, pyqtSignal)
from PyQt6.QtGui import (QAction, QColor, QDesktopServices, QFont,
                         QIcon, QPalette, QPixmap, QPixmapCache)
from PyQt6.QtNetwork import QLocalServer, QLocalSocket
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDoubleSpinBox, QFileDialog,
    QFormLayout, QGridLayout, QGroupBox, QHBoxLayout, QInputDialog, QLabel, QLineEdit,
    QFrame, QListWidget, QListWidgetItem, QMainWindow, QMessageBox,
    QPlainTextEdit, QProgressBar, QPushButton, QRadioButton, QScrollArea,
    QSlider, QSpinBox, QSystemTrayIcon, QMenu,
    QAbstractItemView, QHeaderView, QSizePolicy, QTabWidget,
    QTreeWidget, QTreeWidgetItem,
    QVBoxLayout,
    QWidget, QWizard, QWizardPage,
)

import zssync_core as core

try:  # written by the accounts/sync modules; UI must not crash without them
    import zssync_accounts as accounts_mod
except Exception:  # pragma: no cover - only during parallel development
    accounts_mod = None  # type: ignore[assignment]
try:
    import zssync_sync as sync_mod
except Exception:  # pragma: no cover
    sync_mod = None  # type: ignore[assignment]
try:  # 1.0.0 feature modules; UI degrades honestly without them
    import zssync_update as update_mod
except Exception:  # pragma: no cover
    update_mod = None  # type: ignore[assignment]
try:
    import zssync_trash as trash_mod
except Exception:  # pragma: no cover
    trash_mod = None  # type: ignore[assignment]
try:
    import zssync_pinned_refresh as pinned_refresh_mod
except Exception:  # pragma: no cover
    pinned_refresh_mod = None  # type: ignore[assignment]
try:
    import zssync_sleep as sleep_mod
except Exception:  # pragma: no cover
    sleep_mod = None  # type: ignore[assignment]

log = logging.getLogger("zssync")

PROVIDER_IDS = ("drive", "onedrive", "mega", "box", "nas")
_PROVIDER_FALLBACK_LABELS = {
    "drive": "Google Drive", "onedrive": "OneDrive", "mega": "MEGA",
    "box": "Box", "crypt": "Crypt", "nas": "Own NAS",
}

# Fallback texts for the 0.5.0 keys (used only when core.tr() has no entry,
# i.e. core.tr returns the key itself). The core table always wins.
_FALLBACK: dict[str, dict[str, str]] = {
    "hu": {
        "window_title2": "ZsSync",
        "tab_accounts": "Fiókok", "tab_files": "Fájlok", "tab_sync_folders": "Szinkronmappák",
        "tab_activity": "Tevékenység", "tab_conflicts": "Ütközések",
        "btn_add_account": "Fiók hozzáadása",
        "btn_remove_account": "Fiók eltávolítása",
        "btn_add_sync_folder": "Szinkronmappa hozzáadása",
        "btn_sync_now": "Szinkronizálás most", "btn_preview": "Előnézet",
        "btn_approve_sync": "Jóváhagyom, indulhat a szinkron",
        "btn_pin": "Mindig elérhető legyen", "btn_free_space": "Hely felszabadítása",
        "btn_share_link": "Megosztási link kérése", "btn_open_web": "Megnyitás a weben",
        "btn_refresh": "Frissítés",
        "btn_resolve_keep_original": "Az eredeti maradjon",
        "btn_resolve_keep_conflict": "Az ütközésmásolat maradjon",
        "btn_restore": "Visszaállítás", "btn_add_crypt": "Titkosított mappa hozzáadása",
        "btn_wizard": "Varázsló", "btn_trash": "Kuka", "btn_backups": "Biztonsági másolatok",
        "btn_remove_sync_folder": "Szinkronmappa eltávolítása",
        "btn_browse": "Tallózás…", "btn_retry": "Újrapróbálom",
        "provider_label": "Szolgáltató:", "account_label_label": "Fiók neve:",
        "storage_label": "Tárhely:", "storage_used_free": "{used} / {total}, szabad: {free}",
        "sync_folder_local": "Helyi mappa:", "sync_folder_remote": "Távoli mappa:",
        "sync_folder_last": "Utolsó szinkron: {when}", "sync_folder_never": "még nem szinkronizált",
        "activity_empty": "Még nincs tevékenység.",
        "conflicts_empty": "Nincs ütközés. 🎉",
        "conflict_item": "{original} ↔ {conflict}",
        "wizard_provider_title": "Szolgáltató választása",
        "wizard_provider_intro": "Válaszd ki, melyik felhőszolgáltatót csatlakoztatod. Több fiókod is lehet, akár ugyanattól a szolgáltatótól.",
        "wizard_credentials_title": "Bejelentkezési adatok",
        "wizard_connect_title": "Csatlakozás",
        "wizard_done_title": "Kész",
        "wizard_first_intro": "Üdv a ZsSyncben! A fájljaid a fájlkezelő oldalsávjában jelennek meg, és csak megnyitásra töltődnek le – magától semmi nem töltődik le.",
        "mega_user": "MEGA e-mail cím:", "mega_password": "MEGA jelszó:",
        "mega_2fa": "Kétlépcsős kód (ha van):",
        "mega_hint": "A MEGA jelszavad csak a ZsSync saját, csak általad olvasható beállításfájljába kerül, obfuszkált (nem valódi titkosítású, csak elfedett) formában, naplóba soha.",
        "onedrive_hint": "A bejelentkezés a böngészőben történik, a Microsoft saját oldalán. Bejelentkezés után a program meghajtót választ – ha több meghajtód van, ellenőrizd a csatolt mappát.",
        "box_hint": "A bejelentkezés a böngészőben történik, a Box saját oldalán. A ZsSync a jelszavadat soha nem látja.",
        "crypt_title": "Titkosított mappa",
        "crypt_warning": "Figyelem: a titkosított mappa jelszavát senki nem tudja visszaállítani. Ha elfelejted, a benne lévő fájlok végleg elérhetetlenné válnak. Írd fel a jelszót biztonságos helyre!",
        "crypt_password": "Titkosítási jelszó (legalább 12 karakter):",
        "crypt_password2": "Só (opcionális, NEM jelszó-megerősítés):",
        "crypt_confirm_checkbox": "Megértettem: a jelszó elvesztésekor a fájlok nem állíthatók vissza, és felírtam a jelszót.",
        "crypt_vault_path": "Titkosított mappa neve a felhőben:",
        "crypt_base_account": "Alapfiók:",
        "pin_done": "Kitűzve, offline is elérhető lesz.",
        "free_done": "A hely felszabadult ezen a gépen.",
        "share_copied": "A megosztási link a vágólapra került:",
        "share_link_label": "Melyik fájl vagy mappa linkjét kéred? (útvonal a fiókon belül, üres = gyökér)",
        "notifications_label": "Értesítések hibáról és ütközésről",
        "excludes_label": "Kizárási minták (soronként egy):",
        "excludes_hint": "Ezek a fájlok/mappák nem szinkronizálódnak (pl. node_modules/**, *.tmp).",
        "err_first_sync_approval": "Az első szinkron előtt nézd meg az előnézetet, és hagyd jóvá, mi történjen.",
        "err_share_unsupported": "Ennél a szolgáltatónál a megosztási link a webes felületen kérhető.",
        "err_trash_unsupported": "Ennél a szolgáltatónál a kuka a webes felületen érhető el.",
        "err_crypt_confirm": "A titkosított mappa létrehozásához előbb jelöld be a megerősítő négyzetet.",
        "err_crypt_password_short": "Az új titkosítási jelszó legalább 12 karakter legyen.",
        "err_account_exists": "Ilyen nevű fiók már van. Válassz másik nevet.",
        "err_sync_folder_overlap": "Ez a mappa átfed egy meglévő szinkronmappával.",
        "err_sync_folder_inside_mount": "Szinkronmappa nem lehet egy csatolt felhőmappán belül.",
        "err_sync_failed": "A szinkron nem sikerült. Ellenőrizd az internetkapcsolatot, majd próbáld újra. Részletek a naplóban: {log}",
        "err_pin_failed": "A kitűzés nem sikerült. Ellenőrizd az internetkapcsolatot, majd próbáld újra.",
        "err_unknown_path": "Ez az útvonal nem tartozik egyik ZsSync-fiókhoz sem: {path}",
        "err_provider_unsupported": "Ez a szolgáltató nem támogatott.",
        "info_pinned_offline": "A kitűzött fájlok internet nélkül is elérhetők.",
        "info_versions_web": "A korábbi változatok a szolgáltató webes felületén állíthatók vissza; a ZsSync saját biztonsági másolatai helyben is visszaállíthatók.",
        "info_trash_web": "A kuka tartalma ennél a szolgáltatónál a webes felületen nézhető meg és állítható vissza.",
        "notify_error_title": "ZsSync – hiba",
        "notify_conflict_title": "ZsSync – ütközés",
        "notify_conflict_body": "{count} ütközés vár döntésre a ZsSyncben.",
        "state_syncing": "Szinkronizálás folyamatban…",
        "first_sync_preview_title": "Első szinkron előnézete",
        "first_sync_preview_intro": "Az első szinkron előtt nézd át, mi fog történni. Csak jóváhagyás után indul el; törléskor biztonsági másolat készül.",
        "accounts_empty": "Még nincs fiók. Kattints a „Fiók hozzáadása” gombra.",
        "sync_folders_empty": "Még nincs szinkronmappa. Adj hozzá egy helyi mappát, és kétirányban szinkronizáljuk a felhővel.",
        "trash_title": "Kuka", "trash_empty": "A kuka üres.",
        "backups_title": "Biztonsági másolatok",
        "backups_empty": "Nincs biztonsági másolat ehhez a mappához.",
        "add_sync_folder_title": "Szinkronmappa hozzáadása",
        "preview_title": "Szinkron előnézete",
        "preview_empty": "Nincs teendő: minden naprakész.",
        "sync_done": "A szinkron kész.",
        "remove_account_confirm": "Biztosan eltávolítod ezt a fiókot: {label}? A csatolás leáll és a bejelentkezési adat törlődik erről a gépről. A felhőben lévő fájlok és a kitűzött másolatok megmaradnak.",
        "remove_sync_folder_confirm": "Biztosan eltávolítod ezt a szinkronmappát? A helyi és a felhőben lévő fájlok megmaradnak, csak a szinkron áll le.",
        "crypt_label": "Titkosított mappa neve:",
        "wizard_label_hint": "Ez a név jelenik meg a fájlkezelő oldalsávjában.",
        "state_summary": "{mounted} csatolva, {total} fiók összesen",
        "conflicts_intro": "Ütközéskor mindkét változat megmarad. Válaszd ki, melyik legyen az eredeti; a másik biztonsági másolatba kerül, nem törlődik.",
    },
    "en": {
        "window_title2": "ZsSync",
        "tab_accounts": "Accounts", "tab_files": "Files", "tab_sync_folders": "Sync folders",
        "tab_activity": "Activity", "tab_conflicts": "Conflicts",
        "btn_add_account": "Add account", "btn_remove_account": "Remove account",
        "btn_add_sync_folder": "Add sync folder", "btn_sync_now": "Sync now",
        "btn_preview": "Preview", "btn_approve_sync": "Approve and start sync",
        "btn_pin": "Always keep on this device", "btn_free_space": "Free up space",
        "btn_share_link": "Get sharing link", "btn_open_web": "Open on the web",
        "btn_refresh": "Refresh",
        "btn_resolve_keep_original": "Keep the original",
        "btn_resolve_keep_conflict": "Keep the conflict copy",
        "btn_restore": "Restore", "btn_add_crypt": "Add encrypted folder",
        "btn_wizard": "Wizard", "btn_trash": "Trash", "btn_backups": "Backups",
        "btn_remove_sync_folder": "Remove sync folder",
        "btn_browse": "Browse…", "btn_retry": "Try again",
        "provider_label": "Provider:", "account_label_label": "Account name:",
        "storage_label": "Storage:", "storage_used_free": "{used} / {total}, free: {free}",
        "sync_folder_local": "Local folder:", "sync_folder_remote": "Remote folder:",
        "sync_folder_last": "Last sync: {when}", "sync_folder_never": "never synced yet",
        "activity_empty": "No activity yet.",
        "conflicts_empty": "No conflicts. 🎉",
        "conflict_item": "{original} ↔ {conflict}",
        "wizard_provider_title": "Choose a provider",
        "wizard_provider_intro": "Choose which cloud provider to connect. You can have several accounts, even with the same provider.",
        "wizard_credentials_title": "Sign-in details",
        "wizard_connect_title": "Connecting", "wizard_done_title": "Done",
        "wizard_first_intro": "Welcome to ZsSync! Your files appear in the file manager sidebar and download only when opened – nothing downloads on its own.",
        "mega_user": "MEGA e-mail address:", "mega_password": "MEGA password:",
        "mega_2fa": "Two-factor code (if any):",
        "mega_hint": "Your MEGA password goes only into ZsSync's own owner-only config file, in obscured form, never into a log.",
        "onedrive_hint": "Sign-in happens in the browser, on Microsoft's own page. After sign-in the program picks a drive – if you have several drives, check the mounted folder.",
        "box_hint": "Sign-in happens in the browser, on Box's own page. ZsSync never sees your password.",
        "crypt_title": "Encrypted folder",
        "crypt_warning": "Warning: nobody can recover the encrypted folder's password. If you forget it, the files inside become permanently inaccessible. Write the password down somewhere safe!",
        "crypt_password": "Encryption password (at least 12 characters):",
        "crypt_password2": "Salt (optional, NOT a password confirmation):",
        "crypt_confirm_checkbox": "I understand: if the password is lost the files cannot be recovered, and I have written the password down.",
        "crypt_vault_path": "Encrypted folder name in the cloud:",
        "crypt_base_account": "Base account:",
        "pin_done": "Pinned; it will be available offline.",
        "free_done": "Space freed on this computer.",
        "share_copied": "The sharing link was copied to the clipboard:",
        "share_link_label": "Link for which file or folder? (path inside the account, empty = root)",
        "notifications_label": "Notifications about errors and conflicts",
        "excludes_label": "Exclusion patterns (one per line):",
        "excludes_hint": "These files/folders are not synced (e.g. node_modules/**, *.tmp).",
        "err_first_sync_approval": "Before the first sync, look at the preview and approve what will happen.",
        "err_share_unsupported": "For this provider, sharing links are available on the web interface.",
        "err_trash_unsupported": "For this provider, the trash is available on the web interface.",
        "err_crypt_confirm": "Tick the confirmation checkbox before creating the encrypted folder.",
        "err_crypt_password_short": "A new encryption password must be at least 12 characters.",
        "err_account_exists": "An account with this name already exists. Choose another name.",
        "err_sync_folder_overlap": "This folder overlaps an existing sync folder.",
        "err_sync_folder_inside_mount": "A sync folder cannot be inside a mounted cloud folder.",
        "err_sync_failed": "Sync failed. Check your internet connection and try again. Details in the log: {log}",
        "err_pin_failed": "Pinning failed. Check your internet connection and try again.",
        "err_unknown_path": "This path does not belong to any ZsSync account: {path}",
        "err_provider_unsupported": "This provider is not supported.",
        "info_pinned_offline": "Pinned files are available without internet.",
        "info_versions_web": "Earlier versions can be restored on the provider's web interface; ZsSync's own backups can also be restored locally.",
        "info_trash_web": "For this provider, trash contents can be viewed and restored on the web interface.",
        "notify_error_title": "ZsSync – error",
        "notify_conflict_title": "ZsSync – conflict",
        "notify_conflict_body": "{count} conflict(s) are waiting for a decision in ZsSync.",
        "state_syncing": "Syncing…",
        "first_sync_preview_title": "First sync preview",
        "first_sync_preview_intro": "Before the first sync, review what will happen. It starts only after your approval; deletions are backed up.",
        "accounts_empty": "No accounts yet. Click “Add account”.",
        "sync_folders_empty": "No sync folders yet. Add a local folder and we sync it both ways with the cloud.",
        "trash_title": "Trash", "trash_empty": "The trash is empty.",
        "backups_title": "Backups",
        "backups_empty": "No backups for this folder.",
        "add_sync_folder_title": "Add sync folder",
        "preview_title": "Sync preview",
        "preview_empty": "Nothing to do: everything is up to date.",
        "sync_done": "Sync finished.",
        "remove_account_confirm": "Remove this account: {label}? The mount will stop and the sign-in data will be deleted from this computer. Files in the cloud and pinned copies stay untouched.",
        "remove_sync_folder_confirm": "Remove this sync folder? Local and cloud files stay; only syncing stops.",
        "crypt_label": "Encrypted folder name:",
        "wizard_label_hint": "This name appears in the file manager sidebar.",
        "state_summary": "{mounted} mounted, {total} account(s) in total",
        "conflicts_intro": "On conflict both versions are kept. Choose which becomes the original; the other moves to a backup, it is not deleted.",
    },
}


# 0.5.9 safety texts owned by the app lane. They deliberately win over
# core.tr(): the crypt "second password" wording, the public-by-default
# share wording and the unshare wording were safety bugs, so no older
# translation table may bring them back. Every key exists in both
# languages (tests/test_security_app.py checks parity).
_APP_TEXT: dict[str, dict[str, str]] = {
    "hu": {
        "crypt_password": "Titkosítási jelszó (legalább 12 karakter):",
        "crypt_password_confirm": "Titkosítási jelszó újra (megerősítés, pontosan ugyanaz):",
        "crypt_salt": "Só (opcionális, NEM jelszó-megerősítés):",
        "crypt_salt_hint": "A só külön titok: ha megadod, a helyreállításhoz a jelszó mellett a sót is pontosan tudnod kell, ezért azt is írd fel külön. Nem a jelszó megismétlése, és nem lehet azonos a jelszóval. Ha nem vagy biztos benne, hagyd üresen.",
        "crypt_obscured_hint": "A jelszó és a só ezen a gépen a ZsSync csak általad olvasható beállításfájljában, obfuszkált (elfedett, nem valódi titkosítású) formában tárolódik. Aki azt a fájlt megszerzi, a titkosított mappa kulcsát is megszerezheti, ezért a beállításfájlt kezeld titokként.",
        "crypt_recovery_mode": "Meglévő titkosított mappa újracsatolása (régi jelszó/só is lehet)",
        "crypt_weak_ack": "Megértettem: ez gyenge jelszó, mégis ezzel folytatom.",
        "crypt_weak_warning": "Figyelem: ez gyenge jelszó (gyakori, kiszámítható vagy túl egyszerű). Erősebb, hosszú jelmondat ajánlott.",
        "err_crypt_password_short": "Az új titkosítási jelszó legalább 12 karakter legyen.",
        "err_crypt_password_mismatch": "A jelszó és a megerősítése nem egyezik. Írd be mindkettőt újra, pontosan ugyanúgy.",
        "err_crypt_salt_equals_password": "A só nem lehet azonos a jelszóval. Adj meg másik sót, vagy hagyd üresen a sómezőt.",
        "err_crypt_weak_unconfirmed": "Gyenge jelszót csak a külön megerősítő négyzet bejelölésével fogadok el.",
        "share_default_restricted_note": "Alapértelmezés a korlátozott megosztás. Nyilvános linket csak külön választással készítek.",
        "unshare_confirm": "Biztosan visszavonod a megosztási linket ehhez: {path}? A link ezután nem működik. Fontos: akit korábban e-mailben meghívtál, annak a hozzáférése ezzel NEM szűnik meg; őket a szolgáltató webes felületén kell külön eltávolítani.",
        "unshare_done": "A megosztási link visszavonva: {path}. Az e-mailben meghívottak hozzáférése megmaradhat; őket a szolgáltató webes felületén ellenőrizd és távolítsd el külön.",
        "instance_lock_failed": "A ZsSync nem tudta zárolni a saját példányát, ezért biztonsági okból nem indul el (így nem futhat két példány egyszerre). Ellenőrizd, hogy a ZsSync adatmappája írható-e, majd próbáld újra.",
        "duplicate_title": "Régi ZsSync példány / duplikált csatolás",
        "duplicate_offer": "Azt találtam, hogy régi ZsSync példány vagy duplikált/árva csatolás fut:\n{items}\n\nLeállítsam ezeket? Csak a felsorolt folyamatokat állítom le (SIGTERM), fájlt nem törlök. Ha éppen feltöltés fut bennük, az megszakadhat, ezért csak akkor mondd igent, ha ez rendben van. A megmaradó csatolást utána újra ellenőrzöm.",
        "duplicate_cleaned": "A régi példány/duplikált csatolás leállítva: {count} folyamat.",
        "duplicate_remaining": "Nem minden régi folyamat állt le ({count} maradt). A duplikált csatolású fiókot nem csatolom újra, amíg ez fennáll.",
        "duplicate_kept": "Rendben, nem nyúlok hozzájuk. A duplikált csatolású fiókot nem csatolom újra, amíg a duplikáció fennáll.",
        "duplicate_gui_item": "régi ZsSync példány (PID {pid})",
        "duplicate_mount_item": "duplikált csatolás: {remote} → {mount} (PID {pid})",
        "orphan_mount_item": "árva csatolás ismeretlen fiókra: {remote} → {mount} (PID {pid})",
        "sync_stopped_battery": "Az alacsony akkumulátortöltöttség miatt a futó automatikus szinkront leállítottam. Töltőre dugva folytatódik.",
        "sync_stopped_sleep": "Alvás előtt a futó szinkront leállítottam, hogy ne szakadjon félbe ellenőrizetlenül. Ébredés után újra ellenőrizhető.",
        "sleep_inhibitor_why": "ZsSync csatolások rendezett leállítása alvás előtt",
        "sleep_preparing": "Alvás előkészítése: a csatolásokat rendezetten leállítom, ébredéskor újra csatolom.",
        "sleep_unmount_failed": "Alvás előtt nem minden csatolást sikerült leállítani ({count} maradt), de az alvást nem akadályoztam meg. Ébredés után újra ellenőrzöm és csatolom őket.",
        "sleep_dirty_pending": "Alvás előtt {count} fájl módosítása még nem töltődött fel. A gyorsítótárban biztonságban megmarad, ébredés és újracsatolás után feltöltődik.",
        "sleep_remount_failed": "Ébredés után nem minden csatolást sikerült visszaállítani: {labels}. Újra megpróbálom, amikor a hálózat elérhető.",
        "set_nemo_preview_title": "Szolgáltatói előnézet Nemóban (46. tétel)",
        "set_custom_icon": "Szolgáltatói kis előnézeti kép beállítása ikonnak a csatolt mappában (custom-icon)",
        "set_custom_icon_hint": "Csak a ZsSync csatolásaiban lévő képekre vonatkozik: Google Drive, OneDrive és Box esetén a szolgáltató kis előnézetéből, MEGA és NAS esetén csak a már letöltött vagy kitűzött másolatból. Teljes fájlt nem tölt le, és a helyi fájlok előnézetét nem érinti. Kikapcsoláskor a beállított ikon-metaadatokat eltávolítom.",
        "set_thumbnailer": "Kísérleti saját thumbnailer bekapcsolása (alapból kikapcsolva)",
        "set_thumbnailer_hint": "Figyelem: a thumbnailer MIME-típusonként az egész rendszerre szól. A segéd a csatolásokon kívül a rendszer előnézet-készítőjére bízza a munkát, de ez Nemóban még nincs bizonyítva, és a felhőmappák előnézet-tiltása miatt ott esetleg nem is hívódik meg. Csak akkor kapcsold be, ha ezt érted; kikapcsoláskor a regisztrációt eltávolítom.",
        "set_thumbnailer_done": "A kísérleti thumbnailer beállítása kész. A Nemo újraindítása után derül ki, használja-e.",
        "set_thumbnailer_failed": "A thumbnailer beállítását nem sikerült elvégezni; semmi nem változott a helyi előnézetekben.",
        "app_subtitle": "Felhőszinkron Linuxra",
        "accounts_heading": "Fiókok",
        "accounts_subheading": "Csatolt felhőszolgáltatások és tárolók",
        "accounts_search": "Keresés a fiókok között…",
        "set_theme": "Téma",
        "theme_auto": "Rendszer",
        "theme_light": "Világos",
        "theme_dark": "Sötét",
        "set_hint_theme": "A ZsSync kinézete. Rendszer esetén a rendszer világos/sötét beállítását követi; mentéskor azonnal érvénybe lép.",
        "set_font_size": "Betűméret",
        "font_follow_system": "Rendszer követése",
        "font_size_percent": "{percent}%",
        "font_preview": "Így néz ki a szöveg a ZsSyncben.",
        "set_hint_font_size": "Alapból a rendszer betűtípusát, betűméretét és betűskáláját követem. Ha kikapcsolod a rendszer követését, a csúszkával a rendszer méretéhez képest állíthatod a betűméretet; mentéskor azonnal érvénybe lép, minden nézetben és párbeszédben.",
        "add_service": "Új szolgáltatás hozzáadása",
        "add_service_hint": "Google Drive, OneDrive, MEGA, Box, saját NAS, titkosított mappa",
        "storage_percent_used": "{percent}% felhasználva",
        "card_last_sync": "Utolsó szinkron: {when}",
        "card_never_synced": "Még nem szinkronizált",
        "card_mounted": "● Csatolva",
        "card_not_mounted": "○ Nincs csatolva",
        "files_state_pinned": "📌 Rögzítve, offline elérhető",
        "files_state_synced": "✓ Szinkronizálva",

        "nas_protocol": "NAS típusa:",
        "nas_address": "Cím (pl. https://nas.local:5006/dav vagy nas.local):",
        "nas_user": "Felhasználónév:",
        "nas_password": "Jelszó:",
        "nas_folder": "Mappa a NAS-on (opcionális, pl. Megosztott/ZsSync):",
        "nas_hint": "A jelszó csak a ZsSync saját, csak általad olvasható beállításfájljába kerül, obfuszkált (elfedett, nem valódi titkosítású) formában, naplóba és parancssorba soha. WebDAV-nál a teljes címet add meg (https ajánlott); SMB/SFTP-nél a gép nevét vagy IP-címét, szükség esetén porttal (pl. nas.local:2222). SFTP-nél az első csatlakozáskor a szerver kulcsát rögzítem; későbbi kulcsváltozásnál a csatlakozást megtagadom. Ezt csak megbízható hálózaton tedd meg először.",
        "btn_test_connection": "Kapcsolat tesztelése",
        "nas_testing": "Kapcsolat tesztelése…",
        "nas_test_ok": "A kapcsolat működik. Továbbléphetsz a mentéshez.",
        "nas_test_failed": "A kapcsolat nem sikerült. Ellenőrizd a címet, a típust, a felhasználónevet és a jelszót, és hogy a NAS elérhető-e ezen a hálózaton.",
        "err_nas_fields": "Töltsd ki a NAS címét, felhasználónevét és jelszavát, és ellenőrizd a cím formátumát. WebDAV-nál teljes http(s) cím kell, SMB/SFTP-nél gépnév vagy IP-cím (porttal is lehet). A mappa opcionális, de nem tartalmazhat „..” részt.",
        "wizard_waiting_nas": "Csatlakozás a NAS-hoz a megadott adatokkal…",
        "wizard_intro_nas": "Saját NAS csatlakoztatása WebDAV, SMB vagy SFTP protokollal.",
        "help_search": "Keresés a súgóban…",
        "help_no_results": "Nincs találat erre a keresésre.",
        "help_sec_start_title": "Első lépések",
        "help_sec_start_body": "A ZsSync a felhő- és NAS-mappáidat a fájlkezelő oldalsávjában jeleníti meg. A fájlok csak megnyitásra töltődnek le, magától semmi nem töltődik le. Fiókot a Fiókok nézetben, az „Új szolgáltatás hozzáadása” kártyával vagy a varázslóval adhatsz hozzá. Több fiókod is lehet, akár ugyanattól a szolgáltatótól.",
        "help_sec_requirements_title": "Rendszerkövetelmény",
        "help_sec_requirements_body": "A ZsSync a nagy Linux disztribúciókon működik .deb csomaggal: Ubuntu és Ubuntu alapú rendszerek (például Linux Mint 22 vagy újabb, Kubuntu), Debian alapú rendszerek, 64 bites Intel/AMD (amd64) gépen. Ubuntu 24.04 alapú vagy újabb rendszer kell, ahol elérhető a python3-pyqt6 csomag; régebbi rendszeren — például Linux Mint 21.3-on — ez nincs meg, ezért a .deb telepítése teljesítetlen függőség hibával megáll. Ilyenkor előbb frissítsd a rendszert. A fájlkezelő-integráció Nemóban, Nautilusban (GNOME) és Dolphinban (KDE) működik. Az install.sh telepítő a függőségeket még másolás előtt ellenőrzi, és érthetően jelzi, ha valami nem elérhető.",
        "help_sec_providers_title": "Csatlakozás szolgáltatónként",
        "help_sec_providers_body": "Google Drive: saját OAuth-kliens ajánlott, mert a közös klienst a Google korlátozza. A varázsló lépésről lépésre végigvezet a Google Cloud Console-on; a Client ID és a titok csak ezen a gépen marad. Ha a Google figyelmeztet, hogy az alkalmazást nem ellenőrizte: Advanced → Continue → Allow, ez a saját alkalmazásod.\nOneDrive: bejelentkezés a böngészőben, a Microsoft oldalán; utána ellenőrizd a kiválasztott meghajtó nevét és e-mail címét.\nMEGA: e-mail cím és jelszó kell, kétlépcsős kóddal is működik. A jelszó obfuszkált formában, a kétlépcsős kód nyílt szövegként tárolódik a csak általad olvasható beállításfájlban, ezért azt kezeld jelszóként.\nBox: bejelentkezés a böngészőben, a Box saját oldalán; a jelszavadat a ZsSync soha nem látja.",
        "help_sec_nas_title": "Saját NAS (WebDAV, SMB, SFTP)",
        "help_sec_nas_body": "Válaszd a „Saját NAS” típust, majd a protokollt: WebDAV, SMB vagy SFTP. WebDAV-nál a teljes címet add meg (pl. https://nas.local:5006/dav), SMB/SFTP-nél a gép nevét vagy IP-címét, szükség esetén porttal. Opcionálisan megadhatod, melyik mappát csatoljam a NAS-ról. Mentés előtt a „Kapcsolat tesztelése” gombbal ellenőrizheted az adatokat; a teszt semmit nem ment el. A jelszó obfuszkált formában tárolódik a csak általad olvasható beállításfájlban, naplóba soha nem kerül. SFTP-nél az első csatlakozáskor rögzítem a szerver kulcsát, későbbi kulcsváltozásnál megtagadom a csatlakozást. A NAS-fiók ugyanúgy csatolható, kitűzhető és szinkronizálható, mint a többi; megosztási linket és kukát a ZsSync NAS-nál nem ad, azt a NAS felületén intézd. Tárhelyadatot csak akkor mutatok, ha a szerver közli.",
        "help_sec_files_title": "Fájlok megnyitása, kitűzése, felszabadítása",
        "help_sec_files_body": "Megnyitásra a fájl letöltődik a gyorsítótárba, és a módosításod feltöltődik. Jobb kattintással a fájlkezelőben, vagy a Fájlok nézetben kitűzheted („Mindig elérhető legyen”), így internet nélkül is elérhető marad, és a kitűzött másolat automatikusan frissül, ha a felhőben változik. A „Hely felszabadítása” a helyi másolatot törli, a felhőben vagy NAS-on lévő fájl megmarad. Fel nem töltött módosítást sosem törlök: ilyenkor a felszabadítást megtagadom, amíg a feltöltés meg nem történik. Állapotjelzések Nemóban és Nautilusban: zöld pipa = ezen a gépen is megvan, felhő = csak a felhőben, nyilak = szinkronizálás, piros = hiba vagy ütközés. Dolphinban a jobbklikkes ZsSync menü és az oldalsáv-bejegyzés működik, állapotjelzés ott nem jelenik meg. A Fájlok nézetben jobb kattintással megnyithatsz, kitűzhetsz, felszabadíthatsz, megoszthatsz, verziókat és kukát nézhetsz, átnevezhetsz és törölhetsz; több elemet is kijelölhetsz, rendezhetsz és szűrhetsz, kereshetsz az egész fiókban, és fájlokat húzhatsz be feltöltéshez.",
        "help_sec_share_title": "Megosztás és visszavonás",
        "help_sec_share_body": "Google Drive, OneDrive és Box esetén kérhetsz megosztási linket: korlátozott (csak meghívottak), nyilvános megtekintő vagy nyilvános szerkesztő, illetve meghívhatsz valakit e-mailben megtekintésre vagy szerkesztésre. Alapértelmezés a korlátozott megosztás; nyilvános link csak külön választással készül, és küldés előtt mindig megerősítést kérek. Amit a szolgáltató nem enged, azt a párbeszédablak kimondja. A link visszavonása után a link nem működik, de akit e-mailben meghívtál, annak a hozzáférése megmaradhat; őket a szolgáltató webes felületén távolítsd el. MEGA, NAS és titkosított mappa esetén megosztási linket a ZsSync nem ad.",
        "help_sec_crypt_title": "Titkosított mappa",
        "help_sec_crypt_body": "A titkosított mappa tartalma feltöltés előtt titkosítódik: a szolgáltató csak titkosított fájlokat és neveket lát. A jelszót senki nem tudja visszaállítani; ha elfelejted, a fájlok végleg elérhetetlenné válnak, ezért írd fel biztonságos helyre. A só külön titok, nem a jelszó megerősítése. Új gépen ugyanazzal az alapfiókkal, mappanévvel és jelszóval (és sóval, ha volt) állítható helyre. A jelszó ezen a gépen obfuszkált formában tárolódik a csak általad olvasható beállításfájlban.",
        "help_sec_sync_title": "Helyi szinkronmappa",
        "help_sec_sync_body": "A Szinkronmappák nézetben egy helyi mappát kétirányban szinkronizálhatsz egy fiók mappájával. Az első szinkron előtt előnézetet mutatok, és csak jóváhagyás után indul el. Ütközéskor mindkét változat megmarad: az egyik lesz az eredeti, a másik ütközésmásolat. Törléskor biztonsági másolat készül, semmi nem vész el csendben. A kizárási mintákkal megadhatod, mi ne szinkronizálódjon; a titkos fájlok (pl. .env, *.key) kizárása kötelező és nem kapcsolható ki.",
        "help_sec_space_title": "Helykorlát és gyorsítótár",
        "help_sec_space_body": "A Beállításokban megadhatod, legfeljebb mennyi helyet használhat a gyorsítótár ezen a gépen; a korlát a fiókok között megoszlik. A kitűzött másolatok külön számítanak. Böngészéskor és előnézetkor nem töltök le teljes fájlt: a bélyegkép szolgáltatói kis előnézetből készül, ahol elérhető. Ha a gyorsítótár megtelik, a legrégebbi, már feltöltött fájlok szabadulnak fel; fel nem töltött módosítást nem törlök.",
        "help_sec_settings_title": "Téma és beállítások",
        "help_sec_settings_body": "A Beállításokban választhatsz témát: Rendszer, Világos vagy Sötét; mentéskor azonnal érvénybe lép, újraindítás nélkül. Itt állíthatod a betűméretet (alapból a rendszerét követi, csúszkával módosítható), a nyelvet, a helykorlátot, az értesítéseket, az automatikus csatolást és szinkront, a kizárási mintákat és a bélyegkép-beállításokat is.",
        "help_sec_update_title": "Frissítés",
        "help_sec_update_body": "Ha új kiadás érhető el, jelzem, és választhatsz: Telepítés vagy Most nem. Telepítéskor a csomagot a rögzített GitHub-kiadásból töltöm le, ellenőrzöm a méretét, az ellenőrzőösszegét és a csomag adatait, leállítom a csatolásokat, majd a rendszer jelszókérésével telepítem, és a program újraindul. Csendes rendszerfrissítés soha nem történik, és a jelszót nem kerülöm meg. Kézzel is kereshetsz frissítést a Névjegyben és a Beállításokban.",
        "help_sec_sleep_title": "Alvás és ébredés",
        "help_sec_sleep_body": "Alvás előtt a csatolásokat rendezetten leállítom, hogy a gép ne akadjon meg és ne merüljön; a fel nem töltött módosítás a gyorsítótárban biztonságban megmarad. Ébredés után a csatolásokat újra felcsatolom, szükség esetén több próbálkozással, amíg a hálózat elérhetővé válik. Ha valami nem sikerül, jelzem, és a Tevékenység nézetben, illetve a naplóban utánanézhetsz.",
        "help_sec_thumbs_title": "Bélyegképek és előnézet",
        "help_sec_thumbs_body": "Böngészéskor nem töltök le teljes fájlt előnézethez. Google Drive, OneDrive és Box esetén a szolgáltató kis előnézeti képét használom a Fájlok nézetben és ikonnak a csatolt mappában; ez a Beállításokban kapcsolható. MEGA és NAS esetén a szolgáltató nem ad előnézetet, ezért ott csak a már letöltött vagy kitűzött fájlok kapnak bélyegképet, a csak felhőben lévők általános ikont mutatnak. A felhőmappákban az előnézet alapból tiltott, hogy a fájlkezelő se töltsön le teljes fájlokat. A kísérleti saját thumbnailer alapból kikapcsolt; csak képfájlokra, idő- és méretkorláttal dolgozik.",
        "help_sec_trouble_title": "Hibaelhárítás",
        "help_sec_trouble_body": "Csatlakozási hiba: ellenőrizd az internet- vagy hálózati kapcsolatot, a bejelentkezési adatokat, NAS-nál a címet, protokollt és portot. Google Drive-nál a közös kliens korlátozása okozhat hibát; saját OAuth-klienssel ez elkerülhető.\nElakadt csatolás: a Fiókok nézetben állítsd le, majd csatold újra. Ha a program régi példánya vagy duplikált csatolás fut, induláskor felajánlom a leállításukat.\nNapló helye: ~/.local/share/zssync/logs/zssync.log, fiókonként külön rclone-napló is készül ugyanott. A napló titkokat nem tartalmaz.\nHa egy fájl nem töltődik fel, nézd meg a Tevékenység nézetet és a szabad helyet a gépen és a tárhelyen.\nTelepítési hiba python3-pyqt6 függőséggel: a rendszer túl régi, Ubuntu 24.04 alapú vagy újabb rendszer kell (lásd Rendszerkövetelmény).",
        "help_sec_safety_title": "Biztonság és adatvédelem",
        "help_sec_safety_body": "Nincs telemetria: az adataid csak ahhoz a szolgáltatóhoz vagy NAS-hoz mennek, amelyet csatlakoztattál, a frissítéskeresés pedig a GitHubhoz. A bejelentkezési adatok a csak általad olvasható beállításfájlban tárolódnak; a jelszavak obfuszkált (elfedett, nem valódi titkosítású) formában, ezért a beállításfájlt kezeld titokként. A telepítő soha nem indít rendszerfrissítést.",
        "set_group_general_desc": "Nyelv, kinézet, betűméret és a program alapvető működése.",
        "set_group_space_desc": "Mennyi helyet használhat a gyorsítótár ezen a gépen.",
        "set_group_sync_desc": "Automatikus csatolás, szinkron és akkumulátor-kímélés.",
        "set_group_safety_desc": "Törlésvédelem és a biztonsági másolatok megőrzése.",
        "set_thumbnail_desc": "Előnézeti képek a fájlkezelőben, teljes fájl letöltése nélkül.",
        "set_group_advanced_desc": "Ritkán szükséges beállítások, például kizárási minták.",
        "set_advanced_toggle": "Haladó beállítások mutatása",
        "wizard_welcome_title": "Üdvözöl a ZsSync",
        "wizard_welcome_body": "Ez a varázsló végigvezet egy felhőfiók vagy saját NAS csatlakoztatásán.\n\n1. Válaszd ki a szolgáltatót.\n2. Jelentkezz be a szolgáltató saját oldalán, vagy add meg a NAS adatait.\n3. Állítsd be, legfeljebb mennyi helyet használhat a gyorsítótár ezen a gépen.\n4. A végén összefoglalót kapsz.\n\nA fájljaid csak megnyitásra töltődnek le, magától semmi nem töltődik le. Bármikor kiléphetsz, a félkész csatlakozás nem marad meg.",
        "wizard_provider_desc_drive": "Google Drive: dokumentumok és fájlok a Google felhőjében. Saját OAuth-kliens ajánlott.",
        "wizard_provider_desc_onedrive": "OneDrive: a Microsoft felhője, bejelentkezés a böngészőben.",
        "wizard_provider_desc_mega": "MEGA: e-mail címmel és jelszóval, kétlépcsős kóddal is.",
        "wizard_provider_desc_box": "Box: bejelentkezés a böngészőben, a Box saját oldalán.",
        "wizard_provider_desc_nas": "Saját NAS: a saját hálózati tárolód WebDAV, SMB vagy SFTP kapcsolattal.",
        "wizard_signin_steps_title": "A bejelentkezés lépései",
        "wizard_signin_steps_oauth": "1. A Tovább gombra a böngésződben nyílik meg a szolgáltató bejelentkezési oldala.\n2. Ott jelentkezz be, és engedélyezd a hozzáférést.\n3. Utána térj vissza ide; a csatlakozás magától folytatódik. A jelszavadat a ZsSync nem látja.",
        "wizard_signin_steps_mega": "1. Add meg a MEGA e-mail címedet és jelszavadat.\n2. Ha kétlépcsős azonosítást használsz, a kódot is írd be.\n3. A Tovább gombra a program ellenőrzi a bejelentkezést.",
        "wizard_signin_steps_nas": "1. Válaszd ki a protokollt, és add meg a NAS címét.\n2. Add meg a felhasználónevet és a jelszót.\n3. A Kapcsolat tesztelése gombbal ellenőrizheted az adatokat mentés nélkül.",
        "wizard_space_title": "Helykorlát ezen a gépen",
        "wizard_space_body": "Legfeljebb ennyi helyet használhat a gyorsítótár az összes fiókodhoz együtt. A kitűzött másolatok külön számítanak. Később a Beállításokban bármikor módosíthatod.",
        "wizard_space_label": "Gyorsítótár korlátja (GB):",
        "wizard_summary_title": "Összefoglaló",
        "wizard_summary_body": "Fiók: {label}\nSzolgáltató: {provider}\nGyorsítótár korlátja: {gb} GB\n\nA mappa a fájlkezelő oldalsávjában jelenik meg. A fájlok csak megnyitásra töltődnek le; amit offline is elérni szeretnél, tűzd ki jobb kattintással.",
        "help_sec_first_title": "Első lépések új felhasználóknak",
        "help_sec_first_body": "1. Indítsd el a varázslót a Fiókok nézetben, és válaszd ki a szolgáltatót.\n2. Jelentkezz be a szolgáltató saját oldalán a böngészőben (MEGA és NAS esetén a varázslóban add meg az adatokat).\n3. A csatlakozás után a mappád megjelenik a fájlkezelő oldalsávjában.\n4. Nyiss meg egy fájlt: csak ekkor töltődik le. Böngészéskor semmi nem töltődik le.\n5. Amit internet nélkül is elérni szeretnél, tűzd ki jobb kattintással: Mindig elérhető legyen.\n6. A helykorlátot és a témát a Beállításokban állíthatod.",
        "help_sec_google_title": "Google Drive lépésről lépésre",
        "help_sec_google_body": "1. A varázslóban válaszd a Google Drive szolgáltatót.\n2. Ajánlott saját OAuth-klienst készíteni a varázsló lépései szerint, mert a közös klienst a Google korlátozza.\n3. Másold be a Client ID és a titok mezőt; ezek csak ezen a gépen maradnak.\n4. A Tovább gombra a böngészőben nyílik a Google bejelentkezése. Ha figyelmeztet, hogy az alkalmazást nem ellenőrizte: Advanced → Continue → Allow. Ez a saját alkalmazásod.\n5. Engedélyezés után térj vissza a ZsSyncbe, a csatlakozás magától befejeződik.",
        "help_sec_onedrive_title": "OneDrive lépésről lépésre",
        "help_sec_onedrive_body": "1. A varázslóban válaszd a OneDrive szolgáltatót.\n2. A Tovább gombra a böngészőben nyílik a Microsoft bejelentkezése.\n3. Jelentkezz be, és engedélyezd a hozzáférést.\n4. Ha több meghajtód van, a program megkérdezi, melyiket csatolja; ellenőrizd a nevet és az e-mail címet.\n5. A mappa ezután megjelenik a fájlkezelő oldalsávjában.",
        "help_sec_mega_title": "MEGA lépésről lépésre",
        "help_sec_mega_body": "1. A varázslóban válaszd a MEGA szolgáltatót.\n2. Add meg az e-mail címedet és a jelszavadat.\n3. Ha kétlépcsős azonosítást használsz, a kódot is írd be; a kód gyorsan lejár, ezért frisset adj meg.\n4. A Tovább gombra a program ellenőrzi a bejelentkezést.\nA jelszó obfuszkált, a kétlépcsős kód nyílt szövegként tárolódik a csak általad olvasható beállításfájlban, ezért azt kezeld jelszóként.",
        "help_sec_box_title": "Box lépésről lépésre",
        "help_sec_box_body": "1. A varázslóban válaszd a Box szolgáltatót.\n2. A Tovább gombra a böngészőben nyílik a Box bejelentkezése.\n3. Jelentkezz be, és engedélyezd a hozzáférést; a jelszavadat a ZsSync soha nem látja.\n4. A mappa ezután megjelenik a fájlkezelő oldalsávjában.",
        "help_sec_faq_title": "Gyakori kérdések és hibák",
        "help_sec_faq_body": "Miért nem töltődik le minden fájl? Ez a lényeg: a fájlok csak megnyitásra vagy kitűzésre töltődnek le, így kevés helyet foglalnak.\nNem jelenik meg a mappa az oldalsávban: nézd meg a Fiókok nézetben, csatolva van-e, és csatold újra.\nA bejelentkezés lejárt: csatlakoztasd újra a fiókot a varázslóval, a fájljaid megmaradnak.\nGoogle-hiba a közös kliensről: készíts saját OAuth-klienst a varázsló lépései szerint.\nEgy fájl nem nyílik meg: ellenőrizd az internetkapcsolatot és a szabad helyet.\nA bélyegkép hiányzik: MEGA és NAS esetén a szolgáltató nem ad előnézetet, ott csak a már letöltött fájlok kapnak bélyegképet.\nHova kerülnek a módosításaim? Megnyitás után a gyorsítótárba, mentéskor feltöltődnek a felhőbe; a Tevékenység nézetben követheted.",
        "files_search_account": "Keresés az egész fiókban…",
        "files_filter_all": "Minden elem",
        "files_filter_pinned": "Csak kitűzött",
        "files_filter_cloud": "Csak a felhőben",
        "files_filter_folders": "Csak mappák",
        "files_filter_files": "Csak fájlok",
        "files_open_item": "Megnyitás",
        "files_preview": "Előnézet",
        "files_preview_none": "Ehhez az elemhez nincs előnézeti kép. A teljes fájl nem töltődött le.",
        "files_rename": "Átnevezés…",
        "files_rename_title": "Átnevezés",
        "files_rename_label": "Új név:",
        "files_delete": "Törlés…",
        "files_delete_confirm": "Biztosan törlöd? A törlés a felhőben is megtörténik, és szinkronizálódik. Elemek: {count}",
        "files_versions_trash": "Kuka és korábbi verziók…",
        "files_selected_count": "{count} elem kijelölve",
        "files_action_done": "Kész: {count} elem.",
        "files_action_failed": "Nem sikerült minden elemnél: {count} hiba. Részletek a Tevékenység nézetben és a naplóban.",
        "files_drop_hint": "Fájlokat húzhatsz ide a feltöltéshez; a kijelölt elemeket kihúzhatod egy mappába a letöltéshez.",
        "files_upload_confirm": "{count} elem feltöltése ide: {folder}. Folytatod?",
        "files_upload_done": "Feltöltve: {count} elem.",
        "files_name_exists": "Ilyen nevű elem már létezik itt: {name}. Semmit nem írtam felül.",
        "files_invalid_name": "A név nem lehet üres, és nem tartalmazhat / jelet.",
        "files_rename_pinned": "Kitűzött elemet nem nevezek át, mert a kitűzött másolat elszakadna tőle. Előbb szabadítsd fel a helyet, nevezd át, majd tűzd ki újra.",
        "about_license": "Licenc: MIT. Készítő: Zsolt Tari.",
        "about_author": "Készítő: Zsolt Tari",
        "update_unmount_busy": "A frissítés telepítése előtt nem sikerült leállítani egy csatolást, valószínűleg nyitott fájl vagy program használja. Zárd be a felhőmappából megnyitott fájlokat és programokat, majd próbáld újra. A jelenlegi verzió változatlanul működik. Újrapróbálod?",
    },
    "en": {
        "crypt_password": "Encryption password (at least 12 characters):",
        "crypt_password_confirm": "Encryption password again (confirmation, exactly the same):",
        "crypt_salt": "Salt (optional, NOT a password confirmation):",
        "crypt_salt_hint": "The salt is a separate secret: if you set one, recovery needs the exact salt as well as the password, so write it down separately too. It is not a repeat of the password and must not equal it. If unsure, leave it empty.",
        "crypt_obscured_hint": "On this computer the password and salt are stored in ZsSync's owner-only config file in obscured form (hidden, not real encryption). Anyone who obtains that file may obtain the encrypted folder's key, so treat the config file as a secret.",
        "crypt_recovery_mode": "Reconnect an existing encrypted folder (an older password/salt is allowed)",
        "crypt_weak_ack": "I understand this is a weak password and want to continue anyway.",
        "crypt_weak_warning": "Warning: this is a weak password (common, predictable or too simple). A stronger, long passphrase is recommended.",
        "err_crypt_password_short": "A new encryption password must be at least 12 characters.",
        "err_crypt_password_mismatch": "The password and its confirmation do not match. Type both again, exactly the same.",
        "err_crypt_salt_equals_password": "The salt must not equal the password. Choose a different salt or leave the salt field empty.",
        "err_crypt_weak_unconfirmed": "A weak password is accepted only with the separate confirmation checkbox ticked.",
        "share_default_restricted_note": "Restricted sharing is the default. A public link is created only if you choose it explicitly.",
        "unshare_confirm": "Revoke the sharing link for {path}? The link will stop working. Important: people you previously invited by e-mail do NOT lose access this way; remove them separately on the provider's web interface.",
        "unshare_done": "Sharing link revoked: {path}. People invited by e-mail may keep access; check and remove them separately on the provider's web interface.",
        "instance_lock_failed": "ZsSync could not lock its own instance, so it will not start (this prevents two instances running at once). Check that ZsSync's data folder is writable, then try again.",
        "duplicate_title": "Old ZsSync instance / duplicate mount",
        "duplicate_offer": "I found an old ZsSync instance or a duplicate/orphan mount running:\n{items}\n\nStop these? I stop only the listed processes (SIGTERM) and delete no files. If an upload is running in them it may be interrupted, so say yes only if that is acceptable. I re-check the remaining mounts afterwards.",
        "duplicate_cleaned": "Old instance/duplicate mount stopped: {count} process(es).",
        "duplicate_remaining": "Not every old process stopped ({count} remain). I will not remount the duplicated account while this persists.",
        "duplicate_kept": "OK, I will not touch them. I will not remount the duplicated account while the duplication persists.",
        "duplicate_gui_item": "old ZsSync instance (PID {pid})",
        "duplicate_mount_item": "duplicate mount: {remote} → {mount} (PID {pid})",
        "orphan_mount_item": "orphan mount for an unknown account: {remote} → {mount} (PID {pid})",
        "sync_stopped_battery": "I stopped the running automatic sync because the battery is low. It resumes on charger.",
        "sync_stopped_sleep": "I stopped the running sync before sleep so it is not interrupted unchecked. It can be re-checked after wake.",
        "sleep_inhibitor_why": "Orderly ZsSync mount shutdown before sleep",
        "sleep_preparing": "Preparing for sleep: stopping mounts in an orderly way and remounting them after wake.",
        "sleep_unmount_failed": "Not every mount could be stopped before sleep ({count} remained), but I did not block sleep. I will re-check and remount them after wake.",
        "sleep_dirty_pending": "Changes to {count} file(s) had not uploaded before sleep. They stay safe in the cache and upload after wake and remount.",
        "sleep_remount_failed": "Not every mount could be restored after wake: {labels}. I will retry when the network is available.",
        "set_nemo_preview_title": "Provider previews in Nemo (item 46)",
        "set_custom_icon": "Set the provider's small preview as the icon in the mounted folder (custom-icon)",
        "set_custom_icon_hint": "Applies only to pictures inside ZsSync mounts: the provider small preview for Google Drive, OneDrive and Box, and only an already downloaded or pinned copy for MEGA and NAS. It downloads no whole file and does not touch local-file previews. Turning it off removes the icon metadata I set.",
        "set_thumbnailer": "Enable the experimental own thumbnailer (off by default)",
        "set_thumbnailer_hint": "Warning: a thumbnailer applies system-wide per MIME type. The helper delegates outside mounts to the system preview maker, but this is not yet proven in Nemo, and the cloud folders' thumbnail opt-out may mean it is never called there. Enable it only if you understand this; turning it off removes the registration.",
        "set_thumbnailer_done": "Experimental thumbnailer setting done. Restart Nemo to see whether it uses it.",
        "set_thumbnailer_failed": "The thumbnailer setting could not be completed; local previews are unchanged.",
        "app_subtitle": "Cloud sync for Linux",
        "accounts_heading": "Accounts",
        "accounts_subheading": "Connected cloud services and storage",
        "accounts_search": "Search accounts…",
        "set_theme": "Theme",
        "theme_auto": "System",
        "theme_light": "Light",
        "theme_dark": "Dark",
        "set_hint_theme": "How ZsSync looks. System follows the system light/dark setting; applies immediately on save.",
        "set_font_size": "Font size",
        "font_follow_system": "Follow the system",
        "font_size_percent": "{percent}%",
        "font_preview": "This is how text looks in ZsSync.",
        "set_hint_font_size": "By default I follow the system font family, font size and text scale. Turn off following the system to set the font size relative to the system size with the slider; it applies immediately on save, in every view and dialog.",
        "add_service": "Add a new service",
        "add_service_hint": "Google Drive, OneDrive, MEGA, Box, own NAS, encrypted folder",
        "storage_percent_used": "{percent}% used",
        "card_last_sync": "Last sync: {when}",
        "card_never_synced": "Never synced yet",
        "card_mounted": "● Mounted",
        "card_not_mounted": "○ Not mounted",
        "files_state_pinned": "📌 Pinned, available offline",
        "files_state_synced": "✓ Synced",

        "nas_protocol": "NAS type:",
        "nas_address": "Address (e.g. https://nas.local:5006/dav or nas.local):",
        "nas_user": "User name:",
        "nas_password": "Password:",
        "nas_folder": "Folder on the NAS (optional, e.g. Shared/ZsSync):",
        "nas_hint": "The password goes only into ZsSync's own owner-only config file, in obscured form (hidden, not real encryption), never into a log or the command line. For WebDAV enter the full address (https recommended); for SMB/SFTP the host name or IP address, with a port if needed (e.g. nas.local:2222). For SFTP I pin the server key on first connection and refuse later key changes; do the first connection on a trusted network.",
        "btn_test_connection": "Test connection",
        "nas_testing": "Testing the connection…",
        "nas_test_ok": "The connection works. You can continue to save.",
        "nas_test_failed": "The connection failed. Check the address, type, user name and password, and that the NAS is reachable on this network.",
        "err_nas_fields": "Fill in the NAS address, user name and password, and check the address format. WebDAV needs a full http(s) address; SMB/SFTP a host name or IP address (a port is allowed). The folder is optional but must not contain a “..” part.",
        "wizard_waiting_nas": "Connecting to the NAS with the details you gave…",
        "wizard_intro_nas": "Connect your own NAS over WebDAV, SMB or SFTP.",
        "help_search": "Search the help…",
        "help_no_results": "No results for this search.",
        "help_sec_start_title": "Getting started",
        "help_sec_start_body": "ZsSync shows your cloud and NAS folders in the file manager sidebar. Files download only when opened; nothing downloads on its own. Add an account in the Accounts view with the “Add a new service” card or the wizard. You can have several accounts, even with the same provider.",
        "help_sec_requirements_title": "System requirements",
        "help_sec_requirements_body": "ZsSync works on the major Linux distributions with a .deb package: Ubuntu and Ubuntu-based systems (for example Linux Mint 22 or newer, Kubuntu) and Debian-based systems, on a 64-bit Intel/AMD (amd64) computer. It needs an Ubuntu 24.04-based or newer system where the python3-pyqt6 package is available; on older systems — for example Linux Mint 21.3 — that package is missing, so the .deb install stops with an unmet-dependency error. Upgrade the system first in that case. File-manager integration works in Nemo, Nautilus (GNOME) and Dolphin (KDE). The install.sh installer checks dependencies before copying anything and explains plainly if something is unavailable.",
        "help_sec_providers_title": "Connecting each provider",
        "help_sec_providers_body": "Google Drive: your own OAuth client is recommended because Google limits the shared client. The wizard walks you through Google Cloud Console step by step; the Client ID and secret stay on this computer. If Google warns the app is unverified: Advanced → Continue → Allow; it is your own app.\nOneDrive: sign in in the browser on Microsoft's page, then check the selected drive name and e-mail.\nMEGA: e-mail and password, two-factor code supported. The password is stored obscured and the two-factor code as plain text in the owner-only config file, so treat that file like a password.\nBox: sign in in the browser on Box's own page; ZsSync never sees your password.",
        "help_sec_nas_title": "Own NAS (WebDAV, SMB, SFTP)",
        "help_sec_nas_body": "Choose “Own NAS”, then the protocol: WebDAV, SMB or SFTP. For WebDAV enter the full address (e.g. https://nas.local:5006/dav); for SMB/SFTP the host name or IP address, with a port if needed. Optionally pick which folder on the NAS to mount. Before saving, “Test connection” checks the details without saving anything. The password is stored obscured in the owner-only config file and never reaches a log. For SFTP the server key is pinned on first connection and later key changes are refused. A NAS account mounts, pins and syncs like the others; ZsSync gives no sharing link or trash for NAS, use the NAS interface for those. Storage figures are shown only if the server reports them.",
        "help_sec_files_title": "Opening, pinning and freeing files",
        "help_sec_files_body": "Opening a file downloads it into the cache, and your changes upload back. Right-click in the file manager, or use the Files view, to pin it (“Always keep on this device”) so it stays available offline; pinned copies refresh automatically when the cloud copy changes. “Free up space” deletes the local copy; the file in the cloud or on the NAS stays. An un-uploaded change is never deleted: freeing is refused until the upload happens. Status emblems in Nemo and Nautilus: green tick = also on this computer, cloud = cloud only, arrows = syncing, red = error or conflict. In Dolphin the right-click ZsSync menu and the sidebar entry work; status emblems do not appear there. In the Files view, right-click to open, pin, free up space, share, see versions and trash, rename and delete; you can select several items, sort and filter, search the whole account, and drag files in to upload.",
        "help_sec_share_title": "Sharing and revoking",
        "help_sec_share_body": "For Google Drive, OneDrive and Box you can get a sharing link: restricted (invited people only), public view or public edit, or invite someone by e-mail to view or edit. Restricted is the default; a public link is created only if you choose it, and I always ask for confirmation before sending. Whatever the provider does not allow is stated in the dialog. After revoking, the link stops working, but people invited by e-mail may keep access; remove them on the provider's website. ZsSync gives no sharing link for MEGA, NAS or the encrypted folder.",
        "help_sec_crypt_title": "Encrypted folder",
        "help_sec_crypt_body": "The encrypted folder's contents are encrypted before upload: the provider sees only encrypted files and names. Nobody can recover the password; if you forget it, the files become permanently inaccessible, so write it down somewhere safe. The salt is a separate secret, not a password confirmation. On a new computer, reconnect with the same base account, folder name and password (and salt, if there was one). On this computer the password is stored obscured in the owner-only config file.",
        "help_sec_sync_title": "Local sync folder",
        "help_sec_sync_body": "In the Sync folders view you can sync a local folder both ways with an account folder. Before the first sync I show a preview and start only after your approval. On conflict both versions are kept: one becomes the original, the other a conflict copy. Deletions are backed up; nothing is silently lost. Exclusion patterns say what not to sync; excluding secret files (e.g. .env, *.key) is mandatory and cannot be turned off.",
        "help_sec_space_title": "Space limit and cache",
        "help_sec_space_body": "In Settings you can cap how much space the cache may use on this computer; the limit is shared between accounts. Pinned copies count separately. Browsing and previews never download a whole file: thumbnails come from the provider's small preview where available. When the cache fills, the oldest already-uploaded files are freed; an un-uploaded change is never deleted.",
        "help_sec_settings_title": "Theme and settings",
        "help_sec_settings_body": "In Settings you can choose the theme: System, Light or Dark; it applies immediately on save, without a restart. Font size (follows the system by default, adjustable with a slider), language, space limit, notifications, automatic mounting and sync, exclusion patterns and thumbnail settings live there too.",
        "help_sec_update_title": "Updates",
        "help_sec_update_body": "When a new release is available I tell you, and you choose: Install or Not now. Installing downloads the package from the pinned GitHub release, checks its size, checksum and package data, stops the mounts, installs with the system password prompt, and restarts the program. There is never a silent system update, and the password is never bypassed. You can also check manually in About and Settings.",
        "help_sec_sleep_title": "Sleep and wake",
        "help_sec_sleep_body": "Before sleep I stop the mounts in an orderly way so the computer does not hang or drain; un-uploaded changes stay safe in the cache. After wake I remount them, retrying as needed until the network is back. If something fails I tell you, and the Activity view and the log have the details.",
        "help_sec_thumbs_title": "Thumbnails and previews",
        "help_sec_thumbs_body": "Browsing never downloads a whole file for a preview. For Google Drive, OneDrive and Box I use the provider small preview image in the Files view and as the icon in the mounted folder; this can be switched in Settings. MEGA and NAS offer no provider preview, so there only already downloaded or pinned files get a thumbnail and cloud-only files keep the generic icon. In cloud folders previews are off by default so the file manager does not download whole files either. The experimental own thumbnailer is off by default and works only on image files, with time and size limits.",
        "help_sec_trouble_title": "Troubleshooting",
        "help_sec_trouble_body": "Connection error: check the internet or network connection and the sign-in details; for NAS also the address, protocol and port. With Google Drive the shared-client limit can cause failures; your own OAuth client avoids that.\nStuck mount: stop it in the Accounts view, then mount again. If an old instance or duplicate mount is running, I offer to stop it at startup.\nLog location: ~/.local/share/zssync/logs/zssync.log, with a separate rclone log per account in the same place. The log contains no secrets.\nIf a file does not upload, check the Activity view and the free space on this computer and in the storage.\nInstall failure mentioning the python3-pyqt6 dependency: the system is too old, an Ubuntu 24.04-based or newer system is required (see System requirements).",
        "help_sec_safety_title": "Safety and privacy",
        "help_sec_safety_body": "No telemetry: your data goes only to the provider or NAS you connected, and the update check to GitHub. Sign-in data is stored in the owner-only config file; passwords in obscured form (hidden, not real encryption), so treat the config file as a secret. The installer never runs a system update.",
        "set_group_general_desc": "Language, appearance, font size and basic behaviour.",
        "set_group_space_desc": "How much space the cache may use on this computer.",
        "set_group_sync_desc": "Automatic mounting, sync and battery saving.",
        "set_group_safety_desc": "Delete protection and keeping backup versions.",
        "set_thumbnail_desc": "Preview images in the file manager, without downloading whole files.",
        "set_group_advanced_desc": "Rarely needed settings, such as exclusion patterns.",
        "set_advanced_toggle": "Show advanced settings",
        "wizard_welcome_title": "Welcome to ZsSync",
        "wizard_welcome_body": "This wizard walks you through connecting a cloud account or your own NAS.\n\n1. Choose the provider.\n2. Sign in on the provider's own page, or enter your NAS details.\n3. Set how much space the cache may use on this computer.\n4. You get a summary at the end.\n\nYour files download only when opened; nothing downloads on its own. You can quit at any time and no half-finished connection remains.",
        "wizard_provider_desc_drive": "Google Drive: documents and files in Google's cloud. Your own OAuth client is recommended.",
        "wizard_provider_desc_onedrive": "OneDrive: Microsoft's cloud, sign-in in the browser.",
        "wizard_provider_desc_mega": "MEGA: e-mail and password, two-factor code supported.",
        "wizard_provider_desc_box": "Box: sign-in in the browser, on Box's own page.",
        "wizard_provider_desc_nas": "Own NAS: your own network storage over WebDAV, SMB or SFTP.",
        "wizard_signin_steps_title": "Sign-in steps",
        "wizard_signin_steps_oauth": "1. Next opens the provider's sign-in page in your browser.\n2. Sign in there and allow access.\n3. Then come back here; connecting continues on its own. ZsSync never sees your password.",
        "wizard_signin_steps_mega": "1. Enter your MEGA e-mail address and password.\n2. If you use two-factor sign-in, enter the code too.\n3. Next checks the sign-in.",
        "wizard_signin_steps_nas": "1. Choose the protocol and enter the NAS address.\n2. Enter the user name and password.\n3. Test connection checks the details without saving anything.",
        "wizard_space_title": "Space limit on this computer",
        "wizard_space_body": "The cache may use at most this much space for all your accounts together. Pinned copies count separately. You can change it later in Settings.",
        "wizard_space_label": "Cache limit (GB):",
        "wizard_summary_title": "Summary",
        "wizard_summary_body": "Account: {label}\nProvider: {provider}\nCache limit: {gb} GB\n\nThe folder appears in the file manager sidebar. Files download only when opened; pin what you want available offline with a right-click.",
        "help_sec_first_title": "First steps for new users",
        "help_sec_first_body": "1. Start the wizard in the Accounts view and choose the provider.\n2. Sign in on the provider's own page in the browser (for MEGA and NAS, enter the details in the wizard).\n3. After connecting, your folder appears in the file manager sidebar.\n4. Open a file: only then does it download. Browsing downloads nothing.\n5. Pin what you want without internet with a right-click: Always keep on this device.\n6. Set the space limit and theme in Settings.",
        "help_sec_google_title": "Google Drive step by step",
        "help_sec_google_body": "1. Choose Google Drive in the wizard.\n2. Making your own OAuth client following the wizard steps is recommended, because Google limits the shared client.\n3. Paste the Client ID and secret; they stay on this computer.\n4. Next opens Google sign-in in the browser. If it warns the app is unverified: Advanced → Continue → Allow. It is your own app.\n5. After allowing access, come back to ZsSync and connecting finishes on its own.",
        "help_sec_onedrive_title": "OneDrive step by step",
        "help_sec_onedrive_body": "1. Choose OneDrive in the wizard.\n2. Next opens Microsoft sign-in in the browser.\n3. Sign in and allow access.\n4. If you have several drives, the program asks which one to mount; check the name and e-mail.\n5. The folder then appears in the file manager sidebar.",
        "help_sec_mega_title": "MEGA step by step",
        "help_sec_mega_body": "1. Choose MEGA in the wizard.\n2. Enter your e-mail address and password.\n3. If you use two-factor sign-in, enter the code too; codes expire quickly, so use a fresh one.\n4. Next checks the sign-in.\nThe password is stored obscured and the two-factor code as plain text in the owner-only config file, so treat that file like a password.",
        "help_sec_box_title": "Box step by step",
        "help_sec_box_body": "1. Choose Box in the wizard.\n2. Next opens Box sign-in in the browser.\n3. Sign in and allow access; ZsSync never sees your password.\n4. The folder then appears in the file manager sidebar.",
        "help_sec_faq_title": "Common questions and problems",
        "help_sec_faq_body": "Why does not every file download? That is the point: files download only when opened or pinned, so they use little space.\nThe folder is missing from the sidebar: check in the Accounts view whether it is mounted, and mount it again.\nSign-in expired: reconnect the account with the wizard; your files stay.\nGoogle error about the shared client: make your own OAuth client following the wizard steps.\nA file will not open: check the internet connection and free space.\nThe thumbnail is missing: MEGA and NAS give no provider preview, so there only already downloaded files get one.\nWhere do my changes go? Into the cache when opened, uploaded to the cloud when saved; follow it in the Activity view.",
        "files_search_account": "Search the whole account…",
        "files_filter_all": "All items",
        "files_filter_pinned": "Pinned only",
        "files_filter_cloud": "Cloud only",
        "files_filter_folders": "Folders only",
        "files_filter_files": "Files only",
        "files_open_item": "Open",
        "files_preview": "Preview",
        "files_preview_none": "No preview image for this item. The whole file was not downloaded.",
        "files_rename": "Rename…",
        "files_rename_title": "Rename",
        "files_rename_label": "New name:",
        "files_delete": "Delete…",
        "files_delete_confirm": "Really delete? The deletion also happens in the cloud and syncs. Items: {count}",
        "files_versions_trash": "Trash and earlier versions…",
        "files_selected_count": "{count} items selected",
        "files_action_done": "Done: {count} items.",
        "files_action_failed": "Not every item succeeded: {count} errors. Details in the Activity view and the log.",
        "files_drop_hint": "Drag files here to upload; drag selected items out to a folder to download.",
        "files_upload_confirm": "Upload {count} items to: {folder}. Continue?",
        "files_upload_done": "Uploaded: {count} items.",
        "files_name_exists": "An item with this name already exists here: {name}. Nothing was overwritten.",
        "files_invalid_name": "The name cannot be empty and cannot contain a / character.",
        "files_rename_pinned": "I do not rename a pinned item, because the pinned copy would lose its link. Free up space first, rename, then pin again.",
        "about_license": "Licence: MIT. Created by Zsolt Tari.",
        "about_author": "Created by Zsolt Tari",
        "update_unmount_busy": "A mount could not be stopped before installing the update; an open file or program is probably using it. Close files and programs opened from the cloud folder, then try again. The current version still works unchanged. Try again?",
    },
}


def t(lang: str, key: str, **fmt) -> str:
    """Translate via core.tr, falling back to the built-in 0.5.0 table.

    App-owned safety texts (_APP_TEXT) win over every other table.
    """
    text = _APP_TEXT.get(lang, {}).get(key) or _APP_TEXT["en"].get(key)
    if text is None:
        text = core.tr(lang, key)
    if text == key:
        text = _FALLBACK.get(lang, {}).get(key) or _FALLBACK["en"].get(key) or key
    if fmt:
        try:
            text = text.format(**fmt)
        except (KeyError, IndexError, ValueError):
            pass
    # Never show a raw {placeholder} to the user if a caller (or a backend
    # error) did not supply that value.
    if "{" in text:
        import re
        text = re.sub(r"\s*\{\w+\}", "", text)
    return text


def ask_yes_no(parent, title: str, text: str, default_no: bool = False) -> bool:
    """Yes/No question with buttons in the UI language (item 36).

    ask_yes_no() shows Qt's untranslated "Yes"/"No" on a
    Hungarian UI because no Qt translation catalogue is loaded.
    """
    lang = None
    widget = parent
    while widget is not None and lang is None:
        lang = getattr(widget, "lang", None)
        widget = widget.parent() if hasattr(widget, "parent") else None
    lang = lang or "en"
    box = QMessageBox(QMessageBox.Icon.Question, title, text,
                      QMessageBox.StandardButton.NoButton, parent)
    yes = box.addButton(t(lang, "btn_yes"),
                        QMessageBox.ButtonRole.YesRole)
    no = box.addButton(t(lang, "btn_no"),
                       QMessageBox.ButtonRole.NoRole)
    box.setDefaultButton(no if default_no else yes)
    box.exec()
    return box.clickedButton() is yes



def ask_yes_no_cancel(parent, lang: str, title: str, text: str):
    """Yes/No/Cancel with localised buttons; None means cancel."""
    box = QMessageBox(QMessageBox.Icon.Question, title, text,
                      QMessageBox.StandardButton.NoButton, parent)
    yes = box.addButton(t(lang, "btn_yes"), QMessageBox.ButtonRole.YesRole)
    no = box.addButton(t(lang, "btn_no"), QMessageBox.ButtonRole.NoRole)
    box.addButton(t(lang, "btn_cancel"),
                  QMessageBox.ButtonRole.RejectRole)
    box.setDefaultButton(no)
    box.exec()
    clicked = box.clickedButton()
    if clicked is yes:
        return True
    if clicked is no:
        return False
    return None

def modal_parent(window):
    """Parent for a message box that must stay reachable (item 56).

    Live freeze 2026-12-25: a manual update check started from the
    modal About dialog finished in a worker, and its result box was
    parented to the main window -- behind the still-open modal
    About dialog, so nothing could be clicked and the app looked
    frozen. Parenting to the active modal widget keeps the box on
    top of the dialog that started the check.
    """
    try:
        modal = QApplication.activeModalWidget()
    except Exception:
        modal = None
    return modal if modal is not None else window


# ---------------------------------------------------------------------------
# Readable type + windows that fit the screen (0.5.2, kept in 0.5.3).
#
# Live report: the letters are far too
# small) and clipped buttons/text. Root cause: Qt does not read
# Cinnamon's text-scaling-factor (1.2 on his machine) or the system
# font size the way GTK does, so the app rendered at Qt's small
# default while every native app was larger. Fix: read the desktop
# setting ourselves and apply it, with an 11pt floor so the default
# is readable even at scale 1.0.
# ---------------------------------------------------------------------------

def _gsettings_get(schema: str, key: str) -> str | None:
    """One desktop setting, gsettings first, dconf as fallback.

    Item 73 (live, 1.2.5): the font size came back small after a
    restart/update. A single read path that fails or returns the
    schema default in that moment must not shrink the interface,
    so a failed gsettings read falls back to reading the same
    value from dconf directly.
    """
    exe = shutil.which("gsettings")
    if exe:
        try:
            res = subprocess.run([exe, "get", schema, key],
                                 capture_output=True, text=True,
                                 timeout=5)
            if res.returncode == 0:
                value = res.stdout.strip().strip("'\"")
                if value:
                    return value
        except (OSError, subprocess.TimeoutExpired):
            pass
    dconf = shutil.which("dconf")
    if dconf:
        path = "/" + schema.replace(".", "/") + "/" + key
        try:
            res = subprocess.run([dconf, "read", path],
                                 capture_output=True, text=True,
                                 timeout=5)
            if res.returncode == 0:
                return res.stdout.strip().strip("'\"") or None
        except (OSError, subprocess.TimeoutExpired):
            pass
    return None


_FONT_SCHEMAS = ("org.cinnamon.desktop.interface",
                 "org.gnome.desktop.interface")


def _font_cache_file() -> Path:
    data_home = Path(os.environ.get("XDG_DATA_HOME")
                     or Path.home() / ".local" / "share")
    return data_home / "zssync" / "font-cache.json"


def _read_font_cache() -> dict:
    try:
        data = json.loads(
            _font_cache_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_font_cache(scale: float, family, size) -> None:
    """Remember the last system font actually read (item 73).

    Only a value read from the desktop is stored, and it is only
    used when a later read fails completely -- an explicit system
    value (including scale 1.0) always wins over the cache, so
    resetting the system scale still takes effect.
    """
    cached = _read_font_cache()
    if (cached.get("scale") == scale
            and cached.get("family") == family
            and cached.get("size") == size):
        return  # unchanged: do not rewrite every minute
    try:
        target = _font_cache_file()
        if target.is_symlink() or target.parent.is_symlink():
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        core._atomic_write(
            target,
            json.dumps({"scale": scale, "family": family,
                        "size": size}),
            0o600, base=target.parent.parent)
    except (OSError, ValueError):
        pass


def _parse_text_scale(value) -> float | None:
    try:
        scale = float(value)
    except (TypeError, ValueError):
        return None
    if 0.5 <= scale <= 3.0:
        return min(2.0, max(0.8, scale))
    return None


def _read_system_text_scale() -> float | None:
    """Scale from the desktop, or None when nothing could be read."""
    scales = []
    for schema in _FONT_SCHEMAS:
        scale = _parse_text_scale(
            _gsettings_get(schema, "text-scaling-factor"))
        if scale is not None:
            scales.append(scale)
    if not scales:
        return None
    for scale in scales:
        if abs(scale - 1.0) > 0.001:
            return scale
    return scales[0]


def system_text_scale() -> float:
    """Desktop text scaling (Cinnamon/GNOME), clamped to a sane range.

    Item 67: both schemas are read, a non-default scale in either
    one wins. Item 73: when the desktop value cannot be read at
    all (early autostart, broken session bus), the last scale
    actually read is reused instead of silently shrinking to 1.0;
    an explicit system value always wins over that cache.
    ZSSYNC_FONT_SCALE overrides it (tests/screenshots).
    """
    raw = os.environ.get("ZSSYNC_FONT_SCALE")
    if raw:
        scale = _parse_text_scale(raw)
        if scale is not None:
            return scale
    scale = _read_system_text_scale()
    if scale is not None:
        family, size = _read_system_font()
        _write_font_cache(scale, family, size)
        return scale
    cached = _parse_text_scale(_read_font_cache().get("scale"))
    if cached is not None:
        log.warning("font: system scale unreadable, reusing last "
                    "known scale %.2f", cached)
        return cached
    return 1.0


def parse_font_name(value) -> tuple[str | None, float | None]:
    """(family, point size) from a desktop font-name ('Ubuntu 11')."""
    if not value or not isinstance(value, str):
        return None, None
    parts = value.strip().rsplit(None, 1)
    if len(parts) == 2:
        try:
            size = float(parts[1])
        except ValueError:
            size = None
        if size is not None and 6.0 <= size <= 32.0:
            return parts[0].strip() or None, size
    return value.strip() or None, None


def _kde_system_font() -> tuple[str | None, float | None]:
    """KDE font from kdeglobals ([General] font=Family,Size,...)."""
    config_home = Path(os.environ.get("XDG_CONFIG_HOME")
                       or Path.home() / ".config")
    try:
        text = (config_home / "kdeglobals").read_text(
            encoding="utf-8", errors="replace")
    except OSError:
        return None, None
    section = ""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section = stripped[1:-1]
        elif section == "General" and stripped.startswith("font="):
            parts = stripped[5:].split(",")
            if len(parts) >= 2:
                try:
                    size = float(parts[1])
                except ValueError:
                    size = None
                if size is not None and 6.0 <= size <= 32.0:
                    return parts[0].strip() or None, size
            return parts[0].strip() or None, None
    return None, None


def _read_system_font() -> tuple[str | None, float | None]:
    """Desktop font family and point size, Cinnamon schema first."""
    fallback = (None, None)
    for schema in _FONT_SCHEMAS:
        family, size = parse_font_name(
            _gsettings_get(schema, "font-name"))
        if size is not None:
            return family, size
        if family and fallback[0] is None:
            fallback = (family, None)
    if fallback[0] is None:
        kde_family, kde_size = _kde_system_font()
        if kde_size is not None or kde_family:
            return kde_family, kde_size
    return fallback


def system_font() -> tuple[str | None, float | None]:
    """System font, with the last known value as failure fallback."""
    family, size = _read_system_font()
    if size is not None:
        return family, size
    cached = _read_font_cache()
    cached_size = cached.get("size")
    if isinstance(cached_size, (int, float)) \
            and 6.0 <= float(cached_size) <= 32.0:
        return (family or cached.get("family") or None,
                float(cached_size))
    return family, size


def system_font_point_size() -> float | None:
    """Point size from the desktop font-name (e.g. 'Ubuntu 11')."""
    return system_font()[1]


def system_font_size_pt(app=None) -> float:
    """Effective system type size: font size x text scale, 11pt floor."""
    base = system_font_point_size()
    if base is None and app is not None:
        base = app.font().pointSizeF()
    if not base or base <= 0:
        base = 11.0
    return min(24.0, max(11.0, base) * system_text_scale())


def font_size_pt(app, font_scale_percent: int = 0) -> float:
    """Chosen type size: system size, or a percentage of it (item 67)."""
    system_pt = system_font_size_pt(app)
    try:
        percent = int(font_scale_percent or 0)
    except (TypeError, ValueError):
        percent = 0
    if percent == 0:
        return system_pt
    percent = min(150, max(80, percent))
    return min(30.0, max(8.0, system_pt * percent / 100.0))


def apply_system_font(app: QApplication,
                      font_scale_percent: int = 0) -> QFont:
    """Apply the system font family/size/scale (items 67, 73).

    ``font_scale_percent`` 0 follows the system exactly; 80-150
    scales relative to the system size. Applied app-wide, so every
    view and dialog follows; the stylesheet title sizes are rebuilt
    from the same base size in ``build_stylesheet``. The log line
    records what was read, so a wrong size is diagnosable.
    """
    font = QFont(app.font())
    family, _size = system_font()
    if family:
        font.setFamily(family)
    target = font_size_pt(app, font_scale_percent)
    font.setPointSizeF(target)
    app.setFont(font)
    log.info("font: family=%s size=%.1fpt system_scale=%.2f "
             "choice=%s", font.family(), target,
             system_text_scale(),
             "system" if not font_scale_percent
             else f"{int(font_scale_percent)}%")
    return font


def fit_window(widget: QWidget, width: int, height: int,
               parent: QWidget | None = None) -> None:
    """Size a window to the wanted size, capped to the screen, centred.

    Nothing may hang off the screen edge (the 0.5.1 clipping report):
    the window is at most 94% of the available geometry and is
    centred on its parent window when there is one, else the screen.
    """
    screen = None
    if parent is not None:
        screen = parent.screen()
    if screen is None:
        screen = widget.screen() or QApplication.primaryScreen()
    if screen is None:
        widget.resize(width, height)
        return
    avail = screen.availableGeometry()
    # A generous minimum must never push the window off a smaller
    # screen (item 9): cap the minimum to the available area too.
    widget.setMinimumSize(
        min(widget.minimumWidth(), max(320, avail.width())),
        min(widget.minimumHeight(), max(280, avail.height())))
    w = min(width, max(320, int(avail.width() * 0.94)))
    h = min(height, max(280, int(avail.height() * 0.94)))
    widget.resize(w, h)
    if parent is not None and parent.isVisible():
        centre = parent.frameGeometry().center()
    else:
        centre = avail.center()
    frame = widget.frameGeometry()
    frame.moveCenter(centre)
    # Keep the whole frame inside the available area.
    x = min(max(frame.x(), avail.x()), avail.x() + avail.width() - w)
    y = min(max(frame.y(), avail.y()), avail.y() + avail.height() - h)
    widget.move(max(avail.x(), x), max(avail.y(), y))


def find_assets_dir() -> Path | None:
    here = Path(__file__).resolve().parent
    candidates = [
        here / "assets",
        Path.home() / ".local" / "lib" / "zssync" / "assets",
        Path("/usr/lib/zssync/assets"),
        Path("/usr/share/zssync/assets"),
    ]
    for cand in candidates:
        if cand.is_dir():
            return cand
    return None


def find_icon() -> Path | None:
    """ZsSync's own icon file, PNG first (item 15).

    Qt renders SVG tray icons only with the QtSvg plugin; without it
    the tray/notification showed a generic gear/lightbulb. PNG sizes
    ship in assets/, so the icon is ours in every state.
    """
    icon = core.find_app_icon()
    if icon is not None:
        return icon
    assets = find_assets_dir()
    if assets is not None and (assets / "zssync.svg").exists():
        return assets / "zssync.svg"
    here = Path(__file__).resolve().parent
    cand = here / "zssync.svg"
    return cand if cand.exists() else None


def app_qicon() -> QIcon:
    """ZsSync icon: theme name first, shipped PNGs as fallback.

    Cinnamon's tray (StatusNotifier) resolves the icon by theme
    name; a QIcon built only from files can fall back to a generic
    gear there (item 30, live 0.5.5) even though notifications
    showed the right icon. ``zssync`` is installed into the hicolor
    theme by the .deb and by install_app_icons() at startup.
    """
    themed = QIcon.fromTheme("zssync")
    if not themed.isNull():
        return themed
    icon = QIcon()
    assets = find_assets_dir()
    if assets is not None:
        for size in (16, 22, 24, 32, 48, 64, 128, 256):
            cand = assets / f"zssync-{size}.png"
            if cand.is_file():
                icon.addFile(str(cand))
    if icon.isNull():
        single = find_icon()
        if single is not None:
            icon = QIcon(str(single))
    return icon


def state_qicon(state: str) -> QIcon:
    """Tray icon for a state: app icon, or emblem variant on error."""
    assets = find_assets_dir()
    if state in ("error", "sync"):
        themed = QIcon.fromTheme(f"emblem-zssync-{state}")
        if not themed.isNull():
            return themed
        if assets is not None:
            cand = assets / f"emblem-zssync-{state}-48.png"
            if cand.is_file():
                return QIcon(str(cand))
    return app_qicon()


def provider_qicon(provider: str) -> QIcon:
    """Shipped provider icon (assets/zssync-<provider>-*.png)."""
    name = {"drive": "drive", "onedrive": "onedrive", "mega": "mega",
            "box": "box", "crypt": "crypt"}.get(provider or "")
    if name:
        themed = QIcon.fromTheme(f"zssync-{name}")
        if not themed.isNull():
            return themed
        assets = find_assets_dir()
        if assets is not None:
            icon = QIcon()
            for size in (32, 48, 64, 128):
                cand = assets / f"zssync-{name}-{size}.png"
                if cand.is_file():
                    icon.addFile(str(cand))
            if not icon.isNull():
                return icon
    return app_qicon()


def is_dark_theme(palette=None) -> bool:
    """Follow the system theme: dark when the window colour is dark."""
    try:
        if palette is None:
            app = QApplication.instance()
            palette = app.palette() if app is not None else None
        if palette is None:
            return False
        return palette.color(QPalette.ColorRole.Window).lightness() < 128
    except Exception:
        return False


def build_stylesheet(dark: bool, base_pt: float = 11.0) -> str:
    """1.1.2 interface refresh: rounded cards, sidebar, roomy layout.

    Colours follow the system light/dark theme; no fixed light-only
    palette. Title/heading/card sizes derive from the chosen base
    type size (item 67), so the system font scale and the Settings
    font-size slider scale every view, not just body text.
    """
    try:
        base = float(base_pt)
    except (TypeError, ValueError):
        base = 11.0
    base = min(30.0, max(8.0, base))
    title_pt = round(base * 1.45, 1)
    heading_pt = round(base * 1.27, 1)
    card_pt = round(base * 1.09, 1)
    pad_v = max(6, round(base * 0.65))
    pad_h = max(10, round(base * 1.25))
    btn_min = max(18, round(base * 1.7))
    if dark:
        bg, panel, card, border = "#12151d", "#1a1f2a", "#232a3a", "#46536e"
        text, muted, accent = "#eef1f6", "#9aa6b8", "#3d8bff"
        accent_soft, ok_bg, ok_text = "#173a2a", "#173a2a", "#5fd68b"
        hover, input_bg = "#262e3f", "#1a1f2a"
    else:
        bg, panel, card, border = "#e9edf4", "#dde5f0", "#ffffff", "#aebdd2"
        text, muted, accent = "#16233a", "#5b6b82", "#1f6fe0"
        accent_soft, ok_bg, ok_text = "#e3eefc", "#e2f4e7", "#177245"
        hover, input_bg = "#e8eef7", "#ffffff"
    return f"""
    QMainWindow, QDialog {{ background: {bg}; color: {text}; }}
    QWidget {{ color: {text}; }}
    QLabel {{ background: transparent; }}
    QLabel#muted {{ color: {muted}; }}
    QLabel#title {{ font-size: {title_pt}pt; font-weight: 700; }}
    QLabel#heading {{ font-size: {heading_pt}pt; font-weight: 700; }}
    QLabel#cardName {{ font-size: {card_pt}pt; font-weight: 700; }}
    QLabel#pillOk {{ background: {ok_bg}; color: {ok_text};
        border-radius: 9px; padding: 2px 10px; font-weight: 600; }}
    QLabel#pillOff {{ background: {hover}; color: {muted};
        border-radius: 9px; padding: 2px 10px; font-weight: 600; }}
    QFrame#sidebar {{ background: {panel}; border: none;
        border-right: 1px solid {border}; }}
    QFrame#card {{ background: {card}; border: 1px solid {border};
        border-radius: 14px; }}
    QFrame#helpCard {{ background: {card}; border: 1px solid {border};
        border-radius: 14px; }}
    QFrame#addCard {{ background: {panel};
        border: 2px dashed {border}; border-radius: 14px; }}
    QGroupBox {{ background: {card}; border: 1px solid {border};
        border-radius: 14px; margin-top: 20px;
        padding: 22px 16px 14px 16px; font-weight: 700; }}
    QGroupBox::title {{ subcontrol-origin: border;
        subcontrol-position: top left; left: 14px; top: 4px;
        background: {card}; border-radius: 6px;
        padding: 2px 8px; color: {text}; }}
    QCheckBox {{ spacing: 8px; padding: 3px 0; }}
    QListWidget#nav {{ background: transparent; border: none;
        outline: none; }}
    QListWidget#nav::item {{ border-radius: 10px; padding: 9px 10px;
        margin: 2px 4px; }}
    QListWidget#nav::item:hover {{ background: {hover}; }}
    QListWidget#nav::item:selected {{ background: {accent_soft};
        color: {accent}; font-weight: 700; }}
    QListWidget#cards {{ background: transparent; border: none; }}
    QListWidget#cards::item {{ background: transparent; padding: 0; }}
    QListWidget#cards::item:selected {{ background: transparent; }}
    QListWidget, QTreeWidget {{ background: {card};
        border: 1px solid {border}; border-radius: 12px;
        alternate-background-color: {panel}; outline: none; }}
    QListWidget::item {{ border-radius: 8px; padding: 4px; }}
    QListWidget::item:selected, QTreeWidget::item:selected {{
        background: {accent_soft}; color: {text}; }}
    QTreeWidget::item {{ padding: 5px 4px; }}
    QHeaderView::section {{ background: {panel}; color: {muted};
        border: none; border-bottom: 1px solid {border};
        padding: 7px 8px; font-weight: 600; }}
    QPushButton {{ background: {card}; border: 1px solid {border};
        border-radius: 9px; padding: {pad_v}px {pad_h}px; min-height: {btn_min}px; }}
    QPushButton:hover {{ background: {hover}; }}
    QPushButton:disabled {{ color: {muted}; }}
    QPushButton#primary {{ background: {accent}; color: #ffffff;
        border: 1px solid {accent}; font-weight: 700; }}
    QPushButton#primary:hover {{ background: {accent}; }}
    QPushButton#navBtn {{ background: transparent; border: none;
        text-align: left; padding: 9px 14px; border-radius: 10px; }}
    QPushButton#navBtn:hover {{ background: {hover}; }}
    QLineEdit, QComboBox, QSpinBox, QDoubleSpinBox, QPlainTextEdit {{
        background: {input_bg}; border: 1px solid {border};
        border-radius: 9px; padding: 6px 10px; }}
    QProgressBar {{ background: {hover}; border: none;
        border-radius: 4px; height: 8px; text-align: center; }}
    QProgressBar::chunk {{ background: {accent}; border-radius: 4px; }}
    QTabWidget::pane {{ border: none; background: transparent; }}
    QScrollArea, QAbstractScrollArea {{ border: none;
        background: transparent; color: {text}; }}
    QScrollArea > QWidget > QWidget {{ background: transparent; }}
    QWidget#page, QWidget#footerInner {{ background: transparent; }}
    QFrame#footer {{ background: {panel}; border: 1px solid {border};
        border-radius: 12px; }}
    QFrame#toolbar {{ background: {card}; border: 1px solid {border};
        border-radius: 14px; }}
    QTabWidget::tab-bar {{ alignment: left; }}
    QTabBar::tab {{ background: {panel}; color: {muted};
        border: 1px solid {border}; border-radius: 9px;
        padding: 7px 16px; margin-right: 6px; }}
    QTabBar::tab:selected {{ background: {accent_soft};
        color: {accent}; font-weight: 700; }}
    QCheckBox::indicator {{ width: 18px; height: 18px;
        border: 1px solid {border}; border-radius: 5px;
        background: {input_bg}; }}
    QCheckBox::indicator:checked {{ background: {accent};
        border-color: {accent}; }}
    QComboBox::drop-down {{ border: none; width: 26px; }}
    QPushButton#danger {{ color: #c0392b; }}
    QScrollBar:vertical {{ background: transparent; width: 10px;
        margin: 2px; }}
    QScrollBar::handle:vertical {{ background: {border};
        border-radius: 5px; min-height: 32px; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
        height: 0; }}
    QScrollBar:horizontal {{ background: transparent; height: 10px;
        margin: 2px; }}
    QScrollBar::handle:horizontal {{ background: {border};
        border-radius: 5px; min-width: 32px; }}
    QScrollBar::add-line:horizontal,
    QScrollBar::sub-line:horizontal {{ width: 0; }}
    QSlider::groove:horizontal {{ background: {hover}; height: 6px;
        border-radius: 3px; }}
    QSlider::handle:horizontal {{ background: {accent}; width: 18px;
        height: 18px; margin: -6px 0; border-radius: 9px;
        border: 2px solid {card}; }}
    QSlider::handle:horizontal:disabled {{ background: {muted}; }}
    QToolTip {{ background: {card}; color: {text};
        border: 1px solid {border}; border-radius: 8px;
        padding: 6px 9px; }}
    QMenu {{ background: {card}; border: 1px solid {border};
        border-radius: 10px; padding: 6px; }}
    QMenu::item {{ border-radius: 7px; padding: 6px 22px; }}
    QMenu::item:selected {{ background: {accent_soft}; }}
    """


def launcher_path() -> str:
    """Command for the autostart entry (may contain a space)."""
    for cand in (Path.home() / ".local" / "bin" / "zssync", Path("/usr/bin/zssync")):
        if cand.exists():
            return str(cand)
    return f"{sys.executable} {Path(__file__).resolve().with_name('zssync.py')}"


def nemo_exec_path() -> str:
    """Single executable path for Nemo actions (no arguments)."""
    for cand in (Path.home() / ".local" / "bin" / "zssync", Path("/usr/bin/zssync")):
        if cand.exists():
            return str(cand)
    return str(Path(__file__).resolve().with_name("zssync.py"))


def provider_label(lang: str, provider: str) -> str:
    if accounts_mod is not None:
        info = getattr(accounts_mod, "PROVIDERS", {}).get(provider) or {}
        label = info.get("label")
        if isinstance(label, dict):
            return label.get(lang) or label.get("en") or provider
        if isinstance(label, str) and label:
            return label
    if provider == "crypt":
        return t(lang, "crypt_title")
    return _PROVIDER_FALLBACK_LABELS.get(provider, provider)


def provider_info(provider: str) -> dict:
    if accounts_mod is not None:
        return dict(getattr(accounts_mod, "PROVIDERS", {}).get(provider) or {})
    return {}


def account_mount_path(account) -> Path:
    mount = getattr(account, "mount_path", None)
    if mount is not None:
        return Path(mount)
    return Path(getattr(account, "mount_point", "") or Path.home())


def format_ts(ts) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(float(ts)))
    except (TypeError, ValueError, OSError):
        return str(ts or "")


def format_about(lang: str, about: dict | None) -> str:
    if not about:
        return ""
    try:
        used = core.human_size(int(about.get("used") or 0))
        total = about.get("total")
        free = about.get("free")
        if total:
            free_text = core.human_size(int(free)) if free is not None else "?"
            return t(lang, "storage_used_free", used=used,
                     total=core.human_size(int(total)), free=free_text)
        return f"{t(lang, 'storage_label')} {used}"
    except (TypeError, ValueError):
        return ""


def read_activity_entries(paths, limit: int = 200) -> list[dict]:
    reader = getattr(core, "read_activity", None)
    if callable(reader):
        try:
            return list(reader(paths, limit=limit))
        except TypeError:
            return list(reader(paths))
    activity_file = getattr(paths, "activity_file", None) or (
        Path(paths.config_dir) / "activity.jsonl")
    entries: list[dict] = []
    try:
        lines = Path(activity_file).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            entries.append(item)
    return list(reversed(entries[-limit:]))


# ---------------------------------------------------------------------------
# Environment helpers (battery / network / wake / auto-sync decisions).
# Pure and injectable so they are unit-testable without hardware; the
# window only polls them on a slow timer (resource-friendly).
# ---------------------------------------------------------------------------

def read_battery_sysfs(root: Path | str = "/sys/class/power_supply") -> dict:
    """{present, percent, charging} from sysfs; percent None if unknown."""
    result = {"present": False, "percent": None, "charging": False,
              "source": "sysfs"}
    base = Path(root)
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return result
    ac_online = False
    for entry in entries:
        try:
            kind = (entry / "type").read_text(
                encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if kind == "Mains":
            try:
                ac_online = (entry / "online").read_text(
                    encoding="utf-8", errors="replace").strip() == "1"
            except OSError:
                pass
        elif kind == "Battery":
            result["present"] = True
            try:
                result["percent"] = int((entry / "capacity").read_text(
                    encoding="utf-8", errors="replace").strip())
            except (OSError, ValueError):
                pass
            try:
                status = (entry / "status").read_text(
                    encoding="utf-8", errors="replace").strip()
            except OSError:
                status = ""
            if status in ("Charging", "Full"):
                result["charging"] = True
    if ac_online:
        result["charging"] = True
    return result


def parse_upower_properties(props: dict) -> dict:
    """UPower DisplayDevice properties -> battery dict.

    State: 1=charging, 2=discharging, 3=empty, 4=fully charged,
    5=pending charge, 6=pending discharge.
    """
    percent = props.get("Percentage")
    state = props.get("State")
    return {"present": bool(props.get("IsPresent", percent is not None)),
            "percent": int(percent) if isinstance(percent, (int, float))
            else None,
            "charging": state in (1, 4, 5), "source": "upower"}


def read_battery_upower() -> dict | None:
    """Battery via UPower DBus if available, else None (sysfs fallback)."""
    try:
        from PyQt6.QtDBus import QDBusConnection, QDBusInterface
    except Exception:
        return None
    try:
        bus = QDBusConnection.systemBus()
        if not bus.isConnected():
            return None
        iface = QDBusInterface(
            "org.freedesktop.UPower", "/org/freedesktop/UPower/devices/DisplayDevice",
            "org.freedesktop.DBus.Properties", bus)
        if not iface.isValid():
            return None
        iface.setTimeout(2000)
        reply = iface.call("GetAll", "org.freedesktop.UPower.Device")
        args = reply.arguments()
        if not args or not isinstance(args[0], dict):
            return None
        props = {k: (v.variant() if hasattr(v, "variant") else v)
                 for k, v in args[0].items()}
        battery = parse_upower_properties(props)
        return battery if battery["present"] else None
    except Exception:
        log.debug("UPower read failed", exc_info=True)
        return None


def read_battery() -> dict:
    return read_battery_upower() or read_battery_sysfs()


def battery_pauses_auto(settings, battery: dict) -> bool:
    """True when automatic work must pause for the battery."""
    if not getattr(settings, "battery_pause", True):
        return False
    if not battery.get("present") or battery.get("charging"):
        return False
    percent = battery.get("percent")
    if percent is None:
        return False
    return percent < int(getattr(settings, "battery_threshold_percent", 20))


class NetworkNotifier:
    """When a network change is worth a notification (item 75).

    Boot and wake look like a brief outage: the interface comes up
    seconds after login, so the old code announced "no network"
    and then "network is back" for nothing. Rules now:

    * no notification inside the grace period after start/wake;
    * "offline" only after the outage has lasted a while;
    * "back" only if the offline notification was actually sent.

    Pure and clock-injected, so it is unit-testable. Internal
    resume work is not gated by this; only the notification is.
    """

    GRACE_SECONDS = 180.0
    OFFLINE_SECONDS = 180.0

    def __init__(self, now: float):
        self._grace_until = now + self.GRACE_SECONDS
        self._offline_since: float | None = None
        self._offline_notified = False
        self._was_online: bool | None = None

    def note_wake(self, now: float):
        """Wake counts like a fresh start for notification noise."""
        self._grace_until = max(self._grace_until,
                                now + self.GRACE_SECONDS)
        self._offline_since = None
        self._offline_notified = False

    def update(self, online: bool, now: float) -> str | None:
        """Return 'offline', 'back' or None for this observation."""
        if online:
            self._offline_since = None
            was_notified = self._offline_notified
            self._offline_notified = False
            self._was_online = True
            if was_notified and now >= self._grace_until:
                return "back"
            return None
        # Offline.
        if self._offline_since is None:
            self._offline_since = now
        self._was_online = False
        if self._offline_notified:
            return None
        if now < self._grace_until:
            return None
        if now - self._offline_since < self.OFFLINE_SECONDS:
            return None
        self._offline_notified = True
        return "offline"

def network_online(root: Path | str = "/sys/class/net") -> bool:
    """Any non-loopback interface up with carrier (no ping, no traffic)."""
    base = Path(root)
    try:
        entries = sorted(base.iterdir())
    except OSError:
        return True  # cannot tell: do not block automatic work
    saw_interface = False
    for entry in entries:
        if entry.name == "lo":
            continue
        saw_interface = True
        try:
            operstate = (entry / "operstate").read_text(
                encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if operstate == "up":
            try:
                carrier = (entry / "carrier").read_text(
                    encoding="utf-8", errors="replace").strip()
            except OSError:
                carrier = "1"
            if carrier == "1":
                return True
    return not saw_interface


def detect_time_jump(prev_wall: float, prev_mono: float,
                     wall: float, mono: float,
                     threshold: float = 120.0) -> bool:
    """Wall clock jumped ahead of monotonic: sleep/wake or clock change."""
    return (wall - prev_wall) - (mono - prev_mono) > threshold


def backoff_delay(failures: int, base: float = 300.0,
                  cap: float = 3600.0) -> float:
    """Exponential retry delay: 5, 10, 20, ... minutes, capped."""
    if failures <= 0:
        return base
    return min(cap, base * (2 ** min(failures - 1, 10)))


def auto_sync_due(folder, now: float, interval_minutes: int, *,
                  local_changed: bool | None = None,
                  next_retry: float = 0.0) -> bool:
    """Whether automatic sync may run for this folder now.

    Never for first/recovery syncs (preview + approval first), never
    before the backoff deadline, and only when the interval elapsed
    or the local folder changed since the last successful sync.
    """
    if not getattr(folder, "first_sync_done", False):
        return False
    if getattr(folder, "needs_resync", False):
        return False
    if now < next_retry:
        return False
    last = getattr(folder, "last_sync", None)
    if last is None:
        return True
    if local_changed:
        # Local change: sync soon, but not in a tight loop.
        return now - last >= 60
    return now - last >= max(1, int(interval_minutes)) * 60


def share_confirmation_level(relpath: str) -> str:
    """'root' needs the extra strong confirmation, else 'normal'."""
    return "root" if not str(relpath or "").strip().strip("/") else "normal"



def release_unused_memory() -> None:
    """Return freed heap pages to the OS (item 44).

    Python/Qt keep freed arenas mapped, so RSS stays at its peak
    (146 MB live) long after a big listing or emblem walk. A
    periodic malloc_trim gives the pages back; best effort only.
    """
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass

def nemo_thumbnail_pref(runner=None, which=None) -> str:
    """Nemo show-image-thumbnails: always|local-only|never|per-folder|unknown.

    Read-only gsettings query with a short timeout; ZsSync never
    writes the user's global setting.
    """
    which = which or shutil.which
    gsettings = which("gsettings")
    if not gsettings:
        return "unknown"
    runner = runner or core._default_runner
    try:
        res = runner([gsettings, "get", "org.nemo.preferences",
                      "show-image-thumbnails"], timeout=3)
    except Exception:
        return "unknown"
    if getattr(res, "returncode", 1) != 0:
        return "unknown"
    return core.parse_nemo_thumbnail_pref(res.stdout or "")


def nemo_thumbnail_inherit(runner=None, which=None) -> bool:
    """True when Nemo inherit-show-thumbnails is on (item 41).

    Current Nemo has no "per-folder" enum value; with inheritance
    on, the metadata::show-thumbnails=false ZsSync writes on cloud
    folder roots also covers their subfolders.
    """
    which = which or shutil.which
    gsettings = which("gsettings")
    if not gsettings:
        return False
    runner = runner or core._default_runner
    try:
        res = runner([gsettings, "get", "org.nemo.preferences",
                      "inherit-show-thumbnails"], timeout=3)
    except Exception:
        return False
    return (getattr(res, "returncode", 1) == 0
            and (res.stdout or "").strip() == "true")


# ---------------------------------------------------------------------------
# 0.5.9 audit fixes (app lane): crypt dialog validation, share defaults,
# old-instance/duplicate-mount detection, Nemo provider previews.
# Pure/injectable where possible so tests run without PyQt6/FUSE/Nemo.
# ---------------------------------------------------------------------------

CRYPT_MIN_PASSWORD = 12
_CRYPT_COMMON = {
    "12345678", "123456789", "1234567890", "123456789012", "password",
    "password1", "password123", "jelszo", "jelszo123", "qwerty",
    "qwerty123", "qwertz", "abc123", "abcd1234", "111111", "000000",
    "iloveyou", "admin", "letmein", "welcome", "monkey", "dragon",
    "football", "sunshine", "master", "shadow", "superman", "zssync",
    "titkos", "titkos123", "kutyus", "cicuka",
}


def crypt_password_weak(password: str) -> bool:
    """Heuristic weak-password check for the warning (audit 9).

    Not a strength meter to trust blindly: it catches the common,
    sequential, repeated and single-class passwords a vault must
    never silently accept.
    """
    pw = str(password or "")
    low = pw.casefold()
    if low in _CRYPT_COMMON or any(
            low == c or low.startswith(c) and low[len(c):].isdigit()
            for c in _CRYPT_COMMON if len(c) >= 6):
        return True
    if len(set(pw)) <= 2 and pw:
        return True
    if pw.isdigit() or pw.isalpha() and len(pw) < 16:
        return True
    seq = "0123456789abcdefghijklmnopqrstuvwxyz"
    if low in seq or low in seq[::-1]:
        return True
    classes = sum((any(ch.islower() for ch in pw),
                   any(ch.isupper() for ch in pw),
                   any(ch.isdigit() for ch in pw),
                   any(not ch.isalnum() for ch in pw)))
    return len(pw) < 16 and classes < 3


def validate_crypt_fields(password: str, confirm: str, salt: str, *,
                          recovery: bool = False,
                          weak_ack: bool = False) -> str | None:
    """Error key or None. ``salt`` is rclone password2, never a
    confirmation (audit 9). Recovery of an existing vault may use an
    older, shorter password and even salt == password (the old trap),
    so those two rules relax only in explicit recovery mode; the
    confirmation field must always match."""
    if password != confirm:
        return "err_crypt_password_mismatch"
    if salt and salt == password and not recovery:
        return "err_crypt_salt_equals_password"
    if not recovery and len(password) < CRYPT_MIN_PASSWORD:
        return "err_crypt_password_short"
    if recovery and not password:
        return "err_crypt_password_short"
    if not recovery and crypt_password_weak(password) and not weak_ack:
        return "err_crypt_weak_unconfirmed"
    return None


def default_share_mode(modes) -> str | None:
    """Restricted by default (audit 25); if the provider cannot do
    restricted, nothing is preselected -- the user must choose a
    public mode explicitly instead of Enter creating a public link."""
    modes = tuple(modes or ())
    return "restricted" if "restricted" in modes else None


def share_confirm_default_no(mode: str) -> bool:
    """Public-link confirmations default to No (audit 25)."""
    return str(mode or "").startswith("public")


def _argv_basename(argv) -> str:
    return Path(str(argv[0])).name if argv else ""


def classify_process(pid: int, argv, *, own_pid: int | None = None,
                     config_path: str | None = None) -> dict | None:
    """Classify one process as ZsSync GUI / rclone mount / bisync.

    Strict matching (entry point as an exact argument, our rclone
    config or a zssync-* remote) so an editor with zssync_app.py open
    or the user's own rclone is never mistaken for ZsSync.
    """
    argv = [str(a) for a in (argv or [])]
    if not argv or pid == own_pid:
        return None
    base = _argv_basename(argv)
    if base.startswith("python") or base == "zssync":
        args = argv[1:]
        entry = any(Path(a).name == "zssync.py" for a in args) \
            or base == "zssync"
        if entry and "--action" not in args \
                and "--zssync-thumbnailer" not in args:
            return {"pid": pid, "kind": "gui", "argv": argv}
        return None
    if base == "rclone" and len(argv) >= 4 and argv[1] in ("mount",
                                                            "bisync"):
        config = ""
        for i, arg in enumerate(argv):
            if arg == "--config" and i + 1 < len(argv):
                config = argv[i + 1]
            elif arg.startswith("--config="):
                config = arg.split("=", 1)[1]
        remote = argv[2].split(":", 1)[0] if ":" in argv[2] else ""
        ours = (config_path and config == str(config_path)) or (
            config.endswith("/zssync/rclone.conf")
            or remote.startswith("zssync-"))
        if not ours:
            return None
        return {"pid": pid, "kind": argv[1], "argv": argv,
                "remote": remote, "source": argv[2],
                "mount_point": argv[3] if argv[1] == "mount" else "",
                "config": config}
    return None


def scan_zssync_processes(proc_root="/proc", *, uid: int | None = None,
                          own_pid: int | None = None,
                          config_path: str | None = None) -> list[dict]:
    """Own ZsSync GUI/rclone processes from /proc (injectable root)."""
    proc_root = Path(proc_root)
    uid = os.getuid() if uid is None and hasattr(os, "getuid") else uid
    own_pid = os.getpid() if own_pid is None else own_pid
    found = []
    try:
        entries = sorted(proc_root.iterdir(), key=lambda e: e.name)
    except OSError:
        return found
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        if pid == own_pid:
            continue
        try:
            if uid is not None and entry.stat().st_uid != uid:
                continue
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        argv = [a.decode("utf-8", "replace")
                for a in raw.split(b"\0") if a]
        item = classify_process(pid, argv, own_pid=own_pid,
                                config_path=config_path)
        if item:
            found.append(item)
    return found


def find_duplicate_processes(processes, accounts) -> list[dict]:
    """Old GUI + duplicate/orphan mounts worth offering to stop (45).

    A single mount for a known account is normal and never flagged.
    In a duplicate group the newest mount (highest PID) is kept and
    the older ones are flagged; a mount whose remote/mount point
    belongs to no known account is an orphan.
    """
    known_remotes, known_mounts = set(), set()
    for acc in accounts or []:
        remote = acc.get("remote") if isinstance(acc, dict) \
            else getattr(acc, "remote", "")
        mount = acc.get("mount_point") if isinstance(acc, dict) \
            else str(account_mount_path(acc)) \
            if not isinstance(acc, dict) else ""
        if remote:
            known_remotes.add(str(remote))
        if mount:
            known_mounts.add(str(mount))
    flagged: list[dict] = []
    mounts = [p for p in processes if p.get("kind") == "mount"]
    for proc in processes:
        if proc.get("kind") == "gui":
            flagged.append({**proc, "flag": "old_gui"})
    groups: dict[str, list[dict]] = {}
    for proc in mounts:
        groups.setdefault(str(proc.get("mount_point") or ""), []).append(proc)
        groups.setdefault("remote:" + str(proc.get("remote") or ""),
                          []).append(proc)
    duplicate_pids = set()
    seen_groups = set()
    for key, group in groups.items():
        pids = tuple(sorted(p["pid"] for p in group))
        if len(pids) < 2 or pids in seen_groups:
            continue
        seen_groups.add(pids)
        for proc in sorted(group, key=lambda p: p["pid"])[:-1]:
            duplicate_pids.add(proc["pid"])
    for proc in mounts:
        if proc["pid"] in duplicate_pids:
            flagged.append({**proc, "flag": "duplicate_mount"})
        elif known_remotes or known_mounts:
            if str(proc.get("remote") or "") not in known_remotes \
                    and str(proc.get("mount_point") or "") \
                    not in known_mounts:
                flagged.append({**proc, "flag": "orphan_mount"})
    return sorted(flagged, key=lambda p: p["pid"])


def stop_processes(items, *, proc_root="/proc", uid: int | None = None,
                   config_path: str | None = None, grace: float = 5.0,
                   kill=None, sleep=None) -> tuple[int, list[dict]]:
    """SIGTERM exactly the flagged PIDs, re-validated first.

    PID reuse guard: a PID is signalled only if it still classifies
    as the same kind/remote/mount point. No SIGKILL: a mount with
    dirty cache must get its chance to flush; whatever remains is
    reported honestly.
    """
    kill = kill or os.kill
    sleep = sleep or time.sleep
    current = {p["pid"]: p for p in scan_zssync_processes(
        proc_root, uid=uid, config_path=config_path)}
    targets = []
    for item in items or []:
        now = current.get(item.get("pid"))
        if now and now.get("kind") == item.get("kind") and \
                str(now.get("mount_point") or "") == \
                str(item.get("mount_point") or "") and \
                str(now.get("remote") or "") == \
                str(item.get("remote") or ""):
            targets.append(now)
    for proc in targets:
        try:
            kill(proc["pid"], signal.SIGTERM)
        except (OSError, ProcessLookupError):
            pass
    deadline = time.monotonic() + max(0.0, grace)
    remaining = targets
    while remaining and time.monotonic() < deadline:
        sleep(0.2)
        alive = {p["pid"] for p in scan_zssync_processes(
            proc_root, uid=uid, config_path=config_path)}
        remaining = [p for p in targets if p["pid"] in alive]
    return len(targets) - len(remaining), remaining


def stop_bisync_processes(local_path: str = "", remote: str = "", *,
                          proc_root="/proc",
                          config_path: str | None = None,
                          kill=None) -> int:
    """SIGTERM running bisync rclone for one folder (audit 19).

    Used when the sync module offers no cancel_event: stopping the
    rclone leaves the interrupted-sync marker, so the next run goes
    through preview/recovery instead of silently continuing.
    """
    kill = kill or os.kill
    stopped = 0
    for proc in scan_zssync_processes(proc_root,
                                      config_path=config_path):
        if proc.get("kind") != "bisync":
            continue
        argv = proc.get("argv") or []
        if local_path and local_path not in argv \
                and not any(a.startswith(str(remote) + ":")
                            for a in argv if remote):
            continue
        try:
            kill(proc["pid"], signal.SIGTERM)
            stopped += 1
        except (OSError, ProcessLookupError):
            pass
    return stopped


# -- app-local preferences (custom-icon on, thumbnailer off) ---------------

def app_prefs_file(paths) -> Path:
    return Path(paths.data_dir) / "ui-prefs.json"


def load_app_prefs(paths) -> dict:
    prefs = {"nemo_custom_icon": True, "nemo_thumbnailer": False}
    try:
        data = json.loads(app_prefs_file(paths).read_text(
            encoding="utf-8"))
    except (OSError, ValueError):
        return prefs
    if isinstance(data, dict):
        for key in prefs:
            if isinstance(data.get(key), bool):
                prefs[key] = data[key]
    return prefs


def _write_private_file(path: Path, text: str, mode: int = 0o600) -> bool:
    """Atomic write, never through a symlink, explicit mode."""
    path = Path(path)
    try:
        if path.is_symlink() or path.parent.is_symlink():
            return False
        path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(path.parent, 0o700)
        tmp = path.with_name(path.name + f".tmp-{os.getpid()}")
        if tmp.is_symlink():
            return False
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        return True
    except OSError:
        log.exception("writing %s failed", path.name)
        return False


def save_app_prefs(paths, prefs: dict) -> bool:
    clean = {"nemo_custom_icon": bool(prefs.get("nemo_custom_icon",
                                                True)),
             "nemo_thumbnailer": bool(prefs.get("nemo_thumbnailer",
                                                False))}
    return _write_private_file(app_prefs_file(paths),
                               json.dumps(clean, indent=1) + "\n")


# -- gvfs custom-icon provider previews (item 46, safe route) ---------------

_IMAGE_MAGIC = ((b"\xff\xd8\xff", ".jpg"), (b"\x89PNG\r\n\x1a\n", ".png"),
                (b"GIF8", ".gif"), (b"RIFF", ".webp"))


def _image_suffix(data: bytes) -> str | None:
    for magic, suffix in _IMAGE_MAGIC:
        if data.startswith(magic):
            if suffix == ".webp" and data[8:12] != b"WEBP":
                continue
            return suffix
    return None


def custom_icon_state_file(paths) -> Path:
    return Path(paths.data_dir) / "custom-icons.json"


def _custom_icon_digest(account, rel, size, mtime) -> str:
    return hashlib.sha256(
        f"{account.id}\0{rel}\0{size}\0{mtime}".encode()
    ).hexdigest()[:32]


# Item 65: a file whose preview fetch failed (no provider
# thumbnail, stale token, network) used to stay at the head of
# the prefetch queue and block every later file forever -- "a
# few files good, most not". Failed attempts are remembered and
# retried after a backoff instead of every round.
THUMBNAIL_RETRY_SECONDS = 3600.0


def thumbnail_attempts_file(paths) -> Path:
    return Path(paths.data_dir) / "thumbnail-attempts.json"


def _load_json_dict(path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record_thumbnail_attempts(paths, account, rows, thumbs,
                              *, now=None) -> None:
    """Remember failed preview fetches; clear successes (item 65)."""
    now = time.time() if now is None else now
    attempts = _load_json_dict(thumbnail_attempts_file(paths))
    mount = account_mount_path(account)
    changed = False
    for row in rows:
        target = str(mount / row[1])
        if row[1] in (thumbs or {}):
            if attempts.pop(target, None) is not None:
                changed = True
        else:
            attempts[target] = [now, core.__version__]
            changed = True
    # Prune ancient entries so the file cannot grow forever.
    cutoff = now - 7 * 24 * 3600
    def _attempt_time(v):
        if isinstance(v, (int, float)):
            return v
        if isinstance(v, list) and v and \
                isinstance(v[0], (int, float)):
            return v[0]
        return None
    pruned = {k: v for k, v in attempts.items()
              if (_attempt_time(v) or 0) >= cutoff}
    if pruned != attempts:
        attempts, changed = pruned, True
    if changed:
        _write_private_file(thumbnail_attempts_file(paths),
                            json.dumps(attempts, indent=1) + "\n")


def custom_icon_bytes(paths, account, rel) -> bytes | None:
    """Already-applied preview bytes for the Files view, if any."""
    state = _load_json_dict(custom_icon_state_file(paths))
    icon = state.get(str(account_mount_path(account) / rel))
    if not icon:
        return None
    try:
        path = Path(icon)
        if path.is_symlink() or not path.is_file() \
                or path.stat().st_size > 300_000:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    return data if _image_suffix(data) else None


def local_preview_bytes(paths, account, row) -> bytes | None:
    """Thumbnail from an already-downloaded copy only (item 65).

    MEGA/NAS/crypt have no provider preview, so cloud-only files
    keep the generic icon honestly. A complete VFS-cache copy or
    a pinned copy is already on this computer: scaling it down
    locally downloads nothing and grows no cache. Partial cache
    files are never used (size must match the cloud size).
    """
    if sync_mod is None:
        return None
    rel, size = row[1], row[3]
    candidates = []
    try:
        pinned = sync_mod.pinned_local_path(paths, account, rel)
        candidates.append(pinned)
    except Exception:
        pass
    try:
        if sync_mod.is_cached(paths, account, rel,
                              expected_size=size):
            candidates.append(
                sync_mod.cache_file_for(paths, account, rel))
    except Exception:
        pass
    for candidate in candidates:
        try:
            if candidate.is_symlink() or not candidate.is_file():
                continue
            if size and candidate.stat().st_size != int(size):
                continue
        except (OSError, TypeError, ValueError):
            continue
        pixmap = QPixmap(str(candidate))
        if pixmap.isNull():
            continue
        scaled = pixmap.scaled(
            128, 128, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation)
        from PyQt6.QtCore import QBuffer, QIODevice
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if scaled.save(buffer, "PNG"):
            data = bytes(buffer.data())
            if 0 < len(data) <= 300_000:
                return data
    return None


def apply_custom_icons(paths, account, rows, thumbs, *,
                       runner=None, which=None) -> int:
    """Persist provider previews and set metadata::custom-icon.

    Scoped strictly to files inside this account's mount (relpath
    checked), small provider bytes only -- the cloud file itself is
    never read, and local files are never touched. State is kept so
    turning the feature off can remove exactly what we set.
    """
    which = which or shutil.which
    gio = which("gio")
    if not gio or not thumbs:
        return 0
    runner = runner or subprocess.run
    mount = account_mount_path(account)
    meta = {row[1]: (row[3], row[4]) for row in rows if not row[2]}
    try:
        state = json.loads(custom_icon_state_file(paths).read_text(
            encoding="utf-8"))
        if not isinstance(state, dict):
            state = {}
    except (OSError, ValueError):
        state = {}
    icon_dir = Path(paths.cache_dir) / "provider-icons"
    applied = 0
    for rel, data in list(thumbs.items())[:60]:
        parts = Path(str(rel)).parts
        if not rel or ".." in parts or Path(str(rel)).is_absolute():
            continue
        if not isinstance(data, (bytes, bytearray)) \
                or not (0 < len(data) <= 300_000):
            continue
        suffix = _image_suffix(bytes(data))
        if suffix is None:
            continue
        size, mtime = meta.get(rel, (0, 0))
        digest = _custom_icon_digest(account, rel, size, mtime)
        icon = icon_dir / f"{digest}{suffix}"
        target = mount / rel
        if state.get(str(target)) == str(icon) and icon.is_file():
            continue
        if not _write_private_file(icon, "", 0o600):
            continue
        try:
            icon.write_bytes(bytes(data))
            os.chmod(icon, 0o600)
        except OSError:
            continue
        try:
            res = runner([gio, "set", str(target),
                          "metadata::custom-icon", icon.as_uri()],
                         capture_output=True, text=True, timeout=3)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if getattr(res, "returncode", 1) == 0:
            state[str(target)] = str(icon)
            applied += 1
    if applied:
        _write_private_file(custom_icon_state_file(paths),
                            json.dumps(state, indent=1) + "\n")
    return applied


def missing_custom_icon_rows(paths, account, rows, *, now=None) -> list:
    """Rows whose provider preview icon is not set yet (items 64/65).

    The custom-icon state file is the record: a file already
    applied for its current size/mtime (icon file still present)
    is never fetched again, so the background prefetch costs
    nothing once a folder is done. A changed file is fetched
    again. Files whose fetch failed recently wait out the
    backoff instead of blocking the queue head (item 65).
    """
    now = time.time() if now is None else now
    state = _load_json_dict(custom_icon_state_file(paths))
    attempts = _load_json_dict(thumbnail_attempts_file(paths))
    mount = account_mount_path(account)
    missing = []
    for row in rows:
        rel = row[1]
        target = str(mount / rel)
        icon = state.get(target)
        if icon and Path(icon).is_file() and Path(icon).stem == \
                _custom_icon_digest(account, rel, row[3], row[4]):
            continue
        last = attempts.get(target)
        last_time = last[0] if isinstance(last, list) and last \
            else last
        last_version = last[1] if isinstance(last, list) \
            and len(last) > 1 else None
        if isinstance(last_time, (int, float)) \
                and last_version == core.__version__ \
                and now - last_time < THUMBNAIL_RETRY_SECONDS:
            continue
        missing.append(row)
    return missing


def scan_mount_image_rows(account, *, max_entries: int = 20000,
                          max_depth: int = 8,
                          max_rows: int = 3000) -> list:
    """Image files under the mount, metadata only (item 64).

    Breadth-first scandir like the emblem walk; reads no file
    contents, so it cannot trigger a download. Rows match the
    Files-tab shape apply_custom_icons expects.
    """
    exts = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
    root = account_mount_path(account)
    rows = []
    if not root.is_dir() or root.is_symlink():
        return rows
    queue = [(root, 1)]
    seen = 0
    while queue and seen < max_entries and len(rows) < max_rows:
        directory, depth = queue.pop(0)
        try:
            entries = sorted(os.scandir(directory),
                             key=lambda e: e.name)
        except OSError:
            continue
        subdirs = []
        for entry in entries:
            if seen >= max_entries:
                break
            if entry.is_symlink():
                continue
            seen += 1
            path = Path(entry.path)
            try:
                rel = path.relative_to(root).as_posix()
                is_dir = entry.is_dir(follow_symlinks=False)
                stat = entry.stat(follow_symlinks=False)
            except (ValueError, OSError):
                continue
            if is_dir:
                if depth < max_depth:
                    subdirs.append((path, depth + 1))
            elif path.suffix.lower() in exts \
                    and len(rows) < max_rows:
                rows.append((entry.name, rel, False,
                             stat.st_size, stat.st_mtime))
        queue.extend(subdirs)
    return rows


def remove_custom_icons(paths, *, runner=None, which=None) -> int:
    """Remove exactly the custom-icon metadata we set (toggle off)."""
    which = which or shutil.which
    gio = which("gio")
    runner = runner or subprocess.run
    try:
        state = json.loads(custom_icon_state_file(paths).read_text(
            encoding="utf-8"))
    except (OSError, ValueError):
        return 0
    if not isinstance(state, dict):
        return 0
    removed = 0
    for target in list(state):
        if gio:
            try:
                res = runner([gio, "set", "-t", "unset", target,
                              "metadata::custom-icon"],
                             capture_output=True, text=True, timeout=3)
                if getattr(res, "returncode", 1) == 0:
                    removed += 1
            except (OSError, subprocess.TimeoutExpired):
                pass
    _write_private_file(custom_icon_state_file(paths), "{}\n")
    _write_private_file(thumbnail_attempts_file(paths), "{}\n")
    return removed


# -- experimental thumbnailer (item 46, opt-in, default off) ----------------
# A .thumbnailer registration is system-wide per MIME type, so this is
# OFF by default. The helper delegates outside ZsSync mounts to the
# system thumbnailer and inside mounts asks the provider API only --
# it never reads the cloud file. Whether Nemo calls it at all inside
# a mount (per-folder thumbnail opt-out) is unproven on the VM.

THUMBNAILER_MIMES = ("image/jpeg;image/png;image/gif;image/webp;"
                     "image/bmp;image/tiff;")

THUMBNAILER_HELPER_SRC = '''#!/usr/bin/env python3
"""ZsSync provider thumbnailer helper (experimental, opt-in).

Inside a ZsSync mount: provider API thumbnail only, the cloud file
is never read (no whole-file download). Outside mounts: delegate to
the system thumbnailer for the MIME type so local previews keep
working. Any doubt -> exit 1 (generic icon), never a download.
"""
import json
import mimetypes
import signal
import os
import shlex
import subprocess
import sys
from pathlib import Path
from urllib.parse import quote


def load_config():
    cfg = Path(__file__).with_name("zssync-thumbnailer.json")
    return json.loads(cfg.read_text(encoding="utf-8"))


def mount_for(path, accounts):
    target = os.path.normpath(str(path))
    for acc in accounts:
        root = os.path.normpath(str(acc.get("mount_point") or ""))
        if root and (target == root or target.startswith(root + os.sep)):
            rel = os.path.relpath(target, root)
            # A symlink below the mount must not redirect us to a
            # local file (or out of the cloud folder).
            cur = Path(root)
            for part in Path(rel).parts:
                cur = cur / part
                if cur.is_symlink():
                    return None, None
            return acc, rel.replace(os.sep, "/")
    return None, None


def delegate(inp, out, size, own_name):
    mime = mimetypes.guess_type(str(inp))[0] or ""
    dirs = [Path.home() / ".local/share/thumbnailers",
            Path("/usr/local/share/thumbnailers"),
            Path("/usr/share/thumbnailers")]
    for extra in os.environ.get("XDG_DATA_DIRS", "").split(":"):
        if extra:
            dirs.append(Path(extra) / "thumbnailers")
    for folder in dirs:
        try:
            entries = sorted(folder.glob("*.thumbnailer"))
        except OSError:
            continue
        for entry in entries:
            if entry.name == own_name:
                continue
            try:
                text = entry.read_text(encoding="utf-8",
                                       errors="replace")
            except OSError:
                continue
            exec_line, mimes = "", ""
            for line in text.splitlines():
                if line.startswith("Exec="):
                    exec_line = line[5:].strip()
                elif line.startswith("MimeType="):
                    mimes = line[9:].strip()
            if not exec_line or (mime and mime not in
                                 [m.strip() for m in mimes.split(";")]):
                continue
            try:
                argv = shlex.split(exec_line)
            except ValueError:
                continue
            uri = "file://" + quote(str(inp))
            argv = [a.replace("%i", str(inp)).replace("%o", str(out))
                    .replace("%s", str(size)).replace("%u", uri)
                    .replace("%%", "%") for a in argv]
            if not argv:
                continue
            try:
                res = subprocess.run(argv, timeout=20,
                                     capture_output=True)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if res.returncode == 0 and Path(out).is_file() \\
                    and Path(out).stat().st_size > 0:
                return True
    return False


MAX_BYTES = 2 * 1024 * 1024
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp",
              ".tif", ".tiff"}


def _is_image(data):
    return bool(data) and (
        data[:3] == b"\\xff\\xd8\\xff" or data[:8] == b"\\x89PNG\\r\\n\\x1a\\n"
        or data[:6] in (b"GIF87a", b"GIF89a")
        or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")
        or data[:2] == b"BM" or data[:4] in (b"II*\\x00", b"MM\\x00*"))


def main(argv):
    if len(argv) != 4:
        return 2
    # Hard time limit: a thumbnail must never hang the file manager.
    try:
        signal.signal(signal.SIGALRM, lambda *_: (_ for _ in ()).throw(
            TimeoutError()))
        signal.alarm(25)
    except Exception:
        pass
    if Path(argv[1]).suffix.lower() not in IMAGE_EXTS:
        return 1  # images only; anything else: generic icon
    inp, out, size = argv[1], argv[2], argv[3]
    try:
        config = load_config()
    except Exception:
        return 1
    acc, rel = mount_for(inp, config.get("accounts") or [])
    if acc is None:
        return 0 if delegate(inp, out, size,
                             config.get("registration") or "") else 1
    if acc.get("provider") not in ("drive", "onedrive", "box"):
        return 1  # no provider thumbnail: generic icon, no download
    try:
        sys.path.insert(0, str(config["app_dir"]))
        import zssync_core as core
        import zssync_accounts as accounts_mod
        paths = core.Paths(
            home=Path(config["home"]),
            config_dir=Path(config["config_dir"]),
            data_dir=Path(config["data_dir"]),
            cache_dir=Path(config["cache_dir"]))
        settings = core.load_settings(paths)
        mgr = accounts_mod.AccountManager(paths, settings)
        account = next((a for a in mgr.accounts()
                        if a.id == acc.get("id")), None)
        if account is None:
            return 1
        data = mgr.provider_thumbnail(account, rel)
    except Exception:
        return 1
    if not data or len(data) > MAX_BYTES or not _is_image(data):
        return 1
    # Prefer real PNG via Qt when available; gdk-pixbuf also sniffs
    # JPEG/PNG content, which is the fallback (unproven in Nemo).
    try:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtGui import QImage
        image = QImage.fromData(data)
        if not image.isNull():
            want = max(16, min(512, int(size or 128)))
            image = image.scaled(want, want, 1, 1)
            return 0 if image.save(str(out), "PNG") else 1
    except Exception:
        pass
    try:
        Path(out).write_bytes(data)
        return 0
    except OSError:
        return 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
'''


def thumbnailer_dir(paths) -> Path:
    return Path(paths.data_dir) / "thumbnailer"


def thumbnailer_registration(paths) -> Path:
    return (Path(paths.data_home) / "thumbnailers"
            / "zssync-provider.thumbnailer")


def install_thumbnailer(paths, accounts) -> bool:
    """Write helper + config + registration (explicit opt-in only)."""
    folder = thumbnailer_dir(paths)
    helper = folder / "zssync-thumbnailer.py"
    config = {
        "app_dir": str(Path(__file__).resolve().parent),
        "home": str(paths.home), "config_dir": str(paths.config_dir),
        "data_dir": str(paths.data_dir),
        "cache_dir": str(paths.cache_dir),
        "registration": thumbnailer_registration(paths).name,
        "accounts": [{
            "id": getattr(a, "id", ""), "provider": getattr(a, "provider", ""),
            "mount_point": str(account_mount_path(a)),
        } for a in accounts or []],
    }
    if not _write_private_file(helper, THUMBNAILER_HELPER_SRC, 0o700):
        return False
    if not _write_private_file(folder / "zssync-thumbnailer.json",
                               json.dumps(config, indent=1) + "\n"):
        return False
    registration = thumbnailer_registration(paths)
    # Registration lives in a shared dir: 0755/0644, but never write
    # through a symlink, and only replace our own marked file.
    try:
        if registration.is_symlink():
            return False
        if registration.is_file() and "X-ZsSync=1" not in \
                registration.read_text(encoding="utf-8",
                                       errors="replace"):
            return False
        if registration.parent.is_symlink():
            return False
        registration.parent.mkdir(parents=True, exist_ok=True)
        import shlex as _shlex
        text = ("[Thumbnailer Entry]\n"
                "X-ZsSync=1\n"
                "TryExec=python3\n"
                f"Exec=python3 {_shlex.quote(str(helper))} %i %o %s\n"
                f"MimeType={THUMBNAILER_MIMES}\n")
        tmp = registration.with_name(
            registration.name + f".tmp-{os.getpid()}")
        if tmp.is_symlink():
            return False
        tmp.write_text(text, encoding="utf-8")
        os.chmod(tmp, 0o644)
        os.replace(tmp, registration)
        return True
    except OSError:
        log.exception("thumbnailer registration failed")
        return False


def remove_thumbnailer(paths) -> bool:
    """Remove only our marked registration + helper files."""
    ok = True
    registration = thumbnailer_registration(paths)
    try:
        if registration.is_file() and not registration.is_symlink() \
                and "X-ZsSync=1" in registration.read_text(
                    encoding="utf-8", errors="replace"):
            registration.unlink()
    except OSError:
        ok = False
    for name in ("zssync-thumbnailer.py", "zssync-thumbnailer.json"):
        target = thumbnailer_dir(paths) / name
        try:
            if target.is_file() and not target.is_symlink():
                target.unlink()
        except OSError:
            ok = False
    return ok



def acquire_instance_lock(paths):
    """Atomic single-instance lock (flock), held for process lifetime.

    Returns the FileLock, None if another instance already holds
    it, or False if locking itself failed (fail closed). Unlike the QLocalServer check-then-listen dance this has no
    race window: exactly one process wins.
    """
    paths.ensure_private_dirs()
    lock = core.FileLock(paths, "instance", blocking=False)
    try:
        return lock if lock.acquire() else None
    except OSError:
        # Fail closed (audit 10): if the lock itself errors we cannot
        # prove we are the only instance, so the caller must refuse
        # to start instead of risking a duplicate instance/mount.
        # False is distinct from None (= another instance holds it).
        log.exception("instance lock failed")
        return False


class Worker(QThread):
    """Runs fn() off the UI thread; result via done, ZsSyncError via failed."""

    done = pyqtSignal(object)
    failed = pyqtSignal(str, dict)

    def __init__(self, fn, parent=None):
        super().__init__(parent)
        self._fn = fn

    def run(self):  # noqa: D102 - Qt override
        try:
            self.done.emit(self._fn())
        except core.ZsSyncError as exc:
            self.failed.emit(exc.key, dict(exc.fmt))
        except Exception as exc:  # never crash the UI on a worker error
            log.exception("worker failed")
            self.failed.emit("err_generic", {
                "detail": core.redact(
                    f"{type(exc).__name__}: {exc}")[:500]})


class SettingsDialog(QDialog):
    def __init__(self, window: "MainWindow"):
        super().__init__(window)
        self.window = window
        self.lang = window.lang
        self.setWindowTitle(t(self.lang, "settings_title"))
        self.setMinimumSize(680, 560)
        fit_window(self, 820, 820, window)
        outer = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(10, 4, 10, 10)
        layout.setSpacing(18)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)
        settings = window.settings

        def group(title_key, desc_key=None, icon_name=None,
                  parent_layout=None):
            # Item 76: every group gets an icon and a one-line
            # description, so Settings reads as a few clear areas
            # instead of one long pile of controls.
            box = QGroupBox(t(self.lang, title_key))
            form = QFormLayout(box)
            form.setContentsMargins(14, 18, 14, 12)
            form.setHorizontalSpacing(14)
            form.setVerticalSpacing(10)
            form.setLabelAlignment(Qt.AlignmentFlag.AlignLeft)
            form.setFieldGrowthPolicy(
                QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
            if desc_key:
                header = QWidget()
                header_layout = QHBoxLayout(header)
                header_layout.setContentsMargins(0, 0, 0, 0)
                header_layout.setSpacing(8)
                if icon_name:
                    icon_label = QLabel()
                    icon = QIcon.fromTheme(icon_name)
                    if not icon.isNull():
                        icon_label.setPixmap(icon.pixmap(20, 20))
                    header_layout.addWidget(icon_label)
                desc = QLabel(t(self.lang, desc_key))
                desc.setObjectName("muted")
                desc.setWordWrap(True)
                header_layout.addWidget(desc, 1)
                form.addRow(header)
            (parent_layout or layout).addWidget(box)
            return form

        def hint(form, key):
            label = QLabel(t(self.lang, key))
            label.setObjectName("muted")
            label.setWordWrap(True)
            label.setSizePolicy(QSizePolicy.Policy.Ignored,
                                QSizePolicy.Policy.Preferred)
            label.setMinimumWidth(0)
            form.addRow(label)
            return label

        # -- General ---------------------------------------------------
        form = group("set_group_general", "set_group_general_desc",
                     "preferences-system")
        self.language = QComboBox()
        self.language.addItem(t(self.lang, "lang_auto"), "auto")
        self.language.addItem(t(self.lang, "lang_hu"), "hu")
        self.language.addItem(t(self.lang, "lang_en"), "en")
        idx = self.language.findData(settings.language)
        self.language.setCurrentIndex(max(idx, 0))
        form.addRow(t(self.lang, "set_language"), self.language)
        hint(form, "set_hint_language")
        self.theme = QComboBox()
        self.theme.addItem(t(self.lang, "theme_auto"), "auto")
        self.theme.addItem(t(self.lang, "theme_light"), "light")
        self.theme.addItem(t(self.lang, "theme_dark"), "dark")
        idx = self.theme.findData(getattr(settings, "theme", "auto"))
        self.theme.setCurrentIndex(max(idx, 0))
        form.addRow(t(self.lang, "set_theme"), self.theme)
        hint(form, "set_hint_theme")
        # Item 67: font size follows the system by default; the
        # slider sets a percentage of the system size, with a live
        # preview, and applies on save without a restart.
        saved_percent = int(
            getattr(settings, "font_scale_percent", 0) or 0)
        self.font_follow = QCheckBox(
            t(self.lang, "font_follow_system"))
        self.font_follow.setChecked(saved_percent == 0)
        form.addRow(t(self.lang, "set_font_size"), self.font_follow)
        font_row = QWidget()
        font_layout = QHBoxLayout(font_row)
        font_layout.setContentsMargins(0, 0, 0, 0)
        font_layout.setSpacing(12)
        self.font_slider = QSlider(Qt.Orientation.Horizontal)
        self.font_slider.setRange(80, 150)
        self.font_slider.setSingleStep(5)
        self.font_slider.setPageStep(10)
        self.font_slider.setTickInterval(10)
        self.font_slider.setTickPosition(
            QSlider.TickPosition.TicksBelow)
        self.font_slider.setValue(
            saved_percent if saved_percent else 100)
        self.font_slider.setMinimumWidth(220)
        self.font_value = QLabel()
        self.font_value.setMinimumWidth(52)
        self.font_value.setAlignment(
            Qt.AlignmentFlag.AlignRight
            | Qt.AlignmentFlag.AlignVCenter)
        font_layout.addWidget(self.font_slider, 1)
        font_layout.addWidget(self.font_value)
        form.addRow(font_row)
        self.font_preview = QLabel(t(self.lang, "font_preview"))
        self.font_preview.setWordWrap(True)
        form.addRow(self.font_preview)
        hint(form, "set_hint_font_size")
        self.font_follow.toggled.connect(self._font_choice_changed)
        self.font_slider.valueChanged.connect(
            self._font_choice_changed)
        self._font_choice_changed()
        # Autostart checkbox shows the *effective* system state: if the
        # user disabled it in the system, we show it off and respect it
        # until they explicitly turn it back on here.
        self._autostart_system_off = core.autostart_system_disabled(
            window.paths)
        self.autostart = QCheckBox(t(self.lang, "set_autostart"))
        self.autostart.setChecked(
            core.autostart_effective(window.paths)
            if window.paths.autostart_file.exists()
            else bool(settings.autostart)
            and not self._autostart_system_off)
        form.addRow(self.autostart)
        hint(form, "set_hint_autostart")
        if self._autostart_system_off:
            hint(form, "autostart_system_off")
        self.notifications = QCheckBox(t(self.lang, "notifications_label"))
        self.notifications.setChecked(bool(settings.notifications))
        form.addRow(self.notifications)
        hint(form, "set_hint_notifications")
        self.update_check = QCheckBox(t(self.lang, "set_update_check"))
        self.update_check.setChecked(
            bool(getattr(settings, "update_check", True)))
        form.addRow(self.update_check)
        hint(form, "set_hint_update_check")
        self.check_update_btn = QPushButton(
            t(self.lang, "btn_check_update"))
        self.check_update_btn.clicked.connect(
            lambda: window.check_for_updates(manual=True))
        form.addRow(self.check_update_btn)
        self.pin_auto_refresh = QCheckBox(
            t(self.lang, "set_pin_auto_refresh"))
        self.pin_auto_refresh.setChecked(
            bool(getattr(settings, "pin_auto_refresh", True)))
        form.addRow(self.pin_auto_refresh)
        hint(form, "set_hint_pin_auto_refresh")

        # -- Space on this computer ------------------------------------
        form = group("set_group_space", "set_group_space_desc",
                     "drive-harddisk")
        self.cache_gb = QDoubleSpinBox(minimum=0.1, maximum=10000, decimals=1)
        self.cache_gb.setValue(settings.cache_max_gb)
        form.addRow(t(self.lang, "set_cache_gb"), self.cache_gb)
        hint(form, "set_hint_cache_gb")
        self.cache_age = QSpinBox(minimum=1, maximum=24 * 365)
        self.cache_age.setValue(settings.cache_max_age_hours)
        form.addRow(t(self.lang, "set_cache_age"), self.cache_age)
        hint(form, "set_hint_cache_age")

        # -- Sync and automation ---------------------------------------
        form = group("set_group_sync", "set_group_sync_desc",
                     "emblem-synchronizing")
        self.poll = QSpinBox(minimum=1, maximum=24 * 60)
        self.poll.setValue(settings.poll_interval_minutes)
        form.addRow(t(self.lang, "set_poll"), self.poll)
        hint(form, "set_hint_poll")
        self.auto_sync = QCheckBox(t(self.lang, "set_auto_sync"))
        self.auto_sync.setChecked(bool(getattr(settings, "auto_sync", True)))
        form.addRow(self.auto_sync)
        hint(form, "set_hint_auto_sync")
        self.auto_sync_interval = QSpinBox(minimum=1, maximum=24 * 60)
        self.auto_sync_interval.setValue(
            int(getattr(settings, "auto_sync_interval_minutes", 15)))
        form.addRow(t(self.lang, "set_auto_sync_interval"),
                    self.auto_sync_interval)
        hint(form, "set_hint_auto_sync_interval")
        self.auto_mount = QCheckBox(t(self.lang, "set_auto_mount"))
        self.auto_mount.setChecked(bool(getattr(settings, "auto_mount", True)))
        form.addRow(self.auto_mount)
        hint(form, "set_hint_auto_mount")
        self.battery_pause = QCheckBox(t(self.lang, "set_battery_pause"))
        self.battery_pause.setChecked(
            bool(getattr(settings, "battery_pause", True)))
        form.addRow(self.battery_pause)
        self.battery_threshold = QSpinBox(minimum=5, maximum=90)
        self.battery_threshold.setValue(
            int(getattr(settings, "battery_threshold_percent", 20)))
        form.addRow(t(self.lang, "set_battery_threshold"),
                    self.battery_threshold)
        hint(form, "set_hint_battery")
        self.bwlimit = QDoubleSpinBox(minimum=0, maximum=100000, decimals=1)
        self.bwlimit.setValue(settings.bwlimit_mbps)
        form.addRow(t(self.lang, "set_bwlimit"), self.bwlimit)
        hint(form, "set_hint_bwlimit")

        # -- Safety and backups ----------------------------------------
        form = group("set_group_safety", "set_group_safety_desc",
                     "security-high")
        self.max_delete = QDoubleSpinBox(minimum=1, maximum=100, decimals=0)
        self.max_delete.setValue(float(settings.max_delete_percent))
        form.addRow(t(self.lang, "set_max_delete_percent"), self.max_delete)
        hint(form, "set_hint_max_delete")
        self.backup_keep = QSpinBox(minimum=1, maximum=100)
        self.backup_keep.setValue(int(settings.backup_keep_versions))
        form.addRow(t(self.lang, "set_backup_keep_versions"),
                    self.backup_keep)
        hint(form, "set_hint_backup_keep")
        self.backup_age = QSpinBox(minimum=1, maximum=3650)
        self.backup_age.setValue(int(settings.backup_max_age_days))
        form.addRow(t(self.lang, "set_backup_max_age_days"), self.backup_age)
        hint(form, "set_hint_backup_age")

        # -- Thumbnails (item 14): explicit, user-pressed switch only --
        form = group("set_thumbnail_title", "set_thumbnail_desc",
                     "image-x-generic")
        self._thumbnail_pref = getattr(window, "_thumbnail_pref", "unknown")
        self.thumbnail_label = QLabel(t(
            self.lang, "set_thumbnail_current",
            pref=t(self.lang, f"thumb_pref_{self._thumbnail_pref}")))
        self.thumbnail_label.setWordWrap(True)
        form.addRow(self.thumbnail_label)
        self.thumbnail_btn = QPushButton(
            t(self.lang, "set_thumbnail_per_folder"))
        self.thumbnail_btn.setEnabled(
            self._thumbnail_pref not in ("per-folder", "inherit"))
        self.thumbnail_btn.clicked.connect(self._set_thumbnail_per_folder)
        form.addRow(self.thumbnail_btn)
        # Item 46: provider previews in Nemo. custom-icon is scoped
        # to ZsSync mounts only, so it defaults ON; the thumbnailer
        # registration is system-wide per MIME type, so it defaults
        # OFF and is an explicit opt-in with a warning.
        self._app_prefs = load_app_prefs(window.paths)
        preview_title = QLabel(t(self.lang, "set_nemo_preview_title"))
        form.addRow(preview_title)
        self.custom_icon_check = QCheckBox(
            t(self.lang, "set_custom_icon"))
        self.custom_icon_check.setChecked(
            bool(self._app_prefs.get("nemo_custom_icon", True)))
        form.addRow(self.custom_icon_check)
        hint(form, "set_custom_icon_hint")
        self.thumbnailer_check = QCheckBox(
            t(self.lang, "set_thumbnailer"))
        self.thumbnailer_check.setChecked(
            bool(self._app_prefs.get("nemo_thumbnailer", False)))
        form.addRow(self.thumbnailer_check)
        hint(form, "set_thumbnailer_hint")

        # -- Advanced (item 76: collapsed until asked for) -------------
        self.advanced_toggle = QCheckBox(
            t(self.lang, "set_advanced_toggle"))
        self.advanced_toggle.setChecked(False)
        layout.addWidget(self.advanced_toggle)
        self.advanced_container = QWidget()
        advanced_layout = QVBoxLayout(self.advanced_container)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        self.advanced_container.setVisible(False)
        self.advanced_toggle.toggled.connect(
            self.advanced_container.setVisible)
        layout.addWidget(self.advanced_container)
        form = group("set_group_advanced", "set_group_advanced_desc",
                     "preferences-other",
                     parent_layout=advanced_layout)
        self.excludes_edit = QPlainTextEdit()
        excludes = getattr(settings, "excludes", None)
        if excludes is None:
            excludes = list(getattr(core, "DEFAULT_EXCLUDES", []))
        self._old_excludes = list(excludes)
        self.excludes_edit.setPlainText("\n".join(excludes))
        self.excludes_edit.setMaximumHeight(130)
        form.addRow(t(self.lang, "excludes_label"), self.excludes_edit)
        for key in ("excludes_hint", "excludes_mandatory_hint"):
            hint(form, key)
        layout.addStretch(1)

        buttons = QHBoxLayout()
        save = QPushButton(t(self.lang, "btn_save"))
        save.setObjectName("primary")
        cancel = QPushButton(t(self.lang, "btn_cancel"))
        save.clicked.connect(self._save)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(save)
        buttons.addWidget(cancel)
        outer.addLayout(buttons)

    def _font_choice_changed(self, *_args):
        """Live preview of the font-size choice (item 67)."""
        follow = self.font_follow.isChecked()
        self.font_slider.setEnabled(not follow)
        percent = 100 if follow else self.font_slider.value()
        self.font_value.setText(
            t(self.lang, "font_size_percent", percent=percent))
        app = QApplication.instance()
        base_pt = system_font_size_pt(app)
        preview = QFont(self.font_preview.font())
        family, _size = system_font()
        if family:
            preview.setFamily(family)
        preview.setPointSizeF(
            min(30.0, max(8.0, base_pt * percent / 100.0)))
        self.font_preview.setFont(preview)
        self.font_preview.updateGeometry()

    def _set_thumbnail_per_folder(self):
        """Explicit user action: Nemo thumbnails -> per-folder.

        ZsSync never rewrites this global setting on its own; only
        this button (pressed by the user) does. Per-folder opt-outs
        in the cloud mounts then take effect (item 14).
        """
        # Item 41: current Nemo has no "per-folder" enum value;
        # the core helper probes the allowed values and falls back
        # to inherit-show-thumbnails where needed.
        ok, mode = core.set_nemo_thumbnails_cloud_safe(logger=log)
        if ok:
            self._thumbnail_pref = mode
            self.window._thumbnail_pref = mode
            self.thumbnail_label.setText(t(
                self.lang, "set_thumbnail_current",
                pref=t(self.lang, f"thumb_pref_{mode}")))
            self.thumbnail_btn.setEnabled(False)
            QMessageBox.information(
                self, t(self.lang, "set_thumbnail_title"),
                t(self.lang, "set_thumbnail_done"))
            self.window._refresh_summary()
        else:
            QMessageBox.warning(
                self, t(self.lang, "set_thumbnail_title"),
                t(self.lang, "set_thumbnail_failed"))

    def _save(self):
        new_excludes = [line.strip() for line in
                        self.excludes_edit.toPlainText().splitlines()
                        if line.strip()]
        # Apply to the live settings only after a successful save, so a
        # failed save (full disk, invalid value) changes nothing.
        try:
            s = core.update_settings(
                self.window.paths, self.window.settings,
                language=self.language.currentData(),
                theme=self.theme.currentData(),
                font_scale_percent=(
                    0 if self.font_follow.isChecked()
                    else int(self.font_slider.value())),
                cache_max_gb=self.cache_gb.value(),
                cache_max_age_hours=self.cache_age.value(),
                poll_interval_minutes=self.poll.value(),
                bwlimit_mbps=self.bwlimit.value(),
                autostart=self.autostart.isChecked(),
                notifications=self.notifications.isChecked(),
                excludes=new_excludes,
                auto_sync=self.auto_sync.isChecked(),
                auto_sync_interval_minutes=self.auto_sync_interval.value(),
                auto_mount=self.auto_mount.isChecked(),
                battery_pause=self.battery_pause.isChecked(),
                battery_threshold_percent=self.battery_threshold.value(),
                max_delete_percent=self.max_delete.value(),
                backup_keep_versions=self.backup_keep.value(),
                backup_max_age_days=self.backup_age.value(),
                update_check=self.update_check.isChecked(),
                pin_auto_refresh=self.pin_auto_refresh.isChecked())
        except (ValueError, OSError) as exc:
            QMessageBox.warning(self, t(self.lang, "err_title"),
                                t(self.lang, "err_settings_invalid",
                                  detail=str(exc)))
            return
        self.window.settings = s
        if self.window.account_manager is not None:
            self.window.account_manager.settings = s
        icon = find_icon()
        try:
            # Explicit choice in this dialog: the only place autostart
            # is (re)written besides first setup.
            core.set_autostart(self.window.paths, s.autostart,
                               launcher_path(),
                               str(icon) if icon else "zssync",
                               self.window.lang)
        except OSError:
            log.exception("autostart update failed")
        # Item 46 toggles take effect on save, honestly reported.
        prefs = {"nemo_custom_icon": self.custom_icon_check.isChecked(),
                 "nemo_thumbnailer": self.thumbnailer_check.isChecked()}
        if prefs != self._app_prefs:
            save_app_prefs(self.window.paths, prefs)
            self.window._app_prefs = prefs
            if not prefs["nemo_custom_icon"] \
                    and self._app_prefs.get("nemo_custom_icon"):
                remove_custom_icons(self.window.paths)
            if prefs["nemo_thumbnailer"]:
                ok = install_thumbnailer(
                    self.window.paths,
                    getattr(self.window, "_accounts", []))
                QMessageBox.information(
                    self, t(self.lang, "set_nemo_preview_title"),
                    t(self.lang, "set_thumbnailer_done" if ok
                      else "set_thumbnailer_failed"))
                if not ok:
                    prefs["nemo_thumbnailer"] = False
                    save_app_prefs(self.window.paths, prefs)
                    self.window._app_prefs = prefs
            elif self._app_prefs.get("nemo_thumbnailer"):
                remove_thumbnailer(self.window.paths)
        if new_excludes != self._old_excludes:
            self._offer_apply_excludes(new_excludes)
        self.window.apply_language()
        self.window.apply_font_size()
        self.window._on_settings_saved()
        self.accept()

    def _offer_apply_excludes(self, new_excludes):
        """Signal the effect on existing folders; apply only on Yes."""
        folders = list(getattr(self.window, "_folders", []) or [])
        if not folders or self.window.sync_store is None:
            return
        answer = ask_yes_no(
            self, t(self.lang, "excludes_apply_title"),
            t(self.lang, "excludes_apply_existing"))
        if not answer:
            return
        try:
            with core.state_lock(self.window.paths, "sync-folders"):
                current = self.window.sync_store.load()
                for folder in current:
                    folder.excludes = list(new_excludes)
                self.window.sync_store.save(current)
        except Exception:
            log.exception("applying excludes to folders failed")
            self.window.show_error("err_generic", {})



class CryptDialog(QDialog):
    """Encrypted folder: warning + explicit confirmation checkbox first.

    ``confirmed=True`` reaches the backend only when the checkbox is ticked
    (the create button stays disabled until then)."""

    def __init__(self, window: "MainWindow", accounts: list):
        super().__init__(window)
        self.window = window
        self.lang = window.lang
        self.setWindowTitle(t(self.lang, "crypt_title"))
        self.setMinimumSize(560, 560)
        fit_window(self, 700, 760, window)
        layout = QVBoxLayout(self)

        warning = QLabel(t(self.lang, "crypt_warning"))
        warning.setWordWrap(True)
        layout.addWidget(warning)
        recovery = QLabel(t(self.lang, "crypt_recovery_hint"))
        recovery.setWordWrap(True)
        layout.addWidget(recovery)
        # Audit 9/20: say plainly that the salt is a separate secret
        # and that password+salt are stored obscured on this machine.
        for key in ("crypt_salt_hint", "crypt_obscured_hint"):
            note = QLabel(t(self.lang, key))
            note.setWordWrap(True)
            layout.addWidget(note)

        form = QFormLayout()
        self.base_combo = QComboBox()
        for acc in accounts:
            if getattr(acc, "provider", "") != "crypt":
                self.base_combo.addItem(
                    f"{acc.label} ({provider_label(self.lang, acc.provider)})", acc.id)
        form.addRow(t(self.lang, "crypt_base_account"), self.base_combo)
        self.label_edit = QLineEdit(t(self.lang, "crypt_title"))
        form.addRow(t(self.lang, "crypt_label"), self.label_edit)
        self.vault_edit = QLineEdit("ZsSyncVault")
        form.addRow(t(self.lang, "crypt_vault_path"), self.vault_edit)
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(t(self.lang, "crypt_password"), self.password)
        # Real confirmation field (audit 9): this, not the salt, is
        # where the password is typed again.
        self.password_confirm = QLineEdit()
        self.password_confirm.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(t(self.lang, "crypt_password_confirm"),
                    self.password_confirm)
        self.password2 = QLineEdit()
        self.password2.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow(t(self.lang, "crypt_salt"), self.password2)
        layout.addLayout(form)

        self.recovery_mode = QCheckBox(
            t(self.lang, "crypt_recovery_mode"))
        layout.addWidget(self.recovery_mode)
        self.weak_label = QLabel(t(self.lang, "crypt_weak_warning"))
        self.weak_label.setWordWrap(True)
        self.weak_label.setVisible(False)
        layout.addWidget(self.weak_label)
        self.weak_ack = QCheckBox(t(self.lang, "crypt_weak_ack"))
        self.weak_ack.setVisible(False)
        layout.addWidget(self.weak_ack)
        self.confirm = QCheckBox(t(self.lang, "crypt_confirm_checkbox"))
        layout.addWidget(self.confirm)
        self.status = QLabel("")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        buttons = QHBoxLayout()
        self.create_btn = QPushButton(t(self.lang, "btn_add_crypt"))
        self.create_btn.setEnabled(False)
        self.cancel_btn = QPushButton(t(self.lang, "btn_cancel"))
        cancel = self.cancel_btn
        self.create_btn.clicked.connect(self._create)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(self.create_btn)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

        self._worker = None
        self.confirm.toggled.connect(self._update_enabled)
        self.recovery_mode.toggled.connect(self._update_enabled)
        self.weak_ack.toggled.connect(self._update_enabled)
        self.password.textChanged.connect(self._update_enabled)
        self.password_confirm.textChanged.connect(self._update_enabled)
        self.password2.textChanged.connect(self._update_enabled)
        self._cancel_event = threading.Event()
        self._allow_nonempty = False
        self._update_enabled()

    def _validation_error(self):
        return validate_crypt_fields(
            self.password.text(), self.password_confirm.text(),
            self.password2.text(),
            recovery=self.recovery_mode.isChecked(),
            weak_ack=self.weak_ack.isChecked())

    def _update_enabled(self):
        weak = (not self.recovery_mode.isChecked()
                and bool(self.password.text())
                and crypt_password_weak(self.password.text()))
        self.weak_label.setVisible(weak)
        self.weak_ack.setVisible(weak)
        error = self._validation_error()
        # Live, honest reason instead of a mysteriously grey button;
        # an untouched empty form stays quiet.
        if error and (self.password.text()
                      or self.password_confirm.text()):
            self.status.setText(t(self.lang, error))
        elif not (self._worker is not None
                  and self._worker.isRunning()):
            self.status.setText("")
        self.create_btn.setEnabled(
            self.confirm.isChecked() and error is None
            and self.base_combo.count() > 0)

    def _create(self, allow_nonempty: bool = False):
        if not self.confirm.isChecked():
            self.window.show_error("err_crypt_confirm", {})
            return
        error = self._validation_error()
        if error is not None:
            self.window.show_error(error, {})
            return
        if self._worker is not None and self._worker.isRunning():
            return  # double-click guard
        mgr = self.window.account_manager
        base_id = self.base_combo.currentData()
        label = self.label_edit.text().strip() or t(self.lang, "crypt_title")
        password, password2 = self.password.text(), self.password2.text()
        vault = self.vault_edit.text().strip() or "ZsSyncVault"
        confirmed = self.confirm.isChecked()
        self._allow_nonempty = allow_nonempty
        self._cancel_event = threading.Event()
        cancel_event = self._cancel_event
        self.create_btn.setEnabled(False)
        self.cancel_btn.setText(t(self.lang, "btn_cancel_connect"))
        self.status.setText(t(self.lang, "state_connecting"))
        self._worker = Worker(
            lambda: mgr.create_crypt_account(
                base_id, label, password, password2=password2,
                vault_path=vault, confirmed=confirmed,
                allow_nonempty_vault=allow_nonempty,
                cancel_event=cancel_event), self)
        self._worker.done.connect(self._done)
        self._worker.failed.connect(self._failed)
        self._worker.start()

    def reject(self):  # noqa: D102 - Qt override
        if self._worker is not None and self._worker.isRunning():
            # Cancel really interrupts; the dialog closes once the
            # worker confirms the half-made remote was cleaned up.
            self._cancel_event.set()
            self.status.setText(t(self.lang, "err_connect_cancelled"))
            self.cancel_btn.setEnabled(False)
            return
        self.password.clear()
        self.password_confirm.clear()
        self.password2.clear()
        super().reject()

    def _done(self, _result):
        self.password.clear()
        self.password_confirm.clear()
        self.password2.clear()
        self.window.refresh()
        self.accept()

    def _failed(self, key, fmt):
        self.status.setText("")
        self.cancel_btn.setText(t(self.lang, "btn_cancel"))
        self.cancel_btn.setEnabled(True)
        if key == "err_crypt_vault_not_empty" and not self._allow_nonempty:
            # Separate explicit confirmation for a non-empty vault;
            # passwords stay in the form for the retry, cleared on
            # close/success.
            vault = self.vault_edit.text().strip() or "ZsSyncVault"
            answer = ask_yes_no(
                self, t(self.lang, "crypt_title"),
                t(self.lang, "crypt_vault_not_empty_confirm", vault=vault))
            self._update_enabled()
            if answer:
                self._create(allow_nonempty=True)
            return
        if key == "err_connect_cancelled":
            self.password.clear()
            self.password2.clear()
            super().reject()
            return
        self.password.clear()
        self.password_confirm.clear()
        self.password2.clear()
        self._update_enabled()
        self.window.show_error(key, fmt)




def bundled_rclone_version() -> str:
    """Version of the bundled rclone, from its VERSION.txt."""
    here = Path(__file__).resolve().parent
    for candidate in (here / "vendor" / "rclone" / "VERSION.txt",
                      Path("/usr/lib/zssync/vendor/rclone/VERSION.txt")):
        try:
            text = candidate.read_text(encoding="utf-8").strip()
        except OSError:
            continue
        # Item 72: only the rclone version belongs in About, never
        # the whole VERSION.txt line with its stale release note.
        match = re.search(r"rclone\s+(v[0-9][0-9A-Za-z.\-]*)", text)
        if match:
            return match.group(1)
    return "v1.76.1"


#: Help sections (1.2.0): (title key, body key), in reading order.
#: Every text lives in _APP_TEXT in both languages; only real
#: features are described.
HELP_SECTIONS = (
    ("help_sec_first_title", "help_sec_first_body"),
    ("help_sec_start_title", "help_sec_start_body"),
    ("help_sec_requirements_title", "help_sec_requirements_body"),
    ("help_sec_providers_title", "help_sec_providers_body"),
    ("help_sec_google_title", "help_sec_google_body"),
    ("help_sec_onedrive_title", "help_sec_onedrive_body"),
    ("help_sec_mega_title", "help_sec_mega_body"),
    ("help_sec_box_title", "help_sec_box_body"),
    ("help_sec_nas_title", "help_sec_nas_body"),
    ("help_sec_files_title", "help_sec_files_body"),
    ("help_sec_share_title", "help_sec_share_body"),
    ("help_sec_crypt_title", "help_sec_crypt_body"),
    ("help_sec_sync_title", "help_sec_sync_body"),
    ("help_sec_space_title", "help_sec_space_body"),
    ("help_sec_settings_title", "help_sec_settings_body"),
    ("help_sec_update_title", "help_sec_update_body"),
    ("help_sec_sleep_title", "help_sec_sleep_body"),
    ("help_sec_thumbs_title", "help_sec_thumbs_body"),
    ("help_sec_faq_title", "help_sec_faq_body"),
    ("help_sec_trouble_title", "help_sec_trouble_body"),
    ("help_sec_safety_title", "help_sec_safety_body"),
)


class HelpDialog(QDialog):
    """Premium, searchable, sectioned help (1.2.0).

    Sections are cards in a scroll area (no horizontal scrolling,
    wraps at 1.2 text scale, follows the app theme); the search
    field filters sections by title and body. With ``guide_only``
    it shows just the Google OAuth client guide, opened from the
    wizard's Google page.
    """

    def __init__(self, window, guide_only: bool = False):
        super().__init__(window)
        self.lang = window.lang
        self.setWindowTitle(t(
            self.lang,
            "oauth_guide_title" if guide_only else "help_title"))
        self.setMinimumSize(560, 480)
        fit_window(self, 880, 780, window)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 16, 18, 16)
        layout.setSpacing(12)
        if guide_only:
            body = QPlainTextEdit(t(self.lang, "oauth_guide_body"))
            body.setReadOnly(True)
            layout.addWidget(body, 1)
            self.section_cards = []
        else:
            self.search = QLineEdit()
            self.search.setPlaceholderText(t(self.lang, "help_search"))
            self.search.setClearButtonEnabled(True)
            self.search.textChanged.connect(self._filter_sections)
            layout.addWidget(self.search)
            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setFrameShape(QScrollArea.Shape.NoFrame)
            scroll.setHorizontalScrollBarPolicy(
                Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            inner = QWidget()
            inner_layout = QVBoxLayout(inner)
            inner_layout.setContentsMargins(2, 2, 2, 2)
            inner_layout.setSpacing(12)
            self.section_cards = []
            for title_key, body_key in HELP_SECTIONS:
                card = QFrame()
                card.setObjectName("helpCard")
                card_layout = QVBoxLayout(card)
                card_layout.setContentsMargins(16, 14, 16, 14)
                card_layout.setSpacing(8)
                title = QLabel(t(self.lang, title_key))
                title.setWordWrap(True)
                font = title.font()
                font.setPointSizeF(font.pointSizeF() * 1.15)
                font.setBold(True)
                title.setFont(font)
                card_layout.addWidget(title)
                body_label = QLabel(t(self.lang, body_key))
                body_label.setWordWrap(True)
                body_label.setTextInteractionFlags(
                    Qt.TextInteractionFlag.TextSelectableByMouse)
                card_layout.addWidget(body_label)
                inner_layout.addWidget(card)
                self.section_cards.append(
                    (card, t(self.lang, title_key),
                     t(self.lang, body_key)))
            # The Google OAuth walkthrough stays reachable from help.
            guide_card = QFrame()
            guide_card.setObjectName("helpCard")
            guide_layout = QVBoxLayout(guide_card)
            guide_layout.setContentsMargins(16, 14, 16, 14)
            guide_layout.setSpacing(8)
            guide_title = QLabel(t(self.lang, "oauth_guide_title"))
            guide_title.setWordWrap(True)
            font = guide_title.font()
            font.setPointSizeF(font.pointSizeF() * 1.15)
            font.setBold(True)
            guide_title.setFont(font)
            guide_layout.addWidget(guide_title)
            guide_body = QLabel(t(self.lang, "oauth_guide_body"))
            guide_body.setWordWrap(True)
            guide_body.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse)
            guide_layout.addWidget(guide_body)
            inner_layout.addWidget(guide_card)
            self.section_cards.append(
                (guide_card, t(self.lang, "oauth_guide_title"),
                 t(self.lang, "oauth_guide_body")))
            self.no_results = QLabel(t(self.lang, "help_no_results"))
            self.no_results.setWordWrap(True)
            self.no_results.setVisible(False)
            inner_layout.addWidget(self.no_results)
            inner_layout.addStretch(1)
            scroll.setWidget(inner)
            layout.addWidget(scroll, 1)
        row = QHBoxLayout()
        close = QPushButton(t(self.lang, "btn_close")
                            if t(self.lang, "btn_close") != "btn_close"
                            else "OK")
        close.clicked.connect(self.accept)
        row.addStretch(1)
        row.addWidget(close)
        layout.addLayout(row)

    def _filter_sections(self, text: str):
        needle = str(text or "").strip().casefold()
        visible = 0
        for card, title, body in self.section_cards:
            show = (not needle or needle in title.casefold()
                    or needle in body.casefold())
            card.setVisible(show)
            visible += 1 if show else 0
        self.no_results.setVisible(visible == 0)


class AboutDialog(QDialog):
    """About: name, version, description, licence, rclone (item 27)."""

    def __init__(self, window):
        super().__init__(window)
        self.lang = window.lang
        self.setWindowTitle(t(self.lang, "about_title"))
        # Item 55: at 1.2 text scale the centred labels were clipped
        # on the left. Scrollable body + smaller minimum + labels
        # that may shrink/wrap inside the scroll area fix it.
        self.setMinimumSize(420, 360)
        fit_window(self, 720, 560, window)
        layout = QVBoxLayout(self)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body_widget = QWidget()
        body_layout = QVBoxLayout(body_widget)
        body_layout.setContentsMargins(12, 8, 12, 8)
        icon_label = QLabel()
        icon = app_qicon()
        if not icon.isNull():
            icon_label.setPixmap(icon.pixmap(96, 96))
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        body_layout.addWidget(icon_label)
        title = QLabel("ZsSync")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        font = title.font()
        font.setPointSizeF(font.pointSizeF() * 1.6)
        font.setBold(True)
        title.setFont(font)
        body_layout.addWidget(title)
        for text in (
                t(self.lang, "about_version",
                  version=core.__version__),
                t(self.lang, "about_description"),
                t(self.lang, "about_rclone",
                  version=bundled_rclone_version()),
                t(self.lang, "about_license")):
            label = QLabel(text)
            label.setWordWrap(True)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setSizePolicy(QSizePolicy.Policy.Ignored,
                                QSizePolicy.Policy.Preferred)
            label.setMinimumWidth(0)
            body_layout.addWidget(label)
        body_layout.addStretch(1)
        scroll.setWidget(body_widget)
        layout.addWidget(scroll, 1)
        self.check_update_btn = QPushButton(
            t(self.lang, "btn_check_update"))
        self.check_update_btn.clicked.connect(
            lambda: window.check_for_updates(manual=True))
        layout.addWidget(self.check_update_btn)
        row = QHBoxLayout()
        close = QPushButton("OK")
        close.clicked.connect(self.accept)
        row.addStretch(1)
        row.addWidget(close)
        layout.addLayout(row)


class SharePickerDialog(QDialog):
    """Pick a file/folder inside a mounted account (item 18).

    Metadata only: listing a folder reads names/sizes, never file
    contents, so picking cannot trigger a download. Double-click a
    folder to enter it; the selection is the account-relative path
    ("" = entire root, only via the explicit root button).
    """

    def __init__(self, window, account, *, revoke: bool = False):
        super().__init__(window)
        self.window = window
        self.lang = window.lang
        self.account = account
        self.root = account_mount_path(account)
        self.current = self.root
        self.selected_relpath: str | None = None
        self.setWindowTitle(t(
            self.lang,
            "unshare_pick_title" if revoke else "share_pick_title"))
        self.setMinimumSize(680, 520)
        fit_window(self, 820, 640, window)
        layout = QVBoxLayout(self)
        intro = QLabel(t(
            self.lang,
            "unshare_link_label" if revoke else "share_link_label"))
        intro.setWordWrap(True)
        layout.addWidget(intro)
        hint = QLabel(t(self.lang, "share_pick_hint"))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.path_label = QLabel()
        self.path_label.setWordWrap(True)
        layout.addWidget(self.path_label)
        self.list_widget = QListWidget()
        self.list_widget.setWordWrap(True)
        self.list_widget.itemDoubleClicked.connect(self._enter)
        self.list_widget.currentItemChanged.connect(
            lambda *_: self._update_ok())
        layout.addWidget(self.list_widget, 1)
        row = QHBoxLayout()
        self.up_btn = QPushButton(t(self.lang, "btn_up_folder"))
        self.up_btn.clicked.connect(self._up)
        self.root_btn = QPushButton(t(self.lang, "btn_pick_root"))
        self.root_btn.clicked.connect(self._pick_root)
        self.ok_btn = QPushButton(t(self.lang, "btn_next"))
        self.ok_btn.clicked.connect(self._accept_selection)
        cancel = QPushButton(t(self.lang, "btn_cancel"))
        cancel.clicked.connect(self.reject)
        row.addWidget(self.up_btn)
        row.addWidget(self.root_btn)
        row.addStretch(1)
        row.addWidget(self.ok_btn)
        row.addWidget(cancel)
        layout.addLayout(row)
        self._list_current()

    def _rel(self, path: Path) -> str:
        try:
            rel = path.relative_to(self.root).as_posix()
        except ValueError:
            return ""
        return "" if rel == "." else rel

    def _list_current(self):
        self.list_widget.clear()
        rel = self._rel(self.current)
        self.path_label.setText(
            f"{self.account.label} / {rel}" if rel
            else f"{self.account.label} /")
        self.up_btn.setEnabled(self.current != self.root)
        try:
            entries = sorted(
                self.current.iterdir(),
                key=lambda e: (not e.is_dir(), e.name.casefold()))
        except OSError:
            entries = []
        for entry in entries[:1000]:
            if entry.is_symlink():
                continue
            try:
                is_dir = entry.is_dir()
                size = entry.stat().st_size if not is_dir else None
            except OSError:
                continue
            text = entry.name + ("/" if is_dir else "")
            if size is not None:
                text += f"  ({core.human_size(size)})"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, str(entry))
            item.setData(Qt.ItemDataRole.UserRole + 1, is_dir)
            self.list_widget.addItem(item)
        if self.list_widget.count():
            self.list_widget.setCurrentRow(0)
        self._update_ok()

    def _update_ok(self):
        self.ok_btn.setEnabled(self.list_widget.currentItem() is not None)

    def _enter(self, item):
        if item is not None and item.data(Qt.ItemDataRole.UserRole + 1):
            self.current = Path(item.data(Qt.ItemDataRole.UserRole))
            self._list_current()

    def _up(self):
        if self.current != self.root:
            self.current = self.current.parent
            self._list_current()

    def _pick_root(self):
        self.selected_relpath = ""
        self.accept()

    def _accept_selection(self):
        item = self.list_widget.currentItem()
        if item is None:
            return
        self.selected_relpath = self._rel(
            Path(item.data(Qt.ItemDataRole.UserRole)))
        self.accept()



class ShareOptionsDialog(QDialog):
    """Permission choice for sharing (items 24-25).

    Only modes the provider API actually allows are enabled; the
    capability note says honestly what is and is not possible.
    Result: ``mode`` in public_view/public_edit/restricted/invite,
    plus ``email``/``role`` for an invitation. Nothing is sent from
    here -- the caller confirms once more with recipient+permission
    before anything leaves the machine.
    """

    def __init__(self, window, account, relpath: str):
        super().__init__(window)
        self.window = window
        self.lang = window.lang
        self.account = account
        self.relpath = relpath
        self.mode = None  # set from caps below: restricted default
        self.email = ""
        self.role = "view"
        caps = {"modes": ("public_view",), "invite": False}
        mgr = getattr(window, "account_manager", None)
        if mgr is not None and hasattr(mgr, "share_capabilities"):
            caps = mgr.share_capabilities(account.provider)
        self.setWindowTitle(t(self.lang, "share_options_title"))
        self.setMinimumSize(680, 520)
        fit_window(self, 820, 680, window)
        layout = QVBoxLayout(self)
        shown = relpath or t(self.lang, "share_root_label")
        intro = QLabel(t(self.lang, "share_options_intro", path=shown))
        intro.setWordWrap(True)
        layout.addWidget(intro)
        cap_key = {
            "drive": "share_capability_drive",
            "onedrive": "share_capability_onedrive",
            "box": "share_capability_box",
        }.get(account.provider, "share_capability_unsupported")
        note = QLabel(t(self.lang, cap_key))
        note.setWordWrap(True)
        layout.addWidget(note)
        default_note = QLabel(
            t(self.lang, "share_default_restricted_note"))
        default_note.setWordWrap(True)
        layout.addWidget(default_note)
        self.mode_radios = {}
        # Restricted first and preselected (audit 25); public modes
        # are an explicit choice, never the Enter-key default.
        for mode in ("restricted", "public_view", "public_edit"):
            radio = QRadioButton(t(self.lang, f"share_mode_{mode}"))
            radio.setEnabled(mode in caps["modes"])
            radio.toggled.connect(
                lambda checked, m=mode: self._mode_changed(m, checked))
            self.mode_radios[mode] = radio
            layout.addWidget(radio)
        invite_radio = QRadioButton(t(self.lang, "share_mode_invite"))
        invite_radio.setEnabled(bool(caps["invite"]))
        invite_radio.toggled.connect(
            lambda checked: self._mode_changed("invite", checked))
        self.mode_radios["invite"] = invite_radio
        layout.addWidget(invite_radio)
        form = QFormLayout()
        self.email_edit = QLineEdit()
        self.email_edit.setPlaceholderText("nev" + "@" + "pelda.hu")
        self.email_edit.textChanged.connect(
            lambda *_: self._update_ok())
        form.addRow(t(self.lang, "share_invite_email"),
                    self.email_edit)
        role_row = QHBoxLayout()
        self.role_view = QRadioButton(
            t(self.lang, "share_invite_role_view"))
        self.role_edit = QRadioButton(
            t(self.lang, "share_invite_role_edit"))
        self.role_view.setChecked(True)
        role_row.addWidget(self.role_view)
        role_row.addWidget(self.role_edit)
        role_row.addStretch(1)
        form.addRow("", role_row)
        layout.addLayout(form)
        invite_note = QLabel(t(self.lang, "share_invite_note"))
        invite_note.setWordWrap(True)
        layout.addWidget(invite_note)
        layout.addStretch(1)
        row = QHBoxLayout()
        self.ok_btn = QPushButton(t(self.lang, "btn_share_create"))
        self.ok_btn.clicked.connect(self._accept)
        cancel = QPushButton(t(self.lang, "btn_cancel"))
        cancel.clicked.connect(self.reject)
        row.addStretch(1)
        row.addWidget(self.ok_btn)
        row.addWidget(cancel)
        layout.addLayout(row)
        first = default_share_mode(caps["modes"])
        if first:
            self.mode_radios[first].setChecked(True)
            self.mode = first
        self._update_ok()

    def _mode_changed(self, mode, checked):
        if checked:
            self.mode = mode
            self._update_ok()

    def _update_ok(self):
        invite = self.mode == "invite"
        self.email_edit.setEnabled(invite)
        self.role_view.setEnabled(invite)
        self.role_edit.setEnabled(invite)
        self.ok_btn.setText(t(
            self.lang,
            "btn_share_invite" if invite else "btn_share_create"))
        if invite:
            mgr = getattr(self.window, "account_manager", None)
            valid = bool(mgr and mgr.valid_invite_email(
                self.email_edit.text()))
            self.ok_btn.setEnabled(valid)
        else:
            self.ok_btn.setEnabled(
                self.mode in self.mode_radios
                and self.mode_radios[self.mode].isEnabled())

    def _accept(self):
        self.email = self.email_edit.text().strip()
        self.role = "edit" if self.role_edit.isChecked() else "view"
        self.accept()


class _ListDialog(QDialog):
    """Simple read-only list dialog (trash contents, backups, preview)."""

    def __init__(self, parent, title: str, intro: str = ""):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(560, 420)
        fit_window(self, 720, 560, parent if isinstance(parent, QWidget) else None)
        layout = QVBoxLayout(self)
        if intro:
            label = QLabel(intro)
            label.setWordWrap(True)
            layout.addWidget(label)
        self.list_widget = QListWidget()
        layout.addWidget(self.list_widget)
        self.extra_layout = QVBoxLayout()
        layout.addLayout(self.extra_layout)
        self.buttons_layout = QHBoxLayout()
        layout.addLayout(self.buttons_layout)


class AddSyncFolderDialog(QDialog):
    def __init__(self, window: "MainWindow", accounts: list):
        super().__init__(window)
        self.window = window
        self.lang = window.lang
        self.setWindowTitle(t(self.lang, "add_sync_folder_title"))
        self.setMinimumSize(560, 420)
        fit_window(self, 680, 560, window)
        layout = QVBoxLayout(self)
        form = QFormLayout()

        local_row = QHBoxLayout()
        self.local_edit = QLineEdit()
        browse = QPushButton(t(self.lang, "btn_browse"))
        browse.clicked.connect(self._browse)
        local_row.addWidget(self.local_edit)
        local_row.addWidget(browse)
        form.addRow(t(self.lang, "sync_folder_local"), local_row)

        self.account_combo = QComboBox()
        for acc in accounts:
            self.account_combo.addItem(
                f"{acc.label} ({provider_label(self.lang, acc.provider)})", acc.id)
        form.addRow(t(self.lang, "tab_accounts") + ":", self.account_combo)

        self.remote_edit = QLineEdit()
        form.addRow(t(self.lang, "sync_folder_remote"), self.remote_edit)

        excludes = getattr(window.settings, "excludes", None)
        if excludes is None:
            excludes = list(getattr(core, "DEFAULT_EXCLUDES", []))
        self.excludes_edit = QPlainTextEdit("\n".join(excludes))
        self.excludes_edit.setMaximumHeight(110)
        form.addRow(t(self.lang, "excludes_label"), self.excludes_edit)
        layout.addLayout(form)
        for key in ("excludes_hint", "excludes_mandatory_hint"):
            hint = QLabel(t(self.lang, key))
            hint.setWordWrap(True)
            layout.addWidget(hint)

        buttons = QHBoxLayout()
        self.add_btn = QPushButton(t(self.lang, "btn_add_sync_folder"))
        cancel = QPushButton(t(self.lang, "btn_cancel"))
        self.add_btn.clicked.connect(self._add)
        cancel.clicked.connect(self.reject)
        buttons.addWidget(self.add_btn)
        buttons.addWidget(cancel)
        layout.addLayout(buttons)

    def _browse(self):
        chosen = QFileDialog.getExistingDirectory(
            self, t(self.lang, "sync_folder_local"),
            self.local_edit.text() or str(Path.home()))
        if chosen:
            self.local_edit.setText(chosen)
            if not self.remote_edit.text().strip():
                self.remote_edit.setText(Path(chosen).name)

    def _add(self):
        if not self.add_btn.isEnabled():
            return
        self.add_btn.setEnabled(False)
        local = self.local_edit.text().strip()
        remote = self.remote_edit.text().strip()
        account_id = self.account_combo.currentData()
        excludes = [line.strip() for line in
                    self.excludes_edit.toPlainText().splitlines() if line.strip()]
        if sync_mod is None or account_id is None:
            self.add_btn.setEnabled(True)
            self.window.show_error("err_generic", {})
            return
        try:
            sync_mod.add_sync_folder(
                self.window.paths, self.window.sync_store,
                self.window._accounts, local, account_id, remote,
                excludes=excludes)
        except core.ZsSyncError as exc:
            self.add_btn.setEnabled(True)
            self.window.show_error(exc.key, exc.fmt)
            return
        except ValueError as exc:
            self.add_btn.setEnabled(True)
            QMessageBox.warning(self, t(self.lang, "err_title"), str(exc))
            return
        self.window.refresh()
        self.accept()


class _WizardPage(QWizardPage):
    def __init__(self, title: str):
        super().__init__()
        self.setTitle(title)
        self._complete = True

    def set_complete(self, complete: bool):
        if self._complete != complete:
            self._complete = complete
            self.completeChanged.emit()

    def isComplete(self):  # noqa: N802 - Qt override
        return self._complete



class _ConfirmBridge(QObject):
    """Thread-safe confirmation: worker thread asks, GUI thread answers.

    The worker blocks on an Event (with timeout + cancel check), the
    signal is queued to the GUI thread which shows the dialog. Used
    for the OneDrive drive confirmation (name/e-mail) mid-connect.
    """

    requested = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        self._event = threading.Event()
        self._result = False
        self._cancel_event = None

    def ask(self, info: dict, cancel_event=None,
            timeout: float = 600) -> bool:
        self._event.clear()
        self._result = False
        self._cancel_event = cancel_event
        self.requested.emit(dict(info or {}))
        deadline = time.monotonic() + timeout
        while not self._event.wait(0.1):
            if cancel_event is not None and cancel_event.is_set():
                return False
            if time.monotonic() >= deadline:
                return False
        return self._result

    def answer(self, result: bool):
        self._result = bool(result)
        self._event.set()

class ConnectWizard(QWizard):
    """First-run / add-account wizard: provider -> credentials -> connect
    (worker thread, waiting state) -> done. Provider-specific fields:
    drive/onedrive/box optional client_id/secret, mega user/password/2FA."""

    def __init__(self, window: "MainWindow | None" = None, *, paths=None,
                 settings=None, account_manager=None, lang: str | None = None,
                 parent=None):
        super().__init__(parent if parent is not None else window)
        self.window = window
        self.paths = paths or (window.paths if window else core.Paths())
        self.settings = settings or (window.settings if window else core.Settings())
        self.account_manager = account_manager or (
            window.account_manager if window else None)
        self.lang = lang or (window.lang if window else
                             core.resolve_language(self.settings.language))
        self._worker = None
        self._connect_started = False
        self._label_edited = False
        self.connected_account = None
        self._cancel_event = threading.Event()
        self._cancelling = False
        self._confirm_bridge = _ConfirmBridge(self)
        self._confirm_bridge.requested.connect(self._confirm_drive)

        self.setWindowTitle(t(self.lang, "wizard_title"))
        self.setModal(True)
        self.setWizardStyle(QWizard.WizardStyle.ModernStyle)
        self.setMinimumSize(760, 560)
        fit_window(self, 920, 700, window)
        self.setButtonText(QWizard.WizardButton.NextButton, t(self.lang, "btn_next"))
        self.setButtonText(QWizard.WizardButton.BackButton, t(self.lang, "btn_back"))
        self.setButtonText(QWizard.WizardButton.FinishButton, t(self.lang, "btn_finish"))
        self.setButtonText(QWizard.WizardButton.CancelButton, t(self.lang, "btn_cancel"))

        # Item 78: welcome -> provider (with descriptions) ->
        # sign-in steps -> connect -> space limit -> summary.
        self.welcome_page = self._build_welcome_page()
        self.provider_page = self._build_provider_page()
        self.credentials_page = self._build_credentials_page()
        self.connect_page = self._build_connect_page()
        self.space_page = self._build_space_page()
        self.done_page = self._build_done_page()
        for page in (self.welcome_page, self.provider_page,
                     self.credentials_page, self.connect_page,
                     self.space_page, self.done_page):
            self.addPage(page)
        self.currentIdChanged.connect(self._page_changed)

    # -- pages -------------------------------------------------------------
    def _scrollable_page(self, title: str):
        """Wizard page whose content scrolls instead of clipping."""
        page = _WizardPage(title)
        outer = QVBoxLayout(page)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)
        return page, layout

    def _build_welcome_page(self) -> _WizardPage:
        page, layout = self._scrollable_page(
            t(self.lang, "wizard_welcome_title"))
        body = QLabel(t(self.lang, "wizard_welcome_body"))
        body.setWordWrap(True)
        layout.addWidget(body)
        layout.addStretch(1)
        return page

    def _build_space_page(self) -> _WizardPage:
        page, layout = self._scrollable_page(
            t(self.lang, "wizard_space_title"))
        body = QLabel(t(self.lang, "wizard_space_body"))
        body.setWordWrap(True)
        layout.addWidget(body)
        form = QFormLayout()
        self.space_gb = QDoubleSpinBox(
            minimum=0.1, maximum=10000, decimals=1)
        self.space_gb.setValue(
            float(getattr(self.settings, "cache_max_gb", 20.0)))
        form.addRow(t(self.lang, "wizard_space_label"), self.space_gb)
        layout.addLayout(form)
        layout.addStretch(1)
        return page

    def _build_provider_page(self) -> _WizardPage:
        page, layout = self._scrollable_page(
            t(self.lang, "wizard_provider_title"))
        intro = QLabel(t(self.lang, "wizard_first_intro") + "\n\n"
                       + t(self.lang, "wizard_provider_intro"))
        intro.setWordWrap(True)
        layout.addWidget(intro)
        layout.addWidget(QLabel(t(self.lang, "provider_label")))
        self.provider_radios: dict[str, QRadioButton] = {}
        self.provider_desc_labels: dict[str, QLabel] = {}
        for provider in PROVIDER_IDS:
            radio = QRadioButton(provider_label(self.lang, provider))
            radio.toggled.connect(
                lambda checked, p=provider: self._provider_toggled(p, checked))
            self.provider_radios[provider] = radio
            layout.addWidget(radio)
            desc = QLabel(t(self.lang,
                            f"wizard_provider_desc_{provider}"))
            desc.setObjectName("muted")
            desc.setWordWrap(True)
            desc.setContentsMargins(24, 0, 0, 6)
            self.provider_desc_labels[provider] = desc
            layout.addWidget(desc)
        self.provider_radios["drive"].setChecked(True)
        form = QFormLayout()
        self.label_edit = QLineEdit(provider_label(self.lang, "drive"))
        self.label_edit.textEdited.connect(lambda _text: setattr(self, "_label_edited", True))
        form.addRow(t(self.lang, "account_label_label"), self.label_edit)
        layout.addLayout(form)
        hint = QLabel(t(self.lang, "wizard_label_hint"))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        layout.addStretch(1)
        return page

    def _build_credentials_page(self) -> _WizardPage:
        page, layout = self._scrollable_page(
            t(self.lang, "wizard_credentials_title"))
        steps_title = QLabel(t(self.lang, "wizard_signin_steps_title"))
        font = steps_title.font()
        font.setBold(True)
        steps_title.setFont(font)
        layout.addWidget(steps_title)
        self.signin_steps = QLabel()
        self.signin_steps.setWordWrap(True)
        layout.addWidget(self.signin_steps)

        self.oauth_group = QGroupBox()
        oauth_layout = QVBoxLayout(self.oauth_group)
        self.oauth_intro = QLabel()
        self.oauth_intro.setWordWrap(True)
        oauth_layout.addWidget(self.oauth_intro)
        form = QFormLayout()
        self.client_id = QLineEdit()
        self.client_secret = QLineEdit()
        self.client_secret.setEchoMode(QLineEdit.EchoMode.Password)
        self.client_id_label = QLabel(t(self.lang, "wizard_client_id"))
        self.client_secret_label = QLabel(t(self.lang, "wizard_client_secret"))
        form.addRow(self.client_id_label, self.client_id)
        form.addRow(self.client_secret_label, self.client_secret)
        oauth_layout.addLayout(form)
        # Always visible: own vs shared OAuth client (0.5.4). The
        # shared-client rate-limit error must never be a surprise.
        self.client_mode_label = QLabel()
        self.client_mode_label.setWordWrap(True)
        oauth_layout.addWidget(self.client_mode_label)
        self.client_id.textChanged.connect(self._refresh_client_mode)
        self.client_secret.textChanged.connect(self._refresh_client_mode)
        self._refresh_client_mode()
        self.oauth_hint = QLabel()
        self.oauth_hint.setWordWrap(True)
        oauth_layout.addWidget(self.oauth_hint)
        # Item 49: step-by-step own-Google-client walkthrough with
        # buttons to the exact Console pages and one-click copy of
        # the scope / justification. Drive only.
        self.google_steps = QGroupBox(
            t(self.lang, "wizard_google_steps_title"))
        steps_layout = QVBoxLayout(self.google_steps)
        for key in ("wizard_google_why", "wizard_google_step1",
                    "wizard_google_step2", "wizard_google_step3",
                    "wizard_google_step4", "wizard_google_step5"):
            label = QLabel(t(self.lang, key))
            label.setWordWrap(True)
            steps_layout.addWidget(label)
        self.google_url_btns = {}
        for name, key in (("project", "btn_open_console_project"),
                          ("api", "btn_open_console_api"),
                          ("consent", "btn_open_console_consent"),
                          ("credentials",
                           "btn_open_console_credentials")):
            btn = QPushButton(t(self.lang, key))
            btn.clicked.connect(
                lambda _checked=False, n=name:
                self._open_google_console(n))
            self.google_url_btns[name] = btn
            steps_layout.addWidget(btn)
        self.copy_scope_btn = QPushButton(t(self.lang, "btn_copy_scope"))
        self.copy_scope_btn.clicked.connect(
            lambda: self._copy_text(core.GOOGLE_DRIVE_SCOPE))
        steps_layout.addWidget(self.copy_scope_btn)
        self.copy_just_btn = QPushButton(
            t(self.lang, "btn_copy_justification"))
        self.copy_just_btn.clicked.connect(
            lambda: self._copy_text(core.GOOGLE_JUSTIFICATION))
        steps_layout.addWidget(self.copy_just_btn)
        oauth_layout.addWidget(self.google_steps)
        self.oauth_guide_btn = QPushButton(
            t(self.lang, "btn_oauth_guide"))
        self.oauth_guide_btn.clicked.connect(
            lambda: HelpDialog(self, guide_only=True).exec())
        oauth_layout.addWidget(self.oauth_guide_btn)
        layout.addWidget(self.oauth_group)

        self.mega_group = QGroupBox(provider_label(self.lang, "mega"))
        mega_layout = QVBoxLayout(self.mega_group)
        mega_form = QFormLayout()
        self.mega_user = QLineEdit()
        self.mega_password = QLineEdit()
        self.mega_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.mega_2fa = QLineEdit()
        mega_form.addRow(t(self.lang, "mega_user"), self.mega_user)
        mega_form.addRow(t(self.lang, "mega_password"), self.mega_password)
        mega_form.addRow(t(self.lang, "mega_2fa"), self.mega_2fa)
        mega_layout.addLayout(mega_form)
        mega_hint = QLabel(t(self.lang, "mega_hint"))
        mega_hint.setWordWrap(True)
        mega_layout.addWidget(mega_hint)
        layout.addWidget(self.mega_group)

        self.nas_group = QGroupBox(provider_label(self.lang, "nas"))
        nas_layout = QVBoxLayout(self.nas_group)
        nas_intro = QLabel(t(self.lang, "wizard_intro_nas"))
        nas_intro.setWordWrap(True)
        nas_layout.addWidget(nas_intro)
        nas_form = QFormLayout()
        self.nas_protocol = QComboBox()
        for protocol, label in (("webdav", "WebDAV"), ("smb", "SMB"),
                                ("sftp", "SFTP")):
            self.nas_protocol.addItem(label, protocol)
        self.nas_address = QLineEdit()
        self.nas_user = QLineEdit()
        self.nas_password = QLineEdit()
        self.nas_password.setEchoMode(QLineEdit.EchoMode.Password)
        self.nas_folder = QLineEdit()
        nas_form.addRow(t(self.lang, "nas_protocol"), self.nas_protocol)
        nas_form.addRow(t(self.lang, "nas_address"), self.nas_address)
        nas_form.addRow(t(self.lang, "nas_user"), self.nas_user)
        nas_form.addRow(t(self.lang, "nas_password"), self.nas_password)
        nas_form.addRow(t(self.lang, "nas_folder"), self.nas_folder)
        nas_layout.addLayout(nas_form)
        nas_hint = QLabel(t(self.lang, "nas_hint"))
        nas_hint.setWordWrap(True)
        nas_layout.addWidget(nas_hint)
        self.nas_test_btn = QPushButton(
            t(self.lang, "btn_test_connection"))
        self.nas_test_btn.clicked.connect(self._test_nas_connection)
        nas_layout.addWidget(self.nas_test_btn)
        self.nas_test_status = QLabel()
        self.nas_test_status.setWordWrap(True)
        nas_layout.addWidget(self.nas_test_status)
        self._nas_test_worker = None
        layout.addWidget(self.nas_group)
        layout.addStretch(1)
        return page

    def _build_connect_page(self) -> _WizardPage:
        page, layout = self._scrollable_page(
            t(self.lang, "wizard_connect_title"))
        page.set_complete(False)
        self.connect_status = QLabel(t(self.lang, "wizard_waiting"))
        self.connect_status.setWordWrap(True)
        layout.addWidget(self.connect_status)
        self.retry_btn = QPushButton(t(self.lang, "btn_retry"))
        self.retry_btn.setVisible(False)
        self.retry_btn.clicked.connect(self._start_connect)
        layout.addWidget(self.retry_btn)
        self.cancel_connect_btn = QPushButton(
            t(self.lang, "btn_cancel_connect"))
        self.cancel_connect_btn.setVisible(False)
        self.cancel_connect_btn.clicked.connect(self._cancel_connect)
        layout.addWidget(self.cancel_connect_btn)
        self.details_btn = QPushButton(t(self.lang, "btn_details"))
        self.details_btn.setVisible(False)
        self.details_btn.clicked.connect(self._toggle_details)
        layout.addWidget(self.details_btn)
        self.details_text = QPlainTextEdit()
        self.details_text.setReadOnly(True)
        self.details_text.setVisible(False)
        self.details_text.setMinimumHeight(120)
        layout.addWidget(self.details_text)
        layout.addStretch(1)
        return page

    def _build_done_page(self) -> _WizardPage:
        page, layout = self._scrollable_page(
            t(self.lang, "wizard_summary_title"))
        self.done_label = QLabel(t(self.lang, "wizard_done"))
        self.done_label.setWordWrap(True)
        layout.addWidget(self.done_label)
        layout.addStretch(1)
        return page

    # -- behaviour -----------------------------------------------------------
    def selected_provider(self) -> str:
        for provider, radio in self.provider_radios.items():
            if radio.isChecked():
                return provider
        return "drive"

    def set_provider(self, provider: str):
        if provider in self.provider_radios:
            self.provider_radios[provider].setChecked(True)

    def _provider_toggled(self, provider: str, checked: bool):
        if checked and not self._label_edited and hasattr(self, "label_edit"):
            self.label_edit.setText(provider_label(self.lang, provider))

    def _page_changed(self, page_id: int):
        page = self.page(page_id)
        if page is self.credentials_page:
            self._refresh_credentials_page()
        elif page is self.connect_page and not self._connect_started:
            self._start_connect()
        elif page is self.done_page:
            self._refresh_summary()

    def _refresh_summary(self):
        label = self.label_edit.text().strip() or provider_label(
            self.lang, self.selected_provider())
        self.done_label.setText(t(
            self.lang, "wizard_summary_body", label=label,
            provider=provider_label(self.lang,
                                    self.selected_provider()),
            gb=f"{self.space_gb.value():g}"))

    def _refresh_client_mode(self, _text=None):
        own = bool(self.client_id.text().strip()
                   and self.client_secret.text().strip())
        self.client_mode_label.setText(t(
            self.lang,
            "wizard_client_own" if own else "wizard_client_shared"))

    def _refresh_credentials_page(self):
        provider = self.selected_provider()
        steps_key = ("wizard_signin_steps_mega" if provider == "mega"
                     else "wizard_signin_steps_nas"
                     if provider == "nas"
                     else "wizard_signin_steps_oauth")
        self.signin_steps.setText(t(self.lang, steps_key))
        is_mega = provider == "mega"
        is_nas = provider == "nas"
        self.mega_group.setVisible(is_mega)
        self.nas_group.setVisible(is_nas)
        self.oauth_group.setVisible(not is_mega and not is_nas)
        if not is_mega and not is_nas:
            self.oauth_group.setTitle(provider_label(self.lang, provider))
            self.oauth_intro.setText(
                t(self.lang, f"wizard_intro_{provider}"))
            self.oauth_guide_btn.setVisible(provider == "drive")
            self.google_steps.setVisible(provider == "drive")
            hint_key = {"onedrive": "onedrive_hint", "box": "box_hint"}.get(provider)
            self.oauth_hint.setText(
                t(self.lang, hint_key) if hint_key else t(self.lang, "wizard_client_hint"))

    def validateCurrentPage(self):  # noqa: N802 - Qt override
        page = self.currentPage()
        if page is self.provider_page and not self.label_edit.text().strip():
            QMessageBox.warning(self, t(self.lang, "err_title"),
                                t(self.lang, "account_label_label"))
            return False
        if page is self.credentials_page:
            if self.selected_provider() == "mega":
                if not self.mega_user.text().strip() or not self.mega_password.text():
                    QMessageBox.warning(self, t(self.lang, "err_title"),
                                        t(self.lang, "mega_hint"))
                    return False
            elif self.selected_provider() == "nas":
                if not self._nas_fields_valid():
                    QMessageBox.warning(self, t(self.lang, "err_title"),
                                        t(self.lang, "err_nas_fields"))
                    return False
            elif self.selected_provider() == "drive":
                # Item 49: format check with an understandable
                # message; empty pair stays allowed (shared client).
                problem = core.validate_google_client(
                    self.client_id.text(), self.client_secret.text())
                if problem:
                    QMessageBox.warning(
                        self, t(self.lang, "err_title"),
                        t(self.lang, problem))
                    return False
            elif bool(self.client_id.text().strip()) != bool(self.client_secret.text().strip()):
                QMessageBox.warning(self, t(self.lang, "err_title"),
                                    t(self.lang, "err_client_pair"))
                return False
        return True

    def _nas_fields(self) -> dict:
        return dict(
            nas_protocol=str(self.nas_protocol.currentData() or "webdav"),
            nas_address=self.nas_address.text().strip(),
            nas_path=self.nas_folder.text().strip(),
            user=self.nas_user.text().strip(),
            password=self.nas_password.text())

    def _nas_fields_valid(self) -> bool:
        fields = self._nas_fields()
        if not fields["nas_address"] or not fields["user"] \
                or not fields["password"]:
            return False
        if accounts_mod is None:
            return True
        try:
            accounts_mod.normalize_nas_address(
                fields["nas_protocol"], fields["nas_address"])
            accounts_mod._check_nas_path(fields["nas_path"])
        except ValueError:
            return False
        return True

    def _test_nas_connection(self):
        """Connection test before saving; nothing is stored."""
        if self._nas_test_worker is not None \
                and self._nas_test_worker.isRunning():
            return
        if not self._nas_fields_valid():
            self.nas_test_status.setText(t(self.lang, "err_nas_fields"))
            return
        if self.account_manager is None:
            self.nas_test_status.setText(t(self.lang, "err_generic"))
            return
        self.nas_test_btn.setEnabled(False)
        self.nas_test_status.setText(t(self.lang, "nas_testing"))
        fields = self._nas_fields()
        mgr = self.account_manager
        self._nas_test_worker = Worker(
            lambda: mgr.test_nas_connection(**fields), self)
        self._nas_test_worker.done.connect(self._nas_test_done)
        self._nas_test_worker.failed.connect(self._nas_test_failed)
        self._nas_test_worker.start()

    def _nas_test_done(self, _info):
        self.nas_test_btn.setEnabled(True)
        self.nas_test_status.setText(t(self.lang, "nas_test_ok"))

    def _nas_test_failed(self, key, _fmt):
        self.nas_test_btn.setEnabled(True)
        self.nas_test_status.setText(t(
            self.lang,
            "err_nas_fields" if key == "err_nas_fields"
            else "nas_test_failed"))

    def _open_google_console(self, name: str):
        """Open one fixed Google Cloud Console page (item 49)."""
        url = core.GOOGLE_CONSOLE_URLS.get(name)
        if url:
            QDesktopServices.openUrl(QUrl(url))

    def _copy_text(self, text: str):
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        self.client_mode_label.setText(
            t(self.lang, "copied_to_clipboard"))

    def _start_connect(self):
        try:
            self._start_connect_inner()
        except Exception as exc:
            log.exception("connect start failed in wizard")
            self._connect_started = False
            self.cancel_connect_btn.setVisible(False)
            self.connect_status.setText(t(self.lang, "err_generic"))
            self.details_text.setPlainText(core.redact(
                f"{type(exc).__name__}: {exc}")[:500])
            self.details_btn.setVisible(True)
            self.retry_btn.setVisible(True)
            self.connect_page.set_complete(False)
            if self.window is not None:
                self.window.notify(t(self.lang, "notify_error_title"),
                                   t(self.lang, "err_generic"))

    def _start_connect_inner(self):
        if self._worker is not None and self._worker.isRunning():
            return  # double-click / back-forward guard
        if self.account_manager is None:
            self.connect_status.setText(
                t(self.lang, "err_generic"))
            self.retry_btn.setVisible(True)
            return
        self._connect_started = True
        self._cancelling = False
        self._cancel_event = threading.Event()
        cancel_event = self._cancel_event
        self.connect_page.set_complete(False)
        self.retry_btn.setVisible(False)
        self.details_btn.setVisible(False)
        self.details_text.setVisible(False)
        self.details_text.clear()
        self.cancel_connect_btn.setVisible(True)
        self.cancel_connect_btn.setEnabled(True)
        back = self.button(QWizard.WizardButton.BackButton)
        if back is not None:
            back.setEnabled(False)
        provider = self.selected_provider()
        # Read every field fresh: after going back and modifying the
        # data, the retry uses the modified values, never stale ones.
        label = self.label_edit.text().strip() or provider_label(
            self.lang, provider)
        status = t(
            self.lang,
            "wizard_waiting_mega" if provider == "mega"
            else "wizard_waiting_nas" if provider == "nas"
            else "wizard_waiting")
        if provider not in ("mega", "nas"):
            own = bool(self.client_id.text().strip()
                       and self.client_secret.text().strip())
            status += "\n\n" + t(
                self.lang,
                "wizard_client_own" if own else "wizard_client_shared")
        self.connect_status.setText(status)
        nas_fields = self._nas_fields() if provider == "nas" else {}
        kwargs = dict(
            client_id=self.client_id.text().strip(),
            client_secret=self.client_secret.text().strip(),
            user=(nas_fields.get("user") if provider == "nas"
                  else self.mega_user.text().strip()),
            password=(nas_fields.get("password") if provider == "nas"
                      else self.mega_password.text()),
            nas_protocol=nas_fields.get("nas_protocol", ""),
            nas_address=nas_fields.get("nas_address", ""),
            nas_path=nas_fields.get("nas_path", ""),
            twofa=self.mega_2fa.text().strip(),
            icon_file=find_icon(),
            cancel_event=cancel_event,
        )
        if provider == "onedrive":
            bridge = self._confirm_bridge
            kwargs["drive_confirm"] = lambda info: bridge.ask(
                info, cancel_event=cancel_event)
        mgr = self.account_manager
        self._worker = Worker(
            lambda: mgr.connect_account(provider, label, **kwargs), self)
        self._worker.done.connect(self._connect_done)
        self._worker.failed.connect(self._connect_failed)
        self._worker.start()

    def _toggle_details(self):
        self.details_text.setVisible(not self.details_text.isVisible())

    def _cancel_connect(self):
        if self._worker is not None and self._worker.isRunning():
            self._cancelling = True
            self._cancel_event.set()
            self._confirm_bridge.answer(False)
            self.cancel_connect_btn.setEnabled(False)
            self.connect_status.setText(
                t(self.lang, "err_connect_cancelled"))

    def _confirm_drive(self, info):
        """GUI-thread OneDrive confirmation with drive name/e-mail."""
        name = str((info or {}).get("drive_name") or "")
        email = str((info or {}).get("drive_email") or "")
        if name or email:
            text = t(self.lang, "onedrive_confirm",
                     name=name or "?", email=email or "?")
        else:
            text = t(self.lang, "onedrive_confirm_unknown")
        answer = ask_yes_no(
            self, provider_label(self.lang, "onedrive"), text,
            default_no=True)
        self._confirm_bridge.answer(
            answer)

    def _clear_secrets(self):
        for field in (self.client_secret, self.mega_password,
                      self.mega_2fa, self.nas_password):
            field.clear()

    def _connect_done(self, account):
        back = self.button(QWizard.WizardButton.BackButton)
        if back is not None:
            back.setEnabled(True)
        self.connected_account = account
        self._clear_secrets()
        self.cancel_connect_btn.setVisible(False)
        label = getattr(account, "label", "") or self.label_edit.text()
        self.connect_status.setText(
            t(self.lang, "wizard_done_generic", label=label))
        self.done_label.setText(
            t(self.lang, "wizard_done_generic", label=label))
        self.connect_page.set_complete(True)
        orphan = (getattr(self.account_manager, "last_connect_info", {})
                  or {}).get("orphan_remote")
        if orphan and self.window is not None:
            self.window.notify(
                t(self.lang, "orphan_title"),
                t(self.lang, "err_orphan_remote", remote=orphan))
        if self.window is not None:
            self.window.refresh()

    def _connect_failed(self, key, fmt):
        back = self.button(QWizard.WizardButton.BackButton)
        if back is not None:
            back.setEnabled(True)
        self._clear_secrets()
        self._connect_started = False  # back + modified data + retry
        self.cancel_connect_btn.setVisible(False)
        fmt = dict(fmt or {})
        detail = str(fmt.pop("detail", "") or "").strip()
        fmt.pop("log", None)  # error texts name no log file (item 23)
        log.error("connect failed in wizard: %s", key)
        message = t(self.lang, key, **fmt)
        self.connect_status.setText(message)
        if detail:
            # Exact (already secret-redacted) reason, one click away:
            # never only a generic "sign-in failed" (0.5.1 report).
            self.details_text.setPlainText(detail)
            self.details_btn.setVisible(True)
        self.retry_btn.setVisible(True)
        self.connect_page.set_complete(False)
        if self._cancelling:
            # Cancel was requested via wizard Cancel: now that the
            # worker cleaned up, really close.
            self._cancelling = False
            super().reject()
            return
        if key not in ("err_connect_cancelled", "err_operation_busy") \
                and self.window is not None:
            self.window.notify(t(self.lang, "notify_error_title"), message)

    def accept(self):  # noqa: D102 - Qt override
        self._clear_secrets()
        try:
            updated = core.update_settings(
                self.paths, self.settings, wizard_done=True,
                cache_max_gb=float(self.space_gb.value()))
            self.settings = updated
            if self.window is not None:
                self.window.settings = updated
        except (ValueError, OSError):
            log.exception("saving wizard_done failed")
        if self.window is not None:
            self.window.refresh()
        super().accept()

    def reject(self):  # noqa: D102 - Qt override
        if self._worker is not None and self._worker.isRunning():
            # Mégse really interrupts: kill the connect worker's
            # rclone, clean the half-made remote, then close.
            self._cancel_connect()
            return
        self._clear_secrets()
        super().reject()



class TrashVersionsDialog(QDialog):
    """Trash + earlier versions with restore (item 50).

    Listing is metadata only. Restore always asks first, and a
    name conflict is reported, never silently overwritten. Where
    the provider API cannot do this reliably, the dialog says so
    and offers the provider website instead.
    """

    def __init__(self, window, account):
        super().__init__(window)
        self.window = window
        self.lang = window.lang
        self.account = account
        self._trash_items: list[dict] = []
        self._version_items: list[dict] = []
        self.setWindowTitle(t(self.lang, "trash_versions_title",
                              label=account.label))
        self.setMinimumSize(720, 540)
        fit_window(self, 860, 640, window)
        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        # Trash tab
        trash_page = QWidget()
        trash_layout = QVBoxLayout(trash_page)
        self.trash_list = QListWidget()
        self.trash_list.setWordWrap(True)
        trash_layout.addWidget(self.trash_list, 1)
        self.restore_trash_btn = QPushButton(
            t(self.lang, "btn_restore_selected"))
        self.restore_trash_btn.clicked.connect(self._restore_trash)
        trash_layout.addWidget(self.restore_trash_btn)
        self.tabs.addTab(trash_page, t(self.lang, "tab_trash"))
        # Versions tab
        versions_page = QWidget()
        versions_layout = QVBoxLayout(versions_page)
        versions_layout.addWidget(
            QLabel(t(self.lang, "versions_pick_file")))
        pick_row = QHBoxLayout()
        self.version_path = QLineEdit()
        self.version_path.setPlaceholderText("folder/file.txt")
        pick_row.addWidget(self.version_path, 1)
        self.load_versions_btn = QPushButton(t(self.lang, "btn_refresh"))
        self.load_versions_btn.clicked.connect(self._load_versions)
        pick_row.addWidget(self.load_versions_btn)
        versions_layout.addLayout(pick_row)
        self.versions_list = QListWidget()
        self.versions_list.setWordWrap(True)
        versions_layout.addWidget(self.versions_list, 1)
        self.restore_version_btn = QPushButton(
            t(self.lang, "btn_restore_selected"))
        self.restore_version_btn.clicked.connect(self._restore_version)
        versions_layout.addWidget(self.restore_version_btn)
        self.tabs.addTab(versions_page, t(self.lang, "tab_versions"))
        layout.addWidget(self.tabs, 1)
        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        layout.addWidget(self.status_label)
        row = QHBoxLayout()
        row.addStretch(1)
        close = QPushButton(t(self.lang, "btn_close"))
        close.clicked.connect(self.accept)
        row.addWidget(close)
        layout.addLayout(row)
        self._load_trash()

    # -- helpers -----------------------------------------------------
    def _supported(self) -> bool:
        return trash_mod is not None and trash_mod.supported(
            self.account.provider)

    def _fmt_item(self, item: dict) -> str:
        name = str(item.get("name") or item.get("path")
                   or item.get("id") or "?")
        parts = [name]
        size = item.get("size")
        if isinstance(size, (int, float)) and size >= 0:
            parts.append(core.human_size(int(size)))
        when = item.get("deleted_at") or item.get("modified") or ""
        if when:
            parts.append(str(when))
        return "  ·  ".join(parts)

    def _load_trash(self):
        caps = {}
        if trash_mod is not None and hasattr(trash_mod, "capabilities"):
            try:
                caps = trash_mod.capabilities(self.account.provider)
            except Exception:
                caps = {}
        if self._supported() and caps and not caps.get("trash_list"):
            # Honest per-operation support (OneDrive: versions yes,
            # trash list no reliable Graph API) -- web pointer for
            # the trash tab, versions tab keeps working.
            self.trash_list.addItem(
                t(self.lang, "restore_unsupported"))
            self.restore_trash_btn.setEnabled(False)
            return
        if not self._supported():
            self.status_label.setText(
                t(self.lang, "restore_unsupported"))
            self.restore_trash_btn.setEnabled(False)
            self.restore_version_btn.setEnabled(False)
            self.load_versions_btn.setEnabled(False)
            return
        self.status_label.setText(t(self.lang, "versions_loading"))
        mgr, acc = self.window.account_manager, self.account

        def done(items):
            self._trash_items = list(items or [])
            self.trash_list.clear()
            if not self._trash_items:
                self.trash_list.addItem(t(self.lang, "trash_empty"))
            for item in self._trash_items:
                self.trash_list.addItem(self._fmt_item(item))
            self.status_label.setText("")

        def failed(_key, _fmt):
            self.status_label.setText(t(self.lang, "err_trash_failed"))

        self.window._run_worker(
            lambda: trash_mod.list_trash(mgr, acc),
            on_done=done, on_failed=failed, quiet=True)

    def _load_versions(self):
        rel = self.version_path.text().strip().strip("/")
        if not rel or not self._supported():
            return
        self.status_label.setText(t(self.lang, "versions_loading"))
        mgr, acc = self.window.account_manager, self.account

        def done(items):
            self._version_items = list(items or [])
            self.versions_list.clear()
            if not self._version_items:
                self.versions_list.addItem(
                    t(self.lang, "versions_empty"))
            for item in self._version_items:
                self.versions_list.addItem(self._fmt_item(
                    dict(item, name=rel)))
            self.status_label.setText("")

        def failed(_key, _fmt):
            self.status_label.setText(t(self.lang, "restore_failed"))

        self.window._run_worker(
            lambda: trash_mod.list_versions(mgr, acc, rel),
            on_done=done, on_failed=failed, quiet=True)

    def _report_restore(self, result, name: str):
        status = str((result or {}).get("status") or "ok")
        if status == "conflict":
            QMessageBox.warning(
                self, t(self.lang, "err_title"),
                t(self.lang, "restore_conflict", name=name))
        elif status in ("ok", "restored"):
            QMessageBox.information(
                self, "ZsSync",
                t(self.lang, "restore_done",
                  name=str((result or {}).get("name") or name)))
            self._load_trash()
        else:
            QMessageBox.warning(
                self, t(self.lang, "err_title"),
                t(self.lang, "restore_failed"))

    def _restore_trash(self):
        row = self.trash_list.currentRow()
        if row < 0 or row >= len(self._trash_items):
            return
        item = self._trash_items[row]
        name = str(item.get("name") or item.get("id") or "?")
        if not ask_yes_no(
                self, t(self.lang, "tab_trash"),
                t(self.lang, "restore_confirm_trash", name=name),
                default_no=True):
            return
        mgr, acc = self.window.account_manager, self.account
        self.window._run_worker(
            lambda: trash_mod.restore_trash_item(
                mgr, acc, str(item.get("id")), confirm=True),
            on_done=lambda result: self._report_restore(result, name),
            on_failed=lambda _k, _f: self._report_restore(
                {"status": "error"}, name), quiet=True)

    def _restore_version(self):
        row = self.versions_list.currentRow()
        rel = self.version_path.text().strip().strip("/")
        if row < 0 or row >= len(self._version_items) or not rel:
            return
        item = self._version_items[row]
        when = str(item.get("modified") or "")
        if not ask_yes_no(
                self, t(self.lang, "tab_versions"),
                t(self.lang, "restore_confirm_version",
                  name=rel, when=when), default_no=True):
            return
        mgr, acc = self.window.account_manager, self.account
        version_id = str(item.get("version_id") or item.get("id"))
        overwrite = self.account.provider == "onedrive"
        self.window._run_worker(
            lambda: trash_mod.restore_version(
                mgr, acc, rel, version_id, confirm=True,
                overwrite=overwrite),
            on_done=lambda result: self._report_restore(result, rel),
            on_failed=lambda _k, _f: self._report_restore(
                {"status": "error"}, rel), quiet=True)


class _SleepBridge(QObject):
    """Reader thread -> GUI thread for PrepareForSleep (item 52)."""

    prepare = pyqtSignal(bool)


# ---------------------------------------------------------------------------
# Files view helpers (item 79). Pure where possible: name validation,
# breadcrumb parts, filter matching and the account-wide metadata
# search never download a file.
# ---------------------------------------------------------------------------

def validate_new_name(name: str) -> bool:
    name = str(name or "").strip()
    return bool(name) and "/" not in name and name not in (".", "..")


def breadcrumb_parts(rel: str) -> list[tuple[str, str]]:
    """[(label, relpath)] from root to the current folder."""
    parts = [("", "")]
    current = ""
    for piece in str(rel or "").split("/"):
        if not piece:
            continue
        current = f"{current}/{piece}" if current else piece
        parts.append((piece, current))
    return parts


def files_row_matches(row, filter_mode: str) -> bool:
    """row: (name, rel, is_dir, size, mtime, cached, pinned)."""
    is_dir = bool(row[2])
    cached = bool(row[5]) if len(row) > 5 else False
    pinned = bool(row[6]) if len(row) > 6 else False
    if filter_mode == "pinned":
        return pinned
    if filter_mode == "cloud":
        return not is_dir and not cached and not pinned
    if filter_mode == "folders":
        return is_dir
    if filter_mode == "files":
        return not is_dir
    return True


def search_account_rows(root: Path, needle: str, pins=(),
                        cached_check=None, limit: int = 1000,
                        max_entries: int = 20000) -> list:
    """Account-wide name search over mount metadata only.

    Walks directory listings (names/sizes/dates); opening or
    reading a file never happens here, so nothing downloads.
    Bounded entries/results keep a huge account responsive.
    """
    needle = str(needle or "").casefold()
    if not needle:
        return []
    rows = []
    seen = 0
    stack = [(Path(root), "")]
    while stack and len(rows) < limit and seen < max_entries:
        base, rel = stack.pop()
        try:
            entries = sorted(base.iterdir(),
                             key=lambda e: e.name.casefold())
        except OSError:
            continue
        for entry in entries:
            seen += 1
            if seen > max_entries or len(rows) >= limit:
                break
            if entry.is_symlink():
                continue
            try:
                is_dir = entry.is_dir()
                stat = entry.stat()
            except OSError:
                continue
            entry_rel = f"{rel}/{entry.name}" if rel else entry.name
            if is_dir:
                stack.append((entry, entry_rel))
            if needle in entry.name.casefold():
                cached = False
                if not is_dir and cached_check is not None:
                    try:
                        cached = bool(cached_check(
                            entry_rel, stat.st_size))
                    except Exception:
                        cached = False
                pinned = any(entry_rel == pin or
                             entry_rel.startswith(pin + "/")
                             for pin in pins)
                rows.append((entry.name, entry_rel, is_dir,
                             stat.st_size, stat.st_mtime, cached,
                             pinned))
    rows.sort(key=lambda r: (not r[2], r[1].casefold()))
    return rows


class FilesTreeItem(QTreeWidgetItem):
    """Sorts size/date numerically, folders first by name."""

    def __lt__(self, other):
        tree = self.treeWidget()
        column = tree.sortColumn() if tree is not None else 0
        if column in (2, 3):
            mine = self.data(0, Qt.ItemDataRole.UserRole + column)
            theirs = other.data(0, Qt.ItemDataRole.UserRole + column)
            return (mine or 0) < (theirs or 0)
        if column == 0:
            mine_dir = bool(self.data(0, Qt.ItemDataRole.UserRole + 1))
            theirs_dir = bool(
                other.data(0, Qt.ItemDataRole.UserRole + 1))
            if mine_dir != theirs_dir:
                return mine_dir
        return self.text(column).casefold() < other.text(
            column).casefold()


class FilesTreeWidget(QTreeWidget):
    """Drag out = explicit download copy; drop in = upload.

    ``drop_callback(paths)`` receives local paths dropped onto the
    view. Dragging selected items out offers their mount paths as
    URLs, so the receiving file manager copies them (that copy is
    the explicit user action that may download).
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.drop_callback = None
        self.mount_root = None
        self.setAcceptDrops(True)
        self.setDragEnabled(True)
        self.setDragDropMode(
            QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)

    def mimeData(self, items):  # noqa: N802 - Qt override
        mime = QMimeData()
        urls = []
        if self.mount_root is not None:
            for item in items:
                rel = item.data(0, Qt.ItemDataRole.UserRole)
                if rel:
                    urls.append(QUrl.fromLocalFile(
                        str(Path(self.mount_root) / rel)))
        if urls:
            mime.setUrls(urls)
        return mime

    def dragEnterEvent(self, event):  # noqa: N802 - Qt override
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragEnterEvent(event)

    def dragMoveEvent(self, event):  # noqa: N802 - Qt override
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
        else:
            super().dragMoveEvent(event)

    def dropEvent(self, event):  # noqa: N802 - Qt override
        paths = [url.toLocalFile() for url in event.mimeData().urls()
                 if url.isLocalFile() and url.toLocalFile()]
        # Dropping our own mount paths back onto the view is not
        # an upload.
        if self.mount_root is not None:
            root = str(Path(self.mount_root))
            paths = [path for path in paths
                     if not (path == root
                             or path.startswith(root + "/"))]
        if paths and self.drop_callback is not None:
            event.acceptProposedAction()
            self.drop_callback(paths)
            return
        event.ignore()


class MainWindow(QMainWindow):
    def __init__(self, paths: core.Paths, settings: core.Settings,
                 manager=None, account_manager=None, sync_store=None,
                 background: bool = False):
        super().__init__()
        self.paths = paths
        self.settings = settings
        self.manager = manager  # legacy stage-1 manager, may be None
        if account_manager is None and accounts_mod is not None:
            try:
                account_manager = accounts_mod.AccountManager(paths, settings)
            except Exception:
                log.exception("AccountManager creation failed")
        self.account_manager = account_manager
        if sync_store is None and sync_mod is not None:
            try:
                sync_store = sync_mod.SyncFolderStore(paths)
            except Exception:
                log.exception("SyncFolderStore creation failed")
        self.sync_store = sync_store
        self.lang = core.resolve_language(settings.language)
        self.background = background
        self._workers: list[Worker] = []
        self._busy: set[str] = set()  # operation keys, double-click guard
        self._quitting = False
        self._accounts: list = []
        self._folders: list = []
        self._conflicts: list[dict] = []
        self._about_cache: dict[str, dict | None] = {}
        # Honest state cache: unknown until the background check
        # answers; a failed check shows an error, never a false
        # "connected".
        self._state_cache: dict[str, object] = {}
        self._account_errors: dict[str, str] = {}
        self._folder_errors: dict[str, str] = {}
        self._storage_report: dict | None = None
        self._orphan_remotes: list[str] = []
        self._thumbnail_pref = "unknown"
        self._emblem_failed = False
        self._emblem_busy: set[str] = set()
        self._auto_failures: dict[str, int] = {}
        self._auto_next_retry: dict[str, float] = {}
        self._auto_notified: set[str] = set()
        self._battery_paused = False
        self._battery: dict = {}
        self._network_was_online: bool | None = None
        self._network_notifier = NetworkNotifier(time.monotonic())
        self._last_wall = time.time()
        self._last_mono = time.monotonic()
        self._interrupted_offered = False
        self._state_worker_running = False
        self._conflicts_worker_running = False
        self._storage_worker_running = False
        self._storage_refreshed_at = 0.0
        self._auto_mount_done = False
        self._app_prefs = load_app_prefs(paths)
        self._duplicate_mounts: set[str] = set()
        self._duplicate_offered = False
        # Running syncs by folder id: {automatic, cancel_event, folder,
        # account, stopped_reason} -- battery/sleep stop them (19).
        self._running_syncs: dict[str, dict] = {}
        # Item 47 sleep handling: delay inhibitor fd, preparation
        # generation (sleep abort), and mounts to restore on wake.
        self._sleep_inhibitor_fd = None
        self._sleep_watch_ok = False
        self._sleeping = False
        self._sleep_preparing = False
        self._sleep_generation = 0
        self._sleep_remount_ids: set[str] = set()
        self._pin_refresh_at = 0.0
        self._update_notified_version = ""
        self._pin_conflicts_notified: set[str] = set()

        icon = find_icon()
        self.setWindowIcon(app_qicon())
        self.setMinimumSize(920, 600)
        fit_window(self, 1220, 800)

        # 1.1.2 interface refresh: sidebar navigation, header with
        # logo, account cards. The QTabWidget stays as the page
        # container (tab bar hidden, sidebar drives it) so every
        # existing page, signal and test keeps working unchanged.
        # Item 67: chosen font size first, so layout metrics are
        # measured with the real type size from the start.
        self.apply_font_size()
        central = QWidget()
        root = QHBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)

        sidebar = QFrame()
        sidebar.setObjectName("sidebar")
        sidebar.setMinimumWidth(200)
        sidebar.setMaximumWidth(280)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(14, 16, 14, 14)
        side.setSpacing(6)
        header = QHBoxLayout()
        self.logo_label = QLabel()
        logo = app_qicon().pixmap(40, 40)
        if not logo.isNull():
            self.logo_label.setPixmap(logo)
        header.addWidget(self.logo_label)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.title_label = QLabel("ZsSync")
        self.title_label.setObjectName("title")
        self.title_label.setWordWrap(True)
        self.subtitle_label = QLabel()
        self.subtitle_label.setObjectName("muted")
        self.subtitle_label.setWordWrap(True)
        for _lbl in (self.title_label, self.subtitle_label):
            _lbl.setSizePolicy(QSizePolicy.Policy.Ignored,
                               QSizePolicy.Policy.Preferred)
            _lbl.setMinimumWidth(0)
        titles.addWidget(self.title_label)
        titles.addWidget(self.subtitle_label)
        header.addLayout(titles, 1)
        side.addLayout(header)
        side.addSpacing(14)
        self.nav_list = QListWidget()
        self.nav_list.setObjectName("nav")
        self.nav_list.setIconSize(QSize(20, 20))
        for theme_icon in ("system-users", "folder", "folder-sync",
                           "view-history"):
            item = QListWidgetItem()
            nav_icon = QIcon.fromTheme(theme_icon)
            item.setIcon(nav_icon if not nav_icon.isNull()
                         else app_qicon())
            self.nav_list.addItem(item)
        self.nav_list.setCurrentRow(0)
        self.nav_list.currentRowChanged.connect(
            lambda row: self.tabs.setCurrentIndex(row)
            if 0 <= row < 4 else None)
        side.addWidget(self.nav_list, 1)
        self.wizard_btn = QPushButton()
        self.settings_btn = QPushButton()
        self.help_btn = QPushButton()
        self.about_btn = QPushButton()
        for btn, theme_icon in (
                (self.settings_btn, "preferences-system"),
                (self.help_btn, "help-browser"),
                (self.about_btn, "help-about")):
            btn.setObjectName("navBtn")
            nav_icon = QIcon.fromTheme(theme_icon)
            if not nav_icon.isNull():
                btn.setIcon(nav_icon)
        self.wizard_btn.setObjectName("primary")
        self.wizard_btn.clicked.connect(self._open_wizard)
        self.settings_btn.clicked.connect(self._open_settings)
        self.help_btn.clicked.connect(
            lambda: HelpDialog(self).exec())
        self.about_btn.clicked.connect(
            lambda: AboutDialog(self).exec())
        side.addWidget(self.settings_btn)
        side.addWidget(self.help_btn)
        side.addWidget(self.about_btn)
        self.version_label = QLabel(f"ZsSync {core.__version__}")
        self.version_label.setObjectName("muted")
        self.version_label.setWordWrap(True)
        side.addWidget(self.version_label)
        root.addWidget(sidebar)

        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(20, 16, 20, 14)
        layout.setSpacing(10)
        top = QHBoxLayout()
        self.summary_label = QLabel()
        self.summary_label.setWordWrap(True)
        # Item 55/57: at 1.2 text scale main-window texts were
        # clipped on the left; labels must shrink and wrap.
        self.summary_label.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.summary_label.setMinimumWidth(0)
        top.addWidget(self.summary_label, 1)
        layout.addLayout(top)
        # Item 48: update banner, hidden until a newer release is
        # known. Link only; nothing downloads by itself.
        self.update_label = QLabel()
        self.update_label.setWordWrap(True)
        self.update_label.setVisible(False)
        self.update_btn = QPushButton()
        self.update_btn.setVisible(False)
        self.update_btn.clicked.connect(self._open_release_page)
        self.update_install_btn = QPushButton()
        self.update_install_btn.setVisible(False)
        self.update_install_btn.clicked.connect(
            self._confirm_update_install)
        self.update_dismiss_btn = QPushButton()
        self.update_dismiss_btn.setVisible(False)
        self.update_dismiss_btn.clicked.connect(
            self._dismiss_update_banner)
        self._release_url = ""
        self._update_asset = None
        self._update_version = ""
        self._update_cancel = threading.Event()
        update_row = QHBoxLayout()
        update_row.addWidget(self.update_label, 1)
        update_row.addWidget(self.update_install_btn)
        update_row.addWidget(self.update_dismiss_btn)
        update_row.addWidget(self.update_btn)
        layout.addLayout(update_row)

        self.tabs = QTabWidget()
        self.tabs.tabBar().hide()
        self.accounts_tab = self._build_accounts_tab()
        self.files_tab = self._build_files_tab()
        self.sync_tab = self._build_sync_tab()
        self.activity_tab = self._build_activity_tab()
        self.tabs.addTab(self.accounts_tab, "")
        self.tabs.addTab(self.files_tab, "")
        self.tabs.addTab(self.sync_tab, "")
        self.tabs.addTab(self.activity_tab, "")
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.tabs.currentChanged.connect(
            lambda index: self.nav_list.setCurrentRow(index)
            if self.nav_list.currentRow() != index else None)
        layout.addWidget(self.tabs, 1)

        self.storage_label = QLabel()
        self.storage_label.setWordWrap(True)
        self.info_label = QLabel()
        self.info_label.setWordWrap(True)
        self.warn_label = QLabel()
        self.warn_label.setWordWrap(True)
        for _label in (self.storage_label, self.info_label,
                       self.warn_label, self.update_label):
            _label.setSizePolicy(QSizePolicy.Policy.Ignored,
                                 QSizePolicy.Policy.Preferred)
            _label.setMinimumWidth(0)
        # Bottom status/warning texts live in a scroll area with a
        # font-scaled minimum height: at 1.2 text scale the warning
        # was clipped at the window bottom (item 30).
        bottom = QFrame()
        bottom.setObjectName("footer")
        bottom_layout = QVBoxLayout(bottom)
        bottom_layout.setContentsMargins(14, 10, 14, 10)
        bottom_layout.setSpacing(4)
        bottom_layout.addWidget(self.storage_label)
        bottom_layout.addWidget(self.info_label)
        bottom_layout.addWidget(self.warn_label)
        self._bottom_scroll = QScrollArea()
        self._bottom_scroll.setWidgetResizable(True)
        self._bottom_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        self._bottom_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._bottom_scroll.setWidget(bottom)
        line = max(18, self.fontMetrics().height())
        self._bottom_scroll.setMinimumHeight(3 * line)
        self._bottom_scroll.setMaximumHeight(6 * line)
        layout.addWidget(self._bottom_scroll)
        root.addWidget(content, 1)
        self.setCentralWidget(central)

        self.tray = None
        self.tray_menu = None
        self._setup_tray(icon)

        # Cheap periodic checks on slow timers, all heavy work in
        # workers: state (15s), environment/auto (60s), emblems (5min).
        # Nothing here reads cloud file contents, so no download can
        # be triggered by a timer.
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._refresh_states_light)
        self._timer.start(30_000)  # item 44: half the wake-ups
        self._env_timer = QTimer(self)
        self._env_timer.timeout.connect(self._env_tick)
        self._env_timer.start(60_000)
        self._emblem_timer = QTimer(self)
        self._emblem_timer.timeout.connect(self._refresh_all_emblems)
        self._emblem_timer.start(300_000)
        self._setup_sleep_watch()

        self.retranslate()
        self.refresh()
        self._refresh_about_async()
        self._refresh_thumbnail_pref_async()
        # Startup automatic behaviour, slightly deferred so the window
        # (or tray) exists first; failures are reported, never looped.
        self._startup_timer = QTimer(self)
        self._startup_timer.setSingleShot(True)
        self._startup_timer.timeout.connect(self._startup_auto)
        self._startup_timer.start(1500)

    def resizeEvent(self, event):  # noqa: N802 - Qt override
        super().resizeEvent(event)
        # Deferred: relayout during resize/layout can crash Qt.
        QTimer.singleShot(0, self._relayout_action_bars)

    def apply_font_size(self):
        """Font size (item 67): system or Settings percentage.

        App-wide font plus a stylesheet rebuilt from the same base
        size, then a relayout of every widget so nothing clips and
        no horizontal scrolling appears at larger sizes.
        """
        app = QApplication.instance()
        if app is None:
            return
        apply_system_font(
            app, getattr(self.settings, "font_scale_percent", 0))
        self._applied_font_key = (
            system_text_scale(), system_font(),
            getattr(self.settings, "font_scale_percent", 0))
        self.apply_theme()
        self._relayout_action_bars()
        for widget in app.allWidgets():
            try:
                widget.updateGeometry()
            except Exception:
                pass
        try:
            if self.layout() is not None:
                self.layout().activate()
            self.updateGeometry()
        except Exception:
            pass

    def apply_theme(self):
        """Theme switch (1.1.2): system/light/dark, no restart."""
        choice = getattr(self.settings, "theme", "auto")
        dark = (choice == "dark"
                or (choice == "auto" and is_dark_theme()))
        app0 = QApplication.instance()
        base_pt = (app0.font().pointSizeF() if app0 is not None
                   else 11.0)
        sheet = build_stylesheet(dark, base_pt if base_pt > 0
                                 else 11.0)
        app = QApplication.instance()
        if app is not None:
            # App-wide: dialogs, menus and scroll viewports follow
            # the chosen theme too (1.1.2: no dark-on-dark footer).
            app.setStyleSheet(sheet)
            palette = app.palette()
            from PyQt6.QtGui import QColor
            roles = {
                QPalette.ColorRole.Window: "#12151d" if dark else "#e9edf4",
                QPalette.ColorRole.Base: "#232a3a" if dark else "#ffffff",
                QPalette.ColorRole.AlternateBase: "#1a1f2a" if dark else "#dde5f0",
                QPalette.ColorRole.Text: "#eef1f6" if dark else "#16233a",
                QPalette.ColorRole.WindowText: "#eef1f6" if dark else "#16233a",
                QPalette.ColorRole.Button: "#232a3a" if dark else "#ffffff",
                QPalette.ColorRole.ButtonText: "#eef1f6" if dark else "#16233a",
            }
            for role, colour in roles.items():
                palette.setColor(role, QColor(colour))
            app.setPalette(palette)
        self.setStyleSheet(sheet)

    # -- tab construction ----------------------------------------------------
    def _button_column(self, buttons: list[QPushButton]) -> QWidget:
        """Button column wide enough for its longest label.

        Buttons expand to the column width and the column keeps a
        font-aware minimum, so labels are never clipped ("Add acc…"
        in 0.5.1) even with larger type or longer translations.
        """
        holder = QWidget()
        column = QVBoxLayout(holder)
        column.setContentsMargins(0, 0, 0, 0)
        widest = 0
        for btn in buttons:
            btn.setSizePolicy(QSizePolicy.Policy.Expanding,
                              QSizePolicy.Policy.Fixed)
            widest = max(widest, btn.sizeHint().width())
            column.addWidget(btn)
        column.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setWidget(holder)
        if not hasattr(self, "_button_columns"):
            self._button_columns = []
        self._button_columns.append((holder, scroll, buttons))
        self._size_button_column(holder, scroll, buttons)
        return scroll

    def _action_toolbar(self, buttons):
        """Premium action bar (1.1.2): grouped grid in a card,
        full width under the content, never a cramped side column.
        Buttons wrap by grid rows, labels never clip."""
        frame = QFrame()
        frame.setObjectName("toolbar")
        grid = QGridLayout(frame)
        grid.setContentsMargins(12, 10, 12, 10)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(8)
        for btn in buttons:
            btn.setSizePolicy(QSizePolicy.Policy.Expanding,
                              QSizePolicy.Policy.Fixed)
            btn.setMinimumWidth(0)
        if not hasattr(self, "_action_bars"):
            self._action_bars = []
        self._action_bars.append((frame, grid, list(buttons)))
        self._relayout_action_bar(frame, grid, buttons)
        return frame

    def _relayout_action_bar(self, frame, grid, buttons):
        """Columns follow the widest label and the available width,
        so a long label never clips in a narrow window or at a
        large font scale (it wraps to fewer columns instead)."""
        widest = max((btn.sizeHint().width() for btn in buttons),
                     default=0)
        available = frame.width() or self.width() or 900
        # Sidebar + margins take roughly 300 px of the window.
        content = max(320, available - 24)
        columns = 4
        while columns > 1 and widest and \
                content // columns < widest + 8:
            columns -= 1
        if getattr(frame, "_zssync_columns", None) == columns:
            return
        frame._zssync_columns = columns
        for btn in buttons:
            grid.removeWidget(btn)
        for index, btn in enumerate(buttons):
            grid.addWidget(btn, index // columns, index % columns)
        for column in range(4):
            grid.setColumnStretch(column, 1 if column < columns else 0)

    def _relayout_action_bars(self):
        alive = []
        for frame, grid, buttons in getattr(self, "_action_bars", []):
            try:
                if frame.window() is not self:
                    continue
                self._relayout_action_bar(frame, grid, buttons)
                alive.append((frame, grid, buttons))
            except RuntimeError:
                continue  # bar already destroyed with its page
        self._action_bars = alive

    @staticmethod
    def _size_button_column(holder, scroll, buttons):
        # Buttons are created empty and labelled later (language),
        # so width is (re)computed from the actual labels, plus
        # room for the vertical scrollbar (item 9 clipping).
        widest = max((btn.sizeHint().width() for btn in buttons),
                     default=0)
        holder.setMinimumWidth(max(320, widest + 16))
        holder.setMaximumWidth(max(420, widest + 32))
        scroll.setMinimumWidth(max(340, widest + 40))
        scroll.setMaximumWidth(max(440, widest + 56))

    def _build_accounts_tab(self) -> QWidget:
        tab = QWidget()
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(10)
        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(0)
        self.accounts_heading = QLabel()
        self.accounts_heading.setObjectName("heading")
        self.accounts_subheading = QLabel()
        self.accounts_subheading.setObjectName("muted")
        self.accounts_subheading.setWordWrap(True)
        titles.addWidget(self.accounts_heading)
        titles.addWidget(self.accounts_subheading)
        head.addLayout(titles, 1)
        self.accounts_search = QLineEdit()
        self.accounts_search.setClearButtonEnabled(True)
        self.accounts_search.setMinimumWidth(200)
        self.accounts_search.textChanged.connect(
            self._filter_account_cards)
        head.addWidget(self.accounts_search)
        outer.addLayout(head)
        layout = QHBoxLayout()
        layout.setSpacing(12)
        self.accounts_list = QListWidget()
        self.accounts_list.setObjectName("cards")
        self.accounts_list.setWordWrap(True)
        self.accounts_list.setMinimumWidth(320)
        self.accounts_list.setSpacing(10)
        self.accounts_list.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.accounts_list.setResizeMode(
            QListWidget.ResizeMode.Adjust)
        self.accounts_list.currentItemChanged.connect(
            lambda *_: self._update_account_buttons())
        self.accounts_list.itemClicked.connect(
            self._account_card_clicked)
        layout.addWidget(self.accounts_list, 1)
        self.add_account_btn = QPushButton()
        self.add_account_btn.setObjectName("primary")
        self.add_crypt_btn = QPushButton()
        self.mount_btn = QPushButton()
        self.unmount_btn = QPushButton()
        self.open_btn = QPushButton()
        self.share_btn = QPushButton()
        self.unshare_btn = QPushButton()
        self.trash_btn = QPushButton()
        self.remove_account_btn = QPushButton()
        self.orphan_btn = QPushButton()
        self.refresh_accounts_btn = QPushButton()
        self.add_account_btn.clicked.connect(self._open_wizard)
        self.add_crypt_btn.clicked.connect(self._add_crypt)
        self.mount_btn.clicked.connect(self._mount_selected)
        self.unmount_btn.clicked.connect(self._unmount_selected)
        self.open_btn.clicked.connect(self._open_selected_folder)
        self.share_btn.clicked.connect(self._share_selected)
        self.unshare_btn.clicked.connect(self._unshare_selected)
        self.trash_btn.clicked.connect(self._trash_selected)
        self.remove_account_btn.clicked.connect(self._remove_selected_account)
        self.orphan_btn.clicked.connect(self._orphans_dialog)
        self.refresh_accounts_btn.clicked.connect(self._refresh_all_with_about)
        outer.addLayout(layout, 1)
        outer.addWidget(self._action_toolbar([
            self.add_account_btn, self.add_crypt_btn, self.mount_btn,
            self.unmount_btn, self.open_btn, self.share_btn,
            self.unshare_btn, self.trash_btn, self.remove_account_btn,
            self.orphan_btn, self.refresh_accounts_btn]))
        return tab

    def _filter_account_cards(self, text: str):
        needle = (text or "").casefold()
        for i in range(self.accounts_list.count()):
            item = self.accounts_list.item(i)
            if item.data(Qt.ItemDataRole.UserRole + 2):
                item.setHidden(False)  # add-service card always shows
                continue
            haystack = (item.data(Qt.ItemDataRole.UserRole + 3)
                        or item.text())
            item.setHidden(bool(needle)
                           and needle not in str(haystack).casefold())

    def _account_card_clicked(self, item):
        if item is not None and item.data(Qt.ItemDataRole.UserRole + 2):
            self._open_wizard()

    def _account_last_sync(self, acc):
        last = None
        for folder in getattr(self, "_folders", []):
            if folder.account_id == acc.id and \
                    getattr(folder, "last_sync", None):
                last = max(last or 0, folder.last_sync)
        return last

    def _account_card(self, acc) -> QWidget:
        """1.1.2 account card: real data only.

        Provider icon, name, mounted pill, storage bar with percent
        (only when the provider reported a total), last sync from
        sync folders, Mount/Open buttons. E-mail shows only when
        the provider actually gave one (drive_email)."""
        card = QFrame()
        card.setObjectName("card")
        box = QVBoxLayout(card)
        box.setContentsMargins(16, 14, 16, 14)
        box.setSpacing(8)
        head = QHBoxLayout()
        icon_label = QLabel()
        pixmap = provider_qicon(acc.provider).pixmap(44, 44)
        if not pixmap.isNull():
            icon_label.setPixmap(pixmap)
        head.addWidget(icon_label)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        name = QLabel(acc.label)
        name.setObjectName("cardName")
        name.setWordWrap(True)
        name.setSizePolicy(QSizePolicy.Policy.Ignored,
                           QSizePolicy.Policy.Preferred)
        name.setMinimumWidth(0)
        titles.addWidget(name)
        sub = provider_label(self.lang, acc.provider)
        if getattr(acc, "provider", "") == "nas":
            protocol = str(getattr(acc, "nas_protocol", "") or "").upper()
            address = str(getattr(acc, "nas_address", "") or "")
            folder = str(getattr(acc, "nas_path", "") or "")
            detail = " • ".join(x for x in (protocol, address,
                                            folder) if x)
            if detail:
                sub = f"{sub} • {detail}"
        if getattr(acc, "drive_email", ""):
            sub = f"{sub} • {acc.drive_email}"
        sub_label = QLabel(sub)
        sub_label.setObjectName("muted")
        sub_label.setWordWrap(True)
        sub_label.setSizePolicy(QSizePolicy.Policy.Ignored,
                                QSizePolicy.Policy.Preferred)
        sub_label.setMinimumWidth(0)
        titles.addWidget(sub_label)
        head.addLayout(titles, 1)
        mounted = self._account_state(acc) == core.State.MOUNTED
        pill = QLabel(t(self.lang, "card_mounted" if mounted
                        else "card_not_mounted"))
        pill.setObjectName("pillOk" if mounted else "pillOff")
        head.addWidget(pill)
        box.addLayout(head)
        about = self._about_cache.get(acc.id) or {}
        used, total = about.get("used"), about.get("total")
        if total:
            percent = max(0, min(100, round(
                100 * int(used or 0) / int(total))))
            row = QHBoxLayout()
            row.addWidget(QLabel(
                f"{core.human_size(int(used or 0))} / "
                f"{core.human_size(int(total))}"))
            row.addStretch(1)
            pct = QLabel(t(self.lang, "storage_percent_used",
                           percent=percent))
            pct.setObjectName("muted")
            row.addWidget(pct)
            box.addLayout(row)
            bar = QProgressBar()
            bar.setRange(0, 100)
            bar.setValue(percent)
            bar.setTextVisible(False)
            box.addWidget(bar)
        elif acc.id in self._about_cache:
            unknown = QLabel(t(self.lang, "storage_unknown"))
            unknown.setObjectName("muted")
            box.addWidget(unknown)
        foot = QHBoxLayout()
        last = self._account_last_sync(acc)
        sync_text = (t(self.lang, "card_last_sync",
                       when=format_ts(last)) if last
                     else t(self.lang, "card_never_synced"))
        sync_label = QLabel(sync_text)
        sync_label.setObjectName("muted")
        sync_label.setWordWrap(True)
        sync_label.setSizePolicy(QSizePolicy.Policy.Ignored,
                                 QSizePolicy.Policy.Preferred)
        sync_label.setMinimumWidth(0)
        foot.addWidget(sync_label, 1)
        mount_btn = QPushButton(t(self.lang, "btn_mount"))
        mount_btn.setEnabled(not mounted)
        mount_btn.clicked.connect(
            lambda _=False, a=acc: self._mount_account(a))
        open_btn = QPushButton(t(self.lang, "btn_open_folder"))
        open_btn.setEnabled(mounted)
        open_btn.clicked.connect(
            lambda _=False, a=acc: self._open_account_folder(a))
        for _btn in (mount_btn, open_btn):
            _btn.setMinimumWidth(0)
            _btn.setSizePolicy(QSizePolicy.Policy.Preferred,
                               QSizePolicy.Policy.Fixed)
        foot.addWidget(mount_btn)
        foot.addWidget(open_btn)
        box.addLayout(foot)
        error = self._account_errors.get(acc.id)
        if error:
            err = QLabel(t(self.lang, "state_error", detail=error))
            err.setWordWrap(True)
            box.addWidget(err)
        return card

    def _add_service_card(self) -> QWidget:
        card = QFrame()
        card.setObjectName("addCard")
        box = QVBoxLayout(card)
        box.setContentsMargins(16, 18, 16, 18)
        plus = QLabel("+")
        plus.setAlignment(Qt.AlignmentFlag.AlignCenter)
        plus.setObjectName("heading")
        box.addWidget(plus)
        title = QLabel(t(self.lang, "add_service"))
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        title.setObjectName("cardName")
        title.setWordWrap(True)
        title.setSizePolicy(QSizePolicy.Policy.Ignored,
                            QSizePolicy.Policy.Preferred)
        title.setMinimumWidth(0)
        box.addWidget(title)
        hint = QLabel(t(self.lang, "add_service_hint"))
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setObjectName("muted")
        hint.setWordWrap(True)
        box.addWidget(hint)
        return card

    def _select_account(self, acc):
        for i in range(self.accounts_list.count()):
            item = self.accounts_list.item(i)
            if item.data(Qt.ItemDataRole.UserRole) == acc.id:
                self.accounts_list.setCurrentItem(item)
                return

    def _mount_account(self, acc):
        self._select_account(acc)
        self._mount_selected()

    def _open_account_folder(self, acc):
        self._select_account(acc)
        self._open_selected_folder()

    def _build_files_tab(self) -> QWidget:
        """File browser for the mounted folder (items 16, 35, 37).

        Columns with icons and cloud/on-device state, folder
        navigation and search. Listing reads metadata only
        (names/sizes/dates + local cache existence) in a worker --
        opening this tab, navigating or searching downloads nothing.
        A file downloads only when the user opens it.
        """
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.files_intro = QLabel()
        self.files_intro.setWordWrap(True)
        layout.addWidget(self.files_intro)
        row = QHBoxLayout()
        self.files_account_label = QLabel()
        self.files_account_combo = QComboBox()
        self.files_account_combo.currentIndexChanged.connect(
            lambda *_: self._files_account_changed())
        row.addWidget(self.files_account_label)
        row.addWidget(self.files_account_combo, 1)
        layout.addLayout(row)
        nav = QHBoxLayout()
        self.files_up_btn = QPushButton()
        self.files_up_btn.clicked.connect(self._files_up)
        self.files_home_btn = QPushButton()
        self.files_home_btn.clicked.connect(self._files_home)
        # Item 79: clickable breadcrumb instead of a plain path.
        self.files_breadcrumb = QWidget()
        self.files_breadcrumb_layout = QHBoxLayout(
            self.files_breadcrumb)
        self.files_breadcrumb_layout.setContentsMargins(0, 0, 0, 0)
        self.files_breadcrumb_layout.setSpacing(2)
        self.files_path_label = QLabel()
        self.files_path_label.setVisible(False)
        self.files_search = QLineEdit()
        self.files_search.setClearButtonEnabled(True)
        self._files_search_timer = QTimer(self)
        self._files_search_timer.setSingleShot(True)
        self._files_search_timer.setInterval(400)
        self._files_search_timer.timeout.connect(
            self._files_search_changed)
        self.files_search.textChanged.connect(
            lambda _text: self._files_search_timer.start())
        self.files_filter_combo = QComboBox()
        for mode, key in (("all", "files_filter_all"),
                          ("pinned", "files_filter_pinned"),
                          ("cloud", "files_filter_cloud"),
                          ("folders", "files_filter_folders"),
                          ("files", "files_filter_files")):
            self.files_filter_combo.addItem(t(self.lang, key), mode)
        self.files_filter_combo.currentIndexChanged.connect(
            lambda *_: self._files_filter(self.files_search.text()))
        nav.addWidget(self.files_up_btn)
        nav.addWidget(self.files_home_btn)
        nav.addWidget(self.files_breadcrumb, 1)
        nav.addWidget(self.files_filter_combo)
        nav.addWidget(self.files_search, 1)
        layout.addLayout(nav)
        body = QHBoxLayout()
        self.files_tree = FilesTreeWidget()
        self.files_tree.setColumnCount(4)
        self.files_tree.setRootIsDecorated(False)
        self.files_tree.setAlternatingRowColors(True)
        self.files_tree.setSortingEnabled(True)
        self.files_tree.setIconSize(QSize(32, 32))
        self.files_tree.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection)
        self.files_tree.setContextMenuPolicy(
            Qt.ContextMenuPolicy.CustomContextMenu)
        self.files_tree.customContextMenuRequested.connect(
            self._files_context_menu)
        self.files_tree.itemDoubleClicked.connect(self._files_activated)
        self.files_tree.itemSelectionChanged.connect(
            self._files_selection_changed)
        self.files_tree.drop_callback = self._files_drop_upload
        body.addWidget(self.files_tree, 1)
        # Preview pane: provider/local thumbnail only, never a
        # whole-file download for looking at the list.
        self.files_preview_widget = QWidget()
        preview_box = QVBoxLayout(self.files_preview_widget)
        self.files_preview_widget.setVisible(False)
        self.files_preview_label = QLabel()
        self.files_preview_label.setAlignment(
            Qt.AlignmentFlag.AlignCenter)
        self.files_preview_label.setMinimumSize(180, 180)
        self.files_preview_label.setWordWrap(True)
        self.files_preview_info = QLabel()
        self.files_preview_info.setWordWrap(True)
        preview_box.addWidget(self.files_preview_label)
        preview_box.addWidget(self.files_preview_info)
        preview_box.addStretch(1)
        body.addWidget(self.files_preview_widget)
        layout.addLayout(body, 1)
        self.files_drop_hint = QLabel()
        self.files_drop_hint.setObjectName("muted")
        self.files_drop_hint.setWordWrap(True)
        layout.addWidget(self.files_drop_hint)
        # Backwards-compatible alias (older code/tests).
        self.files_list = self.files_tree
        self.files_status_label = QLabel()
        self.files_status_label.setWordWrap(True)
        layout.addWidget(self.files_status_label)
        self.files_times_label = QLabel()
        self.files_times_label.setWordWrap(True)
        layout.addWidget(self.files_times_label)
        buttons = QHBoxLayout()
        self.files_sync_btn = QPushButton()
        self.files_sync_btn.clicked.connect(self._files_sync_now)
        self.files_refresh_btn = QPushButton()
        self.files_refresh_btn.clicked.connect(
            lambda: self._refresh_files_tab(feedback=True))
        self.files_open_btn = QPushButton()
        self.files_open_btn.clicked.connect(self._files_open_folder)
        buttons.addWidget(self.files_sync_btn)
        buttons.addWidget(self.files_refresh_btn)
        buttons.addWidget(self.files_open_btn)
        buttons.addStretch(1)
        layout.addLayout(buttons)
        self._files_worker_running = False
        self._files_rel = ""          # current folder inside account
        self._files_rows: list = []
        self._files_search_mode = False
        return tab

    def _files_account(self):
        account_id = self.files_account_combo.currentData()
        return self._account_by_id(account_id) if account_id else None

    def _files_account_changed(self):
        self._files_rel = ""
        self._refresh_files_tab()

    def _files_up(self):
        if self._files_rel:
            self._files_rel = self._files_rel.rpartition("/")[0]
            self._refresh_files_tab(feedback=True)

    def _files_home(self):
        self._files_rel = ""
        self._refresh_files_tab(feedback=True)

    def _files_filter(self, text: str):
        # In account-search mode the rows already match the text;
        # only the state filter applies on top.
        needle = "" if self._files_search_mode else (text or "").casefold()
        mode = "all"
        if hasattr(self, "files_filter_combo"):
            mode = self.files_filter_combo.currentData() or "all"
        rows_by_rel = {row[1]: row for row in self._files_rows}
        for i in range(self.files_tree.topLevelItemCount()):
            item = self.files_tree.topLevelItem(i)
            rel = item.data(0, Qt.ItemDataRole.UserRole)
            row = rows_by_rel.get(rel)
            hide = bool(needle) and needle not in item.text(0).casefold()
            if row is not None and not files_row_matches(row, mode):
                hide = True
            item.setHidden(hide)

    def _files_search_changed(self):
        text = self.files_search.text().strip()
        if text:
            self._files_search_mode = True
            self._refresh_files_tab(feedback=True)
        elif self._files_search_mode:
            self._files_search_mode = False
            self._refresh_files_tab(feedback=True)
        else:
            self._files_filter(text)

    def _files_breadcrumb_rebuild(self):
        while self.files_breadcrumb_layout.count():
            child = self.files_breadcrumb_layout.takeAt(0)
            widget = child.widget()
            if widget is not None:
                widget.deleteLater()
        for label, rel in breadcrumb_parts(self._files_rel):
            btn = QPushButton(
                label or t(self.lang, "files_path_root"))
            btn.setFlat(True)
            btn.clicked.connect(
                lambda _checked=False, r=rel: self._files_goto(r))
            self.files_breadcrumb_layout.addWidget(btn)
            sep = QLabel("›")
            self.files_breadcrumb_layout.addWidget(sep)
        self.files_path_label.setText(
            self._files_rel or t(self.lang, "files_path_root"))

    def _files_goto(self, rel: str):
        self._files_rel = rel
        self._files_search_mode = False
        self.files_search.clear()
        self._refresh_files_tab(feedback=True)

    def _files_selected_rows(self) -> list:
        rows_by_rel = {row[1]: row for row in self._files_rows}
        rows = []
        for item in self.files_tree.selectedItems():
            rel = item.data(0, Qt.ItemDataRole.UserRole)
            if rel and rel in rows_by_rel:
                rows.append(rows_by_rel[rel])
        return rows

    def _files_selection_changed(self):
        rows = self._files_selected_rows()
        if len(rows) > 1:
            self.files_status_label.setText(t(
                self.lang, "files_selected_count", count=len(rows)))
        self._files_update_preview(rows[0] if rows else None)

    def _files_update_preview(self, row):
        if row is None:
            self.files_preview_widget.setVisible(False)
            self.files_preview_label.clear()
            self.files_preview_info.clear()
            return
        self.files_preview_widget.setVisible(True)
        name, rel, is_dir, size, mtime = row[:5]
        info = [rel]
        if not is_dir:
            info.append(core.human_size(size))
        info.append(format_ts(mtime))
        self.files_preview_info.setText("\n".join(info))
        pixmap = QPixmap()
        acc = self._files_account()
        data = None
        if acc is not None and not is_dir:
            try:
                data = custom_icon_bytes(self.paths, acc, rel) \
                    or local_preview_bytes(self.paths, acc, row)
            except Exception:
                data = None
        if data and pixmap.loadFromData(data):
            self.files_preview_label.setPixmap(pixmap.scaled(
                220, 220, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation))
        else:
            self.files_preview_label.setPixmap(QPixmap())
            self.files_preview_label.setText(
                t(self.lang, "files_preview_none"))

    def _files_activated(self, item, _column=0):
        rel = item.data(0, Qt.ItemDataRole.UserRole)
        if not rel:
            return
        acc = self._files_account()
        if acc is None:
            return
        if item.data(0, Qt.ItemDataRole.UserRole + 1):  # is_dir
            self._files_rel = rel
            self._refresh_files_tab(feedback=True)
        else:
            # Explicit user open: this is the one action that may
            # download the file (files on demand).
            target = account_mount_path(acc) / rel
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target)))

    def _refresh_files_combo(self):
        current = self.files_account_combo.currentData()
        self.files_account_combo.blockSignals(True)
        self.files_account_combo.clear()
        for acc in self._accounts:
            self.files_account_combo.addItem(
                f"{acc.label} ({provider_label(self.lang, acc.provider)})",
                acc.id)
        index = self.files_account_combo.findData(current)
        self.files_account_combo.setCurrentIndex(max(index, 0))
        self.files_account_combo.blockSignals(False)

    def _files_times_text(self, acc) -> str:
        last = None
        for folder in self._folders:
            if acc is not None and folder.account_id == acc.id \
                    and getattr(folder, "last_sync", None):
                last = max(last or 0, folder.last_sync)
        entries = read_activity_entries(self.paths, limit=50)
        for entry in entries:
            if entry.get("ts"):
                last = max(last or 0, float(entry["ts"]))
                break
        last_text = (format_ts(last) if last
                     else t(self.lang, "files_never"))
        lines = [t(self.lang, "files_last_sync", when=last_text)]
        interval = int(getattr(self.settings,
                               "auto_sync_interval_minutes", 15))
        if getattr(self.settings, "auto_sync", True) and last \
                and any(f.account_id == (acc.id if acc else None)
                        for f in self._folders):
            lines.append(t(self.lang, "files_next_sync",
                           when=format_ts(last + interval * 60)))
        else:
            lines.append(t(self.lang, "files_next_unknown"))
        poll_min = int(self.settings.poll_interval_minutes)
        if acc is not None and acc.provider in core.POLL_CAPABLE_PROVIDERS \
                and poll_min <= 5:
            lines.append(t(self.lang, "files_cloud_check_fast",
                           seconds=30))
        else:
            lines.append(t(self.lang, "files_cloud_check",
                           minutes=poll_min))
        return "\n".join(lines)

    def _files_set_headers(self):
        self.files_tree.setHeaderLabels([
            t(self.lang, "files_col_name"),
            t(self.lang, "files_col_state"),
            t(self.lang, "files_col_size"),
            t(self.lang, "files_col_modified")])

    def _files_show_message(self, text: str):
        self.files_tree.clear()
        item = QTreeWidgetItem([text, "", "", ""])
        item.setFlags(Qt.ItemFlag.NoItemFlags)
        self.files_tree.addTopLevelItem(item)

    def _refresh_files_tab(self, feedback: bool = False):
        if not hasattr(self, "files_tree"):
            return
        self._load_accounts()
        self._load_folders()
        self._refresh_files_combo()
        self._files_set_headers()
        acc = self._files_account()
        self.files_times_label.setText(self._files_times_text(acc))
        self.files_sync_btn.setEnabled(acc is not None)
        self.files_open_btn.setEnabled(acc is not None)
        self.files_up_btn.setEnabled(bool(self._files_rel))
        self._files_breadcrumb_rebuild()
        self.files_tree.mount_root = (
            account_mount_path(acc) if acc is not None else None)
        if acc is None:
            self._files_show_message(t(self.lang, "accounts_empty"))
            return
        if self._state_cache.get(acc.id) != core.State.MOUNTED:
            self._files_show_message(t(self.lang, "files_not_mounted"))
            if feedback:
                self.files_status_label.setText(
                    t(self.lang, "files_not_mounted"))
            return
        if self._files_worker_running:
            if feedback:
                self.files_status_label.setText(
                    t(self.lang, "files_refreshing"))
            return
        self._files_worker_running = True
        if feedback:
            self.files_status_label.setText(
                t(self.lang, "files_refreshing"))
            self.files_refresh_btn.setEnabled(False)
        root = account_mount_path(acc)
        rel = self._files_rel
        paths = self.paths
        search_text = (self.files_search.text().strip()
                       if self._files_search_mode else "")

        def job():
            if search_text:
                pins = []
                if sync_mod is not None:
                    try:
                        pins = sync_mod.PinStore(paths).pins(acc.id)
                    except Exception:
                        pins = []

                def cached_check(entry_rel, size):
                    if sync_mod is None:
                        return False
                    return bool(sync_mod.is_cached(
                        paths, acc, entry_rel, expected_size=size))

                return search_account_rows(
                    root, search_text, pins=pins,
                    cached_check=cached_check)
            rows = []
            base = root / rel if rel else root
            try:
                entries = sorted(
                    base.iterdir(),
                    key=lambda e: (not e.is_dir(), e.name.casefold()))
            except OSError:
                return None
            pins = []
            if sync_mod is not None:
                try:
                    pins = sync_mod.PinStore(paths).pins(acc.id)
                except Exception:
                    pins = []
            for entry in entries[:1000]:
                if entry.is_symlink():
                    continue
                try:
                    stat = entry.stat()
                    is_dir = entry.is_dir()
                except OSError:
                    continue
                entry_rel = f"{rel}/{entry.name}" if rel else entry.name
                cached = False
                if not is_dir and sync_mod is not None:
                    try:
                        cached = bool(sync_mod.is_cached(
                            paths, acc, entry_rel,
                            expected_size=stat.st_size))
                    except Exception:
                        cached = False
                pinned = any(entry_rel == pin or
                             entry_rel.startswith(pin + "/")
                             for pin in pins)
                rows.append((entry.name, entry_rel, is_dir,
                             stat.st_size, stat.st_mtime, cached,
                             pinned))
            return rows

        def done(rows):
            self._files_worker_running = False
            self.files_refresh_btn.setEnabled(True)
            if rows is None:
                self._files_show_message(
                    t(self.lang, "files_refresh_failed"))
                self.files_status_label.setText(
                    t(self.lang, "files_refresh_failed"))
                return
            self._files_rows = rows
            self.files_tree.setSortingEnabled(False)
            self.files_tree.clear()
            if not rows:
                self._files_show_message(t(self.lang, "files_empty"))
            folder_icon = QIcon.fromTheme("folder")
            file_icon = QIcon.fromTheme("text-x-generic")
            for row in rows:
                name, entry_rel, is_dir, size, mtime, cached = row[:6]
                pinned = row[6] if len(row) > 6 else False
                if pinned:
                    state = t(self.lang, "files_state_pinned")
                elif is_dir:
                    state = t(self.lang, "files_state_folder")
                elif cached:
                    state = t(self.lang, "files_state_synced")
                else:
                    state = t(self.lang, "files_state_cloud")
                size_text = "" if is_dir else core.human_size(size)
                display = entry_rel if self._files_search_mode else name
                item = FilesTreeItem(
                    [display, state, size_text, format_ts(mtime)])
                item.setIcon(0, folder_icon if is_dir else file_icon)
                item.setToolTip(0, entry_rel)
                item.setData(0, Qt.ItemDataRole.UserRole, entry_rel)
                item.setData(0, Qt.ItemDataRole.UserRole + 1, is_dir)
                item.setData(0, Qt.ItemDataRole.UserRole + 2,
                             0 if is_dir else size)
                item.setData(0, Qt.ItemDataRole.UserRole + 3, mtime)
                item.setTextAlignment(
                    2, Qt.AlignmentFlag.AlignRight
                    | Qt.AlignmentFlag.AlignVCenter)
                self.files_tree.addTopLevelItem(item)
            self.files_tree.setSortingEnabled(True)
            header = self.files_tree.header()
            header.setSectionResizeMode(
                0, QHeaderView.ResizeMode.Stretch)
            for col, width in ((1, 220), (2, 110), (3, 170)):
                header.setSectionResizeMode(
                    col, QHeaderView.ResizeMode.Fixed)
                self.files_tree.setColumnWidth(col, width)
            self._files_filter(self.files_search.text())
            self.files_times_label.setText(self._files_times_text(acc))
            self._files_fetch_thumbnails(acc, rows)
            if feedback:
                self.files_status_label.setText(t(
                    self.lang, "files_refreshed",
                    when=format_ts(time.time()), count=len(rows)))

        def failed(_key, _fmt):
            self._files_worker_running = False
            self.files_refresh_btn.setEnabled(True)
            self.files_status_label.setText(
                t(self.lang, "files_refresh_failed"))

        worker = Worker(job, self)
        self._workers.append(worker)
        worker.done.connect(
            lambda r: (self._workers.remove(worker), done(r)))
        worker.failed.connect(
            lambda k, f: (self._workers.remove(worker), failed(k, f)))
        worker.start()


    def _files_fetch_thumbnails(self, acc, rows):
        """Preview thumbnails for the Files tab (items 42/65).

        Drive/OneDrive/Box: small provider preview. MEGA/NAS/
        crypt: only an already downloaded/pinned copy. The whole
        file is never downloaded for a preview. Already-applied
        previews are reused from disk, failed files wait out the
        backoff, and the same small bytes become the file's gvfs
        custom-icon inside the mount (toggleable, default on).
        """
        if acc is None:
            return
        manager = self.account_manager
        file_rows = [row for row in rows if not row[2]]
        if not file_rows:
            return
        items = {}
        for i in range(self.files_tree.topLevelItemCount()):
            item = self.files_tree.topLevelItem(i)
            rel = item.data(0, Qt.ItemDataRole.UserRole)
            if rel:
                items[rel] = item
        paths = self.paths
        custom_icon = bool(self._app_prefs.get("nemo_custom_icon",
                                               True))

        def job():
            thumbs = {}
            for row in file_rows:
                data = custom_icon_bytes(paths, acc, row[1]) \
                    or local_preview_bytes(paths, acc, row)
                if data:
                    thumbs[row[1]] = data
            missing = [row for row in missing_custom_icon_rows(
                paths, acc, file_rows) if row[1] not in thumbs]
            if (missing and manager is not None
                    and acc.provider in ("drive", "onedrive", "box")
                    and hasattr(manager, "provider_thumbnails")):
                fetched = manager.provider_thumbnails(
                    acc, [row[1] for row in missing])
                thumbs.update(fetched)
                if custom_icon:
                    try:
                        apply_custom_icons(paths, acc, missing,
                                           fetched)
                        record_thumbnail_attempts(
                            paths, acc, missing, fetched)
                    except Exception:
                        log.exception("custom-icon apply failed")
            elif missing and custom_icon:
                # No provider preview exists (MEGA/NAS/crypt):
                # remember, so we do not rescan every round.
                record_thumbnail_attempts(paths, acc, missing, {})
            return thumbs

        def done(thumbs):
            for rel, data in (thumbs or {}).items():
                item = items.get(rel)
                if item is None:
                    continue
                pixmap = QPixmap()
                if pixmap.loadFromData(data):
                    item.setIcon(0, QIcon(pixmap.scaled(
                        32, 32, Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation)))

        worker = Worker(job, self)
        self._workers.append(worker)
        worker.done.connect(
            lambda r: (self._workers.remove(worker), done(r)))
        worker.failed.connect(
            lambda k, f: self._workers.remove(worker))
        worker.start()

    # -- Files view actions (item 79) --------------------------------------
    def _files_context_menu(self, pos):
        acc = self._files_account()
        if acc is None:
            return
        item = self.files_tree.itemAt(pos)
        if item is not None and not item.isSelected():
            self.files_tree.clearSelection()
            item.setSelected(True)
        rows = self._files_selected_rows()
        if not rows:
            return
        single = len(rows) == 1
        menu = QMenu(self)
        actions = {}
        def add(key, text_key, enabled=True):
            action = menu.addAction(t(self.lang, text_key))
            action.setEnabled(enabled)
            actions[key] = action
            return action
        add("open", "files_open_item", single)
        add("preview", "files_preview", single)
        menu.addSeparator()
        add("pin", "btn_pin")
        add("free", "btn_free_space")
        menu.addSeparator()
        add("share", "btn_share_link", single)
        add("unshare", "btn_unshare", single)
        add("versions", "files_versions_trash", single)
        menu.addSeparator()
        add("rename", "files_rename", single)
        add("delete", "files_delete")
        chosen = menu.exec(self.files_tree.viewport().mapToGlobal(pos))
        if chosen is None:
            return
        for key, action in actions.items():
            if chosen is action:
                self._files_action(key, acc, rows)
                return

    def _files_action(self, key, acc, rows):
        if key == "open" and rows:
            rel, is_dir = rows[0][1], rows[0][2]
            if is_dir:
                self._files_goto(rel)
            else:
                QDesktopServices.openUrl(QUrl.fromLocalFile(
                    str(account_mount_path(acc) / rel)))
        elif key == "preview" and rows:
            self._files_update_preview(rows[0])
        elif key in ("pin", "free"):
            self._files_pin_free(key, acc, rows)
        elif key == "share" and rows:
            self._share_selected(relpath=rows[0][1], acc=acc)
        elif key == "unshare" and rows:
            self._unshare_selected(relpath=rows[0][1], acc=acc)
        elif key == "versions" and rows:
            if trash_mod is None or not trash_mod.supported(
                    acc.provider):
                self._show_web_trash(acc)
                return
            dialog = TrashVersionsDialog(self, acc)
            if not rows[0][2]:
                dialog.version_path.setText(rows[0][1])
                dialog.tabs.setCurrentIndex(1)
                dialog._load_versions()
            dialog.exec()
            self._refresh_files_tab()
        elif key == "rename" and rows:
            self._files_rename(acc, rows[0])
        elif key == "delete" and rows:
            self._files_delete(acc, rows)

    def _files_pin_free(self, key, acc, rows):
        if sync_mod is None or self.account_manager is None:
            self.show_error("err_generic", {})
            return
        mgr = self.account_manager
        rels = [row[1] for row in rows]

        def job():
            done, failed = 0, 0
            for rel in rels:
                try:
                    if key == "pin":
                        sync_mod.pin_path(mgr, acc, rel)
                    else:
                        sync_mod.free_space(mgr, acc, rel)
                    done += 1
                except Exception:
                    log.exception("files %s failed", key)
                    failed += 1
            return done, failed

        def done(result):
            done_count, failed = result
            if failed:
                self.files_status_label.setText(t(
                    self.lang, "files_action_failed", count=failed))
            else:
                self.files_status_label.setText(t(
                    self.lang, "files_action_done", count=done_count))
            self._refresh_files_tab()
            self._refresh_emblems_async(acc)

        self._run_worker(job, on_done=done,
                         busy_key=f"account-{acc.id}")

    def _files_rename(self, acc, row):
        rel = row[1]
        if row[6] if len(row) > 6 else False:
            QMessageBox.warning(
                self, t(self.lang, "files_rename_title"),
                t(self.lang, "files_rename_pinned"))
            return
        new_name, ok = QInputDialog.getText(
            self, t(self.lang, "files_rename_title"),
            t(self.lang, "files_rename_label"), text=row[0])
        if not ok:
            return
        new_name = new_name.strip()
        if not validate_new_name(new_name):
            QMessageBox.warning(
                self, t(self.lang, "files_rename_title"),
                t(self.lang, "files_invalid_name"))
            return
        if new_name == row[0]:
            return
        root = account_mount_path(acc)
        source = root / rel
        target = source.parent / new_name
        if target.exists() or target.is_symlink():
            QMessageBox.warning(
                self, t(self.lang, "files_rename_title"),
                t(self.lang, "files_name_exists", name=new_name))
            return

        def job():
            source.rename(target)
            return True

        def done(_result):
            self._refresh_files_tab(feedback=True)

        self._run_worker(job, on_done=done,
                         busy_key=f"account-{acc.id}")

    def _files_delete(self, acc, rows):
        answer = ask_yes_no(
            self, t(self.lang, "files_delete"),
            t(self.lang, "files_delete_confirm", count=len(rows)),
            default_no=True)
        if not answer:
            return
        root = account_mount_path(acc)
        targets = [(root / row[1], row[2]) for row in rows]

        def job():
            done, failed = 0, 0
            for target, is_dir in targets:
                try:
                    if is_dir:
                        shutil.rmtree(target)
                    else:
                        target.unlink()
                    done += 1
                except OSError:
                    log.exception("files delete failed")
                    failed += 1
            return done, failed

        def done(result):
            done_count, failed = result
            if failed:
                self.files_status_label.setText(t(
                    self.lang, "files_action_failed", count=failed))
            else:
                self.files_status_label.setText(t(
                    self.lang, "files_action_done", count=done_count))
            self._refresh_files_tab()

        self._run_worker(job, on_done=done,
                         busy_key=f"account-{acc.id}")

    def _files_drop_upload(self, paths):
        """Explicit drag-in upload into the current folder."""
        acc = self._files_account()
        if acc is None or not paths:
            return
        folder = self._files_rel or t(self.lang, "files_path_root")
        answer = ask_yes_no(
            self, "ZsSync",
            t(self.lang, "files_upload_confirm",
              count=len(paths), folder=folder))
        if not answer:
            return
        root = account_mount_path(acc)
        dest_dir = root / self._files_rel if self._files_rel else root
        sources = [Path(path) for path in paths]

        def job():
            done, failed = 0, 0
            for source in sources:
                target = dest_dir / source.name
                try:
                    if target.exists() or target.is_symlink():
                        failed += 1
                        continue
                    if source.is_dir():
                        shutil.copytree(source, target)
                    else:
                        shutil.copy2(source, target)
                    done += 1
                except OSError:
                    log.exception("files upload failed")
                    failed += 1
            return done, failed

        def done(result):
            done_count, failed = result
            if failed:
                self.files_status_label.setText(t(
                    self.lang, "files_action_failed", count=failed))
            else:
                self.files_status_label.setText(t(
                    self.lang, "files_upload_done", count=done_count))
            self._refresh_files_tab()

        self._run_worker(job, on_done=done,
                         busy_key=f"account-{acc.id}")

    def _files_open_folder(self):
        acc = self._files_account()
        if acc is None:
            return
        target = account_mount_path(acc)
        if self._files_rel:
            target = target / self._files_rel
        ok = QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(target)))
        self.files_status_label.setText(t(
            self.lang,
            "files_opened" if ok else "files_open_failed",
            path=str(target)))

    def _files_sync_now(self):
        """Immediate sync / cloud check with visible feedback (37).

        Sync folders run a real sync; without one, the mounted
        folder is live, so the button re-checks emblems/metadata
        and refreshes the listing -- and says so, instead of the
        old silent no-op reported live.
        """
        acc = self._files_account()
        if acc is None:
            return
        self.files_status_label.setText(
            t(self.lang, "files_syncing"))
        folders = [f for f in self._folders if f.account_id == acc.id]
        if not folders:
            self._refresh_emblems_async(acc)
            self._refresh_files_tab(feedback=False)
            self.files_status_label.setText(t(
                self.lang, "files_sync_no_folder",
                when=format_ts(time.time())))
            return
        for folder in folders:
            if self._folder_needs_preview(folder):
                self._preview_selected(approve_flow=True,
                                       folder=folder, acc=acc)
            else:
                self._run_sync(folder, acc, approved=False)
        self.files_status_label.setText(t(
            self.lang, "files_sync_done",
            when=format_ts(time.time())))

    def _build_sync_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.sync_list = QListWidget()
        self.sync_list.setWordWrap(True)
        self.sync_list.setMinimumWidth(380)
        self.sync_list.currentItemChanged.connect(
            lambda *_: self._update_sync_buttons())
        layout.addWidget(self.sync_list, 1)
        self.add_sync_btn = QPushButton()
        self.preview_btn = QPushButton()
        self.sync_now_btn = QPushButton()
        self.backups_btn = QPushButton()
        self.remove_sync_btn = QPushButton()
        self.refresh_sync_btn = QPushButton()
        self.add_sync_btn.clicked.connect(self._add_sync_folder)
        self.preview_btn.clicked.connect(lambda: self._preview_selected(approve_flow=False))
        self.sync_now_btn.clicked.connect(self._sync_selected)
        self.backups_btn.clicked.connect(self._backups_selected)
        self.remove_sync_btn.clicked.connect(self._remove_selected_sync_folder)
        self.refresh_sync_btn.clicked.connect(self.refresh)
        layout.addWidget(self._action_toolbar([
            self.add_sync_btn, self.preview_btn, self.sync_now_btn,
            self.backups_btn, self.remove_sync_btn,
            self.refresh_sync_btn]))
        return tab

    def _build_activity_tab(self) -> QWidget:
        tab = QWidget()
        layout = QVBoxLayout(tab)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        self.activity_tabs = QTabWidget()
        activity_page = QWidget()
        activity_layout = QVBoxLayout(activity_page)
        self.activity_list = QListWidget()
        self.activity_list.setWordWrap(True)
        activity_layout.addWidget(self.activity_list, 1)
        row = QHBoxLayout()
        self.refresh_activity_btn = QPushButton()
        self.refresh_activity_btn.clicked.connect(self.refresh)
        self.lock_cleanup_btn = QPushButton()
        self.lock_cleanup_btn.clicked.connect(self._lock_cleanup)
        self.cache_details_btn = QPushButton()
        self.cache_details_btn.clicked.connect(self._cache_details)
        self.cache_clear_btn = QPushButton()
        self.cache_clear_btn.clicked.connect(self._cache_clear)
        row.addWidget(self.refresh_activity_btn)
        row.addWidget(self.lock_cleanup_btn)
        row.addWidget(self.cache_details_btn)
        row.addWidget(self.cache_clear_btn)
        activity_layout.addLayout(row)
        self.activity_tabs.addTab(activity_page, "")

        conflicts_page = QWidget()
        conflicts_layout = QVBoxLayout(conflicts_page)
        self.conflicts_intro = QLabel()
        self.conflicts_intro.setWordWrap(True)
        conflicts_layout.addWidget(self.conflicts_intro)
        self.conflicts_list = QListWidget()
        self.conflicts_list.setWordWrap(True)
        self.conflicts_list.currentItemChanged.connect(
            lambda *_: self._update_conflict_buttons())
        conflicts_layout.addWidget(self.conflicts_list, 1)
        row = QHBoxLayout()
        self.keep_original_btn = QPushButton()
        self.keep_conflict_btn = QPushButton()
        self.refresh_conflicts_btn = QPushButton()
        self.keep_original_btn.clicked.connect(lambda: self._resolve_selected("original"))
        self.keep_conflict_btn.clicked.connect(lambda: self._resolve_selected("conflict"))
        self.refresh_conflicts_btn.clicked.connect(self.refresh)
        row.addWidget(self.keep_original_btn)
        row.addWidget(self.keep_conflict_btn)
        row.addWidget(self.refresh_conflicts_btn)
        conflicts_layout.addLayout(row)
        self.activity_tabs.addTab(conflicts_page, "")

        layout.addWidget(self.activity_tabs, 1)
        return tab

    # -- language --------------------------------------------------------------
    def apply_language(self):
        self.lang = core.resolve_language(self.settings.language)
        self.retranslate()
        for holder, scroll, buttons in getattr(
                self, "_button_columns", []):
            self._size_button_column(holder, scroll, buttons)
        self.refresh()

    def retranslate(self):
        lang = self.lang
        self.setWindowTitle(t(lang, "window_title2"))
        self.tabs.setTabText(0, t(lang, "tab_accounts"))
        self.tabs.setTabText(1, t(lang, "tab_files"))
        self.tabs.setTabText(2, t(lang, "tab_sync_folders"))
        self.tabs.setTabText(3, t(lang, "tab_activity"))
        for row, key in enumerate(("tab_accounts", "tab_files",
                                   "tab_sync_folders", "tab_activity")):
            self.nav_list.item(row).setText(t(lang, key))
        self.subtitle_label.setText(t(lang, "app_subtitle"))
        self.accounts_heading.setText(t(lang, "accounts_heading"))
        self.accounts_subheading.setText(
            t(lang, "accounts_subheading"))
        self.accounts_search.setPlaceholderText(
            t(lang, "accounts_search"))
        self.files_intro.setText(t(lang, "files_intro"))
        self.files_account_label.setText(t(lang, "files_account"))
        self.files_sync_btn.setText(t(lang, "btn_sync_now"))
        self.files_refresh_btn.setText(t(lang, "btn_refresh"))
        self.files_open_btn.setText(t(lang, "btn_open_in_files"))
        self.files_up_btn.setText(t(lang, "files_up"))
        self.files_home_btn.setText(t(lang, "files_home"))
        self.files_search.setPlaceholderText(
            t(lang, "files_search_account"))
        self.files_drop_hint.setText(t(lang, "files_drop_hint"))
        for index, key in enumerate((
                "files_filter_all", "files_filter_pinned",
                "files_filter_cloud", "files_filter_folders",
                "files_filter_files")):
            self.files_filter_combo.setItemText(index, t(lang, key))
        self._files_set_headers()
        self.activity_tabs.setTabText(0, t(lang, "tab_activity"))
        self.activity_tabs.setTabText(1, t(lang, "tab_conflicts"))
        self.wizard_btn.setText(t(lang, "btn_wizard"))
        self.settings_btn.setText(t(lang, "btn_settings"))
        self.help_btn.setText(t(lang, "btn_help"))
        self.about_btn.setText(t(lang, "btn_about"))
        self.add_account_btn.setText(t(lang, "btn_add_account"))
        self.add_crypt_btn.setText(t(lang, "btn_add_crypt"))
        self.mount_btn.setText(t(lang, "btn_mount"))
        self.unmount_btn.setText(t(lang, "btn_unmount"))
        self.open_btn.setText(t(lang, "btn_open_folder"))
        self.share_btn.setText(t(lang, "btn_share_link"))
        self.unshare_btn.setText(t(lang, "btn_unshare"))
        self.orphan_btn.setText(t(lang, "btn_orphan_remotes"))
        self.trash_btn.setText(t(lang, "btn_trash_versions"))
        self.remove_account_btn.setText(t(lang, "btn_remove_account"))
        self.refresh_accounts_btn.setText(t(lang, "btn_refresh"))
        self.add_sync_btn.setText(t(lang, "btn_add_sync_folder"))
        self.preview_btn.setText(t(lang, "btn_preview"))
        self.sync_now_btn.setText(t(lang, "btn_sync_now"))
        self.backups_btn.setText(t(lang, "btn_backups"))
        self.remove_sync_btn.setText(t(lang, "btn_remove_sync_folder"))
        self.refresh_sync_btn.setText(t(lang, "btn_refresh"))
        self.refresh_activity_btn.setText(t(lang, "btn_refresh"))
        self.lock_cleanup_btn.setText(t(lang, "btn_lock_cleanup"))
        self.cache_details_btn.setText(t(lang, "btn_cache_details"))
        self.cache_clear_btn.setText(t(lang, "btn_cache_clear"))
        self.refresh_conflicts_btn.setText(t(lang, "btn_refresh"))
        self.keep_original_btn.setText(t(lang, "btn_resolve_keep_original"))
        self.keep_conflict_btn.setText(t(lang, "btn_resolve_keep_conflict"))
        self.conflicts_intro.setText(t(lang, "conflicts_intro"))
        self.info_label.setText(
            t(lang, "info_no_download") + " " + t(lang, "info_pinned_offline"))
        if self.tray is not None:
            self.tray_show_action.setText(t(lang, "btn_show"))
            self.tray_settings_action.setText(t(lang, "btn_settings"))
            self.tray_quit_action.setText(t(lang, "btn_quit"))

    # -- tray / notifications ----------------------------------------------------
    def _setup_tray(self, icon):
        if not QSystemTrayIcon.isSystemTrayAvailable():
            self.tray = None  # headless / no tray: window-only mode, no crash
            return
        self.tray = QSystemTrayIcon(app_qicon(), self)
        # Item 69: QSystemTrayIcon.setContextMenu() does not take
        # ownership of the menu. A parentless local QMenu was freed
        # when this method returned, leaving the tray with a
        # dangling context-menu pointer (exit crash, SIGABRT in
        # QWidget::~QWidget/deleteChildren, live 2026-12-25).
        # Parent it to the window and keep a reference.
        menu = QMenu(self)
        self.tray_menu = menu
        self.tray_show_action = QAction(t(self.lang, "btn_show"), self)
        self.tray_settings_action = QAction(t(self.lang, "btn_settings"), self)
        self.tray_quit_action = QAction(t(self.lang, "btn_quit"), self)
        self.tray_show_action.triggered.connect(self.show_and_raise)
        self.tray_settings_action.triggered.connect(self._open_settings)
        self.tray_quit_action.triggered.connect(self.quit_app)
        menu.addAction(self.tray_show_action)
        menu.addAction(self.tray_settings_action)
        menu.addAction(self.tray_quit_action)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(
            lambda reason: self.show_and_raise()
            if reason == QSystemTrayIcon.ActivationReason.Trigger else None)
        self.tray.show()

    def show_and_raise(self):
        self.show()
        self.raise_()
        self.activateWindow()


    # -- update notification (item 48) -----------------------------------
    def _open_release_page(self):
        if self._release_url.startswith(
                "https://github.com/zstari/ZsSync"):
            QDesktopServices.openUrl(QUrl(self._release_url))

    def check_for_updates(self, manual: bool = False):
        """Daily at most automatically; manual always allowed.

        No telemetry: one GET to the GitHub Releases API asking for
        the latest version number. Failure is silent unless manual.
        """
        if update_mod is None:
            if manual:
                QMessageBox.warning(
                    self, t(self.lang, "err_title"),
                    t(self.lang, "update_check_failed"))
            return
        if "update-check" in self._busy:
            return
        settings = self.settings
        if manual:
            self.summary_label.setText(
                t(self.lang, "update_checking"))

        def job():
            return update_mod.check_for_update(
                core.__version__,
                enabled=bool(getattr(settings, "update_check", True)),
                last_check_ts=float(getattr(
                    settings, "last_update_check_ts", 0.0) or 0.0),
                force=manual)

        def done(result):
            result = result or {}
            status = str(result.get("status") or "error")
            checked_at = result.get("checked_at")
            if status != "throttled" and checked_at:
                try:
                    self.settings = core.update_settings(
                        self.paths, self.settings,
                        last_update_check_ts=float(checked_at))
                    if self.account_manager is not None:
                        self.account_manager.settings = self.settings
                except Exception:
                    log.exception("update check time save failed")
            if status == "update_available":
                version = str(result.get("latest_version") or "")
                self._release_url = str(
                    result.get("release_url") or "")
                self._update_asset = result.get("asset")
                self._update_version = version
                text = t(self.lang, "update_available",
                         version=version, current=core.__version__)
                self.update_label.setText(text)
                self.update_label.setVisible(True)
                self.update_install_btn.setText(
                    t(self.lang, "update_install"))
                self.update_install_btn.setVisible(
                    self._update_asset is not None)
                self.update_dismiss_btn.setText(
                    t(self.lang, "update_not_now"))
                self.update_dismiss_btn.setVisible(True)
                self.update_btn.setText(
                    t(self.lang, "update_open_release"))
                self.update_btn.setVisible(bool(self._release_url))
                if self._update_notified_version != version:
                    self._update_notified_version = version
                    self.notify("ZsSync", text)
                if manual:
                    self._offer_update_install(text)
            elif manual:
                self._refresh_summary()
                if status == "up_to_date":
                    QMessageBox.information(
                        modal_parent(self), "ZsSync",
                        t(self.lang, "update_up_to_date",
                          version=core.__version__))
                elif status in ("error", "disabled"):
                    QMessageBox.warning(
                        modal_parent(self),
                        t(self.lang, "err_title"),
                        t(self.lang, "update_check_failed"))
            if manual:
                self._refresh_summary()

        self._run_worker(job, on_done=done, quiet=True,
                         busy_key="update-check")

    def _dismiss_update_banner(self):
        self.update_label.setVisible(False)
        self.update_install_btn.setVisible(False)
        self.update_dismiss_btn.setVisible(False)
        self.update_btn.setVisible(False)

    def _offer_update_install(self, text):
        """Install / Not now choice (item 54), modal-safe (56)."""
        parent = modal_parent(self)
        if self._update_asset is None:
            QMessageBox.information(
                parent, "ZsSync",
                text + "\n" + t(self.lang, "update_no_package"))
            return
        box = QMessageBox(QMessageBox.Icon.Question, "ZsSync", text,
                          QMessageBox.StandardButton.NoButton, parent)
        install = box.addButton(
            t(self.lang, "update_install"),
            QMessageBox.ButtonRole.AcceptRole)
        not_now = box.addButton(
            t(self.lang, "update_not_now"),
            QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(not_now)
        box.exec()
        if box.clickedButton() is install:
            self._confirm_update_install()

    def _confirm_update_install(self):
        if update_mod is None or self._update_asset is None:
            QMessageBox.warning(
                modal_parent(self), t(self.lang, "err_title"),
                t(self.lang, "update_no_package"))
            return
        if "update-install" in self._busy:
            return
        if not ask_yes_no(
                modal_parent(self), "ZsSync",
                t(self.lang, "update_install_confirm",
                  version=self._update_version),
                default_no=True):
            return
        self._start_update_install()

    def _start_update_install(self):
        """Download+verify on a worker (cancellable), then stop
        mounts and hand over to the system installer helper."""
        asset = dict(self._update_asset or {})
        dest_dir = str(Path(self.paths.cache_dir) / "update") \
            if getattr(self.paths, "cache_dir", None) else str(
                Path.home() / ".cache" / "zssync" / "update")
        self._update_cancel = threading.Event()
        cancel = self._update_cancel
        self.summary_label.setText(
            t(self.lang, "update_downloading"))
        self.update_install_btn.setText(
            t(self.lang, "btn_cancel"))
        self.update_install_btn.setVisible(True)
        try:
            self.update_install_btn.clicked.disconnect()
        except Exception:
            pass
        self.update_install_btn.clicked.connect(cancel.set)

        def job():
            return update_mod.download_update(
                asset, dest_dir,
                cancelled=cancel.is_set)

        def done(result):
            self._reset_update_install_btn()
            result = result or {}
            if result.get("status") != "ok":
                log.warning("update download failed: %s",
                            result.get("error"))
                self._refresh_summary()
                if result.get("error") != "cancelled":
                    QMessageBox.warning(
                        modal_parent(self),
                        t(self.lang, "err_title"),
                        t(self.lang, "update_install_failed"))
                return
            self._install_downloaded_update(str(result["path"]))

        self._run_worker(job, on_done=done, quiet=True,
                         busy_key="update-install")

    def _reset_update_install_btn(self):
        try:
            self.update_install_btn.clicked.disconnect()
        except Exception:
            pass
        self.update_install_btn.setText(
            t(self.lang, "update_install"))
        self.update_install_btn.clicked.connect(
            self._confirm_update_install)

    def _install_downloaded_update(self, package_path):
        """Stop mounts, launch installer helper, quit (item 54).

        The helper waits for this process to exit (prerm refuses
        upgrade under a running instance), runs pkexec dpkg -i
        with the system password prompt, then relaunches ZsSync.
        """
        self.summary_label.setText(
            t(self.lang, "update_installing"))
        mounted = [acc for acc in self._accounts
                   if self._state_cache.get(acc.id)
                   == core.State.MOUNTED]
        mgr = self.account_manager

        def job():
            errors = []
            if mgr is not None:
                for acc in mounted:
                    try:
                        mgr.unmount_account(
                            acc.id, keep_remembered=True)
                    except Exception as exc:
                        errors.append(
                            str(getattr(exc, "key", exc)))
            return errors

        def done(errors):
            if errors:
                # Item 70: a busy mount is not a generic failure.
                # Say what to close and offer an immediate retry;
                # the current version keeps working either way.
                log.warning("update install: unmount failed: %s",
                            errors)
                self._refresh_summary()
                if ask_yes_no(
                        modal_parent(self), t(self.lang, "err_title"),
                        t(self.lang, "update_unmount_busy")):
                    self._install_downloaded_update(package_path)
                return
            log_path = None
            try:
                log_path = str(Path(self.paths.log_dir)
                               / "update-install.log")
            except Exception:
                log_path = None
            if not update_mod.launch_installer(
                    package_path, log_path=log_path):
                self._refresh_summary()
                QMessageBox.warning(
                    modal_parent(self), t(self.lang, "err_title"),
                    t(self.lang, "update_install_failed"))
                return
            self._quitting = True
            QApplication.quit()

        self._run_worker(job, on_done=done, quiet=True,
                         busy_key="update-unmount")

    # -- pinned auto-refresh (item 51) ------------------------------------
    def _maybe_refresh_pins(self):
        """Refresh pinned copies on the existing env rhythm.

        Throttled to the auto-sync interval, battery/network gated
        like other automatic work; local edits are never overwritten
        (backend reports conflicts into Activity).
        """
        if pinned_refresh_mod is None or self.account_manager is None:
            return
        if not getattr(self.settings, "pin_auto_refresh", True):
            return
        if self._battery_paused or not network_online():
            return
        if "pin-refresh" in self._busy:
            return
        interval = int(getattr(
            self.settings, "auto_sync_interval_minutes", 15)) * 60
        if time.time() - self._pin_refresh_at < interval:
            return
        self._pin_refresh_at = time.time()
        self._load_accounts()
        accounts = list(self._accounts)
        if not accounts:
            return
        mgr, settings = self.account_manager, self.settings

        def job():
            summary = {}
            for acc in accounts:
                try:
                    summary[acc.id] = pinned_refresh_mod.refresh_pinned(
                        mgr, acc, settings)
                except Exception:
                    log.exception("pin refresh failed for %s", acc.id)
            return summary

        def done(summary):
            conflicts = []
            for acc in accounts:
                result = (summary or {}).get(acc.id) or {}
                conflicts += list(result.get("conflicts") or [])
            fresh = [c for c in conflicts
                     if str(c) not in self._pin_conflicts_notified]
            self._pin_conflicts_notified = {
                str(c) for c in conflicts}
            if fresh:
                conflicts = fresh
                self.notify(
                    t(self.lang, "notify_error_title"),
                    t(self.lang, "activity_kind_pin_conflict")
                    + ": " + ", ".join(str(c) for c in conflicts[:5]))
            self._refresh_activity_list()

        self._run_worker(job, on_done=done, quiet=True,
                         busy_key="pin-refresh")

    def notify(self, title: str, body: str):
        if not getattr(self.settings, "notifications", True):
            return
        # Item 56: notify-send can block for seconds; never on the
        # GUI thread (it froze the window after an update check).
        settings = self.settings

        def send():
            sent = False
            if sync_mod is not None and hasattr(sync_mod, "notify"):
                try:
                    sent = bool(sync_mod.notify(
                        settings, title, body, icon=find_icon()))
                except Exception:
                    log.exception("notify failed")
            return sent

        def done(sent):
            if not sent and self.tray is not None:
                self.tray.showMessage(title, body, app_qicon())

        self._run_worker(send, on_done=done, quiet=True)

    # -- state / refresh -----------------------------------------------------------
    def _account_state(self, account):
        """Cached state only; never blocks the UI on a stale mount."""
        return self._state_cache.get(account.id)

    def _state_text(self, state) -> str:
        if state is None:
            return t(self.lang, "state_unknown")
        return {
            core.State.NOT_CONNECTED: t(self.lang, "state_not_connected"),
            core.State.CONNECTED: t(self.lang, "state_connected"),
            core.State.MOUNTED: t(self.lang, "state_mounted"),
            core.State.STALE: t(self.lang, "state_stale"),
        }.get(state, t(self.lang, "state_unknown"))

    def _on_tab_changed(self, index: int):
        """Refresh only the visible tab; never walk trees on tab switch."""
        if index == 0:
            self._load_accounts()
            self._refresh_accounts_list()
            self._refresh_summary()
            self._update_account_buttons()
            self._refresh_states_async()
            self._refresh_storage_async()
        elif index == 1:
            self._refresh_files_tab()
        elif index == 2:
            self._load_folders()
            self._refresh_sync_list()
            self._update_sync_buttons()
        else:
            self._refresh_activity_list()
            self._refresh_conflicts_async()

    def refresh(self):
        self._load_accounts()
        self._load_folders()
        self._refresh_accounts_list()
        self._refresh_sync_list()
        self._refresh_activity_list()
        self._render_conflicts_list()
        self._refresh_summary()
        self._update_account_buttons()
        self._update_sync_buttons()
        self._update_conflict_buttons()
        self._refresh_states_async()
        self._refresh_conflicts_async()
        self._refresh_storage_async()
        self._refresh_orphans_async()

    def _refresh_states_light(self):
        self._load_accounts()
        self._refresh_accounts_list()
        self._refresh_summary()
        self._update_account_buttons()
        self._refresh_states_async()

    def _refresh_states_async(self):
        """Account states in a worker (stale FUSE stat can hang).

        Single-flight: if a check is still running after the timeout
        we keep the last known state and do not pile up workers.
        """
        if getattr(self, "_sleeping", False):
            return  # never stat a mount while preparing for sleep
        if self.account_manager is None or self._state_worker_running:
            return
        mgr, accounts = self.account_manager, list(self._accounts)
        if not accounts:
            return
        self._state_worker_running = True
        started = time.monotonic()

        def job():
            states, errors = {}, {}
            for acc in accounts:
                try:
                    states[acc.id] = mgr.state(acc)
                except Exception:
                    log.exception("account state failed")
                    states[acc.id] = None
                    errors[acc.id] = t(self.lang, "state_unknown")
            orphans = []
            if hasattr(mgr, "orphan_remotes"):
                try:
                    orphans = list(mgr.orphan_remotes())
                except Exception:
                    orphans = []
            return states, errors, orphans

        def done(result):
            self._state_worker_running = False
            states, errors, orphans = result or ({}, {}, [])
            self._state_cache.update(states)
            for acc_id, message in errors.items():
                self._account_errors[acc_id] = message
            self._orphan_remotes = orphans
            self._refresh_accounts_list()
            self._refresh_summary()
            self._update_account_buttons()
            if time.monotonic() - started > 10:
                log.warning("account state check took long (stale mount?)")

        def failed(_key, _fmt):
            self._state_worker_running = False

        worker = Worker(job, self)
        self._workers.append(worker)
        worker.done.connect(
            lambda r: (self._workers.remove(worker), done(r)))
        worker.failed.connect(
            lambda k, f: (self._workers.remove(worker), failed(k, f)))
        worker.start()

    def _refresh_orphans_async(self):
        # Covered by the state worker; kept as a cheap no-op hook.
        pass

    def _refresh_storage_async(self, force: bool = False):
        if sync_mod is None or self._storage_worker_running:
            return
        if not force and time.monotonic() - self._storage_refreshed_at < 60:
            return
        self._storage_refreshed_at = time.monotonic()
        if not hasattr(sync_mod, "storage_report"):
            return
        paths, settings = self.paths, self.settings
        accounts = list(self._accounts)
        self._storage_worker_running = True

        def job():
            try:
                return sync_mod.storage_report(paths, settings, accounts)
            except Exception:
                log.exception("storage report failed")
                return None

        def done(report):
            self._storage_worker_running = False
            self._storage_report = report
            self._render_storage_label()

        worker = Worker(job, self)
        self._workers.append(worker)
        worker.done.connect(
            lambda r: (self._workers.remove(worker), done(r)))
        worker.failed.connect(
            lambda k, f: (self._workers.remove(worker),
                          setattr(self, "_storage_worker_running", False)))
        worker.start()

    def _render_storage_label(self):
        report = self._storage_report
        if not report:
            self.storage_label.setText("")
            self.storage_label.setVisible(False)
            return
        text = t(self.lang, "storage_report_label") + " " + t(
            self.lang, "info_pinned_separate",
            size=core.human_size(int(report.get("pinned_total_bytes") or 0)),
            cache=core.human_size(int(report.get("cache_total_bytes") or 0)),
            limit=core.human_size(int(report.get("cache_limit_bytes") or 0)))
        self.storage_label.setText(text)
        self.storage_label.setVisible(True)

    def _refresh_thumbnail_pref_async(self):
        def job():
            if self.manager is not None and hasattr(
                    self.manager, "nemo_thumbnail_pref"):
                try:
                    pref = self.manager.nemo_thumbnail_pref()
                except Exception:
                    pref = "unknown"
            else:
                pref = nemo_thumbnail_pref()
            if pref in ("always", "local-only") \
                    and nemo_thumbnail_inherit():
                return "inherit"
            return pref

        def done(pref):
            self._thumbnail_pref = pref or "unknown"
            self._refresh_summary()
            self._maybe_offer_thumbnail_fix()

        self._run_worker(job, on_done=done, quiet=True)

    def _maybe_offer_thumbnail_fix(self):
        """Item 34: one clear, one-click offer to stop thumbnail
        downloads. Shown once per run, only when Nemo thumbnails
        can actually download whole cloud files."""
        if getattr(self, "_thumb_offer_shown", False):
            return
        if self._thumbnail_pref not in ("always", "local-only"):
            return
        if not self._accounts or not self.isVisible():
            return
        self._thumb_offer_shown = True
        box = QMessageBox(QMessageBox.Icon.Warning,
                          t(self.lang, "thumb_fix_title"),
                          t(self.lang, "thumb_fix_text"),
                          QMessageBox.StandardButton.NoButton, self)
        yes = box.addButton(t(self.lang, "thumb_fix_yes"),
                            QMessageBox.ButtonRole.YesRole)
        box.addButton(t(self.lang, "thumb_fix_no"),
                      QMessageBox.ButtonRole.NoRole)
        box.setDefaultButton(yes)
        box.exec()
        if box.clickedButton() is not yes:
            return
        # Item 41: probe allowed enum values; current Nemo needs
        # the inherit route instead of the removed per-folder value.
        ok, mode = core.set_nemo_thumbnails_cloud_safe(logger=log)
        if ok:
            self._thumbnail_pref = mode
            # Re-apply per-folder metadata (correct key now) to
            # every mounted folder/subfolder via the emblem walk.
            self._refresh_all_emblems()
        QMessageBox.information(
            self, t(self.lang, "set_thumbnail_title"),
            t(self.lang, "set_thumbnail_done" if ok
              else "set_thumbnail_failed"))
        self._refresh_summary()

    def _refresh_all_with_about(self):
        self.refresh()
        self._refresh_about_async()

    def _load_accounts(self):
        if self.account_manager is None:
            self._accounts = []
            return
        try:
            self._accounts = list(self.account_manager.accounts())
        except Exception:
            log.exception("listing accounts failed")
            self._accounts = []

    def _load_folders(self):
        if self.sync_store is None:
            self._folders = []
            return
        try:
            self._folders = list(self.sync_store.list())
        except Exception:
            log.exception("listing sync folders failed")
            self._folders = []

    def _refresh_summary(self):
        mounted = sum(1 for acc in self._accounts
                      if self._state_cache.get(acc.id) == core.State.MOUNTED)
        summary = t(self.lang, "state_summary",
                    mounted=mounted, total=len(self._accounts))
        self.summary_label.setText(f"{t(self.lang, 'status_label')} {summary}")
        if self.tray is not None:
            self.tray.setToolTip(f"ZsSync – {summary}")
            self.tray.setIcon(state_qicon(
                "error" if self._account_errors else "ok"))
        warnings = []
        if self._thumbnail_pref in ("always", "local-only"):
            warnings.append(t(self.lang, "warn_thumbnails"))
        elif self._thumbnail_pref == "unknown" and self._accounts:
            warnings.append(t(self.lang, "warn_thumbnails_unknown"))
        if self._emblem_failed:
            warnings.append(t(self.lang, "emblem_unavailable"))
        if self._battery_paused:
            warnings.append(t(self.lang, "warn_battery_low",
                              percent=self._battery.get("percent") or "?"))
        self.warn_label.setText("\n".join(warnings))
        self.warn_label.setVisible(bool(warnings))
        self._render_storage_label()

    def _refresh_accounts_list(self):
        selected = self._selected_account_id()
        self.accounts_list.clear()
        if not self._accounts:
            item = QListWidgetItem(t(self.lang, "accounts_empty"))
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.accounts_list.addItem(item)
        for acc in self._accounts:
            lines = [f"{acc.label} – {provider_label(self.lang, acc.provider)}",
                     f"{self._state_text(self._account_state(acc))} • "
                     f"{t(self.lang, 'mount_point_label')} "
                     f"{account_mount_path(acc)}"]
            if getattr(acc, "drive_email", ""):
                lines.append(t(self.lang, "onedrive_drive_info",
                               name=getattr(acc, "drive_name", "") or "?",
                               email=acc.drive_email))
            about_text = format_about(self.lang, self._about_cache.get(acc.id))
            if about_text:
                lines.append(f"{t(self.lang, 'storage_label')} {about_text}"
                             if not about_text.startswith(
                                 t(self.lang, "storage_label"))
                             else about_text)
            elif acc.id in self._about_cache:
                lines.append(t(self.lang, "storage_unknown"))
            error = self._account_errors.get(acc.id)
            if error:
                lines.append(t(self.lang, "state_error", detail=error))
            # Item text/icon would be drawn behind the card widget
            # (overlapping double labels, item 59): keep the text
            # only as search data, show just the card.
            item = QListWidgetItem("")
            item.setData(Qt.ItemDataRole.UserRole, acc.id)
            item.setData(Qt.ItemDataRole.UserRole + 3, "\n".join(lines))
            item.setToolTip("\n".join(lines))
            self.accounts_list.addItem(item)
            card = self._account_card(acc)
            item.setSizeHint(QSize(0, card.sizeHint().height()))
            self.accounts_list.setItemWidget(item, card)
            if acc.id == selected:
                self.accounts_list.setCurrentItem(item)
        add_item = QListWidgetItem("")
        add_item.setData(Qt.ItemDataRole.UserRole + 2, True)
        add_item.setToolTip(t(self.lang, "add_service"))
        self.accounts_list.addItem(add_item)
        add_card = self._add_service_card()
        add_item.setSizeHint(QSize(0, add_card.sizeHint().height()))
        self.accounts_list.setItemWidget(add_item, add_card)
        if self.accounts_list.currentItem() is None and self._accounts:
            self.accounts_list.setCurrentRow(0)
        if hasattr(self, "accounts_search"):
            self._filter_account_cards(self.accounts_search.text())

    def _refresh_about_async(self):
        if self.account_manager is None or not self._accounts:
            return
        mgr, accounts = self.account_manager, list(self._accounts)

        def job():
            result = {}
            for acc in accounts:
                try:
                    result[acc.id] = mgr.about(acc)
                except Exception:
                    result[acc.id] = None
            return result

        def done(result):
            self._about_cache.update(result or {})
            self._refresh_accounts_list()

        self._run_worker(job, on_done=done, quiet=True)

    def _account_by_id(self, account_id):
        for acc in self._accounts:
            if acc.id == account_id:
                return acc
        return None

    def _selected_account_id(self):
        item = self.accounts_list.currentItem() if hasattr(self, "accounts_list") else None
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _selected_account(self):
        account_id = self._selected_account_id()
        return self._account_by_id(account_id) if account_id else None

    def _update_account_buttons(self):
        acc = self._selected_account()
        state = self._account_state(acc) if acc is not None else None
        has = acc is not None
        busy = has and f"account-{acc.id}" in self._busy
        self.mount_btn.setEnabled(
            has and not busy and state in (core.State.CONNECTED, None))
        self.unmount_btn.setEnabled(
            has and not busy
            and state in (core.State.MOUNTED, core.State.STALE))
        self.open_btn.setEnabled(has and state == core.State.MOUNTED)
        self.share_btn.setEnabled(has and not busy)
        self.unshare_btn.setEnabled(has and not busy)
        self.trash_btn.setEnabled(has and not busy)
        self.remove_account_btn.setEnabled(has and not busy)
        self.orphan_btn.setEnabled(bool(self._orphan_remotes))
        self.add_crypt_btn.setEnabled(any(
            getattr(a, "provider", "") != "crypt" for a in self._accounts))

    def _refresh_sync_list(self):
        selected = self._selected_folder_id()
        self.sync_list.clear()
        if not self._folders:
            item = QListWidgetItem(t(self.lang, "sync_folders_empty"))
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.sync_list.addItem(item)
            return
        for folder in self._folders:
            acc = self._account_by_id(folder.account_id)
            acc_label = acc.label if acc is not None else folder.account_id
            last = (format_ts(folder.last_sync)
                    if getattr(folder, "last_sync", None)
                    else t(self.lang, "sync_folder_never"))
            lines = [f"{t(self.lang, 'sync_folder_local')} {folder.local_path}",
                     f"{acc_label} • {t(self.lang, 'sync_folder_remote')} "
                     f"{folder.remote_path}",
                     t(self.lang, "sync_folder_last", when=last)]
            result = getattr(folder, "last_result", "") or ""
            if result == "error":
                lines.append(t(self.lang, "sync_state_error"))
            elif result == "conflict":
                lines.append(t(self.lang, "sync_state_conflict"))
            elif result == "ok":
                lines.append(t(self.lang, "sync_state_ok"))
            if not getattr(folder, "first_sync_done", False) or \
                    getattr(folder, "needs_resync", False):
                lines.append(t(self.lang, "sync_needs_preview"))
            if sync_mod is not None and hasattr(
                    sync_mod, "detect_interrupted_sync"):
                try:
                    if sync_mod.detect_interrupted_sync(self.paths, folder):
                        lines.append(t(self.lang, "warn_interrupted_sync"))
                except Exception:
                    pass
            error = self._folder_errors.get(folder.id)
            if error:
                lines.append(t(self.lang, "state_error", detail=error))
            item = QListWidgetItem("\n".join(lines))
            item.setData(Qt.ItemDataRole.UserRole, folder.id)
            self.sync_list.addItem(item)
            if folder.id == selected:
                self.sync_list.setCurrentItem(item)
        if self.sync_list.currentItem() is None and self.sync_list.count():
            self.sync_list.setCurrentRow(0)

    def _selected_folder_id(self):
        item = self.sync_list.currentItem() if hasattr(self, "sync_list") else None
        return item.data(Qt.ItemDataRole.UserRole) if item is not None else None

    def _selected_folder(self):
        folder_id = self._selected_folder_id()
        for folder in self._folders:
            if folder.id == folder_id:
                return folder
        return None

    def _update_sync_buttons(self):
        folder = self._selected_folder()
        has = folder is not None
        busy = has and f"sync-{folder.id}" in self._busy
        for btn in (self.preview_btn, self.sync_now_btn, self.backups_btn,
                    self.remove_sync_btn):
            btn.setEnabled(has and not busy)
        self.add_sync_btn.setEnabled(bool(self._accounts))

    def _lock_cleanup(self):
        """Find cloud lock files, confirm, delete only those (32)."""
        if self.account_manager is None or not self._accounts:
            return
        mgr, accounts = self.account_manager, list(self._accounts)

        def job():
            found = []
            for acc in accounts:
                if acc.provider == "crypt":
                    continue
                for rel in mgr.find_temp_lock_files(acc):
                    found.append((acc, rel))
            return found

        def done(found):
            if not found:
                QMessageBox.information(
                    self, "ZsSync", t(self.lang, "lock_cleanup_none"))
                return
            listing = "\n".join(
                f"{acc.label}: {rel}" for acc, rel in found[:20])
            if len(found) > 20:
                listing += f"\n… +{len(found) - 20}"
            answer = ask_yes_no(
                self, "ZsSync",
                t(self.lang, "lock_cleanup_confirm",
                  count=len(found), listing=listing))
            if not answer:
                return

            def delete_job():
                total = 0
                by_account = {}
                for acc, rel in found:
                    by_account.setdefault(acc.id, (acc, []))[1].append(rel)
                for acc, rels in by_account.values():
                    total += mgr.delete_temp_lock_files(acc, rels)
                return total

            self._run_worker(
                delete_job, busy_key="lock-cleanup",
                on_done=lambda n: (self.notify(
                    "ZsSync", t(self.lang, "lock_cleanup_done", count=n)),
                    self.refresh()))

        self._run_worker(job, busy_key="lock-cleanup", on_done=done)

    def _cache_details(self):
        """Transparent cache breakdown, local metadata only (33)."""
        ids = [a.id for a in self._accounts]
        paths, settings = self.paths, self.settings

        def job():
            return core.cache_breakdown(paths, ids)

        def done(info):
            if not info["total"]:
                body = t(self.lang, "cache_details_empty")
            else:
                listing = "\n".join(
                    f"{core.human_size(size)}  {name}"
                    for size, name in info["largest"]) or "-"
                body = t(self.lang, "cache_details_body",
                         total=core.human_size(info["total"]),
                         limit=core.human_size(
                             int(settings.cache_max_gb * 1_000_000_000)),
                         pinned=core.human_size(info["pinned"]),
                         listing=listing)
            QMessageBox.information(
                self, t(self.lang, "cache_details_title"), body)

        self._run_worker(job, busy_key="cache-details", on_done=done)

    def _cache_clear(self):
        """Safe cache clear: unmounted accounts only (33)."""
        if self.account_manager is None or not self._accounts:
            return
        answer = ask_yes_no(
            self, "ZsSync", t(self.lang, "cache_clear_confirm"))
        if not answer:
            return
        mgr, accounts = self.account_manager, list(self._accounts)

        def job():
            freed, mounted = 0, 0
            for acc in accounts:
                try:
                    freed += mgr.clear_cache(acc)
                except core.ZsSyncError as exc:
                    if exc.key == "err_cache_mounted":
                        mounted += 1
                    else:
                        raise
            return freed, mounted

        def done(result):
            freed, mounted = result
            msg = t(self.lang, "cache_clear_done",
                    size=core.human_size(freed))
            if mounted:
                msg += "\n" + t(self.lang, "cache_clear_mounted")
            QMessageBox.information(self, "ZsSync", msg)
            self.refresh()

        self._run_worker(job, busy_key="cache-clear", on_done=done)

    def _refresh_activity_list(self):
        self.activity_list.clear()
        entries = read_activity_entries(self.paths)
        # Mount transfers (download/upload inside the cloud folder)
        # from the rclone mount logs, merged by time (item 13).
        try:
            mount_events = core.read_mount_activity(
                self.paths, [a.id for a in self._accounts])
        except Exception:
            log.exception("mount activity read failed")
            mount_events = []
        labels = {a.id: a.label for a in self._accounts}
        for event in mount_events:
            kind = event.get("kind", "")
            key = {"download": "activity_download",
                   "upload": "activity_upload",
                   "deleted": "activity_deleted",
                   "copied": "activity_copied"}.get(kind)
            if key:
                detail = t(self.lang, key, path=event.get("detail", ""))
                label = labels.get(event.get("account_id"))
                if label:
                    detail = f"{label}: {detail}"
                entries.append({"ts": event.get("ts"), "kind": "",
                                "detail": detail})
        entries.sort(key=lambda e: float(e.get("ts") or 0), reverse=True)
        entries = entries[:200]
        if not entries:
            item = QListWidgetItem(t(self.lang, "activity_empty"))
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.activity_list.addItem(item)
            return
        for entry in entries:
            text = (f"{format_ts(entry.get('ts'))}  "
                    f"{core.activity_label(self.lang, entry)}").strip()
            self.activity_list.addItem(QListWidgetItem(text))

    def _refresh_conflicts_async(self):
        """Conflict scan walks local trees: worker, single-flight."""
        if sync_mod is None or self._conflicts_worker_running:
            return
        folders = list(self._folders)
        paths = self.paths
        self._conflicts_worker_running = True

        def job():
            try:
                return list(sync_mod.find_conflicts(folders, paths=paths))
            except TypeError:
                return list(sync_mod.find_conflicts(folders))
            except Exception:
                log.exception("finding conflicts failed")
                return []

        def done(conflicts):
            self._conflicts_worker_running = False
            self._conflicts = conflicts or []
            self._render_conflicts_list()
            self._update_conflict_buttons()

        worker = Worker(job, self)
        self._workers.append(worker)
        worker.done.connect(
            lambda r: (self._workers.remove(worker), done(r)))
        worker.failed.connect(
            lambda k, f: (self._workers.remove(worker),
                          setattr(self, "_conflicts_worker_running", False)))
        worker.start()

    def _refresh_conflicts_list(self):
        self._refresh_conflicts_async()

    def _render_conflicts_list(self):
        self.conflicts_list.clear()
        if not self._conflicts:
            item = QListWidgetItem(t(self.lang, "conflicts_empty"))
            item.setFlags(Qt.ItemFlag.NoItemFlags)
            self.conflicts_list.addItem(item)
            return
        for index, conflict in enumerate(self._conflicts):
            text = t(self.lang, "conflict_item",
                     original=conflict.get("original", ""),
                     conflict=conflict.get("conflict_copy", ""))
            if conflict.get("relpath"):
                text += f"\n{conflict['relpath']}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, index)
            self.conflicts_list.addItem(item)
        self.conflicts_list.setCurrentRow(0)

    def _selected_conflict(self):
        item = self.conflicts_list.currentItem()
        if item is None:
            return None
        index = item.data(Qt.ItemDataRole.UserRole)
        if isinstance(index, int) and 0 <= index < len(self._conflicts):
            return self._conflicts[index]
        return None

    def _update_conflict_buttons(self):
        has = self._selected_conflict() is not None
        self.keep_original_btn.setEnabled(has)
        self.keep_conflict_btn.setEnabled(has)


    # -- workers / errors ---------------------------------------------------------
    def _run_worker(self, fn, on_done=None, quiet: bool = False,
                    busy_key: str | None = None, on_failed=None):
        """Run fn in a worker; busy_key disables double-click repeats.

        The matching core file lock (GUI vs CLI) is the second line of
        defence; busy_key is the immediate UI guard.
        """
        if busy_key is not None:
            if busy_key in self._busy:
                if not quiet:
                    self.show_error("err_operation_busy", {})
                return None
            self._busy.add(busy_key)
            self._update_account_buttons()
            self._update_sync_buttons()
        worker = Worker(fn, self)
        self._workers.append(worker)

        def cleanup():
            if worker in self._workers:
                self._workers.remove(worker)
            if busy_key is not None:
                self._busy.discard(busy_key)
                self._update_account_buttons()
                self._update_sync_buttons()

        def done(result):
            cleanup()
            try:
                if on_done is not None:
                    on_done(result)
                else:
                    self.refresh()
            except Exception:
                log.exception("worker completion handler failed")
                self.refresh()

        def failed(key, fmt):
            cleanup()
            try:
                if on_failed is not None:
                    on_failed(key, fmt)
                    return
                if quiet:
                    log.warning("background worker failed: %s", key)
                    return
                self.show_error(key, fmt)
            except Exception:
                log.exception("worker failure handler failed")
                self.refresh()

        worker.done.connect(done)
        worker.failed.connect(failed)
        worker.start()
        return worker

    def show_error(self, key, fmt):
        fmt = dict(fmt or {})
        fmt.pop("log", None)  # never name a log file (item 23)
        fmt.setdefault("detail", "")
        log.error("error shown: %s", key)
        message = t(self.lang, key, **fmt)
        if self.isVisible():
            box = QMessageBox(QMessageBox.Icon.Warning,
                              t(self.lang, "err_title"), message,
                              QMessageBox.StandardButton.Ok, self)
            detail = str(fmt.get("detail") or "").strip()
            if detail:
                box.setDetailedText(detail)
            box.exec()
        self.notify(t(self.lang, "notify_error_title"), message)
        self.refresh()

    def _on_settings_saved(self):
        self._battery_paused = False
        self._battery: dict = {}
        self._refresh_storage_async(force=True)
        self._env_tick()

    # -- emblems ------------------------------------------------------------------
    def _refresh_emblems_async(self, account, *, syncing=frozenset(),
                               errors=frozenset(), max_entries: int = 5000):
        """Place/refresh Nemo emblems for a mounted account (worker).

        Metadata only (apply_emblems never reads file contents), so
        this cannot trigger a download. Failure is reported honestly
        in the warning area, never a crash.
        """
        if sync_mod is None or account is None:
            return
        if self._state_cache.get(account.id) != core.State.MOUNTED:
            return
        if account.id in self._emblem_busy:
            return
        if not shutil.which("gio"):
            self._emblem_failed = True
            self._refresh_summary()
            return
        self._emblem_busy.add(account.id)
        paths = self.paths
        manager = self.account_manager
        custom_icon = bool(self._app_prefs.get("nemo_custom_icon",
                                               True))

        def job():
            count = sync_mod.apply_emblems(
                paths, account, syncing=syncing, errors=errors,
                max_entries=max_entries)
            # Items 64/65: provider previews as Nemo custom-icons
            # are prefetched here in bounded rounds, metadata +
            # small provider bytes only -- the whole file is never
            # downloaded and the cache does not grow. Every
            # provider takes part: Drive/OneDrive/Box from the
            # provider API, MEGA/NAS/crypt from an already
            # downloaded/pinned copy only. Failed files wait out
            # a backoff instead of blocking the queue, and while
            # missing previews remain the next round comes in
            # 30 s instead of waiting for the 5-minute timer, so
            # a photo folder fills up promptly.
            remaining = 0
            if custom_icon:
                try:
                    scanned = scan_mount_image_rows(account)
                    missing = missing_custom_icon_rows(
                        paths, account, scanned)
                    rows = missing[:60]
                    remaining = max(0, len(missing) - len(rows))
                    if rows:
                        thumbs = {}
                        for row in rows:
                            data = local_preview_bytes(
                                paths, account, row)
                            if data:
                                thumbs[row[1]] = data
                        provider_rows = [
                            row for row in rows
                            if row[1] not in thumbs]
                        if (provider_rows and manager is not None
                                and account.provider in
                                ("drive", "onedrive", "box")
                                and hasattr(manager,
                                            "provider_thumbnails")):
                            thumbs.update(
                                manager.provider_thumbnails(
                                    account,
                                    [row[1]
                                     for row in provider_rows]))
                        applied = apply_custom_icons(
                            paths, account, rows, thumbs) \
                            if thumbs else 0
                        record_thumbnail_attempts(
                            paths, account, rows, thumbs)
                        log.info(
                            "thumbnail prefetch provider=%s "
                            "scanned=%d missing=%d fetched=%d "
                            "applied=%d remaining=%d",
                            account.provider, len(scanned),
                            len(missing), len(thumbs), applied,
                            remaining)
                except Exception:
                    log.exception("custom-icon prefetch failed")
            return count, remaining

        def done(result):
            self._emblem_busy.discard(account.id)
            if self._emblem_failed:
                self._emblem_failed = False
                self._refresh_summary()
            remaining = result[1] if isinstance(result, tuple) \
                and len(result) > 1 else 0
            if remaining and not getattr(self, "_sleeping", False) \
                    and not self._battery_paused:
                QTimer.singleShot(
                    30_000,
                    lambda: self._refresh_emblems_async(account))

        def failed(key, _fmt):
            self._emblem_busy.discard(account.id)
            log.warning("emblem refresh failed: %s", key)
            self._emblem_failed = True
            self._refresh_summary()

        self._run_worker(job, on_done=done, quiet=True, on_failed=failed)

    def _refresh_all_emblems(self):
        if self._battery_paused or getattr(self, "_sleeping", False):
            return
        for acc in list(self._accounts):
            self._refresh_emblems_async(acc, max_entries=5000)

    # -- account actions ---------------------------------------------------------
    def _open_wizard(self):
        # Item 36: the wizard used to sit on top of the main window
        # with the clipped main window visible behind it. Hide the
        # main window while the wizard runs, restore it after.
        wizard = ConnectWizard(self)
        was_visible = self.isVisible()
        if was_visible:
            self.hide()
        try:
            wizard.exec()
        finally:
            if was_visible:
                self.show()
                self.raise_()
                self.activateWindow()
        self.refresh()
        self._refresh_about_async()

    def _open_settings(self):
        SettingsDialog(self).exec()
        self.refresh()

    def _add_crypt(self):
        if self.account_manager is None:
            self.show_error("err_generic", {})
            return
        CryptDialog(self, self._accounts).exec()
        self.refresh()

    def _mount_selected(self):
        acc = self._selected_account()
        if acc is None or self.account_manager is None:
            return
        mgr, icon = self.account_manager, find_icon()
        self._account_errors.pop(acc.id, None)

        def done(_result):
            self._state_cache[acc.id] = core.State.MOUNTED
            self.refresh()
            self._refresh_emblems_async(acc)

        def failed(key, fmt):
            self._account_errors[acc.id] = t(self.lang, key, **(fmt or {}))
            self.show_error(key, fmt)

        self._run_worker(
            lambda: mgr.mount_account(acc.id, icon_file=icon),
            on_done=done, busy_key=f"account-{acc.id}", on_failed=failed)

    def _unmount_selected(self):
        acc = self._selected_account()
        if acc is None or self.account_manager is None:
            return
        mgr = self.account_manager

        def done(_result):
            self._state_cache[acc.id] = core.State.CONNECTED
            self.refresh()

        self._run_worker(lambda: mgr.unmount_account(acc.id),
                         on_done=done, busy_key=f"account-{acc.id}")

    def _open_selected_folder(self):
        acc = self._selected_account()
        if acc is not None:
            QDesktopServices.openUrl(
                QUrl.fromLocalFile(str(account_mount_path(acc))))

    def _confirm_share(self, relpath: str) -> bool:
        """Public-link confirmation; root needs a second, strong one."""
        shown = relpath or t(self.lang, "share_root_label")
        answer = ask_yes_no(
            self, t(self.lang, "btn_share_link"),
            t(self.lang, "share_public_confirm", path=shown),
            default_no=True)
        if not answer:
            return False
        if share_confirmation_level(relpath) == "root":
            return ask_yes_no(
                self, t(self.lang, "btn_share_link"),
                t(self.lang, "share_root_confirm"), default_no=True)
        return True

    def _share_selected(self, relpath=None, acc=None):
        acc = acc or self._selected_account()
        if acc is None or self.account_manager is None:
            return
        if relpath is None:
            picker = SharePickerDialog(self, acc, revoke=False)
            if picker.exec() != QDialog.DialogCode.Accepted \
                    or picker.selected_relpath is None:
                return
            relpath = picker.selected_relpath
        options = ShareOptionsDialog(self, acc, relpath)
        if options.exec() != QDialog.DialogCode.Accepted:
            return
        mgr = self.account_manager
        shown = relpath or t(self.lang, "share_root_label")
        if options.mode == "invite":
            role_text = t(self.lang, "share_invite_role_edit"
                          if options.role == "edit"
                          else "share_invite_role_view")
            answer = ask_yes_no(
                self, t(self.lang, "share_options_title"),
                t(self.lang, "share_confirm_invite",
                  email=options.email, path=shown, role=role_text),
                default_no=(options.role == "edit"))
            if not answer:
                return
            if share_confirmation_level(relpath) == "root":
                # Real yes/no second confirmation for the root
                # (audit 25), defaulting to No.
                if not ask_yes_no(
                        self, t(self.lang, "share_options_title"),
                        t(self.lang, "share_root_confirm"),
                        default_no=True):
                    return
            email, role = options.email, options.role

            def invited(_result):
                if sync_mod is not None and hasattr(
                        sync_mod, "mark_shared"):
                    try:
                        sync_mod.mark_shared(
                            self.paths, acc.id, relpath)
                    except Exception:
                        log.exception("mark_shared failed")
                QMessageBox.information(
                    self, t(self.lang, "share_options_title"),
                    t(self.lang, "share_invite_done", email=email))
                self._refresh_emblems_async(acc)

            self.summary_label.setText(t(self.lang, "share_creating"))
            self._run_worker(
                lambda: mgr.invite_by_email(acc, relpath, email, role,
                                            root_confirmed=True),
                on_done=invited, busy_key=f"account-{acc.id}")
            return
        mode = options.mode
        mode_text = t(self.lang, f"share_mode_{mode}")
        answer = ask_yes_no(
            self, t(self.lang, "btn_share_link"),
            t(self.lang, "share_confirm_link", path=shown,
              mode=mode_text),
            default_no=share_confirm_default_no(mode))
        if not answer:
            return
        if share_confirmation_level(relpath) == "root":
            if not ask_yes_no(
                    self, t(self.lang, "btn_share_link"),
                    t(self.lang, "share_root_confirm"),
                    default_no=True):
                return

        def done(url):
            if sync_mod is not None and hasattr(sync_mod, "mark_shared"):
                try:
                    sync_mod.mark_shared(self.paths, acc.id, relpath)
                except Exception:
                    log.exception("mark_shared failed")
            QApplication.clipboard().setText(str(url))
            warning_key = {
                "public_view": "share_public_warning",
                "public_edit": "share_edit_warning",
                "restricted": "share_restricted_warning",
            }[mode]
            QMessageBox.information(
                self, t(self.lang, "btn_share_link"),
                f"{t(self.lang, 'share_copied')}\n{url}\n\n"
                f"{t(self.lang, warning_key)}")
            self._refresh_emblems_async(acc)

        self.summary_label.setText(t(self.lang, "share_creating"))
        self._run_worker(lambda: mgr.share_link(acc, relpath, mode,
                                                root_confirmed=True),
                         on_done=done, busy_key=f"account-{acc.id}")

    def _unshare_selected(self, relpath=None, acc=None):
        acc = acc or self._selected_account()
        if acc is None or self.account_manager is None:
            return
        if relpath is None:
            picker = SharePickerDialog(self, acc, revoke=True)
            if picker.exec() != QDialog.DialogCode.Accepted \
                    or picker.selected_relpath is None:
                return
            relpath = picker.selected_relpath
        shown = relpath or t(self.lang, "share_root_label")
        answer = ask_yes_no(
            self, t(self.lang, "btn_unshare"),
            t(self.lang, "unshare_confirm", path=shown),
            default_no=True)
        if not answer:
            return
        mgr = self.account_manager

        def done(_result):
            if sync_mod is not None and hasattr(sync_mod, "unmark_shared"):
                try:
                    sync_mod.unmark_shared(self.paths, acc.id, relpath)
                except Exception:
                    log.exception("unmark_shared failed")
            extra = ""
            if isinstance(_result, dict):
                msg = (_result.get("message") or {}).get(self.lang)
                if msg:
                    extra = "\n\n" + str(msg)
            QMessageBox.information(
                self, t(self.lang, "btn_unshare"),
                t(self.lang, "unshare_done", path=shown) + extra)
            self._refresh_emblems_async(acc)

        self._run_worker(lambda: mgr.revoke_share_link(acc, relpath),
                         on_done=done, busy_key=f"account-{acc.id}")

    def _orphans_dialog(self):
        mgr = self.account_manager
        if mgr is None or not hasattr(mgr, "orphan_remotes"):
            return
        try:
            orphans = list(mgr.orphan_remotes())
        except Exception:
            orphans = list(self._orphan_remotes)
        self._orphan_remotes = orphans
        dialog = _ListDialog(self, t(self.lang, "orphan_title"),
                             t(self.lang, "orphan_intro"))
        if not orphans:
            dialog.list_widget.addItem(t(self.lang, "orphan_empty"))
        for remote in orphans:
            item = QListWidgetItem(remote)
            item.setData(Qt.ItemDataRole.UserRole, remote)
            dialog.list_widget.addItem(item)
        if orphans:
            dialog.list_widget.setCurrentRow(0)
        delete_btn = QPushButton(t(self.lang, "btn_remove_account"))
        delete_btn.setEnabled(bool(orphans))

        def do_delete():
            item = dialog.list_widget.currentItem()
            remote = item.data(Qt.ItemDataRole.UserRole) if item else None
            if not remote:
                return
            answer = ask_yes_no(
                dialog, t(self.lang, "orphan_title"),
                t(self.lang, "orphan_delete_confirm", remote=remote))
            if not answer:
                return
            dialog.accept()
            self._run_worker(
                lambda: mgr.remove_orphan_remote(remote, confirmed=True),
                on_done=lambda _r: (
                    self.notify(t(self.lang, "orphan_title"),
                                t(self.lang, "orphan_deleted",
                                  remote=remote)),
                    self.refresh()),
                busy_key="connect")

        delete_btn.clicked.connect(do_delete)
        close = QPushButton(t(self.lang, "btn_close"))
        close.clicked.connect(dialog.accept)
        dialog.buttons_layout.addWidget(delete_btn)
        dialog.buttons_layout.addWidget(close)
        dialog.exec()

    def _trash_selected(self):
        """Trash + earlier versions dialog (item 50)."""
        acc = self._selected_account()
        if acc is None or self.account_manager is None:
            return
        if trash_mod is None or not trash_mod.supported(acc.provider):
            self._show_web_trash(acc)
            return
        TrashVersionsDialog(self, acc).exec()
        self._refresh_activity_list()

    def _show_web_trash(self, acc):
        info = provider_info(acc.provider)
        url = info.get("trash_url") or info.get("web_url") or ""
        dialog = _ListDialog(self, t(self.lang, "trash_title"),
                             t(self.lang, "info_trash_web") + "\n"
                             + t(self.lang, "info_versions_web"))
        dialog.list_widget.setVisible(False)
        if url:
            open_btn = QPushButton(t(self.lang, "btn_open_web"))
            open_btn.clicked.connect(
                lambda: QDesktopServices.openUrl(QUrl(url)))
            dialog.buttons_layout.addWidget(open_btn)
        close = QPushButton(t(self.lang, "btn_close"))
        close.clicked.connect(dialog.accept)
        dialog.buttons_layout.addWidget(close)
        dialog.exec()

    def _remove_selected_account(self):
        acc = self._selected_account()
        if acc is None or self.account_manager is None:
            return
        mgr = self.account_manager
        # Crypt base: honest refusal up front, with the dependent named.
        if hasattr(mgr, "crypt_dependents"):
            try:
                dependents = mgr.crypt_dependents(acc.id)
            except Exception:
                dependents = []
            if dependents:
                self.show_error("err_crypt_base_in_use",
                                {"label": dependents[0].label})
                return
        answer = ask_yes_no(
            self, t(self.lang, "btn_remove_account"),
            t(self.lang, "remove_account_confirm", label=acc.label))
        if not answer:
            return
        self._about_cache.pop(acc.id, None)
        self._state_cache.pop(acc.id, None)
        self._run_worker(lambda: mgr.disconnect_account(acc.id),
                         busy_key=f"account-{acc.id}")

    # -- sync folder actions -------------------------------------------------------
    def _add_sync_folder(self):
        if sync_mod is None or self.sync_store is None:
            self.show_error("err_generic", {})
            return
        AddSyncFolderDialog(self, self._accounts).exec()
        self.refresh()

    def _folder_and_account(self):
        folder = self._selected_folder()
        if folder is None:
            return None, None
        return folder, self._account_by_id(folder.account_id)

    def _folder_needs_preview(self, folder) -> bool:
        if not getattr(folder, "first_sync_done", False):
            return True
        if getattr(folder, "needs_resync", False):
            return True
        if sync_mod is not None and hasattr(
                sync_mod, "detect_interrupted_sync"):
            try:
                return bool(sync_mod.detect_interrupted_sync(
                    self.paths, folder))
            except Exception:
                return False
        return False

    def _preview_selected(self, approve_flow: bool, folder=None, acc=None):
        if folder is None:
            folder, acc = self._folder_and_account()
        if folder is None or acc is None or sync_mod is None:
            return
        mgr = self.account_manager

        def done(preview):
            self._show_preview_dialog(folder, acc, preview, approve_flow)

        def failed(key, fmt):
            self._folder_errors[folder.id] = t(
                self.lang, key, **(fmt or {}))
            self.show_error(key, fmt)

        self._run_worker(
            lambda: sync_mod.preview_sync(mgr, folder, acc),
            on_done=done, busy_key=f"sync-{folder.id}", on_failed=failed)

    def _show_preview_dialog(self, folder, acc, preview, approve_flow):
        preview = preview or {}
        first = not getattr(folder, "first_sync_done", False)
        title = t(self.lang, "first_sync_preview_title" if first
                  else "preview_title")
        intro_parts = []
        if first:
            intro_parts.append(t(self.lang, "first_sync_preview_intro"))
        if preview.get("recovery"):
            intro_parts.append(t(self.lang, "preview_recovery"))
        if preview.get("interrupted"):
            intro_parts.append(t(self.lang, "warn_interrupted_sync"))
        if preview.get("empty_side") == "local":
            intro_parts.append(t(self.lang, "preview_empty_side_local"))
        elif preview.get("empty_side") == "remote":
            intro_parts.append(t(self.lang, "preview_empty_side_remote"))
        counts = preview.get("counts") or {}
        intro_parts.append(t(
            self.lang, "preview_counts",
            total=counts.get("total", 0), copy=counts.get("copy", 0),
            update=counts.get("update", 0), delete=counts.get("delete", 0),
            move=counts.get("move", 0), other=counts.get("other", 0)))
        if not preview.get("ok"):
            intro_parts.append(t(self.lang, "preview_failed_no_approve"))
            if preview.get("error_key"):
                intro_parts.append(t(
                    self.lang, preview["error_key"],
                    detail=str(preview.get("raw_tail") or "")[-300:],
                    count=counts.get("delete", 0)))
        dialog = _ListDialog(self, title, "\n".join(intro_parts))
        fit_window(dialog, 760, 600, self)
        issues = preview.get("issues") or []
        if issues:
            dialog.list_widget.addItem(t(self.lang, "preview_issues"))
            for issue in issues:
                if issue.get("kind") == "open-file":
                    dialog.list_widget.addItem(t(
                        self.lang, "warn_open_files",
                        files=issue.get("path", "")))
                else:
                    dialog.list_widget.addItem(
                        f"{issue.get('path', '')} "
                        f"({issue.get('detail', '')})")
        changes = preview.get("changes") or []
        if changes:
            for change in changes:
                key = f"change_{change.get('action', 'other')}"
                dialog.list_widget.addItem(
                    t(self.lang, key, path=change.get("path", "")))
        else:
            lines = [str(ln) for ln in (preview.get("lines") or [])]
            if lines:
                for line in lines:
                    dialog.list_widget.addItem(line)
            elif not issues:
                dialog.list_widget.addItem(t(self.lang, "preview_empty"))
        raw_tail = preview.get("raw_tail") or ""
        if raw_tail and not preview.get("ok"):
            tail = QPlainTextEdit(str(raw_tail))
            tail.setReadOnly(True)
            tail.setMaximumHeight(120)
            dialog.extra_layout.addWidget(tail)
        # Approve only a successful preview, bound to its token.
        # A failed preview has no approve button at all.
        if (first or approve_flow or preview.get("recovery")) \
                and preview.get("ok") and preview.get("preview_token"):
            approve = QPushButton(t(self.lang, "btn_approve_sync"))
            token = preview.get("preview_token")
            approve.clicked.connect(
                lambda: (dialog.accept(), self._run_sync(
                    folder, acc, approved=True, preview_token=token)))
            dialog.buttons_layout.addWidget(approve)
        close = QPushButton(t(self.lang, "btn_close"))
        close.clicked.connect(dialog.accept)
        dialog.buttons_layout.addWidget(close)
        dialog.exec()

    def _sync_selected(self):
        folder, acc = self._folder_and_account()
        if folder is None or acc is None:
            return
        if self._folder_needs_preview(folder):
            self._preview_selected(approve_flow=True)
            return
        self._run_sync(folder, acc, approved=False)

    def _run_sync(self, folder, acc, approved: bool, preview_token=None,
                  automatic: bool = False):
        if sync_mod is None:
            return
        mgr = self.account_manager
        self.summary_label.setText(t(self.lang, "state_syncing"))
        self._refresh_emblems_async(
            acc, syncing=frozenset({folder.remote_path}))
        cancel_event = threading.Event()
        sync_info = {"automatic": automatic,
                     "cancel_event": cancel_event,
                     "folder": folder, "account": acc,
                     "stopped_reason": None}
        self._running_syncs[folder.id] = sync_info

        def done(result):
            self._running_syncs.pop(folder.id, None)
            result = result or {}
            if sync_info.get("stopped_reason") and not result.get("ok"):
                # Stopped for battery/sleep: no retry storm, no
                # scary error; recovery preview gates the next run.
                self._load_folders()
                self.refresh()
                return
            self._load_folders()
            self.refresh()
            conflicts = list(result.get("conflicts") or [])
            open_files = list(result.get("open_files") or [])
            if result.get("ok"):
                self._folder_errors.pop(folder.id, None)
                self._auto_failures.pop(folder.id, None)
                self._auto_next_retry.pop(folder.id, None)
                self._auto_notified.discard(folder.id)
                self._refresh_emblems_async(acc)
            else:
                error_key = result.get("error_key") or "err_sync_failed"
                message = t(self.lang, error_key,
                            detail=str(result.get("detail") or "")[-300:],
                            count=(result.get("counts") or {}).get(
                                "delete", 0))
                self._folder_errors[folder.id] = message
                self._refresh_emblems_async(
                    acc, errors=frozenset({folder.remote_path}))
                if automatic:
                    self._schedule_auto_retry(folder, error_key, message)
                elif result.get("requires_preview"):
                    # Mass delete / resync / empty side: straight to
                    # the preview, approval only there.
                    QMessageBox.warning(self, t(self.lang, "err_title"),
                                        message)
                    self._preview_selected(approve_flow=True,
                                           folder=folder, acc=acc)
                    return
                else:
                    QMessageBox.warning(self, t(self.lang, "err_title"),
                                        message)
                    return
            if open_files and not automatic:
                QMessageBox.warning(
                    self, t(self.lang, "err_title"),
                    t(self.lang, "warn_open_files",
                      files=", ".join(open_files[:10])))
            if conflicts:
                self.notify(t(self.lang, "notify_conflict_title"),
                            t(self.lang, "notify_conflict_body",
                              count=len(conflicts)))
                if not automatic:
                    self.tabs.setCurrentIndex(3)
                    self.activity_tabs.setCurrentIndex(1)
            elif not automatic:
                QMessageBox.information(self, t(self.lang, "btn_sync_now"),
                                        t(self.lang, "sync_done"))

        def failed(key, fmt):
            self._running_syncs.pop(folder.id, None)
            if sync_info.get("stopped_reason"):
                self.refresh()
                return
            message = t(self.lang, key, **(fmt or {}))
            self._folder_errors[folder.id] = message
            self._refresh_emblems_async(
                acc, errors=frozenset({folder.remote_path}))
            if automatic:
                self._schedule_auto_retry(folder, key, message)
                self.refresh()
            elif key in ("err_preview_required", "err_first_sync_approval",
                         "err_resync_needed", "err_local_empty",
                         "err_remote_empty", "err_preview_stale"):
                QMessageBox.warning(self, t(self.lang, "err_title"),
                                    message)
                self._preview_selected(approve_flow=True,
                                       folder=folder, acc=acc)
            else:
                self.show_error(key, fmt)

        def job():
            kwargs = {"approved": approved,
                      "preview_token": preview_token}
            target = getattr(sync_mod, "_run_sync_locked", None) \
                or sync_mod.run_sync
            try:
                params = inspect.signature(target).parameters
            except (TypeError, ValueError):
                params = {}
            if "cancel_event" in params:
                kwargs["cancel_event"] = cancel_event
            return sync_mod.run_sync(mgr, folder, acc, **kwargs)

        worker = self._run_worker(
            job, on_done=done, busy_key=f"sync-{folder.id}",
            on_failed=failed)
        if worker is None:
            self._running_syncs.pop(folder.id, None)

    def _schedule_auto_retry(self, folder, error_key: str, message: str):
        """Exponential backoff; auth/quota stop auto until manual fix."""
        failures = self._auto_failures.get(folder.id, 0) + 1
        self._auto_failures[folder.id] = failures
        if error_key in ("err_auth_expired", "err_cloud_full",
                         "err_disk_full"):
            # Retrying cannot help; wait for the user, notify once.
            self._auto_next_retry[folder.id] = time.time() + 24 * 3600
        else:
            self._auto_next_retry[folder.id] = \
                time.time() + backoff_delay(failures)
        if folder.id not in self._auto_notified:
            self._auto_notified.add(folder.id)
            self.notify(
                t(self.lang, "notify_error_title"),
                t(self.lang, "auto_sync_failed",
                  folder=folder.local_path, detail=message))

    def _backups_selected(self):
        folder, _acc = self._folder_and_account()
        if folder is None or sync_mod is None:
            return
        try:
            backups = list(sync_mod.list_backups(self.paths, folder))
        except Exception:
            log.exception("listing backups failed")
            backups = []
        dialog = _ListDialog(self, t(self.lang, "backups_title"),
                             t(self.lang, "info_versions_web"))
        if not backups:
            dialog.list_widget.addItem(t(self.lang, "backups_empty"))
        for entry in backups:
            relpath = entry.get("relpath", "")
            version = entry.get("version", "")
            size = entry.get("size")
            text = relpath
            if version:
                text += "  " + t(self.lang, "backup_version_label",
                                 version=version)
            if isinstance(size, (int, float)):
                text += f"  ({core.human_size(int(size))})"
            if entry.get("mtime"):
                text += f"  {format_ts(entry['mtime'])}"
            item = QListWidgetItem(text)
            item.setData(Qt.ItemDataRole.UserRole, (relpath, version))
            dialog.list_widget.addItem(item)
        if backups:
            dialog.list_widget.setCurrentRow(len(backups) - 1)
        restore = QPushButton(t(self.lang, "btn_restore"))
        restore.setEnabled(bool(backups))

        def do_restore():
            item = dialog.list_widget.currentItem()
            data = item.data(Qt.ItemDataRole.UserRole) if item else None
            if not data:
                return
            relpath, version = data
            answer = ask_yes_no(
                dialog, t(self.lang, "backups_title"),
                t(self.lang, "restore_confirm", path=relpath,
                  version=version or "?"))
            if not answer:
                return
            dialog.accept()
            self._run_worker(
                lambda: sync_mod.restore_backup(
                    self.paths, folder, relpath, version=version or None),
                busy_key=f"sync-{folder.id}")

        restore.clicked.connect(do_restore)
        close = QPushButton(t(self.lang, "btn_close"))
        close.clicked.connect(dialog.accept)
        dialog.buttons_layout.addWidget(restore)
        dialog.buttons_layout.addWidget(close)
        dialog.exec()

    def _remove_selected_sync_folder(self):
        folder = self._selected_folder()
        if folder is None or self.sync_store is None:
            return
        if f"sync-{folder.id}" in self._busy:
            self.show_error("err_operation_busy", {})
            return
        answer = ask_yes_no(
            self, t(self.lang, "btn_remove_sync_folder"),
            t(self.lang, "remove_sync_folder_confirm"))
        if not answer:
            return
        try:
            # Store.remove takes the folder operation lock: a sync
            # running in CLI/another window blocks removal honestly.
            self.sync_store.remove(folder.id)
        except core.ZsSyncError as exc:
            self.show_error(exc.key, exc.fmt)
            return
        except Exception:
            log.exception("removing sync folder failed")
            self.show_error("err_generic", {})
            return
        self.refresh()

    def _resolve_selected(self, keep: str):
        conflict = self._selected_conflict()
        if conflict is None or sync_mod is None:
            return
        paths = self.paths
        folders = list(self._folders)
        busy_key = f"sync-{conflict.get('folder_id')}" \
            if conflict.get("folder_id") else None
        self._run_worker(
            lambda: sync_mod.resolve_conflict(paths, conflict, keep,
                                              folders=folders),
            busy_key=busy_key)

    # -- automatic behaviour / environment ------------------------------------------
    def _check_duplicates(self):
        """Old instance / duplicate mount recognition (item 45).

        Runs before auto-remount so we never add a third mount.
        Cleanup is offered, never done silently; a duplicated
        account is not remounted while the duplication persists.
        """
        if self._duplicate_offered:
            return
        self._duplicate_offered = True
        self._load_accounts()
        try:
            processes = scan_zssync_processes(
                config_path=str(self.paths.rclone_config))
            flagged = find_duplicate_processes(processes,
                                               self._accounts)
        except Exception:
            log.exception("duplicate process scan failed")
            return
        if not flagged:
            return
        self._duplicate_mounts = {
            str(f.get("mount_point")) for f in flagged
            if f.get("mount_point")}
        lines = []
        for item in flagged:
            if item.get("flag") == "old_gui":
                lines.append("- " + t(self.lang, "duplicate_gui_item",
                                      pid=item["pid"]))
            elif item.get("flag") == "orphan_mount":
                lines.append("- " + t(
                    self.lang, "orphan_mount_item",
                    remote=item.get("remote") or "?",
                    mount=item.get("mount_point") or "?",
                    pid=item["pid"]))
            else:
                lines.append("- " + t(
                    self.lang, "duplicate_mount_item",
                    remote=item.get("remote") or "?",
                    mount=item.get("mount_point") or "?",
                    pid=item["pid"]))
        log.warning("duplicate/old processes found: %s",
                    ", ".join(str(f["pid"]) for f in flagged))
        if not self.isVisible():
            self.notify(t(self.lang, "duplicate_title"),
                        "\n".join(lines))
            return
        answer = ask_yes_no(
            self, t(self.lang, "duplicate_title"),
            t(self.lang, "duplicate_offer",
              items="\n".join(lines)), default_no=True)
        if not answer:
            self.summary_label.setText(
                t(self.lang, "duplicate_kept"))
            return
        paths = self.paths

        def job():
            return stop_processes(
                flagged, config_path=str(paths.rclone_config))

        def done(result):
            stopped, remaining = result or (0, [])
            if remaining:
                self._duplicate_mounts = {
                    str(f.get("mount_point")) for f in remaining
                    if f.get("mount_point")}
                QMessageBox.warning(
                    self, t(self.lang, "duplicate_title"),
                    t(self.lang, "duplicate_remaining",
                      count=len(remaining)))
            else:
                self._duplicate_mounts = set()
                self._auto_mount_done = False
                QMessageBox.information(
                    self, t(self.lang, "duplicate_title"),
                    t(self.lang, "duplicate_cleaned", count=stopped))
            self.refresh()
            if getattr(self.settings, "auto_mount", True):
                self._auto_remount()

        self._run_worker(job, on_done=done, quiet=True,
                         busy_key="duplicate-cleanup")

    def _startup_auto(self):
        self._check_duplicates()
        # Refresh the thumbnailer helper config if it was opted in.
        if self._app_prefs.get("nemo_thumbnailer"):
            self._load_accounts()
            install_thumbnailer(self.paths, self._accounts)
        self._env_tick(initial=True)
        self.check_for_updates(manual=False)
        self._offer_interrupted_recovery()
        if getattr(self.settings, "auto_mount", True):
            self._auto_remount()
        self._maybe_auto_sync()

    def _auto_remount(self):
        """Remount only previously mounted accounts, once, no spinning."""
        if self._auto_mount_done or self.account_manager is None:
            return
        if not hasattr(self.account_manager, "mount_account"):
            return
        if self._battery_paused or not network_online():
            return  # env tick retries when conditions improve
        self._auto_mount_done = True
        try:
            wanted = core.load_mounted_accounts(self.paths)
        except Exception:
            wanted = []
        self._load_accounts()
        targets = [acc for acc in self._accounts if acc.id in wanted
                   and self._state_cache.get(acc.id) != core.State.MOUNTED
                   and str(account_mount_path(acc))
                   not in self._duplicate_mounts]
        if not targets:
            return
        mgr, icon = self.account_manager, find_icon()

        def job():
            failed = []
            for acc in targets:
                try:
                    self._mount_with_retry(mgr, acc, icon)
                except Exception as exc:
                    log.warning(
                        "auto-remount failed for %s: %s", acc.id,
                        getattr(exc, "key", None)
                        or type(exc).__name__)
                    failed.append(acc.label)
            return failed

        def done(failed):
            self.refresh()
            for acc in targets:
                self._refresh_emblems_async(acc)
            if failed:
                message = t(self.lang, "auto_mount_failed",
                            labels=", ".join(failed))
                self.notify(t(self.lang, "notify_error_title"), message)
                if self.isVisible():
                    QMessageBox.warning(self, t(self.lang, "err_title"),
                                        message)

        self._run_worker(job, on_done=done, quiet=True,
                         busy_key="auto-mount")

    def _offer_interrupted_recovery(self):
        if self._interrupted_offered or sync_mod is None:
            return
        self._load_folders()
        interrupted = []
        for folder in self._folders:
            try:
                if sync_mod.detect_interrupted_sync(self.paths, folder) \
                        or getattr(folder, "needs_resync", False):
                    if getattr(folder, "first_sync_done", False):
                        interrupted.append(folder)
            except Exception:
                continue
        if not interrupted:
            return
        self._interrupted_offered = True
        folder = interrupted[0]
        acc = self._account_by_id(folder.account_id)
        if not self.isVisible() or acc is None:
            self.notify(t(self.lang, "interrupted_title"),
                        t(self.lang, "warn_interrupted_sync"))
            return
        answer = ask_yes_no(
            self, t(self.lang, "interrupted_title"),
            t(self.lang, "interrupted_offer", folder=folder.local_path))
        if answer:
            self._preview_selected(approve_flow=True, folder=folder,
                                   acc=acc)

    def _maybe_auto_sync(self):
        """Decide in a worker (local scan is metadata-only but can be
        large), then start at most one automatic sync."""
        if not getattr(self.settings, "auto_sync", True):
            return
        if self._battery_paused or not network_online():
            return
        if sync_mod is None or self.account_manager is None:
            return
        if "auto-decision" in self._busy:
            return
        self._load_folders()
        self._load_accounts()
        folders = list(self._folders)
        accounts = {acc.id: acc for acc in self._accounts}
        states = dict(self._state_cache)
        busy = set(self._busy)
        retry = dict(self._auto_next_retry)
        interval = int(getattr(
            self.settings, "auto_sync_interval_minutes", 15))
        paths = self.paths
        now = time.time()

        def job():
            for folder in folders:
                if f"sync-{folder.id}" in busy:
                    continue
                acc = accounts.get(folder.account_id)
                if acc is None:
                    continue
                if states.get(acc.id) == core.State.NOT_CONNECTED:
                    continue
                local_changed = None
                last = getattr(folder, "last_sync", None)
                # Fingerprint scan only when the interval has not
                # elapsed yet (change detection); otherwise due anyway.
                if last is not None and now - last < interval * 60 \
                        and hasattr(sync_mod, "local_fingerprint"):
                    try:
                        last_fp = sync_mod.last_local_fingerprint(
                            paths, folder)
                        if last_fp:
                            local_changed = (
                                sync_mod.local_fingerprint(folder) != last_fp)
                    except Exception:
                        local_changed = None
                if not auto_sync_due(
                        folder, now, interval,
                        local_changed=local_changed,
                        next_retry=retry.get(folder.id, 0.0)):
                    continue
                if hasattr(sync_mod, "find_open_files"):
                    try:
                        if sync_mod.find_open_files(folder):
                            continue
                    except Exception:
                        pass
                return folder, acc
            return None

        def done(chosen):
            if chosen is not None:
                folder, acc = chosen
                self._run_sync(folder, acc, approved=False, automatic=True)

        self._run_worker(job, on_done=done, quiet=True,
                         busy_key="auto-decision")

    def _setup_sleep_watch(self):
        """PrepareForSleep + delay inhibitor (items 47, 52).

        Item 52 live failure: the QtDBus connect() returned False
        on Mint, so no watch/inhibitor existed and suspend froze
        on the mounts. Now a proven gdbus-monitor + systemd-inhibit
        watcher (zssync_sleep) is used, the reason is logged, and
        the user sees a warning if protection is not active.
        """
        self._sleep_watch_ok = False
        self._sleep_watcher = None
        self._sleep_bridge = _SleepBridge(self)
        self._sleep_bridge.prepare.connect(self._on_prepare_for_sleep)
        if sleep_mod is None:
            reason = "zssync_sleep module unavailable"
            log.warning("sleep: watch unavailable: %s", reason)
            self._warn_sleep_watch_off(reason)
            return
        watcher = sleep_mod.SleepWatcher(
            lambda sleeping: self._sleep_bridge.prepare.emit(
                bool(sleeping)))
        self._sleep_watcher = watcher
        ok, reason = watcher.start()
        self._sleep_watch_ok = bool(ok)
        if not ok:
            self._warn_sleep_watch_off(reason)

    def _warn_sleep_watch_off(self, reason: str):
        message = t(self.lang, "warn_sleep_watch_off", reason=reason)
        self.warn_label.setText(message)
        self.notify(t(self.lang, "notify_error_title"), message)

    def _acquire_sleep_inhibitor(self) -> bool:
        watcher = getattr(self, "_sleep_watcher", None)
        if watcher is None:
            return False
        ok, reason = watcher.acquire_inhibitor()
        if not ok:
            log.warning("sleep: delay inhibitor unavailable: %s",
                        reason)
        return bool(ok)

    def _release_sleep_inhibitor(self, reason: str) -> None:
        watcher = getattr(self, "_sleep_watcher", None)
        if watcher is not None:
            watcher.release_inhibitor(reason)

    def _mounted_ids_for_sleep(self) -> list[str]:
        ids: list[str] = []
        self._load_accounts()
        mgr = self.account_manager
        for acc in list(self._accounts):
            try:
                mounted = (mgr.is_mounted_account(acc)
                           if mgr is not None else
                           self._state_cache.get(acc.id)
                           == core.State.MOUNTED)
            except Exception:
                mounted = (self._state_cache.get(acc.id)
                           == core.State.MOUNTED)
            # Item 57: live check alone missed google-drive once
            # (stale/duplicate mount not recognised), so it was
            # never stopped. Union with the state cache and log.
            cached = (self._state_cache.get(acc.id)
                      == core.State.MOUNTED)
            if mounted or cached:
                ids.append(acc.id)
            else:
                log.info("sleep: %s not mounted, skipped", acc.id)
        log.info("sleep: mounts to stop: %s", ", ".join(ids))
        return ids

    def _on_prepare_for_sleep(self, sleeping):
        log.info("sleep: handler entered sleeping=%s", bool(sleeping))
        if sleeping:
            if self._sleep_preparing:
                log.info("sleep: duplicate PrepareForSleep ignored")
                return
            self._sleeping = True
            self._sleep_preparing = True
            self._sleep_generation += 1
            generation = self._sleep_generation
            # Stop syncs and every background FUSE reader first, so
            # nothing starts a fresh directory listing (item 47).
            self._stop_running_syncs("sleep")
            ids = self._mounted_ids_for_sleep()
            self._sleep_remount_ids.update(ids)
            self.summary_label.setText(t(self.lang, "sleep_preparing"))
            log.info("sleep: preparing, %d mount(s) to stop", len(ids))
            mgr, paths = self.account_manager, self.paths

            def unmount_one(account_id, remaining):
                if mgr is None or not hasattr(mgr, "unmount_for_sleep"):
                    raise RuntimeError("unmount_unavailable")
                mgr.unmount_for_sleep(account_id, remaining)

            def dirty_count(account_id):
                return len(core.dirty_cache_entries(paths, account_id))

            def job():
                try:
                    return core.prepare_mounts_for_sleep(
                        ids, unmount_one, dirty_count=dirty_count,
                        timeout=core.SLEEP_UNMOUNT_BUDGET_SECONDS,
                        logger=log)
                finally:
                    # Release in the worker, not the GUI handler:
                    # suspend must proceed even if the GUI is frozen
                    # or already suspended when the worker finishes.
                    self._release_sleep_inhibitor("prepared")

            def done(results):
                self._sleep_preparing = False
                results = results or []
                failed = [r for r in results if not r.ok]
                dirty = sum(r.dirty_count for r in results)
                for result in results:
                    if result.ok:
                        self._state_cache[result.account_id] = \
                            core.State.CONNECTED
                if failed:
                    message = t(self.lang, "sleep_unmount_failed",
                                count=len(failed))
                    self.notify("ZsSync", message)
                    self.summary_label.setText(message)
                if dirty:
                    self.notify("ZsSync", t(
                        self.lang, "sleep_dirty_pending", count=dirty))
                self.refresh()
                if not self._sleeping:
                    # Sleep was aborted while unmounting: restore now.
                    log.info("sleep: aborted during preparation; "
                             "remounting")
                    self._acquire_sleep_inhibitor()
                    self._remount_after_sleep()
                elif generation == self._sleep_generation:
                    log.info("sleep: preparation finished, "
                             "failed=%d dirty=%d", len(failed), dirty)

            def failed(key, _fmt):
                # Coordinator itself failed: still release sleep.
                self._sleep_preparing = False
                self._release_sleep_inhibitor("preparation-failed")
                log.warning("sleep: preparation failed: %s", key)
                if not self._sleeping:
                    self._acquire_sleep_inhibitor()
                    self._remount_after_sleep()

            worker = self._run_worker(
                job, on_done=done, quiet=True,
                busy_key="sleep-prepare", on_failed=failed)
            if worker is None:
                # Busy-key collision must never hold sleep hostage.
                self._sleep_preparing = False
                self._release_sleep_inhibitor("worker-unavailable")
            return
        # Wake (or aborted sleep): restore inhibitor + mounts.
        was_sleeping = self._sleeping
        self._sleeping = False
        self._last_wall = 0.0
        log.info("sleep: wake/abort signal (was_sleeping=%s)",
                 was_sleeping)
        if not self._sleep_preparing:
            self._acquire_sleep_inhibitor()
            timer = QTimer(self)
            timer.setSingleShot(True)
            timer.timeout.connect(self._after_wake)
            timer.start(3000)

    def _after_wake(self):
        self._remount_after_sleep()
        self._env_tick(force=True)

    def _mount_with_retry(self, mgr, acc, icon, attempts=4):
        """Mount with backoff (item 57).

        Live 2026-12-25: after wake google-drive failed once
        (network not ready / stale mountpoint), then mounted by
        itself later, but the user still got an error. Retry with
        delay, clear a stale mountpoint between attempts, log the
        reason each time; raise only after the last attempt so the
        caller notifies only on final failure.
        """
        last_exc = None
        for attempt in range(1, attempts + 1):
            try:
                if mgr.is_mounted_account(acc):
                    return
                mgr.mount_account(acc.id, icon_file=icon)
                if attempt > 1:
                    log.info("remount %s ok on attempt %d",
                             acc.id, attempt)
                return
            except Exception as exc:
                last_exc = exc
                reason = getattr(exc, "key", None) or type(exc).__name__
                log.warning(
                    "remount %s attempt %d/%d failed: %s",
                    acc.id, attempt, attempts, reason)
                if attempt < attempts:
                    # Clear a stale/busy mountpoint, then wait for
                    # the network to come back after wake.
                    try:
                        if hasattr(mgr, "unmount_for_sleep"):
                            mgr.unmount_for_sleep(acc.id, 2.0)
                    except Exception:
                        pass
                    time.sleep((2, 5, 10)[min(attempt - 1, 2)])
        raise last_exc

    def _remount_after_sleep(self):
        """Restore exactly the mounts stopped for sleep (item 47)."""
        if self._sleeping or self._sleep_preparing:
            return
        if not self._sleep_remount_ids or self.account_manager is None:
            return
        if "sleep-remount" in self._busy:
            return
        self._load_accounts()
        by_id = {acc.id: acc for acc in self._accounts}
        targets = [by_id[i] for i in sorted(self._sleep_remount_ids)
                   if i in by_id]
        # Accounts deleted while asleep need no restore.
        self._sleep_remount_ids.intersection_update(by_id)
        if not targets:
            return
        mgr, icon = self.account_manager, find_icon()

        def job():
            restored, failed = [], []
            for acc in targets:
                try:
                    self._mount_with_retry(mgr, acc, icon)
                    restored.append(acc.id)
                except Exception as exc:
                    log.warning(
                        "sleep: remount failed for %s: %s", acc.id,
                        getattr(exc, "key", None)
                        or type(exc).__name__)
                    failed.append(acc.label)
            return restored, failed

        def done(result):
            restored, failed = result or ([], [])
            for account_id in restored:
                self._sleep_remount_ids.discard(account_id)
                self._state_cache[account_id] = core.State.MOUNTED
            self.refresh()
            for acc in targets:
                if acc.id in restored:
                    self._refresh_emblems_async(acc)
            if failed:
                self.notify("ZsSync", t(
                    self.lang, "sleep_remount_failed",
                    labels=", ".join(failed)))

        self._run_worker(job, on_done=done, quiet=True,
                         busy_key="sleep-remount")

    def _stop_running_syncs(self, reason: str,
                            automatic_only: bool = False) -> int:
        """Stop syncs already running, not just future ones (19).

        Sets the cancel event when the sync module accepts one and
        SIGTERMs the folder's bisync rclone either way; the
        interrupted marker then forces preview/recovery next run.
        """
        stopped = 0
        for folder_id, info in list(self._running_syncs.items()):
            if automatic_only and not info.get("automatic"):
                continue
            if info.get("stopped_reason"):
                continue
            info["stopped_reason"] = reason
            event = info.get("cancel_event")
            if event is not None:
                event.set()
            folder = info.get("folder")
            acc = info.get("account")
            remote = getattr(acc, "remote", "") if acc else ""
            local = getattr(folder, "local_path", "") if folder else ""
            try:
                stop_bisync_processes(
                    str(local), str(remote),
                    config_path=str(self.paths.rclone_config))
            except Exception:
                log.exception("stopping bisync failed")
            stopped += 1
        if stopped:
            key = ("sync_stopped_battery" if reason == "battery"
                   else "sync_stopped_sleep")
            self.notify("ZsSync", t(self.lang, key))
            self.summary_label.setText(t(self.lang, key))
        return stopped

    def _env_tick(self, initial: bool = False, force: bool = False):
        """60s environment check: battery, network, wake, auto work."""
        if getattr(self, "_sleeping", False):
            return  # no FUSE/network work while preparing/asleep
        release_unused_memory()
        # Item 73: if the system font/scale read at startup was a
        # fallback (early autostart) or the user changed it since,
        # re-apply instead of staying small until the next restart.
        try:
            font_key = (system_text_scale(), system_font(),
                        getattr(self.settings,
                                "font_scale_percent", 0))
            if font_key != getattr(self, "_applied_font_key", None):
                log.info("font: system font changed, re-applying")
                self.apply_font_size()
        except Exception:
            log.exception("font re-check failed")
        now_wall, now_mono = time.time(), time.monotonic()
        woke = force or detect_time_jump(
            self._last_wall, self._last_mono, now_wall, now_mono)
        self._last_wall, self._last_mono = now_wall, now_mono
        battery = read_battery()
        self._battery = battery
        paused = battery_pauses_auto(self.settings, battery)
        if paused and not self._battery_paused:
            self.notify(t(self.lang, "notify_error_title"),
                        t(self.lang, "warn_battery_low",
                          percent=battery.get("percent") or "?"))
            # Audit 19: low battery stops the automatic sync that
            # is already running, not only the next one.
            self._stop_running_syncs("battery", automatic_only=True)
        if self._battery_paused and not paused:
            self.notify("ZsSync", t(self.lang, "info_battery_resumed"))
            self._auto_mount_done = False
        self._battery_paused = paused
        online = network_online()
        # Item 75: notify only when it means something. Boot/wake
        # grace, sustained outage only, and "back" only after a
        # real offline notification. Resume work below is not
        # gated by the notification decision.
        if woke and not initial:
            self._network_notifier.note_wake(now_mono)
        notice = self._network_notifier.update(online, now_mono)
        if notice == "back":
            self.notify("ZsSync", t(self.lang, "info_network_back"))
        elif notice == "offline" and not initial:
            self.notify(t(self.lang, "notify_error_title"),
                        t(self.lang, "warn_network_offline"))
        if self._network_was_online is False and online:
            self._auto_mount_done = False
            # Network return: clear network-error backoff so work
            # resumes promptly, still one folder at a time.
            for folder_id in list(self._auto_next_retry):
                self._auto_next_retry[folder_id] = min(
                    self._auto_next_retry[folder_id], time.time() + 30)
        self._network_was_online = online
        if woke and not initial:
            self._refresh_states_async()
            self._refresh_all_emblems()
            self._auto_mount_done = False
        self._refresh_summary()
        if not paused and online:
            self._remount_after_sleep()
            if getattr(self.settings, "auto_mount", True):
                self._auto_remount()
            self._maybe_auto_sync()
            self._maybe_refresh_pins()
            self.check_for_updates(manual=False)

    # -- quit / close ---------------------------------------------------------------
    def quit_app(self):
        if self._workers and any(w.isRunning() for w in self._workers):
            answer = ask_yes_no(
                self, t(self.lang, "quit_confirm_title"),
                t(self.lang, "quit_workers_running"))
            if not answer:
                return
        mounted = [acc for acc in self._accounts
                   if self._state_cache.get(acc.id) == core.State.MOUNTED]
        if mounted and self.account_manager is not None:
            answer = ask_yes_no_cancel(
                self, self.lang, t(self.lang, "quit_confirm_title"),
                t(self.lang, "quit_confirm_mounted"))
            if answer is None:
                return
            if answer:
                # Unmount in a worker: quitting never freezes the UI
                # for the unmount timeout. keep_remembered so the
                # accounts remount at next login.
                self._quitting = True
                self.summary_label.setText(t(self.lang, "quit_unmounting"))
                mgr = self.account_manager

                def job():
                    errors = []
                    for acc in mounted:
                        try:
                            mgr.unmount_account(acc.id,
                                                keep_remembered=True)
                        except Exception as exc:
                            errors.append(str(getattr(exc, "key", exc)))
                    return errors

                def done(errors):
                    if errors:
                        self._quitting = False
                        self.show_error(errors[0], {})
                        return
                    QApplication.quit()

                self._run_worker(job, on_done=done, quiet=True,
                                 busy_key="quit-unmount")
                return
        self._quitting = True
        QApplication.quit()

    def closeEvent(self, event):  # noqa: N802 - Qt override
        if self.tray is not None and not self._quitting:
            event.ignore()
            self.hide()
            return
        if self.tray is None and not self._quitting:
            # No tray: closing quits (never an invisible process).
            # Only a running user operation asks first.
            if self._busy:
                answer = ask_yes_no(
                    self, t(self.lang, "quit_confirm_title"),
                    t(self.lang, "close_no_tray"))
                if not answer:
                    event.ignore()
                    return
            self._quitting = True
            QTimer.singleShot(0, QApplication.quit)
        super().closeEvent(event)


def single_instance_server(window_getter, show: bool = True) -> QLocalServer | None:
    """Return the server if we are the first instance, else None.

    A second launch connects, asks the first to show its window, and exits.
    """
    name = f"zssync-{os.getuid() if hasattr(os, 'getuid') else 'user'}"
    for _attempt in range(3):
        socket = QLocalSocket()
        socket.connectToServer(name)
        if socket.waitForConnected(300):
            socket.write(b"show" if show else b"background")
            socket.waitForBytesWritten(300)
            socket.disconnectFromServer()
            return None
        socket.abort()
    # No answer: either we are the first instance (stale socket file
    # from a dead process is removed below) or the running instance
    # is still starting. Either way this is never an error dialog.
    QLocalServer.removeServer(name)
    server = QLocalServer()
    if not server.listen(name):
        return server  # cannot listen: still run, just without the guard

    def on_connection():
        conn = server.nextPendingConnection()
        if conn is not None:
            conn.waitForReadyRead(300)
            message = bytes(conn.readAll())
            window = window_getter()
            if window is not None and message != b"background":
                window.show_and_raise()
            conn.disconnectFromServer()

    server.newConnection.connect(on_connection)
    return server


CLI_ACTIONS = ("pin", "free", "sync", "share", "unshare")


def run_cli_action(action: str, file_paths: list[str]) -> int:
    """Headless --action handling: no QApplication is created here."""
    if action not in CLI_ACTIONS or not file_paths:
        print("Usage: zssync --action pin|free|sync|share|unshare <path>...",
              file=sys.stderr)
        return 2
    paths = core.Paths()
    paths.ensure_private_dirs()
    settings = core.load_settings(paths)
    lang = core.resolve_language(settings.language)
    if sync_mod is None or not hasattr(sync_mod, "cli_action"):
        print(t(lang, "err_generic"), file=sys.stderr)
        return 1
    # cli_action itself confirms share/unshare (audit 25);
    # no dialog tool means refusal there, not a silent public link.
    try:
        messages = sync_mod.cli_action(action, file_paths, paths, settings)
    except core.ZsSyncError as exc:
        fmt = dict(exc.fmt)
        fmt.pop("log", None)
        print(t(lang, exc.key, **fmt), file=sys.stderr)
        return 1
    except Exception:
        log.exception("cli action failed")
        print(t(lang, "err_generic"), file=sys.stderr)
        return 1
    # cli_action reports unknown paths as messages (operational failures
    # raise); an unknown path is still an error for the exit code.
    unknown = {t(lang, "err_unknown_path", path=str(Path(p).expanduser()))
               for p in file_paths}
    failed = False
    for message in messages or []:
        if message in unknown:
            print(message, file=sys.stderr)
            failed = True
        else:
            print(message)
    if action == "share" and not failed:
        # From Nemo, stdout goes nowhere: clipboard + warning
        # notification (public link, revoke path), reported honestly.
        urls = [m for m in (messages or [])
                if m.startswith(("https://", "http://"))]
        if urls and hasattr(sync_mod, "copy_to_clipboard"):
            copied = sync_mod.copy_to_clipboard(urls[-1])
            print(t(lang, "share_copied" if copied
                    else "share_not_copied"))
            if hasattr(sync_mod, "notify_share_created"):
                sync_mod.notify_share_created(settings, lang, copied)
    return 1 if failed else 0


def startup_best_effort(paths, settings, account_manager) -> None:
    """Legacy migration, emblem icons, Nemo actions, autostart.

    Every step is best effort: a failure is logged, never fatal, and
    nothing here downloads anything."""
    if account_manager is not None:
        try:
            account_manager.accounts()  # includes legacy migration
        except Exception:
            log.exception("legacy account migration failed")
    if sync_mod is not None:
        assets = find_assets_dir()
        if assets is not None and hasattr(sync_mod, "install_emblem_icons"):
            try:
                sync_mod.install_emblem_icons(paths, assets)
            except Exception:
                log.exception("emblem icon install failed")
        if assets is not None and hasattr(sync_mod,
                                          "install_app_icons"):
            try:
                sync_mod.install_app_icons(paths, assets)
            except Exception:
                log.exception("app icon install failed")
        if hasattr(sync_mod, "install_file_manager_integrations"):
            # Item 71: Nemo + Nautilus + Dolphin right-click actions.
            try:
                sync_mod.install_file_manager_integrations(
                    paths, nemo_exec_path(),
                    core.resolve_language(settings.language))
            except Exception:
                log.exception("file manager integration failed")
        elif hasattr(sync_mod, "install_nemo_actions"):
            try:
                sync_mod.install_nemo_actions(paths, nemo_exec_path())
            except Exception:
                log.exception("nemo action install failed")
    # Autostart: create the entry only on first setup. If the user
    # disabled/removed it in the system afterwards, respect that --
    # never silently re-enable. Only the settings dialog (explicit
    # choice) writes it again.
    if settings.autostart and not core.autostart_system_disabled(paths) \
            and not paths.autostart_file.exists():
        icon = find_icon()
        try:
            core.set_autostart(paths, True, launcher_path(),
                               str(icon) if icon else "zssync",
                               core.resolve_language(settings.language))
        except OSError:
            log.exception("autostart setup failed")


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv if argv is None else argv)
    args = argv[1:]
    if "--version" in args:
        print(f"ZsSync {core.__version__}")
        return 0
    if "--action" in args:
        index = args.index("--action")
        action = args[index + 1] if index + 1 < len(args) else ""
        return run_cli_action(action, args[index + 2:])

    minimized = "--minimized" in args or "--background" in args
    force_wizard = "--wizard" in args

    app = QApplication(argv)
    # Item 44: cap Qt's pixmap/icon cache (default is far larger
    # than a tray utility needs; live RSS was 146 MB).
    QPixmapCache.setCacheLimit(2048)  # KB
    app.setApplicationName("ZsSync")
    app.setOrganizationName("ZsSync")
    # Lets the desktop/tray match the window to zssync.desktop and
    # its Icon=zssync instead of a generic gear (item 30).
    app.setDesktopFileName("zssync")
    app.setApplicationDisplayName("ZsSync")
    apply_system_font(app)

    paths = core.Paths()
    paths.ensure_private_dirs()
    # Atomic single-instance lock first (no check-then-listen race);
    # the local server only carries the "show window" message.
    instance_lock = acquire_instance_lock(paths)
    if instance_lock is False:
        # Fail closed (audit 10): locking itself failed, so we
        # cannot prove single-instance; refuse to start.
        lang = core.resolve_language(
            core.load_settings(paths).language)
        QMessageBox.critical(None, "ZsSync",
                             t(lang, "instance_lock_failed"))
        return 1
    if instance_lock is None:
        server = single_instance_server(lambda: None,
                                        show=not minimized)
        return 0  # another instance was asked to show itself
    app._zssync_instance_lock = instance_lock  # held for process life
    settings = core.load_settings(paths)
    core.setup_logging(paths)
    # Item 67: the saved font-size choice applies from startup;
    # the earlier apply_system_font() covered early dialogs with
    # the system size.
    apply_system_font(app, getattr(settings, "font_scale_percent", 0))
    core.harden_config_permissions(paths)

    account_manager = None
    if accounts_mod is not None:
        try:
            account_manager = accounts_mod.AccountManager(paths, settings)
        except Exception:
            log.exception("AccountManager creation failed")
    sync_store = None
    if sync_mod is not None:
        try:
            sync_store = sync_mod.SyncFolderStore(paths)
        except Exception:
            log.exception("SyncFolderStore creation failed")

    startup_best_effort(paths, settings, account_manager)

    window_holder: dict = {}
    server = single_instance_server(lambda: window_holder.get("window"))
    if server is None:
        return 0  # another instance is running and was asked to show itself

    window = MainWindow(paths, settings, account_manager=account_manager,
                        sync_store=sync_store, background=minimized)
    window_holder["window"] = window
    # With a tray, closing hides to tray; without one, closing quits
    # (no invisible process).
    app.setQuitOnLastWindowClosed(window.tray is None)

    no_accounts = not window._accounts
    wizard_done = bool(getattr(settings, "wizard_done", False))
    show_wizard = force_wizard or (no_accounts and not wizard_done
                                   and not minimized)
    if minimized and window.tray is not None and not show_wizard:
        pass  # background start: tray only, no window
    else:
        if minimized and window.tray is None:
            window.notify("ZsSync", t(window.lang, "background_no_tray"))
        window.show()
    if show_wizard:
        ConnectWizard(window).exec()
        window.refresh()
        window._refresh_about_async()
    rc = app.exec()
    # Item 69: destroy every widget while the QApplication still
    # exists. Returning straight from app.exec() left the order
    # to frame teardown, which can free the QApplication before
    # the main window; destroying QWidgets after that is a Qt
    # fatal error (SIGABRT in QWidget::~QWidget/deleteChildren,
    # live crash report 2026-12-25 20:55).
    window_holder.clear()
    if server is not None:
        try:
            server.close()
        except Exception:
            pass
    window.hide()
    window.deleteLater()
    app.processEvents()
    del window
    app.processEvents()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
