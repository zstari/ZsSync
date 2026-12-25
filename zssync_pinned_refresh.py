#!/usr/bin/env python3
"""ZsSync 0.6.0: automatic refresh of pinned (offline) copies.

Backend only -- no scheduling and no settings switch here. The main
agent decides how often :func:`refresh_pinned` runs (intended to ride
on the existing cloud-change check) and whether it is enabled.

Safety rules, in order of importance:

- A pinned copy that no longer matches its manifest (locally edited,
  partial, legacy without a manifest, or a symlink) is NEVER
  overwritten. It is reported as a conflict and left exactly as is.
- A pin whose cloud original disappeared keeps its local copy and
  its pin record; it is reported as ``cloud_deleted``, never freed.
- Downloads go to a private temporary directory inside the pinned
  store (same filesystem), are verified (size, and sha256 where the
  cloud listing provides one), and only then swapped into place.
  A failed download therefore never damages the previous copy.
- Change detection is metadata-only (``rclone lsjson --stat``, plus
  ``--recursive --files-only`` for folder pins): nothing is
  downloaded unless size / ModTime / hash say the cloud changed, or
  the local copy is missing entirely.
- The space limit counts pinned copies and the VFS cache together
  against ``settings.cache_max_gb`` (the limit value comes from
  ``zssync_sync.storage_report``; the byte totals are counted
  globally across accounts so another account cannot push the total
  over the limit unnoticed). An update that would end over the
  limit is skipped, not downloaded. Dirty (un-uploaded) cache files
  are counted as occupied space but are never touched, moved or
  deleted by this module.
- One item failing (network, rclone, disk) never aborts the round:
  it lands in ``errors`` and the remaining pins are still checked.

New activity kinds for the integration step: ``pin_refreshed``,
``pin_conflict``, ``pin_cloud_deleted`` (detail = cloud-relative
path, like the existing ``pinned``/``freed`` entries).
"""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import zssync_core as core
import zssync_sync as sync
from zssync_accounts import account_target
from zssync_core import Settings

logger = logging.getLogger("zssync")

#: Activity kinds written by this module (new in 0.6.0).
ACTIVITY_KINDS = ("pin_refreshed", "pin_conflict", "pin_cloud_deleted")

#: Bilingual messages owned by this module. The integration step may
#: mirror these into core.STRINGS so the GUI can resolve them; the
#: ``errors`` entries already carry both languages.
PINNED_REFRESH_MESSAGES: dict[str, dict[str, str]] = {
    "refreshed": {
        "hu": "A kitűzött másolat frissült a felhőből: {path}",
        "en": "The pinned copy was refreshed from the cloud: {path}"},
    "unchanged": {
        "hu": "A kitűzött másolat változatlan: {path}",
        "en": "The pinned copy is unchanged: {path}"},
    "conflict": {
        "hu": "A kitűzött másolat helyben módosult, ezért nem írtam "
              "felül a felhőbeli változattal: {path}. Ellenőrizd a "
              "helyi példányt; ha már nem kell, szüntesd meg a "
              "kitűzést, majd tűzd ki újra.",
        "en": "The pinned copy was changed on this computer, so I "
              "did not overwrite it with the cloud version: {path}. "
              "Check the local copy; if you no longer need it, "
              "unpin it and pin it again."},
    "cloud_deleted": {
        "hu": "A kitűzött elem már nincs meg a felhőben, a helyi "
              "másolatot megtartottam: {path}",
        "en": "The pinned item no longer exists in the cloud; I "
              "kept the local copy: {path}"},
    "skipped_limit": {
        "hu": "A kitűzött másolat frissítése túllépné a beállított "
              "helykorlátot (kitűzött + gyorsítótár), ezért "
              "kihagytam: {path}",
        "en": "Refreshing the pinned copy would exceed the space "
              "limit (pinned + cache), so I skipped it: {path}"},
    "error": {
        "hu": "A kitűzött másolat frissítése nem sikerült, a régi "
              "példány változatlan maradt: {path}",
        "en": "Refreshing the pinned copy failed; the previous "
              "copy is unchanged: {path}"},
    "busy": {
        "hu": "A fiókon éppen másik művelet fut, a kitűzött "
              "másolatok frissítése most kimaradt.",
        "en": "Another operation is running on this account, so "
              "the pinned-copy refresh was skipped this time."},
}


