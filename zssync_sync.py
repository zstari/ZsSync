#!/usr/bin/env python3
"""ZsSync sync features: pinning, emblems, file-manager actions, sync folders.

- Pinning ("always keep on this device") copies the file/folder with
  rclone into a private pinned store (data_dir/pinned/<account>/...).
  It is a separate copy, not the VFS cache: it survives unmounting and
  account removal, and is only ever created/deleted by explicit user
  action. Nothing here downloads on its own.
- Emblems are GVFS metadata (``gio set ... metadata::emblems``) set from
  metadata only (pin store + cache existence + scandir); file contents
  are never read, so emblem refresh cannot trigger a download.
- Sync folders use ``rclone bisync`` with backup dirs on both sides,
  conflict copies (never silent overwrite), an exclude file, and a
  first-sync preview + approval gate. Deletions move to backups;
  conflict resolution and backup restore never delete the loser.

Security: subprocess argument lists only, no shell; no secrets in argv
or logs; store files 600 in 700 dirs; relpaths are traversal-checked;
a sync folder may not live inside a mount or overlap another one.
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import logging
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import unicodedata
from datetime import datetime, timezone
from dataclasses import dataclass, field
from pathlib import Path

import zssync_core as core
from zssync_accounts import (Account, AccountManager,
                             account_remote_path, account_target)
from zssync_core import Paths, Settings, ZsSyncError

logger = logging.getLogger("zssync")

#: Bilingual messages owned by this module (0.5.9 audit fixes). Raised
#: ZsSyncError keys prefer existing core.STRINGS keys; these texts fill
#: the ``detail``/message slot in the user's language. The one new key
#: (unshare_cancelled) should also be added to core.STRINGS by the
#: integration step so the GUI can resolve it directly.
SYNC_MESSAGES: dict[str, dict[str, str]] = {
    "dirty_cache_refused": {
        "hu": "Fel nem küldött (dirty) módosítás van a helyi "
              "gyorsítótárban ehhez: {path}. A hely felszabadítása "
              "törölné az egyetlen példányt, ezért nem teszem. "
              "Csatold fel a fiókot, várd meg a feltöltést, majd "
              "próbáld újra.",
        "en": "There is an un-uploaded (dirty) change in the local "
              "cache for: {path}. Freeing space would delete the "
              "only copy, so I will not do it. Mount the account, "
              "wait for the upload, then try again."},
    "disk_space_needed": {
        "hu": "A szinkronhoz kb. {needed} bájt szabad hely kellene, "
              "de csak {free} bájt van. Szabadíts fel helyet, majd "
              "próbáld újra.",
        "en": "The sync would need about {needed} bytes of free "
              "space, but only {free} bytes are available. Free up "
              "space, then try again."},
    "scan_truncated": {
        "hu": "A mappa túl sok fájlt tartalmaz, a vizsgálat "
              "csonkolódott ({count} bejegyzésnél megálltam), ezért "
              "nem állítom, hogy az előnézet teljes. Szűkítsd a "
              "szinkronmappát vagy zárj ki almappákat.",
        "en": "The folder contains too many files and the scan was "
              "truncated (stopped at {count} entries), so I will not "
              "claim the preview is complete. Narrow the sync folder "
              "or exclude subfolders."},
    "unshare_cancelled": {
        "hu": "A megosztás visszavonását megszakítottad vagy nem "
              "volt megerősítő ablak; a nyilvános link változatlanul "
              "él. Nyisd meg a ZsSyncet, és ott vond vissza.",
        "en": "Revoking the share was cancelled or no confirmation "
              "dialog was available; the public link is unchanged. "
              "Open ZsSync and revoke it there."},
    "share_no_dialog": {
        "hu": "Nyilvános link csak megerősítés után készül, de nincs "
              "elérhető megerősítő ablak (zenity/kdialog). Link nem "
              "készült; nyisd meg a ZsSyncet, és ott oszd meg.",
        "en": "A public link is only created after confirmation, "
              "but no confirmation dialog (zenity/kdialog) is "
              "available. No link was created; open ZsSync and "
              "share from there."},
    "post_sync_missing": {
        "hu": "A szinkron után egyes fájlok csak az egyik oldalon "
              "vannak meg (névütközés vagy veszélyes fájlnév miatt): "
              "{files}. Nem jelentem sikeresnek; nevezd át őket, "
              "majd készíts előnézetet.",
        "en": "After the sync some files exist on only one side "
              "(name collision or unsafe filename): {files}. I will "
              "not report success; rename them, then make a preview."},
    "lock_recovered": {
        "hu": "Elakadt szinkronzárat találtam és félretettem "
              "(a korábbi folyamat már nem fut), a szinkron "
              "helyreállító előnézettel folytatható.",
        "en": "Found a stale sync lock and set it aside (the earlier "
              "process is no longer running); the sync can continue "
              "with a recovery preview."},
}


def sync_message(lang: str, key: str, **fmt) -> str:
    """Bilingual text for a SYNC_MESSAGES key (hu/en, en fallback)."""
    entry = SYNC_MESSAGES.get(key, {})
    text = entry.get(lang) or entry.get("en") or key
    try:
        return text.format(**fmt) if fmt else text
    except (KeyError, IndexError, ValueError):
        return text


def validate_relpath(relpath: str) -> str:
    """Normalise a cloud-relative path; reject traversal. '' means root.

    Filename traps (leading/trailing space or dot, backslash, reserved
    characters) are rejected too: they collide or break on other
    systems and would cause eternal sync conflicts.

    Audit 30: whitespace is NOT stripped -- ``" a.txt"`` must be
    refused as a trap name, never silently renamed to ``"a.txt"``.
    Only redundant slashes/dot components are normalised away.
    """
    rel = str(relpath or "")
    if rel in ("", "."):
        return ""
    if "\n" in rel or "\r" in rel or "\\" in rel or "\x00" in rel:
        raise ValueError("invalid relative path")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError("relative path must not contain ..")
    for part in parts:
        trap = core.filename_trap(part)
        if trap:
            raise ValueError(f"unsafe file name ({trap}): {part!r}")
    return "/".join(parts)


def _safe_join(base: Path, relpath: str) -> Path:
    """Symlink-proof join under base (see core.safe_join)."""
    rel = validate_relpath(relpath)
    if not rel:
        raise ValueError("empty relative path")
    return core.safe_join(Path(base), rel)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _pinned_manifest(dest: Path) -> dict:
    """{relpath: {size, sha256}} for a pinned file/folder (no symlinks)."""
    files: dict[str, dict] = {}
    if dest.is_symlink():
        raise ValueError("pinned copy is a symlink")
    if dest.is_file():
        files["."] = {"size": dest.stat().st_size,
                      "sha256": _file_sha256(dest)}
    elif dest.is_dir():
        for dirpath, dirnames, filenames in os.walk(dest, followlinks=False):
            dirnames[:] = [d for d in dirnames
                           if not os.path.islink(os.path.join(dirpath, d))]
            for name in sorted(filenames):
                full = Path(dirpath) / name
                if full.is_symlink():
                    continue
                rel = full.relative_to(dest).as_posix()
                files[rel] = {"size": full.stat().st_size,
                              "sha256": _file_sha256(full)}
    return files


class PinStore:
    """pins.json: pins + per-pin manifest (size+sha256, complete flag).

    A pin is only "pinned" when its manifest is complete AND the local
    copy still exists; a half-downloaded or vanished copy reports
    "partial"/"missing" instead of a false green tick. Legacy pins
    without a manifest count as complete only if the copy exists.
    """

    def __init__(self, paths: Paths):
        self.paths = paths

    def _load_all(self) -> tuple[dict, dict]:
        f = self.paths.pins_file
        if f.is_symlink():
            core.quarantine_corrupt_file(f)
            return {}, {}
        if not f.exists():
            return {}, {}
        try:
            data = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            # Salvage complete objects (pins/manifests) from broken JSON.
            core.quarantine_corrupt_file(f)
            data = {}
            try:
                for obj in core.salvage_json_objects(
                        f.read_text(encoding="utf-8", errors="replace")):
                    for key in ("pins", "manifests"):
                        if isinstance(obj.get(key), dict):
                            data[key] = obj[key]
            except OSError:
                pass
            if not data:
                return {}, {}
        if not isinstance(data, dict):
            core.quarantine_corrupt_file(f)
            return {}, {}
        raw_pins = data.get("pins", data)
        raw_manifests = data.get("manifests", {})
        pins: dict[str, list[str]] = {}
        if isinstance(raw_pins, dict):
            for account_id, values in raw_pins.items():
                try:
                    core.validate_id(str(account_id), "account id")
                except ValueError:
                    continue
                if not isinstance(values, list):
                    continue
                kept = []
                for value in values:
                    try:
                        rel = validate_relpath(str(value))
                    except ValueError:
                        continue
                    if rel and rel not in kept:
                        kept.append(rel)
                pins[str(account_id)] = sorted(kept)
        manifests: dict[str, dict] = {}
        if isinstance(raw_manifests, dict):
            for account_id, per_pin in raw_manifests.items():
                try:
                    core.validate_id(str(account_id), "account id")
                except ValueError:
                    continue
                if isinstance(per_pin, dict):
                    manifests[str(account_id)] = {
                        str(k): v for k, v in per_pin.items()
                        if isinstance(v, dict)}
        return pins, manifests

    def load(self) -> dict[str, list[str]]:
        return self._load_all()[0]

    def manifests(self, account_id: str) -> dict:
        return self._load_all()[1].get(account_id, {})

    def _save_all(self, pins: dict, manifests: dict) -> None:
        self.paths.ensure_private_dirs()
        with core.state_lock(self.paths, "pins"):
            core._atomic_write(
                self.paths.pins_file,
                json.dumps({"pins": pins, "manifests": manifests}, indent=2,
                           ensure_ascii=False) + "\n", 0o600)

    def save(self, pins: dict[str, list[str]]) -> None:
        _old_pins, manifests = self._load_all()
        self._save_all(pins, manifests)

    def pins(self, account_id: str) -> list[str]:
        return list(self.load().get(account_id, []))

    def add(self, account_id: str, relpath: str,
            manifest: dict | None = None, complete: bool = True) -> None:
        core.validate_id(account_id, "account id")
        rel = validate_relpath(relpath)
        if not rel:
            raise ValueError("cannot pin the account root")
        with core.state_lock(self.paths, "pins"):
            return self._add_locked(account_id, rel, manifest, complete)

    def _add_locked(self, account_id, rel, manifest, complete) -> None:
        pins, manifests = self._load_all()
        current = pins.setdefault(account_id, [])
        if rel not in current:
            current.append(rel)
            current.sort()
        manifests.setdefault(account_id, {})[rel] = {
            "complete": bool(complete), "ts": time.time(),
            "files": manifest or {}}
        self._save_all(pins, manifests)

    def mark_partial(self, account_id: str, relpath: str) -> None:
        self.add(account_id, relpath, manifest={}, complete=False)

    def remove(self, account_id: str, relpath: str) -> bool:
        rel = validate_relpath(relpath)
        with core.state_lock(self.paths, "pins"):
            return self._remove_locked(account_id, rel)

    def _remove_locked(self, account_id: str, rel: str) -> bool:
        pins, manifests = self._load_all()
        current = pins.get(account_id, [])
        had = rel in current
        pins[account_id] = [p for p in current if p != rel]
        manifests.get(account_id, {}).pop(rel, None)
        self._save_all(pins, manifests)
        return had

    def pin_state(self, account_id: str, relpath: str) -> str:
        """none | partial | missing | complete for an exact/parent pin."""
        try:
            core.validate_id(account_id, "account id")
            rel = validate_relpath(relpath)
        except ValueError:
            return "none"
        pins, manifests = self._load_all()
        for pin in pins.get(account_id, []):
            if rel == pin or rel.startswith(pin + "/"):
                entry = manifests.get(account_id, {}).get(pin)
                dest = self.paths.pinned_dir / account_id / pin
                if dest.is_symlink():
                    return "partial"
                if entry is not None and not entry.get("complete"):
                    return "partial"
                if not dest.exists():
                    return "missing"
                return "complete"
        return "none"

    def is_pinned(self, account_id: str, relpath: str) -> bool:
        return self.pin_state(account_id, relpath) == "complete"

    def verify(self, account_id: str, relpath: str) -> bool:
        """Re-hash the pinned copy against its manifest."""
        rel = validate_relpath(relpath)
        _pins, manifests = self._load_all()
        entry = manifests.get(account_id, {}).get(rel)
        dest = self.paths.pinned_dir / account_id / rel
        if entry is None or not entry.get("complete") or not dest.exists():
            return False
        try:
            return _pinned_manifest(dest) == (entry.get("files") or {})
        except (OSError, ValueError):
            return False


def pinned_local_path(paths: Paths, account: Account, relpath: str) -> Path:
    core.validate_id(account.id, "account id")
    if paths.pinned_dir.is_symlink() or \
            (paths.pinned_dir / account.id).is_symlink():
        raise ValueError("pinned store is a symlink")
    return _safe_join(paths.pinned_dir / account.id, relpath)


def cache_file_for(paths: Paths, account: Account, relpath: str) -> Path:
    """Where rclone's VFS cache keeps this file (existence check only)."""
    core.validate_id(account.id, "account id")
    core.validate_id(account.remote, "remote")
    if paths.cache_dir.is_symlink():
        raise ValueError("cache dir is a symlink")
    # Mounting remote:nas_path puts the VFS cache under
    # vfs/<remote>/<nas_path>/... (rclone layout).
    return _safe_join(paths.cache_dir / account.id / "vfs" / account.remote,
                      account_remote_path(account, relpath))


def is_cached(paths: Paths, account: Account, relpath: str,
              expected_size: int | None = None) -> bool:
    """True only when the whole file is in the local VFS cache.

    Item 43: existence alone lied -- a thumbnail read or an
    interrupted download leaves a partial cache file behind, and
    every such file showed a green tick although it was not fully
    on this computer. When the cloud size is known (mount stat,
    metadata only), the cache file must match it exactly.
    """
    try:
        cached = cache_file_for(paths, account, relpath)
    except ValueError:
        return False
    try:
        if cached.is_symlink() or not cached.is_file():
            return False
        if expected_size is not None:
            return cached.stat().st_size == int(expected_size)
    except OSError:
        return False
    return True


def pin_path(accounts_mgr: AccountManager, account: Account,
             relpath: str) -> Path:
    with core.operation_lock(accounts_mgr.paths, f"account-{account.id}"):
        return _pin_path_locked(accounts_mgr, account, relpath)


def _pin_path_locked(accounts_mgr: AccountManager, account: Account,
                     relpath: str) -> Path:
    """Explicit user action: download a copy into the pinned store.

    The copy is verified (existence + size, then a sha256 manifest is
    recorded). Any failure marks the pin partial instead of claiming
    offline availability that is not there.
    """
    rel = validate_relpath(relpath)
    if not rel:
        raise ZsSyncError("err_pin_failed")
    paths = accounts_mgr.paths
    core.validate_id(account.remote, "remote")
    dest = pinned_local_path(paths, account, rel)
    if dest.is_symlink():
        raise ZsSyncError("err_pin_failed")
    store = PinStore(paths)
    rclone = accounts_mgr.rclone_bin()
    config = ["--config", str(paths.rclone_config)]
    source = account_target(account, rel)
    try:
        stat = accounts_mgr.runner([rclone, "lsjson", source, "--stat"] + config,
                                   timeout=120)
    except subprocess.TimeoutExpired:
        store.mark_partial(account.id, rel)
        raise ZsSyncError("err_pin_failed")
    if stat.returncode != 0:
        store.mark_partial(account.id, rel)
        raise ZsSyncError("err_pin_failed")
    try:
        stat_data = json.loads(stat.stdout or "{}")
        is_dir = bool(stat_data.get("IsDir"))
        expected_size = stat_data.get("Size")
    except ValueError:
        is_dir, expected_size = False, None
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.parent.is_symlink():
        raise ZsSyncError("err_pin_failed")
    try:
        os.chmod(paths.pinned_dir, 0o700)
    except OSError:
        pass
    verb = "copy" if is_dir else "copyto"
    try:
        res = accounts_mgr.runner([rclone, verb, source, str(dest)] + config,
                                  timeout=3600)
    except subprocess.TimeoutExpired:
        store.mark_partial(account.id, rel)
        raise ZsSyncError("err_pin_partial")
    if res.returncode != 0:
        logger.error("pin failed rc=%s detail=%s", res.returncode,
                     core.redact((res.stderr or "")[-500:]))
        store.mark_partial(account.id, rel)
        key = core.classify_error((res.stdout or "") + (res.stderr or ""))
        raise ZsSyncError(key if key != "err_sync_failed"
                          else "err_pin_partial",
                          detail=core.redact((res.stderr or "")[-300:]))
    # Verify what actually landed before calling it pinned.
    try:
        if dest.is_symlink() or not dest.exists():
            raise ValueError("pinned copy missing after copy")
        if not is_dir and expected_size is not None \
                and dest.stat().st_size != int(expected_size):
            raise ValueError("pinned copy size mismatch")
        manifest = _pinned_manifest(dest)
        if is_dir and not manifest and expected_size not in (None, 0, -1):
            raise ValueError("pinned folder is empty")
    except (OSError, ValueError, TypeError):
        store.mark_partial(account.id, rel)
        raise ZsSyncError("err_pin_partial")
    store.add(account.id, rel, manifest=manifest, complete=True)
    core.log_activity(paths, "pinned", rel, account.id)
    return dest


def _remove_tree_or_file(target: Path) -> bool:
    """Delete a file/dir without following symlinks. True if gone."""
    try:
        if target.is_symlink() or target.is_file():
            target.unlink()
        elif target.is_dir():
            shutil.rmtree(target)
        return not target.exists() and not target.is_symlink()
    except OSError:
        return False


def dirty_cache_files(paths: Paths, account: Account,
                      relpath: str | None = None) -> list[str]:
    """Relpaths whose VFS cache copy has un-uploaded (dirty) changes.

    rclone records this in the vfsMeta JSON next to the cache
    (``<cache>/<account>/vfsMeta/<remote>/<path>``, ``"Dirty": true``).
    Audit 6: deleting such a cache entry deletes the only copy of a
    change that never reached the cloud (token expiry, network loss).
    An unreadable metadata file next to an existing cache file counts
    as dirty too -- fail closed, never guess "clean".
    """
    core.validate_id(account.id, "account id")
    core.validate_id(account.remote, "remote")
    if paths.cache_dir.is_symlink():
        return []
    meta_root = paths.cache_dir / account.id / "vfsMeta" / account.remote
    cache_root = paths.cache_dir / account.id / "vfs" / account.remote
    nas_root = str(getattr(account, "nas_path", "") or "").strip("/")
    if nas_root:
        meta_root = meta_root / nas_root
        cache_root = cache_root / nas_root
    if meta_root.is_symlink() or not meta_root.is_dir():
        return []
    if relpath:
        rel = validate_relpath(relpath)
        targets = [meta_root / rel] if rel else [meta_root]
    else:
        targets = [meta_root]
    dirty: list[str] = []
    for target in targets:
        candidates: list[Path] = []
        if target.is_file() and not target.is_symlink():
            candidates = [target]
        elif target.is_dir() and not target.is_symlink():
            for dirpath, dirnames, filenames in os.walk(
                    target, followlinks=False):
                dirnames[:] = [d for d in dirnames
                               if not os.path.islink(
                                   os.path.join(dirpath, d))]
                candidates += [Path(dirpath) / n for n in sorted(filenames)]
        for meta in candidates:
            if meta.is_symlink():
                continue
            try:
                rel = meta.relative_to(meta_root).as_posix()
            except ValueError:
                continue
            try:
                data = json.loads(meta.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict):
                if data.get("Dirty") is True:
                    dirty.append(rel)
            elif (cache_root / rel).is_file():
                # Metadata we cannot read + a cache file present:
                # cannot prove the change was uploaded.
                dirty.append(rel)
    return sorted(set(dirty))


