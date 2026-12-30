#!/usr/bin/env python3
"""ZsSync core logic (Qt-free, unit-testable).

Stage 1 prototype: Google Drive via ``rclone mount`` in files-on-demand mode.
Principles: stability, security, minimal resource use,
user-friendly behaviour, Hungarian/English everywhere from the first version.
Nothing is downloaded on its own: a file is fetched only when opened
(``--vfs-cache-mode full``). Listing a folder reads metadata only.

This module never runs a shell, never logs secrets, and keeps the rclone
config (which holds the OAuth token) in ZsSync's own config directory with
owner-only permissions.
"""

from __future__ import annotations

import errno
import fcntl
import fnmatch
import hashlib
import inspect
import json
import logging
import os
import re
import shlex
import shutil
import signal
import subprocess
import tempfile
import threading
import time
import traceback
import unicodedata
from dataclasses import asdict, dataclass, field
from enum import Enum
from logging.handlers import RotatingFileHandler
from pathlib import Path
from urllib.parse import quote, unquote

__version__ = "1.4.0"
APP_NAME = "ZsSync"
REMOTE_NAME = "zssync-gdrive"
BOOKMARK_LABEL = "Google Drive"

def _ci_glob(pattern: str) -> str:
    """Case-insensitive twin of an rclone glob pattern (audit item 7).

    rclone globs are case-sensitive and have no ``(?i)`` switch
    (proven with the bundled v1.76.1: ``(?i)**/.env`` matches
    nothing), but character classes work, so every letter becomes
    ``[aA]``: ``.ENV``, ``X.KEY`` and ``.SSH/id_rsa`` are then
    excluded exactly like their lowercase forms.
    """
    out = []
    for ch in str(pattern):
        if ch.isalpha() and ch.lower() != ch.upper():
            out.append(f"[{ch.lower()}{ch.upper()}]")
        else:
            out.append(ch)
    return "".join(out)


#: Secret-bearing names that must never be synced or uploaded through
#: a mount, even if the user edits the exclude list (audit item 7).
#: Plain forms are kept (readable in settings / excludes files) and a
#: case-insensitive twin of each is added in MANDATORY_EXCLUDES.
_SECRET_EXCLUDES_PLAIN: list[str] = [
    ".env", ".env.*", "**/.env", "**/.env.*", ".envrc", "**/.envrc",
    "*.key", "**/*.key", "*.pem", "**/*.pem", "*.p12", "**/*.p12",
    "*.pfx", "**/*.pfx", "*.kdbx", "**/*.kdbx", "*.keystore",
    "**/*.keystore", "*.jks", "**/*.jks", "*.ppk", "**/*.ppk",
    "id_rsa*", "**/id_rsa*", "id_ed25519*", "**/id_ed25519*",
    "id_ecdsa*", "**/id_ecdsa*", "id_dsa*", "**/id_dsa*",
    ".ssh/**", "**/.ssh/**", ".gnupg/**", "**/.gnupg/**",
    ".aws/**", "**/.aws/**", ".azure/**", "**/.azure/**",
    ".kube/**", "**/.kube/**", ".docker/**", "**/.docker/**",
    ".netrc", "**/.netrc", ".npmrc", "**/.npmrc", ".pypirc", "**/.pypirc",
    ".git-credentials", "**/.git-credentials",
    "rclone.conf", "**/rclone.conf",
    "credentials*", "**/credentials*", "*secret*", "**/*secret*",
    "token.json", "**/token.json", "*token*.json", "**/*token*.json",
    "accounts.json", "**/accounts.json",
    "service-account*.json", "**/service-account*.json",
    "*service*account*.json", "**/*service*account*.json",
]

#: Lock/temporary files that must never upload (item 32): LibreOffice
#: creates .~lock.<name># on open, MS Office ~$<name>; uploading them
#: pollutes the cloud and can block other editors. Mandatory for sync
#: folders and excluded on mounts too.
TEMP_LOCK_EXCLUDES: list[str] = [
    ".~lock.*#", "**/.~lock.*#", "~$*", "**/~$*", ".fuse_hidden*",
    "**/.fuse_hidden*", "*.crdownload", "**/*.crdownload", ".#*",
    "**/.#*", "#*#", "**/#*#", "*.swp", "**/*.swp", "*.swo", "**/*.swo",
]


def _with_ci_twins(patterns: list[str]) -> list[str]:
    out: list[str] = []
    for pattern in patterns:
        for candidate in (pattern, _ci_glob(pattern)):
            if candidate not in out:
                out.append(candidate)
    return out


#: Mandatory excludes: secret denylist + temp/lock files, each in
#: plain and case-insensitive form. write_excludes_file() always
#: appends these for sync folders; mounts exclude the same list, so
#: a secret dropped into the mounted folder never uploads either.
MANDATORY_EXCLUDES: list[str] = _with_ci_twins(
    _SECRET_EXCLUDES_PLAIN + TEMP_LOCK_EXCLUDES)

#: Exported for the per-account mount builder (zssync_accounts):
#: every mount command must exclude exactly this list.
SECRET_DENYLIST_EXCLUDES: list[str] = list(MANDATORY_EXCLUDES)
MOUNT_EXCLUDES: list[str] = list(MANDATORY_EXCLUDES)


def is_secret_name(relpath: str) -> bool:
    """True if a relative path hits the secret denylist (any case).

    Core-side mirror of the rclone patterns, for checks that happen
    before rclone ever sees the file (pin/share/cache paths).
    """
    rel = str(relpath or "").strip().strip("/")
    if not rel:
        return False
    low = rel.casefold()
    base = low.rsplit("/", 1)[-1]
    for pattern in _SECRET_EXCLUDES_PLAIN:
        pat = pattern.casefold()
        if fnmatch.fnmatchcase(low, pat) or \
                fnmatch.fnmatchcase(base, pat.removeprefix("**/")):
            return True
    return False


def is_temp_lock_name(name: str) -> bool:
    """True for lock/temporary file names (basename check, item 32)."""
    base = str(name or "").rsplit("/", 1)[-1]
    return bool(
        (base.startswith(".~lock.") and base.endswith("#"))
        or base.startswith("~$")
        or base.startswith(".fuse_hidden")
        or base.endswith(".crdownload")
        or (base.startswith(".#") and len(base) > 2)
        or (base.startswith("#") and base.endswith("#") and len(base) > 2)
        or base.endswith((".swp", ".swo")))


def activity_label(lang: str, entry: dict) -> str:
    """Human activity text in the UI language (item 32).

    Raw kinds (mounted/share_link/...) never reach the user; unknown
    kinds fall back to their detail only.
    """
    kind = str((entry or {}).get("kind") or "")
    detail = str((entry or {}).get("detail") or "")
    key = f"activity_kind_{kind}"
    if kind and key in STRINGS.get(lang, {}):
        label = tr(lang, key)
        return f"{label}: {detail}" if detail else label
    return detail


#: Extra default-only patterns (the user may remove these in settings).
_EXTRA_DEFAULT_EXCLUDES: list[str] = [
    "*.token",
]

#: Default exclude patterns for sync folders (rclone filter syntax).
#: Editable by the user in settings; these only seed the default list.
#: Only the readable plain mandatory patterns seed the default list;
#: the case-insensitive twins are re-added at sync/mount time via
#: MANDATORY_EXCLUDES even if the user removes every line here.
DEFAULT_EXCLUDES: list[str] = [
    "node_modules/**", ".cache/**", "__pycache__/**", "*.pyc", "*.tmp",
    "*.part", ".DS_Store", "Thumbs.db", "desktop.ini", ".git/**",
    ".Trash-*/**",
] + _SECRET_EXCLUDES_PLAIN + TEMP_LOCK_EXCLUDES + _EXTRA_DEFAULT_EXCLUDES

# ---------------------------------------------------------------------------
# Translations. Every user-visible string lives here, in both languages.
# A unit test enforces that the two tables have identical keys.
# ---------------------------------------------------------------------------

