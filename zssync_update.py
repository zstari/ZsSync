#!/usr/bin/env python3
"""ZsSync update notification backend (Qt-free, unit-testable).

One telemetry-free GET to the GitHub Releases API asking for the
latest published release of ZsSync itself:

    GET https://api.github.com/repos/zstari/ZsSync/releases/latest

Privacy / security rules (same spirit as zssync_core/zssync_accounts):

* The host is fixed: https + ``api.github.com`` only, checked on the
  initial URL, on every redirect target and on the final URL.
  Redirects to any other host are refused, never followed.
* No user data leaves the machine: no account, no file names, no
  machine id, no token. The only identifying header is
  ``User-Agent: ZsSync/<version>`` (GitHub requires a User-Agent).
* Timeout and a hard response-size cap; the body is parsed as JSON
  and only ``tag_name`` / ``html_url`` are read.
* ``release_url`` is returned only if it is exactly an https
  ``github.com/zstari/ZsSync/...`` URL; anything else (missing,
  foreign host, credentials in the URL, non-standard port) is
  replaced by the fixed releases page, never echoed back.
* Reporting never downloads anything. Downloading/installing a
  newer release happens only through ``download_update`` /
  ``launch_installer``, which the UI calls only after the user
  explicitly chose "Install" (item 54): fixed GitHub hosts,
  size + SHA256 (when the release provides a digest) + package
  name/version verification, then the system installer with its
  own password prompt (pkexec). Never silent, never a system
  update, never a password bypass.
* ``check_for_update`` never raises: every failure comes back as
  ``status="error"`` with a machine-readable ``error`` code.

Throttling / opt-out decision (documented for the UI wiring):

* ``enabled`` is the automatic-check setting. Automatic checks run
  at most once per ``CHECK_INTERVAL_SECONDS`` (24 h): if
  ``last_check_ts`` is younger than that, the result is
  ``status="throttled"`` and no request is made.
* ``force=True`` is the manual "Check for updates" button. A manual
  check ALWAYS runs: it bypasses the 24 h limit AND it runs even
  when the automatic check is switched off -- pressing the button is
  itself the user's consent for that one request. Switching the
  automatic check off therefore never disables the button.
* ``checked_at`` is the timestamp the caller should persist as the
  new ``last_check_ts``. After an actual request (success *or*
  error -- a failing network must not be hammered either) it is
  ``now``; when no request was made (disabled/throttled) it echoes
  ``last_check_ts`` unchanged, so persisting it blindly is safe.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import subprocess
import re
import time
import urllib.error
import urllib.parse
import urllib.request

logger = logging.getLogger(__name__)

#: The one and only endpoint this module ever talks to.
LATEST_RELEASE_API_URL = (
    "https://api.github.com/repos/zstari/ZsSync/releases/latest")
_API_HOST = "api.github.com"

#: Fixed fallback shown to the user when the API's html_url is
#: missing or not a trusted github.com/zstari/ZsSync URL.
RELEASES_PAGE_URL = "https://github.com/zstari/ZsSync/releases/latest"
_RELEASE_HOST = "github.com"
_RELEASE_PATH_PREFIX = "/zstari/ZsSync/"

#: Automatic checks: at most once a day.
CHECK_INTERVAL_SECONDS = 24 * 60 * 60
#: An update check must never hang the UI for long.
REQUEST_TIMEOUT_SECONDS = 10
#: Hard cap on the response body (a release JSON is a few KB; the
#: cap only exists so a hostile/broken endpoint cannot flood us).
MAX_RESPONSE_BYTES = 512 * 1024

_VERSION_RE = re.compile(r"^[vV]?(\d{1,9}(?:\.\d{1,9}){0,3})$")

#: Bilingual UI strings for the settings/about wiring. Keys and
#: wording intentionally match zssync_core.STRINGS so the UI can use
#: either table; this copy keeps the module usable stand-alone.
MESSAGES: dict[str, dict[str, str]] = {
    "hu": {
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
    },
    "en": {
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
    },
}


def tr(lang: str, key: str, **fmt) -> str:
    """Message lookup, same contract as zssync_core.tr."""
    table = MESSAGES.get(lang, MESSAGES["en"])
    text = table.get(key) or MESSAGES["en"].get(key) or key
    return text.format(**fmt) if fmt else text


class _UpdateError(Exception):
    """Internal failure carrying only a stable error code.

    Never carries a response body or exception text, so nothing
    untrusted or secret-bearing can leak into logs or the UI.
    """

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


# ---------------------------------------------------------------------------
# Versions
# ---------------------------------------------------------------------------

def parse_version(version) -> tuple[int, ...]:
    """Parse ``"0.5.10"`` / ``"v1.0.0"`` into a comparable tuple.

    Numeric components only (1-4 of them), optional ``v`` prefix,
    padded to at least three components so ``"1.0" == "1.0.0"``.
    Pre-release/build suffixes are rejected on purpose: the GitHub
    ``releases/latest`` endpoint never returns a pre-release, so a
    suffixed tag is treated as invalid instead of guessed at.
    Raises ValueError on anything unparsable.
    """
    text = str(version or "").strip()
    match = _VERSION_RE.match(text)
    if not match:
        raise ValueError(f"unparsable version: {text[:32]!r}")
    parts = tuple(int(p) for p in match.group(1).split("."))
    return parts + (0,) * max(0, 3 - len(parts))


def format_version(parts: tuple[int, ...]) -> str:
    """``(1, 0, 0)`` -> ``"1.0.0"`` (trailing zero padding trimmed
    back to at least three components)."""
    trimmed = list(parts)
    while len(trimmed) > 3 and trimmed[-1] == 0:
        trimmed.pop()
    while len(trimmed) < 3:
        trimmed.append(0)
    return ".".join(str(p) for p in trimmed)


def compare_versions(a, b) -> int:
    """-1 / 0 / 1 as version ``a`` is older / equal / newer than ``b``.

    Numeric comparison, so ``0.5.10 > 0.5.9`` (never lexicographic).
    Raises ValueError if either side is unparsable.
    """
    pa, pb = parse_version(a), parse_version(b)
    width = max(len(pa), len(pb))
    pa += (0,) * (width - len(pa))
    pb += (0,) * (width - len(pb))
    return (pa > pb) - (pa < pb)


#: Short alias, as named in the 1.0.0 API plan.
compare = compare_versions


# ---------------------------------------------------------------------------
# URL validation
# ---------------------------------------------------------------------------

def _url_parts(url):
    try:
        return urllib.parse.urlsplit(str(url or ""))
    except ValueError:
        return None


def _is_clean_https(parts, host: str) -> bool:
    if parts is None or parts.scheme != "https":
        return False
    if (parts.hostname or "").lower() != host:
        return False
    if parts.username or parts.password:
        return False
    try:
        port = parts.port
    except ValueError:
        return False
    return port in (None, 443)


def is_allowed_api_url(url) -> bool:
    """True only for https URLs on the fixed api.github.com host."""
    return _is_clean_https(_url_parts(url), _API_HOST)


def is_allowed_release_url(url) -> bool:
    """True only for https://github.com/zstari/ZsSync/... URLs."""
    parts = _url_parts(url)
    if not _is_clean_https(parts, _RELEASE_HOST):
        return False
    # Reject whitespace/control/backslash tricks outright; the path
    # prefix check is exact-case, matching the real repository.
    if any(ord(ch) <= 0x20 or ch == "\\" for ch in str(url)):
        return False
    return parts.path.startswith(_RELEASE_PATH_PREFIX)


