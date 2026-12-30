#!/usr/bin/env bash
# ZsSync uninstaller 1.4.0 / ZsSync eltávolító 1.4.0
#
# Unmounts every account, removes only ZsSync's own installed files
# (program, launcher, desktop entry, autostart, icons, emblem icons,
# Nemo actions, sidebar bookmarks).
#
# User data is protected (0.5.3): settings, sign-in tokens, cache,
# logs and pinned offline copies are NEVER deleted by --yes alone.
# They are deleted only with the separate --purge-data switch (or a
# typed yes to the explicit question), and pinned copies need
# --purge-data plus their own confirmation. If ZsSync is running, or
# an unmount fails, the uninstaller stops honestly and deletes
# nothing rather than removing files under a live mount. A custom
# XDG_*_HOME is honoured; a relative one is ignored (XDG spec), so
# nothing is ever deleted relative to the cwd. Symlinked data
# directories are refused, not followed.
#
# Leválaszt minden fiókot, és csak a ZsSync saját telepített fájljait
# törli (program, indító, menübejegyzés, automatikus indulás, ikonok,
# emblémaikonok, Nemo akciók, oldalsáv-könyvjelzők).
#
# A felhasználói adat védett (0.5.3): a beállításokat, bejelentkezési
# tokeneket, gyorsítótárat, naplókat és kitűzött offline másolatokat a
# --yes önmagában SOHA nem törli. Csak a külön --purge-data kapcsolóval
# (vagy a kifejezett kérdésre adott igen válasszal) törlődnek, a
# kitűzött másolatokhoz pedig --purge-data és külön megerősítés kell.
# Ha a ZsSync fut, vagy a leválasztás nem sikerül, az eltávolító
# őszintén megáll és semmit nem töröl, ahelyett hogy élő csatolás
# alól törölne fájlokat. Az egyedi XDG_*_HOME érvényes; a relatív
# értéket figyelmen kívül hagyja (XDG szabvány), így semmi nem
# törlődik a cwd-hez képest. A symlinkelt adatmappát elutasítja,
# nem követi.
set -u

DRY_RUN=0
PURGE_DATA=0
ASSUME_YES=0
# Overridable only so tests can point at a fake mounts table.
MOUNTS_FILE="${ZSSYNC_MOUNTS_FILE:-/proc/mounts}"
PROC_DIR="${ZSSYNC_PROC_DIR:-/proc}"

case "${LC_ALL:-${LANG:-}}" in
    hu*) HU=1 ;;
    *)   HU=0 ;;
esac
msg() { if [ "$HU" = 1 ]; then echo "$1"; else echo "$2"; fi; }
err() { msg "$1" "$2" >&2; }

for arg in "$@"; do
    case "$arg" in
        --purge-data|--purge) PURGE_DATA=1 ;;
        --yes) ASSUME_YES=1 ;;
        --dry-run) DRY_RUN=1 ;;
        --help|-h)
            msg "Használat: ./uninstall.sh [--purge-data] [--yes] [--dry-run]" \
                "Usage: ./uninstall.sh [--purge-data] [--yes] [--dry-run]"
            msg "  (kapcsoló nélkül)  csak a programfájlok törlődnek; a beállítás/token/kitűzött másolat megmarad (kérdéssel választhatsz mást)" \
                "  (no options)       remove program files only; settings/token/pinned copies are kept (you may choose otherwise when asked)"
            msg "  --yes              kérdések nélkül, de CSAK a programfájlokat törli; beállítást, tokent és kitűzött másolatot soha" \
                "  --yes              no questions, but deletes ONLY program files; never settings, tokens or pinned copies"
            msg "  --purge-data       a beállítások, bejelentkezési tokenek, gyorsítótár és naplók is törlődnek (végleg!); a kitűzött másolatokhoz külön megerősítés kell" \
                "  --purge-data       also delete settings, sign-in tokens, cache and logs (permanently!); pinned copies need their own confirmation"
            msg "  --purge-data --yes a kitűzött offline másolatok is törlődnek (végleg!)" \
                "  --purge-data --yes pinned offline copies are deleted too (permanently!)"
            msg "  --dry-run          csak előnézet, semmit nem választ le és nem töröl" \
                "  --dry-run          preview only, unmounts and deletes nothing"
            msg "  --purge            a --purge-data régi neve (ugyanaz)" \
                "  --purge            old name of --purge-data (same thing)"
            exit 0 ;;
        *) err "Ismeretlen kapcsoló: $arg" "Unknown option: $arg"; exit 2 ;;
    esac