STRINGS: dict[str, dict[str, str]] = {
    "hu": {
        "app_name": "ZsSync",
        "window_title": "ZsSync",
        "status_label": "Állapot:",
        "state_not_connected": "Nincs csatlakoztatva",
        "state_connected": "Csatlakoztatva, nincs csatolva",
        "state_mounted": "Csatolva – a fájlok a fájlkezelőben érhetők el",
        "state_stale": "A csatolás elakadt – leválasztás szükséges",
        "state_mounting": "Csatolás folyamatban…",
        "state_unmounting": "Leválasztás folyamatban…",
        "state_connecting": "Bejelentkezés a böngészőben…",
        "btn_connect": "Google Drive csatlakoztatása",
        "btn_disconnect": "Leválasztás a fiókról",
        "btn_mount": "Csatolás indítása",
        "btn_unmount": "Csatolás leállítása",
        "btn_open_folder": "Mappa megnyitása",
        "btn_settings": "Beállítások",
        "btn_save": "Mentés",
        "btn_cancel": "Mégse",
        "btn_close": "Bezárás",
        "btn_quit": "Kilépés",
        "btn_show": "Megnyitás",
        "btn_next": "Tovább",
        "btn_back": "Vissza",
        "btn_finish": "Kész",
        "tray_tooltip": "ZsSync",
        "mount_point_label": "Csatolási mappa:",
        "cache_label": "Gyorsítótár a gépen:",
        "settings_title": "ZsSync – Beállítások",
        "set_language": "Nyelv:",
        "lang_auto": "Rendszer nyelve",
        "lang_hu": "Magyar",
        "lang_en": "English",
        "set_cache_gb": "Helykorlát a gépen (GB):",
        "set_cache_age": "Gyorsítótár élettartama (óra):",
        "set_poll": "Felhő ellenőrzése (perc):",
        "set_bwlimit": "Sávszélesség-korlát (MB/s, 0 = korlátlan):",
        "set_autostart": "Automatikus indulás bejelentkezéskor",
        "settings_saved": "A beállítások mentve. A csatolási beállítások a következő csatoláskor lépnek életbe.",
        "wizard_title": "ZsSync – Fiók csatlakoztatása",
        "wizard_intro": "A bejelentkezés a böngészőben történik, a Google saját oldalán. A ZsSync a jelszavadat soha nem látja és nem tárolja.",
        "wizard_client_id": "Saját OAuth client_id (nem kötelező):",
        "wizard_client_secret": "Saját OAuth client_secret (nem kötelező):",
        "wizard_client_hint": "Az rclone közös client_id-ját a Google kivezeti, illetve erősen korlátozza, ezért saját client_id használata javasolt. Üresen hagyva a közös azonosítóval próbálkozik a program. A titok csak a ZsSync saját, csak általad olvasható beállításfájljába kerül, naplóba soha.",
        "wizard_start": "Bejelentkezés indítása a böngészőben",
        "wizard_waiting": "Várakozás a böngészős bejelentkezésre… Ha kész vagy a böngészőben, ez az ablak magától továbbmegy.",
        "wizard_client_own": "A bejelentkezés a saját OAuth klienseddel indul.",
        "wizard_client_shared": "A bejelentkezés az rclone közös OAuth kliensével indul (a mezők üresek). A közös klienst a Google korlátozza, ezért saját kliens javasolt.",
        "wizard_done": "A fiók csatlakoztatva. A fájlok a fájlkezelő oldalsávjában érhetők el, és csak megnyitásra töltődnek le.",
        "disconnect_confirm_title": "Leválasztás a fiókról",
        "disconnect_confirm": "Biztosan leválasztod ezt a fiókot? A csatolás leáll, és a bejelentkezési adat törlődik erről a gépről. A felhőben lévő fájlok megmaradnak.",
        "quit_confirm_title": "Kilépés",
        "quit_confirm_mounted": "Van csatolt fiók. Kilépéskor leválasszam a csatolásokat is? Ha nem, a mappa továbbra is elérhető marad, és a ZsSync következő indításakor felismeri.",
        "err_title": "Hiba",
        "err_rclone_missing": "A ZsSync saját, becsomagolt rclone programja nem található vagy nem futtatható, ezért a felhőműveletek nem indulnak el. Telepítsd újra a ZsSyncet (a beállításaid és bejelentkezéseid megmaradnak), majd indítsd újra.",
        "err_rclone_too_old": "A talált rclone verziója túl régi ({version}; legalább {required} kell), ezért a ZsSync nem használja: a régi rclone bejelentkezési kérdéssorát a program nem tudja követni. Telepítsd újra a ZsSyncet, amely saját, ellenőrzött rclone-t tartalmaz.",
        "btn_details": "Részletek",
        "details_title": "Hiba részletei",
        "err_fusermount_missing": "A fusermount program nem található, ezért a csatolás nem kezelhető biztonságosan. Telepítsd a fuse3 csomagot, majd indítsd újra a ZsSyncet.",
        "err_mount_point_busy": "A csatolási mappa ({path}) nem üres, ezért a ZsSync nem csatol rá, hogy semmit ne takarjon el. Ürítsd ki vagy nevezd át a mappát, majd próbáld újra.",
        "err_already_mounted": "Ez a fiók már csatolva van, nem csatolom rá még egyszer.",
        "err_not_mounted": "Ez a fiók nincs csatolva.",
        "err_mount_failed": "A csatolás nem sikerült. Ellenőrizd az internetkapcsolatot és a bejelentkezést, majd próbáld újra. Részletek a naplóban: {log}",
        "err_unmount_failed": "A leválasztás nem sikerült, valószínűleg egy program még használja a mappát. Zárd be a mappát használó programokat, majd próbáld újra.",
        "err_unmount_busy_force": "A leválasztás továbbra sem sikerült. Kényszerített leválasztás csak akkor biztonságos, ha semmi nem ír a mappába. Folytatod?",
        "err_connect_failed": "A bejelentkezés nem sikerült. Ellenőrizd az internetkapcsolatot, és hogy a böngészőben végigmentél-e a szolgáltató bejelentkezésén, majd próbáld újra.",
        "err_connect_timeout": "A bejelentkezés túl sokáig tartott, ezért leállítottam. Próbáld újra, és a böngészőben fejezd be a bejelentkezést.",
        "err_client_pair": "A client_id és a client_secret csak együtt adható meg: vagy mindkettőt töltsd ki, vagy hagyd üresen mindkettőt.",
        "err_settings_invalid": "Érvénytelen beállítás: {detail}",
        "err_generic": "Váratlan hiba történt. Próbáld újra; ha ismétlődik, a Részletek mutatja a pontos okot.",
        "warn_thumbnails": "Figyelem: a Nemo előnézeti képei letöltést indíthatnak a felhőmappában, mert a mappánkénti tiltás csak akkor él, ha a Nemo globális beállítása is „mappánként”. A ZsSync a globális beállításodat nem írja át. Amíg ez nem tisztázott, a felhőmappában a lista nézet a biztonságos.",
        "info_no_download": "A fájlok csak megnyitásra töltődnek le; a mappa listázása önmagában semmit nem tölt le.",
        "already_running": "A ZsSync már fut; az ablakot előtérbe hoztam.",
        "autostart_comment": "ZsSync felhőszinkron (files on demand)",
        "window_title2": "ZsSync",
        "autostart_comment2": "ZsSync felhőszinkron (files on demand)",
        "tab_accounts": "Fiókok",
        "tab_sync_folders": "Szinkronmappák",
        "tab_activity": "Tevékenység",
        "tab_conflicts": "Ütközések",
        "btn_add_account": "Fiók hozzáadása",
        "btn_remove_account": "Fiók eltávolítása",
        "btn_add_sync_folder": "Szinkronmappa hozzáadása",
        "btn_sync_now": "Szinkronizálás most",
        "btn_preview": "Előnézet",
        "btn_approve_sync": "Jóváhagyom, indulhat a szinkron",
        "btn_pin": "Mindig elérhető legyen",
        "btn_free_space": "Hely felszabadítása",
        "btn_share_link": "Megosztási link másolása",
        "btn_open_web": "Megnyitás a szolgáltató weboldalán",
        "btn_refresh": "Frissítés",
        "btn_resolve_keep_original": "Az eredeti maradjon",
        "btn_resolve_keep_conflict": "Az ütközésmásolat maradjon",
        "btn_restore": "Visszaállítás",
        "btn_add_crypt": "Titkosított mappa hozzáadása",
        "btn_wizard": "Varázsló indítása",
        "btn_trash": "Kuka",
        "trash_title": "Kuka",
        "backup_title": "Biztonsági mentések",
        "provider_label": "Szolgáltató:",
        "account_label_label": "Fiók neve:",
        "mount_point_label2": "Csatolási mappa:",
        "storage_label": "Tárhely:",
        "storage_used_free": "{used} / {total}, szabad: {free}",
        "storage_unknown": "Tárhelyadat nem érhető el",
        "sync_folder_local": "Helyi mappa:",
        "sync_folder_remote": "Távoli mappa:",
        "sync_folder_last": "Utolsó szinkron: {when}",
        "sync_folder_never": "Még nem szinkronizálódott",
        "activity_empty": "Még nincs rögzített tevékenység.",
        "conflicts_empty": "Nincs feloldatlan ütközés. Minden rendben.",
        "conflict_item": "{original} ↔ {conflict}",
        "wizard_provider_title": "Szolgáltató választása",
        "wizard_provider_intro": "Válaszd ki, melyik felhőszolgáltatót szeretnéd használni. Később további fiókokat is hozzáadhatsz.",
        "wizard_credentials_title": "Bejelentkezés",
        "wizard_done_title": "Kész",
        "wizard_first_intro": "Üdvözöl a ZsSync! A felhőd fájljai a fájlkezelőben jelennek meg, és csak megnyitásra töltődnek le – magától semmi nem töltődik le a gépedre.",
        "mega_user": "MEGA e-mail cím:",
        "mega_password": "MEGA jelszó:",
        "mega_2fa": "Kétlépcsős kód (ha van):",
        "mega_hint": "A MEGA bejelentkezéshez a jelszavad kell; az csak az rclone saját, csak általad olvasható beállításfájljába kerül obfuszkált (nem valódi titkosítású, csak elfedett) formában, naplóba soha.",
        "onedrive_hint": "A bejelentkezés a böngészőben történik, a Microsoft saját oldalán. A ZsSync a jelszavadat soha nem látja.",
        "box_hint": "A bejelentkezés a böngészőben történik, a Box saját oldalán. A ZsSync a jelszavadat soha nem látja.",
        "crypt_title": "Titkosított mappa",
        "crypt_warning": "Figyelem: a titkosított mappa jelszavát senki nem tudja visszaállítani. Ha elfelejted, a benne lévő fájlok végleg elérhetetlenné válnak. Írd fel a jelszót biztonságos helyre!",
        "crypt_password": "Titkosítási jelszó (legalább 8 karakter):",
        "crypt_password2": "Második jelszó (nem kötelező, só):",
        "crypt_confirm_checkbox": "Megértettem: ha elfelejtem a jelszót, az adataim nem állíthatók vissza.",
        "crypt_vault_path": "Mappa neve a felhőben:",
        "crypt_base_account": "Melyik fiókba kerüljön:",
        "pin_done": "Kitűzve, offline is elérhető: {path}",
        "free_done": "Hely felszabadítva: {path}",
        "share_copied": "A megosztási link a vágólapra került.",
        "share_not_copied": "A linket nem sikerült vágólapra másolni (hiányzik az xclip/wl-copy); másold ki a fenti sort.",
        "share_link_label": "Válaszd ki, melyik fájlhoz vagy mappához kérsz megosztási linket.",
        "notifications_label": "Értesítések hibáról és ütközésről",
        "excludes_label": "Kizárási szabályok (soronként egy minta):",
        "excludes_hint": "Az itt felsorolt fájlok és mappák nem szinkronizálódnak (pl. node_modules, ideiglenes fájlok).",
        "err_first_sync_approval": "Az első szinkron előtt nézd meg az előnézetet, és hagyd jóvá, hogy mi fog történni. Jóváhagyás nélkül a ZsSync nem indítja el az első szinkront.",
        "err_share_unsupported": "Ennél a szolgáltatónál a megosztási link készítése nem támogatott a ZsSyncből; használd a szolgáltató weboldalát.",
        "err_trash_unsupported": "Ennél a szolgáltatónál a kuka listázása nem támogatott a ZsSyncből; használd a szolgáltató weboldalát.",
        "err_crypt_confirm": "A titkosított mappa létrehozásához előbb erősítsd meg, hogy megértetted: elfelejtett jelszó esetén az adatok nem állíthatók vissza.",
        "err_crypt_password_short": "A titkosítási jelszó legalább 8 karakter legyen.",
        "err_account_exists": "Ilyen nevű fiók vagy csatolási mappa már létezik. Válassz másik nevet.",
        "err_account_not_found": "A fiók nem található.",
        "err_sync_folder_overlap": "Ez a mappa átfed egy meglévő szinkronmappával, ezért nem adható hozzá.",
        "err_sync_folder_inside_mount": "Szinkronmappa nem lehet felhő-csatolási mappán belül. Válassz a gépen lévő, csatoláson kívüli mappát.",
        "err_sync_failed": "A szinkronizálás nem sikerült. Ellenőrizd az internetkapcsolatot, majd próbáld újra. Részletek: {detail}",
        "err_pin_failed": "A kitűzés nem sikerült. Ellenőrizd az internetkapcsolatot, majd próbáld újra.",
        "err_unknown_path": "Ez az útvonal nem tartozik egyik ZsSync-fiókhoz vagy szinkronmappához sem: {path}",
        "err_provider_unsupported": "Ez a szolgáltató így nem adható hozzá.",
        "err_nas_fields": "Töltsd ki a NAS címét, felhasználónevét és jelszavát, és ellenőrizd a cím formátumát. WebDAV-nál teljes http(s) cím kell, SMB/SFTP-nél gépnév vagy IP-cím (porttal is lehet). A mappa opcionális, de nem tartalmazhat „..” részt.",
        "err_share_failed": "A megosztási link készítése nem sikerült. Próbáld újra, vagy használd a szolgáltató weboldalát.",
        "err_unknown_action": "Ismeretlen művelet: {action}",
        "info_pinned_offline": "A kitűzött fájlok külön, csak általad olvasható mappában vannak a gépen, így internet nélkül is elérhetők. A fiók eltávolítása a kitűzött másolatokat nem törli.",
        "info_versions_web": "A korábbi változatok visszaállítása a szolgáltató weboldalán érhető el; a ZsSync saját biztonsági mentései helyben visszaállíthatók.",
        "info_trash_web": "A felhő kukájából való visszaállítás a szolgáltató weboldalán érhető el.",
        "info_sync_folder_only": "Szinkronizálás csak szinkronmappára indítható; a csatolt felhőmappa magától frissül.",
        "nemo_action_pin": "Mindig elérhető legyen (ZsSync)",
        "nemo_action_free": "Hely felszabadítása (ZsSync)",
        "nemo_action_sync": "Szinkronizálás most (ZsSync)",
        "nemo_action_share": "Megosztási link másolása (ZsSync)",
        "nemo_action_unshare": "Megosztás visszavonása (ZsSync)",
        "nemo_comment_pin": "A kiválasztott fájl vagy mappa letöltése és kitűzése offline használatra",
        "nemo_comment_free": "A kitűzött másolat törlése, a fájl csak a felhőben marad",
        "nemo_comment_sync": "A szinkronmappa azonnali kétirányú szinkronizálása",
        "nemo_comment_share": "Nyilvános megosztási link készítése a kiválasztott fájlhoz vagy mappához (előbb megerősítést kér)",
        "nemo_comment_unshare": "A nyilvános megosztás visszavonása; a korábban kiosztott link ezután nem működik",
        "notify_error_title": "ZsSync: hiba történt",
        "notify_conflict_title": "ZsSync: ütközés a szinkronizálásban",
        "notify_conflict_body": "{count} fájl mindkét oldalon módosult. A ZsSync Ütközések fülén dönthetsz, melyik változat maradjon; egyik sem vész el.",
        "state_syncing": "Szinkronizálás folyamatban…",
        "first_sync_preview_title": "Első szinkron előnézete",
        "first_sync_preview_intro": "Ez fog történni az első szinkronizáláskor. Semmi nem törlődik véglegesen: a törölt fájlok biztonsági mentésbe kerülnek. Ha rendben van, hagyd jóvá.",
        "err_sync_folder_forbidden": "Ez a mappa nem szinkronizálható biztonsági okból ({reason}): {path}. Válassz külön mappát, amely nem tartalmaz bejelentkezési adatokat, csatolást vagy rendszerfájlokat.",
        "err_sync_folder_symlink": "Szinkronmappa nem lehet szimbolikus link, és nem mutathat csatolásra: {path}. Válassz valódi helyi mappát.",
        "err_sync_folder_remote_overlap": "Ez a távoli mappa átfed egy meglévő szinkronmappával, ezért nem adható hozzá.",
        "err_preview_failed": "Az előnézet nem sikerült, ezért jóváhagyni sem lehet. Ellenőrizd a kapcsolatot, majd készíts új előnézetet. Részletek: {detail}",
        "err_preview_stale": "Az előnézet óta megváltozott a helyi vagy a felhőbeli állapot, ezért a jóváhagyás érvényét vesztette. Készíts új előnézetet, és azt hagyd jóvá.",
        "err_preview_required": "Ehhez előbb sikeres előnézet és annak kifejezett jóváhagyása kell. Jóváhagyás nélkül a ZsSync nem indítja el.",
        "err_remote_exists": "Ilyen nevű rclone kapcsolat már létezik, ezért a ZsSync nem írja felül és nem törli. Ha ez egy korábbi ZsSync-fiók maradéka, előbb rendezd vagy távolítsd el kézzel.",
        "err_connect_validation": "A bejelentkezés létrejött, de a fiók ellenőrzése nem sikerült (rossz jelszó, lejárt engedély vagy hálózati hiba). Fiók nem jött létre; ellenőrizd az adatokat, majd próbáld újra.",
        "err_disconnect_failed": "A fiók leválasztása nem sikerült teljesen: a bejelentkezési adat még a gépen van, ezért a fiókot nem jelölöm leválasztottnak. Próbáld újra; ha marad, a napló segít.",
        "err_orphan_remote": "Árva rclone kapcsolat maradt a gépen ({remote}), amelyhez nem tartozik ZsSync-fiók. A ZsSync magától nem törli; csak kifejezett jóváhagyással távolítható el.",
        "err_mount_timeout": "A csatolás időtúllépés miatt leállt, a háttérfolyamatot is leállítottam. Ellenőrizd az internetkapcsolatot, majd próbáld újra.",
        "err_crypt_base_in_use": "Ez a fiók egy titkosított mappa alapja ({label}), ezért nem távolítható el előbb a titkosított mappa eltávolítása nélkül.",
        "err_crypt_vault_not_empty": "A kiválasztott felhőmappa nem üres, ezért titkosított mappa nem hozható létre fölé megerősítés nélkül. Válassz üres vagy új mappanevet, hogy a meglévő fájlok ne keveredjenek a titkosított tartalommal.",
        "err_crypt_vault_exists": "Ehhez a fiókhoz és mappához már tartozik titkosított mappa, ezért nem hozok létre még egyet ugyanarra a helyre.",
        "err_drive_not_confirmed": "A kiválasztott OneDrive-meghajtót nem erősítetted meg, ezért a fiók nem jött létre.",
        "onedrive_drive_info": "OneDrive-meghajtó: {name} ({email})",
        "err_cloud_full": "A felhőtárhely betelt vagy kvótakorlátba ütköztünk. Szabadíts fel helyet a szolgáltatónál, majd próbáld újra. Részletek: {detail}",
        "err_auth_expired": "A bejelentkezés lejárt vagy érvénytelen. Csatlakoztasd újra a fiókot, majd próbáld újra. Részletek: {detail}",
        "err_network": "Hálózati hiba történt. Ellenőrizd az internetkapcsolatot; a ZsSync magától nem pörgeti újra a kérést. Részletek: {detail}",
        "err_disk_full": "A helyi lemez betelt, ezért a művelet nem fejeződött be. Szabadíts fel helyet, majd próbáld újra. Részletek: {detail}",
        "err_resync_needed": "A szinkron állapota helyreállítást igényel (például megszakadás vagy üresre vált mappa után). Előbb előnézet készül, és csak jóváhagyás után indul a helyreállítás.",
        "err_local_empty": "A helyi szinkronmappa üresre vált, miközben a felhőben vannak fájlok. Biztonsági okból nem indítom el magától: előnézetben nézd meg, mi történne.",
        "err_remote_empty": "A felhőbeli szinkronmappa üresre vált, miközben helyben vannak fájlok. Biztonsági okból nem indítom el magától: előnézetben nézd meg, mi történne.",
        "err_max_delete": "A szinkron túl sok fájlt törölne ({count} törlés), ezért megálltam. Nézd meg az előnézetet; tömeges törlés csak kifejezett jóváhagyással mehet, a töröltek biztonsági mentésbe kerülnek.",
        "err_filename_traps": "Fájlnév-ütközés vagy veszélyes fájlnév van a mappában (például szimbolikus link, kis-/nagybetűs vagy ékezetformás ütközés, záró szóköz): {detail}. Nevezd át az érintett fájlokat, majd készíts új előnézetet.",
        "err_pin_partial": "A kitűzés csak részben készült el, ezért nem jelölöm offline elérhetőnek. Ellenőrizd a kapcsolatot és a szabad helyet, majd próbáld újra.",
        "err_free_failed": "A hely felszabadítása nem sikerült teljesen, ezért a kitűzést nem jelölöm megszűntnek. Próbáld újra.",
        "err_state_corrupt_salvaged": "A ZsSync állapotfájlja sérült volt; a menthető bejegyzéseket megtartottam, az eredetit félretettem ellenőrzésre.",
        "err_invalid_state": "A ZsSync állapotadata érvénytelen vagy manipulált bejegyzést tartalmaz, ezért azt a bejegyzést kihagytam a biztonság érdekében.",
        "info_cache_limit_global": "A helykorlát az összes fiók gyorsítótárára együtt vonatkozik; a kitűzött másolatok külön számítanak, nem a gyorsítótár-korlátba.",
        "info_pinned_separate": "Kitűzött másolatok: {size} (külön, a gyorsítótár-korláton felül). Gyorsítótár összesen: {cache} / {limit}.",
        "warn_interrupted_sync": "Az előző szinkron megszakadt, ezért az állapot nem tekinthető késznek. Előnézet és jóváhagyás után helyreállítás indulhat.",
        "err_backup_prune": "A régi biztonsági mentések ritkítása nem sikerült teljesen; a legújabb mentést nem bántottam.",
        "set_auto_sync": "Automatikus szinkronizálás",
        "set_auto_sync_interval": "Automatikus szinkron időköze (perc):",
        "set_auto_mount": "Korábban csatolt fiókok automatikus újracsatolása induláskor",
        "set_battery_pause": "Automatikus műveletek szüneteltetése alacsony akkumulátornál",
        "set_battery_threshold": "Akkumulátor-küszöb (%):",
        "set_max_delete_percent": "Tömeges törlés jóváhagyási küszöbe (%):",
        "set_backup_keep_versions": "Megőrzött biztonsági mentés verziók:",
        "set_backup_max_age_days": "Biztonsági mentések megőrzése (nap):",
        "excludes_mandatory_hint": "A titkos fájlokra vonatkozó kizárások (.env, *.key, *.pem, id_rsa*, .ssh/**, rclone.conf stb.) kötelezőek: akkor is érvényesek, ha innen törlöd őket.",
        "excludes_apply_existing": "A kizárási szabályok megváltoztak. Alkalmazzam az új szabályokat a meglévő szinkronmappákra is? Ha nem, azok a saját régi szabályaikat tartják meg, az újak csak új mappákra vonatkoznak.",
        "excludes_apply_title": "Kizárások hatása",
        "btn_orphan_remotes": "Árva kapcsolatok",
        "btn_unshare": "Megosztás visszavonása",
        "btn_cancel_connect": "Csatlakozás megszakítása",
        "btn_preview_now": "Előnézet most",
        "btn_later": "Később",
        "orphan_title": "Árva rclone kapcsolatok",
        "orphan_intro": "Ezekhez a kapcsolatokhoz nem tartozik ZsSync-fiók, de bejelentkezési adatot (tokent) tartalmazhatnak. A ZsSync magától nem törli őket.",
        "orphan_empty": "Nincs árva kapcsolat.",
        "orphan_delete_confirm": "Biztosan törlöd ezt az árva kapcsolatot: {remote}? A benne tárolt bejelentkezési adat végleg törlődik erről a gépről. A felhőben lévő fájlok megmaradnak.",
        "orphan_deleted": "Az árva kapcsolat törölve: {remote}",
        "share_public_confirm": "A megosztási link nyilvános lesz: bárki, aki megkapja a linket, bejelentkezés nélkül elérheti ezt: {path}. Folytatod?",
        "share_root_confirm": "Figyelem: a fiók teljes gyökerét osztod meg nyilvánosan, minden fájllal együtt. Biztosan ezt szeretnéd?",
        "share_root_label": "(a fiók teljes gyökere)",
        "unshare_confirm": "Visszavonod a nyilvános megosztást ehhez: {path}? A korábban kiosztott link ezután nem fog működni (ha a szolgáltató támogatja a visszavonást).",
        "unshare_done": "A megosztás visszavonva: {path}",
        "share_public_warning": "Figyelem: ez a link nyilvános, bárki elérheti bejelentkezés nélkül. Visszavonni a ZsSync „Megosztás visszavonása” gombjával vagy a szolgáltató weboldalán lehet.",
        "share_cancelled": "A megosztást megszakítottad; nyilvános link nem készült.",
        "share_notify_title": "ZsSync: nyilvános megosztási link készült",
        "share_copied_notify": "A link a vágólapon van. Bárki elérheti bejelentkezés nélkül. Visszavonás: jobb klikk → ZsSync: Megosztás visszavonása, vagy a ZsSync ablakában.",
        "share_not_copied_notify": "A linket nem sikerült vágólapra másolni (hiányzik az xclip/wl-copy). Bárki elérheti bejelentkezés nélkül. Visszavonás: jobb klikk → ZsSync: Megosztás visszavonása, vagy a ZsSync ablakában.",
        "err_operation_busy": "Ez a művelet már folyamatban van egy másik ZsSync-ablakban vagy példányban, ezért nem indítom el még egyszer. Várd meg, amíg befejeződik, vagy lépj ki a másik példányból (tálcaikon → Kilépés), és próbáld újra.",
        "err_connect_cancelled": "A csatlakozást megszakítottad. Félkész fiók nem maradt; az adatokat módosíthatod, és újrapróbálhatod.",
        "state_unknown": "Állapot ellenőrzése…",
        "state_error": "Hiba: {detail}",
        "sync_state_error": "Utolsó szinkron: hiba",
        "sync_state_conflict": "Utolsó szinkron: ütközés vár döntésre",
        "sync_state_ok": "Utolsó szinkron: rendben",
        "sync_needs_preview": "Előnézet és jóváhagyás szükséges (első/helyreállító szinkron).",
        "preview_counts": "Változások: {total} (másolás: {copy}, frissítés: {update}, törlés: {delete}, áthelyezés: {move}, egyéb: {other})",
        "preview_issues": "Figyelmeztetések és problémák:",
        "preview_failed_no_approve": "Az előnézet nem sikerült, ezért jóváhagyni sem lehet. Javítsd a hibát, majd készíts új előnézetet.",
        "preview_empty_side_local": "A helyi mappa üresre vált, miközben a felhőben vannak fájlok.",
        "preview_empty_side_remote": "A felhőbeli mappa üresre vált, miközben helyben vannak fájlok.",
        "preview_recovery": "Helyreállító szinkron: előnézet és jóváhagyás után indulhat.",
        "change_copy": "Másolás: {path}",
        "change_delete": "Törlés (mentésbe kerül): {path}",
        "change_update": "Frissítés: {path}",
        "change_move": "Áthelyezés: {path}",
        "change_other": "Egyéb: {path}",
        "warn_open_files": "Nyitott, írásra megnyitott fájlok a szinkronmappában: {files}. Zárd be őket szinkron előtt, különben félkész változat kerülhet fel.",
        "warn_sleep_watch_off": "Figyelem: az alvásvédelem nem aktív ({reason}). Alvás előtt lépj ki a ZsSyncből, különben a csatolások megakadályozhatják az alvást és leszívhatják az akkumulátort.",
        "warn_battery_low": "Alacsony akkumulátor ({percent}%), töltő nélkül: az automatikus szinkron és újracsatolás szünetel. Töltőre dugva magától folytatódik.",
        "info_battery_resumed": "Az akkumulátor rendben van, az automatikus műveletek folytatódnak.",
        "warn_network_offline": "Nincs hálózat: az automatikus műveletek várakoznak. A hálózat visszatérésekor magától folytatódnak, pörgés nélkül.",
        "info_network_back": "A hálózat visszatért, az automatikus műveletek folytatódnak.",
        "auto_mount_failed": "Ezeket a fiókokat nem sikerült automatikusan újracsatolni: {labels}. Ellenőrizd a kapcsolatot és a bejelentkezést, majd csatold kézzel.",
        "auto_sync_failed": "Az automatikus szinkron nem sikerült ({folder}): {detail} Újrapróbálkozás később, növekvő várakozással.",
        "interrupted_offer": "Megszakadt vagy helyreállítást igénylő szinkronmappa: {folder}. Készítsek előnézetet a helyreállításhoz? Jóváhagyás nélkül semmi nem indul el.",
        "interrupted_title": "Megszakadt szinkron",
        "emblem_unavailable": "Az állapotjelző emblémák nem helyezhetők ki (a gio program hiányzik vagy hibázott); a fájlok ettől még elérhetők.",
        "warn_thumbnails_unknown": "A Nemo előnézeti kép beállítását nem sikerült ellenőrizni. A felhőmappában az előnézeti képek letöltést indíthatnak, ezért a lista nézet a biztonságos. A ZsSync magától semmit nem tölt le előnézethez.",
        "close_no_tray": "Nincs elérhető tálca, ezért az ablak bezárása a ZsSyncből is kilépne (a csatolások megmaradnak). Kilépsz?",
        "quit_workers_running": "Művelet van folyamatban. Kilépéskor megszakadhat; szinkron esetén a következő indításkor előnézettel helyreállítható. Biztosan kilépsz?",
        "quit_unmounting": "Leválasztás folyamatban…",
        "crypt_vault_not_empty_confirm": "A kiválasztott felhőmappa ({vault}) nem üres. Ha ez a meglévő titkosított mappád (helyreállítás / új gép), folytasd ugyanazzal a jelszóval — rossz jelszót a program elutasít. Ha nem a tiéd vagy nem titkosított tartalom van benne, a meglévő fájlok a titkosított tartalom mellett maradnak, és a ZsSync titkosított nézetében nem látszanak rendesen. Folytatod?",
        "onedrive_confirm": "Ezt a OneDrive-meghajtót választotta a program: {name} ({email}). Ez a te fiókod? Ha nem, válaszd a „Nem” lehetőséget: fiók nem jön létre, és a félkész kapcsolat törlődik.",
        "onedrive_confirm_unknown": "A OneDrive-meghajtó nevét/e-mail címét nem sikerült kiolvasni. Ellenőrizd a böngészőben, hogy a megfelelő Microsoft-fiókkal jelentkeztél be. Folytatod ezzel a fiókkal?",
        "wizard_intro_drive": "A bejelentkezés a böngészőben történik, a Google saját oldalán. A ZsSync a jelszavadat soha nem látja és nem tárolja.",
        "wizard_intro_onedrive": "A bejelentkezés a böngészőben történik, a Microsoft saját oldalán. A ZsSync a jelszavadat soha nem látja és nem tárolja. Bejelentkezés után megerősítést kérünk a kiválasztott meghajtóról.",
        "wizard_intro_box": "A bejelentkezés a böngészőben történik, a Box saját oldalán. A ZsSync a jelszavadat soha nem látja és nem tárolja.",
        "wizard_waiting_mega": "Csatlakozás a MEGA-hoz a megadott adatokkal…",
        "wizard_done_generic": "A fiók csatlakoztatva: {label}. A fájlok a fájlkezelő oldalsávjában érhetők el, és csak megnyitásra töltődnek le.",
        "free_cache_pending": "A kitűzött másolat törölve. A gyorsítótárban lévő példányt a csatolás alatt az rclone kezeli, ezért az a helykorlát szerint ürül ki magától: {path}",
        "pin_state_partial": "A kitűzés részleges: {path} nem tekinthető offline elérhetőnek.",
        "pin_state_missing": "A kitűzött másolat hiányzik: {path}",
        "backup_version_label": "Verzió: {version}",
        "restore_confirm": "Visszaállítod ezt a biztonsági másolatot: {path} ({version})? A jelenlegi fájl előbb biztonsági mentésbe kerül, nem törlődik.",
        "storage_report_label": "Helyhasználat ezen a gépen:",
        "autostart_system_off": "Az automatikus indulást a rendszerben kikapcsoltad; a ZsSync ezt tiszteletben tartja, és magától nem kapcsolja vissza. Itt kapcsolhatod be újra.",
        "background_no_tray": "Háttérindítás tálca nélkül nem lehetséges láthatatlanul, ezért az ablak látható marad.",

        "tab_files": "Fájlok",
        "files_account": "Fiók:",
        "files_intro": "A csatolt mappa tartalma. A lista csak neveket olvas, teljes fájlt semmit nem tölt le; fájl csak megnyitásra töltődik le. Google Drive és OneDrive esetén a kis előnézeti kép a szolgáltatótól érkezik (pár KB), nem a teljes fájlból.",
        "files_not_mounted": "Ez a fiók nincs csatolva. Csatold a Fiókok fülön, és itt megjelenik a tartalma.",
        "files_empty": "A mappa üres.",
        "files_last_sync": "Utolsó szinkron/frissítés: {when}",
        "files_next_sync": "Következő automatikus szinkron: {when}",
        "files_next_unknown": "Következő automatikus szinkron: nincs ütemezve (automatikus szinkron kikapcsolva vagy nincs szinkronmappa)",
        "files_cloud_check": "Felhőbeli változások ellenőrzése: {minutes} percenként",
        "files_never": "még nem volt",
        "btn_yes": "Igen", "btn_no": "Nem",
        "files_col_name": "Név", "files_col_size": "Méret",
        "files_col_modified": "Módosítva", "files_col_state": "Állapot",
        "files_state_cloud": "☁ Csak a felhőben",
        "files_state_cached": "✓ Ezen a gépen",
        "files_state_folder": "Mappa",
        "files_search": "Keresés ebben a mappában…",
        "files_up": "⬆ Feljebb", "files_home": "Gyökér",
        "files_path_root": "Gyökér",
        "files_refreshing": "Frissítés folyamatban…",
        "files_refreshed": "Frissítve: {when} ({count} elem)",
        "files_refresh_failed": "A frissítés nem sikerült. Ellenőrizd, csatolva van-e a fiók.",
        "files_syncing": "Szinkronizálás / felhőellenőrzés folyamatban…",
        "files_sync_done": "Kész: a felhő állapota ellenőrizve, lista frissítve ({when}).",
        "files_sync_no_folder": "Ehhez a fiókhoz nincs szinkronmappa; a csatolt mappa mindig élő, a felhőellenőrzés és a lista frissítése megtörtént ({when}).",
        "files_opened": "Megnyitva a fájlkezelőben: {path}",
        "files_open_failed": "A fájlkezelőt nem sikerült megnyitni.",
        "files_cloud_check_fast": "Felhőbeli változások ellenőrzése: {seconds} másodpercenként (webes módosítás/törlés gyorsan leér)",
        "thumb_fix_title": "Előnézeti képek letöltést indítanak",
        "thumb_fix_text": "A Nemo előnézeti képei a felhőmappában a teljes fájlt letöltik (videót, PDF-et, fotót is), amint belépsz a mappába. Egy kattintással beállítom, hogy a ZsSync felhőmappáiban ne készüljön előnézet (a Nemo verziójától függően „mappánként” móddal vagy öröklött mappánkénti tiltással). A saját mappáidban az előnézet továbbra is működik. Átállítsam most?",
        "thumb_fix_yes": "Igen, állítsd át",
        "thumb_fix_no": "Most nem",
        "warn_thumbnails": "Figyelem: a Nemo előnézeti képei a felhőmappában teljes fájlokat tölthetnek le. A Beállítások → Előnézeti képek résznél egy kattintással beállíthatod, hogy a felhőmappákban ne készüljön előnézet; a saját mappáidban továbbra is működik.",
        "btn_open_in_files": "Megnyitás fájlkezelőben",
        "share_pick_title": "Megosztási link — fájl választása",
        "unshare_pick_title": "Megosztás visszavonása — fájl választása",
        "unshare_link_label": "Válaszd ki, melyik fájl vagy mappa nyilvános megosztását vonod vissza.",
        "share_pick_hint": "Kattints egy fájlra vagy mappára, majd az OK gombra. Mappába dupla kattintással léphetsz be. A „Teljes gyökér” a fiók minden fájlját jelenti.",
        "share_options_title": "Megosztás beállításai",
        "share_options_intro": "Ezt osztod meg: {path}",
        "share_mode_public_view": "Nyilvános link — csak megtekintés (bárki elérheti, aki megkapja a linket)",
        "share_mode_public_edit": "Nyilvános link — szerkesztés is (bárki módosíthatja, aki megkapja a linket)",
        "share_mode_restricted": "Korlátozott link — csak a meghívottak érhetik el (nyilvános hozzáférés nélkül)",
        "share_mode_invite": "Meghívás e-mail címmel",
        "share_invite_email": "Meghívott e-mail címe:",
        "share_invite_role_view": "Csak megtekintheti",
        "share_invite_role_edit": "Szerkesztheti is",
        "share_invite_note": "A meghívottnak a szolgáltató küld értesítő e-mailt. A meghívás csak a következő megerősítés után megy el.",
        "share_capability_drive": "Google Drive: nyilvános megtekintő/szerkesztő link, korlátozott link és e-mailes meghívás is kérhető.",
        "share_capability_onedrive": "OneDrive: nyilvános megtekintő/szerkesztő link és e-mailes meghívás kérhető. Korlátozott link csak szervezeti (munkahelyi/iskolai) fióknál működhet; személyes fióknál a szolgáltató elutasíthatja.",
        "share_capability_box": "Box: nyilvános megtekintő link és e-mailes meghívás (megtekintés/szerkesztés) kérhető. Nyilvános szerkesztő linket a Box nem enged; szerkesztéshez hívj meg e-mailben.",
        "share_capability_unsupported": "Ennél a szolgáltatónál a ZsSync nem tud jogosultságot állítani vagy e-mailben meghívni; használd a szolgáltató weboldalát.",
        "share_confirm_link": "Megosztod ezt: {path}\nJogosultság: {mode}\nFolytatod?",
        "share_confirm_invite": "Meghívod őt: {email}\nEhhez: {path}\nJogosultság: {role}\nA meghívás e-mailben megy ki. Folytatod?",
        "share_invite_done": "Meghívás elküldve: {email}",
        "share_restricted_warning": "Ez korlátozott link: csak azok érhetik el, akiket meghívtál. Másoknak bejelentkezve sem nyílik meg.",
        "share_edit_warning": "Figyelem: ezzel a linkkel bárki szerkesztheti is a fájlt/mappát, bejelentkezés nélkül.",
        "share_creating": "Megosztás készítése…",
        "btn_share_create": "Link készítése",
        "btn_share_invite": "Meghívás küldése",
        "err_share_email_invalid": "Érvénytelen e-mail cím. Ellenőrizd, és próbáld újra.",
        "err_share_mode_unsupported": "Ezt a megosztási jogosultságot ez a szolgáltató nem engedi a ZsSyncből. Válassz másikat, vagy használd a szolgáltató weboldalát.",
        "err_share_api_failed": "A megosztás nem sikerült: {detail}",
        "err_crypt_wrong_password": "A titkosított mappa nem nyitható meg ezzel a jelszóval: a meglévő tartalom nem fejthető vissza. Ellenőrizd a jelszót (és a második jelszót, ha volt), majd próbáld újra. Fiók nem jött létre, a felhőben semmi nem változott.",
        "crypt_recovery_hint": "Új gépen / helyreállításkor: csatlakoztasd előbb ugyanazt az alapfiókot, majd itt add meg ugyanazt a felhőmappa-nevet és ugyanazt a jelszót (és második jelszót, ha volt). A program megkérdezi, folytatod-e a nem üres mappával — helyreállításkor igen. Rossz jelszót a program elutasít.",
        "btn_help": "Súgó",
        "btn_oauth_guide": "Saját Google-kliens beállítása lépésről lépésre",
        "oauth_guide_title": "Saját Google OAuth-kliens beállítása",
        "oauth_guide_body": "SAJÁT GOOGLE OAUTH-KLIENS LÉPÉSRŐL LÉPÉSRE\nMiért kell? A ZsSync motorja, az rclone közös Google-kliensét a Google kivezeti és erősen korlátozza: bejelentkezéskor „403 rate_limit_exceeded” hiba jöhet, és a bejelentkezés nem sikerül. Saját klienssel a saját Google-fiókod kvótáját használod, ez a megbízható út. Egyszer kell megcsinálni, kb. 10 perc, ingyenes. A Client ID és Client secret csak a gépeden, a ZsSync saját, csak általad olvasható beállításfájljában tárolódik.\n\n1. Nyisd meg a Google Cloud Console-t: console.cloud.google.com — jelentkezz be azzal a Google-fiókkal, amelynek a Drive-ját használni szeretnéd.\n2. Fent, a projektválasztónál hozz létre új projektet (New Project), adj neki nevet (pl. ZsSync), és válaszd ki.\n3. Engedélyezd a Drive API-t: APIs & Services → Library → keresd meg: Google Drive API → Enable.\n4. OAuth consent screen: APIs & Services → OAuth consent screen. User type: External. App name: ZsSync. User support email: a saját e-mail címed. Developer contact email: szintén a saját címed. Mentsd el.\n5. Data Access oldal: Add or remove scopes → lent: Manually add scopes → írd be pontosan ezt: https://www.googleapis.com/auth/drive → Add to table → Update → Save. (Ez adja a teljes Drive-hozzáférést, amivel a szinkron működik; a csak saját fájlokra szóló drive.file ehhez nem elég.)\n6. Ha a Google indoklást kér (justification), írd be: „Drive sync client for my own Google Drive files on my Linux computer.” (Saját Drive-fájlok szinkronizáló kliense a saját Linux gépemen.)\n7. Publikáld az alkalmazást: OAuth consent screen → Publish app → megerősítés. Így nem jár le 7 naponta a bejelentkezés. A Google ellenőrzése (verification) nem kötelező saját használatra; enélkül bejelentkezéskor figyelmeztetés jelenik meg, lásd a 10. pontot.\n8. Kliens létrehozása: APIs & Services → Credentials → Create credentials → OAuth client ID → Application type: Desktop app → név: ZsSync → Create.\n9. A megjelenő Client ID-t és Client secretet másold be a ZsSync varázslójába (Google Drive oldal, Saját OAuth client_id / client_secret mezők), majd lépj tovább a bejelentkezésre.\n10. A böngészőben jelentkezz be és engedélyezd a hozzáférést. Ha „A Google nem ellenőrizte ezt az alkalmazást” (Google hasn't verified this app) figyelmeztetés jön: Advanced (Speciális) → Continue / Go to ZsSync (unsafe) → Allow (Engedélyezés). Ez azért van, mert a saját, nem ellenőrzött alkalmazásodról van szó — a saját gépeden futó ZsSync kap hozzáférést a saját Drive-odhoz.\nTipp: a Client ID/secret párost őrizd meg (pl. jelszókezelőben); új gépen ugyanezt írod be a varázslóba, nem kell újat készíteni.",
        "btn_about": "Névjegy",
        "help_title": "ZsSync súgó",
        "about_title": "Névjegy — ZsSync",
        "about_description": "Felhőszinkron a nagy Linux disztribúciókra: Google Drive, OneDrive, MEGA, Box és saját NAS a fájlkezelőben (Nemo, Nautilus, Dolphin), fájlok csak megnyitásra töltődnek le. Magyar/angol felület, telemetria nélkül.",
        "about_version": "Verzió: {version}",
        "about_rclone": "rclone {version}",
        "about_license": "Licenc: MIT. Készítő: Zsolt Tari.",
        "help_body": "MI EZ?\nA ZsSync a felhőmappáidat (Google Drive, OneDrive, MEGA, Box) a fájlkezelőbe csatolja. A fájlok csak megnyitásra töltődnek le, listázásra nem — így gyors és kevés helyet foglal.\n\nFŐ FUNKCIÓK\n• Fiókok fül: fiók hozzáadása varázslóval, csatolás/leállítás, megosztás, kuka.\n• Fájlok fül: a csatolt mappa tartalma, utolsó és következő szinkron ideje, Szinkronizálás most gomb.\n• Szinkronmappák fül: helyi mappa kétirányú szinkronja előnézettel és jóváhagyással; ütközéskor másolat készül, semmi nem vész el csendben.\n• Tevékenység fül: mi töltődött le/fel, mi történt, ütközések kezelése.\n• Jobb klikk a fájlkezelőben: mindig elérhető legyen (kitűzés offline használatra), hely felszabadítása, szinkronizálás most, megosztási link, megosztás visszavonása.\n• Állapotjelzések Nemóban és Nautilusban: zöld pipa = a gépen is megvan, felhő = csak a felhőben, nyilak = szinkronizál, piros = hiba/ütközés. Dolphinban a jobbklikkes menü és az oldalsáv működik.\n\nMEGOSZTÁS\nA megosztásnál fájlt választasz, majd jogosultságot: nyilvános megtekintés, nyilvános szerkesztés, korlátozott (csak meghívottak), vagy meghívás e-mail címmel megtekintésre/szerkesztésre. Amit a szolgáltató nem enged, azt a felület jelzi. Küldés előtt mindig megerősítést kér a program.\n\nTITKOSÍTOTT MAPPA\nA titkosított mappa tartalma feltöltés előtt titkosítódik: a szolgáltató csak titkosított fájlokat és neveket lát. A jelszót senki nem tudja visszaállítani — őrizd biztonságos helyen (jelszókezelőben vagy felírva, nem a felhőben).\n\nHELYREÁLLÍTÁS ÚJ GÉPEN\n1. Telepítsd a ZsSyncet az új gépen.\n2. Csatlakoztasd ugyanazt az alapfiókot (pl. Google Drive) a varázslóval.\n3. Fiókok fül → Titkosított mappa hozzáadása: ugyanaz a felhőmappa-név (alapból ZsSyncVault) és ugyanaz a jelszó (és második jelszó, ha volt).\n4. A program jelzi, hogy a mappa nem üres — helyreállításkor folytasd. Rossz jelszónál hibát kapsz, fiók nem jön létre.\nA beállításaid és tokenjeid nem kellenek a helyreállításhoz: csak az alapfiók bejelentkezése és a titkosítási jelszó.\n\nCSATOLÁS ÉS KÖNYVJELZŐ\nA csatolt mappa az oldalsávban egyszer szerepel (Eszközök alatt, leválasztás gombbal). Ez nem könyvjelző: a csatolás élő kapcsolat a felhővel, a leválasztás megszünteti, a fájlok a felhőben maradnak.\n\nRENDSZERKÖVETELMÉNY\nA nagy Linux disztribúciók .deb csomaggal: Ubuntu 24.04 alapú vagy újabb rendszer (pl. Ubuntu, Linux Mint 22+, Kubuntu), 64 bites Intel/AMD (amd64) gép, elérhető python3-pyqt6 csomaggal. Régebbi rendszeren (pl. Linux Mint 21.3) ez nincs meg, ezért a ZsSync ott nem telepíthető.\n\nBIZTONSÁG\nNincs telemetria, adat csak a csatlakoztatott szolgáltató felé megy. A telepítő soha nem indít rendszerfrissítést. Először tesztfiókkal/tesztmappával próbáld ki.",
        "btn_pick_root": "Teljes gyökér",
        "btn_up_folder": "Feljebb",
        "err_trash_failed": "A kuka tartalmát nem sikerült lekérdezni. Ellenőrizd az internetkapcsolatot és a bejelentkezést, majd próbáld újra.",
        "trash_loading": "Kuka betöltése…",
        "activity_download": "letöltve: {path}",
        "activity_upload": "feltöltve: {path}",
        "activity_deleted": "törölve a felhőben: {path}",
        "activity_copied": "másolva a felhőbe: {path}",
        "activity_kind_mounted": "csatolva",
        "activity_kind_unmounted": "leválasztva",
        "activity_kind_account_connected": "fiók csatlakoztatva",
        "activity_kind_account_disconnected": "fiók leválasztva",
        "activity_kind_share_link": "megosztási link készült",
        "activity_kind_share_invite": "meghívás elküldve",
        "activity_kind_share_revoked": "megosztás visszavonva",
        "activity_kind_pinned": "kitűzve offline használatra",
        "activity_kind_freed": "hely felszabadítva",
        "activity_kind_sync": "szinkronizálva",
        "activity_kind_sync_folder_added": "szinkronmappa hozzáadva",
        "activity_kind_conflict_resolved": "ütközés feloldva",
        "activity_kind_backup_pruned": "régi mentések törölve",
        "activity_kind_backup_restored": "mentés visszaállítva",
        "activity_kind_lock_cleanup": "zárolási fájlok törölve a felhőből",
        "activity_kind_cache_cleared": "gyorsítótár ürítve",
                "activity_kind_trash_restored": "kukából visszaállítva",
        "activity_kind_version_restored": "korábbi verzió visszaállítva",
        "activity_kind_pin_refreshed": "kitűzött másolat frissítve",
        "activity_kind_pin_conflict": "kitűzött másolat ütközése (helyi módosítás védve)",
        "activity_kind_pin_cloud_deleted": "kitűzött fájl törölve a felhőből (helyi másolat megmaradt)",
        "set_update_check": "Frissítésjelzés (naponta legfeljebb egyszer)",
        "set_hint_update_check": "A ZsSync naponta legfeljebb egyszer megnézi a GitHubon, van-e újabb kiadás, és szól, ha van. Semmilyen adatot nem küld rólad, csak a legújabb verzió számát kéri le. Telepíteni csak akkor fog, ha te a Telepítés gombot választod.",
        "btn_check_update": "Frissítés keresése",
        "update_available": "Új ZsSync kiadás érhető el: {version} (a tied: {current}).",
        "update_open_release": "Kiadás megnyitása",
        "update_up_to_date": "A ZsSync naprakész ({version}).",
        "update_check_failed": "A frissítéskeresés nem sikerült (nincs net, vagy a GitHub nem válaszol). A program ettől még rendben működik.",
        "update_checking": "Frissítés keresése…",
        "update_install": "Telepítés",
        "update_not_now": "Most nem",
        "update_install_confirm": "Letöltöm és telepítem a ZsSync {version} kiadást. A csatolások leállnak, a rendszer jelszót kér a telepítéshez, utána a ZsSync újraindul. Folytassam?",
        "update_downloading": "Frissítés letöltése és ellenőrzése…",
        "update_install_failed": "A frissítés telepítése nem sikerült. A jelenlegi verzió változatlanul működik; részletek a naplóban.",
        "update_no_package": "Ehhez a kiadáshoz nem találtam telepíthető csomagot. A kiadás oldala megnyitható a böngészőben.",
        "update_installing": "Telepítés… a rendszer jelszót kérhet.",
        "set_pin_auto_refresh": "Kitűzött másolatok automatikus frissítése",
        "set_hint_pin_auto_refresh": "A kitűzött (offline) másolat követi a felhőbeli változást. Ha a helyi kitűzött másolatot te módosítottad, azt a program sosem írja felül csendben: ütközést jelez a Tevékenység fülön. Felhőből törölt fájl kitűzött másolata megmarad.",
        "btn_trash_versions": "Kuka és korábbi verziók",
        "trash_versions_title": "Kuka és korábbi verziók — {label}",
        "tab_trash": "Kuka",
        "tab_versions": "Korábbi verziók",
        "trash_empty": "A kuka üres.",
        "versions_pick_file": "Válaszd ki a fájlt, amelynek a korábbi verzióit nézed:",
        "versions_empty": "Ehhez a fájlhoz nincs korábbi verzió.",
        "btn_restore_selected": "Kijelölt visszaállítása",
        "restore_confirm_trash": "Visszaállítsam ezt a kukából?\n\n{name}\n\nAz eredeti helyére kerül vissza. Ha ott már van azonos nevű fájl, a program nem írja felül csendben, hanem szól.",
        "restore_confirm_version": "Visszaállítsam ezt a korábbi verziót?\n\n{name} — {when}\n\nÚj fájlként kerül vissza a jelenlegi mellé, a jelenlegi változat nem íródik felül.",
        "restore_done": "Visszaállítva: {name}",
        "restore_conflict": "Nem állítottam vissza: azonos nevű élő fájl már van a célhelyen ({name}). Nevezd át vagy mozgasd el azt, majd próbáld újra — semmit nem írtam felül.",
        "restore_unsupported": "Ennél a szolgáltatónál a kuka és a korábbi verziók a szolgáltató weboldalán érhetők el megbízhatóan. Megnyitom a weboldalt.",
        "restore_failed": "A visszaállítás nem sikerült. Ellenőrizd az internetkapcsolatot és a bejelentkezést, majd próbáld újra.",
        "versions_loading": "Betöltés…",
        "col_name": "Név",
        "col_size": "Méret",
        "col_modified": "Módosítva",
        "col_deleted": "Törölve",
        "wizard_google_steps_title": "Saját Google-kliens — lépésről lépésre",
        "wizard_google_why": "Miért kell saját kliens? A közös (rclone) Google-klienst a Google korlátozza, a bejelentkezés elakadhat. A saját klienseddel a saját fiókod kvótáját használod. Egyszer kell megcsinálni, kb. 10 perc, ingyenes. A Client ID és a titok (secret) csak ezen a gépen marad, a ZsSync csak általad olvasható beállításfájljában — sehova nem küldjük el.",
        "wizard_google_step1": "1. Hozz létre egy Google Cloud projektet (név pl. ZsSync), és válaszd ki.",
        "wizard_google_step2": "2. Engedélyezd a projektben a Google Drive API-t (Enable).",
        "wizard_google_step3": "3. OAuth consent screen: External, alkalmazásnév ZsSync, saját e-mailed, majd Publish app. Data Access: Manually add scopes, másold be a lenti scope-ot, Add to table → Update → Save. Ha indoklást kér, másold be a lenti indoklást.",
        "wizard_google_step4": "4. Credentials → Create credentials → OAuth client ID → Desktop app → név: ZsSync → Create. A megjelenő Client ID-t és titkot másold be ide lejjebb.",
        "wizard_google_step5": "5. Lépj tovább: a böngészőben jelentkezz be. „Nem ellenőrzött alkalmazás” figyelmeztetésnél: Advanced → Continue → Allow. Ez a saját alkalmazásod, ezért rendben van.",
        "btn_open_console_project": "Projekt létrehozása",
        "btn_open_console_api": "Drive API engedélyezése",
        "btn_open_console_consent": "OAuth consent / Data Access",
        "btn_open_console_credentials": "Desktop kliens létrehozása",
        "btn_copy_scope": "Scope másolása",
        "btn_copy_justification": "Indoklás másolása",
        "copied_to_clipboard": "Vágólapra másolva.",
        "err_client_id_format": "A Client ID formátuma nem stimmel. Google Desktop kliensnél így néz ki: számok-betűk.apps.googleusercontent.com. Ellenőrizd, hogy a teljes Client ID-t másoltad be, szóköz nélkül.",
        "err_client_secret_format": "A Client secret formátuma nem stimmel (túl rövid vagy szóköz van benne). Másold be újra a Google oldaláról, pontosan.",
        "btn_lock_cleanup": "Zárolási fájlok takarítása a felhőben",
        "lock_cleanup_none": "Nem találtam zárolási/ideiglenes fájlt a felhőben. Rendben van minden.",
        "lock_cleanup_confirm": "{count} zárolási/ideiglenes fájl van a felhőben (pl. LibreOffice .~lock fájlok). Ezek nem a dokumentumaid, csak nyitott fájlok jelzései. Töröljem őket a felhőből?\n\n{listing}",
        "lock_cleanup_done": "{count} zárolási fájl törölve a felhőből.",
        "btn_cache_details": "Gyorsítótár részletei",
        "btn_cache_clear": "Gyorsítótár ürítése",
        "cache_details_title": "Mi foglal helyet a gyorsítótárban?",
        "cache_details_body": "Gyorsítótár összesen: {total} (korlát: {limit}). Kitűzött offline másolatok: {pinned} (ezek nem törlődnek ürítéskor).\n\nLegnagyobb fájlok a gyorsítótárban:\n{listing}",
        "cache_details_empty": "A gyorsítótár üres.",
        "cache_clear_confirm": "Ürítsem a gyorsítótárat? A fájlok a felhőben megmaradnak, megnyitáskor újra letöltődnek. Kitűzött másolat nem törlődik. Csatolt fiók gyorsítótára nem üríthető — előbb válaszd le.",
        "cache_clear_done": "Gyorsítótár ürítve: {size} felszabadult.",
        "cache_clear_mounted": "A csatolt fiókok gyorsítótára nem üríthető csatolás közben. Válaszd le a fiókot, majd próbáld újra.",
        "err_cache_mounted": "A gyorsítótár csatolás közben nem üríthető. Válaszd le a fiókot, majd próbáld újra.",
        "err_cache_dirty": "A gyorsítótár nem üríthető: {count} fájl módosítása még nem töltődött fel a felhőbe, és az egyetlen példány itt van. Csatold a fiókot internetkapcsolattal, várd meg a feltöltést, majd próbáld újra.",
        "err_rclone_checksum": "A ZsSync becsomagolt rclone programja nem egyezik az ellenőrzött változattal (sérült vagy kicserélt fájl), ezért nem indítom el. Telepítsd újra a ZsSyncet (a beállításaid és bejelentkezéseid megmaradnak), majd indítsd újra.",
        "err_token_expired": "A bejelentkezési engedély (token) lejárt vagy visszavonták. Csatlakoztasd újra a fiókot, majd próbáld újra; automatikusan nem próbálkozom tovább. Részletek: {detail}",
        "err_instance_lock_failed": "A ZsSync példányzárát nem tudtam létrehozni, ezért biztonsági okból nem indulok el még egy példányban. Ellenőrizd, hogy a ZsSync adatkönyvtára írható-e, majd próbáld újra.",
        "warn_duplicate_mount": "Ugyanaz a felhőfiók többször is csatolva van ({detail}). A felesleges csatolást le kell választani, különben a két csatolás egymás ellen dolgozhat.",
        "warn_orphan_mount": "Árva csatolás maradt a gépen ({detail}): nincs hozzá tartozó futó ZsSync-példány. Leválasztás előtt ellenőrizd, hogy semmi nem ír bele.",
        "set_group_general": "Általános",
        "set_group_space": "Helyhasználat ezen a gépen",
        "set_group_sync": "Szinkronizálás és automatizmus",
        "set_group_safety": "Biztonság és mentések",
        "set_group_advanced": "Haladó",
        "set_hint_language": "A felület nyelve. A „Rendszer nyelve” a rendszer nyelvét követi.",
        "set_hint_cache_gb": "Ennyi helyet használhat legfeljebb a letöltött fájlok gyorsítótára ezen a gépen, az összes fiókra együtt. Ha betelik, a legrégebbi, nem kitűzött fájlok kikerülnek belőle (a felhőben megmaradnak).",
        "set_hint_cache_age": "A nem használt letöltött fájlok ennyi idő után törlődnek a gépről. 720 óra = 30 nap. A felhőben minden megmarad.",
        "set_hint_poll": "Ilyen gyakran ellenőrzi a program, változott-e valami a felhőben. Kisebb érték: frissebb lista, kicsit több hálózati forgalom.",
        "set_hint_bwlimit": "Letöltési/feltöltési sebességkorlát. 0 = korlátlan, a hálózatod sebességével megy.",
        "set_hint_auto_sync": "A szinkronmappák maguktól, kérdezés nélkül szinkronizálnak. Az első szinkron mindig előnézettel és jóváhagyással indul.",
        "set_hint_auto_sync_interval": "Az automatikus szinkron legalább ilyen gyakran lefut, ha van változás.",
        "set_hint_auto_mount": "Induláskor újra csatolja azokat a fiókokat, amelyek kilépéskor csatolva voltak.",
        "set_hint_battery": "Alacsony akkumulátornál töltő nélkül szünetel az automatikus munka. Kézzel indított műveletet sosem blokkol.",
        "set_hint_max_delete": "Ha egy szinkron ennél nagyobb arányban törölne fájlokat, előbb előnézetet mutat és jóváhagyást kér. Védelem véletlen tömeges törlés ellen.",
        "set_hint_backup_keep": "Törléskor/felülíráskor ennyi korábbi változat marad meg helyben visszaállíthatónak.",
        "set_hint_backup_age": "A helyi biztonsági másolatok ennyi nap után törlődhetnek.",
        "set_hint_autostart": "Bejelentkezéskor a ZsSync magától elindul a tálcára, és csatolja a fiókokat.",
        "set_hint_notifications": "Asztali értesítés hibáról és ütközésről, a ZsSync saját ikonjával.",
        "set_thumbnail_title": "Előnézeti képek a fájlkezelőben",
        "set_thumbnail_current": "A Nemo jelenlegi beállítása: {pref}. Ha az előnézeti képek mindenhol be vannak kapcsolva, a felhőmappa megnyitásakor a képek letöltődhetnek — ez lassít és helyet foglal.",
        "set_thumbnail_per_folder": "Nemo átállítása „mappánként” módra (ajánlott)",
        "set_thumbnail_done": "Kész: a ZsSync felhőmappáiban ki vannak kapcsolva az előnézeti képek, így belépéskor nem töltődik le teljes fájl. A saját mappáidban továbbra is működnek.",
        "set_thumbnail_failed": "A Nemo beállítását nem sikerült átállítani. Kézzel: Nemo → Szerkesztés → Beállítások → Előnézet → előnézeti képek csak helyi fájlokra, és az „Előnézet láthatóságának öröklése” bekapcsolása; a felhőmappában a lista nézet a biztonságos.",
        "thumb_pref_always": "mindig",
        "thumb_pref_local-only": "csak helyi fájlokra",
        "thumb_pref_never": "soha",
        "thumb_pref_per-folder": "mappánként (ez a jó)",
        "thumb_pref_inherit": "öröklött mappánkénti tiltás (ez a jó)",
        "thumb_pref_unknown": "ismeretlen",
    },
    "en": {
        "app_name": "ZsSync",
        "window_title": "ZsSync",
        "status_label": "Status:",
        "state_not_connected": "Not connected",
        "state_connected": "Connected, not mounted",
        "state_mounted": "Mounted – files are available in the file manager",
        "state_stale": "The mount is stuck – it needs to be unmounted",
        "state_mounting": "Mounting…",
        "state_unmounting": "Unmounting…",
        "state_connecting": "Signing in in the browser…",
        "btn_connect": "Connect Google Drive",
        "btn_disconnect": "Disconnect account",
        "btn_mount": "Start mount",
        "btn_unmount": "Stop mount",
        "btn_open_folder": "Open folder",
        "btn_settings": "Settings",
        "btn_save": "Save",
        "btn_cancel": "Cancel",
        "btn_close": "Close",
        "btn_quit": "Quit",
        "btn_show": "Open",
        "btn_next": "Next",
        "btn_back": "Back",
        "btn_finish": "Finish",
        "tray_tooltip": "ZsSync",
        "mount_point_label": "Mount folder:",
        "cache_label": "Cache on this computer:",
        "settings_title": "ZsSync – Settings",
        "set_language": "Language:",
        "lang_auto": "System language",
        "lang_hu": "Magyar",
        "lang_en": "English",
        "set_cache_gb": "Space limit on this computer (GB):",
        "set_cache_age": "Cache lifetime (hours):",
        "set_poll": "Check the cloud every (minutes):",
        "set_bwlimit": "Bandwidth limit (MB/s, 0 = unlimited):",
        "set_autostart": "Start automatically at login",
        "settings_saved": "Settings saved. Mount settings take effect at the next mount.",
        "wizard_title": "ZsSync – Connect an account",
        "wizard_intro": "Sign-in happens in the browser, on Google's own page. ZsSync never sees or stores your password.",
        "wizard_client_id": "Your own OAuth client_id (optional):",
        "wizard_client_secret": "Your own OAuth client_secret (optional):",
        "wizard_client_hint": "Google is retiring / heavily rate-limiting rclone's shared client_id, so using your own is recommended. Left empty, the program tries the shared one. The secret goes only into ZsSync's own owner-only config file, never into a log.",
        "wizard_start": "Start sign-in in the browser",
        "wizard_waiting": "Waiting for the browser sign-in… When you finish in the browser, this window moves on by itself.",
        "wizard_client_own": "Sign-in will use your own OAuth client.",
        "wizard_client_shared": "Sign-in will use rclone's shared OAuth client (the fields are empty). Google rate-limits the shared client, so your own client is recommended.",
        "wizard_done": "The account is connected. Your files are available in the file manager sidebar and download only when opened.",
        "disconnect_confirm_title": "Disconnect account",
        "disconnect_confirm": "Disconnect this account? The mount will stop and the sign-in data will be deleted from this computer. Files in the cloud stay untouched.",
        "quit_confirm_title": "Quit",
        "quit_confirm_mounted": "An account is mounted. Unmount the mounts when quitting? If not, the folder stays available and ZsSync will recognise it at the next start.",
        "err_title": "Error",
        "err_rclone_missing": "ZsSync's own bundled rclone program was not found or is not executable, so cloud operations cannot start. Reinstall ZsSync (your settings and sign-ins are kept), then restart it.",
        "err_rclone_too_old": "The rclone that was found is too old ({version}; at least {required} is required), so ZsSync will not use it: the program cannot follow an old rclone's sign-in question sequence. Reinstall ZsSync, which contains its own verified rclone.",
        "btn_details": "Details",
        "details_title": "Error details",
        "err_fusermount_missing": "The fusermount program was not found, so the mount cannot be handled safely. Install the fuse3 package, then restart ZsSync.",
        "err_mount_point_busy": "The mount folder ({path}) is not empty, so ZsSync will not mount over it and hide anything. Empty or rename the folder, then try again.",
        "err_already_mounted": "This account is already mounted; not mounting it twice.",
        "err_not_mounted": "This account is not mounted.",
        "err_mount_failed": "Mounting failed. Check your internet connection and sign-in, then try again. Details in the log: {log}",
        "err_unmount_failed": "Unmounting failed; a program is probably still using the folder. Close programs using the folder, then try again.",
        "err_unmount_busy_force": "Unmounting still failed. A forced unmount is safe only if nothing is writing to the folder. Continue?",
        "err_connect_failed": "Sign-in failed. Check your internet connection and that you completed the provider sign-in in the browser, then try again.",
        "err_connect_timeout": "Sign-in took too long, so I stopped it. Try again and finish the sign-in in the browser.",
        "err_client_pair": "client_id and client_secret can only be given together: fill in both, or leave both empty.",
        "err_settings_invalid": "Invalid setting: {detail}",
        "err_generic": "An unexpected error happened. Try again; if it repeats, Details shows the exact reason.",
        "warn_thumbnails": "Note: Nemo thumbnails may trigger downloads in the cloud folder, because the per-folder opt-out only applies when Nemo's global setting is also “per folder”. ZsSync does not rewrite your global setting. Until this is settled, list view is the safe choice in the cloud folder.",
        "info_no_download": "Files download only when opened; listing the folder downloads nothing by itself.",
        "already_running": "ZsSync is already running; I brought its window to the front.",
        "autostart_comment": "ZsSync cloud sync (files on demand)",
        "window_title2": "ZsSync",
        "autostart_comment2": "ZsSync cloud sync (files on demand)",
        "tab_accounts": "Accounts",
        "tab_sync_folders": "Sync folders",
        "tab_activity": "Activity",
        "tab_conflicts": "Conflicts",
        "btn_add_account": "Add account",
        "btn_remove_account": "Remove account",
        "btn_add_sync_folder": "Add sync folder",
        "btn_sync_now": "Sync now",
        "btn_preview": "Preview",
        "btn_approve_sync": "I approve, start the sync",
        "btn_pin": "Always keep on this device",
        "btn_free_space": "Free up space",
        "btn_share_link": "Copy share link",
        "btn_open_web": "Open on the provider's website",
        "btn_refresh": "Refresh",
        "btn_resolve_keep_original": "Keep the original",
        "btn_resolve_keep_conflict": "Keep the conflict copy",
        "btn_restore": "Restore",
        "btn_add_crypt": "Add encrypted folder",
        "btn_wizard": "Start wizard",
        "btn_trash": "Trash",
        "trash_title": "Trash",
        "backup_title": "Backups",
        "provider_label": "Provider:",
        "account_label_label": "Account name:",
        "mount_point_label2": "Mount folder:",
        "storage_label": "Storage:",
        "storage_used_free": "{used} / {total}, free: {free}",
        "storage_unknown": "Storage data unavailable",
        "sync_folder_local": "Local folder:",
        "sync_folder_remote": "Remote folder:",
        "sync_folder_last": "Last sync: {when}",
        "sync_folder_never": "Not synced yet",
        "activity_empty": "No activity recorded yet.",
        "conflicts_empty": "No unresolved conflicts. All good.",
        "conflict_item": "{original} ↔ {conflict}",
        "wizard_provider_title": "Choose a provider",
        "wizard_provider_intro": "Choose which cloud provider you want to use. You can add more accounts later.",
        "wizard_credentials_title": "Sign-in",
        "wizard_done_title": "Done",
        "wizard_first_intro": "Welcome to ZsSync! Your cloud files appear in the file manager and download only when opened – nothing downloads to your computer on its own.",
        "mega_user": "MEGA e-mail address:",
        "mega_password": "MEGA password:",
        "mega_2fa": "Two-factor code (if any):",
        "mega_hint": "MEGA sign-in needs your password; it goes only into rclone's own owner-only config file in obscured form, never into a log.",
        "onedrive_hint": "Sign-in happens in the browser, on Microsoft's own page. ZsSync never sees your password.",
        "box_hint": "Sign-in happens in the browser, on Box's own page. ZsSync never sees your password.",
        "crypt_title": "Encrypted folder",
        "crypt_warning": "Warning: nobody can recover the encrypted folder's password. If you forget it, the files inside become permanently inaccessible. Write the password down somewhere safe!",
        "crypt_password": "Encryption password (at least 8 characters):",
        "crypt_password2": "Second password (optional, salt):",
        "crypt_confirm_checkbox": "I understand: if I forget the password, my data cannot be recovered.",
        "crypt_vault_path": "Folder name in the cloud:",
        "crypt_base_account": "Store it in account:",
        "pin_done": "Pinned, available offline: {path}",
        "free_done": "Space freed: {path}",
        "share_copied": "The share link is on the clipboard.",
        "share_not_copied": "The link could not be copied to the clipboard (xclip/wl-copy missing); copy the line above.",
        "share_link_label": "Choose the file or folder you want a sharing link for.",
        "notifications_label": "Notify about errors and conflicts",
        "excludes_label": "Exclude rules (one pattern per line):",
        "excludes_hint": "Files and folders listed here are not synced (e.g. node_modules, temporary files).",
        "err_first_sync_approval": "Before the first sync, look at the preview and approve what will happen. Without approval ZsSync will not start the first sync.",
        "err_share_unsupported": "Creating a share link from ZsSync is not supported for this provider; use the provider's website.",
        "err_trash_unsupported": "Listing the trash from ZsSync is not supported for this provider; use the provider's website.",
        "err_crypt_confirm": "To create the encrypted folder, first confirm that you understand: with a forgotten password the data cannot be recovered.",
        "err_crypt_password_short": "The encryption password must be at least 8 characters.",
        "err_account_exists": "An account or mount folder with this name already exists. Choose another name.",
        "err_account_not_found": "The account was not found.",
        "err_sync_folder_overlap": "This folder overlaps an existing sync folder, so it cannot be added.",
        "err_sync_folder_inside_mount": "A sync folder cannot be inside a cloud mount folder. Choose a folder on this computer, outside any mount.",
        "err_sync_failed": "Sync failed. Check your internet connection, then try again. Details: {detail}",
        "err_pin_failed": "Pinning failed. Check your internet connection, then try again.",
        "err_unknown_path": "This path does not belong to any ZsSync account or sync folder: {path}",
        "err_provider_unsupported": "This provider cannot be added this way.",
        "err_nas_fields": "Fill in the NAS address, user name and password, and check the address format. WebDAV needs a full http(s) address; SMB/SFTP a host name or IP address (a port is allowed). The folder is optional but must not contain a “..” part.",
        "err_share_failed": "Creating the share link failed. Try again, or use the provider's website.",
        "err_unknown_action": "Unknown action: {action}",
        "info_pinned_offline": "Pinned files live in a separate owner-only folder on this computer, so they are available without internet. Removing the account does not delete pinned copies.",
        "info_versions_web": "Restoring earlier versions is available on the provider's website; ZsSync's own backups can be restored locally.",
        "info_trash_web": "Restoring from the cloud trash is available on the provider's website.",
        "info_sync_folder_only": "Sync can only be started for a sync folder; the mounted cloud folder refreshes on its own.",
        "nemo_action_pin": "Always keep on this device (ZsSync)",
        "nemo_action_free": "Free up space (ZsSync)",
        "nemo_action_sync": "Sync now (ZsSync)",
        "nemo_action_share": "Copy share link (ZsSync)",
        "nemo_action_unshare": "Revoke sharing (ZsSync)",
        "nemo_comment_pin": "Download and pin the selected file or folder for offline use",
        "nemo_comment_free": "Delete the pinned copy; the file stays in the cloud only",
        "nemo_comment_sync": "Sync the sync folder both ways right now",
        "nemo_comment_share": "Create a public share link for the selected file or folder (asks for confirmation first)",
        "nemo_comment_unshare": "Revoke public sharing; the previously shared link stops working",
        "notify_error_title": "ZsSync: an error happened",
        "notify_conflict_title": "ZsSync: sync conflict",
        "notify_conflict_body": "{count} file(s) changed on both sides. Decide on ZsSync's Conflicts tab which version stays; neither is lost.",
        "state_syncing": "Syncing…",
        "first_sync_preview_title": "First sync preview",
        "first_sync_preview_intro": "This is what will happen during the first sync. Nothing is deleted permanently: deleted files go to a backup. If it looks right, approve it.",
        "err_sync_folder_forbidden": "This folder cannot be synced for safety reasons ({reason}): {path}. Choose a separate folder that does not contain sign-in data, a mount, or system files.",
        "err_sync_folder_symlink": "A sync folder cannot be a symbolic link and must not point into a mount: {path}. Choose a real local folder.",
        "err_sync_folder_remote_overlap": "This remote folder overlaps an existing sync folder, so it cannot be added.",
        "err_preview_failed": "The preview failed, so it cannot be approved. Check the connection, then make a new preview. Details: {detail}",
        "err_preview_stale": "The local or cloud state changed since the preview, so the approval is no longer valid. Make a new preview and approve that one.",
        "err_preview_required": "This needs a successful preview and its explicit approval first. Without approval ZsSync will not start it.",
        "err_remote_exists": "An rclone remote with this name already exists, so ZsSync will not overwrite or delete it. If it is a leftover from an earlier ZsSync account, sort it out or remove it manually first.",
        "err_connect_validation": "Sign-in was created, but verifying the account failed (wrong password, expired permission, or a network error). No account was created; check the details, then try again.",
        "err_disconnect_failed": "Disconnecting the account did not fully succeed: the sign-in data is still on this computer, so I do not mark the account as disconnected. Try again; if it remains, the log helps.",
        "err_orphan_remote": "An orphan rclone remote remains on this computer ({remote}) with no ZsSync account. ZsSync does not delete it on its own; it can only be removed with explicit approval.",
        "err_mount_timeout": "Mounting timed out and I stopped the background process too. Check your internet connection, then try again.",
        "err_crypt_base_in_use": "This account is the base of an encrypted folder ({label}), so it cannot be removed before removing the encrypted folder first.",
        "err_crypt_vault_not_empty": "The chosen cloud folder is not empty, so an encrypted folder cannot be created over it without confirmation. Choose an empty or new folder name so existing files do not mix with encrypted content.",
        "err_crypt_vault_exists": "An encrypted folder already uses this account and folder, so I will not create another one in the same place.",
        "err_drive_not_confirmed": "You did not confirm the selected OneDrive drive, so the account was not created.",
        "onedrive_drive_info": "OneDrive drive: {name} ({email})",
        "err_cloud_full": "The cloud storage is full or a quota limit was hit. Free up space with the provider, then try again. Details: {detail}",
        "err_auth_expired": "The sign-in has expired or is invalid. Connect the account again, then try again. Details: {detail}",
        "err_network": "A network error happened. Check your internet connection; ZsSync does not spin retries on its own. Details: {detail}",
        "err_disk_full": "The local disk is full, so the operation did not finish. Free up space, then try again. Details: {detail}",
        "err_resync_needed": "The sync state needs recovery (for example after an interruption or a folder becoming empty). A preview is made first, and recovery starts only after approval.",
        "err_local_empty": "The local sync folder became empty while the cloud still has files. For safety I do not start this on my own: check the preview to see what would happen.",
        "err_remote_empty": "The cloud sync folder became empty while local files still exist. For safety I do not start this on my own: check the preview to see what would happen.",
        "err_max_delete": "The sync would delete too many files ({count} deletions), so I stopped. Check the preview; mass deletion needs explicit approval, and deleted files go to a backup.",
        "err_filename_traps": "There is a filename conflict or an unsafe filename in the folder (for example a symbolic link, a case-only or accent-form conflict, or a trailing space): {detail}. Rename the affected files, then make a new preview.",
        "err_pin_partial": "Pinning only partly finished, so I do not mark it as available offline. Check the connection and free space, then try again.",
        "err_free_failed": "Freeing space did not fully succeed, so I do not mark the pin as removed. Try again.",
        "err_state_corrupt_salvaged": "A ZsSync state file was corrupt; I kept the entries that could be saved and set the original aside for inspection.",
        "err_invalid_state": "ZsSync state data contains an invalid or tampered entry, so I skipped that entry for safety.",
        "info_cache_limit_global": "The space limit applies to all accounts' caches together; pinned copies count separately, not towards the cache limit.",
        "info_pinned_separate": "Pinned copies: {size} (separate, on top of the cache limit). Cache total: {cache} / {limit}.",
        "warn_interrupted_sync": "The previous sync was interrupted, so the state is not considered finished. After a preview and approval, recovery can start.",
        "err_backup_prune": "Pruning old backups did not fully succeed; I did not touch the newest backup.",
        "set_auto_sync": "Automatic sync",
        "set_auto_sync_interval": "Automatic sync interval (minutes):",
        "set_auto_mount": "Automatically remount previously mounted accounts at startup",
        "set_battery_pause": "Pause automatic actions on low battery",
        "set_battery_threshold": "Battery threshold (%):",
        "set_max_delete_percent": "Mass-deletion approval threshold (%):",
        "set_backup_keep_versions": "Backup versions to keep:",
        "set_backup_max_age_days": "Keep backups for (days):",
        "excludes_mandatory_hint": "Exclusions for secret files (.env, *.key, *.pem, id_rsa*, .ssh/**, rclone.conf, etc.) are mandatory: they apply even if you delete them here.",
        "excludes_apply_existing": "The exclusion rules changed. Apply the new rules to existing sync folders too? If not, they keep their own old rules and the new ones only apply to new folders.",
        "excludes_apply_title": "Effect of exclusions",
        "btn_orphan_remotes": "Orphan remotes",
        "btn_unshare": "Revoke sharing",
        "btn_cancel_connect": "Cancel connecting",
        "btn_preview_now": "Preview now",
        "btn_later": "Later",
        "orphan_title": "Orphan rclone remotes",
        "orphan_intro": "These remotes have no ZsSync account, but may contain sign-in data (a token). ZsSync never deletes them on its own.",
        "orphan_empty": "No orphan remotes.",
        "orphan_delete_confirm": "Delete this orphan remote: {remote}? The sign-in data stored in it will be permanently deleted from this computer. Files in the cloud stay untouched.",
        "orphan_deleted": "Orphan remote deleted: {remote}",
        "share_public_confirm": "The sharing link will be public: anyone who gets the link can access this without signing in: {path}. Continue?",
        "share_root_confirm": "Warning: you are sharing the account's entire root publicly, including every file. Are you sure?",
        "share_root_label": "(the account's entire root)",
        "unshare_confirm": "Revoke public sharing for: {path}? The previously shared link will stop working (if the provider supports revoking).",
        "unshare_done": "Sharing revoked: {path}",
        "share_public_warning": "Warning: this link is public; anyone can access it without signing in. Revoke it with ZsSync's “Revoke sharing” button or on the provider's website.",
        "share_cancelled": "You cancelled sharing; no public link was created.",
        "share_notify_title": "ZsSync: public sharing link created",
        "share_copied_notify": "The link is on the clipboard. Anyone can access it without signing in. Revoke: right-click → ZsSync: Revoke sharing, or in the ZsSync window.",
        "share_not_copied_notify": "The link could not be copied to the clipboard (xclip/wl-copy missing). Anyone can access it without signing in. Revoke: right-click → ZsSync: Revoke sharing, or in the ZsSync window.",
        "err_operation_busy": "This operation is already running in another ZsSync window or instance, so I will not start it again. Wait for it to finish, or quit the other instance (tray icon → Quit) and try again.",
        "err_connect_cancelled": "You cancelled connecting. No half-created account remains; you can change the details and try again.",
        "state_unknown": "Checking state…",
        "state_error": "Error: {detail}",
        "sync_state_error": "Last sync: error",
        "sync_state_conflict": "Last sync: a conflict is waiting for a decision",
        "sync_state_ok": "Last sync: OK",
        "sync_needs_preview": "Preview and approval required (first/recovery sync).",
        "preview_counts": "Changes: {total} (copy: {copy}, update: {update}, delete: {delete}, move: {move}, other: {other})",
        "preview_issues": "Warnings and problems:",
        "preview_failed_no_approve": "The preview failed, so it cannot be approved. Fix the problem, then make a new preview.",
        "preview_empty_side_local": "The local folder became empty while the cloud still has files.",
        "preview_empty_side_remote": "The cloud folder became empty while local files still exist.",
        "preview_recovery": "Recovery sync: it can start after preview and approval.",
        "change_copy": "Copy: {path}",
        "change_delete": "Delete (moved to backup): {path}",
        "change_update": "Update: {path}",
        "change_move": "Move: {path}",
        "change_other": "Other: {path}",
        "warn_open_files": "Files open for writing in the sync folder: {files}. Close them before syncing, otherwise an unfinished version may be uploaded.",
        "warn_sleep_watch_off": "Warning: sleep protection is not active ({reason}). Quit ZsSync before sleeping, or the mounts can prevent sleep and drain the battery.",
        "warn_battery_low": "Low battery ({percent}%) and not charging: automatic sync and remounting are paused. They resume on their own when plugged in.",
        "info_battery_resumed": "Battery is fine; automatic actions resume.",
        "warn_network_offline": "No network: automatic actions are waiting. They resume on their own when the network returns, without spinning.",
        "info_network_back": "The network is back; automatic actions resume.",
        "auto_mount_failed": "These accounts could not be remounted automatically: {labels}. Check the connection and sign-in, then mount them manually.",
        "auto_sync_failed": "Automatic sync failed ({folder}): {detail} Retrying later with increasing delay.",
        "interrupted_offer": "Interrupted sync folder needing recovery: {folder}. Make a preview for recovery? Nothing starts without approval.",
        "interrupted_title": "Interrupted sync",
        "emblem_unavailable": "Status emblems cannot be placed (the gio program is missing or failed); files are still available.",
        "warn_thumbnails_unknown": "Nemo's thumbnail setting could not be checked. In the cloud folder, thumbnails may trigger downloads, so list view is the safe choice. ZsSync itself downloads nothing for previews.",
        "close_no_tray": "No system tray is available, so closing the window would also quit ZsSync (mounts stay). Quit?",
        "quit_workers_running": "An operation is running. Quitting may interrupt it; for sync, recovery with a preview is offered at next start. Quit anyway?",
        "quit_unmounting": "Unmounting…",
        "crypt_vault_not_empty_confirm": "The chosen cloud folder ({vault}) is not empty. If this is your existing encrypted folder (recovery / new computer), continue with the same password — a wrong password is refused. If it is not yours or holds unencrypted content, the existing files stay next to the encrypted content and will not show properly in ZsSync's encrypted view. Continue?",
        "onedrive_confirm": "The program selected this OneDrive drive: {name} ({email}). Is this your account? If not, choose “No”: no account is created and the half-made remote is deleted.",
        "onedrive_confirm_unknown": "The OneDrive drive name/e-mail could not be read. Check in the browser that you signed in with the right Microsoft account. Continue with this account?",
        "wizard_intro_drive": "Sign-in happens in the browser, on Google's own page. ZsSync never sees or stores your password.",
        "wizard_intro_onedrive": "Sign-in happens in the browser, on Microsoft's own page. ZsSync never sees or stores your password. After sign-in we ask you to confirm the selected drive.",
        "wizard_intro_box": "Sign-in happens in the browser, on Box's own page. ZsSync never sees or stores your password.",
        "wizard_waiting_mega": "Connecting to MEGA with the details you gave…",
        "wizard_done_generic": "Account connected: {label}. Files are available in the file manager sidebar and download only when opened.",
        "free_cache_pending": "Pinned copy deleted. While mounted, rclone manages the cached copy, so it empties on its own according to the space limit: {path}",
        "pin_state_partial": "Pinning is partial: {path} is not considered available offline.",
        "pin_state_missing": "The pinned copy is missing: {path}",
        "backup_version_label": "Version: {version}",
        "restore_confirm": "Restore this backup: {path} ({version})? The current file first moves to a backup; it is not deleted.",
        "storage_report_label": "Space used on this computer:",
        "autostart_system_off": "You turned automatic start off in the system; ZsSync respects that and does not turn it back on by itself. You can turn it back on here.",
        "background_no_tray": "Background start without a tray cannot stay invisible, so the window stays visible.",

        "tab_files": "Files",
        "files_account": "Account:",
        "files_intro": "Contents of the mounted folder. This list reads names only and downloads no whole file; a file downloads only when opened. On Google Drive and OneDrive the small preview image comes from the provider (a few KB), not from the whole file.",
        "files_not_mounted": "This account is not mounted. Mount it on the Accounts tab and its contents will appear here.",
        "files_empty": "The folder is empty.",
        "files_last_sync": "Last sync/refresh: {when}",
        "files_next_sync": "Next automatic sync: {when}",
        "files_next_unknown": "Next automatic sync: not scheduled (automatic sync is off or there is no sync folder)",
        "files_cloud_check": "Cloud changes are checked every {minutes} minutes",
        "files_never": "never yet",
        "btn_yes": "Yes", "btn_no": "No",
        "files_col_name": "Name", "files_col_size": "Size",
        "files_col_modified": "Modified", "files_col_state": "State",
        "files_state_cloud": "☁ Cloud only",
        "files_state_cached": "✓ On this computer",
        "files_state_folder": "Folder",
        "files_search": "Search in this folder…",
        "files_up": "⬆ Up", "files_home": "Root",
        "files_path_root": "Root",
        "files_refreshing": "Refreshing…",
        "files_refreshed": "Refreshed: {when} ({count} items)",
        "files_refresh_failed": "Refresh failed. Check that the account is mounted.",
        "files_syncing": "Sync / cloud check in progress…",
        "files_sync_done": "Done: cloud state checked, list refreshed ({when}).",
        "files_sync_no_folder": "This account has no sync folder; the mounted folder is always live, and the cloud check + list refresh are done ({when}).",
        "files_opened": "Opened in the file manager: {path}",
        "files_open_failed": "The file manager could not be opened.",
        "files_cloud_check_fast": "Cloud changes are checked every {seconds} seconds (web edits/deletes arrive quickly)",
        "thumb_fix_title": "Thumbnails trigger downloads",
        "thumb_fix_text": "Nemo thumbnails download the whole file (video, PDF, photo) in the cloud folder as soon as you enter it. One click sets Nemo so no thumbnails are made in ZsSync cloud folders (per-folder mode or inherited per-folder opt-out, depending on your Nemo version). Thumbnails keep working in your own folders. Switch it now?",
        "thumb_fix_yes": "Yes, switch it",
        "thumb_fix_no": "Not now",
        "warn_thumbnails": "Note: Nemo thumbnails may download whole files in the cloud folder. In Settings → Thumbnails one click sets Nemo so no thumbnails are made in cloud folders; they keep working in your own folders.",
        "btn_open_in_files": "Open in file manager",
        "share_pick_title": "Sharing link — choose a file",
        "unshare_pick_title": "Revoke sharing — choose a file",
        "unshare_link_label": "Choose the file or folder whose public sharing you want to revoke.",
        "share_pick_hint": "Click a file or folder, then OK. Double-click a folder to enter it. “Entire root” means every file in the account.",
        "share_options_title": "Sharing settings",
        "share_options_intro": "You are sharing: {path}",
        "share_mode_public_view": "Public link — view only (anyone with the link can open it)",
        "share_mode_public_edit": "Public link — can edit too (anyone with the link can change it)",
        "share_mode_restricted": "Restricted link — only invited people can open it (no public access)",
        "share_mode_invite": "Invite by e-mail address",
        "share_invite_email": "Invitee e-mail address:",
        "share_invite_role_view": "Can view only",
        "share_invite_role_edit": "Can edit too",
        "share_invite_note": "The provider sends the invitee a notification e-mail. The invitation is sent only after the next confirmation.",
        "share_capability_drive": "Google Drive: public view/edit links, restricted links and e-mail invitations are all available.",
        "share_capability_onedrive": "OneDrive: public view/edit links and e-mail invitations are available. A restricted link may only work with a work/school account; a personal account may be refused by the provider.",
        "share_capability_box": "Box: a public view link and e-mail invitations (view/edit) are available. Box does not allow a public edit link; invite by e-mail for editing.",
        "share_capability_unsupported": "For this provider ZsSync cannot set permissions or invite by e-mail; use the provider's website.",
        "share_confirm_link": "Share this: {path}\nPermission: {mode}\nContinue?",
        "share_confirm_invite": "Invite: {email}\nTo: {path}\nPermission: {role}\nThe invitation is sent by e-mail. Continue?",
        "share_invite_done": "Invitation sent: {email}",
        "share_restricted_warning": "This is a restricted link: only people you invited can open it. It will not open for anyone else, even signed in.",
        "share_edit_warning": "Warning: anyone with this link can also edit the file/folder, without signing in.",
        "share_creating": "Creating sharing…",
        "btn_share_create": "Create link",
        "btn_share_invite": "Send invitation",
        "err_share_email_invalid": "Invalid e-mail address. Check it and try again.",
        "err_share_mode_unsupported": "This provider does not allow that sharing permission from ZsSync. Choose another one, or use the provider's website.",
        "err_share_api_failed": "Sharing failed: {detail}",
        "err_crypt_wrong_password": "The encrypted folder cannot be opened with this password: the existing contents cannot be decrypted. Check the password (and the second password, if there was one) and try again. No account was created and nothing changed in the cloud.",
        "crypt_recovery_hint": "On a new computer / for recovery: first connect the same base account, then enter the same cloud folder name and the same password here (and the second password, if there was one). The program asks whether to continue with the non-empty folder — for recovery, say yes. A wrong password is refused.",
        "btn_help": "Help",
        "btn_oauth_guide": "Set up your own Google client step by step",
        "oauth_guide_title": "Set up your own Google OAuth client",
        "oauth_guide_body": "YOUR OWN GOOGLE OAUTH CLIENT, STEP BY STEP\nWhy? Google is retiring and heavily rate-limiting the shared Google client of ZsSync's engine, rclone: sign-in can fail with “403 rate_limit_exceeded”. With your own client you use your own Google account's quota — the reliable path. One-time setup, about 10 minutes, free. The Client ID and Client secret are stored only on your computer, in ZsSync's own owner-only config file.\n\n1. Open Google Cloud Console: console.cloud.google.com — sign in with the Google account whose Drive you want to use.\n2. At the top, in the project picker, create a new project (New Project), name it (e.g. ZsSync), and select it.\n3. Enable the Drive API: APIs & Services → Library → search: Google Drive API → Enable.\n4. OAuth consent screen: APIs & Services → OAuth consent screen. User type: External. App name: ZsSync. User support email: your own e-mail. Developer contact email: your own e-mail too. Save.\n5. Data Access page: Add or remove scopes → at the bottom: Manually add scopes → enter exactly: https://www.googleapis.com/auth/drive → Add to table → Update → Save. (This grants full Drive access, which sync needs; the own-files-only drive.file scope is not enough.)\n6. If Google asks for a justification, enter: “Drive sync client for my own Google Drive files on my Linux computer.”\n7. Publish the app: OAuth consent screen → Publish app → confirm. This stops the sign-in expiring every 7 days. Google verification is not required for your own use; without it a warning appears at sign-in, see step 10.\n8. Create the client: APIs & Services → Credentials → Create credentials → OAuth client ID → Application type: Desktop app → name: ZsSync → Create.\n9. Copy the Client ID and Client secret shown into the ZsSync wizard (Google Drive page, Your own OAuth client_id / client_secret fields), then continue to sign-in.\n10. Sign in in the browser and allow access. If “Google hasn't verified this app” appears: Advanced → Continue / Go to ZsSync (unsafe) → Allow. This is because it is your own unverified app — ZsSync on your own computer gets access to your own Drive.\nTip: keep the Client ID/secret pair (e.g. in a password manager); on a new computer you enter the same pair in the wizard, no need to create a new one.",
        "btn_about": "About",
        "help_title": "ZsSync help",
        "about_title": "About — ZsSync",
        "about_description": "Cloud sync for the major Linux distributions: Google Drive, OneDrive, MEGA, Box and your own NAS in the file manager (Nemo, Nautilus, Dolphin), files download only when opened. Hungarian/English interface, no telemetry.",
        "about_version": "Version: {version}",
        "about_rclone": "rclone {version}",
        "about_license": "Licence: MIT. Created by Zsolt Tari.",
        "help_body": "WHAT IS THIS?\nZsSync mounts your cloud folders (Google Drive, OneDrive, MEGA, Box) in the file manager. Files download only when opened, not when listed — fast, and uses little space.\n\nMAIN FEATURES\n• Accounts tab: add an account with the wizard, mount/unmount, sharing, trash.\n• Files tab: mounted folder contents, last and next sync times, Sync now button.\n• Sync folders tab: two-way sync of a local folder with preview and approval; conflicts become copies, nothing is silently lost.\n• Activity tab: what downloaded/uploaded, what happened, conflict handling.\n• Right-click in the file manager: always keep on this device (pin for offline use), free up space, sync now, share link, revoke sharing.\n• Status emblems in Nemo and Nautilus: green tick = also on this computer, cloud = cloud only, arrows = syncing, red = error/conflict. In Dolphin the right-click menu and sidebar work.\n\nSHARING\nPick a file, then a permission: public view, public edit, restricted (invited people only), or invite by e-mail address to view/edit. Whatever the provider does not allow is stated in the dialog. The program always asks for confirmation before sending.\n\nENCRYPTED FOLDER\nContents are encrypted before upload: the provider sees only encrypted files and names. Nobody can recover the password — keep it somewhere safe (password manager or written down, not in the cloud).\n\nRECOVERY ON A NEW COMPUTER\n1. Install ZsSync on the new computer.\n2. Connect the same base account (e.g. Google Drive) with the wizard.\n3. Accounts tab → Add encrypted folder: same cloud folder name (ZsSyncVault by default) and same password (and second password, if there was one).\n4. The program notes the folder is not empty — for recovery, continue. A wrong password gives an error and creates no account.\nYour settings and tokens are not needed for recovery: only the base account sign-in and the encryption password.\n\nMOUNT AND BOOKMARK\nThe mounted folder appears once in the sidebar (under Devices, with an eject button). It is not a bookmark: mounting is a live connection to the cloud; unmounting ends it and the files stay in the cloud.\n\nSYSTEM REQUIREMENTS\nThe major Linux distributions with a .deb package: an Ubuntu 24.04-based or newer system (e.g. Ubuntu, Linux Mint 22+, Kubuntu), 64-bit Intel/AMD (amd64) computer, with the python3-pyqt6 package available. Older systems (e.g. Linux Mint 21.3) do not have it, so ZsSync cannot be installed there.\n\nSAFETY\nNo telemetry; data goes only to the provider you connected. The installer never runs a system update. Try a test account / test folder first.",
        "btn_pick_root": "Entire root",
        "btn_up_folder": "Up",
        "err_trash_failed": "The trash contents could not be loaded. Check your internet connection and sign-in, then try again.",
        "trash_loading": "Loading trash…",
        "activity_download": "downloaded: {path}",
        "activity_upload": "uploaded: {path}",
        "activity_deleted": "deleted in the cloud: {path}",
        "activity_copied": "copied to the cloud: {path}",
        "activity_kind_mounted": "mounted",
        "activity_kind_unmounted": "unmounted",
        "activity_kind_account_connected": "account connected",
        "activity_kind_account_disconnected": "account disconnected",
        "activity_kind_share_link": "share link created",
        "activity_kind_share_invite": "invitation sent",
        "activity_kind_share_revoked": "sharing revoked",
        "activity_kind_pinned": "pinned for offline use",
        "activity_kind_freed": "space freed",
        "activity_kind_sync": "synced",
        "activity_kind_sync_folder_added": "sync folder added",
        "activity_kind_conflict_resolved": "conflict resolved",
        "activity_kind_backup_pruned": "old backups deleted",
        "activity_kind_backup_restored": "backup restored",
        "activity_kind_lock_cleanup": "lock files deleted from the cloud",
        "activity_kind_cache_cleared": "cache cleared",
                "activity_kind_trash_restored": "restored from trash",
        "activity_kind_version_restored": "earlier version restored",
        "activity_kind_pin_refreshed": "pinned copy refreshed",
        "activity_kind_pin_conflict": "pinned copy conflict (local change protected)",
        "activity_kind_pin_cloud_deleted": "pinned file deleted in the cloud (local copy kept)",
        "set_update_check": "Update notification (at most once a day)",
        "set_hint_update_check": "At most once a day, ZsSync checks GitHub for a newer release and tells you if there is one. It sends no data about you, it only asks for the latest version number. It installs only if you choose the Install button.",
        "btn_check_update": "Check for updates",
        "update_available": "A new ZsSync release is available: {version} (yours: {current}).",
        "update_open_release": "Open release page",
        "update_up_to_date": "ZsSync is up to date ({version}).",
        "update_check_failed": "The update check failed (no network, or GitHub did not answer). The program still works fine.",
        "update_checking": "Checking for updates…",
        "update_install": "Install",
        "update_not_now": "Not now",
        "update_install_confirm": "Download and install ZsSync {version}? Mounts will stop, the system will ask for your password to install, then ZsSync restarts. Continue?",
        "update_downloading": "Downloading and verifying the update…",
        "update_install_failed": "Installing the update failed. The current version still works unchanged; details are in the log.",
        "update_no_package": "No installable package was found for this release. The release page can be opened in the browser.",
        "update_installing": "Installing… the system may ask for your password.",
        "set_pin_auto_refresh": "Automatically refresh pinned copies",
        "set_hint_pin_auto_refresh": "Pinned (offline) copies follow changes in the cloud. If you changed the local pinned copy yourself, the program never overwrites it silently: it reports a conflict in the Activity tab. A pinned copy of a file deleted in the cloud is kept.",
        "btn_trash_versions": "Trash and earlier versions",
        "trash_versions_title": "Trash and earlier versions — {label}",
        "tab_trash": "Trash",
        "tab_versions": "Earlier versions",
        "trash_empty": "The trash is empty.",
        "versions_pick_file": "Pick the file whose earlier versions you want to see:",
        "versions_empty": "There are no earlier versions of this file.",
        "btn_restore_selected": "Restore selected",
        "restore_confirm_trash": "Restore this from the trash?\n\n{name}\n\nIt goes back to its original place. If a file with the same name is already there, the program will not overwrite it silently; it will tell you.",
        "restore_confirm_version": "Restore this earlier version?\n\n{name} — {when}\n\nIt comes back as a new file next to the current one; the current version is not overwritten.",
        "restore_done": "Restored: {name}",
        "restore_conflict": "Not restored: a live file with the same name already exists at the destination ({name}). Rename or move that one, then try again — nothing was overwritten.",
        "restore_unsupported": "For this provider, trash and earlier versions are reliably available on the provider's website. I will open the website.",
        "restore_failed": "The restore failed. Check your internet connection and sign-in, then try again.",
        "versions_loading": "Loading…",
        "col_name": "Name",
        "col_size": "Size",
        "col_modified": "Modified",
        "col_deleted": "Deleted",
        "wizard_google_steps_title": "Your own Google client — step by step",
        "wizard_google_why": "Why your own client? Google limits the shared (rclone) Google client, so sign-in can get stuck. With your own client you use your own account's quota. One-time setup, about 10 minutes, free. The Client ID and secret stay only on this computer, in ZsSync's owner-only config file — they are never sent anywhere else.",
        "wizard_google_step1": "1. Create a Google Cloud project (name e.g. ZsSync) and select it.",
        "wizard_google_step2": "2. Enable the Google Drive API in the project (Enable).",
        "wizard_google_step3": "3. OAuth consent screen: External, app name ZsSync, your own e-mail, then Publish app. Data Access: Manually add scopes, paste the scope below, Add to table → Update → Save. If it asks for a justification, paste the justification below.",
        "wizard_google_step4": "4. Credentials → Create credentials → OAuth client ID → Desktop app → name: ZsSync → Create. Copy the Client ID and secret shown into the fields below.",
        "wizard_google_step5": "5. Continue: sign in in the browser. At the “unverified app” warning: Advanced → Continue → Allow. It is your own app, so this is fine.",
        "btn_open_console_project": "Create project",
        "btn_open_console_api": "Enable Drive API",
        "btn_open_console_consent": "OAuth consent / Data Access",
        "btn_open_console_credentials": "Create Desktop client",
        "btn_copy_scope": "Copy scope",
        "btn_copy_justification": "Copy justification",
        "copied_to_clipboard": "Copied to the clipboard.",
        "err_client_id_format": "The Client ID format does not look right. For a Google Desktop client it looks like: numbers-letters.apps.googleusercontent.com. Check that you pasted the whole Client ID, without spaces.",
        "err_client_secret_format": "The Client secret format does not look right (too short, or it contains a space). Paste it again from Google's page, exactly.",
        "btn_lock_cleanup": "Clean up lock files in the cloud",
        "lock_cleanup_none": "No lock/temporary files found in the cloud. All good.",
        "lock_cleanup_confirm": "There are {count} lock/temporary files in the cloud (e.g. LibreOffice .~lock files). These are not your documents, only open-file markers. Delete them from the cloud?\n\n{listing}",
        "lock_cleanup_done": "{count} lock files deleted from the cloud.",
        "btn_cache_details": "Cache details",
        "btn_cache_clear": "Clear cache",
        "cache_details_title": "What is using the cache?",
        "cache_details_body": "Cache total: {total} (limit: {limit}). Pinned offline copies: {pinned} (never deleted by clearing).\n\nLargest files in the cache:\n{listing}",
        "cache_details_empty": "The cache is empty.",
        "cache_clear_confirm": "Clear the cache? Files stay in the cloud and download again when opened. Pinned copies are not deleted. A mounted account's cache cannot be cleared — unmount it first.",
        "cache_clear_done": "Cache cleared: {size} freed.",
        "cache_clear_mounted": "Mounted accounts' caches cannot be cleared while mounted. Unmount the account, then try again.",
        "err_cache_mounted": "The cache cannot be cleared while mounted. Unmount the account, then try again.",
        "err_cache_dirty": "The cache cannot be cleared: changes to {count} file(s) have not uploaded to the cloud yet, and the only copy is here. Mount the account with an internet connection, wait for the upload, then try again.",
        "err_rclone_checksum": "ZsSync's bundled rclone program does not match the verified copy (damaged or replaced file), so I will not run it. Reinstall ZsSync (your settings and sign-ins are kept), then restart it.",
        "err_token_expired": "The sign-in token has expired or was revoked. Connect the account again, then try again; I will not keep retrying automatically. Details: {detail}",
        "err_instance_lock_failed": "I could not create ZsSync's instance lock, so for safety I will not start another copy. Check that ZsSync's data folder is writable, then try again.",
        "warn_duplicate_mount": "The same cloud account is mounted more than once ({detail}). The extra mount must be unmounted, or the two mounts can work against each other.",
        "warn_orphan_mount": "An orphan mount is left on this computer ({detail}): no running ZsSync instance owns it. Before unmounting, check that nothing is writing into it.",
        "set_group_general": "General",
        "set_group_space": "Space used on this computer",
        "set_group_sync": "Sync and automation",
        "set_group_safety": "Safety and backups",
        "set_group_advanced": "Advanced",
        "set_hint_language": "Interface language. “System language” follows your system language.",
        "set_hint_cache_gb": "Maximum space the downloaded-file cache may use on this computer, across all accounts together. When full, the oldest non-pinned files leave the cache (they stay in the cloud).",
        "set_hint_cache_age": "Downloaded files that are not used are removed from this computer after this time. 720 hours = 30 days. Everything stays in the cloud.",
        "set_hint_poll": "How often the program checks whether anything changed in the cloud. Smaller: fresher lists, slightly more network traffic.",
        "set_hint_bwlimit": "Download/upload speed limit. 0 = unlimited, as fast as your network goes.",
        "set_hint_auto_sync": "Sync folders sync on their own, without asking. The first sync always starts with a preview and your approval.",
        "set_hint_auto_sync_interval": "Automatic sync runs at least this often when something changed.",
        "set_hint_auto_mount": "At startup, remounts the accounts that were mounted when you quit.",
        "set_hint_battery": "On low battery without a charger, automatic work pauses. It never blocks an action you start by hand.",
        "set_hint_max_delete": "If a sync would delete more than this share of files, it shows a preview and asks for approval first. Protection against accidental mass deletion.",
        "set_hint_backup_keep": "On deletion/overwrite, this many earlier versions stay restorable locally.",
        "set_hint_backup_age": "Local backups may be deleted after this many days.",
        "set_hint_autostart": "At login, ZsSync starts by itself into the tray and mounts your accounts.",
        "set_hint_notifications": "Desktop notifications about errors and conflicts, with ZsSync's own icon.",
        "set_thumbnail_title": "Thumbnails in the file manager",
        "set_thumbnail_current": "Nemo's current setting: {pref}. If thumbnails are on everywhere, opening the cloud folder may download the pictures — that is slow and uses space.",
        "set_thumbnail_per_folder": "Switch Nemo to “per folder” mode (recommended)",
        "set_thumbnail_done": "Done: thumbnails are off in ZsSync cloud folders, so entering one downloads no whole file. They keep working in your own folders.",
        "set_thumbnail_failed": "Nemo's setting could not be changed. By hand: Nemo → Edit → Preferences → Preview → thumbnails for local files only, and switch on “Inherit thumbnail visibility from parent”; in the cloud folder, list view is the safe choice.",
        "thumb_pref_always": "always",
        "thumb_pref_local-only": "local files only",
        "thumb_pref_never": "never",
        "thumb_pref_per-folder": "per folder (the good one)",
        "thumb_pref_inherit": "inherited per-folder opt-out (the good one)",
        "thumb_pref_unknown": "unknown",
    },
}