def pinned_refresh_message(lang: str, key: str, **fmt) -> str:
    """Bilingual text for a PINNED_REFRESH_MESSAGES key (en fallback)."""
    entry = PINNED_REFRESH_MESSAGES.get(key, {})
    text = entry.get(lang) or entry.get("en") or key
    try:
        return text.format(**fmt) if fmt else text
    except (KeyError, IndexError, ValueError):
        return text


class _ItemOutcome(Exception):
    """Internal control flow: one pin ends as deleted/skipped/error."""

    def __init__(self, category: str, detail: str = ""):
        super().__init__(category)
        self.category = category      # cloud_deleted|skipped_limit|error
        self.detail = detail


def _error_entry(path: str, detail: str = "", key: str = "error") -> dict:
    return {
        "path": path,
        "message": {
            "hu": pinned_refresh_message("hu", key, path=path),
            "en": pinned_refresh_message("en", key, path=path),
        },
        "detail": core.redact(str(detail or ""))[-300:],
    }


def _parse_modtime(value) -> float | None:
    """rclone ModTime (ISO 8601, maybe nanoseconds) -> epoch seconds."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    text = str(value).strip()
    # Trim fractional seconds past microseconds for fromisoformat.
    text = re.sub(r"(\.\d{6})\d+", r"\1", text)
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def _cloud_sha256(entry: dict) -> str | None:
    """sha256 from an lsjson entry's Hashes, if the backend sent one.

    We deliberately do not pass ``--hash``: on some backends that
    forces reading the whole file. A hash that is already in the
    listing is free and is used as proof; its absence just means
    size/ModTime decide.
    """
    hashes = entry.get("Hashes")
    if not isinstance(hashes, dict):
        return None
    for name, value in hashes.items():
        if re.sub(r"[-_ ]", "", str(name)).lower() == "sha256":
            digest = str(value or "").strip().lower()
            if re.fullmatch(r"[0-9a-f]{64}", digest):
                return digest
    return None


def _cloud_size(entry: dict) -> int | None:
    try:
        size = int(entry.get("Size"))
    except (TypeError, ValueError):
        return None
    return size if size >= 0 else None


def _is_not_found(result) -> bool:
    """True only for a genuine 'object is gone' rclone answer.

    Network/auth/token failures are errors, never deletions -- in
    particular "no such host" must not read as "no such file".
    """
    text = ((getattr(result, "stdout", "") or "") + " "
            + (getattr(result, "stderr", "") or ""))
    if core.classify_error(text) in ("err_network", "err_auth_expired",
                                     "err_token_expired"):
        return False
    low = text.lower()
    return any(s in low for s in (
        "directory not found", "object not found", "file not found",
        "not found", "doesn't exist", "does not exist",
        "no such file", "no such object", "no such directory"))


def _resolve_rclone(manager) -> str:
    """manager.rclone_bin may be a method (real manager) or a string."""
    attr = getattr(manager, "rclone_bin")
    return str(attr() if callable(attr) else attr)


def _manifest_entry(store: sync.PinStore, account_id: str,
                    rel: str) -> dict | None:
    entry = store.manifests(account_id).get(rel)
    return entry if isinstance(entry, dict) else None


def _manifest_ts(entry: dict | None) -> float | None:
    try:
        return float(entry.get("ts")) if entry else None
    except (TypeError, ValueError):
        return None


def _local_size(dest: Path) -> int:
    if dest.is_symlink() or not os.path.lexists(dest):
        return 0
    if dest.is_file():
        try:
            return dest.stat().st_size
        except OSError:
            return 0
    return core.directory_size(dest)


def _has_symlink_component(paths, account_id: str, rel: str) -> bool:
    current = paths.pinned_dir
    if current.is_symlink():
        return True
    for part in [account_id] + rel.split("/"):
        current = current / part
        if current.is_symlink():
            return True
    return False


def _file_changed(entry: dict | None, stat_data: dict) -> tuple[bool, int | None]:
    """(changed, cloud size) for a file pin vs its manifest."""
    size = _cloud_size(stat_data)
    files = (entry or {}).get("files") or {}
    manifest_file = files.get(".") if isinstance(files, dict) else None
    if not isinstance(manifest_file, dict):
        # Local copy is a folder (or manifest shape differs) while
        # the cloud now has a file: that is a change.
        return True, size
    cloud_hash = _cloud_sha256(stat_data)
    local_hash = str(manifest_file.get("sha256") or "").lower()
    if cloud_hash and local_hash:
        return cloud_hash != local_hash, size
    if size is not None and manifest_file.get("size") != size:
        return True, size
    modtime = _parse_modtime(stat_data.get("ModTime"))
    if modtime is not None:
        ts = _manifest_ts(entry)
        if ts is None or modtime > ts:
            return True, size
    if size is None and modtime is None:
        # No usable metadata: cannot prove "unchanged", so refresh.
        return True, size
    return False, size


def _folder_listing(manager, rclone: str, source: str,
                    config: list[str]) -> dict[str, dict]:
    """{relpath: {size, modtime, sha256}} via lsjson --recursive.

    Metadata only; raises _ItemOutcome on deletion/error so the
    caller can file the pin in the right summary list.
    """
    try:
        res = manager.runner(
            [rclone, "lsjson", source, "--recursive", "--files-only"]
            + config, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise _ItemOutcome("error", str(exc))
    if res.returncode != 0:
        if _is_not_found(res):
            raise _ItemOutcome("cloud_deleted")
        raise _ItemOutcome(
            "error", core.redact((res.stderr or "")[-300:]))
    try:
        data = json.loads(res.stdout or "[]")
    except ValueError:
        raise _ItemOutcome("error", "invalid lsjson output")
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        raise _ItemOutcome("error", "invalid lsjson output")
    listing: dict[str, dict] = {}
    for item in data:
        if not isinstance(item, dict) or item.get("IsDir"):
            continue
        raw_path = str(item.get("Path") or "")
        try:
            rel = sync.validate_relpath(raw_path)
        except ValueError:
            raise _ItemOutcome("error", f"unsafe cloud path: {raw_path!r}")
        if not rel:
            continue
        if rel in listing:
            raise _ItemOutcome("error", f"duplicate cloud path: {rel}")
        listing[rel] = {
            "size": _cloud_size(item),
            "modtime": _parse_modtime(item.get("ModTime")),
            "sha256": _cloud_sha256(item),
        }
    return listing


def _folder_changed(entry: dict | None,
                    listing: dict[str, dict]) -> tuple[bool, int | None]:
    """(changed, total cloud size or None) for a folder pin."""
    sizes = [info["size"] for info in listing.values()]
    total = sum(sizes) if all(s is not None for s in sizes) else None
    files = (entry or {}).get("files") or {}
    if not isinstance(files, dict) or set(files) != set(listing):
        return True, total
    # Full hash proof beats ModTime (a mere touch is not a change).
    if all(info["sha256"] and isinstance(files.get(rel), dict)
           and str(files[rel].get("sha256") or "").lower()
           == info["sha256"]
           for rel, info in listing.items()):
        return False, total
    ts = _manifest_ts(entry)
    for rel, info in listing.items():
        manifest_file = files.get(rel)
        if not isinstance(manifest_file, dict):
            return True, total
        if info["sha256"] and str(
                manifest_file.get("sha256") or "").lower() \
                != info["sha256"]:
            return True, total
        if info["size"] is not None \
                and manifest_file.get("size") != info["size"]:
            return True, total
        if info["modtime"] is not None \
                and (ts is None or info["modtime"] > ts):
            return True, total
        if info["size"] is None and info["modtime"] is None \
                and not info["sha256"]:
            return True, total
    return False, total


def _download_and_swap(manager, account, store: sync.PinStore, rel: str,
                       dest: Path, *, rclone: str, config: list[str],
                       is_dir: bool, cloud_size: int | None,
                       listing: dict[str, dict] | None,
                       cloud_hash: str | None,
                       base_total: int, old_size: int,
                       limit_bytes: int) -> tuple[int, str]:
    """Download to temp, verify, swap in, update manifest.

    Returns (actual new size, cleanup warning or ""). Raises
    _ItemOutcome; on any failure the previous copy is untouched
    (the one exception: a file swap that succeeded but whose
    manifest save then failed -- the new cloud copy is in place,
    the stale manifest makes the next round report a conflict
    instead of overwriting anything).
    """
    paths = manager.paths
    account_dir = paths.pinned_dir / account.id
    if _has_symlink_component(paths, account.id, rel):
        raise _ItemOutcome("error", "pinned store path is a symlink")
    dest.parent.mkdir(parents=True, exist_ok=True)
    account_dir.mkdir(parents=True, exist_ok=True)
    if account_dir.is_symlink() or dest.parent.is_symlink() \
            or _has_symlink_component(paths, account.id, rel):
        raise _ItemOutcome("error", "pinned store path is a symlink")
    try:
        os.chmod(paths.pinned_dir, 0o700)
        os.chmod(account_dir, 0o700)
    except OSError:
        pass
    tmp_dir = Path(tempfile.mkdtemp(prefix=".zssync-refresh-",
                                     dir=str(account_dir)))
    backup: Path | None = None
    try:
        os.chmod(tmp_dir, 0o700)
        payload = tmp_dir / "payload"
        verb = "copy" if is_dir else "copyto"
        source = account_target(account, rel)
        try:
            res = manager.runner([rclone, verb, source, str(payload)]
                                 + config, timeout=3600)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise _ItemOutcome("error", str(exc))
        if res.returncode != 0:
            if _is_not_found(res):
                raise _ItemOutcome("cloud_deleted")
            raise _ItemOutcome(
                "error", core.redact((res.stderr or "")[-300:]))
        # Verify exactly what landed before it may replace anything.
        if payload.is_symlink() or not os.path.lexists(payload):
            raise _ItemOutcome("error", "downloaded copy is missing")
        if is_dir != payload.is_dir():
            raise _ItemOutcome("error", "downloaded copy type mismatch")
        if payload.is_dir():
            for dirpath, dirnames, filenames in os.walk(
                    payload, followlinks=False):
                if any(os.path.islink(os.path.join(dirpath, name))
                       for name in dirnames + filenames):
                    raise _ItemOutcome(
                        "error", "downloaded copy contains a symlink")
        try:
            manifest = sync._pinned_manifest(payload)
        except (OSError, ValueError) as exc:
            raise _ItemOutcome("error", str(exc))
        if is_dir:
            expected = {path: info["size"]
                        for path, info in (listing or {}).items()}
            actual = {path: info.get("size")
                      for path, info in manifest.items()}
            if set(actual) != set(expected) or any(
                    size is not None and actual[path] != size
                    for path, size in expected.items()):
                raise _ItemOutcome(
                    "error", "downloaded folder does not match listing")
            for path, info in (listing or {}).items():
                if info["sha256"] and str(
                        manifest[path].get("sha256") or "").lower() \
                        != info["sha256"]:
                    raise _ItemOutcome(
                        "error", "downloaded folder hash mismatch")
        else:
            info = manifest.get(".") or {}
            if cloud_size is not None and info.get("size") != cloud_size:
                raise _ItemOutcome(
                    "error", "downloaded file size mismatch")
            if cloud_hash and str(info.get("sha256") or "").lower() \
                    != cloud_hash:
                raise _ItemOutcome("error", "downloaded file hash mismatch")
        new_size = sum(int(info.get("size") or 0)
                       for info in manifest.values())
        # Final limit check on the real bytes (covers unknown or
        # under-reported cloud sizes): over the limit, no swap.
        if base_total - old_size + new_size > limit_bytes:
            raise _ItemOutcome("skipped_limit")
        # Swap. File-over-file is one atomic os.replace; folders and
        # type changes go through a backup rename pair with rollback,
        # and the backup is kept until the manifest is saved.
        dest_exists = os.path.lexists(dest)
        if dest_exists and (dest.is_dir() or is_dir
                            or dest.is_dir() != payload.is_dir()):
            backup = account_dir / (
                f".zssync-refresh-old-{os.getpid()}-{time.time_ns()}")
            os.rename(dest, backup)
        try:
            if backup is not None or not dest_exists:
                os.rename(payload, dest)
            else:
                os.replace(payload, dest)
        except OSError as exc:
            if backup is not None and not os.path.lexists(dest) \
                    and os.path.lexists(backup):
                try:
                    os.rename(backup, dest)
                    backup = None
                except OSError:
                    pass
            raise _ItemOutcome("error", str(exc))
        try:
            store.add(account.id, rel, manifest=manifest, complete=True)
        except Exception as exc:
            if backup is not None and os.path.lexists(backup):
                # Roll the whole swap back: old copy + old manifest.
                try:
                    os.rename(dest, tmp_dir / "rejected")
                    os.rename(backup, dest)
                    backup = None
                except OSError:
                    pass
            raise _ItemOutcome("error", f"manifest save failed: {exc}")
        warning = ""
        if backup is not None and os.path.lexists(backup):
            if not sync._remove_tree_or_file(backup):
                warning = f"old copy left behind at {backup.name}"
            backup = None
        return new_size, warning
    finally:
        if os.path.lexists(tmp_dir):
            sync._remove_tree_or_file(tmp_dir)


def _refresh_one(manager, account, store: sync.PinStore, rel: str, *,
                 rclone: str, config: list[str], base_total: int,
                 limit_bytes: int, summary: dict) -> int:
    """Refresh one pin; returns the change in total occupied bytes."""
    paths = manager.paths
    dest = paths.pinned_dir / account.id / rel
    entry = _manifest_entry(store, account.id, rel)
    complete = bool(entry and entry.get("complete"))
    symlink = _has_symlink_component(paths, account.id, rel)
    exists = os.path.lexists(dest)
    # Local modification protection: an existing copy that does not
    # verify against a complete manifest is never overwritten --
    # edited, partial, legacy-without-manifest and symlinks alike.
    conflict = exists and (symlink or not complete
                           or not store.verify(account.id, rel))
    if conflict:
        summary["conflicts"].append(rel)
        core.log_activity(paths, "pin_conflict", rel, account.id)
    old_size = _local_size(dest) if exists and not symlink else 0

    source = account_target(account, rel)
    try:
        stat = manager.runner([rclone, "lsjson", source, "--stat"]
                              + config, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        summary["errors"].append(_error_entry(rel, str(exc)))
        return 0
    if stat.returncode != 0:
        if _is_not_found(stat):
            summary["cloud_deleted"].append(rel)
            core.log_activity(paths, "pin_cloud_deleted", rel, account.id)
        else:
            summary["errors"].append(_error_entry(
                rel, core.redact((stat.stderr or "")[-300:])))
        return 0
    try:
        stat_data = json.loads(stat.stdout or "{}")
    except ValueError:
        summary["errors"].append(_error_entry(rel, "invalid lsjson output"))
        return 0
    if isinstance(stat_data, list):
        stat_data = stat_data[0] if stat_data else {}
    if not isinstance(stat_data, dict) or not stat_data:
        # rclone answered but there is no object: treat as deleted,
        # keep the local copy and the pin.
        summary["cloud_deleted"].append(rel)
        core.log_activity(paths, "pin_cloud_deleted", rel, account.id)
        return 0
    if conflict:
        return 0

    is_dir = bool(stat_data.get("IsDir"))
    listing = None
    cloud_hash = None
    try:
        if is_dir:
            listing = _folder_listing(manager, rclone, source, config)
            changed, cloud_size = _folder_changed(entry, listing)
        else:
            cloud_hash = _cloud_sha256(stat_data)
            changed, cloud_size = _file_changed(entry, stat_data)
    except _ItemOutcome as outcome:
        if outcome.category == "cloud_deleted":
            summary["cloud_deleted"].append(rel)
            core.log_activity(paths, "pin_cloud_deleted", rel, account.id)
        else:
            summary["errors"].append(_error_entry(rel, outcome.detail))
        return 0
    if not exists:
        changed = True          # pin record without a copy: restore it
    if not changed:
        summary["unchanged"].append(rel)
        return 0
    # Space limit on the projected final total (pinned + cache).
    # The temporary download briefly doubles this one item on disk;
    # the limit itself is judged on the end state, like the
    # existing storage report.
    if cloud_size is not None \
            and base_total - old_size + cloud_size > limit_bytes:
        summary["skipped_limit"].append(rel)
        return 0
    if cloud_size:
        try:
            free = shutil.disk_usage(paths.pinned_dir).free
        except OSError:
            free = None
        if free is not None and free < cloud_size:
            summary["errors"].append(_error_entry(
                rel, "not enough free disk space for the download"))
            return 0
    try:
        new_size, warning = _download_and_swap(
            manager, account, store, rel, dest, rclone=rclone,
            config=config, is_dir=is_dir, cloud_size=cloud_size,
            listing=listing, cloud_hash=cloud_hash,
            base_total=base_total, old_size=old_size,
            limit_bytes=limit_bytes)
    except _ItemOutcome as outcome:
        if outcome.category == "cloud_deleted":
            summary["cloud_deleted"].append(rel)
            core.log_activity(paths, "pin_cloud_deleted", rel, account.id)
        elif outcome.category == "skipped_limit":
            summary["skipped_limit"].append(rel)
        else:
            summary["errors"].append(_error_entry(rel, outcome.detail))
        return 0
    summary["updated"].append(rel)
    core.log_activity(paths, "pin_refreshed", rel, account.id)
    if warning:
        summary["errors"].append(_error_entry(rel, warning))
    return new_size - old_size


def refresh_pinned(manager, account, settings, *, now=None) -> dict:
    """Refresh every pinned copy of one account from the cloud.

    ``manager`` needs ``paths``, ``runner`` and ``rclone_bin``
    (method or string, as on AccountManager); ``settings`` may be
    None to fall back to ``manager.settings``. ``now`` (epoch
    seconds or datetime) is accepted for callers/tests that pin the
    round's reference time; change detection itself compares cloud
    ModTime against each manifest's own timestamp.

    Returns a summary dict with list values:

    - ``updated`` / ``unchanged`` / ``conflicts`` /
      ``cloud_deleted`` / ``skipped_limit``: cloud-relative paths
    - ``errors``: ``{"path", "message": {"hu", "en"}, "detail"}``
      dicts (detail is redacted; ``path`` is "" for a round-level
      failure such as a busy account lock or a missing rclone)

    The lists are mutually exclusive except that a locally modified
    copy whose cloud original also disappeared appears in both
    ``conflicts`` and ``cloud_deleted`` (both facts need the user).
    This function does not raise for per-item or round-level
    operational failures.
    """
    summary: dict[str, list] = {
        "updated": [], "unchanged": [], "conflicts": [],
        "cloud_deleted": [], "errors": [], "skipped_limit": [],
    }
    # Reference time for the round (kept for API stability; manifest
    # timestamps, not wall-clock now, drive change detection).
    if isinstance(now, datetime):
        _now_epoch = now.timestamp()
    elif now is not None:
        _now_epoch = float(now)
    else:
        _now_epoch = time.time()
    del _now_epoch
    if settings is None:
        settings = getattr(manager, "settings", None) or Settings()
    paths = manager.paths
    try:
        core.validate_id(account.id, "account id")
        core.validate_id(account.remote, "remote")
    except (AttributeError, ValueError) as exc:
        summary["errors"].append(_error_entry("", str(exc)))
        return summary
    store = sync.PinStore(paths)
    pins = store.pins(account.id)
    if not pins:
        return summary
    try:
        rclone = _resolve_rclone(manager)
    except Exception as exc:            # missing/broken rclone binary
        summary["errors"].append(_error_entry("", str(exc)))
        return summary
    try:
        report = sync.storage_report(paths, settings, [account])
        limit_bytes = int(report["cache_limit_bytes"])
    except Exception:
        try:
            limit_bytes = int(float(settings.cache_max_gb) * 1024 ** 3)
        except (AttributeError, TypeError, ValueError) as exc:
            summary["errors"].append(_error_entry("", str(exc)))
            return summary
    # Occupied space snapshot: cache + pinned, all accounts. Own
    # updates adjust it as the round proceeds; dirty cache entries
    # are part of the cache total and are never touched.
    base_total = (core.directory_size(paths.cache_dir)
                  + core.directory_size(paths.pinned_dir))
    config = ["--config", str(paths.rclone_config)]
    try:
        lock = core.operation_lock(paths, f"account-{account.id}")
    except Exception as exc:
        summary["errors"].append(_error_entry("", str(exc), key="busy"))
        return summary
    with lock:
        for rel in pins:
            try:
                base_total += _refresh_one(
                    manager, account, store, rel, rclone=rclone,
                    config=config, base_total=base_total,
                    limit_bytes=limit_bytes, summary=summary)
            except Exception as exc:    # one pin must not kill the round
                logger.error("pin refresh failed for %s: %s", rel,
                             core.redact(str(exc)))
                summary["errors"].append(_error_entry(rel, str(exc)))
    return summary