done

# --- HOME and XDG: absolute paths only -----------------------------------------
if [ -z "${HOME:-}" ] || [ "${HOME#/}" = "$HOME" ]; then
    err "Hiba: a HOME nincs beállítva vagy nem abszolút útvonal; nem törlök semmit." \
        "Error: HOME is unset or not an absolute path; deleting nothing."
    exit 1
fi
xdg_home() {
    # $1 = env value, $2 = default. Relative values are ignored.
    case "$1" in
        /*) printf '%s' "$1" ;;
        "") printf '%s' "$2" ;;
        *)  err "Figyelem: relatív XDG útvonal ($1), figyelmen kívül hagyom; az alapértelmezettet használom: $2" \
                "Warning: relative XDG path ($1) ignored; using the default: $2"
            printf '%s' "$2" ;;
    esac
}
CONFIG_HOME="$(xdg_home "${XDG_CONFIG_HOME:-}" "$HOME/.config")"
DATA_HOME="$(xdg_home "${XDG_DATA_HOME:-}" "$HOME/.local/share")"
CACHE_HOME="$(xdg_home "${XDG_CACHE_HOME:-}" "$HOME/.cache")"

APP_DIR="$HOME/.local/lib/zssync"
BIN_FILE="$HOME/.local/bin/zssync"
DESKTOP_FILE="$DATA_HOME/applications/zssync.desktop"
ICON_FILE="$DATA_HOME/icons/hicolor/scalable/apps/zssync.svg"
EMBLEMS_DIR="$DATA_HOME/icons/hicolor/scalable/emblems"
NEMO_ACTIONS_DIR="$DATA_HOME/nemo/actions"
NAUTILUS_EXT_FILE="$DATA_HOME/nautilus-python/extensions/zssync_nautilus.py"
NAUTILUS_SCRIPTS_DIR="$DATA_HOME/nautilus/scripts/ZsSync"
DOLPHIN_MENU_FILE="$DATA_HOME/kio/servicemenus/zssync.desktop"
DOLPHIN_MENU_LEGACY_FILE="$DATA_HOME/kservices5/ServiceMenus/zssync.desktop"
AUTOSTART_FILE="$CONFIG_HOME/autostart/zssync.desktop"
BOOKMARKS="$CONFIG_HOME/gtk-3.0/bookmarks"
CONFIG_DIR="$CONFIG_HOME/zssync"
ACCOUNTS_FILE="$CONFIG_DIR/accounts.json"
CACHE_DIR="$CACHE_HOME/zssync"
DATA_DIR="$DATA_HOME/zssync"
PINNED_DIR="$DATA_DIR/pinned"
INSTANCE_LOCK="$DATA_DIR/locks/instance.lock"

chain_has_symlink() {
    # $1 = path. True when any existing component below HOME (or
    # below an XDG base) is a symlink: deleting through it could
    # remove files outside the ZsSync tree (audit 22).
    local target="$1" base="" rel="" cur="" part
    case "$target" in
        "$HOME"/*) base="$HOME" ;;
        "$CONFIG_HOME"/*) base="$CONFIG_HOME" ;;
        "$DATA_HOME"/*) base="$DATA_HOME" ;;
        "$CACHE_HOME"/*) base="$CACHE_HOME" ;;
        *) return 1 ;;
    esac
    rel="${target#"$base"/}"
    cur="$base"
    local parts=()
    IFS='/' read -ra parts <<< "$rel"
    for part in "${parts[@]}"; do
        [ -n "$part" ] || continue
        cur="$cur/$part"
        # The final component itself may be a symlink we remove as
        # a link; intermediate components must never be symlinks.
        [ "$cur" = "$target" ] && return 1
        [ -L "$cur" ] && return 0
    done
    return 1
}

ask_yes() {
    # Typed yes only. --yes NEVER answers a data-deletion question:
    # that is the whole point of the separate --purge-data switch.
    msg "$1 [i/N]" "$2 [y/N]"
    read -r answer || answer=""
    case "$answer" in i|I|y|Y|igen|yes) return 0 ;; *) return 1 ;; esac
}

# --- collect mount points: every account + the legacy stage-1 mount -----------
MOUNT_POINTS=""
if command -v python3 >/dev/null 2>&1; then
    MOUNT_POINTS="$(python3 - "$ACCOUNTS_FILE" "$HOME" <<'PY'
import json
import sys
from pathlib import Path

accounts_file, home = Path(sys.argv[1]), sys.argv[2]
points = []
try:
    data = json.loads(accounts_file.read_text(encoding="utf-8"))
    entries = data.get("accounts", []) if isinstance(data, dict) else data
    for entry in entries or []:
        if isinstance(entry, dict):
            mp = entry.get("mount_point") or entry.get("mount") or ""
            if isinstance(mp, str) and mp.strip():
                mp = mp.strip()
                if mp.startswith("~/"):
                    mp = str(Path(home) / mp[2:])
                # Absolute paths only: a relative mount point in a
                # damaged accounts.json must never make us unmount
                # (or touch) something relative to the cwd.
                if mp.startswith("/"):
                    points.append(mp)
except Exception:
    pass  # unreadable accounts.json must not block uninstall
points.append(str(Path(home) / "Google Drive"))  # legacy stage-1 mount
seen = set()
for point in points:
    if point not in seen:
        seen.add(point)
        print(point)
PY
)"
else
    MOUNT_POINTS="$HOME/Google Drive"
fi

is_mounted() {
    # /proc/mounts escapes spaces as \040 (and tab/newline/backslash too).
    local escaped="$1"
    escaped="${escaped//\\/\\134}"
    escaped="${escaped// /\\040}"
    grep -qsF " $escaped " "$MOUNTS_FILE"
}

MOUNTED_POINTS=""
while IFS= read -r mount_point; do
    [ -n "$mount_point" ] || continue
    if is_mounted "$mount_point"; then
        MOUNTED_POINTS="$MOUNTED_POINTS
$mount_point"
    fi
done <<EOF
$MOUNT_POINTS
EOF

# --- running instance: stop honestly, delete nothing -----------------------------
instance_running() {
    # The GUI holds an flock on locks/instance.lock for its lifetime.
    if [ -f "$INSTANCE_LOCK" ] && command -v flock >/dev/null 2>&1; then
        flock -n "$INSTANCE_LOCK" true 2>/dev/null || return 0
    fi
    # An old instance without the lock (or a leftover rclone mount)
    # must also stop the uninstall (item 45).
    local cmdline pid line
    for cmdline in "$PROC_DIR"/[0-9]*/cmdline; do
        [ -r "$cmdline" ] || continue
        pid="${cmdline%/*}"; pid="${pid##*/}"
        [ "$pid" = "$$" ] && continue
        line="$(tr '\0' ' ' < "$cmdline" 2>/dev/null || true)"
        case "$line" in
            *python*"zssync.py "*|*python*"zssync.py")
                case "$line" in
                    *" --action "*) ;;
                    *) return 0 ;;
                esac
                ;;
            *rclone*" mount "*"zssync/rclone.conf"*) return 0 ;;
            *rclone*" mount zssync-"*) return 0 ;;
        esac
    done
    return 1
}