def resolve_language(setting: str, env: dict | None = None) -> str:
    """Return 'hu' or 'en'. 'auto' follows the system locale."""
    if setting in ("hu", "en"):
        return setting
    env = os.environ if env is None else env
    for var in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        value = env.get(var, "")
        if value:
            lang = re.split(r"[._:]", value)[0].lower()
            return "hu" if lang == "hu" else "en"
    return "en"


def tr(lang: str, key: str, **fmt) -> str:
    table = STRINGS.get(lang, STRINGS["en"])
    text = table.get(key) or STRINGS["en"].get(key) or key
    return text.format(**fmt) if fmt else text


# ---------------------------------------------------------------------------
# Secret redaction: nothing secret may reach a log or an error message.
# ---------------------------------------------------------------------------

_SECRET_KEYS = (
    r"access[_-]?token|refresh[_-]?token|id[_-]?token|client[_-]?secret|"
    r"api[_-]?key|apikey|secret[_-]?key|private[_-]?key|session[_-]?id|"
    r"auth[_-]?token|token|password2?|passwd|pwd|pass|secret|credential|"
    r"cookie|x-api-key|twofa|2fa|two[_-]?factor|totp|mfa|otp"
)
#: Keys whose value may legitimately contain spaces (a passphrase).
#: For these the whole rest of the line is the value (audit item 26):
#: stopping at the first space leaked the tail of the password.
_SPACED_SECRET_KEYS = (
    r"password2?|passwd|pwd|pass|secret|client[_-]?secret|"
    r"2fa|twofa|two[_-]?factor|totp|otp"
)
_SECRET_PATTERNS = [
    # JSON / quoted: "client_secret": "value", 'password': 'value'
    (re.compile(r'(?i)(["\'](?:' + _SECRET_KEYS + r')["\']\s*:\s*["\'])[^"\']*(["\'])'),
     r"\1***\2"),
    # JSON unquoted / nested token object start: "token": {...} handled by
    # inner keys; "token": 12345
    (re.compile(r'(?i)(["\'](?:' + _SECRET_KEYS + r')["\']\s*:\s*)[^\s,}\]{[]+[^\s,}\]]*'),
     r"\1***"),
    # Authorization Basic/Bearer, with or without the header name/colon.
    (re.compile(r'(?i)\b(authorization\s*:\s*(?:basic|bearer|token))\s+\S+'),
     r"\1 ***"),
    (re.compile(r'(?i)\b(basic|bearer)\s+[A-Za-z0-9+/=_\-\.]{8,}'),
     r"\1 ***"),
    (re.compile(r'(?i)\b(authorization\s*:\s*)(?!basic\b|bearer\b)\S+'),
     r"\1***"),
    # Spaced passphrase, quoted: password = "correct horse battery".
    (re.compile(r'(?i)\b((?:' + _SPACED_SECRET_KEYS + r')\s*[:=]\s*)'
                r'(?:"[^"\n]*"|\'[^\'\n]*\')'),
     r"\1***"),
    # Spaced passphrase, unquoted: password: correct horse battery
    # (every following word is part of the value until a comma,
    # semicolon, bracket or the next key=value/key: field, so
    # "client_secret: x keep=1" keeps keep=1 but a passphrase tail
    # never leaks).
    (re.compile(r'(?i)\b((?:' + _SPACED_SECRET_KEYS + r')\s*[:=]\s*)'
                r'[^\s,;}\]]+'
                r'(?:[ \t]+(?![A-Za-z_][A-Za-z0-9_-]*\s*[:=])'
                r'[^\s,;}\]]+)*'),
     r"\1***"),
    # key = value and key: value (client_secret: xyz included), quoted or not.
    # Value stops at whitespace, comma, semicolon, quote or closing bracket.
    (re.compile(r'(?i)\b((?:' + _SECRET_KEYS + r')\s*[:=]\s*["\']?)[^\s,;&\'"}\]]+'),
     r"\1***"),
    # URL userinfo and secret query parameters.
    (re.compile(r'(://[^/\s:@]+:)[^/\s@]+(@)'), r"\1***\2"),
    (re.compile(r'(?i)([?&](?:' + _SECRET_KEYS + r')=)[^&\s]+'), r"\1***"),
    # Well-known token shapes.
    (re.compile(r"\bya29\.[A-Za-z0-9_\-]+"), "***"),          # Google access
    (re.compile(r"\b1//[A-Za-z0-9_\-]{10,}"), "***"),          # Google refresh
    (re.compile(r"\bGOCSPX-[A-Za-z0-9_\-]+"), "***"),          # Google secret
    (re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{5,}\.[A-Za-z0-9_\-]{5,}"),
     "***"),                                                    # JWT
    (re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}"), "***"),      # GitHub token
    (re.compile(r"\bAKIA[A-Z0-9]{16}\b"), "***"),              # AWS key id
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----",
                re.DOTALL), "***"),
]


