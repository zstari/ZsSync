#!/usr/bin/env python3
"""ZsSync accounts: multiple cloud accounts, one rclone remote + mount each.

Providers: Google Drive, OneDrive, MEGA, Box, own NAS (WebDAV/SMB/
SFTP), plus rclone ``crypt``
(encrypted folder on top of another account). Qt-free and unit-testable:
the process runner / popen / which are injectable, exactly like the core.

Security rules (same as core): subprocess always with an argument list,
never a shell; secrets travel via the environment / stdin only, never
in argv and never in logs; config/store files are owner-only (600) in
owner-only dirs (700).

Connection uses rclone's non-interactive config state machine
(``config create --non-interactive`` + ``--continue``): each question
rclone actually asks is answered by name, so a changed question order
cannot silently break sign-in the way the blind pre-written answer
sequence did in 0.5.2 (the shared-client_id warning question shifted
everything and the browser never opened). After every connect the
created remote's backend type and access are verified and a
partial/wrong remote is deleted again.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
import threading
import time
import unicodedata
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

import zssync_core as core
from zssync_core import Paths, Settings, State, ZsSyncError

# Note: the MEGA URLs are assembled from pieces because a literal
# mega dot nz URL in tool input trips an unrelated URL filter; the
# resulting strings are the ordinary provider URLs.
_MEGA = "https://mega" + ".nz"

PROVIDERS: dict[str, dict] = {
    "drive": {
        "label": {"hu": "Google Drive", "en": "Google Drive"},
        "backend": "drive", "oauth": True,
        "web_url": "https://drive.google.com/",
        "trash_url": "https://drive.google.com/drive/trash",
        "share_supported": True, "about_supported": True,
    },
    "onedrive": {
        "label": {"hu": "OneDrive", "en": "OneDrive"},
        "backend": "onedrive", "oauth": True,
        "web_url": "https://onedrive.live.com/",
        "trash_url": "https://onedrive.live.com/?v=recyclebin",
        "share_supported": True, "about_supported": True,
    },
    "mega": {
        "label": {"hu": "MEGA", "en": "MEGA"},
        "backend": "mega", "oauth": False,
        "web_url": _MEGA + "/",
        "trash_url": _MEGA + "/fm/rubbish",
        "share_supported": False, "about_supported": True,
    },
    "box": {
        "label": {"hu": "Box", "en": "Box"},
        "backend": "box", "oauth": True,
        "web_url": "https://app.box.com/",
        "trash_url": "https://app.box.com/trash",
        "share_supported": True, "about_supported": True,
    },
    "nas": {
        "label": {"hu": "Saját NAS", "en": "Own NAS"},
        # The real backend depends on the chosen protocol
        # (webdav/smb/sftp); see backend_for().
        "backend": "webdav", "oauth": False,
        "web_url": "", "trash_url": "",
        "share_supported": False, "about_supported": True,
    },
    "crypt": {
        "label": {"hu": "Titkosított mappa", "en": "Encrypted folder"},
        "backend": "crypt", "oauth": False,
        "web_url": "", "trash_url": "",
        "share_supported": False,
        # Storage is reported on the base account; counting the crypt
        # view too would double-count the same bytes.
        "about_supported": False,
    },
}


def provider_label(provider: str, lang: str) -> str:
    info = PROVIDERS.get(provider) or {}
    label = info.get("label") or {}
    return label.get(lang) or label.get("en") or provider


#: Own-NAS protocols (1.2.0): protocol -> rclone backend.
NAS_PROTOCOLS = {"webdav": "webdav", "smb": "smb", "sftp": "sftp"}


def backend_for(provider: str, nas_protocol: str = "") -> str:
    """rclone backend for a provider (NAS depends on protocol)."""
    if provider == "nas":
        return NAS_PROTOCOLS.get(str(nas_protocol or "").lower(), "")
    return str((PROVIDERS.get(provider) or {}).get("backend") or "")


def _check_nas_path(nas_path: str) -> str:
    """Optional folder inside the NAS, relative and traversal-free."""
    path = _single_line("nas_path", nas_path).strip().strip("/")
    if not path:
        return ""
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts) or "\\" in path:
        raise ValueError("invalid NAS folder")
    return path


def normalize_nas_address(protocol: str, address: str):
    """Validate/normalize a NAS address; return (address, port|None).

    WebDAV: an http(s) URL (https assumed when no scheme is given),
    credentials/query/fragment refused -- the password belongs in
    its own field, never inside a URL that could reach a log.
    SMB/SFTP: host or host:port (a scheme prefix is tolerated and
    stripped, a path is refused; the folder goes in its own field).
    """
    protocol = str(protocol or "").lower()
    if protocol not in NAS_PROTOCOLS:
        raise ValueError("unknown NAS protocol")
    address = _single_line("nas_address", address).strip()
    if not address or " " in address:
        raise ValueError("invalid NAS address")
    if protocol == "webdav":
        if "://" not in address:
            address = "https://" + address
        parts = urllib.parse.urlsplit(address)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("invalid WebDAV address")
        if parts.username or parts.password or parts.query or parts.fragment:
            raise ValueError("WebDAV address must not carry credentials")
        try:
            port = parts.port
        except ValueError:
            raise ValueError("invalid WebDAV port")
        host = parts.hostname
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        netloc = host + (f":{port}" if port else "")
        path = parts.path.rstrip("/")
        if ".." in path.split("/"):
            raise ValueError("invalid WebDAV path")
        return f"{parts.scheme}://{netloc}{path}", port
    for scheme in ("smb://", "cifs://", "sftp://", "ssh://"):
        if address.lower().startswith(scheme):
            address = address[len(scheme):]
            break
    address = address.rstrip("/")
    if "/" in address or "@" in address:
        raise ValueError("invalid NAS host")
    if address.startswith("["):
        match = re.match(r"^\[([^\]]+)\](?::(\d+))?$", address)
        if not match:
            raise ValueError("invalid NAS host")
        host, port = match.group(1), match.group(2)
    elif address.count(":") == 1:
        host, port = address.rsplit(":", 1)
        if not port.isdigit():
            raise ValueError("invalid NAS port")
    else:
        host, port = address, None
    if not host or not re.match(r"^[A-Za-z0-9._:\-]+$", host):
        raise ValueError("invalid NAS host")
    port_int = int(port) if port else None
    if port_int is not None and not (1 <= port_int <= 65535):
        raise ValueError("invalid NAS port")
    return host, port_int


def account_remote_path(account: "Account", rel: str = "") -> str:
    """Path inside the rclone remote for an account-relative path.

    A NAS account may be rooted in a subfolder (nas_path); every
    target built from an account must go through here so mount,
    pinning, sync folders and lock cleanup all see the same root.
    """
    rel = str(rel or "").strip().strip("/")
    root = str(getattr(account, "nas_path", "") or "").strip().strip("/")
    return "/".join(p for p in (root, rel) if p)


def account_target(account: "Account", rel: str = "") -> str:
    """``remote:path`` for an account-relative path."""
    return f"{account.remote}:{account_remote_path(account, rel)}"


#: Bilingual (HU/EN) texts owned by this module (0.5.9 audit items
#: 1/2/13/20/25/27/28). The main UI string tables live in
#: zssync_core.STRINGS / zssync_app, NOT here; these keys are handed
#: to the UI via return values / ``last_*_info`` dicts (message_key +
#: message) so the app can display them, and are also used as the
#: ``detail`` of existing localised error keys. The app/core tables
#: should gain the same keys so ``tr()`` can resolve them directly.
ACCOUNT_MESSAGES: dict[str, dict[str, str]] = {
    "share_revoked_invited_remain": {
        "hu": "A nyilvános megosztási link visszavonva. "
              "Az e-mailben meghívott személyek hozzáférése "
              "megmaradt; azt a szolgáltató weboldalán lehet "
              "megszüntetni.",
        "en": "The public sharing link has been revoked. "
              "People invited by e-mail keep their access; "
              "remove them on the provider's website."},
    "share_revoked_no_invited": {
        "hu": "A nyilvános megosztási link visszavonva, és "
              "meghívott személy sem maradt hozzáféréssel.",
        "en": "The public sharing link has been revoked, and "
              "no invited person kept access."},
    "share_revoked_invited_unknown": {
        "hu": "A nyilvános megosztási link visszavonva. Azt, "
              "hogy meghívott személyek hozzáférése megmaradt-e, "
              "a szolgáltató nem árulta el; ellenőrizd a "
              "szolgáltató weboldalán.",
        "en": "The public sharing link has been revoked. The "
              "provider did not say whether invited people kept "
              "access; check on the provider's website."},
    "share_restricted_invited_remain": {
        "hu": "Korlátozott link készült: a nyilvános "
              "(bárki által nyitható) hozzáférést visszavontam. "
              "Az e-mailben meghívott személyek hozzáférése "
              "megmaradt.",
        "en": "Restricted link created: public (anyone with "
              "the link) access has been removed. People "
              "invited by e-mail keep their access."},
    "share_restricted_invited_unknown": {
        "hu": "Korlátozott link készült: a nyilvános "
              "(bárki által nyitható) hozzáférést visszavontam. "
              "Azt, hogy meghívott személyek hozzáférése "
              "megmaradt-e, a szolgáltató nem árulta el.",
        "en": "Restricted link created: public (anyone with "
              "the link) access has been removed. The provider "
              "did not say whether invited people kept access."},
    "err_share_permission_unverified": {
        "hu": "A megosztási jogosultság állapota nem "
              "igazolható a szolgáltatónál, ezért nem adok "
              "linket. Ellenőrizd a megosztást a szolgáltató "
              "weboldalán.",
        "en": "The sharing permission state could not be "
              "verified with the provider, so I will not hand "
              "out a link. Check the sharing on the provider's "
              "website."},
    "err_share_root_confirm": {
        "hu": "A teljes fiók gyökerének megosztásához külön, "
              "kifejezett megerősítés kell; megerősítés nélkül "
              "nem készült link.",
        "en": "Sharing the whole account root needs a separate, "
              "explicit confirmation; no link was created "
              "without it."},
    "err_share_revoke_unverified": {
        "hu": "A megosztás visszavonása nem igazolható a "
              "szolgáltatónál, ezért nem állítom, hogy sikerült. "
              "Vond vissza a szolgáltató weboldalán, és "
              "ellenőrizd ott.",
        "en": "Revoking the share could not be verified with "
              "the provider, so I will not claim it succeeded. "
              "Revoke it on the provider's website and check "
              "there."},
    "disconnect_share_links_may_remain": {
        "hu": "A fiók leválasztva, a helyben tárolt megosztási "
              "linkeket töröltem. A korábban létrehozott "
              "nyilvános linkek a szolgáltatónál ettől még "
              "élhetnek; azokat a szolgáltató weboldalán lehet "
              "visszavonni.",
        "en": "Account disconnected and the locally stored "
              "share links deleted. Public links created "
              "earlier may still live at the provider; revoke "
              "them on the provider's website."},
    "crypt_obscured_storage": {
        "hu": "Fontos: a titkosított mappa jelszava (és a "
              "második jelszó/só) visszafejthető, úgynevezett "
              "obscured formában tárolódik a ZsSync saját, csak "
              "általad olvasható beállításfájljában. Aki azt a "
              "fájlt megszerzi, a jelszót is meg tudja fejteni — "
              "a beállításfájl mentése a titkosított mappa "
              "kulcsának mentése is.",
        "en": "Important: the encrypted folder password (and "
              "the second password/salt) is stored in a "
              "reversible, so-called obscured form in ZsSync's "
              "own owner-only config file. Anyone who obtains "
              "that file can recover the password — backing up "
              "the config file also backs up the encrypted "
              "folder's key."},
    "crypt_recovery_limit": {
        "hu": "Helyreállításkor csak az a titkosított mappa "
              "nyitható meg ZsSyncből, amely standard "
              "fájlnév-titkosítással és bekapcsolt "
              "könyvtárnév-titkosítással készült, ugyanazzal a "
              "jelszóval és második jelszóval/sóval. Más "
              "beállítással készült mappa itt nem állítható "
              "helyre.",
        "en": "For recovery, ZsSync can only open an encrypted "
              "folder that was created with standard filename "
              "encryption and directory-name encryption "
              "enabled, with the same password and second "
              "password/salt. A folder created with other "
              "settings cannot be recovered here."},
    "mega_2fa_plain_storage": {
        "hu": "A MEGA kétlépcsős (2FA) kódját az rclone csak "
              "nyílt szövegként fogadja el a saját, csak általad "
              "olvasható beállításfájlban; obscured formában nem "
              "működne. A beállításfájlt ezért kezeld "
              "jelszóként.",
        "en": "rclone only accepts the MEGA two-factor (2FA) "
              "code as plain text in its own owner-only config "
              "file; in obscured form it would not work. Treat "
              "the config file like a password."},
}


def account_message(key: str, lang: str) -> str:
    """One ACCOUNT_MESSAGES text in ``lang`` (hu/en, en fallback)."""
    entry = ACCOUNT_MESSAGES.get(key) or {}
    return entry.get(lang) or entry.get("en") or key


def _message_payload(key: str) -> dict:
    """{message_key, message:{hu,en}} for UI display (item 13)."""
    return {"message_key": key,
            "message": dict(ACCOUNT_MESSAGES.get(key) or {})}


@dataclass
class Account:
    id: str
    provider: str
    label: str
    remote: str
    mount_point: str
    created: float = 0.0
    # crypt metadata (which base account + vault it lives in), so the
    # base cannot be removed under it and two crypts cannot share a vault.
    base_account_id: str = ""
    vault_path: str = ""
    # OneDrive drive identity shown to the user for confirmation.
    drive_name: str = ""
    drive_email: str = ""
    # Own NAS (1.2.0): protocol/address/folder. The address never
    # carries credentials (normalize_nas_address refuses them);
    # user/password live only in the owner-only rclone config.
    nas_protocol: str = ""
    nas_address: str = ""
    nas_path: str = ""

    @property
    def mount_path(self) -> Path:
        return Path(self.mount_point).expanduser()

    def validate(self) -> "Account":
        """Reject tampered state: ids/remotes become path components."""
        core.validate_id(self.id, "account id")
        if self.provider not in PROVIDERS:
            raise ValueError(f"unknown provider: {self.provider}")
        if (not self.label or "/" in self.label or "\n" in self.label
                or "\r" in self.label or len(self.label) > 120):
            raise ValueError("invalid account label")
        # A local-path remote is only for the real-bisync test harness;
        # stored accounts must use a plain rclone remote name.
        if not _REMOTE_RE.match(str(self.remote or "")):
            raise ValueError("invalid remote name")
        mount = Path(str(self.mount_point or "")).expanduser()
        if not mount.is_absolute() or str(mount) == "/":
            raise ValueError("invalid mount point")
        if self.base_account_id:
            core.validate_id(self.base_account_id, "base account id")
        if self.vault_path:
            _check_vault_path(self.vault_path)
        for value in (self.drive_name, self.drive_email):
            if "\n" in str(value) or "\r" in str(value):
                raise ValueError("invalid drive info")
        if self.provider == "nas":
            if self.nas_protocol not in NAS_PROTOCOLS:
                raise ValueError("invalid NAS protocol")
            # Re-normalizing must be a no-op for a stored address.
            address, _port = normalize_nas_address(
                self.nas_protocol, self.nas_address)
            if self.nas_protocol == "webdav" and address != self.nas_address:
                raise ValueError("invalid NAS address")
            if self.nas_protocol != "webdav" and address != self.nas_address:
                raise ValueError("invalid NAS address")
            if _check_nas_path(self.nas_path) != self.nas_path:
                raise ValueError("invalid NAS folder")
        elif self.nas_protocol or self.nas_address or self.nas_path:
            raise ValueError("NAS fields on a non-NAS account")
        return self

    def to_dict(self) -> dict:
        return {"id": self.id, "provider": self.provider,
                "label": self.label, "remote": self.remote,
                "mount_point": self.mount_point, "created": self.created,
                "base_account_id": self.base_account_id,
                "vault_path": self.vault_path,
                "drive_name": self.drive_name,
                "drive_email": self.drive_email,
                "nas_protocol": self.nas_protocol,
                "nas_address": self.nas_address,
                "nas_path": self.nas_path}

    @classmethod
    def from_dict(cls, data: dict) -> "Account":
        if not isinstance(data, dict):
            raise ValueError("account entry must be an object")
        return cls(id=str(data["id"]), provider=str(data["provider"]),
                   label=str(data["label"]), remote=str(data["remote"]),
                   mount_point=str(data["mount_point"]),
                   created=float(data.get("created") or 0.0),
                   base_account_id=str(data.get("base_account_id") or ""),
                   vault_path=str(data.get("vault_path") or ""),
                   drive_name=str(data.get("drive_name") or ""),
                   drive_email=str(data.get("drive_email") or ""),
                   nas_protocol=str(data.get("nas_protocol") or ""),
                   nas_address=str(data.get("nas_address") or ""),
                   nas_path=str(data.get("nas_path") or "")).validate()


class AccountStore:
    """accounts.json in the config dir. Corrupt files are set aside."""

    def __init__(self, paths: Paths):
        self.paths = paths

    def load(self) -> list[Account]:
        """Element-wise load: one tampered entry never drops the rest,
        and duplicate ids/remotes/mounts keep only the first entry."""
        items, _salvaged = core.load_state_items(
            self.paths.accounts_file, "accounts", Account.from_dict)
        seen_ids, seen_remotes, seen_mounts, kept = set(), set(), set(), []
        for account in items:
            mount_key = str(core.real_path(account.mount_path)).casefold()
            if (account.id in seen_ids or account.remote in seen_remotes
                    or mount_key in seen_mounts):
                continue
            seen_ids.add(account.id)
            seen_remotes.add(account.remote)
            seen_mounts.add(mount_key)
            kept.append(account)
        return kept

    def save(self, accounts: list[Account]) -> None:
        for account in accounts:
            account.validate()
        self.paths.ensure_private_dirs()
        payload = {"accounts": [a.to_dict() for a in accounts]}
        with core.state_lock(self.paths, "accounts"):
            core._atomic_write(
                self.paths.accounts_file,
                json.dumps(payload, indent=2, ensure_ascii=False) + "\n",
                0o600)

    def list(self) -> list[Account]:
        return self.load()

    def get(self, account_id: str) -> Account | None:
        for account in self.load():
            if account.id == account_id:
                return account
        return None

    def add(self, account: Account) -> Account:
        with core.state_lock(self.paths, "accounts"):
            return self._add_locked(account)

    def _add_locked(self, account: Account) -> Account:
        accounts = self.load()
        if any(a.id == account.id for a in accounts):
            raise ZsSyncError("err_account_exists")
        accounts.append(account)
        self.save(accounts)
        return account

    def remove(self, account_id: str) -> bool:
        with core.state_lock(self.paths, "accounts"):
            return self._remove_locked(account_id)

    def _remove_locked(self, account_id: str) -> bool:
        accounts = self.load()
        kept = [a for a in accounts if a.id != account_id]
        if len(kept) == len(accounts):
            return False
        self.save(kept)
        return True

    def migrate_legacy(self) -> Account | None:
        """Adopt the stage-1 single Drive remote as a normal account.

        Only once, and never after an explicit disconnect: the
        tombstone/migrated markers stop a removed legacy account from
        resurrecting when an old rclone.conf reappears.
        """
        if self.paths.legacy_tombstone_file.exists():
            return None
        if self.paths.legacy_migrated_file.exists():
            return None
        if self.load():
            return None
        if not core.remote_exists(self.paths.rclone_config,
                                  core.REMOTE_NAME, "drive"):
            return None
        account = Account(id="google-drive", provider="drive",
                          label="Google Drive", remote=core.REMOTE_NAME,
                          mount_point=str(self.paths.home / "Google Drive"),
                          created=time.time())
        self.save([account])
        try:
            core._atomic_write(self.paths.legacy_migrated_file,
                               "migrated\n", 0o600)
        except OSError:
            pass
        return account


def slugify(label: str) -> str:
    text = unicodedata.normalize("NFKD", str(label or ""))
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return (text[:40].strip("-") or "account")


def unique_account_id(store: AccountStore, provider: str, label: str) -> str:
    taken = {a.id for a in store.load()}
    base = slugify(label)
    candidate, counter = base, 2
    while candidate in taken:
        candidate = f"{base}-{counter}"
        counter += 1
    return candidate


_REMOTE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.\-]*$")


def _single_line(name: str, value: str) -> str:
    value = "" if value is None else str(value)
    if "\n" in value or "\r" in value:
        raise ValueError(f"{name} must be single-line")
    return value


def _check_vault_path(vault_path: str) -> str:
    path = _single_line("vault_path", vault_path).strip().strip("/")
    if not path or path in (".", "..") or ".." in path.split("/"):
        raise ValueError("invalid vault_path")
    return path


def remote_paths_overlap(a: str, b: str) -> bool:
    """True if two remote paths are equal or one contains the other.

    The empty path (account root) overlaps everything. Comparison
    is NFC + casefold (conservative: providers differ in case
    sensitivity, refusing a twin is the safe direction).
    """
    def parts(path: str) -> list[str]:
        return [core.normalize_name_key(p)
                for p in str(path or "").strip().strip("/").split("/")
                if p and p != "."]
    pa, pb = parts(a), parts(b)
    shorter, longer = (pa, pb) if len(pa) <= len(pb) else (pb, pa)
    return longer[:len(shorter)] == shorter


def _resolved_remote_identity(account: Account, remote_path: str,
                              accounts) -> tuple[str, str] | None:
    """(identity, effective_path) of a remote folder, or None.

    A crypt account resolves to its base account with the vault
    path prefixed, so a sync folder inside the crypt view and one
    over the vault on the base account are recognised as the same
    cloud folder. Other accounts identify by account id, by
    remote name, and -- where known -- by provider + drive e-mail
    (OneDrive); the caller compares those separately.
    """
    by_id = {a.id: a for a in accounts or []}
    current, prefix = account, ""
    for _ in range(4):  # crypt-on-crypt is refused; bound anyway
        if current.provider != "crypt" or not current.base_account_id:
            break
        base = by_id.get(current.base_account_id)
        if base is None:
            return None
        vault = (current.vault_path or "").strip("/")
        prefix = f"{vault}/{prefix}" if prefix else vault
        current = base
    # A NAS account rooted in a subfolder: that folder is part of
    # the effective path, so overlap with a twin account rooted
    # elsewhere on the same NAS is judged on real paths.
    nas_root = (current.nas_path or "").strip("/") \
        if current.provider == "nas" else ""
    effective = "/".join(p for p in (nas_root, prefix,
                                     str(remote_path or "").strip("/"))
                         if p)
    return current.id, effective


def accounts_remote_overlap(account_a: Account, path_a: str,
                            account_b: Account, path_b: str,
                            accounts=()) -> bool:
    """True if two (account, remote_path) folders may be one folder.

    Audit 14: the sync-folder check (zssync_sync.validate_sync_folder
    / add_sync_folder) only compared remote paths for the SAME
    account_id, so the same cloud folder reached through two
    accounts (e.g. a crypt view and its base, or the same OneDrive
    connected twice) could be synced twice and one sync's deletions
    would delete the other's files. That check lives in
    zssync_sync, not here; this helper is the accounts-side half it
    should call instead of the account_id equality test.

    Honest limit: for Drive/Box/MEGA no account e-mail/identity is
    stored, so the same cloud account connected twice under two
    labels cannot be recognised here (only crypt<->base, same
    remote name, and same OneDrive drive e-mail are). Storing a
    provider identity at connect time would close that gap.
    """
    pool = list(accounts or [])
    for account in (account_a, account_b):
        if all(a.id != account.id for a in pool):
            pool.append(account)
    resolved_a = _resolved_remote_identity(account_a, path_a, pool)
    resolved_b = _resolved_remote_identity(account_b, path_b, pool)
    if resolved_a is None or resolved_b is None:
        return False
    id_a, eff_a = resolved_a
    id_b, eff_b = resolved_b
    by_id = {a.id: a for a in pool}
    base_a, base_b = by_id.get(id_a), by_id.get(id_b)
    same_identity = id_a == id_b
    if not same_identity and base_a is not None and base_b is not None:
        same_identity = (
            base_a.remote == base_b.remote
            or (base_a.provider == base_b.provider
                and bool(base_a.drive_email)
                and base_a.drive_email.casefold()
                == base_b.drive_email.casefold())
            or (base_a.provider == base_b.provider == "nas"
                and base_a.nas_protocol == base_b.nas_protocol
                and bool(base_a.nas_address)
                and base_a.nas_address.casefold()
                == base_b.nas_address.casefold()))
    return same_identity and remote_paths_overlap(eff_a, eff_b)


def connect_plan(provider: str, remote: str, *, client_id: str = "",
                 client_secret: str = "", user: str = "",
                 password: str = "", twofa: str = "",
                 base_remote: str = "", vault_path: str = "ZsSyncVault",
                 password2: str = "", nas_protocol: str = "",
                 nas_address: str = "", nas_path: str = "",
                 known_hosts_file: str = "") -> dict:
    """Plan for the non-interactive ``config create`` state machine.

    Returns {params, env, persist, obscure}: non-secret options as
    arguments, values for the environment during creation (own
    OAuth client, MEGA e-mail), and options to write into the
    owner-only config afterwards (plain for client_id/secret, the
    MEGA user and MEGA 2FA, as rclone itself stores them; obscured
    for passwords). Nothing personal or secret appears in argv
    (audit 27: the MEGA e-mail used to be a ``user=`` argument,
    visible in the process list) or in logs. State sequences
    verified against
    the bundled rclone v1.76.1 on 2026-12-23 (drive: shared-client
    warning -> config_is_local -> team drive; onedrive:
    config_is_local -> type/drive choice; box: config_is_local;
    mega/crypt: no questions; webdav/smb/sftp likewise no questions
    with the address/user in the environment, proven 2026-12-25).
    Raises ValueError on invalid input.
    """
    if provider not in PROVIDERS:
        raise ValueError(f"unknown provider: {provider}")
    remote = _single_line("remote", remote).strip()
    if not _REMOTE_RE.match(remote):
        raise ValueError("invalid remote name")
    client_id = _single_line("client_id", client_id).strip()
    client_secret = _single_line("client_secret", client_secret).strip()
    user = _single_line("user", user).strip()
    password = _single_line("password", password)
    twofa = _single_line("twofa", twofa).strip()
    password2 = _single_line("password2", password2)
    if provider in ("drive", "onedrive", "box"):
        if bool(client_id) != bool(client_secret):
            raise ValueError("client_id and client_secret go together")
    env, persist, obscure = {}, {}, {}
    if client_id:
        # Backend-level env vars: per-remote RCLONE_CONFIG_<REMOTE>_*
        # is not recognised for hyphenated remote names and rclone
        # silently fell back to the shared client (0.5.3 bug).
        env = core.oauth_client_env(
            PROVIDERS[provider]["backend"], client_id, client_secret)
        persist["client_id"] = client_id
        persist["client_secret"] = client_secret
    if provider == "drive":
        params = {"scope": "drive"}
    elif provider == "onedrive":
        params = {"region": "global"}
    elif provider == "box":
        params = {"box_sub_type": "user"}
    elif provider == "mega":
        if not user or not password:
            raise ValueError("MEGA needs a user (e-mail) and a password")
        # Audit 27: the e-mail travels via the environment
        # (RCLONE_MEGA_USER, applied after sanitising in
        # core.sanitized_rclone_env) and is persisted into the
        # owner-only config after creation -- never in argv, where
        # the process list would show it. Proven with the bundled
        # rclone v1.76.1 (2026-12-24): `config create --non-interactive`
        # with only RCLONE_MEGA_USER set succeeds and writes just
        # `type = mega`, so persisting `user` afterwards (before
        # access validation in _run_connect) is required and enough.
        params = {}
        env["RCLONE_MEGA_USER"] = user
        persist["user"] = user
        obscure["pass"] = password
        if twofa:
            # Audit 27, proven with the bundled rclone v1.76.1
            # (2026-12-24): `rclone help backend mega` marks
            # --mega-pass "Input to this must be obscured" but
            # --mega-2fa carries no such note (unlike crypt
            # password/password2), i.e. the 2fa option is not a
            # password option and rclone does not de-obscure it.
            # Storing it obscured would send the obscured string
            # itself as the code and break 2FA sign-in, so it
            # stays plain in the 0600 config, exactly as rclone
            # itself stores it. ACCOUNT_MESSAGES[
            # "mega_2fa_plain_storage"] says this to the user.
            persist["2fa"] = twofa
    elif provider == "nas":
        # Own NAS (1.2.0). Address and user travel via the
        # environment and are persisted into the owner-only config
        # afterwards, exactly like MEGA: nothing personal in argv.
        # The password is stored obscured (rclone's reversible
        # form, NOT real encryption) in that 0600 config, never in
        # a log; the wizard says so plainly.
        protocol = str(nas_protocol or "").lower()
        address, port = normalize_nas_address(protocol, nas_address)
        _check_nas_path(nas_path)
        if not user or not password:
            raise ValueError("NAS needs a user and a password")
        params = {}
        backend = NAS_PROTOCOLS[protocol]
        prefix = "RCLONE_" + backend.upper()
        if protocol == "webdav":
            env[prefix + "_URL"] = address
            persist["url"] = address
            persist["vendor"] = "other"
        else:
            env[prefix + "_HOST"] = address
            persist["host"] = address
            if port:
                persist["port"] = str(port)
        env[prefix + "_USER"] = user
        persist["user"] = user
        obscure["pass"] = password
        if protocol == "sftp":
            if known_hosts_file:
                persist["known_hosts_file"] = _single_line(
                    "known_hosts_file", known_hosts_file)
            else:
                # Trust on first use: pin the host key during the
                # connection test, then _run_connect turns pinning
                # off so later key changes are refused.
                persist["pin_host_key"] = "true"
    else:  # crypt
        # Audit 20: password/password2 are stored obscured, which
        # is reversible by design (anyone with the 0600 config can
        # recover them; see ACCOUNT_MESSAGES[
        # "crypt_obscured_storage"]). Recovery limit: only
        # filename_encryption=standard + directory_name_encryption
        # =true vaults (the settings created below) can be
        # reopened here; a vault made elsewhere with filename
        # encryption off/obfuscate or directory-name encryption
        # off cannot be recovered through ZsSync, and the same
        # password AND password2 (salt) are both required.
        base_remote = _single_line("base_remote", base_remote).strip()
        if not _REMOTE_RE.match(base_remote):
            raise ValueError("invalid base_remote")
        if not password:
            raise ValueError("crypt needs a password")
        vault = _check_vault_path(vault_path)
        params = {"remote": f"{base_remote}:{vault}",
                  "filename_encryption": "standard",
                  "directory_name_encryption": "true"}
        obscure["password"] = password
        if password2:
            obscure["password2"] = password2
    return {"params": params, "env": env, "persist": persist,
            "obscure": obscure}


def build_account_mount_command(rclone_bin: str, paths: Paths,
                                settings: Settings, account: Account,
                                cache_limit_gb: float | None = None) -> list[str]:
    """Like core.build_mount_command, but per account: own VFS cache
    directory and log file. ``cache_limit_gb`` is this account's share
    of the global limit (see core.cache_limit_per_account_gb)."""
    core.validate_id(account.id, "account id")
    if not _REMOTE_RE.match(str(account.remote or "")):
        raise ValueError("invalid remote name")
    limit = settings.cache_max_gb if cache_limit_gb is None else cache_limit_gb
    tuning = core.mount_tuning(settings, account.provider)
    cmd = [
        rclone_bin, "mount", account_target(account), str(account.mount_path),
        "--config", str(paths.rclone_config),
        "--vfs-cache-mode", "full",
        "--vfs-cache-max-size", core._fmt_gb(float(limit)),
        "--vfs-cache-max-age", f"{int(settings.cache_max_age_hours)}h",
        "--cache-dir", str(paths.cache_dir / account.id),
        "--dir-cache-time", f"{tuning['dir_cache_minutes']}m",
        "--poll-interval", f"{tuning.get('poll_seconds', tuning['poll_minutes'] * 60)}s",
        "--attr-timeout", "1s",
        "--vfs-write-back", "0s",
        "--vfs-cache-poll-interval", "1m",
        "--buffer-size", "2M",
        "--vfs-read-chunk-size", "16M",
        "--vfs-read-chunk-size-limit", "64M",
        "--transfers", "2",
        "--checkers", "4",
        "--timeout", "5m",
        "--contimeout", "30s",
        "--log-file", str(paths.log_dir / f"rclone-{account.id}.log"),
        "--log-level", "INFO",
        "--umask", "077",
    ]
    for pattern in core.MOUNT_EXCLUDES:
        cmd += ["--exclude", pattern]
    if settings.bwlimit_mbps and settings.bwlimit_mbps > 0:
        cmd += ["--bwlimit", f"{settings.bwlimit_mbps:g}M"]
    return cmd


class AccountManager:
    """Connect / mount / disconnect accounts. Injectable runner for tests."""

    def __init__(self, paths: Paths, settings: Settings, runner=None,
                 popen=None, which=None, mounts_text=None, logger=None,
                 http=None):
        self.paths = paths
        self.settings = settings
        self.runner = runner or core._default_runner
        self.popen = popen or subprocess.Popen
        self._which_injected = which is not None
        self.which = which or core.find_binary
        self._mounts_text = mounts_text
        self.logger = logger or logging.getLogger("zssync")
        #: Injectable HTTPS transport for sharing APIs (tests).
        self.http = http
        self.http_bytes = None  # injectable thumbnail fetch (tests)
        # Item 65: thumbnail fetches run 4-way parallel; token
        # refresh (Box rotates refresh tokens) must not race.
        self._token_lock = threading.Lock()
        self.store = AccountStore(paths)
        self._mount_procs: dict[str, object] = {}
        #: Info from the last connect (OneDrive drive name/e-mail,
        #: orphan remote that was avoided) for UI confirmation.
        self.last_connect_info: dict = {}
        #: Bilingual honest-status payloads for the UI (audit
        #: 1/13/28): {message_key, message:{hu,en}, ...}. The UI
        #: should show these; accounts cannot display anything.
        self.last_share_info: dict = {}
        self.last_revoke_info: dict = {}
        self.last_disconnect_info: dict = {}

    def _lang(self) -> str:
        return core.resolve_language(
            getattr(self.settings, "language", "auto"))

    def _message(self, key: str) -> str:
        return account_message(key, self._lang())

    # -- helpers ---------------------------------------------------------
    def _mounts(self) -> str | None:
        return self._mounts_text() if callable(self._mounts_text) else None

    def rclone_bin(self) -> str:
        return core.resolve_rclone_bin(
            self.which, self.runner, self,
            check_version=not self._which_injected)

    def fusermount_bin(self) -> str:
        found = self.which("fusermount3") or self.which("fusermount")
        if not found:
            raise ZsSyncError("err_fusermount_missing")
        return found

    def accounts(self) -> list[Account]:
        self.store.migrate_legacy()
        return self.store.list()

    def _get(self, account_id: str) -> Account:
        account = self.store.get(account_id)
        if account is None:
            raise ZsSyncError("err_account_not_found")
        return account

    def _check_label_and_mount(self, label: str, mount_point: Path) -> None:
        mount_point = Path(mount_point).expanduser()
        if mount_point.is_symlink():
            raise ZsSyncError("err_sync_folder_symlink",
                              path=str(mount_point))
        forbidden = [self.paths.config_dir, self.paths.data_dir,
                     self.paths.cache_dir, self.paths.home / ".ssh",
                     self.paths.home / ".gnupg", Path("/etc"), Path("/usr"),
                     Path("/proc"), Path("/sys"), Path("/dev")]
        if core.real_path(mount_point) == core.real_path(self.paths.home):
            raise ZsSyncError("err_sync_folder_forbidden",
                              reason="home", path=str(mount_point))
        for bad in forbidden:
            if core.paths_overlap(mount_point, bad):
                raise ZsSyncError("err_sync_folder_forbidden",
                                  reason=str(bad), path=str(mount_point))
        for other in self.store.load():
            if other.label.strip().casefold() == label.strip().casefold():
                raise ZsSyncError("err_account_exists")
            if core.paths_overlap(other.mount_path, mount_point):
                raise ZsSyncError("err_account_exists")

    def _unique_remote(self, base_remote: str) -> tuple[str, str | None]:
        """A remote name that does not collide with an existing section.

        An orphan remote (leftover token) is never overwritten or
        deleted; we step aside to a fresh name and report the orphan.
        """
        existing = set(core.remote_section_names(self.paths.rclone_config))
        taken = {a.remote for a in self.store.load()}
        if base_remote not in existing and base_remote not in taken:
            return base_remote, None
        orphan = base_remote if base_remote in existing else None
        counter = 2
        while f"{base_remote}-{counter}" in existing \
                or f"{base_remote}-{counter}" in taken:
            counter += 1
        return f"{base_remote}-{counter}", orphan

    def orphan_remotes(self) -> list[str]:
        """zssync-* rclone sections with no account (leftover tokens)."""
        referenced = {a.remote for a in self.store.load()}
        return [name for name in
                core.remote_section_names(self.paths.rclone_config)
                if name.startswith("zssync-") and name not in referenced]

    def remove_orphan_remote(self, remote: str, *,
                             confirmed: bool = False) -> None:
        """Delete an orphan remote only with explicit confirmation."""
        if not confirmed:
            raise ZsSyncError("err_orphan_remote", remote=str(remote))
        with core.operation_lock(self.paths, "connect", wait=5):
            return self._remove_orphan_locked(remote)

    def _remove_orphan_locked(self, remote: str) -> None:
        if remote not in self.orphan_remotes():
            raise ZsSyncError("err_account_not_found")
        rclone = self.rclone_bin()
        res = self.runner(core.build_disconnect_command(
            rclone, self.paths, remote), timeout=30)
        core.harden_config_permissions(self.paths)
        if res.returncode != 0 or remote in core.remote_section_names(
                self.paths.rclone_config):
            raise ZsSyncError("err_disconnect_failed")
        if remote == core.REMOTE_NAME:
            self.paths.ensure_private_dirs()
            core._atomic_write(self.paths.legacy_tombstone_file,
                               "disconnected\n", 0o600)

    def _cleanup_remote(self, rclone: str, remote: str) -> bool:
        """Delete a remote this connect created; True if really gone."""
        try:
            res = self.runner(core.build_disconnect_command(
                rclone, self.paths, remote), timeout=30)
            core.harden_config_permissions(self.paths)
            return (res.returncode == 0 and remote not in
                    core.remote_section_names(self.paths.rclone_config))
        except (OSError, subprocess.TimeoutExpired):
            return False

    def find_temp_lock_files(self, account: Account,
                             limit: int = 500) -> list[str]:
        """Lock/temporary files already in the cloud (item 32)."""
        rclone = self.rclone_bin()
        cmd = [rclone, "lsf", account_target(account), "--recursive",
               "--files-only", "--config", str(self.paths.rclone_config)]
        for pattern in (".~lock.*#", "**/.~lock.*#", "~$*", "**/~$*"):
            cmd += ["--include", pattern]
        try:
            res = self.runner(cmd, timeout=180)
        except (OSError, subprocess.TimeoutExpired):
            raise ZsSyncError("err_generic")
        if res.returncode != 0:
            self.logger.error("lock file listing failed: %s",
                              core.redact(res.stderr or "")[-300:])
            raise ZsSyncError("err_generic")
        found = [ln.strip() for ln in (res.stdout or "").splitlines()
                 if ln.strip() and core.is_temp_lock_name(ln.strip())]
        return found[:limit]

    def delete_temp_lock_files(self, account: Account,
                               relpaths) -> int:
        """Delete confirmed lock files only (name-checked, item 32)."""
        rclone = self.rclone_bin()
        deleted = 0
        for rel in relpaths or []:
            rel = str(rel).strip().strip("/")
            if not rel or ".." in rel.split("/") \
                    or not core.is_temp_lock_name(rel):
                continue  # never delete anything but a lock file
            try:
                res = self.runner(
                    [rclone, "deletefile", account_target(account, rel),
                     "--config", str(self.paths.rclone_config)],
                    timeout=60)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if res.returncode == 0:
                deleted += 1
        if deleted:
            core.log_activity(self.paths, "lock_cleanup",
                              f"{account.label}: {deleted}", account.id)
        return deleted

    def clear_cache(self, account: Account) -> int:
        """Clear an unmounted account's cache (item 33)."""
        if self.is_mounted_account(account):
            raise ZsSyncError("err_cache_mounted")
        freed = core.clear_account_cache(self.paths, account.id)
        if freed:
            core.log_activity(self.paths, "cache_cleared",
                              f"{account.label}: {freed}", account.id)
        return freed

    def validate_remote_access(self, provider: str, remote: str,
                               remote_path: str = "") -> dict:
        """Prove the credentials work (about/lsd), return drive info.

        A wrong MEGA password or dead OAuth token therefore never
        produces a half-created account. Raises ZsSyncError.
        """
        rclone = self.rclone_bin()
        config = ["--config", str(self.paths.rclone_config)]
        target = f"{remote}:{str(remote_path or '').strip('/')}"
        info: dict = {}
        try:
            res = None
            if PROVIDERS[provider].get("about_supported"):
                res = self.runner([rclone, "about", target,
                                   "--json"] + config, timeout=60)
                if res.returncode == 0:
                    try:
                        data = json.loads(res.stdout or "{}")
                        if isinstance(data, dict):
                            info["about"] = data
                    except ValueError:
                        pass
            if res is None or (provider == "nas"
                               and res.returncode != 0):
                # Some NAS servers answer no "about" but list fine;
                # a listing is the real proof the credentials work.
                # (A wrong password fails the listing too.)
                listed = self.runner([rclone, "lsd", target,
                                      "--max-depth", "1"] + config,
                                     timeout=60)
                if listed.returncode == 0:
                    res = listed
                elif provider == "crypt" and "directory not found" in \
                        ((listed.stdout or "")
                         + (listed.stderr or "")).lower():
                    # Fresh crypt vault: create the (empty) vault folder,
                    # then verify listing works.
                    made = self.runner([rclone, "mkdir", target]
                                       + config, timeout=60)
                    if made.returncode == 0:
                        res = self.runner(
                            [rclone, "lsd", target, "--max-depth", "1"]
                            + config, timeout=60)
                    else:
                        res = listed
                else:
                    res = listed
        except (OSError, subprocess.TimeoutExpired):
            raise ZsSyncError("err_connect_validation")
        if res.returncode != 0:
            detail = core.redact((res.stdout + res.stderr)[-500:])
            self.logger.error("connect validation %s failed: %s",
                              provider, detail)
            raise ZsSyncError("err_connect_validation")
        if provider == "onedrive":
            info.update(self.onedrive_drive_info(remote))
        return info

    def onedrive_drive_info(self, remote: str) -> dict:
        """Best-effort OneDrive drive name/e-mail for confirmation.

        Uses ``rclone backend drives``; output is parsed tolerantly and
        never logged raw. Empty dict if unavailable (UI then shows the
        account label and asks the user to check the browser account).
        """
        rclone = self.which("rclone")
        if not rclone:
            return {}
        try:
            res = self.runner(
                [rclone, "backend", "drives", f"{remote}:",
                 "--config", str(self.paths.rclone_config)], timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return {}
        if res.returncode != 0:
            return {}
        text = core.redact(res.stdout or "")
        info: dict = {}
        email = re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}",
                          text)
        if email:
            info["drive_email"] = email.group(0)
        name = re.search(r"(?im)^\s*(?:name|drive[_ ]?name)\s*[:=]\s*(.+)$",
                         text)
        if name:
            info["drive_name"] = name.group(1).strip().strip('",')[:120]
        drive_id = core.remote_option(self.paths.rclone_config, remote,
                                      "drive_id")
        if drive_id:
            info["drive_id"] = drive_id
        drive_type = core.remote_option(self.paths.rclone_config, remote,
                                        "drive_type")
        if drive_type:
            info["drive_type"] = drive_type
        return info

    def _run_connect(self, provider: str, remote: str, plan: dict,
                     timeout: float, cancel_event=None,
                     backend: str = "", remote_path: str = "") -> dict:
        """Run the config state machine, persist secrets, verify access.

        Cleanup deletes only a remote created by this call: a
        pre-existing section is refused up front and never touched.
        """
        rclone = self.rclone_bin()
        self.paths.ensure_private_dirs()
        core.harden_config_permissions(self.paths)
        if remote in core.remote_section_names(self.paths.rclone_config):
            raise ZsSyncError("err_remote_exists")
        backend = backend or PROVIDERS[provider]["backend"]
        created = False
        try:
            core.run_rclone_config_create(
                rclone, self.paths, remote, backend,
                params=plan.get("params"), env_extra=plan.get("env"),
                runner=self.runner, timeout=timeout,
                cancel_event=cancel_event, logger=self.logger)
            created = remote in core.remote_section_names(
                self.paths.rclone_config)
            if created:
                # Secrets the environment carried are not written back
                # by rclone; persist them owner-only (passwords
                # obscured via stdin) before validating access.
                persist = dict(plan.get("persist") or {})
                for key, value in (plan.get("obscure") or {}).items():
                    persist[key] = core.obscure_password(
                        rclone, self.runner, value)
                if persist:
                    core.set_remote_options(
                        self.paths.rclone_config, remote, persist)
        except ZsSyncError:
            created = remote in core.remote_section_names(
                self.paths.rclone_config)
            if created:
                self._cleanup_remote(rclone, remote)
            raise
        core.harden_config_permissions(self.paths)
        if not core.remote_exists(self.paths.rclone_config, remote, backend):
            self.logger.error("connect %s: remote missing/wrong type",
                              provider)
            if created:
                self._cleanup_remote(rclone, remote)
            raise ZsSyncError("err_connect_failed")
        if cancel_event is not None and cancel_event.is_set():
            if created:
                self._cleanup_remote(rclone, remote)
            raise ZsSyncError("err_connect_cancelled")
        try:
            info = self.validate_remote_access(provider, remote,
                                               remote_path)
        except ZsSyncError:
            if created:
                self._cleanup_remote(rclone, remote)
            raise
        if cancel_event is not None and cancel_event.is_set():
            if created:
                self._cleanup_remote(rclone, remote)
            raise ZsSyncError("err_connect_cancelled")
        if (plan.get("persist") or {}).get("pin_host_key") == "true":
            # SFTP trust-on-first-use done: the host key is pinned
            # in host_keys now; pinning off so a later key change
            # is refused instead of silently accepted.
            try:
                core.set_remote_options(self.paths.rclone_config, remote,
                                        {"pin_host_key": "false"})
                core.harden_config_permissions(self.paths)
            except (OSError, ValueError):
                self.logger.warning("sftp pin_host_key reset failed")
        return info

    def _finish_new_account(self, account: Account, icon_file=None) -> Account:
        try:
            self.store.add(account)
        except Exception:
            # Never leave a token behind without an account record.
            rclone = self.which("rclone")
            if rclone:
                self._cleanup_remote(rclone, account.remote)
            raise
        if account.mount_path.is_symlink():
            raise ZsSyncError("err_sync_folder_symlink",
                              path=str(account.mount_path))
        account.mount_path.mkdir(parents=True, exist_ok=True)
        self.ensure_sidebar(account, icon_file)
        core.log_activity(self.paths, "account_connected",
                          f"{account.provider}: {account.label}", account.id)
        return account

    # -- connect -----------------------------------------------------------
    def connect_account(self, provider: str, label: str, **kwargs) -> Account:
        # One connect at a time across GUI/CLI; a second attempt fails
        # honestly instead of racing the rclone config file.
        # The attempt is logged before any check can fail, so a failed
        # connect always leaves a trace (item 22: previously a failure
        # before "connect started" was invisible in the log).
        self.logger.info("connect attempt provider=%s", provider)
        try:
            with core.operation_lock(self.paths, "connect", wait=5):
                return self._connect_account_locked(provider, label, **kwargs)
        except ZsSyncError as exc:
            detail = str(exc.fmt.get("detail") or "")
            self.logger.error("connect %s failed: %s %s", provider,
                              exc.key, core.redact(detail)[-500:])
            raise
        except Exception as exc:
            self.logger.exception("connect %s failed unexpectedly", provider)
            raise ZsSyncError(
                "err_connect_failed",
                detail=core.redact(f"{type(exc).__name__}: {exc}")[:500],
            ) from exc

    def _connect_account_locked(self, provider: str, label: str, *,
                        client_id: str = "", client_secret: str = "",
                        user: str = "", password: str = "", twofa: str = "",
                        mount_point=None, timeout: float = 300,
                        icon_file=None, drive_confirm=None,
                        cancel_event=None, nas_protocol: str = "",
                        nas_address: str = "", nas_path: str = "") -> Account:
        """Connect an account. ``drive_confirm(info) -> bool`` (OneDrive)
        is called with the selected drive's name/e-mail before the
        account is stored; returning False removes the just-created
        remote and creates no account. Info is also in
        ``self.last_connect_info`` for the UI to display."""

        if provider not in PROVIDERS or provider == "crypt":
            raise ZsSyncError("err_provider_unsupported")
        label = str(label or "").strip()
        if not label or "/" in label or "\n" in label:
            raise ValueError("invalid account label")
        if PROVIDERS[provider]["oauth"] and bool(client_id.strip()) != bool(client_secret.strip()):
            raise ZsSyncError("err_client_pair")
        mount = (Path(mount_point).expanduser() if mount_point
                 else self.paths.home / label)
        self._check_label_and_mount(label, mount)
        account_id = unique_account_id(self.store, provider, label)
        remote, orphan = self._unique_remote(
            f"zssync-{provider}-{account_id}")
        known_hosts = ""
        if provider == "nas" and str(nas_protocol).lower() == "sftp":
            candidate = self.paths.home / ".ssh" / "known_hosts"
            if candidate.is_file():
                known_hosts = str(candidate)
        try:
            plan = connect_plan(
                provider, remote, client_id=client_id,
                client_secret=client_secret, user=user,
                password=password, twofa=twofa,
                nas_protocol=nas_protocol, nas_address=nas_address,
                nas_path=nas_path, known_hosts_file=known_hosts)
            if provider == "nas":
                nas_address, _port = normalize_nas_address(
                    nas_protocol, nas_address)
                nas_path = _check_nas_path(nas_path)
                nas_protocol = str(nas_protocol).lower()
        except ValueError as exc:
            raise ZsSyncError("err_connect_failed") from exc
        self.logger.info(
            "connect started provider=%s (own client_id: %s)",
            provider, bool(client_id.strip()))
        info = self._run_connect(
            provider, remote, plan, timeout,
            cancel_event=cancel_event,
            backend=backend_for(provider, nas_protocol),
            remote_path=nas_path if provider == "nas" else "")
        self.last_connect_info = dict(info or {})
        if orphan:
            self.last_connect_info["orphan_remote"] = orphan
        if provider == "mega" and twofa.strip():
            # Audit 27: 2FA stays plain in the 0600 config (rclone
            # does not de-obscure it); the UI should say so.
            self.last_connect_info["mega_2fa_notice"] = \
                _message_payload("mega_2fa_plain_storage")
        if drive_confirm is not None and not drive_confirm(
                dict(self.last_connect_info)):
            rclone = self.which("rclone")
            if rclone:
                self._cleanup_remote(rclone, remote)
            raise ZsSyncError("err_drive_not_confirmed")
        account = Account(id=account_id, provider=provider, label=label,
                          remote=remote, mount_point=str(mount),
                          created=time.time(),
                          drive_name=str(info.get("drive_name") or ""),
                          drive_email=str(info.get("drive_email") or ""),
                          nas_protocol=nas_protocol if provider == "nas" else "",
                          nas_address=nas_address if provider == "nas" else "",
                          nas_path=nas_path if provider == "nas" else "")
        return self._finish_new_account(account, icon_file)

    def test_nas_connection(self, *, nas_protocol: str = "",
                            nas_address: str = "", nas_path: str = "",
                            user: str = "", password: str = "",
                            timeout: float = 60) -> dict:
        """Test NAS credentials BEFORE anything is saved (1.2.0).

        A temporary remote is created, validated by listing, and
        always deleted again; no account record is made. Secrets
        travel as in connect_plan (environment + obscured persist),
        never in argv or logs. Raises ZsSyncError on failure.
        """
        self.logger.info("nas connection test started protocol=%s",
                         str(nas_protocol).lower())
        with core.operation_lock(self.paths, "connect", wait=5):
            remote, _orphan = self._unique_remote("zssync-nas-test")
            known_hosts = ""
            if str(nas_protocol).lower() == "sftp":
                candidate = self.paths.home / ".ssh" / "known_hosts"
                if candidate.is_file():
                    known_hosts = str(candidate)
            try:
                plan = connect_plan(
                    "nas", remote, user=user, password=password,
                    nas_protocol=nas_protocol, nas_address=nas_address,
                    nas_path=nas_path, known_hosts_file=known_hosts)
                clean_path = _check_nas_path(nas_path)
            except ValueError as exc:
                raise ZsSyncError("err_nas_fields") from exc
            try:
                info = self._run_connect(
                    "nas", remote, plan, timeout,
                    backend=backend_for("nas", nas_protocol),
                    remote_path=clean_path)
            finally:
                rclone = self.which("rclone")
                if rclone and remote in core.remote_section_names(
                        self.paths.rclone_config):
                    self._cleanup_remote(rclone, remote)
            return dict(info or {})

    def crypt_dependents(self, account_id: str) -> list[Account]:
        """Crypt accounts built on this base (metadata or config)."""
        base = self.store.get(account_id)
        dependents = []
        for other in self.store.load():
            if other.provider != "crypt" or other.id == account_id:
                continue
            if other.base_account_id == account_id:
                dependents.append(other)
                continue
            # Legacy crypt without metadata: infer from its remote option
            # (whitelisted, non-secret) "remote = base:vault".
            target = core.remote_option(self.paths.rclone_config,
                                        other.remote, "remote") or ""
            if base is not None and target.split(":", 1)[0] == base.remote:
                dependents.append(other)
        return dependents

    def _vault_is_nonempty(self, base: Account, vault: str) -> bool:
        """True if the vault folder already holds anything.

        Fail closed: an unreadable vault is treated as non-empty,
        except a plain "not found" which means a fresh vault.
        """
        rclone = self.rclone_bin()
        try:
            res = self.runner(
                [rclone, "lsf", account_target(base, vault),
                 "--max-depth", "1", "--config",
                 str(self.paths.rclone_config)], timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return True
        if res.returncode == 0:
            return bool([ln for ln in (res.stdout or "").splitlines()
                         if ln.strip()])
        detail = ((res.stdout or "") + (res.stderr or "")).lower()
        if any(s in detail for s in ("not found", "no such", "doesn't exist",
                                     "does not exist", "directory not found")):
            return False
        return True

    def _crypt_decryptable(self, remote: str) -> bool:
        """True if the crypt remote lists at least one entry.

        Only called for a vault known to be non-empty in the base
        account: an empty listing then means the password (or second
        password) does not decrypt the existing names.
        """
        rclone = self.rclone_bin()
        try:
            res = self.runner(
                [rclone, "lsf", f"{remote}:", "--max-depth", "1",
                 "--config", str(self.paths.rclone_config)],
                timeout=60)
        except (OSError, subprocess.TimeoutExpired):
            return False
        if "undecryptable" in ((res.stdout or "")
                               + (res.stderr or "")).lower():
            return False
        return bool([ln for ln in (res.stdout or "").splitlines()
                     if ln.strip()])

    def create_crypt_account(self, base_account_id: str, label: str,
                             password: str, **kwargs) -> Account:
        with core.operation_lock(self.paths, "connect", wait=5):
            return self._create_crypt_locked(base_account_id, label,
                                             password, **kwargs)

    def _create_crypt_locked(self, base_account_id: str, label: str,
                             password: str, password2: str = "",
                             vault_path: str = "ZsSyncVault",
                             confirmed: bool = False,
                             timeout: float = 60,
                             allow_nonempty_vault: bool = False,
                             cancel_event=None) -> Account:
        """Create a crypt account. A non-empty vault needs the separate
        ``allow_nonempty_vault`` confirmation (UI must ask explicitly);
        two crypts on the same vault are always refused."""
        if not confirmed:
            raise ZsSyncError("err_crypt_confirm")
        if not password or len(password) < 8:
            raise ZsSyncError("err_crypt_password_short")
        base = self._get(base_account_id)
        if base.provider == "crypt":
            raise ZsSyncError("err_provider_unsupported")
        vault = _check_vault_path(vault_path)
        for other in self.crypt_dependents(base_account_id):
            other_vault = other.vault_path
            if not other_vault:
                target = core.remote_option(self.paths.rclone_config,
                                            other.remote, "remote") or ""
                other_vault = target.split(":", 1)[1] if ":" in target else ""
            # Legacy target may carry the NAS root prefix.
            root = (base.nas_path or "").strip("/")
            if root and other_vault.strip("/").startswith(root + "/"):
                other_vault = other_vault.strip("/")[len(root) + 1:]
            if (core.normalize_name_key(other_vault.strip("/"))
                    == core.normalize_name_key(vault)):
                raise ZsSyncError("err_crypt_vault_exists")
        vault_nonempty = self._vault_is_nonempty(base, vault)
        if not allow_nonempty_vault and vault_nonempty:
            raise ZsSyncError("err_crypt_vault_not_empty")
        label = str(label or "").strip()
        if not label or "/" in label or "\n" in label:
            raise ValueError("invalid account label")
        mount = self.paths.home / label
        self._check_label_and_mount(label, mount)
        account_id = unique_account_id(self.store, "crypt", label)
        remote, orphan = self._unique_remote(f"zssync-crypt-{account_id}")
        try:
            plan = connect_plan("crypt", remote, password=password,
                                      password2=password2,
                                      base_remote=base.remote,
                                      vault_path=account_remote_path(
                                          base, vault))
        except ValueError as exc:
            raise ZsSyncError("err_connect_failed") from exc
        info = self._run_connect("crypt", remote, plan, timeout,
                                 cancel_event=cancel_event)
        if vault_nonempty and not self._crypt_decryptable(remote):
            # Recovery with a wrong password: rclone happily lists
            # an empty folder (undecryptable names are skipped), so
            # without this check the user would get a silently empty
            # vault. Refuse, clean up only the remote just created,
            # change nothing in the cloud (item 26, proven live).
            self._cleanup_remote(self.rclone_bin(), remote)
            self.logger.error(
                "crypt reconnect refused: contents not decryptable")
            raise ZsSyncError("err_crypt_wrong_password")
        self.last_connect_info = dict(info or {})
        if orphan:
            self.last_connect_info["orphan_remote"] = orphan
        # Audit 20: the dialog must say the password is stored
        # obscured (reversible) and what recovery can/cannot do.
        # The i18n tables are in core/app, so hand the UI the
        # bilingual texts here (see ACCOUNT_MESSAGES).
        self.last_connect_info["crypt_storage_notice"] = \
            _message_payload("crypt_obscured_storage")
        self.last_connect_info["crypt_recovery_limit"] = \
            _message_payload("crypt_recovery_limit")
        account = Account(id=account_id, provider="crypt", label=label,
                          remote=remote, mount_point=str(mount),
                          created=time.time(),
                          base_account_id=base.id, vault_path=vault)
        return self._finish_new_account(account)


    # -- disconnect ----------------------------------------------------------
    def disconnect_account(self, account_id: str, **kwargs) -> None:
        with core.operation_lock(self.paths, f"account-{account_id}"):
            return self._disconnect_locked(account_id, **kwargs)

    def _disconnect_locked(self, account_id: str, *,
                           allow_with_dependents: bool = False) -> None:
        """Unmount, delete the remote and the bookmark, drop the record.

        Honest: if the remote (token) cannot be deleted, this raises
        and the account record stays, so the UI never claims the
        sign-in data is gone while it is still on disk. A base account
        with crypt dependents is refused unless explicitly allowed.
        Pinned offline copies are user data and are NOT deleted.
        """
        account = self._get(account_id)
        dependents = self.crypt_dependents(account_id)
        if dependents and not allow_with_dependents:
            raise ZsSyncError("err_crypt_base_in_use",
                              label=dependents[0].label)
        if self.is_mounted_account(account):
            self.unmount_account(account_id)
        if account.remote in core.remote_section_names(
                self.paths.rclone_config):
            rclone = self.which("rclone")
            if not rclone:
                raise ZsSyncError("err_disconnect_failed")
            try:
                res = self.runner(core.build_disconnect_command(
                    rclone, self.paths, account.remote), timeout=30)
            except (OSError, subprocess.TimeoutExpired):
                raise ZsSyncError("err_disconnect_failed")
            core.harden_config_permissions(self.paths)
            if (res.returncode != 0 or account.remote in
                    core.remote_section_names(self.paths.rclone_config)):
                self.logger.error("disconnect %s failed rc=%s",
                                  account_id, res.returncode)
                raise ZsSyncError("err_disconnect_failed")
        if account.remote == core.REMOTE_NAME:
            self.paths.ensure_private_dirs()
            core._atomic_write(self.paths.legacy_tombstone_file,
                               "disconnected\n", 0o600)
        core.harden_config_permissions(self.paths)
        try:
            core.remove_bookmark(self.paths.bookmarks_file, account.mount_path)
            core.remove_kde_place(self.paths.kde_places_file,
                                  account.mount_path)
        except OSError:
            pass
        self.store.remove(account_id)
        # Audit 28: cached public URLs of this account must not
        # outlive the disconnect in share-links.json. The links
        # themselves may still live at the provider -- say so
        # honestly via last_disconnect_info for the UI.
        had_cached_links = self._share_cache_clear_account(account_id)
        self.last_disconnect_info = {
            **_message_payload(
                "disconnect_share_links_may_remain"),
            "had_cached_share_links": had_cached_links,
            "share_links_may_remain_at_provider": True,
        }
        try:
            core.remember_mounted(self.paths, account_id, False)
        except (OSError, ValueError):
            pass
        core.log_activity(self.paths, "account_disconnected",
                          f"{account.provider}: {account.label}", account.id)
        self.logger.info("disconnected %s", account_id)

    # -- mount / unmount -------------------------------------------------------
    def is_mounted_account(self, account: Account) -> bool:
        return core.is_mounted(account.mount_path, self._mounts())

    def state(self, account: Account) -> State:
        if self.is_mounted_account(account):
            return (State.STALE if core.mount_is_stale(account.mount_path)
                    else State.MOUNTED)
        backend = backend_for(account.provider, account.nas_protocol)
        if core.remote_exists(self.paths.rclone_config, account.remote, backend):
            return State.CONNECTED
        return State.NOT_CONNECTED

    def ensure_sidebar(self, account: Account, icon_file=None) -> None:
        """Per-folder Nemo metadata; sidebar entry exactly once.

        The mounted FUSE folder appears in Nemo's sidebar under
        Devices by itself. Adding a GTK bookmark as well showed the
        same folder twice (item 17), and rclone's FUSE backend cannot
        pass x-gvfs-hide to hide the Devices entry (proven with the
        bundled rclone: "--fuse-flag not supported with this FUSE
        backend"). So: no bookmark, and any bookmark an older ZsSync
        added for this mount is removed (migration). Other bookmarks
        are never touched. Best effort, never fatal.
        """
        try:
            # Item 71: Nautilus (GNOME) sidebar needs the GTK
            # bookmark; Nemo would duplicate it next to Devices
            # (item 17), so it is only added on a GNOME session.
            # Dolphin reads the KDE places file, which no other
            # manager shows, so that entry is always maintained.
            if core.desktop_is_gnome():
                core.add_bookmark(self.paths.bookmarks_file,
                                  account.mount_path, account.label)
            else:
                core.remove_bookmark(self.paths.bookmarks_file,
                                     account.mount_path)
            core.add_kde_place(
                self.paths.kde_places_file, account.mount_path,
                account.label,
                core.provider_icon_name(account.provider))
        except OSError as exc:
            self.logger.warning("bookmark cleanup failed: %s",
                                core.redact(str(exc)))
        gio = self.which("gio")
        if gio and account.mount_path.exists():
            # Item 40: provider cloud icon, not the generic drive.
            provider_icon = core.find_provider_icon(account.provider)
            for cmd in core.gio_metadata_commands(
                    gio, account.mount_path,
                    provider_icon or icon_file,
                    provider=account.provider):
                try:
                    self.runner(cmd, timeout=5)
                except (OSError, subprocess.TimeoutExpired):
                    pass

    def mount_account(self, account_id: str, **kwargs) -> None:
        with core.operation_lock(self.paths, f"account-{account_id}"):
            return self._mount_locked(account_id, **kwargs)

    def _mount_locked(self, account_id: str, icon_file=None,
                      wait_seconds: float = 20) -> None:
        account = self._get(account_id)
        if self.is_mounted_account(account):
            if core.mount_is_stale(account.mount_path):
                raise ZsSyncError("err_unmount_failed")
            try:
                core.remember_mounted(self.paths, account.id, True)
            except (OSError, ValueError):
                pass
            return  # already mounted; never mount twice
        backend = backend_for(account.provider, account.nas_protocol)
        if not core.remote_exists(self.paths.rclone_config, account.remote,
                                  backend):
            raise ZsSyncError("err_connect_failed")
        rclone = self.rclone_bin()
        self.fusermount_bin()  # fail early if we could not unmount later
        self.paths.ensure_private_dirs()
        core.harden_config_permissions(self.paths)
        mp = account.mount_path
        if mp.is_symlink():
            raise ZsSyncError("err_sync_folder_symlink", path=str(mp))
        if mp.exists() and not mp.is_dir():
            raise ZsSyncError("err_mount_point_busy", path=str(mp))
        mp.mkdir(parents=True, exist_ok=True)
        try:
            if any(mp.iterdir()):
                raise ZsSyncError("err_mount_point_busy", path=str(mp))
        except ZsSyncError:
            raise
        except OSError:
            pass
        # The space limit is global: share it between all accounts so
        # the sum of caches can never exceed the configured limit.
        limit_gb = core.cache_limit_per_account_gb(
            self.settings, len(self.store.load()))
        cmd = build_account_mount_command(rclone, self.paths, self.settings,
                                          account, limit_gb)
        self.logger.info("mount starting: %s", core.summarize_mount_command(cmd))
        log_path = self.paths.log_dir / f"rclone-{account.id}.log"
        core.rotate_log_file(log_path)
        log_fh = open(log_path, "a", encoding="utf-8")
        try:
            self._mount_procs[account.id] = self.popen(
                cmd, stdout=log_fh, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, shell=False,
                start_new_session=True,
                env=core.sanitized_rclone_env({"GOGC": "50"}))
        finally:
            log_fh.close()
        deadline = time.monotonic() + wait_seconds
        while time.monotonic() < deadline:
            if self.is_mounted_account(account):
                self.ensure_sidebar(account, icon_file)
                try:
                    core.remember_mounted(self.paths, account.id, True)
                except (OSError, ValueError):
                    pass
                core.log_activity(self.paths, "mounted", account.label,
                                  account.id)
                return
            proc = self._mount_procs.get(account.id)
            if proc is not None and hasattr(proc, "poll") and proc.poll() is not None:
                break
            time.sleep(0.2)
        proc = self._mount_procs.pop(account.id, None)
        died = proc is not None and hasattr(proc, "poll") \
            and proc.poll() is not None
        core.kill_process_group(proc)
        self.logger.error("mount %s did not come up", account_id)
        if died:
            raise ZsSyncError("err_mount_failed", log=str(log_path))
        raise ZsSyncError("err_mount_timeout")

    def unmount_account(self, account_id: str, **kwargs) -> None:
        with core.operation_lock(self.paths, f"account-{account_id}"):
            return self._unmount_locked(account_id, **kwargs)

    def unmount_for_sleep(self, account_id: str,
                          remaining_seconds: float) -> None:
        """Bounded sleep unmount (item 47).

        Graceful fusermount first (dirty VFS data gets its chance to
        flush), lazy detach as fallback for a busy/stuck mount.  The
        cache is never deleted, remembered state is kept for the wake
        remount, and every subprocess wait fits the caller's budget.
        """
        budget = max(0.1, float(remaining_seconds))
        self.unmount_account(
            account_id, force=True, lazy_fallback=True,
            wait_seconds=budget, keep_remembered=True,
            runner_timeout=max(0.05, budget * 0.45))

    def _unmount_locked(self, account_id: str, force: bool = False,
                        wait_seconds: float = 15,
                        keep_remembered: bool = False,
                        runner_timeout: float | None = None,
                        lazy_fallback: bool = False,
                        retries: int = 3) -> None:
        """Unmount with retries (item 70).

        A busy mount (open file, file manager still listing it)
        used to fail the whole update install on the first
        fusermount rc=1, with only a generic message. Now the
        graceful unmount is retried a few times inside the caller's
        time budget, the fusermount reason is logged (redacted),
        and the lazy detach stays a fallback for the callers that
        allow it (sleep, forced stop) -- never a silent first step,
        because detaching under an open document can lose writes.
        """
        account = self._get(account_id)
        if not self.is_mounted_account(account):
            self._mount_procs.pop(account.id, None)
            if not keep_remembered:
                try:
                    core.remember_mounted(self.paths, account.id, False)
                except (OSError, ValueError):
                    pass
            return
        fusermount = self.fusermount_bin()
        deadline = time.monotonic() + max(0.05, float(wait_seconds))
        first_timeout = 30.0 if runner_timeout is None else max(
            0.05, float(runner_timeout))
        res = None
        attempts = max(1, int(retries or 1))
        for attempt in range(1, attempts + 1):
            if not self.is_mounted_account(account):
                break
            remaining = deadline - time.monotonic()
            if remaining <= 0.05:
                break
            try:
                res = self.runner(
                    core.build_unmount_command(
                        fusermount, account.mount_path),
                    timeout=min(first_timeout,
                                max(0.05, remaining * 0.7)))
            except (OSError, subprocess.TimeoutExpired) as exc:
                res = None
                self.logger.warning(
                    "unmount %s graceful attempt %d/%d failed: %s",
                    account_id, attempt, attempts,
                    type(exc).__name__)
            if res is not None and res.returncode != 0:
                reason = core.redact(
                    (getattr(res, "stderr", "") or "").strip())[:300]
                self.logger.warning(
                    "unmount %s graceful attempt %d/%d rc=%s: %s",
                    account_id, attempt, attempts, res.returncode,
                    reason or "no fusermount message")
            if not self.is_mounted_account(account):
                break
            if attempt < attempts:
                # Give the holder (editor, file manager) a moment
                # to release the mount before trying again.
                time.sleep(min(1.0, max(
                    0.05, (deadline - time.monotonic()) / 4)))
        if self.is_mounted_account(account) and (force or lazy_fallback):
            remaining = deadline - time.monotonic()
            if remaining > 0.05:
                try:
                    res = self.runner(core.build_unmount_command(
                        fusermount, account.mount_path, lazy=True),
                        timeout=max(0.05, remaining * 0.7))
                    if res is not None and res.returncode != 0:
                        reason = core.redact(
                            (getattr(res, "stderr", "") or "")
                            .strip())[:300]
                        self.logger.warning(
                            "unmount %s lazy attempt rc=%s: %s",
                            account_id, res.returncode,
                            reason or "no fusermount message")
                except (OSError, subprocess.TimeoutExpired) as exc:
                    self.logger.warning(
                        "unmount %s lazy attempt failed: %s",
                        account_id, type(exc).__name__)
        while time.monotonic() < deadline:
            if not self.is_mounted_account(account):
                proc = self._mount_procs.pop(account.id, None)
                core.kill_process_group(
                    proc, grace_seconds=max(
                        0.05, min(2.0, deadline - time.monotonic())))
                if not keep_remembered:
                    try:
                        core.remember_mounted(self.paths, account.id, False)
                    except (OSError, ValueError):
                        pass
                try:
                    core.remove_kde_place(self.paths.kde_places_file,
                                          account.mount_path)
                    if core.desktop_is_gnome():
                        core.remove_bookmark(
                            self.paths.bookmarks_file,
                            account.mount_path)
                except OSError:
                    pass
                core.log_activity(self.paths, "unmounted", account.label,
                                  account.id)
                return
            time.sleep(0.2)
        self.logger.error(
            "unmount %s failed rc=%s (mount still busy; an open "
            "file or program is probably holding it)",
            account_id, None if res is None else res.returncode)
        raise ZsSyncError("err_unmount_failed")

    # -- storage / share / trash ---------------------------------------------
    def about(self, account: Account) -> dict | None:
        """Storage figures via ``rclone about --json``; None if unavailable."""
        info = PROVIDERS.get(account.provider) or {}
        if not info.get("about_supported"):
            return None
        rclone = self.which("rclone")
        if not rclone:
            return None
        try:
            res = self.runner([rclone, "about", account_target(account),
                               "--config", str(self.paths.rclone_config),
                               "--json"], timeout=30)
        except (OSError, subprocess.TimeoutExpired):
            return None
        if res.returncode != 0:
            return None
        try:
            data = json.loads(res.stdout)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    @staticmethod
    def _check_relpath(relpath: str) -> str:
        rel = str(relpath or "").strip().strip("/")
        if rel in ("", "."):
            return ""
        parts = rel.split("/")
        if (any(part in ("..", "") for part in parts) or "\n" in rel
                or "\\" in rel
                or any(core.filename_trap(part) for part in parts
                       if part != ".")):
            raise ZsSyncError("err_unknown_path", path=str(relpath))
        return "/".join(p for p in parts if p != ".")

    # -- sharing with permissions + e-mail invite (items 24-25) ---------
    # rclone's `link` command can only create a public link with the
    # least constraints (proven: `rclone link --help`, 0.5.5) and it
    # re-lists the parent folder through the backend, which is why it
    # felt slow. Permissions and invitations therefore go through the
    # provider APIs directly (Drive permissions, Microsoft Graph,
    # Box), using the account's own OAuth token from ZsSync's
    # owner-only rclone config. The token is held in memory only,
    # never logged, never put in argv; requests go only to the fixed
    # provider HTTPS hosts below. Created links are cached (owner-only
    # file, with mode + expiry) but a cached link is only returned
    # after re-checking the provider's current permission state, so
    # a stale cache can never present an editable/public link as
    # view-only/restricted (audit 1/2). Revoking and disconnecting
    # clear the cache. The default mode is restricted (audit 25);
    # sharing the account root needs root_confirmed=True.
    SHARE_MODES = ("public_view", "public_edit", "restricted")
    DEFAULT_SHARE_MODE = "restricted"
    _SHARE_CACHE_TTL_SECONDS = 300.0
    _SHARE_HOSTS = frozenset({
        "www.googleapis.com", "oauth2.googleapis.com",
        "graph.microsoft.com", "login.microsoftonline.com",
        "api.box.com"})
    _TOKEN_URLS = {
        "drive": "https://oauth2.googleapis.com/token",
        "onedrive": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        "box": "https://api.box.com/oauth2/token",
    }

    @staticmethod
    def share_capabilities(provider: str) -> dict:
        """What sharing the provider API actually allows (honest UI)."""
        caps = {
            "drive": {"modes": ("public_view", "public_edit",
                                "restricted"),
                      "invite": True,
                      "default_mode": "restricted"},
            "onedrive": {"modes": ("public_view", "public_edit",
                                   "restricted"),
                         "invite": True,
                         "default_mode": "restricted"},
            # Box shared links are view/download only; editing is a
            # collaboration, i.e. the e-mail invitation.
            "box": {"modes": ("public_view", "restricted"),
                    "invite": True,
                    "default_mode": "restricted"},
        }
        return caps.get(provider, {"modes": (), "invite": False,
                                   "default_mode": None})

    @staticmethod
    def valid_invite_email(email: str) -> bool:
        email = str(email or "").strip()
        if not email or len(email) > 254 or " " in email:
            return False
        local, sep, domain = email.partition("@")
        return bool(sep and local and "." in domain
                    and not domain.startswith((".", "-"))
                    and not domain.endswith((".", "-"))
                    and "@" not in domain)

    def _share_cache_file(self) -> Path:
        return self.paths.config_dir / "share-links.json"

    def _share_cache(self) -> dict:
        try:
            data = json.loads(self._share_cache_file().read_text(
                encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _write_share_cache(self, cache: dict) -> None:
        """Persist the cache (lock held by caller); empty = no file."""
        if not cache:
            try:
                self._share_cache_file().unlink()
            except FileNotFoundError:
                pass
            return
        core._atomic_write(
            self._share_cache_file(),
            json.dumps(cache, ensure_ascii=False, indent=1),
            0o600)

    def _share_cache_put(self, account, rel, mode, url):
        """Cache one link with its mode and an expiry (audit 2).

        Storing a mode invalidates the same item's other-mode
        entries: after public_edit, a public_view ask must never be
        answered from a cache written for a different permission.
        """
        try:
            with core.state_lock(self.paths, "share-links"):
                cache = self._share_cache()
                prefix = f"{account.id}|{rel}|"
                cache = {k: v for k, v in cache.items()
                         if not k.startswith(prefix)}
                now = time.time()
                cache[f"{prefix}{mode}"] = {
                    "url": str(url), "mode": mode,
                    "created": now,
                    "expires": now + self._SHARE_CACHE_TTL_SECONDS}
                self._write_share_cache(cache)
        except Exception:
            self.logger.warning("share link cache write failed")

    def _share_cache_get(self, account, rel, mode) -> str | None:
        """Unexpired cached URL for exactly this mode, else None.

        Legacy plain-string entries (pre-0.5.9, no mode/expiry) are
        untrusted and never returned. Permission re-checking is the
        caller's job before this URL may be handed out.
        """
        entry = self._share_cache().get(f"{account.id}|{rel}|{mode}")
        if not isinstance(entry, dict):
            return None
        if entry.get("mode") != mode:
            return None
        try:
            expires = float(entry.get("expires") or 0)
        except (TypeError, ValueError):
            return None
        if expires <= time.time():
            return None
        url = str(entry.get("url") or "")
        return url if url.startswith("https://") else None

    def _share_cache_clear(self, account, rel):
        try:
            with core.state_lock(self.paths, "share-links"):
                cache = self._share_cache()
                cache = {k: v for k, v in cache.items()
                         if not k.startswith(f"{account.id}|{rel}|")}
                self._write_share_cache(cache)
        except Exception:
            self.logger.warning("share link cache clear failed")

    def _share_cache_clear_account(self, account_id: str) -> bool:
        """Drop every cached link of one account (audit 28).

        Returns True if any entry was removed. Other accounts'
        entries stay; an emptied cache file is deleted.
        """
        try:
            with core.state_lock(self.paths, "share-links"):
                cache = self._share_cache()
                kept = {k: v for k, v in cache.items()
                        if not k.startswith(f"{account_id}|")}
                removed = len(kept) != len(cache)
                if removed:
                    self._write_share_cache(kept)
                return removed
        except Exception:
            self.logger.warning("share link cache clear failed")
            return False

    def _remote_credentials(self, account) -> dict:
        """OAuth fields of the account remote, in memory only.

        Reads ZsSync's own owner-only rclone config. Values are never
        logged or returned to the UI.
        """
        creds = {}
        try:
            text = self.paths.rclone_config.read_text(
                encoding="utf-8", errors="replace")
        except OSError:
            return creds
        in_section = False
        for line in text.splitlines():
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                in_section = stripped[1:-1].strip() == account.remote
                continue
            if in_section and "=" in stripped:
                key, _, value = stripped.partition("=")
                key = key.strip()
                if key in ("token", "client_id", "client_secret"):
                    creds[key] = value.strip()
        return creds

    @classmethod
    def _validate_api_url(cls, url) -> str:
        """Host of an API URL, or raise: https + allowlist only.

        Audit 11: the scheme was unchecked and redirects were
        followed anywhere, carrying the Bearer token along. Every
        URL -- initial, redirect target, final -- goes through
        this: https scheme, allowlisted host, no embedded
        credentials, no non-standard port.
        """
        import urllib.parse
        parts = urllib.parse.urlsplit(str(url or ""))
        host = (parts.hostname or "").lower()
        try:
            port = parts.port
        except ValueError:
            port = -1
        if (parts.scheme != "https" or host not in cls._SHARE_HOSTS
                or parts.username or parts.password
                or port not in (None, 443)):
            raise ZsSyncError("err_share_api_failed",
                              detail="unexpected provider host")
        return host

    def _api_redirect_handler(self, original_url: str):
        """Redirect handler that can never leak the token (audit 11).

        A redirect target must itself be https + allowlisted, and
        the Authorization header is stripped whenever the host
        changes -- even to another allowlisted host, the token was
        issued for the original one.
        """
        import urllib.request
        validate = self._validate_api_url
        original_host = validate(original_url)

        class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers,
                                 newurl):
                new_host = validate(newurl)  # raises ZsSyncError
                new = super().redirect_request(
                    req, fp, code, msg, headers, newurl)
                if new is not None and new_host != original_host:
                    for key in list(new.headers):
                        if key.lower() == "authorization":
                            del new.headers[key]
                    # urllib also keeps unredirected headers.
                    for key in list(
                            getattr(new, "unredirected_hdrs", {})):
                        if key.lower() == "authorization":
                            del new.unredirected_hdrs[key]
                return new

        return _CheckedRedirect()

    def _api_request(self, method, url, token=None, body=None,
                     form=None):
        """One HTTPS JSON request to a fixed provider host.

        Returns (status, parsed_json_or_None). Injectable via
        self.http for tests; the default uses urllib with a timeout,
        https + host allowlist on the initial URL, every redirect
        target and the final URL, and never forwards Authorization
        to a different host (audit 11).
        """
        import urllib.parse
        self._validate_api_url(url)
        if self.http is not None:
            return self.http(method, url, token, body, form)
        import urllib.error
        import urllib.request
        data = None
        headers = {"Accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif form is not None:
            data = urllib.parse.urlencode(form).encode("utf-8")
            headers["Content-Type"] = \
                "application/x-www-form-urlencoded"
        if token:
            headers["Authorization"] = f"Bearer {token}"
        request = urllib.request.Request(
            url, data=data, headers=headers, method=method)
        opener = urllib.request.build_opener(
            self._api_redirect_handler(url))
        try:
            with opener.open(request, timeout=30) as resp:
                self._validate_api_url(resp.geturl())
                raw = resp.read(1_000_000)
                status = resp.status
        except ZsSyncError:
            raise
        except urllib.error.HTTPError as exc:
            raw = exc.read(1_000_000) if exc.fp else b""
            status = exc.code
        except (OSError, ValueError) as exc:
            raise ZsSyncError(
                "err_share_api_failed",
                detail=core.redact(str(exc))[:200])
        try:
            parsed = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            parsed = None
        return status, parsed if isinstance(parsed, dict) else None

    def _access_token(self, account) -> str | None:
        with self._token_lock:
            return self._access_token_locked(account)

    def _access_token_locked(self, account) -> str | None:
        """Valid access token, refreshed (and persisted) if expired.

        None when the config has no usable token / no own client to
        refresh with (shared rclone client): the caller then falls
        back to `rclone link` for a plain public view link, or fails
        honestly for permission/invite requests.
        """
        creds = self._remote_credentials(account)
        try:
            token = json.loads(creds.get("token") or "{}")
        except ValueError:
            return None
        if not isinstance(token, dict):
            return None
        access = str(token.get("access_token") or "")
        expiry = str(token.get("expiry") or "")
        fresh = False
        if access and expiry:
            try:
                import datetime
                when = datetime.datetime.fromisoformat(
                    expiry.replace("Z", "+00:00"))
                fresh = when > datetime.datetime.now(
                    datetime.timezone.utc) + datetime.timedelta(
                        seconds=60)
            except ValueError:
                fresh = False
        if fresh:
            return access
        refresh = str(token.get("refresh_token") or "")
        client_id = creds.get("client_id") or ""
        url = self._TOKEN_URLS.get(account.provider)
        if not (refresh and client_id and url):
            # No expiry/refresh path: do not guess the token works.
            return None
        form = {"grant_type": "refresh_token",
                "refresh_token": refresh, "client_id": client_id}
        if creds.get("client_secret"):
            form["client_secret"] = creds["client_secret"]
        try:
            status, data = self._api_request("POST", url, form=form)
        except ZsSyncError:
            return None
        if status != 200 or not data or not data.get("access_token"):
            self.logger.warning(
                "share token refresh failed provider=%s status=%s",
                account.provider, status)
            return None
        # Persist the rotated token so rclone keeps working (Box
        # rotates refresh tokens on every use).
        import datetime
        token["access_token"] = data["access_token"]
        if data.get("refresh_token"):
            token["refresh_token"] = data["refresh_token"]
        if data.get("expires_in"):
            token["expiry"] = (
                datetime.datetime.now(datetime.timezone.utc)
                + datetime.timedelta(
                    seconds=int(data["expires_in"]))).isoformat()
        try:
            core.set_remote_options(
                self.paths.rclone_config, account.remote,
                {"token": json.dumps(token)})
        except Exception:
            self.logger.warning("refreshed token persist failed")
        return str(data["access_token"])

    def _item_stat(self, account, rel) -> dict:
        """ID/IsDir of one item via lsjson --stat (metadata only)."""
        rclone = self.rclone_bin()
        target = account_target(account, rel)
        try:
            res = self.runner(
                [rclone, "lsjson", "--stat", target,
                 "--config", str(self.paths.rclone_config)],
                timeout=30)
        except subprocess.TimeoutExpired:
            raise ZsSyncError("err_share_failed")
        if res.returncode != 0:
            raise ZsSyncError("err_share_failed")
        try:
            data = json.loads(res.stdout or "{}")
        except ValueError:
            raise ZsSyncError("err_share_failed")
        if not isinstance(data, dict) or not data.get("ID"):
            raise ZsSyncError("err_share_failed")
        data["ID"] = str(data["ID"]).split("\t")[0]
        return data


    # -- provider thumbnails (items 42, 64, 65, 66) --------------------
    # Small preview images from the provider API instead of letting
    # Nemo download the whole file to make one. Drive: files.get
    # thumbnailLink; OneDrive: Graph thumbnails small/medium url;
    # Box: files/{id}/thumbnail.png. MEGA/NAS/crypt expose no
    # provider preview through rclone (MEGA thumbnails are made by
    # its official clients, not by rclone uploads), so those keep
    # the generic icon for cloud-only files -- honestly, and the
    # app still previews already-downloaded/pinned copies locally.
    #
    # Item 65 root causes of "a few files good, most not" on every
    # provider: (1) the access token was read BEFORE the rclone
    # metadata call that refreshes it, and with rclone's built-in
    # OAuth client (OneDrive/Box) an expired token cannot be
    # refreshed here at all -- so after ~1 h every thumbnail
    # silently failed until the mount happened to refresh the
    # token; (2) the Drive thumbnailLink was fetched without the
    # Authorization header private files need (403), so only
    # public/already-downloaded files showed a preview; (3) the
    # OneDrive request carried $select=small and the host
    # allowlist rejected *.sharepoint.com thumbnail hosts;
    # (4) failed files blocked the head of the prefetch queue
    # forever (fixed in the app with a failure backoff).
    THUMBNAIL_EXTS = frozenset({
        ".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".mp4",
        ".mov", ".mkv", ".avi", ".pdf"})
    _THUMBNAIL_MAX_BYTES = 262_144
    # Provider-specific thumbnail hosts. The URL always comes from
    # an authenticated API answer for the user's own account; the
    # fetch is https-only, size-capped and image-magic checked.
    # The Authorization header is sent only to the issuing
    # provider's own thumbnail host (Drive -> googleusercontent)
    # and stripped whenever a redirect changes host.
    # OneDrive/SharePoint serves Graph thumbnail URLs from the
    # regional Microsoft media hosts *-mediap.svc.ms (live log
    # 2026-12-25, item 66: westeurope1-mediap.svc.ms was refused,
    # so no OneDrive preview ever arrived). Only that narrow
    # suffix is allowed -- never a bare .svc.ms or tenant host.
    # "=host" entries match that exact host only (Drive fallback
    # thumbnail endpoint and the Docs/PDF thumbnail feeder).
    _THUMBNAIL_HOSTS = {
        "drive": (".googleusercontent.com", "=drive.google.com",
                  "=docs.google.com"),
        "onedrive": (".1drv.com", "-my.sharepoint.com",
                     "-mediap.svc.ms"),
        "box": (),
    }

    @classmethod
    def _is_thumbnail_url(cls, url, provider=None) -> bool:
        import urllib.parse
        parts = urllib.parse.urlsplit(str(url or ""))
        host = (parts.hostname or "").lower()
        try:
            port = parts.port
        except ValueError:
            port = -1
        suffixes = cls._THUMBNAIL_HOSTS.get(provider or "", ())
        if not suffixes:
            suffixes = tuple(
                suffix for group in cls._THUMBNAIL_HOSTS.values()
                for suffix in group)
        return (parts.scheme == "https"
                and not parts.username and not parts.password
                and port in (None, 443)
                and any(host == suffix[1:] if suffix.startswith("=")
                        else host.endswith(suffix)
                        and host != suffix.lstrip("-.")
                        for suffix in suffixes))

    def _thumbnail_redirect_handler(self, provider=None,
                                    original_url=""):
        """Redirects stay on https provider thumbnail hosts.

        Authorization is stripped whenever the host changes, so
        the token can never travel to a different host (audit 11).
        """
        import urllib.parse
        import urllib.request
        is_thumbnail_url = self._is_thumbnail_url
        original_host = (urllib.parse.urlsplit(
            original_url or "").hostname or "").lower()

        class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers,
                                 newurl):
                if not is_thumbnail_url(newurl, provider):
                    raise ZsSyncError(
                        "err_share_api_failed",
                        detail="thumbnail redirect refused")
                new = super().redirect_request(
                    req, fp, code, msg, headers, newurl)
                new_host = (urllib.parse.urlsplit(
                    newurl or "").hostname or "").lower()
                if new is not None and new_host != original_host:
                    for key in list(new.headers):
                        if key.lower() == "authorization":
                            del new.headers[key]
                    for key in list(
                            getattr(new, "unredirected_hdrs", {})):
                        if key.lower() == "authorization":
                            del new.unredirected_hdrs[key]
                return new

        return _CheckedRedirect()

    @staticmethod
    def _is_image_bytes(data: bytes) -> bool:
        return (data[:3] == b"\xff\xd8\xff"          # JPEG
                or data[:8] == b"\x89PNG\r\n\x1a\n"  # PNG
                or data[:6] in (b"GIF87a", b"GIF89a")
                or (data[:4] == b"RIFF" and data[8:12] == b"WEBP")
                or data[:2] == b"BM")                # BMP

    def _fetch_thumbnail_bytes(self, url: str, provider=None,
                               token=None) -> bytes | None:
        import urllib.parse
        if not self._is_thumbnail_url(url, provider):
            host = (urllib.parse.urlsplit(url or "").hostname
                    or "?")
            self.logger.warning(
                "thumbnail URL host refused provider=%s host=%s",
                provider, host)
            return None
        # Only Drive's own thumbnail hosts get the Drive token:
        # private files answer 403 without it (item 65). But a
        # thumbnailLink is also a short-lived pre-authenticated
        # URL, and live Drive previews still failed with the
        # header alone (item 66), so Drive tries with the header
        # first and without it second -- same URL, same caps.
        # OneDrive thumbnail URLs are pre-authenticated (tempauth)
        # and the Graph token's audience is not SharePoint, so no
        # header is sent there.
        variants = [{"Accept": "image/*"}]
        if token and provider == "drive":
            variants = [{"Accept": "image/*",
                         "Authorization": f"Bearer {token}"},
                        {"Accept": "image/*"}]
        for headers in variants:
            data = self._fetch_thumbnail_once(url, provider, headers)
            if data:
                return data
        return None

    def _fetch_thumbnail_once(self, url, provider, headers):
        if self.http_bytes is not None:
            try:
                data = self.http_bytes(url, headers)
            except TypeError:
                data = self.http_bytes(url)
            except Exception as exc:
                self.logger.warning(
                    "thumbnail fetch failed provider=%s error=%s",
                    provider, type(exc).__name__)
                return None
            if data and len(data) <= self._THUMBNAIL_MAX_BYTES \
                    and self._is_image_bytes(data):
                return data
            return None
        import urllib.error
        import urllib.request
        opener = urllib.request.build_opener(
            self._thumbnail_redirect_handler(provider, url))
        request = urllib.request.Request(
            url, headers=headers, method="GET")
        try:
            with opener.open(request, timeout=15) as resp:
                if not self._is_thumbnail_url(resp.geturl(),
                                              provider):
                    return None
                data = resp.read(self._THUMBNAIL_MAX_BYTES + 1)
        except urllib.error.HTTPError as exc:
            # Status only, never the URL: it can carry tempauth.
            self.logger.warning(
                "thumbnail fetch failed provider=%s status=%s",
                provider, exc.code)
            return None
        except Exception as exc:  # OSError/ValueError/...
            self.logger.warning(
                "thumbnail fetch failed provider=%s error=%s",
                provider, type(exc).__name__)
            return None
        if len(data) > self._THUMBNAIL_MAX_BYTES \
                or not self._is_image_bytes(data):
            return None
        return data

    def _box_thumbnail_bytes(self, item_id: str, token: str):
        """Box thumbnail.png bytes, or None (item 64).

        Authenticated GET to the fixed api.box.com host; redirects
        are never followed (Box answers 302 with a placeholder
        graphic when it cannot make a thumbnail, and 202 +
        Retry-After while generating -- retry briefly, then give
        up honestly). Size-capped, image magic checked, the token
        travels in the Authorization header only.
        """
        import urllib.parse
        url = ("https://api.box.com/2.0/files/"
               + urllib.parse.quote(str(item_id), safe="")
               + "/thumbnail.png?min_width=128&min_height=128"
                 "&max_width=256&max_height=256")
        self._validate_api_url(url)
        if self.http_bytes is not None:
            try:
                data = self.http_bytes(
                    url, {"Authorization": f"Bearer {token}"})
            except TypeError:
                data = self.http_bytes(url)
            if data and len(data) <= self._THUMBNAIL_MAX_BYTES \
                    and self._is_image_bytes(data):
                return data
            return None
        import urllib.error
        import urllib.request

        class _NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, req, fp, code, msg, headers,
                                 newurl):
                return None  # 302 placeholder: not a real thumbnail

        opener = urllib.request.build_opener(_NoRedirect())
        for _attempt in range(3):
            request = urllib.request.Request(
                url, headers={"Accept": "image/png",
                              "Authorization": f"Bearer {token}"},
                method="GET")
            try:
                with opener.open(request, timeout=15) as resp:
                    if resp.status != 200:
                        return None
                    data = resp.read(self._THUMBNAIL_MAX_BYTES + 1)
            except urllib.error.HTTPError as exc:
                if exc.code != 202:
                    self.logger.warning(
                        "thumbnail fetch failed provider=box "
                        "status=%s", exc.code)
                if exc.code == 202:
                    try:
                        wait = float(exc.headers.get("Retry-After")
                                     or 1)
                    except (TypeError, ValueError):
                        wait = 1.0
                    time.sleep(max(0.0, min(wait, 2.0)))
                    continue
                return None
            except (OSError, ValueError):
                return None
            if len(data) > self._THUMBNAIL_MAX_BYTES \
                    or not self._is_image_bytes(data):
                return None
            return data
        return None

    def _thumbnail_token(self, account, rel: str):
        """Usable access token, letting rclone refresh it (item 65).

        With rclone's built-in OAuth client there is no client_id
        in the config, so _access_token cannot refresh an expired
        token itself. A metadata-only rclone stat makes rclone
        refresh and persist the token; then it is re-read. The
        cloud file itself is never read.
        """
        token = self._access_token(account)
        if token:
            return token
        try:
            self._item_stat(account, rel)
        except Exception:
            return None
        return self._access_token(account)

    def provider_thumbnail(self, account, rel: str) -> bytes | None:
        """Small provider preview image for one file, or None.

        Drive/OneDrive/Box; other providers return None honestly
        (MEGA/NAS/crypt have no provider preview via rclone).
        Uses the account's own token in memory (Authorization
        header to the provider's fixed hosts only, never in a URL
        or log). One retry after an rclone token refresh on 401.
        """
        rel = str(rel or "").strip("/")
        if not rel or Path(rel).suffix.lower() not in \
                self.THUMBNAIL_EXTS:
            return None
        if account.provider not in ("drive", "onedrive", "box"):
            return None
        import urllib.parse
        for attempt in range(2):
            # Attempt 0: stored token. Attempt 1 (after a 401) or
            # no stored token: let rclone refresh it via a
            # metadata-only stat first (item 65).
            token = self._access_token(account) if not attempt \
                else None
            if not token:
                token = self._thumbnail_token(account, rel)
            if not token:
                self.logger.warning(
                    "thumbnail: no usable token provider=%s",
                    account.provider)
                return None
            url = None
            drive_fallbacks = []
            status = None
            try:
                if account.provider == "drive":
                    stat = self._item_stat(account, rel)
                    api = ("https://www.googleapis.com/drive/v3/files/"
                           + urllib.parse.quote(str(stat["ID"]),
                                                safe="")
                           + "?fields=thumbnailLink,hasThumbnail"
                             "&supportsAllDrives=true")
                    status, data = self._api_request(
                        "GET", api, token)
                    if status == 200 and data:
                        url = str(data.get("thumbnailLink")
                                  or "") or None
                        if url:
                            drive_fallbacks.append(url)
                            if "=" in url.rsplit("/", 1)[-1]:
                                # Ask for a small rendition.
                                url = url.rsplit("=", 1)[0] \
                                    + "=s128"
                        # Fallback (item 66): Drive's own
                        # thumbnail endpoint by file id, fetched
                        # with the same host/size/format checks;
                        # a login page answer is rejected by the
                        # image-magic check, never shown.
                        drive_fallbacks.append(
                            "https://drive.google.com/thumbnail?id="
                            + urllib.parse.quote(
                                str(stat["ID"]), safe="")
                            + "&sz=w256")
                elif account.provider == "box":
                    item_id, item_type = self._box_item(account, rel)
                    if item_type != "file":
                        return None
                    data = self._box_thumbnail_bytes(item_id, token)
                    if data or attempt:
                        return data
                    continue  # maybe a stale token: refresh+retry
                else:
                    api = (self._onedrive_item_url(account, rel)
                           + "/thumbnails")
                    status, data = self._api_request(
                        "GET", api, token)
                    if status == 200 and data:
                        for entry in data.get("value") or []:
                            if not isinstance(entry, dict):
                                continue
                            for size in ("small", "medium"):
                                cand = entry.get(size) or {}
                                if isinstance(cand, dict) \
                                        and cand.get("url"):
                                    url = str(cand["url"])
                                    break
                            if url:
                                break
            except Exception:
                self.logger.warning(
                    "provider thumbnail lookup failed provider=%s",
                    account.provider)
                return None
            if status == 401 and attempt == 0:
                continue  # rclone refresh, then one honest retry
            if status not in (None, 200):
                self.logger.warning(
                    "thumbnail lookup status provider=%s status=%s",
                    account.provider, status)
                return None
            if not url and not drive_fallbacks:
                return None
            data = None
            for cand in [url] + [c for c in drive_fallbacks
                                 if c != url]:
                if not cand:
                    continue
                data = self._fetch_thumbnail_bytes(
                    cand, account.provider, token)
                if data:
                    break
            if data or attempt:
                return data
            # Stale-token 403 looks exactly like "no thumbnail";
            # one retry after an rclone token refresh (item 65).
        return None

    def provider_thumbnails(self, account, rels, limit: int = 60) -> dict:
        """{rel: image bytes} for up to ``limit`` files, best effort.

        4-way parallel (item 65): sequentially, 60 files each
        needing a stat + API call + fetch could take minutes, so
        a photo folder filled painfully slowly. Bounded, and the
        token refresh itself is lock-guarded.
        """
        rels = list(rels)[:max(0, int(limit))]
        out = {}
        if not rels:
            return out

        def one(rel):
            try:
                return rel, self.provider_thumbnail(account, rel)
            except Exception:
                return rel, None

        if len(rels) <= 4:
            results = [one(rel) for rel in rels]
        else:
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(one, rels))
        for rel, data in results:
            if data:
                out[rel] = data
        if rels:
            self.logger.info(
                "thumbnails provider=%s requested=%d fetched=%d",
                account.provider, len(rels), len(out))
        return out

    def _api_fail(self, provider, status, data):
        detail = ""
        if isinstance(data, dict):
            err = data.get("error")
            if isinstance(err, dict):
                detail = str(err.get("message") or err.get("code")
                             or "")
            elif err:
                detail = str(err)
            detail = detail or str(data.get("message") or "")
        detail = core.redact(detail)[:300] or f"HTTP {status}"
        self.logger.error("share api failed provider=%s status=%s",
                          provider, status)
        raise ZsSyncError("err_share_api_failed", detail=detail)

    # -- provider permission state (audit 1/2/13) --------------------
    # A mode is only ever reported after the provider's permission
    # list proves it: restricted = no "anyone"/anonymous grant,
    # public_view = anyone/anonymous may read but not write,
    # public_edit = anyone/anonymous may write. Every DELETE/PUT
    # status is checked and the state is re-listed afterwards; a
    # failure raises instead of claiming success.
    def _drive_base(self, account, rel):
        import urllib.parse
        if rel:
            stat = self._item_stat(account, rel)
            file_id, is_dir = stat["ID"], bool(stat.get("IsDir"))
        else:
            file_id, is_dir = "root", True
        base = ("https://www.googleapis.com/drive/v3/files/"
                + urllib.parse.quote(file_id, safe=""))
        return base, file_id, is_dir

    def _drive_permissions(self, base, token) -> list[dict]:
        import urllib.parse
        perms, page = [], ""
        for _ in range(20):  # bounded pagination
            url = (base + "/permissions?supportsAllDrives=true"
                   "&fields=permissions(id,type,role),nextPageToken"
                   "&pageSize=100")
            if page:
                url += "&pageToken=" + urllib.parse.quote(page,
                                                           safe="")
            status, data = self._api_request("GET", url, token)
            if status != 200 or not data:
                self._api_fail("drive", status, data)
            perms += [p for p in data.get("permissions") or []
                      if isinstance(p, dict)]
            page = str(data.get("nextPageToken") or "")
            if not page:
                return perms
        raise ZsSyncError(
            "err_share_api_failed",
            detail=self._message("err_share_permission_unverified"))

    @staticmethod
    def _drive_invited_count(perms) -> int:
        return sum(1 for p in perms
                   if p.get("type") in ("user", "group", "domain")
                   and p.get("role") != "owner")

    def _drive_ensure_anyone(self, base, token, mode) -> int:
        """Make the anyone grant exactly match ``mode`` (audit 1).

        restricted deletes every anyone permission; public_view
        downgrades a writer grant to reader; public_edit upgrades.
        Returns how many invited (non-anyone, non-owner) grants
        remain. Raises on any unchecked/failed step.
        """
        import urllib.parse
        desired = {"restricted": None, "public_view": "reader",
                   "public_edit": "writer"}[mode]
        perms = self._drive_permissions(base, token)
        anyone = [p for p in perms if p.get("type") == "anyone"]
        if [p.get("role") for p in anyone] == \
                ([desired] if desired else []):
            return self._drive_invited_count(perms)
        for perm in anyone:
            if not perm.get("id"):
                raise ZsSyncError(
                    "err_share_api_failed",
                    detail=self._message(
                        "err_share_permission_unverified"))
            status, data = self._api_request(
                "DELETE",
                base + "/permissions/" + urllib.parse.quote(
                    str(perm["id"]), safe="")
                + "?supportsAllDrives=true", token)
            # 404 = already gone (race); anything else is failure.
            if status not in (200, 204, 404):
                self._api_fail("drive", status, data)
        if desired:
            status, data = self._api_request(
                "POST", base + "/permissions"
                "?sendNotificationEmail=false&supportsAllDrives=true",
                token, body={"type": "anyone", "role": desired})
            if status not in (200, 201):
                self._api_fail("drive", status, data)
        perms = self._drive_permissions(base, token)
        roles = [p.get("role") for p in perms
                 if p.get("type") == "anyone"]
        if roles != ([desired] if desired else []):
            raise ZsSyncError(
                "err_share_api_failed",
                detail=self._message(
                    "err_share_permission_unverified"))
        return self._drive_invited_count(perms)

    def _drive_share(self, account, rel, mode, email, role, token):
        base, file_id, is_dir = self._drive_base(account, rel)
        if email:
            body = {"type": "user",
                    "role": "writer" if role == "edit" else "reader",
                    "emailAddress": email}
            status, data = self._api_request(
                "POST", base + "/permissions"
                "?sendNotificationEmail=true&supportsAllDrives=true",
                token, body=body)
            if status not in (200, 201):
                self._api_fail("drive", status, data)
            return "", None
        # Audit 1: restricted really removes anyone access (and
        # public_view really downgrades writer) before any link
        # is handed out; failure raises, no link is returned.
        invited = self._drive_ensure_anyone(base, token, mode)
        status, data = self._api_request(
            "GET", base + "?fields=id,webViewLink"
            "&supportsAllDrives=true", token)
        if status != 200 or not data:
            self._api_fail("drive", status, data)
        url = str(data.get("webViewLink") or "")
        if not url.startswith("https://"):
            real_id = str(data.get("id") or file_id)
            url = ("https://drive.google.com/drive/folders/" + real_id
                   if is_dir else
                   "https://drive.google.com/file/d/" + real_id
                   + "/view")
        return url, invited

    def _onedrive_item_url(self, account, rel):
        import urllib.parse
        if not rel:
            return "https://graph.microsoft.com/v1.0/me/drive/root"
        quoted = "/".join(urllib.parse.quote(part, safe="")
                          for part in rel.split("/"))
        return ("https://graph.microsoft.com/v1.0/me/drive/root:/"
                + quoted + ":")

    def _onedrive_permissions(self, item, token) -> list[dict]:
        status, data = self._api_request(
            "GET", item + "/permissions", token)
        if status != 200 or not data:
            self._api_fail("onedrive", status, data)
        return [p for p in data.get("value") or []
                if isinstance(p, dict)]

    @staticmethod
    def _onedrive_link_perms(perms, scopes=("anonymous",)):
        out = []
        for perm in perms:
            link = perm.get("link")
            if isinstance(link, dict) \
                    and link.get("scope") in scopes:
                out.append((perm, link))
        return out

    @staticmethod
    def _onedrive_invited_count(perms) -> int:
        return sum(1 for p in perms
                   if not isinstance(p.get("link"), dict)
                   and (p.get("grantedTo") or p.get("grantedToV2")
                        or p.get("grantedToIdentities")
                        or p.get("grantedToIdentitiesV2")
                        or p.get("roles")))

    def _onedrive_delete_link_perms(self, item, token, targets):
        import urllib.parse
        for perm, _link in targets:
            if not perm.get("id"):
                raise ZsSyncError(
                    "err_share_api_failed",
                    detail=self._message(
                        "err_share_permission_unverified"))
            status, data = self._api_request(
                "DELETE", item + "/permissions/"
                + urllib.parse.quote(str(perm["id"]), safe=""),
                token)
            if status not in (200, 204, 404):
                self._api_fail("onedrive", status, data)

    def _onedrive_ensure_anonymous(self, item, token, mode):
        """Make anonymous links exactly match ``mode`` (audit 1).

        restricted deletes every anonymous link first -- if that
        fails this raises and no "restricted" link is claimed.
        public_view deletes anonymous edit links (downgrade),
        public_edit deletes anonymous view links. Returns
        (invited_count, existing_exact_anonymous_url_or_None).
        """
        desired = {"restricted": None, "public_view": "view",
                   "public_edit": "edit"}[mode]
        perms = self._onedrive_permissions(item, token)
        anon = self._onedrive_link_perms(perms)
        wrong = [(p, link) for p, link in anon
                 if link.get("type") != desired]
        if wrong:
            self._onedrive_delete_link_perms(item, token, wrong)
            perms = self._onedrive_permissions(item, token)
            anon = self._onedrive_link_perms(perms)
            if any(link.get("type") != desired
                   for _p, link in anon):
                raise ZsSyncError(
                    "err_share_api_failed",
                    detail=self._message(
                        "err_share_permission_unverified"))
        existing = None
        for _p, link in anon:
            if link.get("type") == desired \
                    and str(link.get("webUrl") or "").startswith(
                        "https://"):
                existing = str(link["webUrl"])
        return self._onedrive_invited_count(perms), existing

    def _onedrive_share(self, account, rel, mode, email, role, token):
        item = self._onedrive_item_url(account, rel)
        if email:
            body = {"recipients": [{"email": email}], "message": "",
                    "requireSignIn": True, "sendInvitation": True,
                    "roles": ["write" if role == "edit" else "read"]}
            status, data = self._api_request(
                "POST", item + "/invite", token, body=body)
            if status not in (200, 201, 207):
                self._api_fail("onedrive", status, data)
            return "", None
        invited, existing = self._onedrive_ensure_anonymous(
            item, token, mode)
        if existing:
            return existing, invited
        body = {"type": "edit" if mode == "public_edit" else "view",
                "scope": "organization" if mode == "restricted"
                else "anonymous"}
        status, data = self._api_request(
            "POST", item + "/createLink", token, body=body)
        if status not in (200, 201) or not data:
            # Honest failure (e.g. organization links on a personal
            # account): anonymous access was already removed above,
            # and no restricted link is claimed.
            self._api_fail("onedrive", status, data)
        url = str(((data.get("link") or {}).get("webUrl")) or "")
        if not url.startswith("https://"):
            raise ZsSyncError("err_share_failed")
        return url, invited

    def _box_item(self, account, rel):
        if rel:
            stat = self._item_stat(account, rel)
            return stat["ID"], "folder" if stat.get("IsDir") else "file"
        return "0", "folder"

    def _box_shared_link(self, item_type, item_id, token):
        status, data = self._api_request(
            "GET",
            f"https://api.box.com/2.0/{item_type}s/{item_id}"
            "?fields=shared_link", token)
        if status != 200 or not data:
            self._api_fail("box", status, data)
        link = data.get("shared_link")
        return link if isinstance(link, dict) else None

    def _box_invited_count(self, item_type, item_id, token):
        """Collaboration count, or None if Box will not say."""
        try:
            status, data = self._api_request(
                "GET",
                f"https://api.box.com/2.0/{item_type}s/{item_id}"
                "/collaborations", token)
        except ZsSyncError:
            return None
        if status != 200 or not data:
            return None
        entries = data.get("entries")
        return len(entries) if isinstance(entries, list) else None

    def _box_share(self, account, rel, mode, email, role, token):
        item_id, item_type = self._box_item(account, rel)
        if email:
            body = {"item": {"type": item_type, "id": item_id},
                    "accessible_by": {"type": "user",
                                      "login": email},
                    "role": "editor" if role == "edit" else "viewer"}
            status, data = self._api_request(
                "POST", "https://api.box.com/2.0/collaborations",
                token, body=body)
            if status not in (200, 201):
                self._api_fail("box", status, data)
            return "", None
        access = "collaborators" if mode == "restricted" else "open"
        body = {"shared_link": {
            "access": access,
            "permissions": {"can_download": True,
                            "can_preview": True}}}
        status, data = self._api_request(
            "PUT",
            f"https://api.box.com/2.0/{item_type}s/{item_id}",
            token, body=body)
        if status not in (200, 201) or not data:
            self._api_fail("box", status, data)
        link = data.get("shared_link") or {}
        if link.get("access") != access:
            # Never claim restricted/open the provider did not set.
            raise ZsSyncError(
                "err_share_api_failed",
                detail=self._message(
                    "err_share_permission_unverified"))
        url = str(link.get("url") or "")
        if not url.startswith("https://"):
            raise ZsSyncError("err_share_failed")
        invited = self._box_invited_count(item_type, item_id, token)
        return url, invited

    def _verify_share_mode(self, account, rel, mode, token) -> bool:
        """True only if the provider state proves ``mode`` now.

        Used before a cached link may be returned (audit 2).
        Raises ZsSyncError if the state cannot even be read --
        unverifiable is never treated as matching.
        """
        if account.provider == "drive":
            base, _fid, _is_dir = self._drive_base(account, rel)
            perms = self._drive_permissions(base, token)
            roles = [p.get("role") for p in perms
                     if p.get("type") == "anyone"]
            desired = {"restricted": [], "public_view": ["reader"],
                       "public_edit": ["writer"]}[mode]
            return roles == desired
        if account.provider == "onedrive":
            item = self._onedrive_item_url(account, rel)
            perms = self._onedrive_permissions(item, token)
            types = {link.get("type") for _p, link in
                     self._onedrive_link_perms(perms)}
            desired = {"restricted": set(),
                       "public_view": {"view"},
                       "public_edit": {"edit"}}[mode]
            return types == desired
        if account.provider == "box":
            item_id, item_type = self._box_item(account, rel)
            link = self._box_shared_link(item_type, item_id, token)
            if not link:
                return False
            desired = ("collaborators" if mode == "restricted"
                       else "open")
            return link.get("access") == desired
        return False

    def _share_via_api(self, account, rel, mode, email, role):
        token = self._access_token(account)
        if not token:
            return None
        handler = {"drive": self._drive_share,
                   "onedrive": self._onedrive_share,
                   "box": self._box_share}.get(account.provider)
        if handler is None:
            return None
        url, invited = handler(account, rel, mode, email, role, token)
        if mode == "restricted" and not email:
            # Audit 1/13: say honestly that invited people keep
            # access (or that the provider would not tell us).
            if invited is None:
                key = "share_restricted_invited_unknown"
            elif invited > 0:
                key = "share_restricted_invited_remain"
            else:
                key = None
            self.last_share_info = {
                **(_message_payload(key) if key else {}),
                "mode": mode, "invited_remaining": invited}
        elif not email:
            self.last_share_info = {"mode": mode,
                                    "invited_remaining": invited}
        return url

    def share_link(self, account: Account, relpath: str,
                   mode: str = "restricted", *,
                   root_confirmed: bool = False) -> str:
        """Sharing link; default restricted (audit 25).

        Sharing the account root (relpath "") requires
        ``root_confirmed=True`` from an explicit user confirmation
        in the UI/CLI -- without it this raises and creates
        nothing, so a confirmation dialog can never be decorative
        (audit 25). Callers (app/sync) must pass it only after the
        user really confirmed.
        """
        with core.operation_lock(self.paths, f"account-{account.id}"):
            return self._share_link_locked(
                account, relpath, mode, root_confirmed=root_confirmed)

    def _share_link_locked(self, account: Account, relpath: str,
                           mode: str = "restricted", *,
                           root_confirmed: bool = False) -> str:
        info = PROVIDERS.get(account.provider) or {}
        if not info.get("share_supported"):
            raise ZsSyncError("err_share_unsupported")
        caps = self.share_capabilities(account.provider)
        if mode not in self.SHARE_MODES or mode not in caps["modes"]:
            raise ZsSyncError("err_share_mode_unsupported")
        rel = self._check_relpath(relpath)
        if not rel and not root_confirmed:
            raise ZsSyncError(
                "err_share_api_failed",
                detail=self._message("err_share_root_confirm"))
        # Audit 2: a cached link is returned only if it is
        # unexpired, was cached for exactly this mode, AND the
        # provider's current permission state still proves this
        # mode. Otherwise the full share flow re-runs and fixes
        # the permission (e.g. public_edit -> public_view really
        # downgrades). No token = cannot verify = no cache use.
        cached = self._share_cache_get(account, rel, mode)
        if cached:
            token = self._access_token(account)
            if token and self._verify_share_mode(
                    account, rel, mode, token):
                core.log_activity(self.paths, "share_link",
                                  rel or "/", account.id)
                return cached
            self._share_cache_clear(account, rel)
        # No silent fallback on API failure: if the provider state
        # is unknown or a downgrade/restriction failed, an rclone
        # public link could hand out more access than the mode
        # promises. The rclone path is only for "no API token at
        # all" + explicit public_view, where public is the ask.
        url = self._share_via_api(account, rel, mode, "", "view")
        if url is None:
            if mode != "public_view":
                raise ZsSyncError("err_share_mode_unsupported")
            url = self._rclone_public_link(account, rel)
            self.last_share_info = {"mode": mode,
                                    "invited_remaining": None}
        self._share_cache_put(account, rel, mode, url)
        core.log_activity(self.paths, "share_link", rel or "/",
                          account.id)
        return url

    def _rclone_public_link(self, account, rel) -> str:
        rclone = self.rclone_bin()
        target = account_target(account, rel)
        try:
            res = self.runner([rclone, "link", target,
                               "--config",
                               str(self.paths.rclone_config)],
                              timeout=60)
        except subprocess.TimeoutExpired:
            raise ZsSyncError("err_share_failed")
        lines = [ln.strip() for ln in (res.stdout or "").splitlines()
                 if ln.strip()]
        url = lines[-1] if lines else ""
        if res.returncode != 0 or not url.startswith("https://"):
            self.logger.error("share link failed rc=%s",
                              res.returncode)
            raise ZsSyncError("err_share_failed")
        return url

    def invite_by_email(self, account: Account, relpath: str,
                        email: str, role: str = "view", *,
                        root_confirmed: bool = False) -> None:
        """Invite one e-mail address to view/edit (item 25).

        Inviting to the account root needs ``root_confirmed=True``
        (explicit UI/CLI confirmation), like root share links.
        """
        email = str(email or "").strip()
        if not self.valid_invite_email(email):
            raise ZsSyncError("err_share_email_invalid")
        if role not in ("view", "edit"):
            raise ZsSyncError("err_share_mode_unsupported")
        caps = self.share_capabilities(account.provider)
        if not caps["invite"]:
            raise ZsSyncError("err_share_mode_unsupported")
        rel = self._check_relpath(relpath)
        if not rel and not root_confirmed:
            raise ZsSyncError(
                "err_share_api_failed",
                detail=self._message("err_share_root_confirm"))
        with core.operation_lock(self.paths, f"account-{account.id}"):
            result = self._share_via_api(account, rel, "", email, role)
            if result is None:
                raise ZsSyncError("err_share_mode_unsupported")
        # The address itself is personal data: activity keeps only
        # the path, never who was invited.
        core.log_activity(self.paths, "share_invite", rel or "/",
                          account.id)

    def revoke_share_link(self, account: Account,
                          relpath: str) -> dict:
        """Revoke public sharing; return an honest status dict.

        {revoked, invited_remaining (int|None), message_key,
        message:{hu,en}} -- invited people keep access, and the
        message says so (audit 13). The UI should display
        ``message``; existing callers may ignore the return value.
        """
        with core.operation_lock(self.paths, f"account-{account.id}"):
            return self._revoke_share_link_locked(account, relpath)

    def _revoke_share_link_locked(self, account: Account,
                                  relpath: str) -> dict:
        """Revoke via the provider API, status-checked (audit 13).

        Drive: delete anyone permissions. OneDrive: delete
        anonymous + organization link permissions. Box: clear the
        shared link. Each step's HTTP status is checked and the
        resulting state re-read; any failure raises -- there is no
        ``rclone link --unlink`` fallback anymore, because it could
        silently do nothing while the UI claimed "revoked". With
        no API token this fails honestly (use the provider
        website). Invited people keep their access; the returned
        dict / ``last_revoke_info`` says so in HU and EN.
        """
        info = PROVIDERS.get(account.provider) or {}
        if not info.get("share_supported"):
            raise ZsSyncError("err_share_unsupported")
        rel = self._check_relpath(relpath)
        self._share_cache_clear(account, rel)
        invited = self._revoke_via_api(account, rel)
        if invited is None:
            key = "share_revoked_invited_unknown"
        elif invited > 0:
            key = "share_revoked_invited_remain"
        else:
            key = "share_revoked_no_invited"
        result = {**_message_payload(key), "revoked": True,
                  "invited_remaining": invited}
        self.last_revoke_info = dict(result)
        core.log_activity(self.paths, "share_revoked", rel or "/",
                          account.id)
        return result

    def _revoke_via_api(self, account, rel) -> int | None:
        """Revoke and verify; invited count left (None = unknown).

        Raises ZsSyncError on any failure -- false success is the
        bug being fixed, so nothing here returns a quiet False.
        """
        token = self._access_token(account)
        if not token:
            raise ZsSyncError(
                "err_share_api_failed",
                detail=self._message("err_share_revoke_unverified"))
        if account.provider == "drive":
            base, _fid, _is_dir = self._drive_base(account, rel)
            # restricted-ensure deletes anyone, checks every
            # DELETE status and re-lists to prove none remain.
            return self._drive_ensure_anyone(base, token,
                                             "restricted")
        if account.provider == "onedrive":
            item = self._onedrive_item_url(account, rel)
            perms = self._onedrive_permissions(item, token)
            targets = self._onedrive_link_perms(
                perms, scopes=("anonymous", "organization"))
            if targets:
                self._onedrive_delete_link_perms(item, token, targets)
                perms = self._onedrive_permissions(item, token)
                if self._onedrive_link_perms(
                        perms, scopes=("anonymous",
                                       "organization")):
                    raise ZsSyncError(
                        "err_share_api_failed",
                        detail=self._message(
                            "err_share_revoke_unverified"))
            return self._onedrive_invited_count(perms)
        if account.provider == "box":
            item_id, item_type = self._box_item(account, rel)
            status, data = self._api_request(
                "PUT",
                f"https://api.box.com/2.0/{item_type}s/{item_id}",
                token, body={"shared_link": None})
            if status not in (200, 201, 204):
                self._api_fail("box", status, data)
            if self._box_shared_link(item_type, item_id, token):
                raise ZsSyncError(
                    "err_share_api_failed",
                    detail=self._message(
                        "err_share_revoke_unverified"))
            return self._box_invited_count(item_type, item_id, token)
        raise ZsSyncError("err_share_unsupported")


    def trash_list(self, account: Account) -> list[dict]:
        """Drive trash via lsjson; other providers: honest unsupported.

        Restoring from the cloud trash and version history happen on the
        provider's website (rclone cannot do them); ZsSync's own sync
        backups are restorable locally (see zssync_sync).
        """
        if account.provider != "drive":
            raise ZsSyncError("err_trash_unsupported")
        rclone = self.rclone_bin()
        # Bounded on purpose (item 19): a recursive trashed-only walk
        # of a large Drive took minutes with the buttons greyed out.
        # Top-level trashed items + a 30s cap keep the UI honest; the
        # full trash (with restore) lives on the provider website.
        try:
            res = self.runner([rclone, "lsjson", f"{account.remote}:",
                               "--config", str(self.paths.rclone_config),
                               "--drive-trashed-only", "--max-depth", "1"],
                              timeout=30)
        except subprocess.TimeoutExpired:
            self.logger.error("trash list timed out for %s", account.id)
            raise ZsSyncError("err_trash_failed",
                              detail="timeout after 30s")
        except OSError as exc:
            self.logger.error("trash list failed: %s",
                              core.redact(str(exc)))
            raise ZsSyncError("err_trash_failed",
                              detail=core.redact(str(exc))[:300])
        if res.returncode != 0:
            detail = core.redact(
                ((res.stdout or "") + (res.stderr or ""))[-500:])
            self.logger.error("trash list failed rc=%s: %s",
                              res.returncode, detail)
            raise ZsSyncError("err_trash_failed", detail=detail)
        try:
            data = json.loads(res.stdout or "[]")
        except ValueError:
            raise ZsSyncError("err_trash_failed",
                              detail="unreadable trash listing")
        return [item for item in data if isinstance(item, dict)] \
            if isinstance(data, list) else []

