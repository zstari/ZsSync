#!/usr/bin/env python3
"""Sleep protection that actually subscribes (item 52).

Live failure (2026-12-25, a Mint machine, 0.5.10): the QtDBus
``QDBusConnection.systemBus().connect(...)`` for logind
``PrepareForSleep`` returned False, so no watch and no delay
inhibitor ever existed; suspend then froze on the FUSE mounts.
The reason was only debug-logged, so nobody saw it.

This module uses two proven, dependency-free mechanisms instead:

- Signal: ``gdbus monitor --system`` filtered to logind, parsed
  line by line in a reader thread. ``PrepareForSleep(true/false)``
  is unambiguous in its output.
- Delay inhibitor: ``systemd-inhibit --what=sleep --mode=delay``
  holding ``sleep infinity``; releasing = terminating that child.
  Delay, never block: logind waits a short window, then sleeps
  regardless, so ZsSync can never hold sleep hostage.

Every failure returns a concrete reason string for the log and the
UI warning; nothing fails silently. Subprocess argument lists
only, no shell, no secrets anywhere near this.
"""

from __future__ import annotations

import logging
import re
import shutil
import subprocess
import threading

log = logging.getLogger("zssync")

MONITOR_CMD = ["gdbus", "monitor", "--system",
               "--dest", "org.freedesktop.login1",
               "--object-path", "/org/freedesktop/login1"]
INHIBITOR_CMD = ["systemd-inhibit", "--what=sleep", "--mode=delay",
                 "--who=ZsSync",
                 "--why=Orderly ZsSync mount shutdown before sleep",
                 "sleep", "infinity"]

_PREPARE_RE = re.compile(
    r"PrepareForSleep\s*\(\s*(true|false)\s*,?\s*\)", re.IGNORECASE)


def parse_prepare_for_sleep(line: str) -> bool | None:
    """True/False for a PrepareForSleep line, None otherwise."""
    match = _PREPARE_RE.search(str(line or ""))
    if not match:
        return None
    return match.group(1).lower() == "true"


class SleepWatcher:
    """PrepareForSleep watch + delay inhibitor via proven tools.

    ``popen`` and ``which`` are injectable for tests. ``callback``
    receives True before sleep, False on wake/abort.
    """

    def __init__(self, callback, *, popen=None, which=None):
        self.callback = callback
        self._popen = popen or subprocess.Popen
        self._which = which or shutil.which
        self._monitor = None
        self._inhibitor = None
        self._reader: threading.Thread | None = None
        self.active = False
        self.reason = "not started"

    # -- lifecycle ---------------------------------------------------
    def start(self) -> tuple[bool, str]:
        """Start watch + inhibitor. Returns (ok, reason)."""
        missing = [tool for tool in ("gdbus", "systemd-inhibit")
                   if not self._which(tool)]
        if missing:
            self.active = False
            self.reason = ("missing tool(s): " + ", ".join(missing))
            log.warning("sleep: watch unavailable: %s", self.reason)
            return False, self.reason
        try:
            self._monitor = self._popen(
                MONITOR_CMD, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, bufsize=1)
        except OSError as exc:
            self.active = False
            self.reason = f"gdbus monitor failed to start: {exc}"
            log.warning("sleep: watch unavailable: %s", self.reason)
            return False, self.reason
        # A monitor that dies instantly (no system bus, no logind)
        # must be reported, not mistaken for a working watch.
        if self._monitor.poll() is not None:
            err = ""
            try:
                err = (self._monitor.stderr.read() or "").strip()
            except Exception:
                pass
            self.active = False
            self.reason = ("gdbus monitor exited immediately"
                           + (f": {err[:300]}" if err else ""))
            log.warning("sleep: watch unavailable: %s", self.reason)
            return False, self.reason
        self._reader = threading.Thread(
            target=self._read_loop, name="zssync-sleep-watch",
            daemon=True)
        self._reader.start()
        ok, reason = self.acquire_inhibitor()
        self.active = True
        self.reason = "ok" if ok else f"watch ok, inhibitor: {reason}"
        if ok:
            log.info("sleep: PrepareForSleep watch active "
                     "(gdbus monitor) + delay inhibitor held")
        else:
            log.warning("sleep: watch active but delay inhibitor "
                        "failed: %s", reason)
        return self.active, self.reason

    def stop(self) -> None:
        self.release_inhibitor("stop")
        proc, self._monitor = self._monitor, None
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
        self.active = False

    # -- inhibitor -----------------------------------------------------
    def acquire_inhibitor(self) -> tuple[bool, str]:
        if self._inhibitor is not None \
                and self._inhibitor.poll() is None:
            return True, "already held"
        try:
            self._inhibitor = self._popen(
                INHIBITOR_CMD, stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE, text=True)
        except OSError as exc:
            return False, f"systemd-inhibit failed to start: {exc}"
        if self._inhibitor.poll() is not None:
            err = ""
            try:
                err = (self._inhibitor.stderr.read() or "").strip()
            except Exception:
                pass
            self._inhibitor = None
            return False, ("systemd-inhibit exited immediately"
                           + (f": {err[:300]}" if err else ""))
        log.info("sleep: delay inhibitor acquired (systemd-inhibit)")
        return True, "ok"

    def release_inhibitor(self, reason: str = "") -> None:
        proc, self._inhibitor = self._inhibitor, None
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass
            log.info("sleep: delay inhibitor released (%s)", reason)

    # -- signal parsing --------------------------------------------------
    def _read_loop(self) -> None:
        proc = self._monitor
        try:
            for line in proc.stdout:
                sleeping = parse_prepare_for_sleep(line)
                if sleeping is None:
                    continue
                log.info("sleep: PrepareForSleep(%s) received",
                         str(sleeping).lower())
                try:
                    self.callback(sleeping)
                except Exception:
                    log.exception("sleep: callback failed")
                    # Never hold sleep hostage on a callback error.
                    self.release_inhibitor("callback-failed")
        except Exception:
            log.exception("sleep: monitor reader failed")
        finally:
            if self._monitor is proc:
                self.active = False
                self.reason = "gdbus monitor ended"
                log.warning("sleep: PrepareForSleep watch ended "
                            "(gdbus monitor exited)")