def redact(text: str) -> str:
    """Remove secrets in every common shape before logging/display.

    Covers key=value, key: value, JSON (quoted/unquoted/nested token
    objects via their inner keys), Authorization Basic/Bearer, cookies,
    URL userinfo/query secrets, JWTs and known provider token shapes,
    2FA codes (``2fa = ...``) and spaced passphrases (quoted or not:
    the whole value goes, not just its first word). Ordinary words
    are kept: only the value after a secret key goes.
    """
    out = "" if text is None else str(text)
    for pat, repl in _SECRET_PATTERNS:
        out = pat.sub(repl, out)
    return out


def redact_traceback(text: str) -> str:
    """Redact a formatted traceback (audit item 26).

    Exception messages and local-variable dumps inside a traceback
    can carry tokens/passwords exactly like a log line, so every
    traceback that reaches a log, dialog or notification goes
    through the same redaction.
    """
    return redact(text)


def format_exception_redacted(exc: BaseException) -> str:
    """traceback.format_exception() with secrets removed."""
    return redact_traceback("".join(traceback.format_exception(
        type(exc), exc, exc.__traceback__)))


def redact_notification(title: str, body: str) -> tuple[str, str]:
    """(title, body) safe for tray/desktop notifications.

    The tray fallback shows the same text as the desktop
    notification, so both go through here (audit item 26).
    """
    return redact(str(title or "")), redact(str(body or ""))


class _RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = redact(str(record.msg))
        if record.args:
            record.args = tuple(
                redact(a) if isinstance(a, (str, BaseException)) else a
                for a in record.args)
        if record.exc_info and record.exc_info[0] is not None:
            # Format + redact now and clear exc_info, or the handler
            # would append the raw, unredacted traceback afterwards.
            record.exc_text = redact_traceback("".join(
                traceback.format_exception(*record.exc_info)))
            record.exc_info = None
        elif getattr(record, "exc_text", None):
            record.exc_text = redact_traceback(record.exc_text)
        if getattr(record, "stack_info", None):
            record.stack_info = redact_traceback(record.stack_info)
        return True


# ---------------------------------------------------------------------------
# Paths and settings
# ---------------------------------------------------------------------------

def _xdg(env_name: str, fallback: Path) -> Path:
    """XDG base directory, absolute paths only.

    The XDG specification says a relative value must be ignored.
    Honouring one would put settings and sign-in tokens in a
    cwd-relative directory (and an uninstaller could then delete
    relative to whatever directory it was started from), so a
    relative value falls back to the default location.
    """
    value = os.environ.get(env_name, "").strip()
    if value:
        candidate = Path(value).expanduser()
        if candidate.is_absolute():
            return candidate
    return fallback


def check_no_symlink_components(path, base=None, *,
                                include_leaf: bool = True) -> Path:
    """Refuse symlinked components of ``path`` below ``base``.

    Audit item 22: checking only the leaf (or only the immediate
    parent) lets a planted intermediate symlink redirect a state
    write elsewhere. Components at or above ``base`` are the user's
    own layout (a symlinked ~/.config from a dotfiles setup is
    legitimate) and are not judged; everything ZsSync owns below
    the base must be a real file/directory. Without ``base`` only
    the leaf and its parent are checked (legacy callers).
    """
    target = Path(path).expanduser()
    if base is not None:
        base = Path(base).expanduser()
        try:
            rel = target.relative_to(base)
        except ValueError:
            rel = None
        if rel is not None:
            current = base
            parts = rel.parts if include_leaf else rel.parts[:-1]
            for part in parts:
                current = current / part
                if current.is_symlink():
                    raise OSError(
                        f"refusing symlinked path component: {current}")
            return target
    if include_leaf and target.is_symlink():
        raise OSError(f"refusing to write through symlink: {target}")
    if target.parent.is_symlink():
        raise OSError(
            f"refusing symlinked parent directory: {target.parent}")
    return target


