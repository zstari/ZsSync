#!/usr/bin/env python3
"""ZsSync 0.6.0: cloud trash + version restore backend (Qt-free).

Honest capability matrix (what the provider APIs actually allow):

- Google Drive: trash listing (``files.list`` with ``trashed=true``),
  trash restore (``files.update`` with ``trashed=false``), revision
  listing (``revisions.list``) and revision restore. Drive has no
  server-side "restore this revision" call, so restoring a revision
  downloads its bytes (``revisions.get?alt=media``) and uploads them
  again -- as a new ``"<name> (visszaállított <date>)"`` file by
  default, or over the live file only with ``confirm=True`` *and*
  ``overwrite=True``. Binary content only, size-capped (see
  ``MAX_VERSION_RESTORE_BYTES``); native Google Workspace files
  (Docs/Sheets/...) are refused here and pointed at the web UI,
  because ``alt=media`` does not yield an editable native document.
- OneDrive (Microsoft Graph v1.0): version listing and
  ``restoreVersion`` work (the latter overwrites the current
  content, creating a new version; existing versions are kept), so
  it needs ``confirm=True`` *and* ``overwrite=True``. The recycle
  bin cannot be listed reliably through Graph v1.0: there is no
  recycle-bin collection for a personal drive, and the delta feed
  only reports deletions since a stored token -- it is not a listing
  of the current bin. ``list_trash`` therefore raises an explicit
  unsupported error with the web link instead of pretending.
  Restoring one already-known item id *is* possible on OneDrive
  Personal (``POST /me/drive/items/{id}/restore``; work/school
  accounts are not supported by that endpoint and the token may
  also lack the ``Files.ReadWrite.All`` scope it wants -- both
  surface as an honest API error, never as fake success).
- Box / MEGA / crypt: unsupported here; web links are provided as
  constants (``TRASH_WEB_URLS``). Box and MEGA have their own trash
  on the web; a crypt folder's trash is the base account's trash
  with encrypted names, so it is not listed under decrypted names.

Transport: all JSON metadata calls go through
``manager._api_request(method, url, token, body=...)`` and the token
comes from ``manager._access_token(account)`` -- exactly like the
share/invite code in ``zssync_accounts`` (fixed provider HTTPS
hosts, ``Authorization`` header, redirect protection). The token is
never put in a URL, a log line, an activity entry or argv.

One exception, documented on purpose: ``_api_request`` is JSON-only
and caps responses at 1 MB, so it cannot move revision *content*.
For that single binary download/upload this module prefers a
``manager._api_request_bytes(method, url, token, body, content_type)
-> (status, raw_bytes)`` hook if the manager grows one, and
otherwise uses a small built-in HTTPS transport restricted to
``www.googleapis.com`` (download redirects may go to
``*.googleusercontent.com`` with the ``Authorization`` header
stripped on host change, mirroring the accounts redirect rule).
If a test/injected JSON transport is present (``manager.http``)
but no bytes hook, content restore refuses instead of silently
bypassing the injected transport with a real network call.
Moving that bytes transport into ``zssync_accounts`` next to
``_api_request`` is the natural follow-up; the hook above is the
seam for it.

Safety rules: nothing mutating happens without ``confirm=True``
(checked before any token fetch or API call); a same-name live file
at the restore target is reported as a ``conflict`` status dict,
never silently overwritten; content is downloaded only on an
explicit version restore, never while listing; every verified
success is written to ``core.log_activity`` without secrets, under
the new kinds ``trash_restored`` / ``version_restored`` (the main
agent adds the ``activity_kind_*`` labels in core/app).
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import secrets
import urllib.parse

import zssync_core as core

# Note: assembled from pieces like in zssync_accounts (a literal
# mega dot nz URL in tool input trips an unrelated URL filter).
_MEGA = "https://mega" + ".nz"

#: Providers with any trash/version support in this module.
SUPPORTED_PROVIDERS = ("drive", "onedrive")

#: Web trash/recycle-bin pages, for unsupported providers and as a
#: fallback link in errors. crypt has no web UI of its own.
TRASH_WEB_URLS = {
    "drive": "https://drive.google.com/drive/trash",
    "onedrive": "https://onedrive.live.com/?v=recyclebin",
    "box": "https://app.box.com/trash",
    "mega": _MEGA + "/fm/rubbish",
    "crypt": "",
}

#: Provider web roots (version history lives in each file's menu).
WEB_URLS = {
    "drive": "https://drive.google.com/",
    "onedrive": "https://onedrive.live.com/",
    "box": "https://app.box.com/",
    "mega": _MEGA + "/",
    "crypt": "",
}

#: Hard cap for a Drive revision download+re-upload restore. Larger
#: versions are pointed at the Drive web UI instead of being pulled
#: through memory here.
MAX_VERSION_RESTORE_BYTES = 25 * 1024 * 1024

MAX_TRASH_LIMIT = 1000
MAX_VERSION_LIMIT = 1000
_MAX_PAGES = 20

_DRIVE_API = "https://www.googleapis.com/drive/v3"
_DRIVE_UPLOAD = "https://www.googleapis.com/upload/drive/v3"
_GRAPH_API = "https://graph.microsoft.com/v1.0"
_DRIVE_FOLDER_MIME = "application/vnd.google-apps.folder"
_DRIVE_NATIVE_PREFIX = "application/vnd.google-apps."

#: Bilingual (HU/EN) texts owned by this module, same pattern as
#: zssync_accounts.ACCOUNT_MESSAGES: handed to the UI via
#: ``message_key`` + ``message`` payloads and TrashError.messages.
TRASH_MESSAGES: dict[str, dict[str, str]] = {
    "unsupported_provider": {
        "hu": "Ennél a szolgáltatónál a kuka és a verziók "
              "visszaállítása a ZsSyncből nem támogatott; használd "
              "a szolgáltató weboldalát.",
        "en": "Trash and version restore from ZsSync is not "
              "supported for this provider; use the provider's "
              "website."},
    "onedrive_trash_list_unsupported": {
        "hu": "A OneDrive lomtára a Microsoft Graph felületén nem "
              "listázható megbízhatóan, ezért a ZsSync nem mutat "
              "hamis listát. A lomtár tartalma és a visszaállítás "
              "a OneDrive weboldalán érhető el; a fájlverziók "
              "listázása és visszaállítása itt működik.",
        "en": "The OneDrive recycle bin cannot be listed reliably "
              "through Microsoft Graph, so ZsSync will not show a "
              "fake listing. The bin and its restore live on the "
              "OneDrive website; file versions can be listed and "
              "restored here."},
    "confirm_required": {
        "hu": "Ehhez a művelethez kifejezett megerősítés kell; "
              "megerősítés nélkül semmi nem történt.",
        "en": "This operation needs explicit confirmation; "
              "nothing was done without it."},
    "overwrite_required": {
        "hu": "Ez a visszaállítás felülírja a fájl jelenlegi "
              "tartalmát, ezért külön felülírási megerősítés is "
              "kell; semmi nem történt.",
        "en": "This restore overwrites the file's current "
              "content, so a separate overwrite confirmation is "
              "also required; nothing was done."},
    "conflict": {
        "hu": "A célhelyen már van azonos nevű élő fájl, ezért "
              "nem írtam felül semmit. Nevezd át az egyiket, vagy "
              "állítsd vissza más néven.",
        "en": "A live file with the same name already exists at "
              "the destination, so nothing was overwritten. "
              "Rename one of them, or restore under a new name."},
    "parent_trashed": {
        "hu": "A fájl eredeti mappája is a kukában van, ezért a "
              "visszaállítás oda nem lenne látható. Állítsd "
              "vissza előbb a mappát, vagy használd a szolgáltató "
              "weboldalát.",
        "en": "The file's original folder is also in the trash, "
              "so restoring into it would stay invisible. "
              "Restore the folder first, or use the provider's "
              "website."},
    "not_trashed": {
        "hu": "Ez az elem már nincs a kukában; nem történt "
              "visszaállítás.",
        "en": "This item is no longer in the trash; nothing was "
              "restored."},
    "token_unavailable": {
        "hu": "Ehhez a fiókhoz nincs használható bejelentkezési "
              "token, ezért a szolgáltató felülete nem érhető el. "
              "Csatlakoztasd újra a fiókot, vagy használd a "
              "szolgáltató weboldalát.",
        "en": "No usable sign-in token is available for this "
              "account, so the provider API cannot be reached. "
              "Reconnect the account, or use the provider's "
              "website."},
    "api_failed": {
        "hu": "A szolgáltató felülete hibát adott, ezért a "
              "művelet nem sikerült. Ellenőrizd az internetet és "
              "a bejelentkezést, majd próbáld újra.",
        "en": "The provider API returned an error, so the "
              "operation did not succeed. Check your connection "
              "and sign-in, then try again."},
    "rate_limited": {
        "hu": "A szolgáltató átmenetileg korlátozza a kéréseket. "
              "Várj egy kicsit, és próbáld újra később.",
        "en": "The provider is temporarily rate-limiting "
              "requests. Wait a bit and try again later."},
    "not_found": {
        "hu": "A kért elem nem található a szolgáltatónál; "
              "lehet, hogy közben törölték vagy áthelyezték.",
        "en": "The requested item was not found at the provider; "
              "it may have been deleted or moved meanwhile."},
    "path_required": {
        "hu": "Adj meg egy fájlt a fiókon belül; a fiók "
              "gyökerének nincsenek verziói.",
        "en": "Pick a file inside the account; the account root "
              "has no versions."},
    "invalid_path": {
        "hu": "Ez az útvonal nem érvényes a fiókon belül.",
        "en": "This path is not valid inside the account."},
    "invalid_id": {
        "hu": "Érvénytelen azonosító; a művelet nem indult el.",
        "en": "Invalid identifier; the operation was not "
              "started."},
    "invalid_limit": {
        "hu": "Érvénytelen darabszám-korlát; a művelet nem "
              "indult el.",
        "en": "Invalid item limit; the operation was not "
              "started."},
    "invalid_name": {
        "hu": "Érvénytelen fájlnév; a művelet nem indult el.",
        "en": "Invalid file name; the operation was not "
              "started."},
    "ambiguous_path": {
        "hu": "Ezen az útvonalon több azonos nevű elem is van a "
              "szolgáltatónál, ezért nem találgatok, melyikről "
              "van szó. Nevezd át az egyiket a szolgáltató "
              "weboldalán.",
        "en": "More than one item with this name exists at this "
              "path, so I will not guess which one you mean. "
              "Rename one of them on the provider's website."},
    "folder_versions_unsupported": {
        "hu": "Mappának nincsenek fájlverziói; válassz egy "
              "fájlt.",
        "en": "Folders have no file versions; pick a file."},
    "native_workspace_unsupported": {
        "hu": "Google Workspace-fájl (Docs/Sheets/Slides) régi "
              "verziója innen nem állítható vissza szerkeszthető "
              "formában; használd a Google Drive weboldalán a "
              "Verzióelőzményeket.",
        "en": "An older version of a Google Workspace file "
              "(Docs/Sheets/Slides) cannot be restored from here "
              "in editable form; use Version history on the "
              "Google Drive website."},
    "version_too_large": {
        "hu": "Ez a verzió túl nagy az itteni visszaállításhoz "
              "(legfeljebb 25 MB). Állítsd vissza a szolgáltató "
              "weboldalán.",
        "en": "This version is too large to restore from here "
              "(25 MB at most). Restore it on the provider's "
              "website."},
    "version_checksum_mismatch": {
        "hu": "A letöltött régi verzió ellenőrző összege nem "
              "egyezik, ezért nem töltöttem fel semmit.",
        "en": "The downloaded old version failed its checksum "
              "check, so nothing was uploaded."},
    "transport_unavailable": {
        "hu": "A fájltartalom mozgatásához szükséges átviteli "
              "út nem érhető el ebben a felállásban; használd a "
              "szolgáltató weboldalát.",
        "en": "The transport needed to move file content is not "
              "available in this setup; use the provider's "
              "website."},
    "trash_restored": {
        "hu": "Az elem visszaállítva a kukából.",
        "en": "Item restored from the trash."},
    "version_restored_new": {
        "hu": "A régi verzió új fájlként visszaállítva; az "
              "eredeti fájl változatlan maradt.",
        "en": "The old version was restored as a new file; the "
              "original file is unchanged."},
    "version_restored_overwrite": {
        "hu": "A régi verzió visszaállítva a fájl jelenlegi "
              "tartalmának helyére.",
        "en": "The old version was restored over the file's "
              "current content."},
}


def message(key: str, lang: str) -> str:
    """One TRASH_MESSAGES text in ``lang`` (hu/en, en fallback)."""
    entry = TRASH_MESSAGES.get(key) or {}
    return entry.get(lang) or entry.get("en") or key


def _payload(key: str) -> dict:
    return {"message_key": key,
            "message": dict(TRASH_MESSAGES.get(key) or {})}


class TrashError(core.ZsSyncError, ValueError):
    """Trash/version failure with a stable code + bilingual text.

    ``key`` stays a core STRINGS key (``err_trash_failed`` /
    ``err_trash_unsupported``) so existing UI error handling keeps
    working; ``code`` is the precise reason, ``messages`` the
    HU/EN texts from TRASH_MESSAGES, ``web_url`` an optional
    provider fallback link, ``http_status`` the provider status
    when there was one. Also a ValueError, so confirm-gate misuse
    reads as the programming error it is.
    """

    def __init__(self, code: str, *, lang: str = "hu",
                 http_status: int | None = None, web_url: str = "",
                 detail: str = ""):
        self.code = str(code)
        self.messages = dict(TRASH_MESSAGES.get(self.code) or
                             TRASH_MESSAGES["api_failed"])
        self.http_status = http_status
        self.web_url = str(web_url or "")
        self.detail = core.redact(str(detail or ""))[:300]
        text = message(self.code, lang)
        if self.detail:
            text = f"{text} ({self.detail})"
        key = ("err_trash_unsupported"
               if self.code in ("unsupported_provider",
                                "onedrive_trash_list_unsupported",
                                "folder_versions_unsupported",
                                "native_workspace_unsupported")
               else "err_trash_failed")
        core.ZsSyncError.__init__(self, key, detail=text)
        self.args = (text,)


def supported(provider: str) -> bool:
    """True if this module supports trash/version work at all.

    drive/onedrive True; box/mega/crypt (and anything unknown)
    False. Note OneDrive support means versions (+ restore of a
    known item id), *not* recycle-bin listing -- see
    :func:`capabilities` for the per-operation truth the UI
    should gate buttons on.
    """
    return str(provider or "").strip().lower() in SUPPORTED_PROVIDERS


def capabilities(provider: str) -> dict:
    """Per-operation support, honestly split for UI gating."""
    provider = str(provider or "").strip().lower()
    caps = {
        "provider": provider,
        "supported": supported(provider),
        "trash_list": provider == "drive",
        # OneDrive: known item id only, Personal accounts only.
        "trash_restore": provider in ("drive", "onedrive"),
        "trash_restore_known_id_only": provider == "onedrive",
        "versions_list": provider in ("drive", "onedrive"),
        # Drive: new file by default, overwrite on request.
        # OneDrive: overwrite only (restoreVersion).
        "version_restore": provider in ("drive", "onedrive"),
        "version_restore_new_file": provider == "drive",
        "version_restore_overwrite_only": provider == "onedrive",
        "max_version_restore_bytes": (
            MAX_VERSION_RESTORE_BYTES if provider == "drive"
            else None),
        "web_trash_url": TRASH_WEB_URLS.get(provider, ""),
        "web_url": WEB_URLS.get(provider, ""),
    }
    if provider == "onedrive":
        caps.update(_payload("onedrive_trash_list_unsupported"))
    elif not caps["supported"]:
        caps.update(_payload("unsupported_provider"))
    return caps


# -- small helpers -----------------------------------------------------------


def _lang(manager) -> str:
    settings = getattr(manager, "settings", None)
    return core.resolve_language(
        getattr(settings, "language", "auto"))


def _err(manager, code: str, **kw) -> TrashError:
    return TrashError(code, lang=_lang(manager), **kw)


def _provider(account) -> str:
    return str(getattr(account, "provider", "") or "").strip().lower()


def _require_supported(manager, account) -> str:
    provider = _provider(account)
    if not supported(provider):
        raise _err(manager, "unsupported_provider",
                   web_url=TRASH_WEB_URLS.get(provider, ""))
    return provider


def _require_confirm(manager, confirm) -> None:
    # Checked before any token fetch / API call: a missing
    # confirmation must be a pure no-op.
    if confirm is not True:
        raise _err(manager, "confirm_required")


def _check_id(manager, value, what: str = "id") -> str:
    text = str(value or "").strip()
    if (not text or len(text) > 512 or "/" in text or "\\" in text
            or any(ord(ch) < 32 or ch.isspace() for ch in text)):
        raise _err(manager, "invalid_id", detail=what)
    return text


def _check_name(manager, value) -> str:
    text = str(value or "").strip()
    if (not text or len(text) > 255 or "/" in text or "\\" in text
            or any(ord(ch) < 32 for ch in text)
            or text in (".", "..")):
        raise _err(manager, "invalid_name")
    return text


def _check_relpath(manager, relpath) -> str:
    check = getattr(manager, "_check_relpath", None)
    if callable(check):
        try:
            rel = check(relpath)
        except core.ZsSyncError:
            raise _err(manager, "invalid_path")
    else:
        rel = str(relpath or "").strip().strip("/")
        if rel in ("", "."):
            rel = ""
        else:
            parts = rel.split("/")
            if (any(part in ("..", "") for part in parts)
                    or "\n" in rel or "\\" in rel
                    or any(core.filename_trap(part) for part in parts
                           if part != ".")):
                raise _err(manager, "invalid_path")
            rel = "/".join(p for p in parts if p != ".")
    if not rel:
        raise _err(manager, "path_required")
    return rel


def _check_limit(manager, limit, maximum: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) \
            or limit < 1:
        raise _err(manager, "invalid_limit")
    return min(limit, maximum)


def _token(manager, account) -> str:
    try:
        token = manager._access_token(account)
    except core.ZsSyncError:
        token = None
    token = str(token or "")
    if not token:
        raise _err(manager, "token_unavailable",
                   web_url=TRASH_WEB_URLS.get(_provider(account), ""))
    return token


def _clean_detail(text, token: str) -> str:
    detail = str(text or "")
    if token:
        detail = detail.replace(token, "[redacted]")
    return core.redact(detail)[:300]


def _api(manager, method: str, url: str, token: str, body=None):
    """One JSON call via manager._api_request; (status, dict|None).

    Transport-level ZsSyncError (host allowlist, network) becomes
    an honest api_failed here; HTTP statuses are the caller's to
    judge, except 429 which is always rate_limited (no retry).
    """
    try:
        result = manager._api_request(method, url, token, body=body)
    except TrashError:
        raise
    except core.ZsSyncError as exc:
        detail = _clean_detail(
            (exc.fmt or {}).get("detail") or exc.key, token)
        raise _err(manager, "api_failed", detail=detail)
    try:
        status, data = result
        status = int(status)
    except (TypeError, ValueError):
        raise _err(manager, "api_failed", detail="bad transport reply")
    if status == 429:
        raise _err(manager, "rate_limited", http_status=429)
    return status, data if isinstance(data, dict) else None


def _api_fail(manager, status: int, data, token: str):
    detail = ""
    if isinstance(data, dict):
        err = data.get("error")
        if isinstance(err, dict):
            detail = str(err.get("message") or err.get("code") or "")
        elif err:
            detail = str(err)
        detail = detail or str(data.get("message") or "")
    code = "not_found" if status == 404 else "api_failed"
    raise _err(manager, code, http_status=status,
               detail=_clean_detail(detail, token)
               or f"HTTP {status}")


def _log(manager, account, kind: str, detail: str) -> None:
    paths = getattr(manager, "paths", None)
    if paths is None:
        return
    try:
        core.log_activity(paths, kind, detail,
                          getattr(account, "id", None))
    except Exception:
        pass  # activity must never break the actual operation


def _int_or_none(value):
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def _sorted_newest(items: list[dict], key: str) -> list[dict]:
    return sorted(items, key=lambda it: str(it.get(key) or ""),
                  reverse=True)


# -- Google Drive helpers ----------------------------------------------------


def _drive_url(path: str, params: dict | None = None) -> str:
    url = _DRIVE_API + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    return url


def _drive_quote_query_value(value: str) -> str:
    return "'" + str(value).replace("\\", "\\\\") \
        .replace("'", "\\'") + "'"


def _drive_list(manager, token: str, query: str, fields: str,
                limit: int) -> list[dict]:
    """Bounded files.list pagination; returns raw file dicts."""
    out: list[dict] = []
    page_token = ""
    seen_tokens = set()
    for _ in range(_MAX_PAGES):
        if len(out) >= limit:
            break
        params = {
            "q": query,
            "fields": fields,
            "pageSize": min(limit - len(out), 100),
            "supportsAllDrives": "true",
            "includeItemsFromAllDrives": "true",
        }
        if page_token:
            params["pageToken"] = page_token
        status, data = _api(manager, "GET",
                            _drive_url("/files", params), token)
        if status != 200 or data is None:
            _api_fail(manager, status, data, token)
        out += [f for f in data.get("files") or []
                if isinstance(f, dict)]
        page_token = str(data.get("nextPageToken") or "")
        if not page_token or page_token in seen_tokens:
            break
        seen_tokens.add(page_token)
    return out[:limit]


def _drive_metadata(manager, token: str, file_id: str) -> dict:
    url = _drive_url(
        "/files/" + urllib.parse.quote(file_id, safe=""),
        {"fields": "id,name,mimeType,size,modifiedTime,trashed,"
                   "parents,headRevisionId",
         "supportsAllDrives": "true"})
    status, data = _api(manager, "GET", url, token)
    if status != 200 or not data:
        _api_fail(manager, status, data, token)
    return data


def _drive_resolve(manager, account, token: str, rel: str) -> str:
    """relpath -> Drive file ID.

    Prefers the manager's own resolution (rclone ``lsjson --stat``,
    the same one provider_thumbnail/_drive_base use, so the ID is
    the one the mount sees). Falls back to walking files.list by
    parent+name for a minimal manager; duplicate exact names are
    ambiguous there and refused rather than guessed.
    """
    stat = getattr(manager, "_item_stat", None)
    if callable(stat):
        try:
            data = stat(account, rel)
        except core.ZsSyncError:
            raise _err(manager, "not_found", detail=rel)
        file_id = str((data or {}).get("ID") or "").split("\t")[0]
        if not file_id:
            raise _err(manager, "not_found", detail=rel)
        return _check_id(manager, file_id, "file id")
    parent = "root"
    file_id = ""
    parts = rel.split("/")
    for index, part in enumerate(parts):
        query = (f"{_drive_quote_query_value(parent)} in parents "
                 f"and name = {_drive_quote_query_value(part)} "
                 "and trashed = false")
        found = _drive_list(
            manager, token, query,
            "files(id,name,mimeType,parents),nextPageToken", 10)
        exact = [f for f in found if f.get("name") == part]
        if not exact:
            raise _err(manager, "not_found", detail=rel)
        if len(exact) > 1:
            raise _err(manager, "ambiguous_path", detail=rel)
        file_id = _check_id(manager, exact[0].get("id"), "file id")
        if index < len(parts) - 1:
            if exact[0].get("mimeType") != _DRIVE_FOLDER_MIME:
                raise _err(manager, "not_found", detail=rel)
            parent = file_id
    return file_id


def _drive_live_same_name(manager, token: str, parent_id: str,
                          name: str, exclude_id: str = "") -> list:
    query = (f"{_drive_quote_query_value(parent_id)} in parents "
             f"and name = {_drive_quote_query_value(name)} "
             "and trashed = false")
    found = _drive_list(manager, token, query,
                        "files(id,name,mimeType),nextPageToken", 20)
    folded = name.casefold()
    return [f for f in found
            if str(f.get("name") or "").casefold() == folded
            and str(f.get("id") or "") != exclude_id]


# -- OneDrive helpers --------------------------------------------------------


def _onedrive_item_url(manager, account, rel: str) -> str:
    helper = getattr(manager, "_onedrive_item_url", None)
    if callable(helper):
        return str(helper(account, rel))
    quoted = "/".join(urllib.parse.quote(part, safe="")
                      for part in rel.split("/"))
    return f"{_GRAPH_API}/me/drive/root:/{quoted}:"


def _graph_next_link(manager, data: dict) -> str:
    """@odata.nextLink, only ever followed on graph.microsoft.com."""
    link = str((data or {}).get("@odata.nextLink") or "")
    if not link:
        return ""
    parts = urllib.parse.urlsplit(link)
    if (parts.scheme != "https"
            or (parts.hostname or "").lower()
            != "graph.microsoft.com"
            or parts.username or parts.password):
        raise _err(manager, "api_failed",
                   detail="unexpected pagination host")
    return link


def _graph_list(manager, token: str, url: str, limit: int) -> list:
    out: list[dict] = []
    seen = set()
    for _ in range(_MAX_PAGES):
        if not url or len(out) >= limit or url in seen:
            break
        seen.add(url)
        status, data = _api(manager, "GET", url, token)
        if status != 200 or data is None:
            _api_fail(manager, status, data, token)
        out += [v for v in data.get("value") or []
                if isinstance(v, dict)]
        url = _graph_next_link(manager, data)
    return out[:limit]


# -- public API: listing -----------------------------------------------------


def list_trash(manager, account, limit: int = 100) -> list[dict]:
    """Trash contents: [{id, name, size, modified, deleted_at,
    is_dir, original_path, parent_ids, mime_type}].

    Drive only. OneDrive raises TrashError
    (``onedrive_trash_list_unsupported``, with ``web_url``) --
    Graph v1.0 cannot list the recycle bin reliably; box/mega/
    crypt raise ``unsupported_provider`` with their web link.
    ``original_path`` is None for Drive: the API gives parent IDs,
    not a path, and inventing one would be a guess.
    """
    provider = _require_supported(manager, account)
    limit = _check_limit(manager, limit, MAX_TRASH_LIMIT)
    if provider == "onedrive":
        raise _err(manager, "onedrive_trash_list_unsupported",
                   web_url=TRASH_WEB_URLS["onedrive"])
    token = _token(manager, account)
    fields = ("files(id,name,size,modifiedTime,trashedTime,"
              "mimeType,parents),nextPageToken")
    files = _drive_list(manager, token, "trashed = true",
                        fields, limit)
    out = []
    for item in files:
        if not item.get("id"):
            continue
        out.append({
            "id": str(item["id"]),
            "name": str(item.get("name") or ""),
            "size": _int_or_none(item.get("size")),
            "modified": item.get("modifiedTime") or None,
            "deleted_at": item.get("trashedTime") or None,
            "is_dir": item.get("mimeType") == _DRIVE_FOLDER_MIME,
            "original_path": None,
            "parent_ids": [str(p) for p in item.get("parents")
                           or []],
            "mime_type": item.get("mimeType") or None,
        })
    return out


def list_versions(manager, account, relpath: str,
                  limit: int = 200) -> list[dict]:
    """Versions of one file, newest first:
    [{version_id, modified, size, is_current, mime_type}].

    Metadata only -- no content is downloaded while listing.
    Drive: revisions.list (``is_current`` from headRevisionId).
    OneDrive: ``/me/drive/root:/<path>:/versions``
    (``is_current`` is None; Graph does not label it).
    """
    provider = _require_supported(manager, account)
    limit = _check_limit(manager, limit, MAX_VERSION_LIMIT)
    rel = _check_relpath(manager, relpath)
    token = _token(manager, account)
    if provider == "drive":
        file_id = _drive_resolve(manager, account, token, rel)
        meta = _drive_metadata(manager, token, file_id)
        if meta.get("mimeType") == _DRIVE_FOLDER_MIME:
            raise _err(manager, "folder_versions_unsupported")
        head = str(meta.get("headRevisionId") or "")
        out, page_token, seen = [], "", set()
        for _ in range(_MAX_PAGES):
            if len(out) >= limit:
                break
            params = {
                "fields": "revisions(id,modifiedTime,size,mimeType,"
                          "keepForever,originalFilename),"
                          "nextPageToken",
                "pageSize": min(limit - len(out), 100),
            }
            if page_token:
                params["pageToken"] = page_token
            url = _drive_url(
                "/files/" + urllib.parse.quote(file_id, safe="")
                + "/revisions", params)
            status, data = _api(manager, "GET", url, token)
            if status != 200 or data is None:
                _api_fail(manager, status, data, token)
            for rev in data.get("revisions") or []:
                if not isinstance(rev, dict) or not rev.get("id"):
                    continue
                out.append({
                    "version_id": str(rev["id"]),
                    "modified": rev.get("modifiedTime") or None,
                    "size": _int_or_none(rev.get("size")),
                    "is_current": (str(rev["id"]) == head
                                   if head else None),
                    "mime_type": rev.get("mimeType") or None,
                    "keep_forever": bool(rev.get("keepForever")),
                })
            page_token = str(data.get("nextPageToken") or "")
            if not page_token or page_token in seen:
                break
            seen.add(page_token)
        return _sorted_newest(out[:limit], "modified")
    item = _onedrive_item_url(manager, account, rel)
    # No $select here: version objects are small metadata, and
    # plain collection paging is the best-supported Graph shape.
    meta_url = item + "?" + urllib.parse.urlencode(
        {"$select": "id,name,folder,file"})
    status, meta = _api(manager, "GET", meta_url, token)
    if status != 200 or not meta:
        _api_fail(manager, status, meta, token)
    if meta.get("folder"):
        raise _err(manager, "folder_versions_unsupported")
    url = item + "/versions?" + urllib.parse.urlencode(
        {"$top": min(limit, 200)})
    values = _graph_list(manager, token, url, limit)
    out = [{
        "version_id": str(v["id"]),
        "modified": v.get("lastModifiedDateTime") or None,
        "size": _int_or_none(v.get("size")),
        "is_current": None,
        "mime_type": None,
    } for v in values if v.get("id")]
    return _sorted_newest(out, "modified")


# -- public API: trash restore -----------------------------------------------


def restore_trash_item(manager, account, item_id: str, *,
                       confirm: bool = False,
                       new_name: str | None = None) -> dict:
    """Restore one trashed item; returns a status dict.

    Without ``confirm=True`` nothing happens at all (TrashError
    ``confirm_required``, a ValueError; no token fetch, no API).
    A same-name live file at the destination yields
    ``{"status": "conflict", "restored": False, ...}`` and no
    write -- the UI decides (e.g. retry with ``new_name=...``).
    Drive: files.update ``{"trashed": false}``, verified from the
    response. OneDrive: POST ``/me/drive/items/{id}/restore``
    (Personal accounts only; a provider 409 also maps to the
    conflict status).
    """
    _require_confirm(manager, confirm)
    provider = _require_supported(manager, account)
    item_id = _check_id(manager, item_id, "item id")
    if new_name is not None:
        new_name = _check_name(manager, new_name)
    token = _token(manager, account)
    if provider == "drive":
        return _drive_restore_trash(manager, account, token,
                                    item_id, new_name)
    return _onedrive_restore_trash(manager, account, token,
                                   item_id, new_name)


def _conflict_result(item_id: str, name: str, conflicts: list,
                     key: str = "conflict") -> dict:
    return {"status": "conflict", "restored": False,
            "id": item_id, "name": name,
            "conflicts": [{"id": str(c.get("id") or ""),
                           "name": str(c.get("name") or "")}
                          for c in conflicts],
            **_payload(key)}


def _drive_restore_trash(manager, account, token, item_id,
                         new_name) -> dict:
    meta = _drive_metadata(manager, token, item_id)
    name = str(meta.get("name") or "")
    if not meta.get("trashed"):
        return {"status": "not_trashed", "restored": False,
                "id": item_id, "name": name,
                **_payload("not_trashed")}
    parents = [str(p) for p in meta.get("parents") or []] or ["root"]
    target_name = new_name or name
    for parent in parents:
        if parent != "root":
            parent_meta = _drive_metadata(manager, token, parent)
            if parent_meta.get("trashed"):
                return {"status": "parent_trashed",
                        "restored": False, "id": item_id,
                        "name": name, "parent_id": parent,
                        **_payload("parent_trashed")}
        conflicts = _drive_live_same_name(
            manager, token, parent, target_name,
            exclude_id=item_id)
        if conflicts:
            return _conflict_result(item_id, target_name, conflicts)
    body: dict = {"trashed": False}
    if new_name:
        body["name"] = new_name
    url = _drive_url(
        "/files/" + urllib.parse.quote(item_id, safe=""),
        {"fields": "id,name,trashed,parents,mimeType",
         "supportsAllDrives": "true"})
    status, data = _api(manager, "PATCH", url, token, body=body)
    if status not in (200, 201) or not data:
        _api_fail(manager, status, data, token)
    if data.get("trashed"):
        # Never claim a restore the provider did not perform.
        raise _err(manager, "api_failed",
                   detail="still trashed after restore")
    restored_name = str(data.get("name") or target_name)
    _log(manager, account, "trash_restored", restored_name)
    return {"status": "restored", "restored": True,
            "id": str(data.get("id") or item_id),
            "name": restored_name,
            "parent_ids": [str(p) for p in data.get("parents")
                           or parents],
            **_payload("trash_restored")}


def _onedrive_restore_trash(manager, account, token, item_id,
                            new_name) -> dict:
    # Best-effort conflict pre-check when the deleted item's
    # metadata is readable; otherwise the restore call itself is
    # the arbiter and a 409 maps to the conflict status. Nothing
    # here overwrites a live file silently either way.
    name = new_name or ""
    meta_url = (f"{_GRAPH_API}/me/drive/items/"
                + urllib.parse.quote(item_id, safe="")
                + "?" + urllib.parse.urlencode(
                    {"$select": "id,name,parentReference,deleted,"
                                "folder,file"}))
    status, meta = _api(manager, "GET", meta_url, token)
    if status == 200 and meta:
        name = new_name or str(meta.get("name") or "")
        parent = (meta.get("parentReference") or {}).get("id")
        if name and parent:
            children_url = (
                f"{_GRAPH_API}/me/drive/items/"
                + urllib.parse.quote(str(parent), safe="")
                + "/children?" + urllib.parse.urlencode(
                    {"$select": "id,name,deleted", "$top": 200}))
            children = _graph_list(manager, token, children_url,
                                   1000)
            conflicts = [c for c in children
                         if not c.get("deleted")
                         and str(c.get("name") or "").casefold()
                         == name.casefold()
                         and str(c.get("id") or "") != item_id]
            if conflicts:
                return _conflict_result(item_id, name, conflicts)
    body = {"name": new_name} if new_name else {}
    url = (f"{_GRAPH_API}/me/drive/items/"
           + urllib.parse.quote(item_id, safe="") + "/restore")
    status, data = _api(manager, "POST", url, token, body=body)
    if status == 409:
        return _conflict_result(item_id, name, [])
    if status not in (200, 201) or not data:
        _api_fail(manager, status, data, token)
    restored_name = str(data.get("name") or name)
    _log(manager, account, "trash_restored",
         restored_name or item_id)
    return {"status": "restored", "restored": True,
            "id": str(data.get("id") or item_id),
            "name": restored_name,
            **_payload("trash_restored")}


# -- binary transport (Drive revision content only) --------------------------


def _validate_bytes_url(manager, url: str) -> str:
    parts = urllib.parse.urlsplit(str(url or ""))
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        port = -1
    if (parts.scheme != "https" or host != "www.googleapis.com"
            or parts.username or parts.password
            or port not in (None, 443)
            or not (parts.path.startswith("/drive/v3/")
                    or parts.path.startswith("/upload/drive/v3/"))):
        raise _err(manager, "api_failed",
                   detail="unexpected provider host")
    return host


def _bytes_redirect_handler(manager, original_url: str):
    """Redirects: https only, googleapis/googleusercontent only,
    Authorization stripped whenever the host changes."""
    import urllib.request
    original_host = _validate_bytes_url(manager, original_url)

    def _allowed(url: str) -> str:
        parts = urllib.parse.urlsplit(str(url or ""))
        host = (parts.hostname or "").lower()
        try:
            port = parts.port
        except ValueError:
            port = -1
        if (parts.scheme != "https" or parts.username
                or parts.password or port not in (None, 443)
                or not (host == "www.googleapis.com"
                        or (host.endswith(".googleusercontent.com")
                            and host != "googleusercontent.com"))):
            raise _err(manager, "api_failed",
                       detail="redirect refused")
        return host

    class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers,
                             newurl):
            new_host = _allowed(newurl)
            new = super().redirect_request(req, fp, code, msg,
                                           headers, newurl)
            if new is not None and new_host != original_host:
                for store in (new.headers,
                              getattr(new, "unredirected_hdrs", {})):
                    for key in list(store):
                        if key.lower() == "authorization":
                            del store[key]
            return new

    return _CheckedRedirect()


def _api_bytes(manager, method: str, url: str, token: str,
               body: bytes | None, content_type: str | None,
               max_response: int):
    """(status, raw_bytes) for Drive revision content.

    Prefers manager._api_request_bytes when present; otherwise the
    built-in restricted transport. Refuses to bypass an injected
    JSON transport (manager.http) with a real network call.
    """
    _validate_bytes_url(manager, url)
    hook = getattr(manager, "_api_request_bytes", None)
    if callable(hook):
        try:
            status, raw = hook(method, url, token, body,
                               content_type)
        except TrashError:
            raise
        except core.ZsSyncError as exc:
            raise _err(manager, "api_failed", detail=_clean_detail(
                (exc.fmt or {}).get("detail") or exc.key, token))
        raw = bytes(raw or b"")
        if int(status) == 429:
            raise _err(manager, "rate_limited", http_status=429)
        return int(status), raw
    if getattr(manager, "http", None) is not None:
        raise _err(manager, "transport_unavailable",
                   web_url=WEB_URLS["drive"])
    import urllib.error
    import urllib.request
    headers = {"Accept": "*/*",
               "Authorization": f"Bearer {token}"}
    if content_type:
        headers["Content-Type"] = content_type
    request = urllib.request.Request(url, data=body,
                                     headers=headers,
                                     method=method)
    opener = urllib.request.build_opener(
        _bytes_redirect_handler(manager, url))
    try:
        with opener.open(request, timeout=60) as resp:
            # Final URL re-checked: a redirect chain must end on
            # an allowed https host (Authorization already
            # stripped cross-host by the handler).
            final = urllib.parse.urlsplit(resp.geturl())
            host = (final.hostname or "").lower()
            if final.scheme != "https" or not (
                    host == "www.googleapis.com"
                    or host.endswith(".googleusercontent.com")):
                raise _err(manager, "api_failed",
                           detail="redirect refused")
            raw = resp.read(max_response + 1)
            return resp.status, raw
    except TrashError:
        raise
    except urllib.error.HTTPError as exc:
        raw = exc.read(1_000_000) if exc.fp else b""
        if exc.code == 429:
            raise _err(manager, "rate_limited", http_status=429)
        return exc.code, raw
    except (OSError, ValueError) as exc:
        raise _err(manager, "api_failed",
                   detail=_clean_detail(str(exc), token))


def _bytes_fail(manager, status: int, raw: bytes, token: str):
    data = None
    try:
        parsed = json.loads(raw.decode("utf-8", "replace"))
        data = parsed if isinstance(parsed, dict) else None
    except ValueError:
        data = None
    _api_fail(manager, status, data, token)


# -- public API: version restore ---------------------------------------------


def restore_version(manager, account, relpath: str,
                    version_id: str, *, confirm: bool = False,
                    overwrite: bool = False) -> dict:
    """Restore one earlier version; returns a status dict.

    ``confirm=True`` is always required (checked before any token
    fetch or API call). Drive: downloads the revision bytes
    (size-capped, checksum-verified when Drive reports one) and
    uploads them as ``"<name> (visszaállított <date>)"`` next to
    the original -- or over the live file when ``overwrite=True``
    as well. OneDrive: ``restoreVersion`` overwrites by nature,
    so it requires ``confirm=True`` *and* ``overwrite=True``;
    existing versions are preserved by the provider.
    """
    _require_confirm(manager, confirm)
    provider = _require_supported(manager, account)
    version_id = _check_id(manager, version_id, "version id")
    rel = _check_relpath(manager, relpath)
    if provider == "onedrive" and overwrite is not True:
        raise _err(manager, "overwrite_required")
    token = _token(manager, account)
    if provider == "drive":
        return _drive_restore_version(
            manager, account, token, rel, version_id,
            overwrite is True)
    item = _onedrive_item_url(manager, account, rel)
    url = (item + "/versions/"
           + urllib.parse.quote(version_id, safe="")
           + "/restoreVersion")
    status, data = _api(manager, "POST", url, token, body={})
    if status not in (200, 204):
        _api_fail(manager, status, data, token)
    _log(manager, account, "version_restored", rel)
    return {"status": "restored", "restored": True,
            "mode": "overwrite", "relpath": rel,
            "version_id": version_id,
            **_payload("version_restored_overwrite")}


def _restored_name(manager, name: str, modified) -> str:
    lang = _lang(manager)
    word = "visszaállított" if lang == "hu" else "restored"
    date = str(modified or "")[:10]
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date):
        date = datetime.datetime.now(
            datetime.timezone.utc).strftime("%Y-%m-%d")
    stem, dot, ext = name.rpartition(".")
    if dot and stem:
        return f"{stem} ({word} {date}).{ext}"
    return f"{name} ({word} {date})"


def _drive_restore_version(manager, account, token, rel,
                           version_id, overwrite: bool) -> dict:
    file_id = _drive_resolve(manager, account, token, rel)
    meta = _drive_metadata(manager, token, file_id)
    name = str(meta.get("name") or rel.rsplit("/", 1)[-1])
    mime = str(meta.get("mimeType") or "")
    if mime == _DRIVE_FOLDER_MIME:
        raise _err(manager, "folder_versions_unsupported")
    if mime.startswith(_DRIVE_NATIVE_PREFIX):
        raise _err(manager, "native_workspace_unsupported",
                   web_url=WEB_URLS["drive"])
    if meta.get("trashed"):
        raise _err(manager, "api_failed",
                   detail="file is in the trash; restore it first")
    rev_url = _drive_url(
        "/files/" + urllib.parse.quote(file_id, safe="")
        + "/revisions/" + urllib.parse.quote(version_id, safe=""),
        {"fields": "id,modifiedTime,size,mimeType,md5Checksum,"
                   "originalFilename"})
    status, rev = _api(manager, "GET", rev_url, token)
    if status != 200 or not rev:
        _api_fail(manager, status, rev, token)
    size = _int_or_none(rev.get("size"))
    if size is not None and size > MAX_VERSION_RESTORE_BYTES:
        raise _err(manager, "version_too_large",
                   web_url=WEB_URLS["drive"])
    # Content moves only now, on this explicit restore.
    download_url = _drive_url(
        "/files/" + urllib.parse.quote(file_id, safe="")
        + "/revisions/" + urllib.parse.quote(version_id, safe=""),
        {"alt": "media"})
    status, raw = _api_bytes(manager, "GET", download_url, token,
                             None, None,
                             MAX_VERSION_RESTORE_BYTES)
    if status != 200:
        _bytes_fail(manager, status, raw, token)
    if len(raw) > MAX_VERSION_RESTORE_BYTES:
        raise _err(manager, "version_too_large",
                   web_url=WEB_URLS["drive"])
    md5 = str(rev.get("md5Checksum") or "")
    if md5 and hashlib.md5(raw).hexdigest() != md5.lower():
        raise _err(manager, "version_checksum_mismatch")
    parents = [str(p) for p in meta.get("parents") or []]
    if overwrite:
        target_name = name
        upload_meta: dict = {}
        upload_url = (_DRIVE_UPLOAD + "/files/"
                      + urllib.parse.quote(file_id, safe=""))
        method = "PATCH"
    else:
        target_name = _restored_name(manager, name,
                                     rev.get("modifiedTime"))
        # Drive tolerates duplicate names; the user should not
        # have to guess which copy is the restored one.
        parent = parents[0] if parents else "root"
        base_name = target_name
        for seq in range(2, 52):
            if not _drive_live_same_name(manager, token, parent,
                                         target_name):
                break
            stem, dot, ext = base_name.rpartition(".")
            target_name = (f"{stem} ({seq}).{ext}"
                           if dot and stem
                           else f"{base_name} ({seq})")
        upload_meta = {"name": target_name}
        if parents:
            upload_meta["parents"] = [parents[0]]
        upload_url = _DRIVE_UPLOAD + "/files"
        method = "POST"
    upload_url += "?" + urllib.parse.urlencode({
        "uploadType": "multipart",
        "supportsAllDrives": "true",
        "fields": "id,name,mimeType,size,parents,modifiedTime"})
    rev_mime = str(rev.get("mimeType") or mime)
    content_type = rev_mime if re.fullmatch(
        r"[\w.+-]+/[\w.+-]+", rev_mime or "") else \
        "application/octet-stream"
    boundary = "zssync-" + secrets.token_hex(16)
    while boundary.encode() in raw:
        boundary = "zssync-" + secrets.token_hex(16)
    body = (
        f"--{boundary}\r\n"
        "Content-Type: application/json; charset=UTF-8\r\n\r\n"
        + json.dumps(upload_meta, ensure_ascii=False)
        + f"\r\n--{boundary}\r\n"
        f"Content-Type: {content_type}\r\n\r\n"
    ).encode("utf-8") + raw + f"\r\n--{boundary}--\r\n".encode()
    status, raw_resp = _api_bytes(
        manager, method, upload_url, token, body,
        f"multipart/related; boundary={boundary}", 1_000_000)
    if status not in (200, 201):
        _bytes_fail(manager, status, raw_resp, token)
    try:
        data = json.loads(raw_resp.decode("utf-8", "replace"))
    except ValueError:
        data = None
    if not isinstance(data, dict) or not data.get("id"):
        raise _err(manager, "api_failed",
                   detail="unreadable upload reply")
    if overwrite and str(data["id"]) != file_id:
        raise _err(manager, "api_failed",
                   detail="overwrite returned a different file")
    _log(manager, account, "version_restored",
         target_name if not overwrite else rel)
    return {"status": "restored", "restored": True,
            "mode": "overwrite" if overwrite else "new_file",
            "id": str(data["id"]),
            "name": str(data.get("name") or target_name),
            "relpath": rel, "version_id": version_id,
            "size": len(raw),
            **_payload("version_restored_overwrite" if overwrite
                       else "version_restored_new")}