def free_space(accounts_mgr: AccountManager, account: Account,
               relpath: str) -> dict:
    with core.operation_lock(accounts_mgr.paths, f"account-{account.id}"):
        return _free_space_locked(accounts_mgr, account, relpath)


def _free_space_locked(accounts_mgr: AccountManager, account: Account,
                       relpath: str) -> dict:
    """Remove the pinned copy. The cloud file is untouched.

    Honest state: the pin record is dropped only after the copy is
    really gone; failure raises and keeps the pin. While mounted the
    VFS cache is left to rclone (reported as cache_pending), unmounted
    the cache entry is removed too.
    """
    rel = validate_relpath(relpath)
    paths = accounts_mgr.paths
    dest = pinned_local_path(paths, account, rel)
    # Audit 6: never delete a cache entry with un-uploaded changes.
    # Unmounted, freeing would remove that cache entry, so refuse the
    # whole operation before touching anything. Mounted, the cache is
    # left to rclone (the dirty change can still upload) and only the
    # separate pinned copy goes.
    dirty = dirty_cache_files(paths, account, rel)
    mounted = accounts_mgr.is_mounted_account(account)
    if dirty and not mounted:
        lang = core.resolve_language(accounts_mgr.settings.language)
        raise ZsSyncError(
            "err_cache_dirty", count=len(dirty),
            detail=sync_message(lang, "dirty_cache_refused",
                                path=", ".join(dirty[:10])))
    if not _remove_tree_or_file(dest):
        raise ZsSyncError("err_free_failed")
    cache_removed, cache_pending = False, False
    if mounted:
        cache_pending = is_cached(paths, account, rel)
    else:
        try:
            cached = cache_file_for(paths, account, rel)
        except ValueError:
            cached = None
        if cached is not None and (cached.exists() or cached.is_symlink()):
            cache_removed = _remove_tree_or_file(cached)
            if not cache_removed:
                raise ZsSyncError("err_free_failed")
    PinStore(paths).remove(account.id, rel)
    core.log_activity(paths, "freed", rel, account.id)
    return {"pinned_removed": True, "cache_removed": cache_removed,
            "cache_pending_mount": cache_pending,
            "dirty_pending_upload": dirty if mounted else []}


def pinned_size(paths: Paths, account: Account) -> int:
    core.validate_id(account.id, "account id")
    return core.directory_size(paths.pinned_dir / account.id)


def storage_report(paths: Paths, settings: Settings,
                   accounts: list[Account]) -> dict:
    """Global cache limit vs actual cache; pinned copies separate."""
    usage = core.cache_usage(paths, [a.id for a in accounts])
    pinned = {a.id: pinned_size(paths, a) for a in accounts}
    limit_bytes = int(float(settings.cache_max_gb) * 1024 ** 3)
    return {
        "cache_total_bytes": usage["total"],
        "cache_per_account": usage["per_account"],
        "cache_limit_bytes": limit_bytes,
        "cache_within_limit": usage["total"] <= limit_bytes,
        "cache_limit_per_account_gb": core.cache_limit_per_account_gb(
            settings, len(accounts)),
        "pinned_total_bytes": sum(pinned.values()),
        "pinned_per_account": pinned,
        "pinned_counts_toward_cache_limit": False,
    }

EMBLEMS = {"ok": "emblem-zssync-ok", "cloud": "emblem-zssync-cloud",
           "sync": "emblem-zssync-sync", "error": "emblem-zssync-error",
           "shared": "emblem-zssync-shared"}


def emblem_state(*, pinned: bool, cached: bool, syncing: bool,
                 error: bool, partial: bool = False) -> str:
    if error or partial:
        return "error"
    if syncing:
        return "sync"
    if pinned or cached:
        return "ok"
    return "cloud"


EMBLEM_STATE_TTL_SECONDS = 6 * 3600


def apply_emblems(paths: Paths, account: Account, *, runner=None,
                  which=None, syncing=frozenset(), errors=frozenset(),
                  shared=None, max_entries: int = 5000,
                  max_depth: int = 8, _healed: bool = False) -> int:
    """Set Nemo emblems under the mount from metadata only.

    Does not check that the account is mounted (the caller decides);
    reads no file contents, only scandir metadata, the pin store and
    cache existence. Returns how many entries were updated.

    Breadth-first (item 10 follow-up, live 0.5.5): the old
    depth-first walk spent the whole entry budget inside the first
    subfolders, so most root files/folders never got an emblem.
    Now every shallow entry is done before deeper ones, and the
    per-entry ``gio set`` calls run 4-way parallel in the worker.
    """
    if shared is None:
        try:
            shared = shared_paths(paths, account.id)
        except Exception:
            shared = frozenset()
    which = which or core.find_binary
    gio = which("gio")
    if not gio:
        return 0
    runner = runner or core._default_runner
    pins = PinStore(paths)
    root = account.mount_path
    if not root.is_dir() or root.is_symlink():
        return 0
    # Collect breadth-first: root entries first, then level by level.
    jobs: list[tuple] = []  # path, rel, is_dir, size
    queue: list[tuple[Path, int]] = [(root, 1)]
    while queue and len(jobs) < max_entries:
        directory, depth = queue.pop(0)
        try:
            entries = sorted(os.scandir(directory), key=lambda e: e.name)
        except OSError:
            continue
        subdirs = []
        for entry in entries:
            if len(jobs) >= max_entries:
                break
            if entry.is_symlink():
                continue  # never follow links out of the mount
            path = Path(entry.path)
            try:
                rel = path.relative_to(root).as_posix()
                is_dir = entry.is_dir(follow_symlinks=False)
                stat = entry.stat(follow_symlinks=False)
                size = None if is_dir else stat.st_size
            except (ValueError, OSError):
                continue
            jobs.append((path, rel, is_dir, size, stat.st_mtime))
            if is_dir and depth < max_depth:
                subdirs.append((path, depth + 1))
        queue.extend(subdirs)

    # Item 66: the old 1000-entry / depth-3 walk starved deeper
    # photo folders on big drives (no emblem, and the thumbnail
    # scan starved the same way). The walk is wider/deeper now;
    # unchanged entries skip the gio subprocess via a small state
    # file (signature + timestamp, reapplied after the TTL so a
    # cleared gvfs metadata database heals itself).
    state_file = paths.data_dir / "emblem-state.json"
    try:
        emblem_state_cache = json.loads(
            state_file.read_text(encoding="utf-8"))
        if not isinstance(emblem_state_cache, dict):
            emblem_state_cache = {}
    except (OSError, ValueError):
        emblem_state_cache = {}
    now = time.time()
    state_dirty = []

    def apply_one(job) -> bool:
        path, rel, is_dir, size, mtime = job
        pin_state = pins.pin_state(account.id, rel)
        state = emblem_state(
            pinned=pin_state == "complete",
            cached=is_cached(paths, account, rel,
                             expected_size=size),
            syncing=rel in syncing, error=rel in errors,
            partial=pin_state in ("partial", "missing"))
        names = [EMBLEMS[state]]
        if rel in shared and state != "shared":
            names.append(EMBLEMS["shared"])
        signature = "|".join(names) + f"|{size}|{mtime}|{is_dir}"
        cached = emblem_state_cache.get(str(path))
        if isinstance(cached, list) and len(cached) == 2 \
                and cached[0] == signature \
                and isinstance(cached[1], (int, float)) \
                and now - cached[1] < EMBLEM_STATE_TTL_SECONDS:
            return True  # already applied, unchanged: no gio call
        ok = False
        try:
            res = runner([gio, "set", "-t", "stringv", str(path),
                          "metadata::emblems"] + names, timeout=5)
            ok = res.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            pass
        if is_dir:
            try:
                # Thumbnail opt-out per folder (item 14): honoured
                # when Nemo's global setting is "per-folder" (the
                # Settings dialog offers that switch explicitly).
                # Correct key is show-thumbnails (item 34); also
                # force list view so icon view cannot start
                # thumbnail downloads in cloud folders.
                for key, value in (
                        ("metadata::show-thumbnails", "false"),
                        ("metadata::nemo-show-thumbnails", "false"),
                        ("metadata::nemo-default-view",
                         "OAFIID:Nemo_File_Manager_List_View")):
                    runner([gio, "set", str(path), key, value],
                           timeout=5)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if ok:
            emblem_state_cache[str(path)] = [signature, now]
            state_dirty.append(True)
        return ok

    if len(jobs) <= 8:
        updated = sum(1 for job in jobs if apply_one(job))
    else:
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=4) as pool:
            updated = sum(1 for ok in pool.map(apply_one, jobs) if ok)
    if state_dirty:
        cutoff = now - 7 * 24 * 3600
        pruned = {k: v for k, v in emblem_state_cache.items()
                  if isinstance(v, list) and len(v) == 2
                  and isinstance(v[1], (int, float))
                  and v[1] >= cutoff}
        try:
            state_file.parent.mkdir(parents=True, exist_ok=True)
            core._atomic_write(
                state_file,
                json.dumps(pruned, indent=1) + "\n", 0o600)
        except Exception:
            logger.warning("emblem state save failed")
    if jobs and not updated:
        # gio metadata writes can fail silently in effect (no
        # gvfs-metadata daemon, unsupported mount): previously the
        # UI treated 0 as success and no emblem ever appeared
        # without a word (item 31). Fail honestly instead.
        logger.warning("emblem apply: 0 of %d entries updated", len(jobs))
        raise core.ZsSyncError("emblem_unavailable")
    if jobs:
        # Read one back: a set that does not stick (metadata daemon
        # not storing for this mount) must not look like success.
        path = jobs[0][0]
        try:
            res = runner([gio, "info", "-a", "metadata::emblems",
                          str(path)], timeout=5)
            if (res.returncode == 0 and "attributes:" in (res.stdout or "")
                    and "emblem-zssync" not in (res.stdout or "")):
                if not _healed and emblem_state_cache:
                    # Metadata database was cleared under our
                    # state cache: forget it and reapply once.
                    logger.warning(
                        "emblem readback empty, reapplying")
                    try:
                        state_file.unlink(missing_ok=True)
                    except OSError:
                        pass
                    return apply_emblems(
                        paths, account, runner=runner, which=which,
                        syncing=syncing, errors=errors,
                        shared=shared, max_entries=max_entries,
                        max_depth=max_depth, _healed=True)
                logger.warning("emblem readback empty for %s", path)
                raise core.ZsSyncError("emblem_unavailable")
        except (OSError, subprocess.TimeoutExpired):
            pass  # readback itself unavailable: do not cry wolf
    return updated