def ensure_dir(path, mode: int = 0o700, *, base=None,
               chmod_existing: bool = False) -> Path:
    """Create ``path`` (and missing parents) umask-independently.

    Audit item 21: mkdir() modes are masked by the process umask, so
    every directory ZsSync creates gets an explicit chmod. Existing
    directories are left alone unless ``chmod_existing`` (ZsSync's
    own private dirs, which must stay owner-only). Symlinked
    components below ``base`` are refused before anything is made.
    """
    target = Path(path).expanduser()
    check_no_symlink_components(target, base)
    missing = []
    current = target
    while not current.exists():
        missing.append(current)
        if current.parent == current:
            break
        current = current.parent
    for directory in reversed(missing):
        if directory.is_symlink():
            raise OSError(f"refusing symlinked directory: {directory}")
        try:
            directory.mkdir(mode=mode)
        except FileExistsError:
            if directory.is_symlink() or not directory.is_dir():
                raise OSError(f"not a real directory: {directory}")
            continue
        os.chmod(directory, mode)  # umask must not widen/narrow this
    if target.is_symlink() or not target.is_dir():
        raise OSError(f"not a real directory: {target}")
    if chmod_existing:
        os.chmod(target, mode)
    return target


@dataclass
class Paths:
    home: Path = field(default_factory=lambda: Path.home())
    config_dir: Path | None = None
    data_dir: Path | None = None
    cache_dir: Path | None = None
    mount_point: Path | None = None
    bookmarks_file: Path | None = None
    autostart_file: Path | None = None
    # XDG base directories (the parents of the zssync dirs above).
    # Nemo actions, icons and emblems live under data_home, the
    # autostart entry and GTK bookmarks under config_home, so a custom
    # XDG_DATA_HOME / XDG_CONFIG_HOME is honoured everywhere, in the
    # program, install.sh and uninstall.sh alike.
    config_home: Path | None = None
    data_home: Path | None = None
    cache_home: Path | None = None

    def __post_init__(self):
        self.home = Path(self.home).expanduser()
        if self.config_home is None:
            self.config_home = (Path(self.config_dir).expanduser().parent
                                if self.config_dir is not None else
                                _xdg("XDG_CONFIG_HOME", self.home / ".config"))
        if self.data_home is None:
            self.data_home = (Path(self.data_dir).expanduser().parent
                              if self.data_dir is not None else
                              _xdg("XDG_DATA_HOME",
                                   self.home / ".local" / "share"))
        if self.cache_home is None:
            self.cache_home = (Path(self.cache_dir).expanduser().parent
                               if self.cache_dir is not None else
                               _xdg("XDG_CACHE_HOME", self.home / ".cache"))
        if self.config_dir is None:
            self.config_dir = self.config_home / "zssync"
        if self.data_dir is None:
            self.data_dir = self.data_home / "zssync"
        if self.cache_dir is None:
            self.cache_dir = self.cache_home / "zssync"
        if self.mount_point is None:
            self.mount_point = self.home / "Google Drive"
        if self.bookmarks_file is None:
            self.bookmarks_file = self.config_home / "gtk-3.0" / "bookmarks"
        if self.autostart_file is None:
            self.autostart_file = (self.config_home / "autostart"
                                   / "zssync.desktop")
        for attr in ("config_dir", "data_dir", "cache_dir", "mount_point",
                     "bookmarks_file", "autostart_file", "config_home",
                     "data_home", "cache_home"):
            setattr(self, attr, Path(getattr(self, attr)).expanduser())

    @property
    def settings_file(self) -> Path:
        return self.config_dir / "settings.json"

    @property
    def rclone_config(self) -> Path:
        return self.config_dir / "rclone.conf"

    @property
    def log_dir(self) -> Path:
        return self.data_dir / "logs"

    @property
    def log_file(self) -> Path:
        return self.log_dir / "zssync.log"

    @property
    def rclone_log_file(self) -> Path:
        return self.log_dir / "rclone-legacy.log"

    @property
    def lock_file(self) -> Path:
        return self.data_dir / "zssync.lock"

    # -- 0.5.0: accounts / pins / sync folders / activity ----------------
    @property
    def accounts_file(self) -> Path:
        return self.config_dir / "accounts.json"

    @property
    def pins_file(self) -> Path:
        return self.config_dir / "pins.json"

    @property
    def sync_folders_file(self) -> Path:
        return self.config_dir / "sync_folders.json"

    @property
    def activity_file(self) -> Path:
        return self.config_dir / "activity.jsonl"

    @property
    def locks_dir(self) -> Path:
        return self.data_dir / "locks"

    @property
    def mounted_accounts_file(self) -> Path:
        """Accounts mounted before quit/crash, for auto-remount."""
        return self.config_dir / "mounted_accounts.json"

    @property
    def autostart_marker_file(self) -> Path:
        """Marker: autostart was already set up once by ZsSync.

        Without it we cannot tell a first install (create the entry)
        from the user disabling autostart in the system (respect it,
        never silently re-enable)."""
        return self.config_dir / "autostart-configured"

    @property
    def shared_file(self) -> Path:
        return self.config_dir / "shared.json"

    @property
    def legacy_tombstone_file(self) -> Path:
        """Marker: the legacy account was disconnected on purpose.

        Prevents migrate_legacy() from resurrecting it if an old
        rclone.conf (with the remote still in it) reappears.
        """
        return self.config_dir / "legacy-disconnected"

    @property
    def legacy_migrated_file(self) -> Path:
        return self.config_dir / "legacy-migrated"

    @property
    def pinned_dir(self) -> Path:
        """Offline pinned copies, per account. User data: never auto-deleted."""
        return self.data_dir / "pinned"

    @property
    def bisync_workdir(self) -> Path:
        return self.data_dir / "bisync"

    @property
    def backup_root(self) -> Path:
        return self.data_dir / "backups"

    @property
    def nemo_actions_dir(self) -> Path:
        return self.data_home / "nemo" / "actions"

    @property
    def nautilus_python_dir(self) -> Path:
        """Nautilus (GNOME Files) Python extension directory."""
        return self.data_home / "nautilus-python" / "extensions"

    @property
    def nautilus_scripts_dir(self) -> Path:
        """Nautilus scripts directory (works without the extension)."""
        return self.data_home / "nautilus" / "scripts"

    @property
    def dolphin_servicemenus_dir(self) -> Path:
        """Dolphin (KDE) service-menu directory, Plasma 6 / KF6."""
        return self.data_home / "kio" / "servicemenus"

    @property
    def dolphin_servicemenus_legacy_dir(self) -> Path:
        """Dolphin service-menu directory, Plasma 5 / KF5."""
        return self.data_home / "kservices5" / "ServiceMenus"

    @property
    def kde_places_file(self) -> Path:
        """Dolphin sidebar places (user-places.xbel)."""
        return self.data_home / "user-places.xbel"

    @property
    def emblems_dir(self) -> Path:
        return (self.data_home / "icons" / "hicolor"
                / "scalable" / "emblems")

    @property
    def icons_dir(self) -> Path:
        return (self.data_home / "icons" / "hicolor"
                / "scalable" / "apps")

    def base_for(self, path) -> Path | None:
        """Trusted ancestor for symlink checks on a ZsSync path.

        The XDG home that contains the path: components below it are
        ZsSync-owned and must not be symlinks; the home itself may
        legitimately be one (dotfiles layout).
        """
        target = Path(path).expanduser()
        for home in (self.config_home, self.data_home, self.cache_home):
            try:
                target.relative_to(home)
                return home
            except ValueError:
                continue
        return None

    def ensure_private_dirs(self) -> None:
        # Owner-only, umask-independent, no symlinked component below
        # the XDG homes; a chmod failure is fatal (fail-closed):
        # these dirs hold sign-in tokens, so silently leaving one
        # world-readable under a permissive umask is not an option.
        for d in (self.config_dir, self.data_dir, self.cache_dir, self.log_dir,
                  self.pinned_dir, self.bisync_workdir, self.backup_root):
            ensure_dir(d, 0o700, base=self.base_for(d),
                       chmod_existing=True)


@dataclass
class Settings:
    language: str = "auto"            # auto | hu | en
    theme: str = "auto"               # auto | light | dark (1.2.0)
    # 1.2.4 font size: 0 = follow the system font size and text
    # scale; otherwise a percentage of the system size (80-150).
    font_scale_percent: int = 0
    cache_max_gb: float = 20.0        # space limit on this computer
    cache_max_age_hours: int = 720    # 30 days
    poll_interval_minutes: int = 5    # cloud change check
    bwlimit_mbps: float = 0.0         # 0 = unlimited
    autostart: bool = True
    notifications: bool = True        # notify about errors / conflicts
    excludes: list[str] = field(default_factory=lambda: list(DEFAULT_EXCLUDES))
    wizard_done: bool = False
    # Mass-deletion guard: a sync may delete at most this share of the
    # known files (and at least a small absolute number) without a
    # preview + explicit approval. See zssync_sync.run_sync.
    max_delete_percent: float = 50.0
    # Local sync-backup rotation (newest version is always kept).
    backup_keep_versions: int = 5
    backup_max_age_days: int = 30
    # Automatic behaviour (0.5.1): auto-sync on by default, only for
    # folders that already synced cleanly; first/recovery syncs always
    # need preview + approval. Auto-remount only previously mounted
    # accounts. Battery pause guards automatic work only, never an
    # explicit manual action.
    auto_sync: bool = True
    auto_sync_interval_minutes: int = 15
    auto_mount: bool = True
    battery_pause: bool = True
    battery_threshold_percent: int = 20
    # 1.0.2: update notification (GitHub Releases, no telemetry,
    # at most once a day) and pinned-copy auto-refresh.
    update_check: bool = True
    last_update_check_ts: float = 0.0
    pin_auto_refresh: bool = True

    def validate(self) -> None:
        if self.language not in ("auto", "hu", "en"):
            raise ValueError("language must be auto, hu or en")
        if self.theme not in ("auto", "light", "dark"):
            raise ValueError("theme must be auto, light or dark")
        if isinstance(self.font_scale_percent, bool) or \
                not isinstance(self.font_scale_percent, int) or \
                not (self.font_scale_percent == 0
                     or 80 <= self.font_scale_percent <= 150):
            raise ValueError(
                "font_scale_percent must be 0 (system) or 80-150")
        if not (0.1 <= float(self.cache_max_gb) <= 10000):
            raise ValueError("cache_max_gb out of range (0.1–10000)")
        if not (1 <= int(self.cache_max_age_hours) <= 24 * 365):
            raise ValueError("cache_max_age_hours out of range")
        if not (1 <= int(self.poll_interval_minutes) <= 24 * 60):
            raise ValueError("poll_interval_minutes out of range")
        if not (0 <= float(self.bwlimit_mbps) <= 100000):
            raise ValueError("bwlimit_mbps out of range")
        if not isinstance(self.notifications, bool):
            raise ValueError("notifications must be true or false")
        if not isinstance(self.wizard_done, bool):
            raise ValueError("wizard_done must be true or false")
        if not isinstance(self.excludes, (list, tuple)):
            raise ValueError("excludes must be a list of patterns")
        if len(self.excludes) > 200:
            raise ValueError("too many exclude patterns (max 200)")
        for pattern in self.excludes:
            if (not isinstance(pattern, str) or not pattern.strip()
                    or "\n" in pattern or "\r" in pattern):
                raise ValueError("exclude patterns must be non-empty single lines")
        self.excludes = [str(p) for p in self.excludes]
        if not (1 <= float(self.max_delete_percent) <= 100):
            raise ValueError("max_delete_percent out of range (1–100)")
        if not (1 <= int(self.backup_keep_versions) <= 100):
            raise ValueError("backup_keep_versions out of range")
        if not (1 <= int(self.backup_max_age_days) <= 3650):
            raise ValueError("backup_max_age_days out of range")
        for name in ("auto_sync", "auto_mount", "battery_pause",
                     "autostart", "update_check", "pin_auto_refresh"):
            if not isinstance(getattr(self, name), bool):
                raise ValueError(f"{name} must be true or false")
        if not (1 <= int(self.auto_sync_interval_minutes) <= 24 * 60):
            raise ValueError("auto_sync_interval_minutes out of range")
        if not (5 <= int(self.battery_threshold_percent) <= 90):
            raise ValueError("battery_threshold_percent out of range (5-90)")
        if not (0 <= float(self.last_update_check_ts) <= 4102444800):
            raise ValueError("last_update_check_ts out of range")

    @classmethod
    def from_dict(cls, data: dict) -> "Settings":
        known = {f for f in cls.__dataclass_fields__}  # type: ignore[attr-defined]
        clean = {k: v for k, v in (data or {}).items() if k in known}
        s = cls(**clean)
        s.validate()
        return s


def _fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _atomic_write(path: Path, text: str, mode: int = 0o600,
                  base: Path | None = None) -> None:
    """Write via temp file + fsync + rename + directory fsync.

    A crash or power loss therefore leaves either the old or the new
    complete file, never a half-written one. Symlink destinations
    and symlinked intermediate components below ``base`` are
    refused: state files must never be redirected elsewhere
    (audit items 22/30). A parent directory created here gets an
    explicit mode, independent of umask (item 21).
    """
    path = Path(path)
    check_no_symlink_components(path, base)
    parent_mode = 0o700 if mode & 0o077 == 0 else 0o755
    ensure_dir(path.parent, parent_mode,
               base=base if base is not None else path.parent.parent)
    check_no_symlink_components(path, base)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=path.name + ".",
                               suffix=".tmp")
    try:
        if isinstance(text, (bytes, bytearray)):
            with os.fdopen(fd, "wb") as fh:
                fh.write(bytes(text))
                fh.flush()
                os.fsync(fh.fileno())
        else:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
        _fsync_dir(path.parent)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


#: Public name for the other modules: every state/conflict/restore/
#: pin write should go through this instead of write_text()/copyfile
#: (audit item 30, non-atomic windows).
atomic_write = _atomic_write


# ---------------------------------------------------------------------------
# Cross-process operation locks (GUI vs CLI vs second window).
# flock() on a private lock file; re-entrant within one thread so a
# disconnect holding the account lock may call unmount. A lock held by
# another thread/process makes a non-blocking acquire fail honestly
# (err_operation_busy) instead of running the operation twice.
# ---------------------------------------------------------------------------

_LOCK_REGISTRY: dict[str, dict] = {}
_LOCK_REGISTRY_GUARD = threading.Lock()
_LOCK_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,80}$")


class FileLock:
    """One named operation lock; use as a context manager.

    ``acquired`` is False when a non-blocking acquire lost the race;
    callers that must not run twice check it (or use
    :func:`operation_lock`, which raises err_operation_busy).
    """

    def __init__(self, paths: Paths, name: str, *, blocking: bool = False,
                 timeout: float = 5.0):
        if not _LOCK_NAME_RE.match(str(name or "")):
            raise ValueError(f"invalid lock name: {name!r}")
        self.paths = paths
        self.name = str(name)
        self.blocking = blocking
        self.timeout = timeout
        self.acquired = False
        self._fd = None
        self._key = None
        self._reentrant = False

    def acquire(self) -> bool:
        locks_dir = self.paths.locks_dir
        # Fail-closed (audit item 10): any error creating/checking
        # the lock raises; it never silently counts as "acquired"
        # or as "free". Only a genuinely held flock returns False.
        ensure_dir(locks_dir, 0o700, base=self.paths.base_for(locks_dir),
                   chmod_existing=True)
        lock_path = locks_dir / f"{self.name}.lock"
        check_no_symlink_components(
            lock_path, self.paths.base_for(lock_path))
        self._key = str(lock_path)
        deadline = time.monotonic() + max(0.0, self.timeout)
        while True:
            with _LOCK_REGISTRY_GUARD:
                holder = _LOCK_REGISTRY.get(self._key)
                if holder is not None and holder["thread"] == \
                        threading.get_ident():
                    holder["count"] += 1
                    self._reentrant = True
                    self.acquired = True
                    return True
                if holder is None:
                    fd = os.open(str(lock_path),
                                 os.O_CREAT | os.O_RDWR
                                 | getattr(os, "O_NOFOLLOW", 0), 0o600)
                    try:
                        os.fchmod(fd, 0o600)  # umask-independent
                        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    except OSError as exc:
                        os.close(fd)
                        if exc.errno in (errno.EACCES, errno.EAGAIN):
                            fd = None  # genuinely held by someone else
                        else:
                            raise  # fail-closed, never guess
                    if fd is not None:
                        # Holder info for diagnostics only. flock() is
                        # released by the OS when the holder dies, so a
                        # stale lock *file* never blocks anyone: the next
                        # acquirer simply takes the lock over.
                        try:
                            os.ftruncate(fd, 0)
                            os.write(fd, f"pid={os.getpid()} "
                                         f"name={self.name}\n".encode())
                        except OSError:
                            pass
                        _LOCK_REGISTRY[self._key] = {
                            "thread": threading.get_ident(),
                            "count": 1, "fd": fd}
                        self._fd = fd
                        self.acquired = True
                        return True
            if not self.blocking or time.monotonic() >= deadline:
                return False
            time.sleep(0.02)

    def release(self) -> None:
        if not self.acquired:
            return
        self.acquired = False
        with _LOCK_REGISTRY_GUARD:
            holder = _LOCK_REGISTRY.get(self._key or "")
            if holder is None:
                return
            holder["count"] -= 1
            if holder["count"] > 0:
                return
            fd = holder["fd"]
            del _LOCK_REGISTRY[self._key]
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        try:
            os.close(fd)
        except OSError:
            pass

    def __enter__(self) -> "FileLock":
        # operation_lock()/state_lock() return an already-acquired
        # lock; acquiring again here would bump the re-entrancy count
        # to 2 while __exit__ releases once, leaking the lock for the
        # process lifetime (the 0.5.2 "already running" bug: after a
        # failed connect every retry was refused).
        if not self.acquired:
            self.acquire()
        return self

    def __exit__(self, *exc) -> bool:
        self.release()
        return False


def file_lock(paths: Paths, name: str, *, blocking: bool = False,
              timeout: float = 5.0) -> FileLock:
    return FileLock(paths, name, blocking=blocking, timeout=timeout)


def operation_lock(paths: Paths, name: str, wait: float = 0.0) -> FileLock:
    """Operation lock or ZsSyncError(err_operation_busy).

    ``wait`` seconds of grace ride out a just-finishing previous
    attempt (double-clicked Try again, a failed connect cleaning up)
    instead of failing instantly; a genuinely running operation still
    refuses honestly. The caller owns the returned lock and must
    release it (context manager); flock() frees it on process death,
    so an upgrade or a crash never leaves a stuck lock behind.
    """
    lock = FileLock(paths, name, blocking=wait > 0, timeout=max(wait, 0.0))
    if not lock.acquire():
        raise ZsSyncError("err_operation_busy")
    return lock


def state_lock(paths: Paths, name: str) -> FileLock:
    """Short blocking lock around load-modify-save of a state file."""
    lock = FileLock(paths, f"state-{name}", blocking=True, timeout=10)
    if not lock.acquire():
        raise ZsSyncError("err_operation_busy")
    return lock


def acquire_instance_lock(paths: Paths) -> FileLock | None:
    """Single-instance lock, fail-closed (audit items 10/45).

    Returns the held lock (keep it for the process lifetime), or
    None when another instance genuinely holds it. Any error
    creating/checking the lock raises ZsSyncError instead of the
    old fail-open "cannot lock: still run" behaviour, which is how
    an upgrade ended up with two instances and duplicate mounts.
    """
    try:
        paths.ensure_private_dirs()
        lock = FileLock(paths, "instance", blocking=False)
        return lock if lock.acquire() else None
    except ZsSyncError:
        raise
    except OSError as exc:
        raise ZsSyncError("err_instance_lock_failed",
                          detail=redact(str(exc))[:200])


def quarantine_corrupt_file(path: Path) -> Path | None:
    """Copy a corrupt state file aside (original kept until rewritten)."""
    try:
        if not Path(path).exists() or Path(path).is_symlink():
            return None
        dest = Path(path).with_name(
            f"{Path(path).name}.corrupt-{int(time.time())}")
        counter = 2
        while dest.exists():
            dest = Path(path).with_name(
                f"{Path(path).name}.corrupt-{int(time.time())}-{counter}")
            counter += 1
        # Atomic, owner-only copy (item 30): never a half-written
        # quarantine file, never through a symlink.
        _atomic_write(dest, Path(path).read_bytes(), 0o600,
                      base=Path(path).parent.parent)
        return dest
    except OSError:
        return None


def salvage_json_objects(text: str) -> list[dict]:
    """Best-effort extraction of complete {...} objects from broken JSON.

    Used only when a state file no longer parses as a whole, so valid
    entries can be kept instead of discarding every account/folder.
    """
    decoder = json.JSONDecoder()
    objects: list[dict] = []
    index = 0
    while index < len(text):
        start = text.find("{", index)
        if start < 0:
            break
        try:
            value, end = decoder.raw_decode(text[start:])
        except ValueError:
            index = start + 1
            continue
        if isinstance(value, dict):
            objects.append(value)
        index = start + max(end, 1)
    return objects


def load_state_items(path: Path, key: str, factory) -> tuple[list, bool]:
    """Load a {"key": [item, ...]} state file, element by element.

    Returns (items, salvaged). Invalid/tampered elements are skipped
    (never trusted), valid ones kept; if anything had to be dropped or
    the JSON was broken, the original is quarantined and the cleaned
    state is written back atomically. A wholly unreadable file yields
    ([], True) after quarantine -- callers must not treat that as
    "user deleted everything" for destructive actions.
    """
    path = Path(path)
    if path.is_symlink():
        quarantine_corrupt_file(path)
        return [], True
    if not path.exists():
        return [], False
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return [], True
    raw_items = None
    broken = False
    try:
        data = json.loads(text)
        raw_items = data.get(key, []) if isinstance(data, dict) else data
        if not isinstance(raw_items, list):
            raw_items, broken = [], True
    except ValueError:
        broken = True
        raw_items = salvage_json_objects(text)
        # The outer {"key": [...]} object, if salvaged, is not an item.
        raw_items = [item for item in raw_items
                     if not (set(item) == {key})]
    items, dropped = [], False
    for raw in raw_items:
        try:
            items.append(factory(raw))
        except (ValueError, TypeError, KeyError, AttributeError):
            dropped = True
    if broken or dropped:
        quarantine_corrupt_file(path)
        try:
            payload = {key: [item.to_dict() if hasattr(item, "to_dict")
                             else item for item in items]}
            _atomic_write(path, json.dumps(payload, indent=2,
                                           ensure_ascii=False) + "\n", 0o600,
                          base=path.parent.parent)
        except OSError:
            pass
        return items, True
    return items, False


def load_settings(paths: Paths) -> Settings:
    """Load settings; valid fields survive a partly corrupt file."""
    f = paths.settings_file
    if f.is_symlink():
        quarantine_corrupt_file(f)
        return Settings()
    if not f.exists():
        return Settings()
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("settings must be an object")
        return Settings.from_dict(data)
    except (OSError, ValueError, TypeError):
        pass
    # Element-wise salvage: keep every field that validates on its own.
    salvaged: dict = {}
    try:
        for obj in salvage_json_objects(f.read_text(encoding="utf-8",
                                                    errors="replace")):
            for name, value in obj.items():
                if name in Settings.__dataclass_fields__:  # type: ignore[attr-defined]
                    try:
                        Settings.from_dict({name: value})
                        salvaged[name] = value
                    except (ValueError, TypeError):
                        continue
    except OSError:
        pass
    quarantine_corrupt_file(f)
    settings = Settings.from_dict(salvaged) if salvaged else Settings()
    try:
        _atomic_write(f, json.dumps(asdict(settings), indent=2,
                                    ensure_ascii=False) + "\n", 0o600,
                      base=paths.base_for(f))
    except OSError:
        pass
    return settings


def save_settings(paths: Paths, settings: Settings) -> None:
    """Validate a copy and write it; the caller's object is not mutated
    into a half-applied state if validation or writing fails."""
    candidate = Settings.from_dict(asdict(settings))
    paths.ensure_private_dirs()
    with file_lock(paths, "settings", blocking=True, timeout=10):
        _atomic_write(paths.settings_file,
                      json.dumps(asdict(candidate), indent=2,
                                 ensure_ascii=False) + "\n", 0o600,
                      base=paths.base_for(paths.settings_file))


def update_settings(paths: Paths, current: Settings, **changes) -> Settings:
    """Return new settings only after they were saved successfully.

    The UI must assign the result (``window.settings = update_settings(
    ...)``) instead of mutating the live object before saving, so a
    failed save (full disk, invalid value) changes nothing in memory.
    """
    # Reload under the settings lock so a parallel save (another
    # window/CLI) is never overwritten by our stale copy: only the
    # named changes are applied, everything else keeps the newest
    # on-disk value.
    with file_lock(paths, "settings", blocking=True, timeout=10):
        fresh = load_settings(paths) if paths.settings_file.exists() \
            else current
        data = asdict(fresh)
        # Fields the caller explicitly holds in memory but that were
        # never saved (e.g. wizard_done before first save) survive
        # only when named in changes; that is the honest behaviour.
        data.update(changes)
        candidate = Settings.from_dict(data)
        save_settings(paths, candidate)
        return candidate

def _open_append_private(path: Path, base: Path | None = None) -> int:
    """Open/create an owner-only append file, never via a symlink.

    Mode is explicit (fchmod), so umask cannot widen it (item 21),
    and O_NOFOLLOW plus the component check keep a planted link
    from redirecting log/activity writes (item 22).
    """
    path = Path(path)
    check_no_symlink_components(path, base)
    ensure_dir(path.parent, 0o700,
               base=base if base is not None else path.parent.parent)
    check_no_symlink_components(path, base)
    fd = os.open(str(path),
                 os.O_CREAT | os.O_APPEND | os.O_WRONLY
                 | getattr(os, "O_NOFOLLOW", 0), 0o600)
    os.fchmod(fd, 0o600)
    return fd


def setup_logging(paths: Paths) -> logging.Logger:
    paths.ensure_private_dirs()
    logger = logging.getLogger("zssync")
    logger.setLevel(logging.INFO)
    logger.propagate = False
    if not any(isinstance(h, RotatingFileHandler) for h in logger.handlers):
        # Pre-create owner-only + symlink-checked; the handler then
        # appends to a file we already proved is ours.
        os.close(_open_append_private(paths.log_file,
                                      paths.base_for(paths.log_file)))
        handler = RotatingFileHandler(paths.log_file, maxBytes=1_000_000,
                                      backupCount=3, encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        handler.addFilter(_RedactFilter())
        logger.addHandler(handler)
        os.chmod(paths.log_file, 0o600)
    return logger


# ---------------------------------------------------------------------------
# Path safety, error classification, process/log housekeeping.
# Every check below works on realpath() so a symlink cannot smuggle a
# forbidden location (own config, a mount, ~/.ssh) past validation.
# ---------------------------------------------------------------------------

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}$")


def validate_id(value: str, what: str = "id") -> str:
    """Account/folder/remote ids become path components: keep them tame."""
    text = str(value or "")
    if not _ID_RE.match(text) or text in (".", "..") or ".." in text:
        raise ValueError(f"invalid {what}: {value!r}")
    return text


# -- Google own-client wizard helpers (item 49) --------------------------
GOOGLE_DRIVE_SCOPE = "https://www.googleapis.com/auth/drive"
GOOGLE_JUSTIFICATION = ("Drive sync client for my own Google Drive files "
                        "on my Linux computer.")
#: Fixed Google Cloud Console pages the wizard buttons open. Only
#: these exact https URLs are ever opened from the wizard.
GOOGLE_CONSOLE_URLS = {
    "project": "https://console.cloud.google.com/projectcreate",
    "api": "https://console.cloud.google.com/apis/library/drive.googleapis.com",
    "consent": "https://console.cloud.google.com/auth/overview",
    "credentials": "https://console.cloud.google.com/apis/credentials",
}
_GOOGLE_CLIENT_ID_RE = re.compile(
    r"^[0-9]+-[a-z0-9]+\.apps\.googleusercontent\.com$")


def validate_google_client(client_id: str, client_secret: str) -> str | None:
    """None if the pair looks usable, else a translation key.

    Empty pair is allowed (shared client path, with its warning).
    A half-filled pair, a malformed Desktop client_id, or a secret
    with whitespace / implausibly short is refused with an
    understandable message instead of a cryptic Google error later.
    The secret value itself is never logged or returned.
    """
    cid = str(client_id or "").strip()
    secret = str(client_secret or "")
    if not cid and not secret.strip():
        return None
    if bool(cid) != bool(secret.strip()):
        return "err_client_pair"
    if not _GOOGLE_CLIENT_ID_RE.match(cid):
        return "err_client_id_format"
    if len(secret.strip()) < 10 or any(c.isspace() for c in secret.strip()):
        return "err_client_secret_format"
    return None


def real_path(path) -> Path:
    return Path(os.path.realpath(Path(path).expanduser()))


def is_within(path, parent) -> bool:
    """True if realpath(path) is parent itself or inside it."""
    target, base = real_path(path), real_path(parent)
    return target == base or base in target.parents


def paths_overlap(a, b) -> bool:
    """True if either real path contains the other (or they are equal)."""
    return is_within(a, b) or is_within(b, a)


def safe_join(base: Path, relpath: str, *, allow_root: bool = False) -> Path:
    """Join a validated relative path under base, symlink-proof.

    The base is resolved with realpath; every existing component below
    it must be a real directory/file, never a symlink, so a planted
    link cannot redirect pin/restore/cache writes outside the base.
    """
    rel = str(relpath or "").strip().strip("/")
    if rel in ("", "."):
        if allow_root:
            return real_path(base)
        raise ValueError("empty relative path")
    if "\n" in rel or "\r" in rel or "\\" in rel or "\x00" in rel:
        raise ValueError("invalid relative path")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        raise ValueError("relative path must not contain ..")
    base_real = real_path(base)
    current = base_real
    for part in parts:
        current = current / part
        if current.is_symlink():
            raise ValueError(f"symlink in path: {current}")
    target = real_path(base_real.joinpath(*parts))
    if not is_within(target, base_real):
        raise ValueError("path escapes its base directory")
    return base_real.joinpath(*parts)


def filename_trap(name: str) -> str | None:
    """Why a single file name is unsafe to sync, or None if fine.

    Catches names that break or collide on other systems/providers:
    leading/trailing space or dot, backslash, control characters and
    Windows-reserved characters/names.
    """
    text = str(name)
    if not text or text in (".", ".."):
        return "empty-or-dot"
    if text != text.strip() or text.endswith("."):
        return "leading-or-trailing-space-or-dot"
    if "\\" in text or "/" in text:
        return "backslash-or-slash"
    if any(ord(ch) < 32 or ch in '<>:"|?*' for ch in text):
        return "reserved-character"
    stem = text.split(".")[0].upper()
    if stem in ("CON", "PRN", "AUX", "NUL") or re.match(r"^(COM|LPT)[1-9]$", stem):
        return "windows-reserved-name"
    return None


def normalize_name_key(name: str) -> str:
    """Collision key: NFC + casefold (catches NFC/NFD and case twins)."""
    return unicodedata.normalize("NFC", str(name)).casefold()