if [ "$DRY_RUN" = 1 ]; then
    msg "Dry-run előnézet — ezt tenném:" "Dry-run preview — I would:"
    if instance_running; then
        msg "    MEGÁLLNÉK: a ZsSync fut (előbb zárd be)." \
            "    STOP: ZsSync is running (quit it first)."
    fi
    while IFS= read -r mount_point; do
        [ -n "$mount_point" ] || continue
        msg "    leválasztanám: $mount_point" "    unmount: $mount_point"
    done <<EOF
$MOUNTED_POINTS
EOF
    msg "    törölném a programfájlokat: $APP_DIR, $BIN_FILE, $DESKTOP_FILE, $ICON_FILE, $AUTOSTART_FILE, a Nemo akciókat és az emblémaikonokat, valamint az oldalsáv-könyvjelzőket" \
        "    delete program files: $APP_DIR, $BIN_FILE, $DESKTOP_FILE, $ICON_FILE, $AUTOSTART_FILE, the Nemo actions and emblem icons, and the sidebar bookmarks"
    if [ "$PURGE_DATA" = 1 ]; then
        msg "    --purge-data: törölném a beállításokat és tokeneket is: $CONFIG_DIR, $CACHE_DIR, $DATA_DIR (a kitűzött másolatokat csak külön megerősítéssel)" \
            "    --purge-data: would also delete settings and tokens: $CONFIG_DIR, $CACHE_DIR, $DATA_DIR (pinned copies only with their own confirmation)"
    else
        msg "    megőrizném: $CONFIG_DIR (beállítás/token), $CACHE_DIR, $PINNED_DIR (kitűzött másolatok)" \
            "    keep: $CONFIG_DIR (settings/token), $CACHE_DIR, $PINNED_DIR (pinned copies)"
    fi
    msg "Dry-run kész, semmit nem választottam le és nem töröltem." \
        "Dry-run done, nothing unmounted or deleted."
    exit 0