def install_emblem_icons(paths: Paths, assets_dir, runner=None,
                         which=None) -> list[Path]:
    """Install emblem icons as emblem-zssync-*.{svg,png}.

    Nemo only displays emblems whose icon name starts with
    ``emblem-`` (item 10). SVG goes to scalable/emblems, PNG sizes to
    <size>x<size>/emblems. Old unprefixed zssync-*.svg files from
    <=0.5.4 are removed (migration). A symlinked destination is never
    written through; it is skipped and logged. The user icon cache
    is refreshed best-effort so Nemo picks the icons up without a
    restart where possible.
    """
    assets = Path(assets_dir)
    if not assets.is_dir():
        return []
    if paths.emblems_dir.is_symlink():
        logger.warning("emblems dir is a symlink, not installing: %s",
                       paths.emblems_dir)
        return []
    hicolor = paths.emblems_dir.parent.parent
    installed = []
    for source in sorted(assets.glob("emblem-zssync-*.svg")):
        dest = paths.emblems_dir / source.name
        if dest.is_symlink():
            logger.warning("emblem destination is a symlink, skipped: %s",
                           dest)
            continue
        try:
            paths.emblems_dir.mkdir(parents=True, exist_ok=True)
            core._atomic_write(dest, source.read_text(encoding="utf-8"),
                               0o644)
            installed.append(dest)
        except OSError:
            logger.exception("emblem icon install failed: %s", dest)
    for source in sorted(assets.glob("emblem-zssync-*-*.png")):
        stem = source.stem  # emblem-zssync-ok-48
        size = stem.rsplit("-", 1)[-1]
        if not size.isdigit():
            continue
        dest_dir = hicolor / f"{size}x{size}" / "emblems"
        dest = dest_dir / (stem[:-(len(size) + 1)] + ".png")
        if dest.is_symlink() or dest_dir.is_symlink():
            logger.warning("emblem destination is a symlink, skipped: %s",
                           dest)
            continue
        try:
            dest_dir.mkdir(parents=True, exist_ok=True)
            core._atomic_write(dest, source.read_bytes(), 0o644)
            installed.append(dest)
        except OSError:
            logger.exception("emblem icon install failed: %s", dest)
    # Migration: remove the old unprefixed names (<=0.5.4).
    for state in EMBLEMS:
        old = paths.emblems_dir / f"zssync-{state}.svg"
        try:
            if old.is_file() and not old.is_symlink():
                old.unlink()
        except OSError:
            pass
    _ensure_hicolor_index(hicolor)
    # Best-effort icon cache refresh for the user theme.
    which = which or core.find_binary
    updater = which("gtk-update-icon-cache")
    if updater:
        runner = runner or core._default_runner
        try:
            runner([updater, "-q", "-t", str(hicolor)], timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass
    return installed


_ZSSYNC_INDEX_MARKER = "Comment=User icons (ZsSync)"


def _ensure_hicolor_index(hicolor: Path) -> None:
    """Repair the user hicolor index.theme (item 39).

    <=0.5.6 created ~/.local/share/icons/hicolor/index.theme listing
    only apps/emblems directories. That shadows the system hicolor
    index (which lists actions/devices/mimetypes/places/status/...),
    so other applications' tray/status icons resolved badly or not
    at all ("kicsit kinyirta az ikonjaimat"). Fix: remove a
    ZsSync-created index (identified by its marker comment; a user's
    own index is never touched) and do not create one when a system
    hicolor index exists -- the system index already describes the
    user tree. Only with no system index at all is a complete index
    (all standard contexts) written.
    """
    try:
        index = hicolor / "index.theme"
        if hicolor.is_symlink() or index.is_symlink():
            return
        if index.is_file():
            try:
                text = index.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                return
            if _ZSSYNC_INDEX_MARKER in text:
                index.unlink()
                cache = hicolor / "icon-theme.cache"
                try:
                    if cache.is_file() and not cache.is_symlink():
                        cache.unlink()
                except OSError:
                    pass
                logger.info("removed ZsSync user hicolor index.theme "
                            "(item 39: it shadowed the system index)")
            return
        for system_index in (Path("/usr/share/icons/hicolor/index.theme"),
                             Path("/usr/local/share/icons/hicolor/"
                                  "index.theme")):
            if system_index.is_file():
                return  # system index describes the user tree too
        contexts = (("actions", "Actions"), ("apps", "Applications"),
                    ("categories", "Categories"), ("devices", "Devices"),
                    ("emblems", "Emblems"), ("emotes", "Emotes"),
                    ("mimetypes", "MimeTypes"), ("places", "Places"),
                    ("status", "Status"))
        dirs, sections = [], []
        for size in (16, 22, 24, 32, 48, 64, 128, 256):
            for context, label in contexts:
                name = f"{size}x{size}/{context}"
                dirs.append(name)
                sections.append(f"[{name}]\nSize={size}\n"
                                f"Context={label}\nType=Fixed\n")
        for context, label in contexts:
            name = f"scalable/{context}"
            dirs.append(name)
            sections.append(f"[{name}]\nSize=48\nMinSize=8\n"
                            f"MaxSize=512\nContext={label}\n"
                            "Type=Scalable\n")
        hicolor.mkdir(parents=True, exist_ok=True)
        core._atomic_write(
            index,
            "[Icon Theme]\nName=Hicolor\n"
            "Comment=Fallback icon theme\n"
            "Directories=" + ",".join(dirs) + "\n\n"
            + "\n".join(sections), 0o644)
    except OSError:
        logger.exception("hicolor index.theme repair failed")


def install_app_icons(paths: Paths, assets_dir, runner=None,
                      which=None) -> list[Path]:
    """Install the ZsSync app icon (PNG sizes + SVG) into the user
    hicolor theme (item 15), so menu/tray/notifications show the
    own icon also for tarball installs. Symlinked destinations are
    skipped, never written through."""
    assets = Path(assets_dir)
    if not assets.is_dir() or paths.icons_dir.is_symlink():
        return []
    hicolor = paths.icons_dir.parent.parent
    installed = []
    svg = assets / "zssync.svg"
    jobs = []
    if svg.is_file():
        jobs.append((svg, paths.icons_dir / "zssync.svg", True))
    for source in sorted(assets.glob("zssync-*.png")):
        size = source.stem.rsplit("-", 1)[-1]
        if size.isdigit():
            # zssync-48.png -> apps/zssync.png;
            # zssync-drive-48.png -> apps/zssync-drive.png (item 40)
            base = source.stem[:-(len(size) + 1)]
            jobs.append((source, hicolor / f"{size}x{size}" / "apps"
                         / f"{base}.png", False))
    for provider in ("drive", "onedrive", "mega", "box", "crypt", "nas"):
        svg = assets / f"zssync-{provider}.svg"
        if svg.is_file():
            jobs.append((svg, paths.icons_dir / f"zssync-{provider}.svg",
                         True))
    for source, dest, is_text in jobs:
        if dest.is_symlink() or dest.parent.is_symlink():
            logger.warning("app icon destination is a symlink, "
                           "skipped: %s", dest)
            continue
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            core._atomic_write(
                dest,
                source.read_text(encoding="utf-8") if is_text
                else source.read_bytes(), 0o644)
            installed.append(dest)
        except OSError:
            logger.exception("app icon install failed: %s", dest)
    _ensure_hicolor_index(hicolor)
    which = which or core.find_binary
    updater = which("gtk-update-icon-cache")
    if updater and installed:
        runner = runner or core._default_runner
        try:
            runner([updater, "-q", "-t", str(hicolor)], timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            pass
    return installed


_NEMO_ACTIONS = ("pin", "free", "sync", "share", "unshare")


def _nemo_action_text(action: str, exec_path: str) -> str:
    exe = (core._desktop_quote(exec_path) if " " in exec_path
           else exec_path)
    return (
        "[Nemo Action]\n"
        f"Name={core.tr('en', f'nemo_action_{action}')}\n"
        f"Name[hu]={core.tr('hu', f'nemo_action_{action}')}\n"
        f"Comment={core.tr('en', f'nemo_comment_{action}')}\n"
        f"Comment[hu]={core.tr('hu', f'nemo_comment_{action}')}\n"
        f"Exec={exe} --action {action} %F\n"
        "Quote=double\n"
        "Selection=any\n"
        "Extensions=any\n"
        "Icon-Name=zssync\n"
    )


SYSTEM_NEMO_ACTIONS_DIR = Path("/usr/share/nemo/actions")


def system_nemo_actions_present(system_dir=None) -> bool:
    """True when the .deb's system-wide ZsSync actions are installed."""
    base = Path(system_dir) if system_dir is not None \
        else SYSTEM_NEMO_ACTIONS_DIR
    try:
        return any((base / f"zssync-{action}.nemo_action").is_file()
                   for action in _NEMO_ACTIONS)
    except OSError:
        return False


def install_nemo_actions(paths: Paths, exec_path: str,
                         system_dir=None) -> list[Path]:
    """Install all right-click actions (pin/free/sync/share/unshare).

    Exactly once (item 11): when the .deb already provides system
    actions in /usr/share/nemo/actions, user copies would duplicate
    every menu item, so none are installed and existing user copies
    are removed (migration from <=0.5.4). Without system actions
    (tarball install) the user copies are installed as before.
    One bad destination (e.g. a symlink planted at an action path,
    which _atomic_write refuses) must not block the other actions.
    """
    if system_nemo_actions_present(system_dir):
        removed = remove_nemo_actions(paths)
        if removed:
            logger.info("removed %d duplicate user Nemo actions "
                        "(system actions present)", removed)
        return []
    if paths.nemo_actions_dir.is_symlink():
        logger.warning("nemo actions dir is a symlink, not installing: %s",
                       paths.nemo_actions_dir)
        return []
    paths.nemo_actions_dir.mkdir(parents=True, exist_ok=True)
    installed = []
    for action in _NEMO_ACTIONS:
        dest = paths.nemo_actions_dir / f"zssync-{action}.nemo_action"
        try:
            core._atomic_write(dest,
                               _nemo_action_text(action, str(exec_path)),
                               0o644)
            installed.append(dest)
        except OSError:
            logger.exception("nemo action install failed: %s", dest)
    return installed


def remove_nemo_actions(paths: Paths) -> int:
    """Remove only ZsSync's own five action files, nothing else."""
    removed = 0
    if paths.nemo_actions_dir.is_dir() \
            and not paths.nemo_actions_dir.is_symlink():
        for action in _NEMO_ACTIONS:
            action_file = (paths.nemo_actions_dir
                           / f"zssync-{action}.nemo_action")
            try:
                action_file.unlink()
                removed += 1
            except OSError:
                pass
    return removed


# ---------------------------------------------------------------------------
# Nautilus (GNOME Files) and Dolphin (KDE) integration (item 71).
# Same five actions as Nemo, same CLI entry point, two languages.
# Emblems need no extra work in Nautilus: it reads the same GVFS
# metadata::emblems Nemo does. Dolphin does not read GVFS metadata and
# its overlay icons need a compiled KDE plugin, so there the sidebar
# place carries the provider icon and the service menu carries the
# actions; no emblem is faked.
# ---------------------------------------------------------------------------

_FILE_MANAGER_ACTIONS = _NEMO_ACTIONS


def _action_label(lang: str, action: str) -> str:
    return core.tr(lang, f"nemo_action_{action}")


def _nautilus_extension_text(exec_path: str) -> str:
    """Nautilus Python extension source (MenuProvider, API 3 and 4).

    Loaded only when python3-nautilus is installed; without it the
    file is inert and the Nautilus scripts below still work. Menu
    items appear only inside a ZsSync mount (mount points are read
    from the account list, names only, no secrets), and activation
    runs the same ``--action`` CLI as the Nemo actions, no shell.
    """
    labels = {action: {"en": _action_label("en", action),
                       "hu": _action_label("hu", action)}
              for action in _FILE_MANAGER_ACTIONS}
    template = '''# ZsSync actions for Nautilus (GNOME Files).
import json
import os
import subprocess
from pathlib import Path

import gi
try:
    gi.require_version('Nautilus', '4.0')
except ValueError:
    gi.require_version('Nautilus', '3.0')
from gi.repository import GObject, Nautilus

_EXEC = __EXEC__
_LABELS = __LABELS__
_ACTIONS = ('pin', 'free', 'sync', 'share', 'unshare')


def _lang():
    for key in ('LANGUAGE', 'LC_ALL', 'LANG'):
        if os.environ.get(key, '').lower().startswith('hu'):
            return 'hu'
    return 'en'


def _mount_points():
    config = Path(os.environ.get('XDG_CONFIG_HOME')
                  or Path.home() / '.config')
    try:
        data = json.loads(
            (config / 'zssync' / 'accounts.json')
            .read_text(encoding='utf-8'))
    except Exception:
        return None  # unknown: show items, the CLI validates
    points = []
    for entry in data if isinstance(data, list) else []:
        if isinstance(entry, dict) and entry.get('mount_point'):
            points.append(str(entry['mount_point']))
    return points


def _inside_mount(paths):
    points = _mount_points()
    if points is None:
        return True
    for path in paths:
        for point in points:
            if path == point or path.startswith(point + '/'):
                return True
    return False


class ZsSyncMenuProvider(GObject.GObject, Nautilus.MenuProvider):
    def _activate(self, _menu, action, paths):
        subprocess.Popen([_EXEC, '--action', action] + paths,
                         start_new_session=True)

    def _items(self, paths):
        if not paths or not _inside_mount(paths):
            return []
        lang = _lang()
        items = []
        for action in _ACTIONS:
            label = _LABELS[action][lang]
            try:
                item = Nautilus.MenuItem(
                    name='ZsSync::' + action, label=label,
                    tip=label, icon='zssync')
            except TypeError:
                item = Nautilus.MenuItem(
                    'ZsSync::' + action, label, label, 'zssync')
            item.connect('activate', self._activate,
                         action, list(paths))
            items.append(item)
        return items

    def get_file_items(self, *args):
        files = args[-1] if args else []
        paths = []
        for info in files or []:
            location = info.get_location()
            path = location.get_path() if location else None
            if path:
                paths.append(path)
        return self._items(paths)

    def get_background_items(self, *args):
        info = args[-1] if args else None
        location = info.get_location() if info else None
        path = location.get_path() if location else None
        return self._items([path] if path else [])
'''
    return (template.replace("__EXEC__", repr(str(exec_path)))
            .replace("__LABELS__", repr(labels)))


def _shell_quote(text: str) -> str:
    return "'" + str(text).replace("'", "'\\''") + "'"


def install_nautilus_integration(paths: Paths, exec_path: str,
                                 lang: str = "en") -> list[Path]:
    """Nautilus extension + scripts (item 71), user level, idempotent.

    The extension gives top-level right-click items when
    python3-nautilus is present. The scripts (Scripts > ZsSync)
    work without it, so the actions exist either way. Script names
    are the menu labels in the chosen language; stale names in the
    other language are removed. Symlinked destinations are refused.
    """
    installed = []
    if not paths.nautilus_python_dir.is_symlink():
        try:
            paths.nautilus_python_dir.mkdir(parents=True,
                                            exist_ok=True)
            dest = paths.nautilus_python_dir / "zssync_nautilus.py"
            core._atomic_write(
                dest, _nautilus_extension_text(str(exec_path)), 0o644)
            installed.append(dest)
        except OSError:
            logger.exception("nautilus extension install failed")
    scripts_dir = paths.nautilus_scripts_dir / "ZsSync"
    if scripts_dir.is_symlink() or paths.nautilus_scripts_dir.is_symlink():
        logger.warning("nautilus scripts dir is a symlink, "
                       "not installing: %s", scripts_dir)
        return installed
    try:
        scripts_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        logger.exception("nautilus scripts dir create failed")
        return installed
    wanted = {}
    for action in _FILE_MANAGER_ACTIONS:
        label = _action_label(lang, action)
        label = label.replace(" (ZsSync)", "").strip()
        wanted[label] = action
    # Remove our stale script names (either language), nothing else.
    known = set()
    for known_lang in ("hu", "en"):
        for action in _FILE_MANAGER_ACTIONS:
            known.add(_action_label(known_lang, action)
                      .replace(" (ZsSync)", "").strip())
    for name in known - set(wanted):
        try:
            (scripts_dir / name).unlink()
        except OSError:
            pass
    for label, action in wanted.items():
        dest = scripts_dir / label
        try:
            core._atomic_write(
                dest,
                "#!/bin/sh\n"
                f"exec {_shell_quote(exec_path)} --action {action} "
                '"$@"\n',
                0o755)
            installed.append(dest)
        except OSError:
            logger.exception("nautilus script install failed: %s",
                             dest)
    return installed


def remove_nautilus_integration(paths: Paths) -> int:
    """Remove only ZsSync's Nautilus extension and scripts."""
    removed = 0
    dest = paths.nautilus_python_dir / "zssync_nautilus.py"
    try:
        dest.unlink()
        removed += 1
    except OSError:
        pass
    scripts_dir = paths.nautilus_scripts_dir / "ZsSync"
    if scripts_dir.is_dir() and not scripts_dir.is_symlink():
        for known_lang in ("hu", "en"):
            for action in _FILE_MANAGER_ACTIONS:
                name = (_action_label(known_lang, action)
                        .replace(" (ZsSync)", "").strip())
                try:
                    (scripts_dir / name).unlink()
                    removed += 1
                except OSError:
                    pass
    return removed


def _dolphin_servicemenu_text(exec_path: str) -> str:
    exe = (core._desktop_quote(exec_path) if " " in exec_path
           else exec_path)
    lines = [
        "[Desktop Entry]",
        "Type=Service",
        "MimeType=all/allfiles;inode/directory;",
        "Actions=" + ";".join(_FILE_MANAGER_ACTIONS) + ";",
        "X-KDE-Submenu=ZsSync",
        "X-KDE-Submenu[hu]=ZsSync",
        "Icon=zssync",
        "",
    ]
    for action in _FILE_MANAGER_ACTIONS:
        lines += [
            f"[Desktop Action {action}]",
            f"Name={_action_label('en', action)}",
            f"Name[hu]={_action_label('hu', action)}",
            "Icon=zssync",
            f"Exec={exe} --action {action} %F",
            "",
        ]
    return "\n".join(lines)


SYSTEM_DOLPHIN_SERVICEMENU = Path(
    "/usr/share/kio/servicemenus/zssync.desktop")


def install_dolphin_actions(paths: Paths, exec_path: str,
                            system_file=None) -> list[Path]:
    """Dolphin service menu (item 71), Plasma 6 and Plasma 5 dirs.

    The .desktop file must be executable or Plasma 6 ignores it.
    When the .deb already provides the system service menu, user
    copies are removed instead of duplicating the submenu.
    """
    system = Path(system_file) if system_file is not None \
        else SYSTEM_DOLPHIN_SERVICEMENU
    if system.is_file():
        removed = remove_dolphin_actions(paths)
        if removed:
            logger.info("removed %d duplicate user Dolphin menus "
                        "(system menu present)", removed)
        return []
    installed = []
    for directory in (paths.dolphin_servicemenus_dir,
                      paths.dolphin_servicemenus_legacy_dir):
        if directory.is_symlink():
            logger.warning("dolphin servicemenus dir is a symlink, "
                           "not installing: %s", directory)
            continue
        try:
            directory.mkdir(parents=True, exist_ok=True)
            dest = directory / "zssync.desktop"
            core._atomic_write(
                dest, _dolphin_servicemenu_text(str(exec_path)),
                0o755)
            installed.append(dest)
        except OSError:
            logger.exception("dolphin service menu install failed")
    return installed


def remove_dolphin_actions(paths: Paths) -> int:
    """Remove only ZsSync's Dolphin service-menu files."""
    removed = 0
    for directory in (paths.dolphin_servicemenus_dir,
                      paths.dolphin_servicemenus_legacy_dir):
        if directory.is_dir() and not directory.is_symlink():
            try:
                (directory / "zssync.desktop").unlink()
                removed += 1
            except OSError:
                pass
    return removed


def install_file_manager_integrations(paths: Paths, exec_path: str,
                                      lang: str = "en") -> list[Path]:
    """Nemo + Nautilus + Dolphin right-click actions (item 71).

    Each manager is independent: one failure never blocks the
    others, and the Nemo route is unchanged.
    """
    installed = []
    for installer in (
            lambda: install_nemo_actions(paths, exec_path),
            lambda: install_nautilus_integration(paths, exec_path,
                                                 lang),
            lambda: install_dolphin_actions(paths, exec_path)):
        try:
            installed += installer()
        except Exception:
            logger.exception("file manager integration failed")
    return installed


@dataclass
class SyncFolder:
    id: str
    local_path: str
    account_id: str
    remote_path: str
    excludes: list[str] = field(
        default_factory=lambda: list(core.DEFAULT_EXCLUDES))
    created: float = 0.0
    last_sync: float | None = None
    last_result: str = ""
    first_sync_done: bool = False
    #: Set after an interruption / bisync resync demand / empty-side
    #: detection: the next run must go through preview + approval.
    needs_resync: bool = False

    def validate(self) -> "SyncFolder":
        core.validate_id(self.id, "sync folder id")
        core.validate_id(self.account_id, "account id")
        local = Path(str(self.local_path or "")).expanduser()
        if not local.is_absolute() or str(local) == "/":
            raise ValueError("invalid local path")
        validate_remote_path(self.remote_path)
        if not isinstance(self.excludes, list) or len(self.excludes) > 200:
            raise ValueError("invalid excludes")
        for pattern in self.excludes:
            validate_exclude_pattern(pattern)
        if not isinstance(self.first_sync_done, bool) \
                or not isinstance(self.needs_resync, bool):
            raise ValueError("invalid sync flags")
        return self

    def to_dict(self) -> dict:
        return {"id": self.id, "local_path": self.local_path,
                "account_id": self.account_id,
                "remote_path": self.remote_path,
                "excludes": list(self.excludes), "created": self.created,
                "last_sync": self.last_sync, "last_result": self.last_result,
                "first_sync_done": self.first_sync_done,
                "needs_resync": self.needs_resync}

    @classmethod
    def from_dict(cls, data: dict) -> "SyncFolder":
        if not isinstance(data, dict):
            raise ValueError("sync folder entry must be an object")
        excludes = data.get("excludes")
        return cls(id=str(data["id"]), local_path=str(data["local_path"]),
                   account_id=str(data["account_id"]),
                   remote_path=str(data["remote_path"]),
                   excludes=([str(p) for p in excludes]
                             if isinstance(excludes, list)
                             else list(core.DEFAULT_EXCLUDES)),
                   created=float(data.get("created") or 0.0),
                   last_sync=(float(data["last_sync"])
                              if data.get("last_sync") else None),
                   last_result=str(data.get("last_result") or ""),
                   first_sync_done=bool(data.get("first_sync_done")),
                   needs_resync=bool(data.get("needs_resync"))).validate()


def validate_exclude_pattern(pattern) -> str:
    text = str(pattern or "")
    if (not text.strip() or "\n" in text or "\r" in text
            or text.startswith("/") or ".." in text.split("/")):
        raise ValueError(f"invalid exclude pattern: {pattern!r}")
    return text


class SyncFolderStore:
    """sync_folders.json. Element-wise salvage, atomic write, 600."""

    def __init__(self, paths: Paths):
        self.paths = paths

    def load(self) -> list[SyncFolder]:
        items, _salvaged = core.load_state_items(
            self.paths.sync_folders_file, "folders", SyncFolder.from_dict)
        seen, kept = set(), []
        for folder in items:
            if folder.id in seen:
                continue
            seen.add(folder.id)
            kept.append(folder)
        return kept

    def save(self, folders: list[SyncFolder]) -> None:
        for folder in folders:
            folder.validate()
        self.paths.ensure_private_dirs()
        with core.state_lock(self.paths, "sync-folders"):
            core._atomic_write(
                self.paths.sync_folders_file,
                json.dumps({"folders": [f.to_dict() for f in folders]},
                           indent=2, ensure_ascii=False) + "\n", 0o600)

    def list(self) -> list[SyncFolder]:
        return self.load()

    def get(self, folder_id: str) -> SyncFolder | None:
        for folder in self.load():
            if folder.id == folder_id:
                return folder
        return None

    def add(self, folder: SyncFolder) -> SyncFolder:
        folder.validate()
        with core.state_lock(self.paths, "sync-folders"):
            return self._add_locked(folder)

    def _add_locked(self, folder: SyncFolder) -> SyncFolder:
        folders = self.load()
        if any(f.id == folder.id for f in folders):
            raise ZsSyncError("err_sync_folder_overlap")
        folders.append(folder)
        self.save(folders)
        return folder

    def remove(self, folder_id: str) -> bool:
        # Refuse while a sync/preview of this folder is running, so a
        # folder deleted mid-sync cannot resurrect afterwards.
        with core.operation_lock(self.paths, f"sync-{folder_id}"):
            with core.state_lock(self.paths, "sync-folders"):
                return self._remove_locked(folder_id)

    def _remove_locked(self, folder_id: str) -> bool:
        folders = self.load()
        kept = [f for f in folders if f.id != folder_id]
        if len(kept) == len(folders):
            return False
        self.save(kept)
        return True


def validate_remote_path(p) -> str:
    """A non-empty cloud-relative folder path, no traversal/traps."""
    text = str(p or "").strip()
    if not text or text.startswith("/") or "\n" in text or "\\" in text:
        raise ValueError("invalid remote path")
    parts = [part for part in text.strip("/").split("/")
             if part not in ("", ".")]
    if not parts or any(part == ".." for part in parts):
        raise ValueError("invalid remote path")
    if any(part == ".zssync-backup" for part in parts):
        raise ValueError("remote path must not use the backup folder")
    for part in parts:
        if core.filename_trap(part):
            raise ValueError(f"unsafe remote folder name: {part!r}")
    return "/".join(parts)


def _is_within(path: Path, parent: Path) -> bool:
    return core.is_within(path, parent)


def _remote_paths_overlap(a: str, b: str) -> bool:
    """Equal/ancestor/descendant remote paths, case/NFC-insensitive."""
    a_parts = [core.normalize_name_key(p) for p in a.split("/") if p]
    b_parts = [core.normalize_name_key(p) for p in b.split("/") if p]
    shorter = min(len(a_parts), len(b_parts))
    return a_parts[:shorter] == b_parts[:shorter]


def _accounts_may_share_storage(a: Account | None,
                                b: Account | None) -> bool:
    """Could two account entries point at the same cloud storage?

    Audit 14: the same remote folder reached through two account
    entries (the same cloud connected twice, a crypt vault over the
    base account, two crypts over one vault) let one sync's deletions
    delete the other sync's local files. Different providers cannot
    share storage; same-provider entries with unknown identity are
    treated as possibly the same cloud (safety first -- rename the
    remote folder to use both).
    """
    if a is None or b is None:
        return True
    if a.id == b.id or a.remote == b.remote:
        return True
    # crypt <-> its base account, crypt <-> crypt over the same base
    if getattr(a, "base_account_id", "") == b.id \
            or getattr(b, "base_account_id", "") == a.id:
        return True
    if getattr(a, "base_account_id", "") \
            and a.base_account_id == getattr(b, "base_account_id", ""):
        return True
    if a.provider != b.provider:
        return False
    if a.provider == b.provider == "nas":
        # Different NAS address/protocol = provably different storage.
        if (getattr(a, "nas_protocol", "") != getattr(b, "nas_protocol", "")
                or str(getattr(a, "nas_address", "")).casefold()
                != str(getattr(b, "nas_address", "")).casefold()):
            return False
    email_a = str(getattr(a, "drive_email", "") or "").casefold()
    email_b = str(getattr(b, "drive_email", "") or "").casefold()
    if email_a and email_b and email_a != email_b:
        return False  # provably two different clouds
    return True


def _remote_folders_overlap(folder_a: SyncFolder, account_a: Account | None,
                            folder_b: SyncFolder,
                            account_b: Account | None) -> bool:
    """Remote overlap across accounts too (audit 14).

    For a crypt account the effective remote location is
    ``vault_path/remote_path`` on the base account, so a base-account
    folder overlapping the vault overlaps the crypt folder as well.
    Local-path remotes (test harness) compare real paths.
    """
    if not _accounts_may_share_storage(account_a, account_b):
        return False

    def effective(folder: SyncFolder, account: Account | None) -> str:
        vault = str(getattr(account, "vault_path", "") or "").strip("/")
        if vault and getattr(account, "base_account_id", ""):
            return f"{vault}/{folder.remote_path}"
        nas_root = str(getattr(account, "nas_path", "") or "").strip("/")
        if nas_root:
            return f"{nas_root}/{folder.remote_path}"
        return folder.remote_path

    def local_root(account: Account | None) -> Path | None:
        remote = str(getattr(account, "remote", "") or "")
        if remote.startswith("/") or remote.startswith("~"):
            return core.real_path(Path(remote).expanduser())
        return None

    root_a, root_b = local_root(account_a), local_root(account_b)
    if root_a is not None and root_b is not None:
        return core.paths_overlap(root_a / effective(folder_a, account_a),
                                  root_b / effective(folder_b, account_b))
    return _remote_paths_overlap(effective(folder_a, account_a),
                                 effective(folder_b, account_b))


_SYSTEM_DIRS = ("/etc", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/boot",
                "/proc", "/sys", "/dev", "/run", "/var", "/opt", "/srv",
                "/root")


def sync_folder_forbidden_reason(paths: Paths, accounts: list[Account],
                                 local: Path) -> str | None:
    """Why this local folder must never be synced, or None if allowed.

    Realpath-based: the folder itself, anything inside it, and any
    ancestor of a forbidden place are all refused, so syncing a parent
    cannot smuggle in ZsSync's config (tokens), a cloud mount, ~/.ssh
    or system files. The UI shows this reason bilingually via
    err_sync_folder_forbidden {reason}.
    """
    local_real = core.real_path(local)
    if local_real == Path("/"):
        return "system:/"
    if local_real == core.real_path(paths.home):
        return "home"
    parts = set(local_real.parts)
    if any(part.startswith(".zssync-backup") for part in parts):
        return "zssync-backup"
    for secret_dir in (".ssh", ".gnupg", ".aws"):
        if secret_dir in parts:
            return f"secret-dir:{secret_dir}"
    forbidden: list[tuple[str, Path]] = [
        ("zssync-config", paths.config_dir),
        ("zssync-data", paths.data_dir),
        ("zssync-cache", paths.cache_dir),
        ("ssh", paths.home / ".ssh"),
        ("gnupg", paths.home / ".gnupg"),
        ("legacy-mount", paths.mount_point),
    ]
    forbidden += [(f"mount:{a.label}", a.mount_path) for a in accounts]
    forbidden += [(f"system:{d}", Path(d)) for d in _SYSTEM_DIRS]
    for reason, bad in forbidden:
        if core.paths_overlap(local_real, bad):
            # A folder merely *next to* a mount under the same parent is
            # fine; overlap means inside/equal/ancestor, all refused.
            return reason
    # Audit 7: a bind mount hides the real path -- the folder *is*
    # the config/ssh/mount directory under an innocent name. Inode
    # identity sees through it (same device+inode = same directory).
    try:
        local_stat = os.stat(local_real)
        local_key = (local_stat.st_dev, local_stat.st_ino)
    except OSError:
        local_key = None
    if local_key is not None:
        for reason, bad in forbidden:
            try:
                bad_stat = os.stat(bad)
            except OSError:
                continue
            if (bad_stat.st_dev, bad_stat.st_ino) == local_key:
                return f"bind-mount:{reason}"
    return None


def validate_sync_folder(paths: Paths, accounts: list[Account],
                         folder: SyncFolder,
                         others: list[SyncFolder] | None = None) -> None:
    """Re-check a stored folder before preview/sync (tamper/swap guard).

    The local path must still be the same real directory (not swapped
    for a symlink into a mount/config), still allowed, and still not
    overlapping another folder locally or remotely.
    """
    folder.validate()
    local = Path(folder.local_path).expanduser()
    if local.is_symlink():
        raise ZsSyncError("err_sync_folder_symlink", path=str(local))
    if not local.is_dir():
        raise ZsSyncError("err_unknown_path", path=str(local))
    if core.real_path(local) != Path(os.path.abspath(local)):
        # A parent component became a symlink since the folder was added.
        raise ZsSyncError("err_sync_folder_symlink", path=str(local))
    account = next((a for a in accounts if a.id == folder.account_id), None)
    if account is None:
        raise ZsSyncError("err_account_not_found")
    reason = sync_folder_forbidden_reason(paths, accounts, local)
    if reason == "legacy-mount" or (reason or "").startswith("mount:"):
        raise ZsSyncError("err_sync_folder_inside_mount")
    if reason:
        raise ZsSyncError("err_sync_folder_forbidden", reason=reason,
                          path=str(local))
    by_id = {a.id: a for a in accounts}
    for existing in (others or []):
        if existing.id == folder.id:
            continue
        if core.paths_overlap(local, Path(existing.local_path)):
            raise ZsSyncError("err_sync_folder_overlap")
        if _remote_folders_overlap(folder, account, existing,
                                   by_id.get(existing.account_id)):
            raise ZsSyncError("err_sync_folder_remote_overlap")


def add_sync_folder(paths: Paths, store: SyncFolderStore,
                    accounts: list[Account], local_path, account_id: str,
                    remote_path: str, excludes=None) -> SyncFolder:
    account = next((a for a in accounts if a.id == account_id), None)
    if account is None:
        raise ZsSyncError("err_account_not_found")
    core.validate_id(account_id, "account id")
    local = Path(local_path).expanduser()
    if local.is_symlink():
        raise ZsSyncError("err_sync_folder_symlink", path=str(local_path))
    if not local.is_dir():
        raise ZsSyncError("err_unknown_path", path=str(local_path))
    local = core.real_path(local)
    reason = sync_folder_forbidden_reason(paths, accounts, local)
    if reason == "legacy-mount" or (reason or "").startswith("mount:"):
        raise ZsSyncError("err_sync_folder_inside_mount")
    if reason:
        raise ZsSyncError("err_sync_folder_forbidden", reason=reason,
                          path=str(local))
    remote = validate_remote_path(remote_path)
    if excludes is not None:
        excludes = [validate_exclude_pattern(p) for p in excludes]
    existing_folders = store.load()
    by_id = {a.id: a for a in accounts}
    candidate = SyncFolder(id="candidate", local_path=str(local),
                           account_id=account_id, remote_path=remote)
    for existing in existing_folders:
        if core.paths_overlap(local, Path(existing.local_path)):
            raise ZsSyncError("err_sync_folder_overlap")
        if _remote_folders_overlap(candidate, account, existing,
                                   by_id.get(existing.account_id)):
            raise ZsSyncError("err_sync_folder_remote_overlap")
    from zssync_accounts import slugify
    taken = {f.id for f in existing_folders}
    base = slugify(local.name) or "sync-folder"
    folder_id, counter = base, 2
    while folder_id in taken:
        folder_id = f"{base}-{counter}"
        counter += 1
    folder = SyncFolder(
        id=folder_id, local_path=str(local), account_id=account_id,
        remote_path=remote,
        excludes=list(excludes) if excludes is not None
        else list(core.DEFAULT_EXCLUDES),
        created=time.time())
    store.add(folder)
    core.log_activity(paths, "sync_folder_added",
                      f"{local} <-> {account.label}:{remote}", account_id)
    return folder

#: Audit 7: secret names beyond core.MANDATORY_EXCLUDES. Always
#: excluded from sync folders, case-insensitively (see
#: _case_insensitive_pattern): .ENV, RCLONE.CONF, X.KEY, .SSH/ and
#: friends must not upload just because of capitalisation.
EXTRA_MANDATORY_EXCLUDES: list[str] = [
    ".envrc", ".git-credentials", ".git/config", "token.json",
    "credentials.json", "client_secret*.json", "service-account*.json",
    "service_account*.json", "auth.json", ".authinfo", ".pgpass",
    ".my.cnf", ".azure/**", ".kube/config", ".docker/config.json",
    ".config/gcloud/**", ".cargo/credentials", ".cargo/credentials.toml",
    ".gem/credentials", "*.ovpn", "*.ppk", "*.keystore", "*.jks",
    "wallet.dat", "*.wallet", ".bitcoin/**", ".electrum/**",
    "*mnemonic*", "secrets.yaml", "secrets.yml", "secrets.json",
    "secrets.toml", "*.secret", "id_*", ".ssh/**", ".gnupg/**",
    ".aws/**", "rclone.conf", "*.kdbx",
]


def _case_insensitive_pattern(pattern: str) -> str:
    """rclone glob matching any capitalisation: .env -> .[eE][nN][vV]."""
    out = []
    for ch in pattern:
        if ch.isalpha() and ch.isascii():
            out.append(f"[{ch.lower()}{ch.upper()}]")
        else:
            out.append(ch)
    return "".join(out)


def mandatory_excludes() -> list[str]:
    """All mandatory secret patterns, each also case-insensitively."""
    lines: list[str] = []
    for pattern in list(core.MANDATORY_EXCLUDES) \
            + list(EXTRA_MANDATORY_EXCLUDES):
        for variant in (pattern, _case_insensitive_pattern(pattern)):
            if variant not in lines:
                lines.append(variant)
    return lines


def strict_temp_lock_name(name: str) -> bool:
    """True only for names that are certainly editor lock/temp files.

    Audit 30: the broad patterns (``#*#``, ``.#*``, ``~$*``) also match
    real files a user may keep (``#notes#``, ``.#draft``), so
    cleanup/silent exclusion must use this stricter check:
    LibreOffice ``.~lock.<file>#``, MS Office ``~$<file>`` with a
    document extension, Emacs ``.#<file>`` / ``#<file>#`` with an
    extension, vim swap ``.<file>.swp``/``<file>.swp``.
    """
    base = str(name or "").rsplit("/", 1)[-1]
    if base.startswith(".~lock.") and base.endswith("#") \
            and len(base) > len(".~lock.#"):
        return True
    if base.startswith("~$") and "." in base[2:] \
            and not base[2:].startswith("."):
        return True
    if base.startswith(".#") and "." in base[2:]:
        return True
    if base.startswith("#") and base.endswith("#") and "." in base[1:-1]:
        return True
    if base.endswith((".swp", ".swo")) and len(base) > 4:
        return True
    if base.startswith(".fuse_hidden"):
        return True
    if base.endswith(".crdownload"):
        return True
    return False


def effective_excludes(folder: SyncFolder) -> list[str]:
    """User excludes + mandatory secret patterns (always, deduped).

    Mandatory patterns are added case-insensitively too, so removing
    them from the editable list -- or capitalising the file name --
    never lets a secret upload (audit 7).
    """
    lines: list[str] = []
    for pattern in list(folder.excludes) + mandatory_excludes():
        try:
            pattern = validate_exclude_pattern(pattern)
        except ValueError:
            continue
        if pattern not in lines:
            lines.append(pattern)
    return lines


def write_excludes_file(paths: Paths, folder: SyncFolder) -> Path:
    core.validate_id(folder.id, "sync folder id")
    excludes_dir = paths.data_dir / "excludes"
    if excludes_dir.is_symlink():
        raise OSError("refusing symlinked excludes directory")
    excludes_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(excludes_dir, 0o700)
    except OSError:
        pass
    dest = excludes_dir / f"{folder.id}.txt"
    lines = effective_excludes(folder)
    core._atomic_write(dest, "\n".join(lines) + ("\n" if lines else ""), 0o600)
    return dest


def local_backup_dir(folder: SyncFolder) -> Path:
    """Backup root next to the sync folder; versions live under it."""
    core.validate_id(folder.id, "sync folder id")
    local = Path(folder.local_path)
    return local.parent / f".zssync-backup-{folder.id}"


def _backup_stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + f"-{int(time.time() * 1000) % 1000:03d}"


def ensure_backup_root_safe(folder: SyncFolder,
                            stamp: str | None = None) -> Path:
    """Refuse a symlinked backup root/version before rclone writes.

    Audit 15: restore already refused a symlinked backup root, but
    the write side followed it, so deleted/overwritten files could
    land wherever the link pointed. Called before every sync.
    """
    root = local_backup_dir(folder)
    if root.is_symlink():
        raise ZsSyncError("err_sync_folder_symlink", path=str(root))
    if stamp:
        version = root / stamp
        if version.is_symlink():
            raise ZsSyncError("err_sync_folder_symlink",
                              path=str(version))
    return root


def _backup_version_age_days(version: Path, now: float) -> float:
    """Age from the version stamp in the name, else mtime.

    The stamp is when the backup was made; mtime can be refreshed by
    later writes into the version dir and must not make an old backup
    look young (or a young one old) for the retention floor.
    """
    match = re.match(r"^(\d{8})-(\d{6})", version.name)
    if match:
        try:
            made = datetime.strptime(
                match.group(1) + match.group(2), "%Y%m%d%H%M%S")
            made = made.replace(tzinfo=timezone.utc).timestamp()
            # Stamp is local time; a few hours of tz slack is fine
            # against a 30-day floor.
            return max(0.0, (now - made) / 86400.0)
        except ValueError:
            pass
    try:
        return max(0.0, (now - version.stat().st_mtime) / 86400.0)
    except OSError:
        return 0.0


#: Audit 8: a deletion backup must survive at least this long, no
#: matter how many newer versions pile up in the meantime.
BACKUP_MIN_RETENTION_DAYS = 30.0


def _backup_versions(folder: SyncFolder) -> list[Path]:
    """Version dirs under the backup root, oldest first.

    Legacy (0.5.0) backups sat directly in the root; that root itself
    is reported as the "legacy" version by list/restore, not here.
    """
    root = local_backup_dir(folder)
    if root.is_symlink() or not root.is_dir():
        return []
    versions = [p for p in root.iterdir()
                if p.is_dir() and not p.is_symlink()
                and re.match(r"^\d{8}-\d{6}", p.name)]
    return sorted(versions, key=lambda p: p.name)


def prune_backups(paths: Paths, folder: SyncFolder,
                  settings: Settings | None = None) -> dict:
    """Rotate local backup versions: keep newest N and max age.

    The newest version is never deleted, symlinks are never followed,
    and only version dirs inside this folder's backup root are touched.
    Remote backups are not pruned automatically (deleting in the cloud
    needs its own explicit user action).
    """
    settings = settings or Settings()
    root = local_backup_dir(folder)
    if root.is_symlink():
        # Audit 15: never prune (delete) through a symlinked root.
        return {"removed": [], "kept": [],
                "errors": [f"symlinked backup root: {root}"]}
    versions = _backup_versions(folder)
    removed, errors = [], []
    if len(versions) <= 1:
        return {"removed": removed, "kept": [v.name for v in versions],
                "errors": errors}
    keep = max(1, int(settings.backup_keep_versions))
    max_age_days = float(settings.backup_max_age_days)
    now = time.time()
    for index, version in enumerate(versions):
        is_newest = index == len(versions) - 1
        too_many = index < len(versions) - keep
        age_days = _backup_version_age_days(version, now)
        too_old = age_days > max_age_days
        # Audit 8: the 30-day floor wins over the version count --
        # five quick syncs must not rotate away yesterday's deletion
        # backup. Only versions at least 30 days old may be pruned.
        if is_newest or age_days < BACKUP_MIN_RETENTION_DAYS \
                or not (too_many or too_old):
            continue
        if not core.is_within(version, root) or version.is_symlink():
            errors.append(version.name)
            continue
        if _remove_tree_or_file(version):
            removed.append(version.name)
        else:
            errors.append(version.name)
    kept = [v.name for v in _backup_versions(folder)]
    if removed:
        core.log_activity(paths, "backup_pruned",
                          f"{folder.id}: {', '.join(removed)}",
                          folder.account_id)
    return {"removed": removed, "kept": kept, "errors": errors}


def _remote_side(account: Account, folder: SyncFolder,
                 backup_stamp: str | None = None) -> tuple[str, str]:
    """(path2, backup-dir2). A local-path 'remote' is supported so the
    real-bisync test can run two local folders without FUSE or cloud;
    normal accounts always use ``remote:remote_path``."""
    core.validate_id(folder.id, "sync folder id")
    validate_remote_path(folder.remote_path)
    stamp = backup_stamp or "current"
    if not re.match(r"^[A-Za-z0-9_.\-]+$", stamp):
        raise ValueError("invalid backup stamp")
    if account.remote.startswith("/") or account.remote.startswith("~"):
        root = Path(account.remote).expanduser()
        path2 = root / folder.remote_path
        backup2 = root / ".zssync-backup" / folder.id / stamp
        return str(path2), str(backup2)
    core.validate_id(account.remote, "remote")
    return (account_target(account, folder.remote_path),
            account_target(
                account, f".zssync-backup/{folder.id}/{stamp}"))


def build_bisync_command(rclone_bin: str, paths: Paths, settings: Settings,
                         folder: SyncFolder, account: Account, *,
                         dry_run: bool = False, resync: bool = False,
                         workdir=None, max_delete: int = 50,
                         backup_stamp: str | None = None,
                         checksum: bool | None = None) -> list[str]:
    """Bisync argv. Audit 3: --max-lock bounds a stale lock's life
    (rclone's default lock expires in year 2226); the PID-based
    recovery in recover_stale_bisync_lock handles the common case
    immediately, this is the backstop. Audit 18: checksum comparison
    catches same-size+same-mtime edits; it defaults on only when the
    remote side is a local path (no download-hash risk, cheap), and
    can be forced on/off by the caller for cloud accounts.
    """
    core.validate_id(folder.id, "sync folder id")
    path2, backup2 = _remote_side(account, folder, backup_stamp)
    work = Path(workdir) if workdir else paths.bisync_workdir / folder.id
    excludes_file = paths.data_dir / "excludes" / f"{folder.id}.txt"
    stamp = backup_stamp or "current"
    cmd = [
        rclone_bin, "bisync", str(folder.local_path), path2,
        "--config", str(paths.rclone_config),
        "--workdir", str(work),
        "--backup-dir1", str(local_backup_dir(folder) / stamp),
        "--backup-dir2", backup2,
        "--exclude-from", str(excludes_file),
        "--resilient", "--recover",
        "--conflict-resolve", "none",
        "--conflict-loser", "num",
        # Distinct suffix: a user's own *.conflict1 file is never
        # mistaken for a bisync conflict copy.
        "--conflict-suffix", "zssync-conflict",
        # bisync --max-delete is a PERCENTAGE (0-100), not a count.
        "--max-delete", str(max(0, min(100, int(max_delete)))),
        # A lock not renewed for 2h is expired (sync timeout is 1h,
        # and a live bisync renews its lock while running).
        "--max-lock", "2h",
        "--log-file", str(paths.log_dir / f"bisync-{folder.id}.log"),
        "--log-level", "INFO",
    ]
    if checksum is None:
        checksum = str(account.remote).startswith(("/", "~"))
    if checksum:
        cmd += ["--compare", "size,modtime,checksum"]
    if resync:
        cmd.append("--resync")
    if dry_run:
        cmd.append("--dry-run")
    if settings.bwlimit_mbps and settings.bwlimit_mbps > 0:
        cmd += ["--bwlimit", f"{settings.bwlimit_mbps:g}M"]
    return cmd

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _clean_output(text: str) -> str:
    return _ANSI_RE.sub("", text or "")


def _without_log_file(cmd: list[str]) -> list[str]:
    out, skip = [], False
    for part in cmd:
        if skip:
            skip = False
            continue
        if part in ("--log-file", "--log-level"):
            # --log-level also goes: rclone refuses -v together with it
            skip = True
            continue
        out.append(part)
    return out


def _is_excluded(relpath: str, patterns: list[str]) -> bool:
    """Exclude match mirroring the rclone filter file.

    fnmatchcase (not fnmatch): mandatory patterns carry explicit
    [aA] classes for case-insensitivity (audit 7), user patterns stay
    exact, and ``*`` crossing ``/`` matches rclone's behaviour closely
    enough for scan/preview purposes.
    """
    rel = relpath.strip("/")
    name = rel.rsplit("/", 1)[-1]
    for pattern in patterns:
        pat = pattern.strip().strip("/")
        if not pat:
            continue
        if pat.endswith("/**"):
            prefix = pat[:-3]
            if fnmatch.fnmatchcase(rel, prefix) \
                    or fnmatch.fnmatchcase(rel, prefix + "/*") \
                    or fnmatch.fnmatchcase(rel, "*/" + prefix + "/*") \
                    or fnmatch.fnmatchcase(name, prefix):
                return True
        elif "/" not in pat:
            if fnmatch.fnmatchcase(name, pat):
                return True
        elif fnmatch.fnmatchcase(rel, pat) \
                or fnmatch.fnmatchcase(rel, "*/" + pat) \
                or fnmatch.fnmatchcase(rel, pat + "/*"):
            return True
    return False


def _mountpoints_within(root: Path,
                        mountinfo: str = "/proc/self/mountinfo") -> set[Path]:
    """Mountpoints strictly inside root (bind mounts included).

    Audit 7: a bind-mounted config/ssh directory inside a sync folder
    looks like an ordinary subfolder by path and device; mountinfo
    is where it shows up. The root itself being a mountpoint (an
    external drive as sync folder) is fine and not reported.
    """
    found: set[Path] = set()
    try:
        lines = Path(mountinfo).read_text(
            encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return found
    root_real = core.real_path(root)
    for line in lines:
        fields = line.split()
        if len(fields) < 5:
            continue
        mountpoint = fields[4]
        for esc, ch in (("\\040", " "), ("\\011", "\t"),
                        ("\\012", "\n"), ("\\134", "\\")):
            mountpoint = mountpoint.replace(esc, ch)
        candidate = Path(mountpoint)
        if candidate != root_real and core.is_within(candidate, root_real):
            found.add(candidate)
    return found


def _secret_file_inodes(paths: Paths | None) -> set[tuple[int, int]]:
    """(dev, inode) of known secret files, for hardlink detection."""
    inodes: set[tuple[int, int]] = set()
    if paths is None:
        return inodes
    candidates = [paths.rclone_config, paths.accounts_file,
                  paths.settings_file]
    for secret_dir in (paths.home / ".ssh", paths.home / ".gnupg",
                       paths.config_dir):
        try:
            if secret_dir.is_dir() and not secret_dir.is_symlink():
                candidates += [p for p in secret_dir.iterdir()
                               if p.is_file()][:200]
        except OSError:
            pass
    for candidate in candidates:
        try:
            stat = os.stat(candidate)
            inodes.add((stat.st_dev, stat.st_ino))
        except OSError:
            continue
    return inodes


def scan_local_folder(folder: SyncFolder, max_entries: int = 50000,
                      paths: Paths | None = None) -> dict:
    """Metadata-only local scan: snapshot + filename-trap issues.

    Never follows symlinks, prunes excluded dirs, and stops at
    max_entries (reported as truncated, audit 30: a blocking issue,
    never a silently partial snapshot) so a huge tree stays cheap.
    Bind-mounted subfolders and hardlinks to known secret files are
    blocking issues (audit 7); excluded secret/lock-like names are
    surfaced as non-blocking issues instead of vanishing silently.
    """
    root = Path(folder.local_path)
    patterns = effective_excludes(folder)
    mandatory = mandatory_excludes()
    secret_inodes = _secret_file_inodes(paths)
    mountpoints = _mountpoints_within(root)
    try:
        root_dev = os.stat(root).st_dev
    except OSError:
        root_dev = None
    files: dict[str, list] = {}
    issues: list[dict] = []
    truncated = False
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dir_rel = Path(dirpath).relative_to(root).as_posix()
        if dir_rel == ".":
            dir_rel = ""
        # Case/NFC twins within one directory collide on many providers.
        names_in_dir: dict[str, str] = {}
        for name in list(dirnames) + list(filenames):
            key = core.normalize_name_key(name)
            if key in names_in_dir and names_in_dir[key] != name:
                issues.append({"kind": "name-collision",
                               "path": f"{dir_rel}/{name}".strip("/"),
                               "detail": f"{names_in_dir[key]} vs {name}",
                               "blocking": True})
            names_in_dir[key] = name
            trap = core.filename_trap(name)
            if trap:
                issues.append({"kind": "filename-trap",
                               "path": f"{dir_rel}/{name}".strip("/"),
                               "detail": trap, "blocking": True})
            if re.search(r"\.(zssync-)?conflict\d+$", name):
                issues.append({"kind": "conflict-pattern",
                               "path": f"{dir_rel}/{name}".strip("/"),
                               "detail": "looks like a conflict copy",
                               "blocking": False})
        kept_dirs = []
        for name in sorted(dirnames):
            rel = f"{dir_rel}/{name}".strip("/")
            full = Path(dirpath) / name
            if full.is_symlink():
                issues.append({"kind": "symlink", "path": rel,
                               "detail": "symlinked folder",
                               "blocking": True})
                continue
            if _is_excluded(rel, patterns):
                if _is_excluded(rel, mandatory):
                    issues.append({"kind": "secret-excluded", "path": rel,
                                   "detail": "secret folder, not synced",
                                   "blocking": False})
                continue
            # Audit 7: bind-mounted or foreign-device subfolder --
            # its contents may be a config/ssh/mount tree in disguise.
            try:
                dir_dev = os.stat(full).st_dev
            except OSError:
                dir_dev = root_dev
            if core.real_path(full) in mountpoints \
                    or (root_dev is not None and dir_dev != root_dev):
                issues.append({"kind": "bind-mount", "path": rel,
                               "detail": "mounted folder inside the "
                                         "sync folder",
                               "blocking": True})
                continue
            kept_dirs.append(name)
        dirnames[:] = kept_dirs
        for name in sorted(filenames):
            rel = f"{dir_rel}/{name}".strip("/")
            if _is_excluded(rel, patterns):
                if _is_excluded(rel, mandatory) \
                        and not strict_temp_lock_name(name):
                    # Surfaced, not silent: a secret-named file (or a
                    # real file matching a broad lock pattern, audit
                    # 30) is left out of the sync.
                    issues.append({"kind": "secret-excluded", "path": rel,
                                   "detail": "excluded by the secret/"
                                             "lock denylist",
                                   "blocking": False})
                continue
            seen += 1
            if seen > max_entries:
                truncated = True
                break
            full = Path(dirpath) / name
            if full.is_symlink():
                issues.append({"kind": "symlink", "path": rel,
                               "detail": "symlinked file",
                               "blocking": True})
                continue
            try:
                stat = full.stat()
            except OSError:
                continue
            if (stat.st_dev, stat.st_ino) in secret_inodes:
                issues.append({"kind": "hardlink-secret", "path": rel,
                               "detail": "hardlink to a secret file "
                                         "(config/ssh)",
                               "blocking": True})
                continue
            if stat.st_nlink > 1:
                issues.append({"kind": "hardlink", "path": rel,
                               "detail": "hardlinked file; the other "
                                         "link is outside the sync "
                                         "folder or deduplicated",
                               "blocking": False})
            files[rel] = [stat.st_size, stat.st_mtime_ns]
        if truncated:
            break
    if truncated:
        issues.append({"kind": "scan-truncated", "path": "",
                       "detail": f"scan stopped at {max_entries} entries",
                       "blocking": True})
    return {"files": files, "count": len(files), "issues": issues,
            "truncated": truncated, "empty": len(files) == 0}


def _remote_snapshot(mgr: AccountManager, folder: SyncFolder,
                     account: Account) -> dict:
    """Remote file listing (metadata only) for fingerprint/empty checks."""
    path2, _backup2 = _remote_side(account, folder)
    try:
        res = mgr.runner(
            [mgr.rclone_bin(), "lsjson", path2, "--recursive",
             "--files-only", "--config", str(mgr.paths.rclone_config)],
            timeout=300)
    except (OSError, subprocess.TimeoutExpired, ZsSyncError):
        return {"files": {}, "count": None, "known": False}
    if res.returncode != 0:
        detail = ((res.stdout or "") + (res.stderr or "")).lower()
        if any(s in detail for s in ("not found", "no such",
                                     "directory not found")):
            return {"files": {}, "count": 0, "known": True}
        return {"files": {}, "count": None, "known": False}
    try:
        data = json.loads(res.stdout or "[]")
    except ValueError:
        return {"files": {}, "count": None, "known": False}
    if not isinstance(data, list):
        return {"files": {}, "count": None, "known": False}
    files = {}
    for item in data:
        if isinstance(item, dict) and item.get("Path"):
            files[str(item["Path"])] = [item.get("Size"),
                                        str(item.get("ModTime") or "")]
    return {"files": files, "count": len(files), "known": True}


def remote_name_issues(remote: dict, local: dict | None = None,
                       folder: SyncFolder | None = None) -> list[dict]:
    """Trap names / NFC-NFD-case twins on the remote side (audit 16).

    A web-created name with quotes/newlines, or NFC+NFD twins, used
    to download partially while the sync reported success. These are
    blocking issues: the sync must not claim success with silent
    missing files. Excluded (denylist) remote files are non-blocking
    information -- they are deliberately not downloaded.
    """
    issues: list[dict] = []
    if not remote.get("known"):
        return issues
    patterns = effective_excludes(folder) if folder is not None else []
    seen_keys: dict[str, str] = {}
    local_keys = {}
    if local:
        for rel in local.get("files", {}):
            local_keys.setdefault(
                "/".join(core.normalize_name_key(p)
                         for p in rel.split("/")), rel)
    for rel in sorted(remote.get("files", {})):
        if len(issues) >= 50:
            break
        parts = rel.split("/")
        trap = None
        for part in parts:
            trap = core.filename_trap(part)
            if trap or part in ("", ".", ".."):
                trap = trap or "empty-or-dot"
                break
        if trap:
            issues.append({"kind": "remote-filename-trap", "path": rel,
                           "detail": trap, "blocking": True})
            continue
        key = "/".join(core.normalize_name_key(p) for p in parts)
        if key in seen_keys and seen_keys[key] != rel:
            issues.append({"kind": "remote-name-collision", "path": rel,
                           "detail": f"{seen_keys[key]} vs {rel}",
                           "blocking": True})
        seen_keys[key] = rel
        local_twin = local_keys.get(key)
        if local_twin is not None and local_twin != rel:
            issues.append({"kind": "remote-name-collision", "path": rel,
                           "detail": f"local {local_twin} vs "
                                     f"remote {rel}",
                           "blocking": True})
        if patterns and _is_excluded(rel, patterns):
            issues.append({"kind": "secret-excluded-remote", "path": rel,
                           "detail": "excluded by the denylist, "
                                     "not downloaded",
                           "blocking": False})
    return issues


def estimate_sync_disk_need(local: dict, remote: dict,
                            baseline_files=None) -> int | None:
    """Bytes the sync may need locally, or None if remote unknown.

    Audit 19: downloads (new/changed remote files) plus backup copies
    of local files that will be overwritten or deleted. Conservative
    but not worst-case-everything: unchanged files cost nothing.
    """
    if not remote.get("known"):
        return None
    local_files = local.get("files", {})
    remote_files = remote.get("files", {})
    needed = 0
    for rel, meta in remote_files.items():
        size = meta[0] if isinstance(meta, (list, tuple)) else None
        if not isinstance(size, (int, float)) or size < 0:
            continue
        local_meta = local_files.get(rel)
        if local_meta is None or local_meta[0] != size:
            needed += int(size)
            if local_meta is not None:
                needed += int(local_meta[0])  # backup of overwritten
    if baseline_files:
        for rel in baseline_files:
            if rel in local_files and rel not in remote_files:
                needed += int(local_files[rel][0])  # backup of deleted
    return needed


def disk_space_check(folder: SyncFolder, local: dict, remote: dict,
                     baseline_files=None) -> dict:
    """{needed_bytes, free_bytes, ok} -- ok None when unknowable."""
    needed = estimate_sync_disk_need(local, remote, baseline_files)
    try:
        free = shutil.disk_usage(Path(folder.local_path)).free
    except OSError:
        free = None
    if needed is None or free is None:
        return {"needed_bytes": needed, "free_bytes": free, "ok": None}
    # Small margin for listings/logs/temp files next to the payload.
    margin = max(16 * 1024 * 1024, needed // 20)
    return {"needed_bytes": needed, "free_bytes": free,
            "ok": free >= needed + margin}


def _snapshot_hash(local: dict, remote: dict) -> str:
    payload = json.dumps({"local": local.get("files", {}),
                          "remote": remote.get("files", {}),
                          "remote_known": remote.get("known", False)},
                         sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _sync_state_file(paths: Paths, folder: SyncFolder) -> Path:
    core.validate_id(folder.id, "sync folder id")
    return paths.data_dir / "sync-state" / f"{folder.id}.json"


def _load_sync_state(paths: Paths, folder: SyncFolder) -> dict:
    f = _sync_state_file(paths, folder)
    if f.is_symlink() or not f.exists():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        core.quarantine_corrupt_file(f)
        return {}


def _save_sync_state(paths: Paths, folder: SyncFolder, state: dict) -> None:
    paths.ensure_private_dirs()
    dest = _sync_state_file(paths, folder)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.parent.is_symlink():
        raise OSError("refusing symlinked sync-state directory")
    core._atomic_write(dest, json.dumps(state, indent=2,
                                        ensure_ascii=False) + "\n", 0o600)


def detect_interrupted_sync(paths: Paths, folder: SyncFolder) -> dict | None:
    """In-progress marker left by a killed/crashed sync, or None."""
    marker = _load_sync_state(paths, folder).get("in_progress")
    return marker if isinstance(marker, dict) and marker else None


_CHANGE_RE = re.compile(
    r"(?:NOTICE|INFO)\s*:\s+(.+?):\s+"
    r"(Copied|Deleted|Moved|Updated|Renamed|Created|Removed)\b(.*)$")
#: Dry-run lines (audit 4): "f.txt: Skipped delete as --dry-run is
#: set (size 3)" -- the preview used to count these as "other", so a
#: preview deleting 6 files showed "0 deletions". With backup dirs
#: (always set by ZsSync) a deletion is "Skipped move into backup
#: dir", and the backup staging of an overwritten file is a plain
#: "Skipped move" next to its "Skipped copy" -- counting that as a
#: move/delete would double-count every overwrite.
_SKIPPED_RE = re.compile(
    r"(?:NOTICE|INFO)\s*:\s+(.+?):\s+Skipped\s+"
    r"(copy|delete|move|rename|update)\b(.*)$", re.IGNORECASE)


def _parse_changes(lines: list[str]) -> tuple[list[dict], dict]:
    changes, counts = [], {"copy": 0, "delete": 0, "update": 0,
                           "move": 0, "other": 0, "total": 0}
    for line in lines:
        match = _SKIPPED_RE.search(line)
        if match:
            verb = match.group(2).lower()
            rest = match.group(3) or ""
            if verb == "move" and "into backup dir" in rest:
                action = "delete"
            elif verb == "move":
                continue  # backup staging of an overwrite, not a change
            else:
                action = {"copy": "copy", "delete": "delete",
                          "rename": "move",
                          "update": "update"}[verb]
            changes.append({
                "action": action, "path": match.group(1).strip(),
                "detail": (f"Skipped {match.group(2)}" + rest).strip()})
            counts[action] += 1
            counts["total"] += 1
            continue
        match = _CHANGE_RE.search(line)
        if not match:
            continue
        verb = match.group(2).lower()
        rest = match.group(3) or ""
        if verb == "moved" and "into backup dir" in rest:
            action = "delete"
        elif verb == "moved":
            continue  # server-side backup staging, counted via copy/delete
        else:
            action = {"copied": "copy", "deleted": "delete",
                      "removed": "delete", "updated": "update",
                      "renamed": "move"}.get(verb, "other")
        changes.append({"action": action, "path": match.group(1).strip(),
                        "detail": (match.group(2) + rest).strip()})
        counts[action] += 1
        counts["total"] += 1
    return changes, counts


#: Error classes where automatic retry cannot help and must stop
#: until the user acts (audit 5).
NON_RETRYABLE_ERRORS = frozenset({
    "err_max_delete", "err_disk_full", "err_cloud_full",
    "err_token_expired", "err_auth_expired", "err_resync_needed",
    "err_filename_traps", "err_operation_busy", "err_preview_required",
    "err_first_sync_approval", "err_cache_dirty",
}) | frozenset(getattr(core, "NON_RETRYABLE_ERROR_KEYS", ()) or ())


def classify_sync_error(text: str) -> str:
    """Classify bisync output/log text into a bilingual error key.

    Audit 5: the bisync log file was never read, so max-delete, disk
    full, quota and token failures all surfaced as generic
    err_sync_failed and auto-retry never stopped. This extends
    core.classify_error with the exact bisync/provider wordings.
    """
    low = (text or "").lower()
    if "prior lock file found" in low or "lock file" in low \
            and "bisync" in low:
        return "err_operation_busy"
    if any(s in low for s in ("too many deletes", "max-delete",
                              "max delete", "all files were changed",
                              "safety abort")):
        return "err_max_delete"
    if any(s in low for s in ("no space left", "disk full",
                              "not enough space",
                              "file too big for remaining disk space",
                              "disk quota exceeded", "enospc")):
        return "err_disk_full"
    if any(s in low for s in ("quota", "storagequotaexceeded",
                              "insufficient storage", "storage full",
                              "account is full", "over quota",
                              "507 insufficient")):
        return "err_cloud_full"
    if any(s in low for s in ("invalid_grant", "token expired",
                              "token has been expired", "invalid_token",
                              "token revoked",
                              "oauth2: cannot fetch token")):
        return "err_token_expired"
    if any(s in low for s in ("unauthorized", "authentication failed",
                              "login failed", "invalid password",
                              "wrong password", "access denied",
                              "401 unauthorized", "403 forbidden")):
        return "err_auth_expired"
    if any(s in low for s in ("must run --resync",
                              "run bisync with --resync",
                              "resync is required", "--resync to recover",
                              "cannot find prior")):
        return "err_resync_needed"
    return core.classify_error(text)


def _bisync_log_path(paths: Paths, folder: SyncFolder) -> Path:
    return paths.log_dir / f"bisync-{folder.id}.log"


def _log_offset(path: Path) -> int:
    try:
        return path.stat().st_size if not path.is_symlink() else 0
    except OSError:
        return 0


def _read_log_since(path: Path, offset: int,
                    max_bytes: int = 2_000_000) -> str:
    """Log text written since offset (audit 4/5: counts + errors).

    Bisync writes everything to --log-file; stdout stays empty, which
    is why real-sync counts were 0 and errors unclassified. Bounded
    tail read; a rotated/truncated log restarts from the beginning.
    """
    if path.is_symlink():
        return ""
    try:
        size = path.stat().st_size
        start = offset if 0 <= offset <= size else 0
        start = max(start, size - max_bytes)
        with open(path, "rb") as fh:
            fh.seek(start)
            return fh.read(max_bytes).decode("utf-8", errors="replace")
    except OSError:
        return ""


def _pid_alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _proc_cmdline(pid) -> str:
    try:
        raw = Path(f"/proc/{int(pid)}/cmdline").read_bytes()
        return raw.replace(b"\x00", b" ").decode(
            "utf-8", errors="replace")
    except (OSError, ValueError):
        return ""


def _bisync_lock_files(workdir: Path) -> list[Path]:
    if workdir.is_symlink() or not workdir.is_dir():
        return []
    return sorted(p for p in workdir.glob("*.lck")
                  if p.is_file() and not p.is_symlink())


def recover_stale_bisync_lock(paths: Paths, folder: SyncFolder,
                              state: dict | None = None) -> dict:
    """Safe recovery from a bisync lock left by kill/power loss.

    Audit 3: the lock JSON names the rclone PID. If that PID is dead
    (or alive but provably not this bisync -- PID reuse), the lock is
    stale: quarantine it aside (never silently delete) so the
    recovery preview/sync can proceed. If the PID is a live bisync
    for this workdir, refuse: another sync really is running. An
    orphaned rclone whose ZsSync parent died (recorded in the
    in-progress marker) is terminated as a process group first.
    Caller must hold the folder operation lock.
    """
    workdir = paths.bisync_workdir / folder.id
    result = {"recovered": [], "active_pid": None,
              "orphan_terminated": False}
    state = state if state is not None else _load_sync_state(paths, folder)
    marker = state.get("in_progress") if isinstance(state, dict) else None
    # Orphan rclone: parent ZsSync died, child kept uploading while
    # the operation lock was already free again.
    if isinstance(marker, dict):
        parent_pid = marker.get("pid")
        child_pid = marker.get("rclone_pid")
        if child_pid and int(child_pid) != os.getpid() \
                and not _pid_alive(parent_pid) and _pid_alive(child_pid):
            cmdline = _proc_cmdline(child_pid)
            if "bisync" in cmdline and str(workdir) in cmdline:
                try:
                    os.killpg(os.getpgid(int(child_pid)), signal.SIGTERM)
                except (OSError, ValueError):
                    pass
                for _ in range(50):
                    if not _pid_alive(child_pid):
                        break
                    time.sleep(0.1)
                if _pid_alive(child_pid):
                    try:
                        os.killpg(os.getpgid(int(child_pid)),
                                  signal.SIGKILL)
                    except (OSError, ValueError):
                        pass
                result["orphan_terminated"] = True
    for lock in _bisync_lock_files(workdir):
        lock_pid = None
        try:
            data = json.loads(lock.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                lock_pid = data.get("PID")
        except (OSError, ValueError):
            data = None
        if lock_pid is not None and _pid_alive(lock_pid):
            cmdline = _proc_cmdline(lock_pid)
            if "bisync" in cmdline and str(workdir) in cmdline:
                result["active_pid"] = int(lock_pid)
                continue
            if not cmdline:
                # Cannot prove it is not our bisync: fail closed.
                result["active_pid"] = int(lock_pid)
                continue
            # PID reused by an unrelated process: lock is stale.
        stamp = _backup_stamp()
        quarantined = lock.with_name(f"{lock.name}.stale-{stamp}")
        try:
            os.replace(lock, quarantined)
            result["recovered"].append(quarantined.name)
            core.log_activity(paths, "sync_lock_recovered",
                              f"{folder.id}: {lock.name} -> "
                              f"{quarantined.name}", folder.account_id)
        except OSError:
            result["active_pid"] = int(lock_pid) if lock_pid else -1
    return result


_LIBC = None


def _preload_libc():
    """Load libc in the parent, never inside the forked child."""
    global _LIBC
    if _LIBC is None:
        try:
            import ctypes
            _LIBC = ctypes.CDLL("libc.so.6", use_errno=True)
        except Exception:
            _LIBC = False
    return _LIBC or None


def _pdeathsig_preexec() -> None:
    """Child dies with the parent (Linux PR_SET_PDEATHSIG).

    Audit 3: kill -9 on ZsSync must not leave an orphan rclone
    finishing an upload while the operation lock is free again.
    Runs in the forked child before exec; the getppid check closes
    the race where the parent died before prctl was set. Only the
    prctl call itself happens post-fork (libc is preloaded).
    """
    try:
        libc = _LIBC if _LIBC is not None else _preload_libc()
        if libc:
            PR_SET_PDEATHSIG = 1
            libc.prctl(PR_SET_PDEATHSIG, signal.SIGTERM, 0, 0, 0)
            if os.getppid() == 1:
                os.kill(os.getpid(), signal.SIGTERM)
    except Exception:
        pass


def _run_bisync_process(mgr: AccountManager, cmd: list[str],
                        timeout: float, on_pid=None):
    """Run bisync; real runs get their own process group + PDEATHSIG.

    Injected runners (tests) are used as-is. The real path spawns
    rclone in a new session so timeout/termination kills the whole
    group, and PR_SET_PDEATHSIG so a killed ZsSync cannot orphan it.
    """
    if getattr(mgr, "runner", None) is not core._default_runner:
        return mgr.runner(cmd, timeout=timeout)
    env = core.sanitized_rclone_env(None) \
        if hasattr(core, "sanitized_rclone_env") else None
    _preload_libc()
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, shell=False, env=env, start_new_session=True,
        preexec_fn=_pdeathsig_preexec)
    if on_pid is not None:
        try:
            on_pid(proc.pid)
        except Exception:
            logger.exception("recording rclone pid failed")
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        core.kill_process_group(proc)
        raise
    return core.Result(proc.returncode, stdout or "", stderr or "")


def _accounts_for(mgr: AccountManager, account: Account) -> list[Account]:
    store = getattr(mgr, "store", None)
    accounts = store.load() if store is not None else []
    if not any(a.id == account.id for a in accounts):
        accounts.append(account)
    return accounts



#: Audit 8: deletions are also guarded cumulatively across runs in
#: this window, so 40% + 50% in two automatic runs cannot slip past
#: the per-run --max-delete percentage.
DELETE_WINDOW_SECONDS = 24 * 3600


def _delete_history(state: dict, now: float) -> list[dict]:
    history = state.get("delete_history")
    if not isinstance(history, list):
        return []
    kept = []
    for entry in history:
        if isinstance(entry, dict) \
                and now - float(entry.get("ts") or 0) \
                <= DELETE_WINDOW_SECONDS:
            kept.append(entry)
    return kept


def cumulative_delete_check(state: dict, local: dict, remote: dict,
                            max_delete_percent: float,
                            now: float | None = None) -> dict:
    """Would this run's deletions, added to the last 24h, be mass?

    Estimated deletions come from the baseline file set recorded
    after the last successful sync: baseline files now missing on
    either side are about to be deleted on the other. Without a
    baseline (first sync) the preview gate already applies.
    """
    now = time.time() if now is None else now
    baseline = state.get("baseline_files")
    history = _delete_history(state, now)
    recent = sum(int(e.get("deleted") or 0) for e in history)
    result = {"recent_deleted": recent, "estimated_deleted": 0,
              "known": 0, "blocked": False, "window_hours": 24}
    if not isinstance(baseline, list) or not baseline:
        return result
    baseline_set = {str(p) for p in baseline}
    local_files = set(local.get("files", {}))
    missing_local = baseline_set - local_files
    missing_remote = set()
    if remote.get("known"):
        missing_remote = baseline_set - set(remote.get("files", {}))
    estimated = len(missing_local | missing_remote)
    known = max(len(baseline_set), len(local_files),
                int(remote.get("count") or 0), 1)
    result.update({"estimated_deleted": estimated, "known": known})
    if estimated > 0 and (recent + estimated) * 100.0 / known \
            > float(max_delete_percent):
        result["blocked"] = True
    return result


def _record_delete_history(state: dict, deleted: int, known: int,
                           now: float) -> None:
    history = _delete_history(state, now)
    if deleted > 0:
        history.append({"ts": now, "deleted": int(deleted),
                        "known": int(known)})
    state["delete_history"] = history


def find_open_files(folder: SyncFolder, proc_root: Path | str = "/proc",
                    max_fds: int = 20000) -> list[str]:
    """Relpaths open for writing by any process (best effort, /proc).

    Metadata only: fd symlinks + fdinfo flags, file contents are
    never read. Bounded so a busy system stays cheap. Used to warn
    before syncing a half-written file; advisory locks held without
    an open fd cannot be seen this way.
    """
    root = core.real_path(Path(folder.local_path))
    found: list[str] = []
    seen_fds = 0
    proc = Path(proc_root)
    try:
        pids = [p for p in proc.iterdir() if p.name.isdigit()]
    except OSError:
        return []
    for pid_dir in pids:
        fd_dir = pid_dir / "fd"
        try:
            fds = list(fd_dir.iterdir())
        except OSError:
            continue
        for fd in fds:
            seen_fds += 1
            if seen_fds > max_fds:
                return sorted(set(found))
            try:
                target = os.readlink(fd)
            except OSError:
                continue
            if target.endswith(" (deleted)"):
                target = target[:-len(" (deleted)")]
            if not target.startswith("/"):
                continue
            target_path = Path(target)
            if not core.is_within(target_path, root) or \
                    target_path == root:
                continue
            # fdinfo flags: low two bits are the access mode
            # (0=read, 1=write, 2=read/write).
            try:
                info = (pid_dir / "fdinfo" / fd.name).read_text(
                    encoding="utf-8", errors="replace")
            except OSError:
                continue
            flags = None
            for line in info.splitlines():
                if line.startswith("flags:"):
                    try:
                        flags = int(line.split(":", 1)[1].strip(), 8)
                    except ValueError:
                        flags = None
            if flags is not None and (flags & 0o3) in (1, 2):
                found.append(target_path.relative_to(root).as_posix())
    return sorted(set(found))


def local_fingerprint(folder: SyncFolder) -> str:
    """Metadata-only hash of the local folder (change detection)."""
    scan = scan_local_folder(folder)
    payload = json.dumps(scan.get("files", {}), sort_keys=True,
                         ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def last_local_fingerprint(paths: Paths, folder: SyncFolder) -> str | None:
    value = _load_sync_state(paths, folder).get("last_local_fingerprint")
    return value if isinstance(value, str) and value else None


def preview_sync(mgr: AccountManager, folder: SyncFolder,
                 account: Account, **kwargs) -> dict:
    with core.operation_lock(mgr.paths, f"sync-{folder.id}"):
        return _preview_sync_locked(mgr, folder, account, **kwargs)


def _preview_sync_locked(mgr: AccountManager, folder: SyncFolder,
                         account: Account, *,
                         checksum_compare: bool | None = None) -> dict:
    """Structured dry-run preview; approval binds to its token.

    Returns ok/success, the complete change list + counts (dry-run
    "Skipped delete/copy" lines counted for real, audit 4), filename
    issues on both sides (audit 16), open files, disk-space check
    (audit 19), stale-lock state (audit 3), recovery/resync flags
    and, only on success, a preview_token. The token is stored with
    a local+remote snapshot fingerprint: run_sync refuses it if
    anything changed meanwhile. The real bisync workdir is copied
    first (a dry-run in the original can corrupt its listings, and
    a stale .lck must not block the preview); first/recovery syncs
    preview --resync.
    """
    paths, settings = mgr.paths, mgr.settings
    lang = core.resolve_language(settings.language)
    if account.id != folder.account_id:
        raise ZsSyncError("err_account_not_found")
    validate_sync_folder(paths, _accounts_for(mgr, account), folder,
                         SyncFolderStore(paths).load())
    paths.ensure_private_dirs()
    write_excludes_file(paths, folder)
    local = scan_local_folder(folder, paths=paths)
    open_files = find_open_files(folder)
    for rel in open_files:
        local["issues"].append({"kind": "open-file", "path": rel,
                                "detail": "open for writing",
                                "blocking": False})
    remote = _remote_snapshot(mgr, folder, account)
    remote_issues = remote_name_issues(remote, local, folder)
    issues = local["issues"] + remote_issues
    interrupted = detect_interrupted_sync(paths, folder)
    empty_side = None
    if local["empty"] and remote.get("count"):
        empty_side = "local"
    elif remote.get("known") and remote.get("count") == 0 \
            and not local["empty"] and folder.first_sync_done:
        empty_side = "remote"
    recovery = bool(not folder.first_sync_done or folder.needs_resync
                    or interrupted or empty_side)
    real_workdir = paths.bisync_workdir / folder.id
    if real_workdir.is_symlink():
        raise ZsSyncError("err_sync_folder_symlink", path=str(real_workdir))
    resync = recovery or not real_workdir.is_dir()
    state_before = _load_sync_state(paths, folder)
    disk = disk_space_check(folder, local, remote,
                            state_before.get("baseline_files"))
    cumulative = cumulative_delete_check(
        state_before, local, remote,
        float(settings.max_delete_percent))
    stale_locks = [p.name for p in _bisync_lock_files(real_workdir)]
    blocking = [i for i in issues if i.get("blocking")]
    base = {
        "ok": False, "success": False, "lines": [], "changes": [],
        "counts": {"copy": 0, "delete": 0, "update": 0, "move": 0,
                   "other": 0, "total": 0},
        "issues": issues, "resync": resync,
        "recovery": recovery, "empty_side": empty_side,
        "interrupted": bool(interrupted),
        "local_count": local["count"], "remote_count": remote.get("count"),
        "truncated": local["truncated"], "preview_token": None,
        "error_key": None, "raw_tail": "",
        "open_files": open_files,
        "disk_needed_bytes": disk["needed_bytes"],
        "disk_free_bytes": disk["free_bytes"],
        "disk_ok": disk["ok"],
        "cumulative_delete": cumulative,
        "stale_lock_files": stale_locks,
        "checksum_compare": checksum_compare,
    }
    try:
        ensure_backup_root_safe(folder)
    except ZsSyncError as exc:
        base["error_key"] = exc.key
        base["raw_tail"] = str(exc.fmt.get("path") or "")
        return base
    if local["truncated"]:
        base["error_key"] = "err_preview_failed"
        base["raw_tail"] = sync_message(
            lang, "scan_truncated", count=local["count"])
        return base
    if blocking:
        base["error_key"] = "err_filename_traps"
        base["raw_tail"] = "; ".join(
            f"{i['path']} ({i['detail']})" for i in blocking[:20])
        return base
    if disk["ok"] is False:
        base["error_key"] = "err_disk_full"
        base["raw_tail"] = sync_message(
            lang, "disk_space_needed", needed=disk["needed_bytes"],
            free=disk["free_bytes"])
        return base
    tmp = tempfile.mkdtemp(prefix="zssync-preview-")
    try:
        temp_workdir = Path(tmp) / "workdir"
        if not resync and real_workdir.is_dir():
            shutil.copytree(real_workdir, temp_workdir)
            # A stale lock copied into the preview would block the
            # dry-run; the real lock is recovered at sync time.
            for lock in _bisync_lock_files(temp_workdir):
                lock.unlink(missing_ok=True)
        else:
            temp_workdir.mkdir(parents=True)
        cmd = build_bisync_command(
            mgr.rclone_bin(), paths, settings, folder, account,
            dry_run=True, resync=resync, workdir=temp_workdir,
            max_delete=100, backup_stamp=_backup_stamp(),
            checksum=checksum_compare)
        cmd = _without_log_file(cmd) + ["--verbose"]
        try:
            res = _run_bisync_process(mgr, cmd, timeout=600)
        except subprocess.TimeoutExpired:
            base["error_key"] = "err_preview_failed"
            base["raw_tail"] = "timeout"
            return base
        raw = _clean_output((res.stdout or "") + (res.stderr or ""))
        lines = [core.redact(ln.rstrip()) for ln in raw.splitlines()
                 if ln.strip()]
        changes, counts = _parse_changes(lines)
        base.update({"lines": lines, "changes": changes, "counts": counts,
                     "raw_tail": core.redact(raw[-2000:])})
        if res.returncode != 0:
            key = classify_sync_error(raw)
            base["error_key"] = key if key != "err_sync_failed" \
                else "err_preview_failed"
            return base
        fingerprint = _snapshot_hash(local, remote)
        issued = time.time()
        token = hashlib.sha256(json.dumps({
            "folder": folder.id, "account": account.id,
            "remote": folder.remote_path, "fingerprint": fingerprint,
            "changes": changes, "resync": resync,
            "checksum": checksum_compare,
            "excludes": effective_excludes(folder), "issued": issued,
        }, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()
        state = _load_sync_state(paths, folder)
        state["preview"] = {
            "token": token, "ok": True, "fingerprint": fingerprint,
            "resync": resync, "recovery": recovery,
            "delete_count": counts["delete"], "issued": issued,
            "checksum": checksum_compare,
            "expires": issued + 1800,
        }
        _save_sync_state(paths, folder, state)
        base.update({"ok": True, "success": True,
                     "preview_token": token, "fingerprint": fingerprint})
        return base
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _verify_preview(paths: Paths, folder: SyncFolder, token: str | None,
                    local: dict, remote: dict) -> dict:
    """Stored successful preview must match token + current snapshot."""
    record = _load_sync_state(paths, folder).get("preview")
    if not token or not isinstance(record, dict) or not record.get("ok") \
            or record.get("token") != token:
        raise ZsSyncError("err_preview_required")
    if float(record.get("expires") or 0) < time.time():
        raise ZsSyncError("err_preview_stale")
    if record.get("fingerprint") != _snapshot_hash(local, remote):
        raise ZsSyncError("err_preview_stale")
    return record


def _save_folder_state(paths: Paths, folder: SyncFolder) -> bool:
    """Persist sync outcome; a folder deleted meanwhile stays deleted.

    Returns False when the folder no longer exists in the store
    (removed during the sync) instead of resurrecting it.
    """
    store = SyncFolderStore(paths)
    with core.state_lock(paths, "sync-folders"):
        folders = store.load()
        for index, existing in enumerate(folders):
            if existing.id == folder.id:
                # Keep user-edited fields (excludes) from the newest
                # stored copy; only the outcome fields are ours.
                merged = SyncFolder.from_dict(existing.to_dict())
                merged.last_sync = folder.last_sync
                merged.last_result = folder.last_result
                merged.first_sync_done = folder.first_sync_done
                merged.needs_resync = folder.needs_resync
                folders[index] = merged
                store.save(folders)
                return True
    return False


def run_sync(mgr: AccountManager, folder: SyncFolder, account: Account,
             **kwargs) -> dict:
    with core.operation_lock(mgr.paths, f"sync-{folder.id}"):
        return _run_sync_locked(mgr, folder, account, **kwargs)


def _sync_failure_result(error_key: str, *, detail: str = "",
                         counts: dict | None = None,
                         delete_count: int = 0, **extra) -> dict:
    """Result dict for a sync refused before bisync even started."""
    result = {
        "ok": False, "success": False, "conflicts": [],
        "detail": detail, "error_key": error_key,
        "counts": counts or {"copy": 0, "delete": delete_count,
                             "update": 0, "move": 0, "other": 0,
                             "total": delete_count},
        "requires_preview": error_key in (
            "err_max_delete", "err_resync_needed", "err_preview_required",
            "err_first_sync_approval"),
        "requires_approval": error_key == "err_max_delete",
        "auto_retry": False, "stop_auto_retry": True,
        "empty_side": None, "interrupted_before": False,
        "open_files": [], "backup_stamp": None,
        "backup_prune": {"removed": [], "errors": []},
        "max_delete": None,
    }
    result.update(extra)
    return result


def _post_sync_missing(folder: SyncFolder, local_after: dict,
                       remote_after: dict) -> list[str]:
    """Files silently missing on one side after a "successful" sync.

    Audit 16: only name-collision/trap-shaped gaps are flagged (a
    file created by the user mid-sync is not a failure): a path
    present on one side whose normalised twin -- but not the exact
    name -- is present on the other, or a trap name that never
    landed. Excluded names are deliberate and ignored.
    """
    if not remote_after.get("known"):
        return []
    patterns = effective_excludes(folder)
    local_files = {r for r in local_after.get("files", {})
                   if not _is_excluded(r, patterns)}
    remote_files = {r for r in remote_after.get("files", {})
                    if not _is_excluded(r, patterns)}

    def key(rel: str) -> str:
        return "/".join(core.normalize_name_key(p) for p in rel.split("/"))

    local_keys = {key(r): r for r in local_files}
    remote_keys = {key(r): r for r in remote_files}
    missing = []
    for rel in sorted(remote_files - local_files):
        if key(rel) in local_keys or any(
                core.filename_trap(part) for part in rel.split("/")):
            missing.append(rel)
    for rel in sorted(local_files - remote_files):
        if key(rel) in remote_keys:
            missing.append(rel)
    return sorted(set(missing))


def _run_sync_locked(mgr: AccountManager, folder: SyncFolder,
                     account: Account, *,
                     approved: bool = False,
                     preview_token: str | None = None,
                     allow_mass_delete: bool = False,
                     automatic: bool = False,
                     allow_open_files: bool = False,
                     checksum_compare: bool | None = None) -> dict:
    """Run bisync with preview/approval, mass-delete and recovery gates.

    First sync, recovery (interrupted/needs-resync/empty side) and
    mass deletion beyond the proportional limit all require
    ``approved=True`` plus the ``preview_token`` of a successful,
    still-current preview. A plain ``approved=True`` is not enough.

    0.5.9 audit gates, all before bisync starts: remote trap/twin
    names (16), open files on manual sync (17), free-space
    pre-check (19), symlinked backup root (15), cumulative 24h
    mass-delete guard (8), auto-retry block after a non-retryable
    or partial failure (5), stale-lock recovery (3). Counts and
    error classification come from the bisync log file (4, 5).
    """
    paths, settings = mgr.paths, mgr.settings
    lang = core.resolve_language(settings.language)
    if account.id != folder.account_id:
        raise ZsSyncError("err_account_not_found")
    validate_sync_folder(paths, _accounts_for(mgr, account), folder,
                         SyncFolderStore(paths).load())
    paths.ensure_private_dirs()
    write_excludes_file(paths, folder)
    local = scan_local_folder(folder, paths=paths)
    if local["truncated"]:
        raise ZsSyncError(
            "err_preview_failed",
            detail=sync_message(lang, "scan_truncated",
                                count=local["count"]))
    remote = _remote_snapshot(mgr, folder, account)
    remote_issues = remote_name_issues(remote, local, folder)
    blocking = [i for i in local["issues"] + remote_issues
                if i.get("blocking")]
    if blocking:
        raise ZsSyncError(
            "err_filename_traps",
            detail="; ".join(f"{i['path']} ({i['detail']})"
                             for i in blocking[:10]))
    open_files = find_open_files(folder)
    if open_files and not automatic and not allow_open_files \
            and not (approved and preview_token):
        # Audit 17: warn first, never sync a half-written file on a
        # manual sync. Approving a preview that listed the open
        # file is the explicit override.
        raise ZsSyncError("warn_open_files",
                          files=", ".join(open_files[:10]))
    state_before = _load_sync_state(paths, folder)
    disk = disk_space_check(folder, local, remote,
                            state_before.get("baseline_files"))
    if disk["ok"] is False:
        raise ZsSyncError(
            "err_disk_full",
            detail=sync_message(lang, "disk_space_needed",
                                needed=disk["needed_bytes"],
                                free=disk["free_bytes"]))
    interrupted = detect_interrupted_sync(paths, folder)
    empty_side = None
    if folder.first_sync_done and local["empty"] and remote.get("count"):
        empty_side = "local"
    elif folder.first_sync_done and remote.get("known") \
            and remote.get("count") == 0 and not local["empty"]:
        empty_side = "remote"
    needs_preview = bool(not folder.first_sync_done or folder.needs_resync
                         or interrupted or empty_side)
    preview_record = None
    if needs_preview:
        if not approved or not preview_token:
            if not folder.first_sync_done:
                raise ZsSyncError("err_first_sync_approval")
            raise ZsSyncError("err_preview_required")
        preview_record = _verify_preview(paths, folder, preview_token,
                                         local, remote)
    elif approved and preview_token:
        preview_record = _verify_preview(paths, folder, preview_token,
                                         local, remote)
    if allow_mass_delete and preview_record is None:
        raise ZsSyncError("err_preview_required")
    # Audit 5: automatic retry stops after a non-retryable/partial
    # failure until a human runs an approved preview sync.
    auto_blocked = state_before.get("auto_blocked")
    if automatic and not approved and isinstance(auto_blocked, dict) \
            and auto_blocked.get("error_key"):
        return _sync_failure_result(
            str(auto_blocked["error_key"]),
            detail=str(auto_blocked.get("detail") or ""),
            empty_side=empty_side,
            interrupted_before=bool(interrupted),
            open_files=open_files)
    # Audit 8: cumulative mass-delete guard across runs (24h window).
    cumulative = cumulative_delete_check(
        state_before, local, remote,
        float(settings.max_delete_percent))
    if cumulative["blocked"] and not approved:
        total_deletes = cumulative["recent_deleted"] \
            + cumulative["estimated_deleted"]
        if automatic:
            state = _load_sync_state(paths, folder)
            state["auto_blocked"] = {
                "error_key": "err_max_delete", "ts": time.time(),
                "detail": f"cumulative {total_deletes} deletions "
                          f"in 24h"}
            _save_sync_state(paths, folder, state)
        return _sync_failure_result(
            "err_max_delete", delete_count=total_deletes,
            detail=f"cumulative deletions in 24h: {total_deletes} "
                   f"of {cumulative['known']} known files",
            empty_side=empty_side,
            interrupted_before=bool(interrupted),
            open_files=open_files, cumulative_delete=cumulative)
    resync = bool(not folder.first_sync_done or folder.needs_resync
                  or interrupted or empty_side
                  or (preview_record and preview_record.get("resync")))
    # bisync --max-delete is a percentage of known files.
    max_delete = int(float(settings.max_delete_percent))
    if preview_record is not None and approved:
        # Approving the preview approves exactly the deletions it showed,
        # even if they exceed the proportional guard.
        max_delete = 100
    workdir = paths.bisync_workdir / folder.id
    if workdir.is_symlink():
        raise ZsSyncError("err_sync_folder_symlink", path=str(workdir))
    workdir.mkdir(parents=True, exist_ok=True)
    stamp = _backup_stamp()
    ensure_backup_root_safe(folder, stamp)
    # Audit 3: recover a stale lock (dead PID / orphan rclone) or
    # refuse when a live bisync really holds it.
    lock_recovery = recover_stale_bisync_lock(paths, folder, state_before)
    if lock_recovery["active_pid"]:
        raise ZsSyncError("err_operation_busy")
    log_path = _bisync_log_path(paths, folder)
    core.rotate_log_file(log_path)
    log_offset = _log_offset(log_path)
    cmd = build_bisync_command(mgr.rclone_bin(), paths, settings, folder,
                               account, resync=resync, max_delete=max_delete,
                               backup_stamp=stamp,
                               checksum=checksum_compare)
    state = _load_sync_state(paths, folder)
    state["in_progress"] = {"started": time.time(), "pid": os.getpid(),
                            "resync": resync, "backup_stamp": stamp}
    _save_sync_state(paths, folder, state)

    def _record_child_pid(pid: int) -> None:
        current = _load_sync_state(paths, folder)
        marker = current.get("in_progress")
        if isinstance(marker, dict):
            marker["rclone_pid"] = int(pid)
            current["in_progress"] = marker
            _save_sync_state(paths, folder, current)

    try:
        res = _run_bisync_process(mgr, cmd, timeout=3600,
                                  on_pid=_record_child_pid)
    except subprocess.TimeoutExpired:
        # State is uncertain: keep the marker, demand preview recovery,
        # and stop automatic retry (audit 5).
        folder.last_result = "error"
        folder.needs_resync = True
        _save_folder_state(paths, folder)
        state = _load_sync_state(paths, folder)
        state["auto_blocked"] = {"error_key": "err_sync_failed",
                                 "ts": time.time(),
                                 "detail": "timeout"}
        _save_sync_state(paths, folder, state)
        raise ZsSyncError("err_sync_failed", detail="timeout")
    # Audit 4/5: counts and errors live in the bisync log file.
    log_text = _read_log_since(log_path, log_offset)
    raw = _clean_output(log_text + "\n" + (res.stdout or "")
                        + (res.stderr or ""))
    detail = core.redact(raw[-2000:])
    _changes, counts = _parse_changes(
        [ln for ln in raw.splitlines() if ln.strip()])
    conflicts = [c["relpath"] for c in find_conflicts([folder], paths=paths)]
    folder.last_sync = time.time()
    error_key = None
    missing_after: list[str] = []
    if res.returncode == 0:
        # Audit 16: never report success with silent missing files.
        local_after = scan_local_folder(folder, paths=paths)
        remote_after = _remote_snapshot(mgr, folder, account)
        missing_after = _post_sync_missing(folder, local_after,
                                           remote_after)
        if missing_after:
            error_key = "err_filename_traps"
            detail = sync_message(lang, "post_sync_missing",
                                  files=", ".join(missing_after[:10]))
            folder.last_result = "error"
            folder.needs_resync = True
        else:
            folder.first_sync_done = True
            folder.needs_resync = False
            folder.last_result = "conflict" if conflicts else "ok"
    else:
        folder.last_result = "error"
        error_key = classify_sync_error(raw)
        # Audit 5: a partial failure (anything already changed, or an
        # unclassified failure) must go through preview next time --
        # never continue deletions blind. Non-retryable classes also
        # stop automatic retry below.
        if error_key == "err_resync_needed" or counts["total"] > 0 \
                or error_key == "err_sync_failed":
            folder.needs_resync = True
    success = res.returncode == 0 and not missing_after
    _save_folder_state(paths, folder)
    state = _load_sync_state(paths, folder)
    state.pop("in_progress", None)
    state.pop("preview", None)
    now = time.time()
    known = max(local["count"], int(remote.get("count") or 0),
                counts["delete"], 1)
    if approved and success:
        # Approved deletions reset the cumulative window (audit 8).
        state["delete_history"] = []
    else:
        _record_delete_history(state, counts["delete"], known, now)
    if success:
        state.pop("auto_blocked", None)
        try:
            state["last_local_fingerprint"] = local_fingerprint(folder)
        except Exception:
            pass
        # Baseline for cumulative-delete + disk estimates: union of
        # both sides after the sync (capped like the scan).
        patterns = effective_excludes(folder)
        baseline = {r for r in local_after.get("files", {})
                    if not _is_excluded(r, patterns)}
        if remote_after.get("known"):
            baseline |= {r for r in remote_after.get("files", {})
                         if not _is_excluded(r, patterns)}
        if len(baseline) <= 50000:
            state["baseline_files"] = sorted(baseline)
        state["baseline_count"] = len(baseline)
    elif error_key in NON_RETRYABLE_ERRORS or counts["total"] > 0 \
            or error_key == "err_sync_failed":
        state["auto_blocked"] = {"error_key": error_key or "err_sync_failed",
                                 "ts": now, "detail": detail[-300:]}
    _save_sync_state(paths, folder, state)
    _record_conflicts(paths, folder, conflicts)
    prune_result = prune_backups(paths, folder, settings) \
        if success else {"removed": [], "errors": []}
    core.log_activity(paths, "sync",
                      f"{folder.local_path} -> {folder.last_result}"
                      + (f" ({len(conflicts)} conflicts)" if conflicts else ""),
                      account.id)
    if conflicts and success:
        notify(settings, core.tr(lang, "notify_conflict_title"),
               core.tr(lang, "notify_conflict_body", count=len(conflicts)),
               runner=mgr.runner, which=mgr.which)
    elif not success:
        key = error_key or "err_sync_failed"
        try:
            body = core.tr(lang, key, detail=detail[-300:],
                           count=counts["delete"])
        except Exception:
            body = core.tr(lang, "err_sync_failed", detail=detail[-300:])
        notify(settings, core.tr(lang, "notify_error_title"), body,
               runner=mgr.runner, which=mgr.which)
    auto_retry = bool(not success and error_key == "err_network"
                      and counts["total"] == 0)
    return {"ok": success, "success": success,
            "conflicts": conflicts, "detail": detail,
            "error_key": error_key, "counts": counts,
            "requires_preview": error_key in (
                "err_max_delete", "err_resync_needed",
                "err_filename_traps") or bool(missing_after),
            "requires_approval": error_key == "err_max_delete",
            "auto_retry": auto_retry,
            "stop_auto_retry": bool(not success and not auto_retry),
            "empty_side": empty_side,
            "interrupted_before": bool(interrupted),
            "open_files": open_files,
            "issues": local["issues"] + remote_issues,
            "missing_after": missing_after,
            "lock_recovered": lock_recovery["recovered"],
            "orphan_terminated": lock_recovery["orphan_terminated"],
            "cumulative_delete": cumulative,
            "disk_needed_bytes": disk["needed_bytes"],
            "disk_free_bytes": disk["free_bytes"],
            "truncated": local["truncated"],
            "backup_stamp": stamp, "backup_prune": prune_result,
            "max_delete": max_delete}


_CONFLICT_RE = re.compile(r"^(.+)\.zssync-conflict(\d+)$")
_LEGACY_CONFLICT_RE = re.compile(r"^(.+)\.conflict(\d+)$")


def _conflicts_file(paths: Paths) -> Path:
    return paths.data_dir / "known-conflicts.json"


def _record_conflicts(paths: Paths, folder: SyncFolder,
                      relpaths: list[str]) -> None:
    try:
        with core.state_lock(paths, "conflicts"):
            _record_conflicts_locked(paths, folder, relpaths)
    except (OSError, ValueError, ZsSyncError):
        pass


def _record_conflicts_locked(paths: Paths, folder: SyncFolder,
                             relpaths: list[str]) -> None:
    try:
        data = {}
        f = _conflicts_file(paths)
        if f.exists() and not f.is_symlink():
            loaded = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                data = loaded
        data[folder.id] = sorted(set(relpaths))
        paths.ensure_private_dirs()
        core._atomic_write(f, json.dumps(data, indent=2,
                                         ensure_ascii=False) + "\n", 0o600)
    except (OSError, ValueError):
        pass


def _known_conflicts(paths: Paths | None, folder_id: str) -> set[str]:
    if paths is None:
        return set()
    try:
        f = _conflicts_file(paths)
        if f.is_symlink() or not f.exists():
            return set()
        data = json.loads(f.read_text(encoding="utf-8"))
        values = data.get(folder_id, []) if isinstance(data, dict) else []
        return {str(v) for v in values if isinstance(v, str)}
    except (OSError, ValueError):
        return set()


def find_conflicts(folders: list[SyncFolder], paths: Paths | None = None,
                   max_entries: int = 20000,
                   max_depth: int = 32) -> list[dict]:
    """Bisync conflict copies, bounded and symlink-free.

    New copies use the distinct .zssync-conflict<N> suffix. Legacy
    .conflict<N> files count only when recorded after a sync or when
    the original also exists, so a user's own report.conflict1 does
    not become an eternal conflict. The scan stops at max_entries.
    """
    found = []
    for folder in folders:
        root = Path(folder.local_path)
        if root.is_symlink() or not root.is_dir():
            continue
        known = _known_conflicts(paths, folder.id)
        patterns = effective_excludes(folder)
        seen = 0
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            rel_dir = Path(dirpath).relative_to(root).as_posix()
            if rel_dir == ".":
                rel_dir = ""
            depth = 0 if not rel_dir else rel_dir.count("/") + 1
            dirnames[:] = [
                d for d in sorted(dirnames)
                if depth < max_depth
                and not os.path.islink(os.path.join(dirpath, d))
                and not _is_excluded(f"{rel_dir}/{d}".strip("/"), patterns)]
            for name in sorted(filenames):
                seen += 1
                if seen > max_entries:
                    break
                match = _CONFLICT_RE.match(name)
                legacy = False
                if not match:
                    match = _LEGACY_CONFLICT_RE.match(name)
                    legacy = True
                if not match:
                    continue
                conflict_copy = Path(dirpath) / name
                if conflict_copy.is_symlink():
                    continue
                original = Path(dirpath) / match.group(1)
                relpath = conflict_copy.relative_to(root).as_posix()
                if legacy and relpath not in known \
                        and not original.exists():
                    continue
                found.append({
                    "folder_id": folder.id,
                    "original": str(original),
                    "conflict_copy": str(conflict_copy),
                    "relpath": relpath,
                })
            if seen > max_entries:
                break
    return sorted(found, key=lambda c: (c["folder_id"], c["relpath"]))

def _unique_backup_dir(paths: Paths, kind: str) -> Path:
    if paths.backup_root.is_symlink() \
            or (paths.backup_root / kind).is_symlink():
        raise ZsSyncError("err_sync_folder_symlink",
                          path=str(paths.backup_root))
    stamp = time.strftime("%Y%m%d-%H%M%S")
    base = paths.backup_root / kind / f"{stamp}-{int(time.time() * 1000) % 1000:03d}"
    candidate, counter = base, 2
    while candidate.exists():
        candidate = Path(f"{base}-{counter}")
        counter += 1
    candidate.mkdir(parents=True)
    try:
        os.chmod(paths.backup_root, 0o700)
    except OSError:
        pass
    return candidate


def resolve_conflict(paths: Paths, conflict: dict, keep: str,
                     folders: list[SyncFolder] | None = None) -> Path:
    folder_id = str(conflict.get("folder_id") or "")
    if folder_id:
        with core.operation_lock(paths, f"sync-{folder_id}"):
            return _resolve_conflict_locked(paths, conflict, keep, folders)
    return _resolve_conflict_locked(paths, conflict, keep, folders)


def _resolve_conflict_locked(paths: Paths, conflict: dict, keep: str,
                             folders: list[SyncFolder] | None = None) -> Path:
    """Keep one version; the loser moves to backup, never deleted.

    The conflict dict is validated: copy and original must be siblings,
    the copy name must carry the conflict suffix, neither may be a
    symlink, and (when folders are given) both must live inside one of
    those sync folders -- a tampered dict cannot move arbitrary files.
    """
    if keep not in ("original", "conflict"):
        raise ValueError("keep must be 'original' or 'conflict'")
    original = Path(conflict["original"])
    conflict_copy = Path(conflict["conflict_copy"])
    match = _CONFLICT_RE.match(conflict_copy.name) \
        or _LEGACY_CONFLICT_RE.match(conflict_copy.name)
    if not match or match.group(1) != original.name \
            or conflict_copy.parent != original.parent:
        raise ZsSyncError("err_unknown_path", path=str(conflict_copy))
    if conflict_copy.is_symlink() or original.is_symlink() \
            or conflict_copy.parent.is_symlink():
        raise ZsSyncError("err_sync_folder_symlink",
                          path=str(conflict_copy))
    if folders is not None and not any(
            core.is_within(conflict_copy, Path(f.local_path))
            for f in folders):
        raise ZsSyncError("err_unknown_path", path=str(conflict_copy))
    if not conflict_copy.is_file():
        raise ZsSyncError("err_unknown_path", path=str(conflict_copy))
    if keep == "original" and not original.exists():
        raise ZsSyncError("err_unknown_path", path=str(original))
    backup_dir = _unique_backup_dir(paths, "conflicts")
    if keep == "conflict":
        if original.exists():
            shutil.move(str(original), str(backup_dir / original.name))
        shutil.move(str(conflict_copy), str(original))
        loser = backup_dir / original.name
    else:
        shutil.move(str(conflict_copy), str(backup_dir / conflict_copy.name))
        loser = backup_dir / conflict_copy.name
    # Drop it from the known-conflict registry if present.
    folder_id = conflict.get("folder_id")
    if folder_id:
        known = _known_conflicts(paths, str(folder_id))
        relpath = conflict.get("relpath")
        if relpath in known:
            known.discard(relpath)
            folder_stub = SyncFolder(
                id=str(folder_id), local_path=str(original.parent),
                account_id="x", remote_path="x")
            _record_conflicts(paths, folder_stub, sorted(known))
    core.log_activity(paths, "conflict_resolved",
                      f"kept {keep}: {original} (loser: {loser})")
    return original


def list_backups(paths: Paths, folder: SyncFolder,
                 max_entries: int = 20000) -> list[dict]:
    """Backup files across versions (newest version last per relpath).

    Each item carries relpath, version stamp ("legacy" for 0.5.0
    unversioned backups), size and mtime. Symlinks are skipped.
    """
    root = local_backup_dir(folder)
    items = []
    if root.is_symlink() or not root.is_dir():
        return items
    version_dirs = [(v.name, v) for v in _backup_versions(folder)]
    version_dirs.append(("legacy", root))
    seen = 0
    for version, base in version_dirs:
        for dirpath, dirnames, filenames in os.walk(base, followlinks=False):
            if version == "legacy":
                # Version subdirs are listed under their own stamp.
                dirnames[:] = [d for d in dirnames
                               if not re.match(r"^\d{8}-\d{6}", d)
                               and not os.path.islink(
                                   os.path.join(dirpath, d))]
            else:
                dirnames[:] = [d for d in dirnames
                               if not os.path.islink(
                                   os.path.join(dirpath, d))]
            for name in sorted(filenames):
                seen += 1
                if seen > max_entries:
                    break
                file_path = Path(dirpath) / name
                if file_path.is_symlink():
                    continue
                try:
                    stat = file_path.stat()
                except OSError:
                    continue
                items.append({
                    "relpath": file_path.relative_to(base).as_posix(),
                    "version": version,
                    "size": stat.st_size, "mtime": stat.st_mtime})
    return sorted(items, key=lambda i: (i["relpath"], i["version"]))


def restore_backup(paths: Paths, folder: SyncFolder, relpath: str,
                   version: str | None = None) -> Path:
    with core.operation_lock(paths, f"sync-{folder.id}"):
        return _restore_backup_locked(paths, folder, relpath, version)


def _restore_backup_locked(paths: Paths, folder: SyncFolder, relpath: str,
                           version: str | None = None) -> Path:
    """Copy a backup back; an existing file is moved to backup first.

    Without ``version`` the newest version holding the file wins.
    Symlink sources/destinations are refused.
    """
    rel = validate_relpath(relpath)
    if not rel:
        raise ZsSyncError("err_unknown_path", path=str(relpath))
    root = local_backup_dir(folder)
    if root.is_symlink():
        raise ZsSyncError("err_sync_folder_symlink", path=str(root))
    candidates: list[Path] = []
    if version:
        if version == "legacy":
            candidates = [root]
        elif re.match(r"^\d{8}-\d{6}(-\d{3})?$", version):
            candidates = [root / version]
        else:
            raise ValueError("invalid backup version")
    else:
        candidates = list(reversed(_backup_versions(folder))) + [root]
    source = None
    for base in candidates:
        try:
            candidate = _safe_join(base, rel)
        except ValueError:
            continue
        if candidate.is_file() and not candidate.is_symlink():
            source = candidate
            break
    if source is None:
        raise ZsSyncError("err_unknown_path", path=str(root / rel))
    if Path(folder.local_path).is_symlink():
        raise ZsSyncError("err_sync_folder_symlink",
                          path=str(folder.local_path))
    dest = _safe_join(Path(folder.local_path), rel)
    if dest.is_symlink():
        raise ZsSyncError("err_sync_folder_symlink", path=str(dest))
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.parent.is_symlink():
        raise ZsSyncError("err_sync_folder_symlink", path=str(dest.parent))
    if dest.exists():
        backup_dir = _unique_backup_dir(paths, "restore")
        kept = _safe_join(backup_dir, rel)
        kept.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(dest), str(kept))
    shutil.copy2(source, dest)
    core.log_activity(paths, "backup_restored", f"{rel} -> {dest}",
                      folder.account_id)
    return dest


def _load_shared(paths: Paths) -> dict[str, list[str]]:
    f = paths.shared_file
    if f.is_symlink() or not f.exists():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        core.quarantine_corrupt_file(f)
        data = {}
        try:
            for obj in core.salvage_json_objects(
                    f.read_text(encoding="utf-8", errors="replace")):
                if isinstance(obj.get("shared"), dict):
                    data = obj
        except OSError:
            pass
        if not data:
            return {}
    shared = data.get("shared", data) if isinstance(data, dict) else {}
    result: dict[str, list[str]] = {}
    if isinstance(shared, dict):
        for account_id, values in shared.items():
            try:
                core.validate_id(str(account_id), "account id")
            except ValueError:
                continue
            if not isinstance(values, list):
                continue
            kept = []
            for value in values:
                try:
                    rel = validate_relpath(str(value))
                except ValueError:
                    continue
                if rel not in kept:
                    kept.append(rel)
            result[str(account_id)] = kept
    return result


def mark_shared(paths: Paths, account_id: str, relpath: str) -> None:
    core.validate_id(account_id, "account id")
    rel = validate_relpath(relpath)
    with core.state_lock(paths, "shared"):
        _mark_shared_locked(paths, account_id, rel, True)


def unmark_shared(paths: Paths, account_id: str, relpath: str) -> None:
    core.validate_id(account_id, "account id")
    rel = validate_relpath(relpath)
    with core.state_lock(paths, "shared"):
        _mark_shared_locked(paths, account_id, rel, False)


def _mark_shared_locked(paths: Paths, account_id: str, rel: str,
                        shared_flag: bool) -> None:
    shared = _load_shared(paths)
    current = shared.setdefault(account_id, [])
    if shared_flag and rel not in current:
        current.append(rel)
        current.sort()
    elif not shared_flag:
        shared[account_id] = [p for p in current if p != rel]
    paths.ensure_private_dirs()
    core._atomic_write(paths.shared_file,
                       json.dumps({"shared": shared}, indent=2,
                                  ensure_ascii=False) + "\n", 0o600)


def shared_paths(paths: Paths, account_id: str) -> set[str]:
    return set(_load_shared(paths).get(account_id, []))


def notify(settings: Settings, title: str, body: str, *, runner=None,
           which=None, icon=None) -> bool:
    """Desktop notification with ZsSync's own icon.

    Title/body are secret-redacted first. The icon is ZsSync's PNG
    (item 15: without --icon the desktop showed a generic lightbulb).
    """
    if not settings.notifications:
        return False
    which = which or core.find_binary
    notify_send = which("notify-send")
    if not notify_send:
        return False
    runner = runner or core._default_runner
    icon_path = icon or core.find_app_icon()
    cmd = [notify_send, "--app-name=ZsSync"]
    if icon_path:
        cmd.append(f"--icon={icon_path}")
    cmd += [core.redact(str(title)), core.redact(str(body))]
    try:
        res = runner(cmd, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return res.returncode == 0


def _confirm_dialog(lang: str, message_key: str, file_paths, *,
                    runner=None, which=None,
                    environ=None) -> bool | None:
    """Yes/no dialog (zenity/kdialog). True/False if shown, None if
    no dialog tool/display is available, False on dialog error."""
    environ = os.environ if environ is None else environ
    if not (environ.get("DISPLAY") or environ.get("WAYLAND_DISPLAY")):
        return None
    which = which or core.find_binary
    shown = ", ".join(str(p) for p in file_paths)
    text = core.tr(lang, message_key, path=shown)
    zenity = which("zenity")
    kdialog = None if zenity else which("kdialog")
    if zenity:
        cmd = [zenity, "--question", "--title=ZsSync",
               f"--text={text}", "--default-cancel"]
    elif kdialog:
        cmd = [kdialog, "--title", "ZsSync", "--yesno", text]
    else:
        return None
    runner = runner or core._default_runner
    try:
        res = runner(cmd, timeout=300)
    except (OSError, subprocess.TimeoutExpired):
        logger.exception("confirmation dialog failed")
        return False
    return res.returncode == 0


def confirm_public_share(lang: str, file_paths, *, runner=None,
                         which=None, environ=None) -> bool | None:
    """Confirmation dialog before a headless (Nemo) share creates a
    public link. True/False when shown, None when no dialog tool is
    available -- audit 25: callers must treat None as refusal, never
    as consent. A dialog that fails to run is "no"."""
    return _confirm_dialog(lang, "share_public_confirm", file_paths,
                           runner=runner, which=which, environ=environ)


def confirm_unshare(lang: str, file_paths, *, runner=None,
                    which=None, environ=None) -> bool | None:
    """Confirmation dialog before CLI unshare revokes a public link
    (audit 25: unshare asked nothing before). Same None = refusal."""
    return _confirm_dialog(lang, "unshare_confirm", file_paths,
                           runner=runner, which=which, environ=environ)


def copy_to_clipboard(text: str, *, runner=None, which=None,
                      environ=None) -> bool:
    """Best-effort clipboard copy for the headless share action.

    The URL goes on stdin, never argv. wl-copy on Wayland, else
    xclip/xsel on X11. False when no tool exists -- the caller says
    so honestly instead of claiming the link was copied.
    """
    environ = os.environ if environ is None else environ
    which = which or core.find_binary
    candidates = []
    if environ.get("WAYLAND_DISPLAY"):
        candidates.append(("wl-copy", []))
    candidates += [("xclip", ["-selection", "clipboard"]),
                   ("xsel", ["--clipboard", "--input"]),
                   ("wl-copy", [])]
    runner = runner or core._default_runner
    for name, args in candidates:
        tool = which(name)
        if not tool:
            continue
        try:
            res = runner([tool] + args, input_text=str(text), timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            continue
        if res.returncode == 0:
            return True
    return False


def notify_share_created(settings: Settings, lang: str, copied: bool,
                         *, runner=None, which=None) -> bool:
    """Public-link warning notification with the revoke path.

    The URL itself is deliberately not in the notification (it would
    sit in the notification history); it is on the clipboard and on
    stdout for terminal use.
    """
    body_key = "share_copied_notify" if copied else "share_not_copied_notify"
    return notify(settings, core.tr(lang, "share_notify_title"),
                  core.tr(lang, body_key), runner=runner, which=which)


def account_for_path(accounts: list[Account],
                     path) -> tuple[Account, str] | None:
    """(account, relpath) for a path inside an account mount, else None.

    Realpath-based: a symlink inside the mount pointing outside does
    not resolve to an account path.
    """
    target = core.real_path(path)
    best = None
    for account in accounts:
        mount = core.real_path(account.mount_path)
        if core.is_within(target, mount):
            rel = target.relative_to(mount).as_posix()
            if rel == ".":
                rel = ""
            if best is None or len(str(mount)) > len(str(best[0].mount_path)):
                best = (account, rel)
    return best


def cli_action(action: str, file_paths, paths: Paths, settings: Settings,
               *, runner=None, popen=None, which=None,
               environ=None) -> list[str]:
    """Headless pin/free/sync/share for Nemo actions and the CLI.

    Returns human-readable messages (the share URL is its own line).
    Unknown paths produce a message; operational failures raise
    ZsSyncError so the CLI can exit non-zero.

    Audit 25: share/unshare require an explicit confirmation dialog
    here, inside the action itself -- without zenity/kdialog (or a
    display) the action is refused, no public link is created and
    no link is revoked. An injected runner is the caller's dialog
    channel (tests), so the display check is the caller's then.
    """
    if action not in _NEMO_ACTIONS + ("unshare",):
        raise ZsSyncError("err_unknown_action", action=str(action))
    lang = core.resolve_language(settings.language)
    if action in ("share", "unshare"):
        dialog_env = environ
        if dialog_env is None and runner is not None:
            dialog_env = {"DISPLAY": ":0"}
        confirm = confirm_public_share if action == "share" \
            else confirm_unshare
        confirmed = confirm(lang, file_paths, runner=runner,
                            which=which, environ=dialog_env)
        if confirmed is not True:
            if action == "share":
                raise ZsSyncError(
                    "share_cancelled",
                    detail=sync_message(lang, "share_no_dialog")
                    if confirmed is None else "")
            raise ZsSyncError("unshare_cancelled")
    mgr = AccountManager(paths, settings, runner=runner, popen=popen,
                         which=which)
    accounts = mgr.accounts()
    folders = SyncFolderStore(paths).list()
    messages: list[str] = []
    for raw_path in file_paths:
        path = Path(raw_path).expanduser()
        if action == "sync":
            folder = next((f for f in folders
                           if core.is_within(path, Path(f.local_path))),
                          None)
            if folder is not None:
                account = next((a for a in accounts
                                if a.id == folder.account_id), None)
                if account is None:
                    raise ZsSyncError("err_account_not_found")
                result = run_sync(mgr, folder, account, approved=False)
                if not result["ok"]:
                    raise ZsSyncError(
                        result.get("error_key") or "err_sync_failed",
                        detail=result["detail"][-300:],
                        count=result.get("counts", {}).get("delete", 0))
                messages.append(core.tr(lang, "state_syncing") + " "
                                + folder.local_path)
                try:
                    if mgr.is_mounted_account(account):
                        apply_emblems(paths, account, runner=runner,
                                      which=which)
                except Exception:
                    logger.exception("emblem refresh after sync failed")
                continue
            if account_for_path(accounts, path) is not None:
                messages.append(core.tr(lang, "info_sync_folder_only"))
            else:
                messages.append(core.tr(lang, "err_unknown_path",
                                        path=str(path)))
            continue
        found = account_for_path(accounts, path)
        if found is None or (not found[1] and action != "unshare"):
            messages.append(core.tr(lang, "err_unknown_path", path=str(path)))
            continue
        account, rel = found
        if action == "pin":
            pin_path(mgr, account, rel)
            state = PinStore(paths).pin_state(account.id, rel)
            if state == "complete":
                messages.append(core.tr(lang, "pin_done", path=str(path)))
            elif state == "missing":
                messages.append(core.tr(lang, "pin_state_missing",
                                        path=str(path)))
            else:
                messages.append(core.tr(lang, "pin_state_partial",
                                        path=str(path)))
        elif action == "free":
            result = free_space(mgr, account, rel)
            if result.get("cache_pending_mount"):
                messages.append(core.tr(lang, "free_cache_pending",
                                        path=str(path)))
            else:
                messages.append(core.tr(lang, "free_done", path=str(path)))
        elif action == "share":
            # Confirmation above was for a public link specifically.
            url = mgr.share_link(account, rel, mode="public_view",
                                 root_confirmed=bool(not rel))
            mark_shared(paths, account.id, rel)
            messages.append(core.tr(lang, "share_public_warning"))
            messages.append(url)
        elif action == "unshare":
            mgr.revoke_share_link(account, rel)
            unmark_shared(paths, account.id, rel)
            messages.append(core.tr(lang, "unshare_done", path=str(path)))
        # Emblems reflect the new pin/shared state right away (only
        # while mounted; metadata only, never a download).
        try:
            if mgr.is_mounted_account(account):
                apply_emblems(paths, account, runner=runner, which=which)
        except Exception:
            logger.exception("emblem refresh after CLI action failed")
    return messages