#: Error classes where automatic retry can never help and must stop
#: until the user fixes something (audit item 5). The app/sync
#: retry schedulers must consult this set, not a hand-kept list.
NON_RETRYABLE_ERROR_KEYS = frozenset({
    "err_max_delete", "err_disk_full", "err_cloud_full",
    "err_token_expired", "err_auth_expired", "err_resync_needed",
    "err_local_empty", "err_remote_empty", "err_preview_stale",
    "err_cache_dirty", "err_rclone_checksum", "err_rclone_missing",
    "err_rclone_too_old",
})


def is_retryable_error(error_key: str) -> bool:
    """False for classes auto-retry must not loop on (item 5)."""
    return str(error_key or "") not in NON_RETRYABLE_ERROR_KEYS


def classify_error(text: str) -> str:
    """Map rclone/provider output to a bilingual message key.

    Order matters: max-delete first (its log tail often also
    mentions deletes failing), then local disk, cloud quota, token
    (its own class, item 5), other auth, resync, network. Phrases
    cover the real rclone/provider wordings (Drive
    storageQuotaExceeded, OneDrive quotaLimitReached, Box
    storage_limit_exceeded, MEGA over quota, bisync max-delete
    aborts, ENOSPC/EDQUOT), not just the generic words.
    """
    low = (text or "").lower()
    if any(s in low for s in (
            "max-delete", "max delete", "too many deletes",
            "delete limit reached", "deletes exceed",
            "exceeded the --max-delete", "maxdelete")):
        return "err_max_delete"
    if any(s in low for s in (
            "no space left", "disk full", "not enough space on",
            "enospc", "edquot", "disk quota exceeded",
            "insufficient disk space", "not enough disk space",
            "no space on device", "write failed: no space")):
        return "err_disk_full"
    if any(s in low for s in (
            "quota", "storage full", "insufficient storage",
            "over quota", "account is full", "not enough quota",
            "storagequotaexceeded", "quotalimitreached",
            "storage_limit_exceeded", "dailylimitexceeded",
            "insufficientstorage", "account storage full",
            "not enough storage")) or re.search(
            r"\b(?:http|status|error|code)[^\d]{0,20}507\b", low):
        return "err_cloud_full"
    if any(s in low for s in (
            "invalid_grant", "token expired", "token has expired",
            "expired token", "invalid_token", "expired_token",
            "refresh token", "oauth token", "token revoked",
            "token has been expired or revoked", "invalid credentials"
            " (token", "access token expired", "token is expired")):
        return "err_token_expired"
    if any(s in low for s in (
            "must run --resync", "run bisync with --resync",
            "resync is required", "--resync to recover",
            "cannot find prior listings")):
        return "err_resync_needed"
    if any(s in low for s in (
            "unauthorized", "authentication failed", "login failed",
            "invalid password", "wrong password", "access denied",
            "permission denied", "not authenticated",
            "invalid credentials")) or re.search(
            r"\b(?:http|status|error|code)[^\d]{0,20}(?:401|403)\b"
            r"|\b401 unauthorized\b|\b403 forbidden\b", low):
        return "err_auth_expired"
    if any(s in low for s in (
            "connection refused", "no such host",
            "network is unreachable", "i/o timeout",
            "connection reset", "temporary failure",
            "dial tcp", "tls handshake", "network timeout",
            "connection timed out", "server misbehaving")):
        return "err_network"
    return "err_sync_failed"


def kill_process_group(proc, grace_seconds: float = 5.0) -> bool:
    """Terminate a mount process group; no orphan rclone left behind.

    Mounts are started with start_new_session=True, so the child is a
    process-group leader: SIGTERM the group, wait, then SIGKILL.
    Returns True if the process is confirmed dead (or already was).
    """
    if proc is None:
        return True
    try:
        if proc.poll() is not None:
            return True
    except Exception:
        pass
    pid = getattr(proc, "pid", None)
    sent_group = False
    if pid:
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(os.getpgid(pid), sig)
                sent_group = True
            except (ProcessLookupError, PermissionError, OSError):
                break
            try:
                proc.wait(timeout=grace_seconds)
                return True
            except Exception:
                continue
    if not sent_group:
        for method in ("terminate", "kill"):
            fn = getattr(proc, method, None)
            if callable(fn):
                try:
                    fn()
                except Exception:
                    pass
            try:
                proc.wait(timeout=grace_seconds)
                return True
            except Exception:
                continue
    try:
        return proc.poll() is not None
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Sleep preparation (item 47).
#
# A desktop worker stuck in fuse_readdir on an rclone mount can make the
# kernel give up freezing user processes, so suspend fails.  The safe
# sequence is: hold a logind *delay* inhibitor (never block), stop syncs,
# unmount every mount in parallel inside a budget safely below logind's
# default 5 s delay window, then release the inhibitor even on failure.
# Lazy detach is the fallback for a busy/stuck mount.  Dirty VFS cache is
# never deleted here: it stays on disk and uploads after the wake remount.
# ---------------------------------------------------------------------------

SLEEP_UNMOUNT_BUDGET_SECONDS = 3.5


@dataclass
class SleepUnmountResult:
    account_id: str
    ok: bool
    dirty_count: int = 0
    reason: str = ""
    elapsed: float = 0.0


def prepare_mounts_for_sleep(account_ids, unmount, dirty_count=None,
                             timeout: float = SLEEP_UNMOUNT_BUDGET_SECONDS,
                             logger=None) -> list[SleepUnmountResult]:
    """Unmount all mounts in parallel; always return by ``timeout``.

    ``unmount(account_id, remaining_seconds)`` performs one bounded
    unmount.  A worker that ignores its budget is reported as timed out
    and left as a daemon thread: releasing sleep must not wait for it.
    Results are in input order and contain no file names or secrets.
    """
    ids = list(dict.fromkeys(str(i) for i in (account_ids or []) if str(i)))
    if not ids:
        return []
    budget = max(0.05, float(timeout))
    deadline = time.monotonic() + budget
    results: dict[str, SleepUnmountResult] = {}
    guard = threading.Lock()

    def one(account_id: str) -> None:
        started = time.monotonic()
        dirty = 0
        try:
            if dirty_count is not None:
                dirty = max(0, int(dirty_count(account_id) or 0))
        except Exception:
            # Unknown dirty state is treated as dirty for reporting;
            # unmount still proceeds and cache is never deleted.
            dirty = 1
            if logger is not None:
                logger.warning(
                    "sleep: dirty-cache check failed for %s; "
                    "cache left untouched", account_id)
        if logger is not None:
            logger.info("sleep: unmount %s started", account_id)
        try:
            remaining = max(0.01, deadline - time.monotonic())
            unmount(account_id, remaining)
            result = SleepUnmountResult(
                account_id, True, dirty, "unmounted",
                time.monotonic() - started)
        except Exception as exc:  # reason only, never raw details/secrets
            reason = str(getattr(exc, "key", "") or type(exc).__name__)
            result = SleepUnmountResult(
                account_id, False, dirty, reason,
                time.monotonic() - started)
        with guard:
            results[account_id] = result
        if logger is not None:
            logger.info(
                "sleep: unmount %s ok=%s dirty=%d reason=%s elapsed=%.2fs",
                account_id, result.ok, result.dirty_count,
                result.reason, result.elapsed)

    threads = [threading.Thread(target=one, args=(i,), daemon=True,
                                name=f"zssync-sleep-{i}") for i in ids]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(max(0.0, deadline - time.monotonic()))
    ordered = []
    for account_id in ids:
        with guard:
            result = results.get(account_id)
        if result is None:
            result = SleepUnmountResult(
                account_id, False, 0, "timeout", budget)
            if logger is not None:
                logger.warning(
                    "sleep: unmount %s timed out after %.2fs; "
                    "releasing sleep anyway", account_id, budget)
        ordered.append(result)
    return ordered


def summarize_mount_command(cmd) -> str:
    """Short, secret-free mount log line (no giant exclude list)."""
    parts=[str(x) for x in (cmd or [])]
    remote=mountpoint=""
    if "mount" in parts:
        i=parts.index("mount")
        if i+1<len(parts): remote=parts[i+1]
        if i+2<len(parts): mountpoint=parts[i+2]
    excludes=sum(1 for x in parts if x=="--exclude")
    return f"remote={remote} mountpoint={mountpoint} excludes={excludes}"


def rotate_log_file(path: Path, max_bytes: int = 1_000_000,
                    keep: int = 3) -> bool:
    """Size-rotate an rclone log (the app log rotates via its handler)."""
    path = Path(path)
    try:
        check_no_symlink_components(path, path.parent.parent)
        if not path.exists():
            return False
        if path.stat().st_size <= max_bytes:
            return False
        for index in range(keep - 1, 0, -1):
            older = path.with_name(f"{path.name}.{index}")
            newer = path.with_name(f"{path.name}.{index + 1}")
            if newer.is_symlink():
                newer.unlink()  # never rename over a planted link
            if older.exists() and not older.is_symlink():
                os.replace(older, newer)
                os.chmod(newer, 0o600)
        first = path.with_name(f"{path.name}.1")
        if first.is_symlink():
            first.unlink()
        os.replace(path, first)
        os.chmod(first, 0o600)
        os.close(_open_append_private(path, path.parent.parent))
        return True
    except OSError:
        return False


def rotate_logs(paths: Paths) -> int:
    rotated = 0
    try:
        candidates = list(paths.log_dir.glob("*.log"))
    except OSError:
        return 0
    for log_file in candidates:
        if rotate_log_file(log_file):
            rotated += 1
    return rotated


def cache_limit_per_account_gb(settings: Settings, account_count: int) -> float:
    """Global space limit shared between accounts (never multiplied)."""
    count = max(1, int(account_count or 1))
    return float(settings.cache_max_gb) / count


def cache_usage(paths: Paths, account_ids) -> dict:
    """Per-account + total VFS cache bytes (pinned copies excluded)."""
    per_account = {}
    for account_id in account_ids:
        try:
            validate_id(str(account_id), "account id")
        except ValueError:
            continue
        per_account[str(account_id)] = directory_size(
            paths.cache_dir / str(account_id))
    return {"per_account": per_account,
            "total": sum(per_account.values())}


def cache_breakdown(paths: Paths, account_ids, limit: int = 15) -> dict:
    """What fills the VFS cache (item 33): totals + largest files.

    Local metadata only (stat of cache files); never reads cloud
    contents, so listing this cannot trigger a download.
    """
    usage = cache_usage(paths, account_ids)
    largest: list[tuple[int, str]] = []
    for account_id in account_ids or []:
        try:
            validate_id(str(account_id), "account id")
        except ValueError:
            continue
        base = paths.cache_dir / str(account_id)
        if base.is_symlink() or not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = [d for d in dirnames
                           if not Path(dirpath, d).is_symlink()]
            for name in filenames:
                fpath = Path(dirpath) / name
                try:
                    if fpath.is_symlink():
                        continue
                    size = fpath.stat().st_size
                except OSError:
                    continue
                rel = fpath.relative_to(base).as_posix()
                # VFS cache layout: vfs/<remote>/<cloud path>
                parts = rel.split("/", 2)
                shown = parts[2] if len(parts) == 3 and parts[0] == "vfs" \
                    else rel
                largest.append((size, f"{account_id}: {shown}"))
    largest.sort(reverse=True)
    return {"per_account": usage["per_account"], "total": usage["total"],
            "pinned": directory_size(paths.pinned_dir)
            if not paths.pinned_dir.is_symlink() else 0,
            "largest": largest[:max(0, int(limit))]}


def dirty_cache_entries(paths: Paths, account_id: str) -> list[str]:
    """Cloud-relative paths whose VFS cache copy is not uploaded yet.

    rclone marks them in ``vfsMeta/<remote>/<path>.json`` with
    ``"Dirty": true``. Fail-closed (audit item 6): an unreadable or
    unparsable meta file counts as dirty too -- if we cannot prove
    the upload happened, the cache copy may be the only one.
    """
    validate_id(str(account_id), "account id")
    base = paths.cache_dir / str(account_id)
    if base.is_symlink() or not base.is_dir():
        return []
    meta_root = base / "vfsMeta"
    dirty: list[str] = []
    if meta_root.is_symlink() or not meta_root.is_dir():
        return []
    for dirpath, dirnames, filenames in os.walk(meta_root):
        dirnames[:] = [d for d in dirnames
                       if not Path(dirpath, d).is_symlink()]
        for name in filenames:
            if not name.endswith(".json"):
                continue
            meta = Path(dirpath) / name
            if meta.is_symlink():
                dirty.append(meta.relative_to(meta_root).as_posix())
                continue
            try:
                data = json.loads(meta.read_text(encoding="utf-8"))
                is_dirty = not isinstance(data, dict) or \
                    bool(data.get("Dirty"))
            except (OSError, ValueError):
                is_dirty = True
            if is_dirty:
                rel = meta.relative_to(meta_root).as_posix()
                # vfsMeta/<remote>/<cloud path>.json -> <cloud path>
                parts = rel.split("/", 1)
                shown = parts[1] if len(parts) == 2 else rel
                dirty.append(shown[:-len(".json")]
                             if shown.endswith(".json") else shown)
    return sorted(dirty)


def cache_file_is_dirty(paths: Paths, account_id: str,
                        relpath: str) -> bool:
    """True if this one cached file still waits for upload.

    For the free-up-space path: removing a dirty cache entry would
    lose the only copy, exactly like clearing the whole cache.
    """
    rel = str(relpath or "").strip().strip("/")
    return any(entry == rel or entry.endswith("/" + rel)
               for entry in dirty_cache_entries(paths, account_id))


def clear_account_cache(paths: Paths, account_id: str) -> int:
    """Delete one account's VFS cache contents; bytes freed.

    Caller must ensure the account is unmounted. Symlinks are never
    followed; pinned copies live elsewhere and are untouched.
    Dirty (not yet uploaded) cache is NEVER cleared (audit item 6):
    ZsSyncError(err_cache_dirty) is raised and nothing is deleted,
    because that copy may be the only one after a token expiry or
    network loss.
    """
    validate_id(str(account_id), "account id")
    base = paths.cache_dir / str(account_id)
    check_no_symlink_components(base, paths.base_for(base))
    if not base.is_dir():
        return 0
    dirty = dirty_cache_entries(paths, account_id)
    if dirty:
        raise ZsSyncError("err_cache_dirty", count=len(dirty))
    freed = directory_size(base)
    for dirpath, dirnames, filenames in os.walk(base, topdown=False):
        for name in filenames:
            try:
                Path(dirpath, name).unlink()
            except OSError:
                pass
        for name in dirnames:
            target = Path(dirpath, name)
            try:
                if target.is_symlink():
                    target.unlink()
                else:
                    target.rmdir()
            except OSError:
                pass
    return freed


def remote_section_names(config_file: Path) -> list[str]:
    """Section names only -- token/password values are never read here."""
    try:
        text = Path(config_file).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    names = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            names.append(stripped[1:-1].strip())
    return names


_REMOTE_OPTION_WHITELIST = {"type", "remote", "drive_id", "drive_type",
                            "scope"}


def remote_option(config_file: Path, remote: str, key: str) -> str | None:
    """One whitelisted non-secret option (type/remote/drive_id/...).

    Anything else (token, password, client_secret) is refused outright,
    so this can never become a secret-reading back door.
    """
    if key not in _REMOTE_OPTION_WHITELIST:
        raise ValueError(f"refusing to read rclone option {key!r}")
    try:
        text = Path(config_file).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    section = None
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            if section == remote:
                return None
            section = line[1:-1].strip()
        elif section == remote:
            match = re.match(rf"{re.escape(key)}\s*=\s*(.+?)\s*$", line)
            if match:
                return match.group(1)
    return None


_REMOTE_OPTION_WRITE_RE = re.compile(r"^[A-Za-z0-9_]+$")


def set_remote_options(config_file: Path, remote: str,
                       options: dict) -> None:
    """Set keys inside one remote's section, atomically, mode 0600.

    Used to persist secrets (client_secret, obscured passwords) that
    must never travel in argv: the non-interactive config flow takes
    them from the environment, which rclone does not write back to
    the config file, so ZsSync writes them itself. Other sections
    and keys are preserved byte-for-byte. Values must be single-line.
    """
    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$", str(remote or "")):
        raise ValueError("invalid remote name")
    clean = {}
    for key, value in (options or {}).items():
        if not _REMOTE_OPTION_WRITE_RE.match(str(key)):
            raise ValueError(f"invalid rclone option {key!r}")
        value = "" if value is None else str(value)
        if "\n" in value or "\r" in value:
            raise ValueError("rclone option value must be single-line")
        clean[str(key)] = value
    if not clean:
        return
    config_file = Path(config_file)
    if config_file.is_symlink():
        raise OSError("refusing symlinked rclone config")
    try:
        text = config_file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    lines = text.splitlines()
    out, section, seen, done = [], None, False, set()
    for raw in lines:
        stripped = raw.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            if section == remote:
                for key, value in clean.items():
                    if key not in done:
                        out.append(f"{key} = {value}")
                        done.add(key)
            section = stripped[1:-1].strip()
            seen = seen or section == remote
            out.append(raw)
            continue
        if section == remote:
            match = re.match(r"([A-Za-z0-9_]+)\s*=", stripped)
            if match and match.group(1) in clean:
                key = match.group(1)
                if key not in done:
                    out.append(f"{key} = {clean[key]}")
                    done.add(key)
                continue  # drop duplicates of a key we just set
        out.append(raw)
    if section == remote:
        for key, value in clean.items():
            if key not in done:
                out.append(f"{key} = {value}")
                done.add(key)
    if not seen:
        if out and out[-1].strip():
            out.append("")
        out.append(f"[{remote}]")
        for key, value in clean.items():
            out.append(f"{key} = {value}")
    _atomic_write(config_file, "\n".join(out) + "\n", 0o600,
                  base=config_file.parent.parent)


def remote_section_fingerprint(config_file: Path, remote: str) -> str | None:
    """Hash of a remote's section, to prove we created/changed it.

    Only the digest leaves this function; the section text (which may
    hold a token) is never returned or logged.
    """
    try:
        text = Path(config_file).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    section, lines = None, []
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            if section == remote:
                break
            section = line[1:-1].strip()
            continue
        if section == remote and line:
            lines.append(line)
    if section != remote and not lines:
        return None
    if not lines and remote not in remote_section_names(config_file):
        return None
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Mount state (read from /proc/mounts; never lists the cloud folder, so
# checking state cannot trigger a download)
# ---------------------------------------------------------------------------

class State(Enum):
    NOT_CONNECTED = "not_connected"
    CONNECTED = "connected"
    MOUNTED = "mounted"
    STALE = "stale"


def _unescape_mount_field(value: str) -> str:
    return (value.replace("\\040", " ").replace("\\011", "\t")
                 .replace("\\012", "\n").replace("\\134", "\\"))


def parse_mounts(text: str) -> list[tuple[str, str, str]]:
    """Return (source, mount_point, fs_type) rows from /proc/mounts text."""
    rows = []
    for line in (text or "").splitlines():
        parts = line.split()
        if len(parts) >= 3:
            rows.append((_unescape_mount_field(parts[0]),
                         _unescape_mount_field(parts[1]), parts[2]))
    return rows


def find_mount(mount_point: Path, mounts_text: str | None = None) -> tuple[str, str] | None:
    """(source, fs_type) if mount_point is a mount, else None."""
    if mounts_text is None:
        try:
            mounts_text = Path("/proc/mounts").read_text(encoding="utf-8", errors="replace")
        except OSError:
            return None
    target = str(Path(mount_point).expanduser())
    target_real = str(real_path(mount_point))
    for source, point, fs_type in parse_mounts(mounts_text):
        if point == target or str(real_path(point)) == target_real:
            return source, fs_type
    return None


def is_mounted(mount_point: Path, mounts_text: str | None = None) -> bool:
    return find_mount(mount_point, mounts_text) is not None


def mount_is_stale(mount_point: Path) -> bool:
    """True if mounted but the FUSE endpoint no longer answers.

    Only stat() on the mount point itself is used, never a directory
    listing, so this cannot download file contents.
    """
    try:
        os.stat(mount_point)
        return False
    except OSError:
        return True


# ---------------------------------------------------------------------------
# Old instance / duplicate mount detection (audit items 10/45).
# Core logic only: the UI decides what to show/stop. Processes come
# from /proc cmdlines (exact argv, no shell parsing) or from a
# `ps -eo pid=,args=` style listing for tests/diagnostics.
# ---------------------------------------------------------------------------

def parse_process_list(text: str) -> list[dict]:
    """[{pid, argv, cmdline}] from `ps -eo pid=,args=` output."""
    processes = []
    for line in (text or "").splitlines():
        match = re.match(r"\s*(\d+)\s+(.*\S)\s*$", line)
        if not match:
            continue
        cmdline = match.group(2)
        try:
            argv = shlex.split(cmdline)
        except ValueError:
            argv = cmdline.split()
        processes.append({"pid": int(match.group(1)), "argv": argv,
                          "cmdline": cmdline})
    return processes


def processes_from_proc(proc_root: Path | str = "/proc") -> list[dict]:
    """[{pid, argv, cmdline}] from /proc/<pid>/cmdline (own user).

    Unreadable entries (other users, vanished processes) are
    skipped; an empty cmdline (kernel thread / zombie) is not a
    ZsSync or rclone process.
    """
    processes = []
    try:
        entries = list(Path(proc_root).iterdir())
    except OSError:
        return []
    for entry in entries:
        if not entry.name.isdigit():
            continue
        try:
            raw = (entry / "cmdline").read_bytes()
        except OSError:
            continue
        argv = [part.decode("utf-8", "replace")
                for part in raw.split(b"\x00") if part]
        if argv:
            processes.append({"pid": int(entry.name), "argv": argv,
                              "cmdline": " ".join(argv)})
    return processes


def find_zssync_processes(processes, exclude_pid: int | None = None
                          ) -> list[dict]:
    """Running ZsSync instances (old copy after an upgrade, item 45)."""
    found = []
    for proc in processes or []:
        if exclude_pid is not None and proc.get("pid") == exclude_pid:
            continue
        argv = [str(a) for a in proc.get("argv") or []]
        names = [Path(a).name for a in argv]
        if any(name in ("zssync", "zssync.py") for name in names) or \
                any(a in ("zssync", "zssync_app")
                    and i > 0 and argv[i - 1] == "-m"
                    for i, a in enumerate(argv)):
            found.append(proc)
    return found


def find_rclone_mount_processes(processes) -> list[dict]:
    """[{pid, remote, mount_point, config}] for `rclone mount` procs."""
    found = []
    for proc in processes or []:
        argv = [str(a) for a in proc.get("argv") or []]
        if len(argv) < 4 or Path(argv[0]).name != "rclone" \
                or argv[1] != "mount":
            continue
        remote = argv[2].rstrip(":")
        mount_point = argv[3]
        config = None
        if "--config" in argv:
            index = argv.index("--config")
            if index + 1 < len(argv):
                config = argv[index + 1]
        found.append({"pid": proc.get("pid"), "remote": remote,
                      "mount_point": mount_point, "config": config})
    return found


def detect_duplicate_mounts(processes, mounts_text: str | None = None,
                            known_mount_points=None) -> dict:
    """Duplicate/orphan mount report (items 10/45), core logic only.

    - duplicate_remotes: same remote mounted by >1 rclone process
      (the 45. tétel double-Drive-mount after an upgrade);
    - duplicate_mount_points: >1 process on one mount point;
    - orphan_mounts: fuse.rclone mounts in /proc/mounts with no
      matching rclone process, or (when known_mount_points is
      given) a mount point ZsSync does not own;
    - stale_processes: rclone mount processes whose mount point is
      not actually mounted any more.
    """
    mounts = find_rclone_mount_processes(processes)
    by_remote: dict[str, list[dict]] = {}
    by_point: dict[str, list[dict]] = {}
    for mount in mounts:
        by_remote.setdefault(mount["remote"], []).append(mount)
        by_point.setdefault(mount["mount_point"], []).append(mount)
    report = {
        "duplicate_remotes": {k: v for k, v in by_remote.items()
                              if len(v) > 1},
        "duplicate_mount_points": {k: v for k, v in by_point.items()
                                   if len(v) > 1},
        "orphan_mounts": [],
        "stale_processes": [],
    }
    if mounts_text is None:
        try:
            mounts_text = Path("/proc/mounts").read_text(
                encoding="utf-8", errors="replace")
        except OSError:
            mounts_text = ""
    live_points = set()
    known = None if known_mount_points is None else {
        str(Path(p).expanduser()) for p in known_mount_points}
    process_points = {m["mount_point"] for m in mounts}
    for source, point, fs_type in parse_mounts(mounts_text):
        if fs_type != "fuse.rclone":
            continue
        live_points.add(point)
        if point not in process_points or \
                (known is not None and point not in known):
            report["orphan_mounts"].append(
                {"source": source, "mount_point": point})
    for mount in mounts:
        if mount["mount_point"] not in live_points:
            report["stale_processes"].append(mount)
    return report


# ---------------------------------------------------------------------------
# rclone config: we only ever check that our remote exists and is a Drive
# remote. Token values are never read into logs or returned to the UI.
# ---------------------------------------------------------------------------

def remote_type(config_file: Path, remote: str) -> str | None:
    """The rclone backend type of ``remote`` in the config, or None.

    Only the ``type =`` line is read; token/password values are never
    returned or logged.
    """
    try:
        text = Path(config_file).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    section = None
    seen_section = False
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("[") and line.endswith("]"):
            if section == remote and seen_section:
                return None  # section existed but had no type line
            section = line[1:-1].strip()
            seen_section = section == remote
        elif section == remote:
            match = re.match(r"type\s*=\s*(\S+)\s*$", line)
            if match:
                return match.group(1)
    return None


def remote_exists(config_file: Path, remote: str = REMOTE_NAME,
                  expected_type: str | None = "drive") -> bool:
    """True if ``remote`` exists; expected_type=None accepts any backend."""
    found = remote_type(config_file, remote)
    if expected_type is None:
        if found is not None:
            return True
        # A section without a type line still counts as existing here.
        try:
            text = Path(config_file).read_text(encoding="utf-8", errors="replace")
        except OSError:
            return False
        return any(line.strip() == f"[{remote}]" for line in text.splitlines())
    return found == expected_type


def harden_config_permissions(paths: Paths) -> None:
    paths.ensure_private_dirs()
    if paths.rclone_config.exists():
        # Never chmod through a symlink (that would change the
        # target's permissions and bless a redirected config).
        check_no_symlink_components(
            paths.rclone_config, paths.base_for(paths.rclone_config))
        os.chmod(paths.rclone_config, 0o600)


# ---------------------------------------------------------------------------
# Activity log: what was synced / pinned / shared, newest first in the UI.
# Details are redacted before writing; the file is owner-only and rotated
# by size so it can never grow without bound.
# ---------------------------------------------------------------------------

_ACTIVITY_MAX_BYTES = 1_000_000
_ACTIVITY_KEEP_LINES = 500


def log_activity(paths: Paths, kind: str, detail: str,
                 account_id: str | None = None) -> None:
    entry = {
        "ts": time.time(),
        "kind": str(kind),
        "detail": redact(str(detail))[:500],
        "account_id": account_id,
    }
    try:
        paths.ensure_private_dirs()
        lock = FileLock(paths, "state-activity", blocking=True, timeout=2)
        if not lock.acquire():
            return
        try:
            _log_activity_locked(paths, entry)
        finally:
            lock.release()
    except OSError:
        pass  # activity logging must never break the actual operation


def _log_activity_locked(paths: Paths, entry: dict) -> None:
    try:
        base = paths.base_for(paths.activity_file)
        fd = _open_append_private(paths.activity_file, base)
        try:
            # One write() of the whole line: no interleaved halves.
            os.write(fd, (json.dumps(entry, ensure_ascii=False)
                          + "\n").encode("utf-8"))
        finally:
            os.close(fd)
        if paths.activity_file.stat().st_size > _ACTIVITY_MAX_BYTES:
            lines = paths.activity_file.read_text(
                encoding="utf-8", errors="replace").splitlines()
            _atomic_write(paths.activity_file,
                          "\n".join(lines[-_ACTIVITY_KEEP_LINES:]) + "\n",
                          0o600, base=base)
    except OSError:
        pass  # activity logging must never break the actual operation



# rclone mount INFO lines (v1.76.1) that mean a real file transfer.
# Examples:
#   2026/12/23 20:46:01 INFO  : file.xlsx: Copied (replaced existing)
#   2026/12/23 20:46:02 INFO  : file.xlsx: vfs cache: upload succeeded
#   2026/12/23 20:45:10 INFO  : photo.jpg: vfs cache: downloaded to cache
#   2026/12/23 20:47:00 INFO  : old.txt: Deleted
_RCLONE_LOG_RE = re.compile(
    r"^(\d{4}/\d{2}/\d{2} \d{2}:\d{2}:\d{2})\s+"
    r"(?:INFO|NOTICE|ERROR)\s*:\s*(.+)$")
_RCLONE_EVENT_RES = (
    ("upload", re.compile(r"^(.+?): vfs cache: upload succeeded\b")),
    ("download", re.compile(r"^(.+?): vfs cache: downloaded\b")),
    ("copied", re.compile(r"^(.+?): Copied \(")),
    ("deleted", re.compile(r"^(.+?): Deleted\b")),
    ("upload", re.compile(r"^(.+?): vfs cache: queuing for upload\b")),
)


def parse_rclone_mount_log(text: str, account_id: str | None = None,
                           limit: int = 200) -> list[dict]:
    """Transfer events from an rclone mount log, newest first.

    Only finished/queued transfers are reported (never raw log noise),
    paths are secret-redacted, and consecutive duplicates (Copied +
    upload succeeded for the same file within the same minute) are
    collapsed to one entry.
    """
    events: list[dict] = []
    for line in (text or "").splitlines():
        match = _RCLONE_LOG_RE.match(line.strip())
        if not match:
            continue
        stamp, rest = match.groups()
        for kind, pattern in _RCLONE_EVENT_RES:
            found = pattern.match(rest)
            if not found:
                continue
            path = redact(found.group(1).strip())[:300]
            try:
                ts = time.mktime(time.strptime(stamp, "%Y/%m/%d %H:%M:%S"))
            except (ValueError, OverflowError):
                ts = 0.0
            events.append({"ts": ts, "kind": kind, "detail": path,
                           "account_id": account_id, "source": "mount"})
            break
    deduped: list[dict] = []
    for event in events:
        if deduped and deduped[-1]["detail"] == event["detail"] \
                and abs(deduped[-1]["ts"] - event["ts"]) <= 120 \
                and {deduped[-1]["kind"], event["kind"]} <= \
                {"upload", "copied"}:
            # Copied + upload succeeded = one upload; keep the later.
            deduped[-1] = event if event["kind"] == "upload" else deduped[-1]
            continue
        deduped.append(event)
    return list(reversed(deduped[-max(0, int(limit)):]))


def read_mount_activity(paths: Paths, account_ids, limit: int = 200,
                        tail_bytes: int = 262144) -> list[dict]:
    """Transfer events from every account's rclone mount log.

    Reads only the tail of each log (resource-friendly); a missing log
    (account never mounted) simply contributes nothing.
    """
    events: list[dict] = []
    for account_id in account_ids or []:
        try:
            validate_id(str(account_id), "account id")
        except ValueError:
            continue
        log_path = paths.log_dir / f"rclone-{account_id}.log"
        try:
            with open(log_path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - tail_bytes))
                text = fh.read().decode("utf-8", errors="replace")
        except OSError:
            continue
        events.extend(parse_rclone_mount_log(text, str(account_id),
                                             limit=limit))
    events.sort(key=lambda e: e.get("ts") or 0, reverse=True)
    return events[:max(0, int(limit))]