fi

if instance_running; then
    err "A ZsSync jelenleg fut, ezért semmit nem törlök. Zárd be a ZsSyncet (tálcaikon → Kilépés), majd futtasd újra az eltávolítót." \
        "ZsSync is currently running, so nothing will be deleted. Quit ZsSync (tray icon → Quit), then re-run the uninstaller."
    exit 1
fi

# --- unmount every account first; failure stops before any deletion -------------
unmount_failed=""
while IFS= read -r mount_point; do
    [ -n "$mount_point" ] || continue
    msg "Leválasztom: $mount_point" "Unmounting: $mount_point"
    unmounted=0
    if command -v fusermount3 >/dev/null 2>&1; then
        fusermount3 -u "$mount_point" && unmounted=1
    elif command -v fusermount >/dev/null 2>&1; then
        fusermount -u "$mount_point" && unmounted=1
    fi
    if [ "$unmounted" != 1 ] && is_mounted "$mount_point"; then
        unmount_failed="$unmount_failed
    $mount_point"
    fi
done <<EOF
$MOUNTED_POINTS
EOF

if [ -n "$unmount_failed" ]; then
    err "Hiba: a leválasztás nem sikerült, ezért semmit nem törlök (élő csatolás alól nem törlünk):" \
        "Error: unmount failed, so nothing will be deleted (we never delete under a live mount):"
    echo "$unmount_failed" >&2
    err "Zárd be a mappát használó programokat, majd válaszd le kézzel (fusermount3 -u \"<mappa>\"), és futtasd újra az eltávolítót." \
        "Close programs using the folder, unmount manually (fusermount3 -u \"<folder>\"), then re-run the uninstaller."
    exit 1
fi

FAILURES=0
note_failure() {
    FAILURES=$((FAILURES + 1))
    err "Figyelem: nem sikerült törölni: $1" "Warning: could not delete: $1"
}
remove_file() {
    # Only our own named files. A symlink at our path is removed as a
    # link (rm -f never follows it); a directory there is left alone
    # and reported, never recursively deleted. An intermediate
    # symlink component is refused: nothing is deleted through it.
    if chain_has_symlink "$1"; then
        err "Figyelem: köztes symlink az útvonalban ($1), ezért nem törlöm." \
            "Warning: intermediate symlink in path ($1), so I will not delete it."
        FAILURES=$((FAILURES + 1))
        return
    fi
    if [ -d "$1" ] && [ ! -L "$1" ]; then
        note_failure "$1"
        return
    fi
    if [ -e "$1" ] || [ -L "$1" ]; then
        rm -f "$1" || note_failure "$1"
    fi
}

# --- remove sidebar bookmarks for our mount points, keep everyone else's -------
if [ -f "$BOOKMARKS" ] && command -v python3 >/dev/null 2>&1; then
    if [ -L "$BOOKMARKS" ] || chain_has_symlink "$BOOKMARKS"; then
        err "Figyelem: a könyvjelzőfájl symlink ($BOOKMARKS), ezért nem írom át; a ZsSync könyvjelzőit kézzel törölheted." \
            "Warning: the bookmarks file is a symlink ($BOOKMARKS), so I will not rewrite it; delete the ZsSync bookmarks manually."
        FAILURES=$((FAILURES + 1))
    else
        # Mount points travel via the environment, one per line, so
        # paths containing spaces (e.g. "~/Google Drive") survive.
        # Atomic write: temp file in the same dir + rename.
        if ! ZSSYNC_MOUNT_POINTS="$MOUNT_POINTS" python3 - "$BOOKMARKS" <<'PY'