def _validate_api_url(url) -> str:
    """Host of an API URL, or raise _UpdateError (audit-11 style:
    https + fixed host, no credentials, no non-standard port)."""
    if not is_allowed_api_url(url):
        raise _UpdateError("unexpected_host")
    return _API_HOST


# ---------------------------------------------------------------------------
# Default fetcher (urllib). Injectable for tests:
#   fetcher(url, headers, timeout, max_bytes) -> (status, body_bytes)
# It may raise OSError/TimeoutError for network failures; anything
# it raises is converted to an error result by check_for_update.
# ---------------------------------------------------------------------------

def _redirect_handler():
    """Redirect handler pinned to api.github.com.

    A redirect target must itself be https + api.github.com; any
    other host (or scheme downgrade) aborts the request instead of
    being followed. There is no Authorization header to leak, but
    the pin also stops a compromised endpoint from bouncing the
    check at an arbitrary internal/external address.
    """

    class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
        max_redirections = 5

        def redirect_request(self, req, fp, code, msg, headers,
                             newurl):
            _validate_api_url(newurl)  # raises _UpdateError
            return super().redirect_request(
                req, fp, code, msg, headers, newurl)

    return _CheckedRedirect()


def _read_capped(resp, max_bytes: int) -> bytes:
    """Read at most max_bytes; one byte more is an error, and the
    rest of the body is never pulled into memory."""
    length = resp.headers.get("Content-Length") if resp.headers else None
    try:
        if length is not None and int(length) > max_bytes:
            raise _UpdateError("response_too_large")
    except ValueError:
        pass  # unparsable header: the capped read below still guards
    raw = resp.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise _UpdateError("response_too_large")
    return raw