def find_app_icon(base: Path | None = None) -> Path | None:
    """ZsSync's own PNG icon (tray/notification/window), or None.

    PNG first: Qt tray icons from SVG need the QtSvg plugin, which is
    not always installed -- that is how the generic gear/lightbulb
    appeared on the target machine (item 15). SVG is the last resort.
    """
    root = Path(base) if base is not None else Path(__file__).resolve().parent
    candidates = [
        root / "assets" / "zssync-64.png",
        root / "assets" / "zssync.png",
        Path.home() / ".local" / "lib" / "zssync" / "assets" / "zssync-64.png",
        Path("/usr/lib/zssync/assets/zssync-64.png"),
        Path("/usr/share/icons/hicolor/64x64/apps/zssync.png"),
        Path.home() / ".local" / "share" / "icons" / "hicolor"
        / "64x64" / "apps" / "zssync.png",
        root / "assets" / "zssync.svg",
        Path("/usr/share/icons/hicolor/scalable/apps/zssync.svg"),
    ]
    for cand in candidates:
        try:
            if cand.is_file():
                return cand
        except OSError:
            continue
    return None


def read_activity(paths: Paths, limit: int = 200) -> list[dict]:
    """Newest entries first; corrupt lines are skipped."""
    try:
        lines = paths.activity_file.read_text(
            encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []
    entries = []
    for line in reversed(lines):
        if len(entries) >= max(0, int(limit)):
            break
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            entries.append(item)
    return entries


# ---------------------------------------------------------------------------
# Command building. Always argument lists, never a shell, so paths with
# spaces or quotes cannot inject anything. Secrets are never arguments:
# client_id/client_secret are written to the owner-only rclone config by
# rclone itself via stdin-fed config creation (see build_connect_command).
# ---------------------------------------------------------------------------

#: ZsSync ships its own pinned rclone (vendor/rclone/, MIT licence,
#: SHA256 recorded in vendor/rclone/SHA256SUMS). The system rclone is
#: never used when the bundled copy exists: distribution packages can
#: be years older (Linux Mint shipped v1.60.1 while ZsSync is tested
#: with v1.76.1), and an old rclone's interactive sign-in question
#: sequence silently breaks account connection.
BUNDLED_RCLONE_VERSION = "1.76.1"
MIN_RCLONE_VERSION = (1, 68, 0)
#: SHA256 of the bundled binary (vendor/rclone/SHA256SUMS), verified
#: at runtime before first use (audit item 23): a damaged/replaced
#: binary is refused honestly instead of being executed.
BUNDLED_RCLONE_SHA256 = (
    "61cf690cecc327eb3d9cfa0fcb2555f1a068c580ab59ae2bbd87f15ddd9c2192")


def bundled_rclone_path(base: Path | None = None) -> Path:
    """Where the bundled rclone lives, relative to this module.

    Works for every layout: source tree / tarball install
    (~/.local/lib/zssync/vendor/rclone/rclone) and .deb
    (/usr/lib/zssync/vendor/rclone/rclone).
    """
    root = Path(base) if base is not None else Path(__file__).resolve().parent
    return root / "vendor" / "rclone" / "rclone"


def find_binary(name: str) -> str | None:
    if name == "rclone":
        # Bundled copy only, never the system rclone (audit item
        # 23): a missing/broken bundled binary is an honest
        # err_rclone_missing at resolve time, not a silent fallback
        # to an untested distribution build.
        bundled = bundled_rclone_path()
        if bundled.is_file() and not bundled.is_symlink() and \
                os.access(bundled, os.X_OK):
            return str(bundled)
        return None
    return shutil.which(name)


_RCLONE_CHECKSUM_CACHE: dict[tuple, bool] = {}


def verify_bundled_rclone(path: Path | str | None = None,
                          expected: str = BUNDLED_RCLONE_SHA256) -> bool:
    """True only if the binary's SHA256 matches the pinned value.

    Cached by (path, size, mtime) so the ~70 MB hash runs once per
    process/install, not per operation. A symlink is never trusted
    as the bundled binary.
    """
    target = Path(path) if path is not None else bundled_rclone_path()
    try:
        if target.is_symlink() or not target.is_file():
            return False
        stat = target.stat()
    except OSError:
        return False
    key = (str(target), stat.st_size, stat.st_mtime_ns, expected)
    if key in _RCLONE_CHECKSUM_CACHE:
        return _RCLONE_CHECKSUM_CACHE[key]
    digest = hashlib.sha256()
    try:
        with open(target, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        return False
    ok = digest.hexdigest() == expected.lower()
    _RCLONE_CHECKSUM_CACHE.clear()
    _RCLONE_CHECKSUM_CACHE[key] = ok
    return ok


def parse_rclone_version(text: str) -> tuple[int, int, int] | None:
    """(major, minor, patch) from `rclone version` output, or None."""
    match = re.search(r"rclone\s+v(\d+)\.(\d+)\.(\d+)", text or "")
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def check_rclone_version(rclone_bin: str, runner) -> str:
    """Refuse a too-old rclone with an understandable bilingual error.

    Returns the detected version string. A binary that does not exist
    at all is the caller's err_rclone_missing case; here an existing
    but ancient rclone (the Mint v1.60.1 failure) is stopped before
    it can fail cryptically mid-sign-in.
    """
    try:
        res = runner([rclone_bin, "version"], input_text="", timeout=15)
        output = (res.stdout or "") + (res.stderr or "")
    except Exception:
        output = ""
    found = parse_rclone_version(output)
    required = ".".join(str(part) for part in MIN_RCLONE_VERSION)
    if found is None or found < MIN_RCLONE_VERSION:
        shown = ".".join(str(part) for part in found) if found else "?"
        raise ZsSyncError("err_rclone_too_old", version=shown,
                          required=required)
    return ".".join(str(part) for part in found)


def resolve_rclone_bin(which, runner, owner,
                       check_version: bool = True) -> str:
    """The rclone ZsSync will run: bundled copy, version-checked once.

    ``owner`` caches the checked path (one subprocess per manager, not
    per operation). Managers pass check_version=False only when a
    test injected a fake ``which`` simulating rclone; real runs
    always check. A missing binary is err_rclone_missing; an
    existing but ancient one is err_rclone_too_old (bilingual).
    When the found binary IS the bundled path, its SHA256 is
    verified first (item 23) and a mismatch is err_rclone_checksum
    -- the file is never executed. In real runs find_binary()
    returns only the bundled path, so this always applies; an
    injected test fake at another path keeps the version check.
    """
    found = which("rclone")
    if not found:
        raise ZsSyncError("err_rclone_missing")
    if getattr(owner, "_rclone_checked", None) != found:
        bundled = bundled_rclone_path()
        try:
            is_bundled = Path(found).resolve() == bundled.resolve()
        except OSError:
            is_bundled = str(found) == str(bundled)
        if is_bundled and not verify_bundled_rclone(bundled):
            raise ZsSyncError("err_rclone_checksum")
        if check_version and Path(found).exists():
            check_rclone_version(found, runner)
        owner._rclone_checked = found
    return found


def _fmt_gb(gb: float) -> str:
    return f"{gb:g}G"


#: Providers whose backend reports remote changes (rclone polling).
#: With polling, a long directory cache is both fast (item 20: folder
#: navigation) and fresh (item 12: Date Modified after an edit),
#: because a remote change invalidates the cached listing within the
#: poll interval instead of waiting for the cache to expire.
POLL_CAPABLE_PROVIDERS = ("drive", "onedrive")


def mount_tuning(settings: Settings, provider: str | None = None) -> dict:
    """Directory-cache / poll intervals (minutes) for a mount.

    Poll-capable providers: poll every minute (unless the user asked
    for a longer cloud-check interval) and cache listings for 30
    minutes -- navigation between folders is then served from cache,
    while polling keeps dates/content fresh. Other providers keep
    the user's interval for both, so nothing goes stale for longer
    than the user configured.
    """
    setting = max(1, int(settings.poll_interval_minutes))
    if provider in POLL_CAPABLE_PROVIDERS:
        # Item 38: a web edit/delete must arrive quickly, otherwise
        # the stale local copy can be written back over it. Poll
        # every 30 s (unless the user asked for a longer interval)
        # and keep the directory cache at 5 minutes: navigation is
        # still cached, but nothing stays stale for half an hour.
        if setting <= 5:
            return {"dir_cache_minutes": 5, "poll_minutes": 1,
                    "poll_seconds": 30}
        return {"dir_cache_minutes": max(5, setting),
                "poll_minutes": setting, "poll_seconds": setting * 60}
    return {"dir_cache_minutes": setting, "poll_minutes": setting,
            "poll_seconds": setting * 60}


def build_mount_command(rclone_bin: str, paths: Paths, settings: Settings,
                        remote: str = REMOTE_NAME,
                        provider: str | None = "drive") -> list[str]:
    tuning = mount_tuning(settings, provider)
    cmd = [
        rclone_bin, "mount", f"{remote}:", str(paths.mount_point),
        "--config", str(paths.rclone_config),
        "--vfs-cache-mode", "full",                     # download only on open
        "--vfs-cache-max-size", _fmt_gb(settings.cache_max_gb),
        "--vfs-cache-max-age", f"{int(settings.cache_max_age_hours)}h",
        "--cache-dir", str(paths.cache_dir),
        "--dir-cache-time", f"{tuning['dir_cache_minutes']}m",
        "--poll-interval", f"{tuning.get('poll_seconds', tuning['poll_minutes'] * 60)}s",
        "--attr-timeout", "1s",
        "--vfs-write-back", "0s",
        "--vfs-cache-poll-interval", "1m",
        "--buffer-size", "2M",
        "--vfs-read-chunk-size", "16M",
        "--vfs-read-chunk-size-limit", "64M",
        "--transfers", "2",
        "--checkers", "4",                          # modest memory use
        "--timeout", "5m",
        "--contimeout", "30s",
        "--log-file", str(paths.rclone_log_file),
        "--log-level", "INFO",
        # Owner-only files/dirs inside the mount, whatever the
        # launching process umask is (audit item 21).
        "--umask", "077",
    ]
    # Secret denylist + lock/temporary files never upload through
    # the mount (audit item 7, item 32), in any letter case. The
    # per-account builder in zssync_accounts must use MOUNT_EXCLUDES
    # and --umask 077 exactly the same way.
    for pattern in MOUNT_EXCLUDES:
        cmd += ["--exclude", pattern]
    if settings.bwlimit_mbps and settings.bwlimit_mbps > 0:
        cmd += ["--bwlimit", f"{settings.bwlimit_mbps:g}M"]
    return cmd


#: rclone backends ZsSync drives; their option environment variables
#: (``RCLONE_<BACKEND>_<OPTION>``) must never leak in from the parent
#: process, or an inherited client_id/token would silently override
#: the wizard fields / the owner-only config (proven 2026-12-23).
RCLONE_BACKENDS = ("drive", "onedrive", "box", "mega", "crypt",
                   "webdav", "smb", "sftp")


def oauth_client_env(backend: str, client_id: str,
                     client_secret: str) -> dict:
    """Environment carrying an own OAuth client to ``config create``.

    Backend-level variables (``RCLONE_DRIVE_CLIENT_ID`` etc.), NOT
    ``RCLONE_CONFIG_<REMOTE>_CLIENT_ID``: ZsSync remote names contain
    hyphens (``zssync-drive-<id>``) and rclone does not recognise the
    per-remote variable for such names, so it silently fell back to
    the shared client (0.5.3 bug, the target machine). Backend-level
    variables were proven with the bundled rclone v1.76.1 for drive,
    onedrive and box: the browser redirect carries the own client_id
    and drive skips the shared-client warning question.
    """
    if not client_id:
        return {}
    prefix = "RCLONE_" + str(backend).upper()
    return {f"{prefix}_CLIENT_ID": client_id,
            f"{prefix}_CLIENT_SECRET": client_secret}


def sanitized_rclone_env(env_extra: dict | None = None,
                         base: dict | None = None) -> dict:
    """Parent environment minus every RCLONE_* variable, plus extras.

    Audit item 12: the old prefix list let ``RCLONE_RC*`` (an
    unauthenticated local RC server that can dump the config),
    ``RCLONE_DUMP_HEADERS`` (Authorization into the log),
    ``RCLONE_DRY_RUN`` (silent non-sync) and every other global
    option through. Now EVERY inherited ``RCLONE_``-prefixed
    variable is dropped, whatever it is. ``env_extra`` is applied
    afterwards, but even there only the variables ZsSync itself
    sets may pass: the own-OAuth-client pair per backend
    (``RCLONE_<BACKEND>_CLIENT_ID/SECRET``). Any other RCLONE_*
    in env_extra is dropped too, fail-closed; a ``None`` value
    deletes the key.
    """
    env = dict(os.environ if base is None else base)
    for key in list(env):
        if str(key).upper().startswith("RCLONE_"):
            del env[key]
    allowed = {f"RCLONE_{b.upper()}_{suffix}"
               for b in RCLONE_BACKENDS
               for suffix in ("CLIENT_ID", "CLIENT_SECRET")}
    # Own NAS / MEGA sign-in: address and user name travel via the
    # environment during config creation (never argv). Passwords
    # are NOT allowed here: they are persisted obscured afterwards.
    allowed |= {"RCLONE_MEGA_USER", "RCLONE_WEBDAV_URL",
                "RCLONE_WEBDAV_USER", "RCLONE_SMB_HOST",
                "RCLONE_SMB_USER", "RCLONE_SFTP_HOST",
                "RCLONE_SFTP_USER"}
    for key, value in (env_extra or {}).items():
        if value is None:
            env.pop(key, None)
        elif str(key).upper().startswith("RCLONE_") \
                and str(key) not in allowed:
            continue  # never ZsSync's own: RC/DUMP/DRY_RUN/...
        else:
            env[key] = value
    return env


def build_connect_command(rclone_bin: str, paths: Paths, remote: str,
                          backend: str, params: dict | None = None) -> list[str]:
    """First step of the non-interactive config state machine.

    Non-secret options travel as ``key=value`` arguments; secrets never
    do (they would show in the process list) -- they go through the
    backend-level environment (see oauth_client_env) and are written
    to the owner-only config afterwards by set_remote_options().
    """
    cmd = [rclone_bin, "config", "create", remote, backend]
    for key, value in (params or {}).items():
        cmd.append(f"{key}={value}")
    cmd += ["--non-interactive", "--config", str(paths.rclone_config)]
    return cmd


def build_connect_continue_command(rclone_bin: str, paths: Paths,
                                   remote: str, state: str, answer: str,
                                   params: dict | None = None) -> list[str]:
    """One ``--continue`` step: answer the question rclone just asked."""
    cmd = [rclone_bin, "config", "update", remote, "--continue",
           "--state", state, "--result", answer]
    for key, value in (params or {}).items():
        cmd.append(f"{key}={value}")
    cmd += ["--non-interactive", "--config", str(paths.rclone_config)]
    return cmd


_GUID_NAME = re.compile(
    r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


def _onedrive_drive_rank(help_text: str) -> int:
    """Rank a config_driveid example; lower is the real user drive.

    Personal Microsoft accounts can list internal bookkeeping drives
    first (ODCMetadataArchive, Bundles_*, GUID-named); picking the
    first example -- the old behaviour -- made rclone probe such a
    drive and fail with HTTP 400 "ObjectHandle is Invalid" after a
    successful browser sign-in (item 29, live 0.5.5 test). The real
    personal drive is named "OneDrive"; business drives carry a
    normal name with a (business)/(documentLibrary) suffix.
    """
    text = str(help_text or "").strip()
    name = text.split("(")[0].strip()
    low = name.lower()
    if low == "onedrive":
        return 0
    if "onedrive" in low:
        return 1
    if low.startswith("odcmetadata") or "metadataarchive" in low:
        return 90
    if _GUID_NAME.match(name):
        return 80
    if low.startswith("bundles_") or low.startswith("bundles-"):
        return 70
    if not name:
        return 60
    return 10  # normal name: business / document library drive


def config_answer(option: dict, exclude=frozenset()) -> str:
    """Answer one non-interactive config question by option name.

    Verified against the bundled rclone v1.76.1 state machine
    (2026-12-23): drive asks config_shared_client_id (only without an
    own client_id) then config_is_local, then a team-drive question
    after OAuth; onedrive asks config_is_local then a connection-type
    and drive choice; box asks config_is_local only. Unknown
    questions fall back to rclone's own default, else fail honestly
    instead of guessing -- a wrong guess is what broke 0.5.2, where a
    blind pre-written answer sequence no longer matched the real
    question order and the browser never opened.

    ``exclude`` holds drive ids already tried and rejected by
    Microsoft, so a retry picks the next candidate (item 29).
    """
    option = option or {}
    name = str(option.get("Name") or "")
    raw_examples = [e for e in (option.get("Examples") or [])
                    if isinstance(e, dict) and e.get("Value") is not None]
    examples = [str(e.get("Value")) for e in raw_examples]
    if name == "config_shared_client_id":
        # The wizard already warned about the shared client_id being
        # retired; empty client fields are the user's choice to use it.
        return "true"
    if name == "config_is_local":
        return "true"  # yes: open the browser on this machine
    if name in ("config_team_drive", "team_drive"):
        return "false"  # personal drive, not a shared/team drive
    if name in ("config_type", "type"):
        return "onedrive" if "onedrive" in examples else (
            examples[0] if examples else "onedrive")
    if name in ("config_region", "region"):
        return "global" if "global" in examples else (
            examples[0] if examples else "global")
    if name in ("config_driveid", "drive_id", "config_drive_id"):
        candidates = [e for e in raw_examples
                      if str(e.get("Value")) not in exclude]
        if candidates:
            best = min(candidates,
                       key=lambda e: _onedrive_drive_rank(e.get("Help")))
            return str(best.get("Value"))
        if raw_examples:
            raise ZsSyncError(
                "err_connect_failed",
                detail="no usable OneDrive drive in the account "
                       "(every listed drive was rejected)")
    if name.endswith("_ok") or name in ("config_ok", "drive_ok"):
        # Post-choice confirmation ("Drive OK?"): accept.
        for yes in ("true", "yes", "y"):
            if yes in examples:
                return yes
        return "true"
    if name.startswith("config_") and option.get("Type") == "bool":
        # Keep/confirm style post-config questions: rclone's default.
        return str(option.get("DefaultStr") or "true").lower()
    default = option.get("DefaultStr")
    if default is not None and str(default) != "":
        return str(default)
    if examples and option.get("Exclusive"):
        return examples[0]
    if not option.get("Required"):
        return ""
    raise ZsSyncError(
        "err_connect_failed",
        detail=redact(f"unknown rclone config question: {name}\n"
                      f"{option.get('Help') or ''}")[-1500:])

def _parse_config_state(stdout: str) -> dict | None:
    """The JSON state blob from a --non-interactive step, or None."""
    text = (stdout or "").strip()
    start = text.find("{")
    if start < 0:
        return None
    try:
        data = json.loads(text[start:])
    except ValueError:
        return None
    return data if isinstance(data, dict) and "State" in data else None


def _call_runner(runner, cmd, timeout, env_extra):
    """runner(cmd, ...) passing env only if the runner accepts it."""
    try:
        params = inspect.signature(runner).parameters
        accepts_env = "env" in params or any(
            p.kind is inspect.Parameter.VAR_KEYWORD
            for p in params.values())
    except (TypeError, ValueError):
        accepts_env = False
    if accepts_env:
        return runner(cmd, input_text="", timeout=timeout, env=env_extra)
    return runner(cmd, input_text="", timeout=timeout)


def _run_config_step(cmd, runner, timeout, env_extra, cancel_event):
    """One state-machine step; the OAuth step blocks in the browser
    wait, so with the real runner it runs as a cancellable process
    group -- Cancel/timeout kill it, never leaving an orphan rclone
    holding the local OAuth port."""
    if cancel_event is not None and cancel_event.is_set():
        raise ZsSyncError("err_connect_cancelled")
    if runner is not _default_runner:
        return _call_runner(runner, cmd, timeout, env_extra)
    env = sanitized_rclone_env(env_extra)
    proc = subprocess.Popen(
        cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
        stderr=subprocess.PIPE, text=True, shell=False, env=env,
        start_new_session=True)
    deadline = time.monotonic() + max(timeout, 0.0)
    try:
        while True:
            try:
                out, err = proc.communicate(timeout=0.1)
                return Result(proc.returncode, out or "", err or "")
            except subprocess.TimeoutExpired:
                pass
            if cancel_event is not None and cancel_event.is_set():
                kill_process_group(proc)
                raise ZsSyncError("err_connect_cancelled")
            if time.monotonic() >= deadline:
                kill_process_group(proc)
                raise subprocess.TimeoutExpired(cmd, timeout)
    except BaseException:
        if proc.poll() is None:
            kill_process_group(proc)
        try:
            proc.communicate(timeout=5)
        except Exception:
            pass
        raise


def run_rclone_config_create(rclone_bin: str, paths: Paths, remote: str,
                             backend: str, params: dict | None = None,
                             env_extra: dict | None = None, runner=None,
                             timeout: float = 300, cancel_event=None,
                             logger=None) -> None:
    """Drive ``config create --non-interactive`` to completion.

    Each question rclone actually asks is answered by name
    (config_answer); answering config_is_local=true makes rclone open
    the default browser (xdg-open) and wait for the OAuth callback in
    that step. Raises ZsSyncError(err_connect_failed, detail=...) with
    a secret-redacted transcript tail, err_connect_timeout or
    err_connect_cancelled. The remote section may exist after a
    failure; the caller decides about cleanup (only its own remote).
    """
    runner = runner or _default_runner
    deadline = time.monotonic() + max(timeout, 0.0)
    cmd = build_connect_command(rclone_bin, paths, remote, backend, params)
    seen_states: dict[str, int] = {}
    tried_drives: set[str] = set()
    last_drive_answer = ""
    for _step in range(40):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ZsSyncError("err_connect_timeout")
        try:
            res = _run_config_step(cmd, runner, remaining, env_extra,
                                   cancel_event)
        except subprocess.TimeoutExpired:
            raise ZsSyncError("err_connect_timeout")
        data = _parse_config_state(res.stdout)
        if res.returncode != 0 or data is None:
            detail = redact(
                ((res.stdout or "") + "\n" + (res.stderr or ""))
                .strip())[-1500:]
            if logger is not None:
                logger.error("config create %s failed rc=%s out=%s",
                             backend, res.returncode, detail)
            raise ZsSyncError("err_connect_failed", detail=detail)
        state = str(data.get("State") or "")
        if not state:
            return  # done: remote created (token stored by rclone)
        option = data.get("Option") or {}
        error = str(data.get("Error") or "").strip()
        seen_states[state] = seen_states.get(state, 0) + 1
        if error:
            # The reason belongs in the log (secret-redacted), not
            # just a generic code (item 29).
            if logger is not None:
                logger.error("config %s question %s error: %s",
                             backend, option.get("Name"),
                             redact(error)[-500:])
            if last_drive_answer:
                # Microsoft rejected that drive (e.g. an internal
                # metadata drive): never offer it again this run.
                tried_drives.add(last_drive_answer)
                last_drive_answer = ""
            if seen_states[state] > 8:
                raise ZsSyncError(
                    "err_connect_failed",
                    detail=redact(f"{option.get('Name')}: {error}")[-1500:])
        answer = config_answer(option, exclude=frozenset(tried_drives))
        if str(option.get("Name") or "") in (
                "config_driveid", "drive_id", "config_drive_id"):
            last_drive_answer = answer
            if logger is not None:
                chosen = next(
                    (str(e.get("Help") or "") for e in
                     (option.get("Examples") or [])
                     if isinstance(e, dict)
                     and str(e.get("Value")) == answer), "")
                logger.info("config %s drive choice: %s",
                            backend, redact(chosen)[:120])
        cmd = build_connect_continue_command(
            rclone_bin, paths, remote, state, answer, params)
    raise ZsSyncError("err_connect_failed",
                      detail="rclone config did not finish (too many steps)")


def obscure_password(rclone_bin: str, runner, password: str) -> str:
    """rclone-obscured password, fed on stdin (never argv/logs)."""
    try:
        res = runner([rclone_bin, "obscure", "-"],
                     input_text=password + "\n", timeout=15)
    except (OSError, subprocess.TimeoutExpired, TypeError):
        raise ZsSyncError("err_connect_failed")
    value = (res.stdout or "").strip().splitlines()
    if res.returncode != 0 or not value or not value[0]:
        raise ZsSyncError("err_connect_failed")
    return value[0].strip()


def build_unmount_command(fusermount_bin: str, mount_point: Path,
                          lazy: bool = False) -> list[str]:
    cmd = [fusermount_bin, "-u"]
    if lazy:
        cmd.append("-z")
    cmd.append(str(mount_point))
    return cmd


def release_cwd_from(mount_point: Path) -> bool:
    """Leave mount_point if this process sits inside it (item 80).

    A process whose working directory is inside a FUSE mount holds
    the mount busy, and a fusermount child would inherit that cwd
    and block itself. ZsSync never needs to sit inside a cloud
    folder, so move to the home directory (or /) before unmounting.
    Returns True when the cwd had to move.
    """
    try:
        cwd = Path(os.getcwd())
    except OSError:
        cwd = None
    if cwd is not None and not is_within(cwd, mount_point):
        return False
    for target in (Path.home(), Path("/")):
        try:
            if target.is_dir():
                os.chdir(target)
                return True
        except OSError:
            continue
    return False


def run_unmount_command(runner, cmd: list[str], timeout: float):
    """Run fusermount from a neutral cwd (item 80).

    The default runner accepts ``cwd``; injected test runners from
    before item 80 may not, so only pass it when supported.
    """
    try:
        params = inspect.signature(runner).parameters
        supports_cwd = "cwd" in params or any(
            p.kind is inspect.Parameter.VAR_KEYWORD
            for p in params.values())
    except (TypeError, ValueError):
        supports_cwd = False
    if supports_cwd:
        return runner(cmd, timeout=timeout, cwd="/")
    return runner(cmd, timeout=timeout)


def unmount_with_retries(*, runner, fusermount: str,
                         mount_point: Path, is_mounted_fn,
                         wait_seconds: float,
                         runner_timeout: float | None = None,
                         lazy_allowed: bool = False,
                         logger=None, label: str = "unmount"):
    """Graceful fusermount, retried until the budget runs out.

    Item 80 (live, 2026-12-29): quitting failed with "a program is
    probably still using the folder" although nothing was using
    the mount -- ``fuser -m`` was empty and a manual
    ``fusermount3 -u`` succeeded at once. The old code made three
    quick attempts inside about two seconds and then only polled
    /proc/mounts until the deadline without ever calling
    fusermount again, so a holder that released the mount a few
    seconds in (file manager listing, emblem/thumbnail scan, GVFS
    metadata) still guaranteed failure. Now the graceful attempt
    repeats for the whole budget; the lazy detach, where the
    caller allows it, keeps a reserved slice near the end and is
    never the silent first step. Returns (last_result, attempts,
    deadline); the caller checks is_mounted_fn() for the outcome
    and does its own cleanup.
    """
    log = logger or logging.getLogger("zssync")
    total = max(0.05, float(wait_seconds))
    deadline = time.monotonic() + total
    release_cwd_from(mount_point)
    first_timeout = 30.0 if runner_timeout is None else max(
        0.05, float(runner_timeout))
    # Reserve the tail of the budget for the lazy detach so the
    # graceful retries cannot starve it (sleep must fit its budget).
    lazy_reserve = min(3.0, total * 0.25) if lazy_allowed else 0.0
    lazy_at = deadline - lazy_reserve
    interval = min(1.0, max(0.25, total / 15.0))
    res = None
    attempts = 0
    lazy_done = False
    last_reason = None

    def _attempt(lazy: bool, budget_end: float):
        nonlocal res, attempts, last_reason
        attempts += 1
        remaining = budget_end - time.monotonic()
        timeout = min(first_timeout, max(0.05, remaining * 0.7))
        try:
            res = run_unmount_command(
                runner,
                build_unmount_command(fusermount, mount_point,
                                      lazy=lazy),
                timeout)
        except (OSError, subprocess.TimeoutExpired) as exc:
            res = None
            reason = type(exc).__name__
            if reason != last_reason:
                log.warning("%s %s attempt %d failed: %s", label,
                            "lazy" if lazy else "graceful",
                            attempts, reason)
                last_reason = reason
            return
        if res is not None and res.returncode != 0:
            reason = redact(
                (getattr(res, "stderr", "") or "").strip())[:300]
            if reason != last_reason:
                log.warning("%s %s attempt %d rc=%s: %s", label,
                            "lazy" if lazy else "graceful",
                            attempts, res.returncode,
                            reason or "no fusermount message")
                last_reason = reason

    while time.monotonic() < deadline:
        if not is_mounted_fn():
            break
        now = time.monotonic()
        if lazy_allowed and not lazy_done and now >= lazy_at:
            lazy_done = True
            _attempt(lazy=True, budget_end=deadline)
        else:
            budget_end = lazy_at if (lazy_allowed
                                     and not lazy_done) else deadline
            _attempt(lazy=False, budget_end=budget_end)
        if not is_mounted_fn():
            break
        if res is not None and res.returncode == 0:
            # fusermount succeeded but the mount row lingers while
            # rclone exits: give it a moment before trying again.
            poll_end = min(deadline, time.monotonic() + 1.0)
            while time.monotonic() < poll_end and is_mounted_fn():
                time.sleep(0.1)
            if not is_mounted_fn():
                break
        now = time.monotonic()
        wake = deadline
        if lazy_allowed and not lazy_done:
            wake = min(wake, lazy_at)
        pause = min(interval, wake - now)
        if pause > 0:
            time.sleep(pause)
    return res, attempts, deadline


def build_disconnect_command(rclone_bin: str, paths: Paths,
                             remote: str = REMOTE_NAME) -> list[str]:
    return [rclone_bin, "config", "delete", remote,
            "--config", str(paths.rclone_config)]


# ---------------------------------------------------------------------------
# Nemo sidebar bookmark (GTK bookmarks file). Existing entries are kept
# byte-for-byte, ours is added once, removal deletes only our line.
# ---------------------------------------------------------------------------

def bookmark_uri(mount_point: Path) -> str:
    return "file://" + quote(str(Path(mount_point).expanduser()))


def _bookmark_lines(bookmarks_file: Path) -> list[str]:
    try:
        return Path(bookmarks_file).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return []


def _line_uri(line: str) -> str:
    return line.split(" ", 1)[0].strip()


def add_bookmark(bookmarks_file: Path, mount_point: Path,
                 label: str = BOOKMARK_LABEL) -> bool:
    """Add/update our bookmark. Returns True if the file changed."""
    uri = bookmark_uri(mount_point)
    lines = _bookmark_lines(bookmarks_file)
    new_line = f"{uri} {label}"
    out, seen = [], False
    for line in lines:
        if _line_uri(line) == uri:
            if not seen:
                out.append(new_line)
                seen = True
            # further duplicates of our URI are dropped
        else:
            out.append(line)
    if not seen:
        out.append(new_line)
    text = "\n".join(out) + "\n"
    try:
        current = Path(bookmarks_file).read_text(encoding="utf-8", errors="replace")
    except OSError:
        current = None
    if current == text:
        return False
    _atomic_write(Path(bookmarks_file), text, 0o644,
                  base=Path(bookmarks_file).parent.parent)
    return True


def remove_bookmark(bookmarks_file: Path, mount_point: Path) -> bool:
    uri = bookmark_uri(mount_point)
    lines = _bookmark_lines(bookmarks_file)
    out = [line for line in lines if _line_uri(line) != uri]
    if len(out) == len(lines):
        return False
    _atomic_write(Path(bookmarks_file), ("\n".join(out) + "\n") if out else "", 0o644,
                  base=Path(bookmarks_file).parent.parent)
    return True


# ---------------------------------------------------------------------------
# Dolphin sidebar place (KDE user-places.xbel). Only our own bookmark
# (identified by its href) is added/removed; every other place the user
# made is preserved. The file is XML, so it is parsed and re-serialised
# with ElementTree; a corrupt file is never overwritten.
# ---------------------------------------------------------------------------

def _kde_places_root(places_file: Path):
    import xml.etree.ElementTree as ET
    try:
        text = Path(places_file).read_text(encoding="utf-8")
    except OSError:
        return ET.Element("xbel", {"version": "1.0"})
    if not text.strip():
        return ET.Element("xbel", {"version": "1.0"})
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        return None
    if root.tag != "xbel":
        return None
    return root


def _write_kde_places(places_file: Path, root) -> None:
    import xml.etree.ElementTree as ET
    ET.indent(root, space=" ")
    text = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            + ET.tostring(root, encoding="unicode") + "\n")
    _atomic_write(Path(places_file), text, 0o644,
                  base=Path(places_file).parent)


def desktop_is_gnome(environ=None) -> bool:
    """True on a GNOME session (Nautilus sidebar needs a bookmark).

    On Cinnamon the mount already appears under Devices in Nemo and
    a GTK bookmark would duplicate it (item 17), so the bookmark is
    only added when the session is GNOME without Cinnamon.
    """
    env = os.environ if environ is None else environ
    desktop = str(env.get("XDG_CURRENT_DESKTOP") or "").upper()
    parts = {part.strip() for part in desktop.replace(";", ":").split(":")}
    return "GNOME" in parts and "X-CINNAMON" not in parts \
        and "CINNAMON" not in parts


def add_kde_place(places_file: Path, mount_point: Path,
                  label: str, icon_name: str = "zssync") -> bool:
    """Add/update the Dolphin sidebar entry for a mount (item 71)."""
    import xml.etree.ElementTree as ET
    root = _kde_places_root(places_file)
    if root is None:
        return False
    href = bookmark_uri(mount_point)
    found = None
    for bookmark in root.findall("bookmark"):
        if bookmark.get("href") == href:
            if found is None:
                found = bookmark
            else:
                root.remove(bookmark)  # drop our duplicates
    if found is None:
        found = ET.SubElement(root, "bookmark", {"href": href})
    title = found.find("title")
    if title is None:
        title = ET.SubElement(found, "title")
    title.text = label
    info = found.find("info")
    if info is None:
        info = ET.SubElement(found, "info")
    metadata = None
    for meta in info.findall("metadata"):
        if meta.get("owner") == "http://www.kde.org":
            metadata = meta
            break
    if metadata is None:
        metadata = ET.SubElement(
            info, "metadata", {"owner": "http://www.kde.org"})
    icon = metadata.find("icon")
    if icon is None:
        icon = ET.SubElement(metadata, "icon")
    icon.set("name", icon_name)
    try:
        _write_kde_places(places_file, root)
    except OSError:
        return False
    return True


def remove_kde_place(places_file: Path, mount_point: Path) -> bool:
    """Remove only our Dolphin sidebar entry for a mount."""
    root = _kde_places_root(places_file)
    if root is None:
        return False
    href = bookmark_uri(mount_point)
    removed = False
    for bookmark in root.findall("bookmark"):
        if bookmark.get("href") == href:
            root.remove(bookmark)
            removed = True
    if not removed:
        return False
    try:
        _write_kde_places(places_file, root)
    except OSError:
        return False
    return True


# ---------------------------------------------------------------------------
# Nemo per-folder metadata (best effort, via gio). This only writes
# per-folder metadata, never Nemo's global settings.
#
# Thumbnails, honestly: Nemo has a per-folder "show-thumbnails" metadata
# key, but it is honoured only when the GLOBAL preference
# org.nemo.preferences show-image-thumbnails is set to "per-folder".
# ZsSync must not rewrite the user's global setting, so thumbnail-triggered
# downloads cannot be reliably prevented from here. We still set the
# per-folder opt-out (it helps if the global setting is already
# "per-folder") and default the cloud folder to list view, and the UI /
# README say plainly that this needs measuring on the real machine.
# ---------------------------------------------------------------------------

PROVIDER_ICON_NAMES = {
    "drive": "zssync-drive", "onedrive": "zssync-onedrive",
    "mega": "zssync-mega", "box": "zssync-box", "crypt": "zssync-crypt",
    "nas": "zssync-nas",
}


def provider_icon_name(provider: str | None) -> str:
    """Theme icon name for a provider's cloud folder (item 40)."""
    return PROVIDER_ICON_NAMES.get(provider or "", "zssync")


def find_provider_icon(provider: str | None) -> Path | None:
    """Provider cloud icon file from the shipped assets, if present."""
    name = provider_icon_name(provider)
    here = Path(__file__).resolve().parent
    for cand in (here / "assets" / f"{name}-64.png",
                 Path.home() / ".local" / "lib" / "zssync" / "assets"
                 / f"{name}-64.png",
                 Path("/usr/lib/zssync/assets") / f"{name}-64.png",
                 Path("/usr/share/icons/hicolor/64x64/apps")
                 / f"{name}.png"):
        if cand.is_file():
            return cand
    return None


def gio_metadata_commands(gio_bin: str, mount_point: Path,
                          icon_file: Path | None = None,
                          provider: str | None = None) -> list[list[str]]:
    target = str(Path(mount_point).expanduser())
    cmds = [
        # Correct key per nemo-metadata.h is "show-thumbnails"
        # (NEMO_METADATA_KEY_SHOW_THUMBNAILS); <=0.5.6 wrote the
        # non-existent "nemo-show-thumbnails", so the opt-out never
        # applied and entering a folder downloaded whole files for
        # thumbnails (item 34, 841 MB cache). Write both keys.
        [gio_bin, "set", target, "metadata::show-thumbnails", "false"],
        [gio_bin, "set", target, "metadata::nemo-show-thumbnails", "false"],
        [gio_bin, "set", target, "metadata::nemo-default-view",
         "OAFIID:Nemo_File_Manager_List_View"],
    ]
    if icon_file is not None:
        # Item 40: own cloud icon instead of the generic drive /
        # removable-media icon. custom-icon (file URI) plus
        # custom-icon-name (theme name) -- Nemo/GVFS honour one or
        # the other depending on version; the Devices sidebar entry
        # itself comes from the mount and cannot be hidden with
        # rclone's FUSE backend (x-gvfs-hide unsupported, proven
        # earlier), so this is the most the system allows.
        cmds.append([gio_bin, "set", target, "metadata::custom-icon",
                     "file://" + quote(str(Path(icon_file).expanduser()))])
        cmds.append([gio_bin, "set", target,
                     "metadata::custom-icon-name",
                     provider_icon_name(provider)])
    return cmds


def parse_nemo_thumbnail_pref(gsettings_output: str) -> str:
    """Normalise `gsettings get org.nemo.preferences show-image-thumbnails`."""
    value = (gsettings_output or "").strip().strip("'\"").lower()
    return value if value in ("always", "local-only", "never", "per-folder") else "unknown"


def parse_gsettings_range(output: str) -> tuple:
    """Allowed enum nicks from `gsettings range SCHEMA KEY` output.

    Output looks like: enum / 'always' / 'local-only' / 'never'
    (older Nemo also had 'per-folder'). Returns () when unparsable.
    """
    values = []
    for line in (output or "").splitlines():
        value = line.strip().strip("'\"")
        if value and value != "enum" and " " not in value:
            values.append(value)
    return tuple(values)


def set_nemo_thumbnails_cloud_safe(runner=None, which=None,
                                   logger=None) -> tuple:
    """One-click: no Nemo thumbnails inside ZsSync cloud folders.

    Item 41 root cause: current Nemo (Mint 27 / Nemo 6.8 schema)
    removed the "per-folder" value from the show-image-thumbnails
    enum (only always/local-only/never remain), so the 0.5.7
    `gsettings set ... per-folder` failed with an invalid enum
    value and the user was sent to set it by hand -- where the
    option does not exist either. Fix: probe the allowed values
    with `gsettings range` first. Where per-folder exists, set it
    (quoted, verified by reading back). Where it does not, switch
    on inherit-show-thumbnails instead: ZsSync already writes
    metadata::show-thumbnails=false on every cloud folder root
    and subfolder, and with inheritance on, subfolders follow the
    root opt-out while the user's own folders keep thumbnails.
    Returns (ok, mode) with mode "per-folder" | "inherit" | "".
    Failures are logged with the gsettings stderr (redacted),
    never swallowed silently again.
    """
    which = which or find_binary
    exe = which("gsettings")
    if not exe:
        return False, ""
    runner = runner or _default_runner
    schema = "org.nemo.preferences"

    def run(args):
        try:
            return runner([exe] + args, timeout=5)
        except Exception as exc:  # OSError, TimeoutExpired, ...
            if logger is not None:
                logger.warning("gsettings %s failed: %s",
                               " ".join(args[:2]), redact(str(exc))[:200])
            return None

    allowed = ()
    res = run(["range", schema, "show-image-thumbnails"])
    if res is not None and getattr(res, "returncode", 1) == 0:
        allowed = parse_gsettings_range(res.stdout or "")
    if "per-folder" in allowed:
        res = run(["set", schema, "show-image-thumbnails",
                   "'per-folder'"])
        if res is not None and getattr(res, "returncode", 1) == 0:
            back = run(["get", schema, "show-image-thumbnails"])
            if back is not None and parse_nemo_thumbnail_pref(
                    back.stdout or "") == "per-folder":
                return True, "per-folder"
        if logger is not None and res is not None:
            logger.warning("gsettings set per-folder failed: %s",
                           redact(getattr(res, "stderr", "") or "")[:200])
        # fall through to the inherit route
    res = run(["set", schema, "inherit-show-thumbnails", "true"])
    if res is not None and getattr(res, "returncode", 1) == 0:
        back = run(["get", schema, "inherit-show-thumbnails"])
        if back is not None and (back.stdout or "").strip() == "true":
            return True, "inherit"
    if logger is not None and res is not None:
        logger.warning("gsettings set inherit-show-thumbnails failed: %s",
                       redact(getattr(res, "stderr", "") or "")[:200])
    return False, ""


# ---------------------------------------------------------------------------
# Autostart desktop entry (user level, no sudo)
# ---------------------------------------------------------------------------

def _desktop_quote(arg: str) -> str:
    """Quote one Exec argument per the Desktop Entry specification.

    Audit item 30 (Exec injection from our own path): newlines and
    control characters are refused outright -- they would end the
    Exec line and let a crafted path add its own desktop keys.
    ``%`` is doubled (field-code escape), and the shell-ish
    characters are backslash-escaped inside the quotes.
    """
    text = str(arg)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in text):
        raise ValueError("control character in desktop Exec argument")
    escaped = (text.replace("\\", "\\\\").replace('"', '\\"')
               .replace("$", "\\$").replace("`", "\\`")
               .replace("%", "%%"))
    return f'"{escaped}"'


_DESKTOP_SAFE_ARG = re.compile(r"^[A-Za-z0-9_@%+=:,./-]+$")


def _desktop_arg(arg: str) -> str:
    """One Exec argument: bare when safe, quoted otherwise."""
    text = str(arg)
    if text and _DESKTOP_SAFE_ARG.match(text) and "%" not in text:
        return text
    return _desktop_quote(text)


def autostart_entry(exec_path, icon_path: str, lang: str) -> str:
    """Autostart .desktop content; exec_path is a path or argv list.

    A single existing path (even with spaces/semicolons in it) is
    one quoted argument. A "python3 /path/zssync.py" command line
    is split into arguments and each is quoted as needed, so a
    crafted path can never smuggle extra Exec tokens or whole new
    desktop-entry lines (item 30). The icon value is single-line
    validated the same way.
    """
    icon = str(icon_path)
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in icon):
        raise ValueError("control character in desktop Icon value")
    if isinstance(exec_path, (list, tuple)):
        argv = [str(a) for a in exec_path]
    else:
        raw = str(exec_path)
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
            raise ValueError("control character in desktop Exec path")
        if Path(raw).exists() or " " not in raw:
            argv = [raw]
        else:
            argv = shlex.split(raw)
    if not argv or not argv[0]:
        raise ValueError("empty desktop Exec path")
    if "--background" not in argv and "--minimized" not in argv:
        argv = argv + ["--background"]
    exec_line = " ".join(_desktop_arg(a) for a in argv)
    return (
        "[Desktop Entry]\n"
        "Type=Application\n"
        f"Name={APP_NAME}\n"
        f"Comment={tr(lang, 'autostart_comment2')}\n"
        f"Exec={exec_line}\n"
        f"Icon={icon}\n"
        "Terminal=false\n"
        "X-GNOME-Autostart-enabled=true\n"
        "Categories=Network;FileTools;\n"
    )