import os
import sys
import tempfile
from pathlib import Path
from urllib.parse import quote, unquote

bookmarks = Path(sys.argv[1])
candidates = {p for p in os.environ.get("ZSSYNC_MOUNT_POINTS", "").splitlines() if p}
uris = {"file://" + quote(c) for c in candidates}
lines = bookmarks.read_text(encoding="utf-8", errors="replace").splitlines()
out = []
for line in lines:
    uri = line.split(" ", 1)[0].strip()
    if uri in uris or (uri.startswith("file://") and unquote(uri[7:]) in candidates):
        continue
    out.append(line)
if len(out) != len(lines):
    fd, tmp = tempfile.mkstemp(dir=str(bookmarks.parent),
                               prefix=".bookmarks.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(("\n".join(out) + "\n") if out else "")
        os.replace(tmp, bookmarks)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
PY
        then
            note_failure "$BOOKMARKS (könyvjelzők / bookmarks)"
        fi
    fi
fi

# --- remove only our installed files ----------------------------------------------
# Program directory: known files only. Unknown files the user may have
# put there are kept and reported, never recursively wiped.
if [ -L "$APP_DIR" ]; then
    err "Figyelem: a program mappa symlink ($APP_DIR), ezért nem törlöm. Ha biztosan a ZsSyncé, töröld kézzel a linket." \
        "Warning: the program directory is a symlink ($APP_DIR), so I will not delete it. If it is really ZsSync's, remove the link manually."
    FAILURES=$((FAILURES + 1))
elif [ -d "$APP_DIR" ]; then
    for f in zssync_core.py zssync_accounts.py zssync_sync.py \
             zssync_update.py zssync_trash.py zssync_pinned_refresh.py zssync_sleep.py \
             zssync_app.py zssync.py LICENSE; do
        remove_file "$APP_DIR/$f"
    done
    for f in zssync.svg emblem-zssync-ok.svg emblem-zssync-cloud.svg \
             emblem-zssync-sync.svg emblem-zssync-error.svg \
             emblem-zssync-shared.svg zssync.png zssync-16.png \
             zssync-22.png zssync-24.png zssync-32.png zssync-48.png \
             zssync-64.png zssync-128.png zssync-256.png; do
        remove_file "$APP_DIR/assets/$f"
    done
    for e in ok cloud sync error shared; do
        for sz in 16 22 24 32 48 64; do
            remove_file "$APP_DIR/assets/emblem-zssync-$e-$sz.png"
        done
    done
    for prov in drive onedrive mega box crypt; do
        remove_file "$APP_DIR/assets/zssync-$prov.svg"
        for sz in 16 22 24 32 48 64 128 256; do
            remove_file "$APP_DIR/assets/zssync-$prov-$sz.png"
        done
    done
    for f in rclone LICENSE VERSION.txt SHA256SUMS; do
        remove_file "$APP_DIR/vendor/rclone/$f"
    done
    if ! chain_has_symlink "$APP_DIR/vendor/rclone/x"; then
        rmdir "$APP_DIR/vendor/rclone" 2>/dev/null || true
        rmdir "$APP_DIR/vendor" 2>/dev/null || true
    fi
    rm -f "$APP_DIR"/.zssync-install-tmp.* 2>/dev/null || true
    # Python bytecode cache generated by running ZsSync is ours too.
    if [ -d "$APP_DIR/__pycache__" ] && [ ! -L "$APP_DIR/__pycache__" ] \
            && ! chain_has_symlink "$APP_DIR/__pycache__/x"; then
        rm -rf "$APP_DIR/__pycache__"
    fi
    # Installer backups of overwritten files are ours too.
    for d in "$APP_DIR"/.backup-*; do
        [ -d "$d" ] && [ ! -L "$d" ] \
            && ! chain_has_symlink "$d/x" && rm -rf "$d"
    done
    if ! chain_has_symlink "$APP_DIR/assets/x"; then
        rmdir "$APP_DIR/assets" 2>/dev/null || true
    fi
    if ! rmdir "$APP_DIR" 2>/dev/null; then
        if [ -d "$APP_DIR" ]; then
            msg "Megjegyzés: a $APP_DIR mappában ismeretlen fájlok maradtak, ezért a mappa megmaradt; nézd át és töröld kézzel, ha nem kellenek." \
                "Note: unknown files remain in $APP_DIR, so the folder was kept; review it and delete manually if unwanted."
        fi
    fi
fi
remove_file "$BIN_FILE"
remove_file "$DESKTOP_FILE"
remove_file "$ICON_FILE"
remove_file "$AUTOSTART_FILE"
for a in pin free sync share unshare; do
    remove_file "$NEMO_ACTIONS_DIR/zssync-$a.nemo_action"
done
# Nautilus (GNOME) and Dolphin (KDE) integration (1.3.0): only our
# own extension, scripts (both languages) and service menus.
remove_file "$NAUTILUS_EXT_FILE"
for script_name in \
    "Always keep on this device" "Free up space" "Sync now" \
    "Copy share link" "Revoke sharing" \
    "Mindig elérhető legyen" "Hely felszabadítása" \
    "Szinkronizálás most" "Megosztási link másolása" \
    "Megosztás visszavonása"; do
    remove_file "$NAUTILUS_SCRIPTS_DIR/$script_name"
done
if ! chain_has_symlink "$NAUTILUS_SCRIPTS_DIR/x"; then
    rmdir "$NAUTILUS_SCRIPTS_DIR" 2>/dev/null || true
fi
remove_file "$DOLPHIN_MENU_FILE"
remove_file "$DOLPHIN_MENU_LEGACY_FILE"

for e in ok cloud sync error shared; do
    remove_file "$EMBLEMS_DIR/emblem-zssync-$e.svg"
    remove_file "$EMBLEMS_DIR/zssync-$e.svg"
    for sz in 16 22 24 32 48 64; do
        remove_file "$DATA_HOME/icons/hicolor/${sz}x${sz}/emblems/emblem-zssync-$e.png"
    done
done
for sz in 16 22 24 32 48 64 128 256; do
    remove_file "$DATA_HOME/icons/hicolor/${sz}x${sz}/apps/zssync.png"
done
# Experimental thumbnailer (item 46): only our marked registration
# and helper files; a foreign file at that path is left alone.
THUMB_REG="$DATA_HOME/thumbnailers/zssync-provider.thumbnailer"
if [ -f "$THUMB_REG" ] && [ ! -L "$THUMB_REG" ] \
        && grep -qs '^X-ZsSync=1' "$THUMB_REG"; then
    remove_file "$THUMB_REG"
fi
remove_file "$DATA_DIR/thumbnailer/zssync-thumbnailer.py"
remove_file "$DATA_DIR/thumbnailer/zssync-thumbnailer.json"
if ! chain_has_symlink "$DATA_DIR/thumbnailer/x"; then
    rmdir "$DATA_DIR/thumbnailer" 2>/dev/null || true
fi

if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$DATA_HOME/applications" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t "$DATA_HOME/icons/hicolor" >/dev/null 2>&1 || true
fi

msg "A ZsSync programfájljai eltávolítva." "ZsSync program files removed."

# --- settings/token/cache/pinned: user data, only on explicit request ------------
# Deletion requires --purge-data, or a typed yes below. --yes alone
# never deletes data (0.5.3 fix).
DELETE_DATA=0
if [ "$PURGE_DATA" = 1 ]; then
    DELETE_DATA=1
elif [ "$ASSUME_YES" != 1 ]; then
    if ask_yes "Töröljem a beállításokat, a bejelentkezési tokeneket, a gyorsítótárat és a naplókat is? Ez végleges." \
               "Also delete settings, sign-in tokens, cache and logs? This is permanent."; then
        DELETE_DATA=1
    fi
fi

# Pinned copies are offline user data in their own store, protected
# separately: --purge-data + --yes, or --purge-data / data-yes plus a
# separate typed yes to their own question.
DELETE_PINNED=0
PINNED_PRESENT=0
if [ -d "$PINNED_DIR" ] && [ -n "$(ls -A "$PINNED_DIR" 2>/dev/null)" ]; then
    PINNED_PRESENT=1
fi
if [ "$PINNED_PRESENT" = 1 ]; then
    msg "Figyelem: kitűzött offline másolatok vannak itt: $PINNED_DIR" \
        "Warning: pinned offline copies live here: $PINNED_DIR"
    msg "Ezek felhasználói adatok (a felhőből letöltött fájlok helyi másolatai), nem programfájlok." \
        "These are user data (local copies of files downloaded from the cloud), not program files."
    if [ "$PURGE_DATA" = 1 ] && [ "$ASSUME_YES" = 1 ]; then
        DELETE_PINNED=1
    elif [ "$DELETE_DATA" = 1 ]; then
        if ask_yes "Biztosan töröljem a kitűzött másolatokat is? Ez végleges." \
                   "Really delete the pinned copies too? This is permanent."; then
            DELETE_PINNED=1
        fi
    fi
fi

purge_dir() {
    # Refuse symlinked data dirs and intermediate symlinks: never
    # delete through a link (audit 22).
    if [ -L "$1" ] || chain_has_symlink "$1"; then
        err "Figyelem: az adatmappa symlink ($1), ezért nem törlöm. Ha biztosan a ZsSyncé, töröld kézzel." \
            "Warning: the data directory is a symlink ($1), so I will not delete it. If it is really ZsSync's, delete it manually."
        FAILURES=$((FAILURES + 1))
        return
    fi
    if [ -e "$1" ]; then
        rm -rf "$1" || note_failure "$1"
    fi
}

if [ "$DELETE_DATA" = 1 ]; then
    msg "Törlöm a beállításokat, tokeneket, gyorsítótárat és naplókat: $CONFIG_DIR, $CACHE_DIR" \
        "Deleting settings, tokens, cache and logs: $CONFIG_DIR, $CACHE_DIR"
    purge_dir "$CONFIG_DIR"
    purge_dir "$CACHE_DIR"
    if [ "$DELETE_PINNED" = 1 ]; then
        purge_dir "$DATA_DIR"
        msg "Beállítások, bejelentkezési tokenek, gyorsítótár, naplók és kitűzött másolatok törölve." \
            "Settings, sign-in tokens, cache, logs and pinned copies deleted."
    else
        # Remove data-dir contents except the pinned store.
        if [ -d "$DATA_DIR" ] && [ ! -L "$DATA_DIR" ] \
                && ! chain_has_symlink "$DATA_DIR/x"; then
            find "$DATA_DIR" -mindepth 1 -maxdepth 1 ! -name pinned \
                -exec rm -rf {} + 2>/dev/null || note_failure "$DATA_DIR"
            rmdir "$DATA_DIR" 2>/dev/null || true
        elif [ -L "$DATA_DIR" ]; then
            purge_dir "$DATA_DIR"  # reports the symlink, deletes nothing
        fi
        msg "Beállítások, bejelentkezési tokenek, gyorsítótár és naplók törölve." \
            "Settings, sign-in tokens, cache and logs deleted."
        if [ -d "$PINNED_DIR" ]; then
            msg "A kitűzött másolatok megmaradtak: $PINNED_DIR" \
                "Pinned copies kept: $PINNED_DIR"
        fi
    fi
else
    if [ -d "$CONFIG_DIR" ]; then
        msg "A beállítások és a bejelentkezési tokenek megmaradtak ($CONFIG_DIR), újratelepítéskor újra használhatók. Törlésükhöz: ./uninstall.sh --purge-data" \
            "Settings and sign-in tokens kept ($CONFIG_DIR) for a future reinstall. To delete them: ./uninstall.sh --purge-data"
    fi
    if [ -d "$PINNED_DIR" ]; then
        msg "A kitűzött másolatok megmaradtak: $PINNED_DIR" \
            "Pinned copies kept: $PINNED_DIR"
    fi
fi

msg "A csatolási mappák megmaradtak; ha üresek és nem kellenek, kézzel törölhetők." \
    "Mount folders were kept; if empty and unwanted, delete them manually."

if [ "$FAILURES" -gt 0 ]; then
    err "Az eltávolítás $FAILURES hibával fejeződött be (lásd fent); nem minden törlődött." \
        "Uninstall finished with $FAILURES failure(s) (see above); not everything was deleted."
    exit 1
fi
exit 0