def _default_fetcher(url, headers, timeout, max_bytes):
    """One GET via urllib. Returns (status, body); HTTP error
    statuses are returned, not raised, mirroring _api_request."""
    _validate_api_url(url)
    request = urllib.request.Request(
        url, headers=dict(headers), method="GET")
    opener = urllib.request.build_opener(_redirect_handler())
    try:
        with opener.open(request, timeout=timeout) as resp:
            _validate_api_url(resp.geturl())
            return resp.status, _read_capped(resp, max_bytes)
    except urllib.error.HTTPError as exc:
        # e.g. 404 before the first release, 403 rate limit: report
        # the status, body capped and (by the caller) unparsed.
        try:
            raw = _read_capped(exc, max_bytes) if exc.fp else b""
        except _UpdateError:
            raw = b""
        return exc.code, raw


# ---------------------------------------------------------------------------
# The check itself
# ---------------------------------------------------------------------------

def _as_timestamp(value):
    """Float epoch seconds, or None for missing/invalid/<=0 values
    (0.0 is the settings default for "never checked")."""
    if isinstance(value, bool) or value is None:
        return None
    try:
        ts = float(value)
    except (TypeError, ValueError):
        return None
    return ts if ts > 0 else None


def _result(status, *, current_version=None, latest_version=None,
            release_url=None, checked_at=None, error=None,
            http_status=None, asset=None):
    message_key = {
        "update_available": "update_available",
        "up_to_date": "update_up_to_date",
        "error": "update_check_failed",
    }.get(status)
    return {
        "status": status,
        "current_version": current_version,
        "latest_version": latest_version,
        "release_url": release_url,
        "checked_at": checked_at,
        "error": error,
        "http_status": http_status,
        "message_key": message_key,
        "asset": asset,
    }