def parse_autostart_entry(text: str) -> dict:
    """{present, enabled, exec} from a .desktop autostart entry.

    Hidden=true or X-GNOME-Autostart-enabled=false means the user
    turned it off in the system settings: that decision wins over
    ZsSync's own setting and is never silently reverted.
    """
    values = {}
    for line in (text or "").splitlines():
        if "=" in line and not line.strip().startswith("#"):
            key, _, value = line.partition("=")
            values[key.strip().lower()] = value.strip()
    enabled = values.get("hidden", "").lower() != "true" and \
        values.get("x-gnome-autostart-enabled", "true").lower() != "false"
    return {"present": bool(values), "enabled": enabled,
            "exec": values.get("exec", "")}


def autostart_effective(paths: Paths) -> bool:
    """True only if the system entry exists and is not disabled."""
    try:
        if paths.autostart_file.is_symlink() or \
                not paths.autostart_file.exists():
            return False
        return parse_autostart_entry(
            paths.autostart_file.read_text(encoding="utf-8",
                                           errors="replace"))["enabled"]
    except OSError:
        return False


def autostart_system_disabled(paths: Paths) -> bool:
    """Entry exists but the user disabled it in the system, or ZsSync
    set it up before and the entry is now gone (user removed it)."""
    try:
        if paths.autostart_file.exists() and \
                not paths.autostart_file.is_symlink():
            return not parse_autostart_entry(
                paths.autostart_file.read_text(
                    encoding="utf-8", errors="replace"))["enabled"]
    except OSError:
        return False
    return paths.autostart_marker_file.exists()


def set_autostart(paths: Paths, enabled: bool, exec_path: str,
                  icon_path: str, lang: str) -> None:
    """Explicit user choice (settings dialog / first setup only)."""
    paths.ensure_private_dirs()
    if enabled:
        _atomic_write(paths.autostart_file,
                      autostart_entry(exec_path, icon_path, lang), 0o644,
                      base=paths.base_for(paths.autostart_file))
    else:
        try:
            check_no_symlink_components(
                paths.autostart_file,
                paths.base_for(paths.autostart_file),
                include_leaf=False)
            paths.autostart_file.unlink()
        except OSError:
            pass
    try:
        _atomic_write(paths.autostart_marker_file, "configured\n", 0o600,
                      base=paths.base_for(paths.autostart_marker_file))
    except OSError:
        pass


def load_mounted_accounts(paths: Paths) -> list[str]:
    """Account ids mounted before quit/crash (auto-remount list)."""
    f = paths.mounted_accounts_file
    if f.is_symlink() or not f.exists():
        return []
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        values = data.get("mounted", []) if isinstance(data, dict) else []
    except (OSError, ValueError):
        return []
    result = []
    for value in values if isinstance(values, list) else []:
        try:
            validate_id(str(value), "account id")
        except ValueError:
            continue
        if str(value) not in result:
            result.append(str(value))
    return result


def save_mounted_accounts(paths: Paths, account_ids) -> None:
    ids = []
    for value in account_ids or []:
        validate_id(str(value), "account id")
        if str(value) not in ids:
            ids.append(str(value))
    paths.ensure_private_dirs()
    with state_lock(paths, "mounted-accounts"):
        _atomic_write(paths.mounted_accounts_file,
                      json.dumps({"mounted": ids}, indent=2) + "\n", 0o600,
                      base=paths.base_for(paths.mounted_accounts_file))


def remember_mounted(paths: Paths, account_id: str, mounted: bool) -> None:
    """Record/clear one account in the auto-remount list, atomically
    under the state lock so parallel mount/unmount cannot clobber."""
    validate_id(str(account_id), "account id")
    paths.ensure_private_dirs()
    with state_lock(paths, "mounted-accounts"):
        ids = load_mounted_accounts(paths)
        if mounted and account_id not in ids:
            ids.append(account_id)
        elif not mounted:
            ids = [i for i in ids if i != account_id]
        _atomic_write(paths.mounted_accounts_file,
                      json.dumps({"mounted": ids}, indent=2) + "\n", 0o600,
                      base=paths.base_for(paths.mounted_accounts_file))


# ---------------------------------------------------------------------------
# Cache size (for display and for the "listing downloads nothing" test).
# Walks our own cache dir only, never the mount.
# ---------------------------------------------------------------------------

def directory_size(path: Path) -> int:
    """Bytes under path; symlinks are never followed or counted."""
    total = 0
    if Path(path).is_symlink():
        return 0
    for root, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = [d for d in dirs
                   if not os.path.islink(os.path.join(root, d))]
        for name in files:
            full = os.path.join(root, name)
            try:
                if not os.path.islink(full):
                    total += os.lstat(full).st_size
            except OSError:
                pass
    return total


def human_size(num_bytes: int) -> str:
    size = float(num_bytes)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if size < 1024 or unit == "TB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


# ---------------------------------------------------------------------------
# Manager: orchestrates connect / mount / unmount / disconnect.
# The process runner is injectable so unit tests use a fake rclone.
# ---------------------------------------------------------------------------

class ZsSyncError(Exception):
    """User-facing error identified by a translation key (no raw codes)."""

    def __init__(self, key: str, **fmt):
        super().__init__(key)
        self.key = key
        # Error details reach the UI/notification: redact at the source.
        self.fmt = {name: redact(value) if isinstance(value, str) else value
                    for name, value in fmt.items()}


@dataclass
class Result:
    returncode: int
    stdout: str = ""
    stderr: str = ""


def _default_runner(cmd: list[str], input_text: str | None = None,
                    timeout: float | None = None,
                    env: dict | None = None,
                    cwd: str | None = None) -> Result:
    # Always sanitized: an inherited RCLONE_<BACKEND>_* variable must
    # never override the owner-only config (see sanitized_rclone_env).
    full_env = sanitized_rclone_env(env)
    proc = subprocess.run(cmd, input=input_text, capture_output=True,
                          text=True, timeout=timeout, shell=False,
                          env=full_env, cwd=cwd)
    return Result(proc.returncode, proc.stdout or "", proc.stderr or "")


class ZsSyncManager:
    def __init__(self, paths: Paths, settings: Settings, runner=None,
                 popen=None, which=None, mounts_text=None, logger=None):
        self.paths = paths
        self.settings = settings
        self.runner = runner or _default_runner
        self.popen = popen or subprocess.Popen
        self._which_injected = which is not None
        self.which = which or find_binary
        self._mounts_text = mounts_text  # callable returning text, for tests
        self.logger = logger or logging.getLogger("zssync")
        self._mount_proc = None

    # -- helpers ---------------------------------------------------------
    def _mounts(self) -> str | None:
        return self._mounts_text() if callable(self._mounts_text) else None

    def rclone_bin(self) -> str:
        return resolve_rclone_bin(self.which, self.runner, self,
                                  check_version=not self._which_injected)

    def fusermount_bin(self) -> str:
        found = self.which("fusermount3") or self.which("fusermount")
        if not found:
            raise ZsSyncError("err_fusermount_missing")
        return found

    def dependencies(self) -> dict[str, str | None]:
        return {
            "rclone": self.which("rclone"),
            "fusermount": self.which("fusermount3") or self.which("fusermount"),
            "gio": self.which("gio"),
            "gsettings": self.which("gsettings"),
        }

    def state(self) -> State:
        if is_mounted(self.paths.mount_point, self._mounts()):
            return State.STALE if mount_is_stale(self.paths.mount_point) else State.MOUNTED
        if remote_exists(self.paths.rclone_config):
            return State.CONNECTED
        return State.NOT_CONNECTED

    def cache_size(self) -> int:
        return directory_size(self.paths.cache_dir)

    def nemo_thumbnail_pref(self) -> str:
        gsettings = self.which("gsettings")
        if not gsettings:
            return "unknown"
        try:
            res = self.runner([gsettings, "get", "org.nemo.preferences",
                               "show-image-thumbnails"], timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return "unknown"
        return parse_nemo_thumbnail_pref(res.stdout) if res.returncode == 0 else "unknown"

    def ensure_sidebar(self, icon_file: Path | None = None) -> None:
        """Sidebar entries + per-folder metadata. Best effort.

        Nemo shows the mount under Devices by itself (no bookmark,
        item 17); Nautilus needs a GTK bookmark on GNOME; Dolphin
        reads the KDE places file. Each is written only where it is
        read, so no manager shows the folder twice.
        """
        try:
            if desktop_is_gnome():
                add_bookmark(self.paths.bookmarks_file,
                             self.paths.mount_point,
                             self.paths.mount_point.name)
            else:
                remove_bookmark(self.paths.bookmarks_file,
                                self.paths.mount_point)
            add_kde_place(self.paths.kde_places_file,
                          self.paths.mount_point,
                          self.paths.mount_point.name)
        except OSError as exc:
            self.logger.warning("bookmark failed: %s", redact(str(exc)))
        gio = self.which("gio")
        if gio and self.paths.mount_point.exists():
            for cmd in gio_metadata_commands(gio, self.paths.mount_point, icon_file):
                try:
                    self.runner(cmd, timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    pass

    # -- connect / disconnect ---------------------------------------------
    def connect(self, client_id: str = "", client_secret: str = "",
                timeout: float = 300, icon_file: Path | None = None) -> None:
        if bool(client_id.strip()) != bool(client_secret.strip()):
            raise ZsSyncError("err_client_pair")
        rclone = self.rclone_bin()
        self.paths.ensure_private_dirs()
        harden_config_permissions(self.paths)
        # A pre-existing remote is never overwritten or deleted by a
        # failed connect: it may hold somebody else's token.
        if REMOTE_NAME in remote_section_names(self.paths.rclone_config):
            raise ZsSyncError("err_remote_exists")
        self.logger.info("connect started (own client_id: %s)", bool(client_id.strip()))
        env_extra = oauth_client_env(
            "drive", client_id.strip(), client_secret.strip())
        created = False
        try:
            run_rclone_config_create(
                rclone, self.paths, REMOTE_NAME, "drive",
                params={"scope": "drive"}, env_extra=env_extra,
                runner=self.runner, timeout=timeout, logger=self.logger)
            created = REMOTE_NAME in remote_section_names(
                self.paths.rclone_config)
            if client_id.strip() and created:
                set_remote_options(self.paths.rclone_config, REMOTE_NAME,
                                   {"client_id": client_id.strip(),
                                    "client_secret": client_secret.strip()})
        except ZsSyncError:
            created = REMOTE_NAME in remote_section_names(
                self.paths.rclone_config)
            if created:
                self._cleanup_partial_remote(rclone)
            raise
        harden_config_permissions(self.paths)
        if not remote_exists(self.paths.rclone_config):
            if created:
                self._cleanup_partial_remote(rclone)
            raise ZsSyncError("err_connect_failed")
        # Verify the token actually works before claiming success.
        try:
            check = self.runner(
                [rclone, "about", f"{REMOTE_NAME}:", "--config",
                 str(self.paths.rclone_config), "--json"], timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            check = None
        if check is None or check.returncode != 0:
            self.logger.error("connect validation failed")
            if created:
                self._cleanup_partial_remote(rclone)
            raise ZsSyncError("err_connect_validation")
        # A fresh explicit connect clears the disconnect tombstone.
        for marker in (self.paths.legacy_tombstone_file,):
            try:
                marker.unlink()
            except OSError:
                pass
        self.logger.info("connect finished")
        if self.paths.mount_point.is_symlink():
            raise ZsSyncError("err_sync_folder_symlink",
                              path=str(self.paths.mount_point))
        ensure_dir(self.paths.mount_point, 0o700,
                   base=self.paths.home
                   if is_within(self.paths.mount_point, self.paths.home)
                   else self.paths.mount_point.parent)
        self.ensure_sidebar(icon_file)

    def _cleanup_partial_remote(self, rclone: str) -> bool:
        """Delete only a remote this connect created. Returns success."""
        try:
            res = self.runner(build_disconnect_command(rclone, self.paths),
                              timeout=30)
            harden_config_permissions(self.paths)
            return (res.returncode == 0 and REMOTE_NAME not in
                    remote_section_names(self.paths.rclone_config))
        except (OSError, subprocess.TimeoutExpired):
            return False

    def disconnect(self) -> None:
        """Honest disconnect: success only if the token is really gone."""
        if is_mounted(self.paths.mount_point, self._mounts()):
            self.unmount()
        if REMOTE_NAME in remote_section_names(self.paths.rclone_config):
            rclone = self.which("rclone")
            if not rclone:
                raise ZsSyncError("err_disconnect_failed")
            try:
                res = self.runner(build_disconnect_command(rclone, self.paths),
                                  timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                raise ZsSyncError("err_disconnect_failed")
            harden_config_permissions(self.paths)
            if (res.returncode != 0 or REMOTE_NAME in
                    remote_section_names(self.paths.rclone_config)):
                self.logger.error("disconnect failed rc=%s", res.returncode)
                raise ZsSyncError("err_disconnect_failed")
        # Tombstone first, so a restored old config cannot resurrect
        # this account through legacy migration.
        self.paths.ensure_private_dirs()
        _atomic_write(self.paths.legacy_tombstone_file,
                      "disconnected\n", 0o600,
                      base=self.paths.base_for(
                          self.paths.legacy_tombstone_file))
        harden_config_permissions(self.paths)
        try:
            remove_bookmark(self.paths.bookmarks_file, self.paths.mount_point)
        except OSError:
            pass
        self.logger.info("disconnected")

    # -- mount / unmount ----------------------------------------------------
    def _check_mount_point(self) -> None:
        mp = self.paths.mount_point
        if mp.is_symlink():
            raise ZsSyncError("err_sync_folder_symlink", path=str(mp))
        if mp.exists() and not mp.is_dir():
            raise ZsSyncError("err_mount_point_busy", path=str(mp))
        try:
            ensure_dir(mp, 0o700,
                       base=self.paths.home
                       if is_within(mp, self.paths.home) else mp.parent)
        except OSError:
            raise ZsSyncError("err_sync_folder_symlink", path=str(mp))
        if not is_mounted(mp, self._mounts()):
            try:
                if any(mp.iterdir()):
                    raise ZsSyncError("err_mount_point_busy", path=str(mp))
            except ZsSyncError:
                raise
            except OSError:
                pass

    def mount(self, wait_seconds: float = 20, icon_file: Path | None = None) -> None:
        if is_mounted(self.paths.mount_point, self._mounts()):
            if mount_is_stale(self.paths.mount_point):
                raise ZsSyncError("err_unmount_failed")
            self.logger.info("mount requested but already mounted; keeping it")
            return
        if not remote_exists(self.paths.rclone_config):
            raise ZsSyncError("err_connect_failed")
        rclone = self.rclone_bin()
        self.fusermount_bin()  # fail early if we could not unmount later
        self.paths.ensure_private_dirs()
        harden_config_permissions(self.paths)
        self._check_mount_point()
        rotate_log_file(self.paths.rclone_log_file)
        cmd = build_mount_command(rclone, self.paths, self.settings)
        self.logger.info("mount starting: %s", summarize_mount_command(cmd))
        log_fh = os.fdopen(_open_append_private(
            self.paths.rclone_log_file,
            self.paths.base_for(self.paths.rclone_log_file)), "a",
            encoding="utf-8")
        try:
            self._mount_proc = self.popen(
                cmd, stdout=log_fh, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, shell=False,
                start_new_session=True,
                env=sanitized_rclone_env({"GOGC": "50"}))
        finally:
            log_fh.close()
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if is_mounted(self.paths.mount_point, self._mounts()):
                self.logger.info("mounted at %s", self.paths.mount_point)
                self.ensure_sidebar(icon_file)
                return
            proc = self._mount_proc
            if proc is not None and hasattr(proc, "poll") and proc.poll() is not None:
                break
            time.sleep(0.2)
        # Timed out or died: kill the whole process group so no orphan
        # rclone keeps the mount/cache busy behind our back.
        proc, self._mount_proc = self._mount_proc, None
        died = proc is not None and hasattr(proc, "poll") \
            and proc.poll() is not None
        kill_process_group(proc)
        self.logger.error("mount did not come up within %ss", wait_seconds)
        if died:
            raise ZsSyncError("err_mount_failed",
                              log=str(self.paths.rclone_log_file))
        raise ZsSyncError("err_mount_timeout")

    def unmount(self, force: bool = False, wait_seconds: float = 15,
                runner_timeout: float | None = None,
                lazy_fallback: bool = False) -> None:
        # Item 80: retry for the whole budget (see
        # unmount_with_retries), release our own cwd from inside
        # the mount, lazy detach only where the caller allows it.
        if not is_mounted(self.paths.mount_point, self._mounts()):
            self._mount_proc = None
            return
        fusermount = self.fusermount_bin()
        res, attempts, deadline = unmount_with_retries(
            runner=self.runner, fusermount=fusermount,
            mount_point=self.paths.mount_point,
            is_mounted_fn=lambda: is_mounted(
                self.paths.mount_point, self._mounts()),
            wait_seconds=wait_seconds,
            runner_timeout=runner_timeout,
            lazy_allowed=bool(force or lazy_fallback),
            logger=self.logger, label="unmount")
        if not is_mounted(self.paths.mount_point, self._mounts()):
            proc, self._mount_proc = self._mount_proc, None
            kill_process_group(proc, grace_seconds=max(
                0.05, min(2.0, deadline - time.monotonic())))
            self.logger.info("unmounted")
            return
        self.logger.error(
            "unmount failed after %d attempt(s) rc=%s err=%s",
            attempts, None if res is None else res.returncode,
            "" if res is None else redact(res.stderr[-500:]))
        raise ZsSyncError("err_unmount_failed")