def check_for_update(current_version, *, enabled=True,
                     last_check_ts=None, now=None, fetcher=None,
                     force=False) -> dict:
    """Check GitHub for a newer ZsSync release. Never raises.

    Parameters:
        current_version: running version, e.g. core.__version__.
        enabled:         the automatic-check setting.
        last_check_ts:   epoch seconds of the last actual check
                         (settings.last_update_check_ts), or None/0.
        now:             epoch seconds; defaults to time.time().
        fetcher:         injectable transport for tests, see
                         _default_fetcher for the contract.
        force:           manual check: bypasses the 24 h limit and
                         runs even when ``enabled`` is False.

    Returns a dict:
        status:          "disabled" | "throttled" | "up_to_date" |
                         "update_available" | "error"
        current_version: normalized running version (or None if the
                         given one was unparsable)
        latest_version:  normalized latest version, else None
        release_url:     trusted https://github.com/zstari/ZsSync/...
                         URL on success, else None
        checked_at:      persist this as the new last_check_ts
                         (see module docstring)
        error:           stable error code when status == "error":
                         invalid_current_version, unexpected_host,
                         timeout, network_error, http_error,
                         response_too_large, invalid_json,
                         invalid_response, invalid_version
        http_status:     HTTP status when error == "http_error"
        message_key:     MESSAGES/STRINGS key for the UI, or None
    """
    last = _as_timestamp(last_check_ts)
    moment = _as_timestamp(now)
    if moment is None:
        moment = time.time()

    try:
        current = parse_version(current_version)
    except ValueError:
        return _result("error", checked_at=last,
                       error="invalid_current_version")
    current_text = format_version(current)

    if not force:
        if not enabled:
            return _result("disabled", current_version=current_text,
                           checked_at=last)
        if last is not None and moment - last < CHECK_INTERVAL_SECONDS:
            # Includes last in the future (clock moved backwards):
            # stay quiet rather than check more often than daily.
            return _result("throttled", current_version=current_text,
                           checked_at=last)

    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": f"ZsSync/{current_text}",
    }
    fetch = fetcher if fetcher is not None else _default_fetcher
    try:
        _validate_api_url(LATEST_RELEASE_API_URL)
        status, raw = fetch(LATEST_RELEASE_API_URL, headers,
                            REQUEST_TIMEOUT_SECONDS, MAX_RESPONSE_BYTES)
    except _UpdateError as exc:
        return _error_result(current_text, moment, exc.code)
    except TimeoutError:  # socket.timeout is an alias
        return _error_result(current_text, moment, "timeout")
    except Exception:
        # URLError/OSError from urllib, or anything an injected
        # fetcher raises: one calm error code, no detail echoed.
        return _error_result(current_text, moment, "network_error")

    if not isinstance(status, int) or isinstance(status, bool):
        return _error_result(current_text, moment, "invalid_response")
    if status != 200:
        return _error_result(current_text, moment, "http_error",
                             http_status=status)
    if isinstance(raw, str):
        raw = raw.encode("utf-8", "replace")
    if not isinstance(raw, (bytes, bytearray)):
        return _error_result(current_text, moment, "invalid_response")
    if len(raw) > MAX_RESPONSE_BYTES:
        return _error_result(current_text, moment, "response_too_large")
    try:
        data = json.loads(bytes(raw).decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return _error_result(current_text, moment, "invalid_json")
    if not isinstance(data, dict):
        return _error_result(current_text, moment, "invalid_response")

    try:
        latest = parse_version(data.get("tag_name"))
    except ValueError:
        return _error_result(current_text, moment, "invalid_version")
    latest_text = format_version(latest)

    html_url = data.get("html_url")
    release_url = (html_url if is_allowed_release_url(html_url)
                   else RELEASES_PAGE_URL)
    newer = compare_versions(latest_text, current_text) > 0
    result = _result(
        "update_available" if newer else "up_to_date",
        current_version=current_text, latest_version=latest_text,
        release_url=release_url, checked_at=moment,
        asset=select_package_asset(data, latest_text) if newer
        else None)
    logger.info("update check: %s (current=%s latest=%s)",
                result["status"], current_text, latest_text)
    return result


def _error_result(current_text, moment, code, http_status=None):
    logger.info("update check failed: %s", code)
    return _result("error", current_version=current_text,
                   checked_at=moment, error=code,
                   http_status=http_status)


# ---------------------------------------------------------------------------
# Download + install (item 54): only after the user chose "Install".
# ---------------------------------------------------------------------------

#: Release assets are served from github.com and redirected to
#: GitHub's asset hosts; anything else is refused.
_DOWNLOAD_HOSTS = frozenset({
    "github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
})
DOWNLOAD_TIMEOUT_SECONDS = 120
MAX_PACKAGE_BYTES = 200 * 1024 * 1024
_PACKAGE_RE = re.compile(r"^zssync_(\d+\.\d+\.\d+)_amd64\.deb$")


def is_allowed_download_url(url) -> bool:
    parts = _url_parts(url)
    if parts is None or parts.scheme != "https":
        return False
    if (parts.hostname or "").lower() not in _DOWNLOAD_HOSTS:
        return False
    if parts.username or parts.password:
        return False
    try:
        port = parts.port
    except ValueError:
        return False
    if port not in (None, 443):
        return False
    return not any(ord(ch) <= 0x20 or ch == "\\" for ch in str(url))


def select_package_asset(data, version_text):
    """Pick the zssync_<version>_amd64.deb asset from release JSON.

    Returns dict(name, url, size, sha256) or None. The name must
    match the announced version exactly; the URL must be a trusted
    GitHub download URL; size must be sane. ``digest`` (GitHub API
    "sha256:<hex>") is used when present and well-formed.
    """
    if not isinstance(data, dict):
        return None
    expected = f"zssync_{version_text}_amd64.deb"
    for asset in data.get("assets") or []:
        if not isinstance(asset, dict):
            continue
        if asset.get("name") != expected:
            continue
        url = asset.get("browser_download_url")
        if not is_allowed_download_url(url):
            return None
        # The download path must name this repo and this file.
        path = _url_parts(url).path
        if not path.startswith("/zstari/ZsSync/releases/download/"):
            return None
        if not path.endswith("/" + expected):
            return None
        size = asset.get("size")
        if (not isinstance(size, int) or isinstance(size, bool)
                or size <= 0 or size > MAX_PACKAGE_BYTES):
            return None
        digest = str(asset.get("digest") or "")
        sha256 = None
        if digest.startswith("sha256:"):
            candidate = digest[7:].strip().lower()
            if re.fullmatch(r"[0-9a-f]{64}", candidate):
                sha256 = candidate
        return {"name": expected, "url": url, "size": size,
                "sha256": sha256, "version": version_text}
    return None


def _download_redirect_handler():
    class _CheckedRedirect(urllib.request.HTTPRedirectHandler):
        max_redirections = 5

        def redirect_request(self, req, fp, code, msg, headers,
                             newurl):
            if not is_allowed_download_url(newurl):
                raise _UpdateError("unexpected_host")
            return super().redirect_request(
                req, fp, code, msg, headers, newurl)

    return _CheckedRedirect()


def _default_downloader(url, dest_path, timeout, max_bytes,
                        progress=None, cancelled=None):
    """Stream url to dest_path (a .part file). Returns byte count.

    progress(done, total_or_None) and cancelled() -> bool are
    optional UI hooks; cancellation raises _UpdateError("cancelled").
    """
    if not is_allowed_download_url(url):
        raise _UpdateError("unexpected_host")
    request = urllib.request.Request(
        url, headers={"User-Agent": "ZsSync-update"}, method="GET")
    opener = urllib.request.build_opener(_download_redirect_handler())
    total = None
    done = 0
    with opener.open(request, timeout=timeout) as resp:
        if not is_allowed_download_url(resp.geturl()):
            raise _UpdateError("unexpected_host")
        if resp.status != 200:
            raise _UpdateError("http_error")
        length = resp.headers.get("Content-Length") if resp.headers else None
        try:
            total = int(length) if length is not None else None
        except ValueError:
            total = None
        if total is not None and total > max_bytes:
            raise _UpdateError("response_too_large")
        with open(dest_path, "wb") as fh:
            while True:
                if cancelled is not None and cancelled():
                    raise _UpdateError("cancelled")
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                done += len(chunk)
                if done > max_bytes:
                    raise _UpdateError("response_too_large")
                fh.write(chunk)
                if progress is not None:
                    progress(done, total)
    return done


def verify_package_file(path, version_text, *, runner=None,
                        which=None):
    """True iff the .deb is package zssync, exactly version_text,
    architecture amd64 (dpkg-deb --field; no shell)."""
    which = which or shutil.which
    dpkg_deb = which("dpkg-deb")
    if not dpkg_deb:
        return False
    run = runner or subprocess.run
    try:
        res = run([dpkg_deb, "--field", str(path),
                   "Package", "Version", "Architecture"],
                  capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return False
    if getattr(res, "returncode", 1) != 0:
        return False
    fields = {}
    for line in str(getattr(res, "stdout", "") or "").splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            fields[key.strip()] = value.strip()
    return (fields.get("Package") == "zssync"
            and fields.get("Version") == version_text
            and fields.get("Architecture") == "amd64")


def download_update(asset, dest_dir, *, downloader=None,
                    verifier=None, progress=None, cancelled=None):
    """Download + verify the package. Never raises.

    Returns {status: "ok"|"error", path, error}. On any failure the
    partial file is deleted; a verified file is renamed into place
    atomically inside dest_dir (0700).
    """
    try:
        version_text = format_version(parse_version(
            (asset or {}).get("version")))
    except ValueError:
        return {"status": "error", "path": None,
                "error": "invalid_version"}
    name = str((asset or {}).get("name") or "")
    match = _PACKAGE_RE.match(name)
    if not match or match.group(1) != version_text:
        return {"status": "error", "path": None,
                "error": "package_mismatch"}
    url = (asset or {}).get("url")
    if not is_allowed_download_url(url):
        return {"status": "error", "path": None,
                "error": "unexpected_host"}
    expected_size = (asset or {}).get("size")
    expected_sha = (asset or {}).get("sha256")
    dest_dir = str(dest_dir)
    part_path = os.path.join(dest_dir, name + ".part")
    final_path = os.path.join(dest_dir, name)
    fetch = downloader if downloader is not None else _default_downloader
    try:
        os.makedirs(dest_dir, mode=0o700, exist_ok=True)
        try:
            os.chmod(dest_dir, 0o700)
        except OSError:
            pass
        for stale in (part_path, final_path):
            try:
                os.unlink(stale)
            except OSError:
                pass
        size = fetch(url, part_path, DOWNLOAD_TIMEOUT_SECONDS,
                     MAX_PACKAGE_BYTES, progress=progress,
                     cancelled=cancelled)
        actual_size = os.path.getsize(part_path)
        if size != actual_size:
            raise _UpdateError("size_mismatch")
        if expected_size is not None and actual_size != expected_size:
            raise _UpdateError("size_mismatch")
        if expected_sha:
            digest = hashlib.sha256()
            with open(part_path, "rb") as fh:
                for chunk in iter(lambda: fh.read(256 * 1024), b""):
                    digest.update(chunk)
            if digest.hexdigest() != expected_sha:
                raise _UpdateError("checksum_mismatch")
        with open(part_path, "rb") as fh:
            if fh.read(8) != b"!<arch>\n":
                raise _UpdateError("package_mismatch")
        verify = verifier if verifier is not None else verify_package_file
        if not verify(part_path, version_text):
            raise _UpdateError("package_mismatch")
        os.replace(part_path, final_path)
        logger.info("update package downloaded and verified: %s "
                    "(%d bytes, sha256 %s)", name, actual_size,
                    "checked" if expected_sha else "not provided")
        return {"status": "ok", "path": final_path, "error": None}
    except _UpdateError as exc:
        code = exc.code
    except TimeoutError:
        code = "timeout"
    except Exception:
        code = "network_error"
    for stale in (part_path,):
        try:
            os.unlink(stale)
        except OSError:
            pass
    logger.info("update download failed: %s", code)
    return {"status": "error", "path": None, "error": code}


def install_command(package_path, *, which=None):
    """System installer command with its own password prompt.

    pkexec + dpkg -i: installs exactly this verified package,
    never a system update, never a password bypass. Returns None
    when pkexec/dpkg are unavailable (honest failure).
    """
    which = which or shutil.which
    pkexec, dpkg = which("pkexec"), which("dpkg")
    if not pkexec or not dpkg:
        return None
    return [pkexec, dpkg, "-i", str(package_path)]


def launch_installer(package_path, *, popen=None, which=None,
                     relaunch=("zssync",), log_path=None):
    """Start a detached helper: wait for this process to exit
    (prerm refuses upgrade under a running instance), run the
    installer with password prompt, then relaunch ZsSync whether
    the install succeeded or was cancelled. Returns True/False.
    """
    cmd = install_command(package_path, which=which)
    if cmd is None:
        logger.warning("update install: pkexec/dpkg unavailable")
        return False
    import shlex
    install = " ".join(shlex.quote(part) for part in cmd)
    relaunch_cmd = " ".join(shlex.quote(str(part))
                             for part in relaunch) or "zssync"
    log_redirect = ""
    if log_path:
        log_redirect = f" >> {shlex.quote(str(log_path))} 2>&1"
    script = (
        "sleep 1; "
        f"{install}{log_redirect}; "
        f"exec {relaunch_cmd} >/dev/null 2>&1")
    spawn = popen if popen is not None else subprocess.Popen
    try:
        spawn(["/bin/sh", "-c", script],
              stdin=subprocess.DEVNULL,
              stdout=subprocess.DEVNULL,
              stderr=subprocess.DEVNULL,
              start_new_session=True, close_fds=True)
    except OSError:
        logger.warning("update install: helper failed to start")
        return False
    logger.info("update install helper started for %s",
                os.path.basename(str(package_path)))
    return True
