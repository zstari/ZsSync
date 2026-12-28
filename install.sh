#!/usr/bin/env bash
# ZsSync installer 1.3.0 / ZsSync telepítő 1.3.0
#
# System requirement: the major Linux distributions with a .deb
# package -- an Ubuntu 24.04-based or newer system (e.g. Ubuntu,
# Linux Mint 22+, Kubuntu), amd64. Older systems (e.g. Linux Mint
# 21.3) have no python3-pyqt6 package,
# so ZsSync cannot be installed there; this installer says so plainly
# (Hungarian/English) instead of showing a raw apt error.
# Rendszerkövetelmény: a nagy Linux disztribúciók .deb csomaggal --
# Ubuntu 24.04 alapú vagy újabb rendszer (pl. Ubuntu, Linux Mint
# 22+, Kubuntu), amd64. Régebbi rendszeren (pl. Linux Mint 21.3)
# nincs python3-pyqt6
# csomag, ezért a ZsSync ott nem telepíthető; ez a telepítő ezt
# érthetően kimondja nyers apt-hiba helyett.
#
# User-level install under ~/.local, no sudo for ZsSync itself.
# This script NEVER runs a system update (no apt update, no apt upgrade).
# If a dependency is missing it shows exactly what it would install, shows
# an apt dry-run preview and asks first; already-installed packages are
# not upgraded (--no-upgrade). Re-running is safe (idempotent), also
# after an interrupted install.
#
# Honesty rules (0.5.1): a failed copy is reported as a failure with a
# non-zero exit code, never as "Done". A symlink at any destination
# (program file, launcher, desktop entry, icon, Nemo action) aborts
# the install before anything is copied: the installer never writes
# through a symlink. An existing different file is backed up first
# (see the .backup-* folder it prints), never silently overwritten.
# A custom XDG_DATA_HOME is honoured; a relative one is ignored
# (XDG spec), so nothing is ever written relative to the cwd.
#
# Felhasználói telepítés ~/.local alá, a ZsSyncnek magának nem kell sudo.
# Ez a szkript SOHA nem futtat rendszerfrissítést (nincs apt update/upgrade).
# Hiányzó függőségnél megmutatja, mit telepítene, apt dry-run előnézetet ad
# és előbb kérdez; meglévő csomagot nem frissít (--no-upgrade).
# Újrafuttatása biztonságos (idempotens), megszakított telepítés után is.
#
# Őszinteségi szabályok (0.5.1): a sikertelen másolás hiba, nem „Kész”,
# és a kilépési kód nem 0. Ha bármely célhelyen symlink van (programfájl,
# indító, menübejegyzés, ikon, Nemo akció), a telepítés még másolás előtt
# megáll: symlinken át soha nem ír. A meglévő, eltérő fájlról előbb
# biztonsági mentés készül (a kiírt .backup-* mappa), csendes felülírás
# nincs. Az egyedi XDG_DATA_HOME érvényes; a relatív értéket figyelmen
# kívül hagyja (XDG szabvány), így semmi nem íródik a cwd-hez képest.
set -u
# Explicit chmod below makes modes umask-independent (audit 21);
# a sane umask is the second line of defence.
umask 022

VERSION="1.3.0"
# Bundled rclone (0.5.2): ZsSync ships its own pinned copy and never
# uses the system one (Mint's rclone v1.60.1 silently broke sign-in;
# ZsSync is tested with v1.76.1). The binary is verified against this
# recorded SHA256 before anything is copied.
RCLONE_VERSION="1.76.1"
RCLONE_SHA256="61cf690cecc327eb3d9cfa0fcb2555f1a068c580ab59ae2bbd87f15ddd9c2192"
SRC_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DRY_RUN=0
ASSUME_YES=0

case "${LC_ALL:-${LANG:-}}" in
    hu*) HU=1 ;;
    *)   HU=0 ;;
esac
msg() { if [ "$HU" = 1 ]; then echo "$1"; else echo "$2"; fi; }
err() { msg "$1" "$2" >&2; }

for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY_RUN=1 ;;
        --yes) ASSUME_YES=1 ;;
        --help|-h)
            msg "Használat: ./install.sh [--dry-run] [--yes]" \
                "Usage: ./install.sh [--dry-run] [--yes]"
            msg "  --dry-run  csak előnézet: pontosan megmutatja, mit másolna, mit mentene, és hol ütközne; semmit nem telepít és nem másol" \
                "  --dry-run  preview only: shows exactly what would be copied, backed up, or conflict; installs and copies nothing"
            msg "  --yes      a hiányzó függőségek telepítésére igent mond (a meglévő eltérő fájlokról ilyenkor is mentés készül)" \
                "  --yes      answer yes to installing missing dependencies (existing different files are still backed up first)"
            exit 0 ;;
        *) err "Ismeretlen kapcsoló: $arg" "Unknown option: $arg"; exit 2 ;;
    esac
done

# --- HOME and XDG: absolute paths only -----------------------------------------
if [ -z "${HOME:-}" ] || [ "${HOME#/}" = "$HOME" ]; then
    err "Hiba: a HOME nincs beállítva vagy nem abszolút útvonal; nem telepítek." \
        "Error: HOME is unset or not an absolute path; refusing to install."
    exit 1
fi
DATA_HOME="$HOME/.local/share"
if [ -n "${XDG_DATA_HOME:-}" ]; then
    case "$XDG_DATA_HOME" in
        /*) DATA_HOME="$XDG_DATA_HOME" ;;
        *)  err "Figyelem: az XDG_DATA_HOME relatív ($XDG_DATA_HOME), ezért figyelmen kívül hagyom (XDG szabvány); az alapértelmezett helyet használom: $DATA_HOME" \
                "Warning: XDG_DATA_HOME is relative ($XDG_DATA_HOME), so it is ignored (XDG spec); using the default: $DATA_HOME" ;;
    esac
fi

APP_DIR="$HOME/.local/lib/zssync"
BIN_DIR="$HOME/.local/bin"
DESKTOP_DIR="$DATA_HOME/applications"
ICONS_DIR="$DATA_HOME/icons/hicolor/scalable/apps"
EMBLEMS_DIR="$DATA_HOME/icons/hicolor/scalable/emblems"
NEMO_DIR="$DATA_HOME/nemo/actions"
LAUNCHER="$BIN_DIR/zssync"

msg "ZsSync $VERSION telepítése" "Installing ZsSync $VERSION"
msg "Telepítési hely: $APP_DIR (sudo nélkül)" "Install location: $APP_DIR (no sudo)"

# --- source files must all be present before anything happens ----------------
PY_FILES="zssync_core.py zssync_accounts.py zssync_sync.py zssync_update.py zssync_trash.py zssync_pinned_refresh.py zssync_sleep.py zssync_app.py zssync.py"
SVG_FILES="zssync.svg zssync-drive.svg zssync-onedrive.svg zssync-mega.svg zssync-box.svg zssync-crypt.svg emblem-zssync-ok.svg emblem-zssync-cloud.svg emblem-zssync-sync.svg emblem-zssync-error.svg emblem-zssync-shared.svg"
PNG_FILES="zssync.png zssync-16.png zssync-22.png zssync-24.png zssync-32.png zssync-48.png zssync-64.png zssync-128.png zssync-256.png zssync-drive-16.png zssync-drive-22.png zssync-drive-24.png zssync-drive-32.png zssync-drive-48.png zssync-drive-64.png zssync-drive-128.png zssync-drive-256.png zssync-onedrive-16.png zssync-onedrive-22.png zssync-onedrive-24.png zssync-onedrive-32.png zssync-onedrive-48.png zssync-onedrive-64.png zssync-onedrive-128.png zssync-onedrive-256.png zssync-mega-16.png zssync-mega-22.png zssync-mega-24.png zssync-mega-32.png zssync-mega-48.png zssync-mega-64.png zssync-mega-128.png zssync-mega-256.png zssync-box-16.png zssync-box-22.png zssync-box-24.png zssync-box-32.png zssync-box-48.png zssync-box-64.png zssync-box-128.png zssync-box-256.png zssync-crypt-16.png zssync-crypt-22.png zssync-crypt-24.png zssync-crypt-32.png zssync-crypt-48.png zssync-crypt-64.png zssync-crypt-128.png zssync-crypt-256.png"
EMBLEM_PNG_SIZES="16 22 24 32 48 64"
APP_PNG_SIZES="16 22 24 32 48 64 128 256"
# --- git clone support: fetch/generate binaries that are not in git ------------
# A git clone has no rclone binary and no PNG icons. fetch-rclone.sh
# downloads the pinned, checksum-verified rclone from the official
# site; tools/make-icons.py renders the PNG icons from the SVG
# sources. Neither runs a system update. In --dry-run nothing is
# downloaded or generated; the preview just says it would happen.
if [ ! -f "$SRC_DIR/vendor/rclone/rclone" ]; then
    if [ "$DRY_RUN" = 1 ]; then
        msg "Dry-run: a vendor/rclone/rclone hiányzik (git-klón), éles telepítéskor a fetch-rclone.sh töltené le a rögzített, ellenőrzőösszeggel ellenőrzött rclone v$RCLONE_VERSION változatot." \
            "Dry-run: vendor/rclone/rclone is missing (git clone); a real install would run fetch-rclone.sh to download the pinned, checksum-verified rclone v$RCLONE_VERSION."
    elif [ -f "$SRC_DIR/fetch-rclone.sh" ]; then
        msg "A becsomagolt rclone hiányzik (git-klón), letöltöm a rögzített változatot ellenőrzőösszeggel..." \
            "The bundled rclone is missing (git clone), downloading the pinned release with checksum verification..."
        if ! bash "$SRC_DIR/fetch-rclone.sh"; then
            err "Hiba: az rclone letöltése/ellenőrzése nem sikerült, ezért nem telepítek semmit." \
                "Error: downloading/verifying rclone failed, so nothing will be installed."
            exit 1
        fi
    else
        err "Hiba: hiányzik a vendor/rclone/rclone és a fetch-rclone.sh is, a csomag hiányos. Semmit nem másoltam." \
            "Error: vendor/rclone/rclone and fetch-rclone.sh are both missing, the package is incomplete. Nothing was copied."
        exit 1
    fi
fi
png_missing=0
for f in $PNG_FILES; do
    [ -f "$SRC_DIR/assets/$f" ] || png_missing=1
done
for e in ok cloud sync error shared; do
    for sz in $EMBLEM_PNG_SIZES; do
        [ -f "$SRC_DIR/assets/emblem-zssync-$e-$sz.png" ] || png_missing=1
    done
done
if [ "$png_missing" = 1 ]; then
    if [ "$DRY_RUN" = 1 ]; then
        msg "Dry-run: PNG ikonok hiányoznak (git-klón), éles telepítéskor a tools/make-icons.py állítaná elő őket az SVG forrásokból." \
            "Dry-run: PNG icons are missing (git clone); a real install would generate them from the SVG sources with tools/make-icons.py."
    elif [ -f "$SRC_DIR/tools/make-icons.py" ] && command -v python3 >/dev/null 2>&1; then
        msg "PNG ikonok hiányoznak (git-klón), előállítom őket az SVG forrásokból..." \
            "PNG icons are missing (git clone), generating them from the SVG sources..."
        if ! python3 "$SRC_DIR/tools/make-icons.py"; then
            err "Hiba: a PNG ikonok előállítása nem sikerült, ezért nem telepítek semmit." \
                "Error: generating the PNG icons failed, so nothing will be installed."
            exit 1
        fi
    else
        err "Hiba: PNG ikonok hiányoznak és a tools/make-icons.py sem futtatható, a csomag hiányos. Semmit nem másoltam." \
            "Error: PNG icons are missing and tools/make-icons.py cannot run, the package is incomplete. Nothing was copied."
        exit 1
    fi
fi

missing_src=""
for f in $PY_FILES; do
    [ -f "$SRC_DIR/$f" ] || missing_src="$missing_src $f"
done
for f in $SVG_FILES $PNG_FILES; do
    [ -f "$SRC_DIR/assets/$f" ] || missing_src="$missing_src assets/$f"
done
for e in ok cloud sync error shared; do
    for sz in $EMBLEM_PNG_SIZES; do
        [ -f "$SRC_DIR/assets/emblem-zssync-$e-$sz.png" ] || \
            missing_src="$missing_src assets/emblem-zssync-$e-$sz.png"
    done
done
for f in rclone LICENSE VERSION.txt SHA256SUMS; do
    [ -f "$SRC_DIR/vendor/rclone/$f" ] || missing_src="$missing_src vendor/rclone/$f"
done
[ -f "$SRC_DIR/LICENSE" ] || missing_src="$missing_src LICENSE"
if [ -n "$missing_src" ]; then
    err "Hiányzó forrásfájlok:$missing_src" "Missing source files:$missing_src"
    err "A telepítés nem folytatódik; a csomag hiányos. Semmit nem másoltam." \
        "Installation aborted; the package is incomplete. Nothing was copied."
    exit 1
fi

# The bundled rclone is linux/amd64; on anything else say so honestly
# instead of installing a program that cannot start its cloud engine.
case "$(uname -m)" in
    x86_64|amd64) ;;
    *)
        err "Hiba: ez a csomag 64 bites Intel/AMD (amd64) gépre készült, ez a gép viszont $(uname -m). A ZsSync becsomagolt rclone-ja ezen nem futna, ezért nem telepítek semmit." \
            "Error: this package is for 64-bit Intel/AMD (amd64) computers, but this machine is $(uname -m). ZsSync's bundled rclone would not run here, so nothing was installed."
        exit 1
        ;;
esac
# Verify the bundled binary is exactly the recorded one.
if command -v sha256sum >/dev/null 2>&1; then
    actual_sha="$(sha256sum "$SRC_DIR/vendor/rclone/rclone" | cut -d' ' -f1)"
    if [ "$actual_sha" != "$RCLONE_SHA256" ]; then
        err "Hiba: a becsomagolt rclone ellenőrzőösszege nem egyezik a rögzített értékkel, ezért nem telepítek semmit. Töltsd le újra a ZsSync csomagot." \
            "Error: the bundled rclone checksum does not match the recorded value, so nothing was installed. Download the ZsSync package again."
        exit 1
    fi
fi

# --- stage every payload (including generated files) in a temp dir --------------
STAGE="$(mktemp -d "${TMPDIR:-/tmp}/zssync-install.XXXXXX")" || {
    err "Hiba: nem tudok ideiglenes mappát létrehozni." \
        "Error: cannot create a temporary directory."
    exit 1
}
CURRENT_TMP=""
cleanup() {
    [ -n "$CURRENT_TMP" ] && rm -f "$CURRENT_TMP"
    rm -rf "$STAGE"
}
trap cleanup EXIT
trap 'err "Megszakítva. A félkész állapot biztonságos: futtasd újra a telepítőt, és tisztán befejezi." "Interrupted. The partial state is safe: re-run the installer and it will finish cleanly."; exit 130' INT TERM

# Quote a path for a shell script / desktop Exec line.
shell_quote() {
    local p="$1"
    p="${p//\\/\\\\}"; p="${p//\"/\\\"}"; p="${p//\$/\\$}"; p="${p//\`/\\\`}"
    printf '"%s"' "$p"
}
desktop_exec() {
    case "$1" in
        *" "*) shell_quote "$1" ;;
        *) printf '%s' "$1" ;;
    esac
}

mkdir -p "$STAGE/payload" || exit 1
# Plan lines: staged-file <TAB> destination <TAB> mode
PLAN="$STAGE/plan"
: > "$PLAN"
plan_file() { printf '%s\t%s\t%s\n' "$1" "$2" "$3" >> "$PLAN"; }

for f in $PY_FILES; do
    cp "$SRC_DIR/$f" "$STAGE/payload/$f" || {
        err "Hiba: nem tudom előkészíteni: $f" "Error: cannot stage: $f"
        exit 1
    }
    if [ "$f" = "zssync.py" ]; then mode=0755; else mode=0644; fi
    plan_file "$STAGE/payload/$f" "$APP_DIR/$f" "$mode"
done
mkdir -p "$STAGE/payload/assets"
for f in $SVG_FILES $PNG_FILES; do
    cp "$SRC_DIR/assets/$f" "$STAGE/payload/assets/$f" || exit 1
    plan_file "$STAGE/payload/assets/$f" "$APP_DIR/assets/$f" 0644
done
for e in ok cloud sync error shared; do
    for sz in $EMBLEM_PNG_SIZES; do
        cp "$SRC_DIR/assets/emblem-zssync-$e-$sz.png" \
            "$STAGE/payload/assets/emblem-zssync-$e-$sz.png" || exit 1
        plan_file "$STAGE/payload/assets/emblem-zssync-$e-$sz.png" \
            "$APP_DIR/assets/emblem-zssync-$e-$sz.png" 0644
        plan_file "$STAGE/payload/assets/emblem-zssync-$e-$sz.png" \
            "$DATA_HOME/icons/hicolor/${sz}x${sz}/emblems/emblem-zssync-$e.png" 0644
    done
    # Nemo only shows emblems named emblem-* (0.5.8 fix: the prefix
    # must stay on the installed file, it was stripped before).
    plan_file "$STAGE/payload/assets/emblem-zssync-$e.svg" \
        "$EMBLEMS_DIR/emblem-zssync-$e.svg" 0644
done
plan_file "$STAGE/payload/assets/zssync.svg" "$ICONS_DIR/zssync.svg" 0644
for sz in $APP_PNG_SIZES; do
    plan_file "$STAGE/payload/assets/zssync-$sz.png" \
        "$DATA_HOME/icons/hicolor/${sz}x${sz}/apps/zssync.png" 0644
done
mkdir -p "$STAGE/payload/vendor/rclone"
for f in rclone LICENSE VERSION.txt SHA256SUMS; do
    cp "$SRC_DIR/vendor/rclone/$f" "$STAGE/payload/vendor/rclone/$f" || {
        err "Hiba: nem tudom előkészíteni: vendor/rclone/$f" "Error: cannot stage: vendor/rclone/$f"
        exit 1
    }
    if [ "$f" = "rclone" ]; then mode=0755; else mode=0644; fi
    plan_file "$STAGE/payload/vendor/rclone/$f" "$APP_DIR/vendor/rclone/$f" "$mode"
done

cp "$SRC_DIR/LICENSE" "$STAGE/payload/LICENSE" || exit 1
plan_file "$STAGE/payload/LICENSE" "$APP_DIR/LICENSE" 0644

cat > "$STAGE/payload/launcher" <<EOF
#!/usr/bin/env bash
exec python3 $(shell_quote "$APP_DIR/zssync.py") "\$@"
EOF
plan_file "$STAGE/payload/launcher" "$LAUNCHER" 0755

cat > "$STAGE/payload/zssync.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=ZsSync
Comment=Cloud sync for Linux: Google Drive, OneDrive, MEGA and Box, files on demand
Comment[hu]=Felhőszinkron Linuxra: Google Drive, OneDrive, MEGA és Box, fájlok csak megnyitásra
Exec=$(desktop_exec "$LAUNCHER")
Icon=zssync
Terminal=false
Categories=Network;FileTools;
Keywords=cloud;sync;drive;onedrive;mega;box;felhő;szinkron;
EOF
plan_file "$STAGE/payload/zssync.desktop" "$DESKTOP_DIR/zssync.desktop" 0644

# Nemo right-click actions, including unshare. The program refreshes
# these at startup with the same texts; installing them here makes
# them available immediately and keeps uninstall symmetric.
make_nemo_action() {
    # $1 action, $2 Name (EN), $3 Name[hu], $4 Comment (EN), $5 Comment[hu]
    cat > "$STAGE/payload/zssync-$1.nemo_action" <<EOF
[Nemo Action]
Name=$2
Name[hu]=$3
Comment=$4
Comment[hu]=$5
Exec=$(desktop_exec "$LAUNCHER") --action $1 %F
Quote=double
Selection=any
Extensions=any
Icon-Name=zssync
EOF
    plan_file "$STAGE/payload/zssync-$1.nemo_action" \
        "$NEMO_DIR/zssync-$1.nemo_action" 0644
}
make_nemo_action pin \
    "Always keep on this device (ZsSync)" \
    "Mindig elérhető legyen (ZsSync)" \
    "Download and pin the selected file or folder for offline use" \
    "A kiválasztott fájl vagy mappa letöltése és kitűzése offline használatra"
make_nemo_action free \
    "Free up space (ZsSync)" \
    "Hely felszabadítása (ZsSync)" \
    "Delete the pinned copy; the file stays in the cloud only" \
    "A kitűzött másolat törlése, a fájl csak a felhőben marad"
make_nemo_action sync \
    "Sync now (ZsSync)" \
    "Szinkronizálás most (ZsSync)" \
    "Sync the sync folder both ways right now" \
    "A szinkronmappa azonnali kétirányú szinkronizálása"
make_nemo_action share \
    "Copy share link (ZsSync)" \
    "Megosztási link másolása (ZsSync)" \
    "Create a public share link for the selected file or folder (asks for confirmation first)" \
    "Nyilvános megosztási link készítése a kiválasztott fájlhoz vagy mappához (előbb megerősítést kér)"
make_nemo_action unshare \
    "Revoke sharing (ZsSync)" \
    "Megosztás visszavonása (ZsSync)" \
    "Revoke public sharing; the previously shared link stops working" \
    "A nyilvános megosztás visszavonása; a korábban kiosztott link ezután nem működik"

# --- destination conflict preflight: symlinks and non-files abort ---------------
conflicts=""
check_dir_chain() {
    # $1 = base (may itself be a symlink: user configuration),
    # $2 = target dir below the base. Every existing component below
    # the base must be a real directory, never a symlink.
    local base="$1" target="$2" rel part cur
    case "$target" in
        "$base") return 0 ;;
        "$base"/*) rel="${target#"$base"/}" ;;
        *) return 0 ;;
    esac
    cur="$base"
    local parts=()
    IFS='/' read -ra parts <<< "$rel"
    for part in "${parts[@]}"; do
        [ -n "$part" ] || continue
        cur="$cur/$part"
        if [ -L "$cur" ]; then
            conflicts="$conflicts
    $cur (symlink)"
            return 0
        fi
        if [ -e "$cur" ] && [ ! -d "$cur" ]; then
            conflicts="$conflicts
    $cur (not a directory)"
            return 0
        fi
    done
}
check_dir_chain "$HOME" "$APP_DIR"
check_dir_chain "$HOME" "$APP_DIR/assets"
check_dir_chain "$HOME" "$APP_DIR/vendor/rclone"
check_dir_chain "$HOME" "$BIN_DIR"
check_dir_chain "$DATA_HOME" "$DESKTOP_DIR"
check_dir_chain "$DATA_HOME" "$ICONS_DIR"
check_dir_chain "$DATA_HOME" "$EMBLEMS_DIR"
check_dir_chain "$DATA_HOME" "$NEMO_DIR"
# The XDG base itself must not be a plain file.
if [ -e "$DATA_HOME" ] && [ ! -d "$DATA_HOME" ]; then
    conflicts="$conflicts
    $DATA_HOME (not a directory)"
fi

# Every destination's parent chain too (icon size dirs included):
# an intermediate symlink component anywhere below HOME (or below
# the XDG base) aborts before anything is copied (audit 22).
while IFS="$(printf '\t')" read -r _src dest _mode; do
    dest_dir="$(dirname "$dest")"
    case "$dest_dir" in
        "$HOME"/*) check_dir_chain "$HOME" "$dest_dir" ;;
        "$DATA_HOME"/*) check_dir_chain "$DATA_HOME" "$dest_dir" ;;
    esac
done < "$PLAN"
# A symlinked XDG base inside HOME is covered above; a custom base
# outside HOME that is itself a symlink is refused as well.
if [ -L "$DATA_HOME" ]; then
    case "$DATA_HOME" in
        "$HOME"/*) ;;
        *) conflicts="$conflicts
    $DATA_HOME (symlink)" ;;
    esac
fi

while IFS="$(printf '\t')" read -r _src dest _mode; do
    if [ -L "$dest" ]; then
        conflicts="$conflicts
    $dest (symlink)"
    elif [ -e "$dest" ] && [ ! -f "$dest" ]; then
        conflicts="$conflicts
    $dest (not a regular file)"
    fi
done < "$PLAN"

if [ -n "$conflicts" ]; then
    err "Hiba: a következő célhelyek nem biztonságosak, ezért semmit nem másolok:" \
        "Error: these destinations are not safe, so nothing will be copied:"
    echo "$conflicts" >&2
    err "A telepítő symlinken át soha nem ír. Távolítsd el vagy nevezd át a fenti bejegyzéseket, majd futtasd újra." \
        "The installer never writes through a symlink. Remove or rename the entries above, then re-run."
    exit 1
fi

# --- running instance: refuse to upgrade under it (item 45) ----------------------
# Upgrading while the old ZsSync (or its rclone mount) runs left a
# duplicate instance + duplicate mount live (666 MB). The installer
# stops honestly; --yes does not override this.
PROC_DIR="${ZSSYNC_PROC_DIR:-/proc}"
running_pids=""
for cmdline in "$PROC_DIR"/[0-9]*/cmdline; do
    [ -r "$cmdline" ] || continue
    pid="${cmdline%/*}"; pid="${pid##*/}"
    [ "$pid" = "$$" ] && continue
    line="$(tr '\0' ' ' < "$cmdline" 2>/dev/null || true)"
    case "$line" in
        *python*"zssync.py "*|*python*"zssync.py")
            case "$line" in
                *" --action "*) ;;
                *) running_pids="$running_pids $pid" ;;
            esac
            ;;
        *rclone*" mount "*"zssync/rclone.conf"*)
            running_pids="$running_pids $pid" ;;
        *rclone*" mount zssync-"*)
            running_pids="$running_pids $pid" ;;
    esac
done
if [ -n "$running_pids" ]; then
    if [ "$DRY_RUN" = 1 ]; then
        msg "Dry-run: a ZsSync fut (PID:$running_pids), éles telepítéskor megállnék." \
            "Dry-run: ZsSync is running (PID:$running_pids); a real install would stop."
    else
        err "Hiba: a ZsSync jelenleg fut (PID:$running_pids), ezért nem telepítek/frissítek alatta." \
            "Error: ZsSync is currently running (PID:$running_pids), so I will not install/upgrade under it."
        err "Lépj ki a ZsSyncből (tálcaikon → Kilépés), válaszd le a felhőmappákat, majd futtasd újra a telepítőt. Semmit nem másoltam." \
            "Quit ZsSync (tray icon → Quit), unmount its cloud folders, then re-run the installer. Nothing was copied."
        exit 1
    fi
fi

# --- dependency check first (before copying anything) ----------------------------
missing_pkgs=""
missing_names=""
if ! command -v python3 >/dev/null 2>&1; then
    missing_pkgs="$missing_pkgs python3"; missing_names="$missing_names python3"
elif ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    err "A python3 túl régi (3.10 vagy újabb kell). Frissítsd a rendszert a szokásos módon, a telepítő ezt nem teszi meg helyetted." \
        "python3 is too old (3.10 or newer required). Update your system the usual way; this installer will not do it for you."
    exit 1
fi
if command -v python3 >/dev/null 2>&1 && ! python3 -c 'import PyQt6' >/dev/null 2>&1; then
    missing_pkgs="$missing_pkgs python3-pyqt6"; missing_names="$missing_names PyQt6"
fi
# No system rclone dependency: the bundled, checksum-verified copy
# above is the one ZsSync runs (0.5.2).
if ! command -v fusermount3 >/dev/null 2>&1 && ! command -v fusermount >/dev/null 2>&1; then
    missing_pkgs="$missing_pkgs fuse3"; missing_names="$missing_names fusermount"
fi
if ! command -v gio >/dev/null 2>&1; then
    missing_pkgs="$missing_pkgs libglib2.0-bin"; missing_names="$missing_names gio"
fi

DEPS_OK=1
DEPS_DECLINED=0
if [ -n "$missing_pkgs" ]; then
    DEPS_OK=0
    msg "Hiányzó függőségek:$missing_names" "Missing dependencies:$missing_names"
    if command -v apt-get >/dev/null 2>&1; then
        # Item 68: a missing package with no installable candidate
        # (older Mint without python3-pyqt6, or package lists never
        # downloaded) must get a plain bilingual explanation, not a
        # raw apt failure after a sudo prompt. Nothing is copied.
        unavailable_pkgs=""
        if command -v apt-cache >/dev/null 2>&1; then
            for pkg in $missing_pkgs; do
                candidate="$(apt-cache policy "$pkg" 2>/dev/null \
                    | awk '/Candidate:/ {print $2; exit}')"
                if [ -z "$candidate" ] || [ "$candidate" = "(none)" ]; then
                    unavailable_pkgs="$unavailable_pkgs $pkg"
                fi
            done
        fi
        if [ -n "$unavailable_pkgs" ]; then
            err "Hiba: ezek a függőségek nem érhetők el ezen a rendszeren:$unavailable_pkgs" \
                "Error: these dependencies are not available on this system:$unavailable_pkgs"
            err "A ZsSync a nagy Linux disztribúciókon működik .deb csomaggal: Ubuntu 24.04 alapú vagy újabb rendszer kell (például Ubuntu, Linux Mint 22 vagy újabb, Kubuntu). Régebbi rendszeren, például Linux Mint 21.3-on, a tárolóban nincs python3-pyqt6 csomag, ezért a ZsSync ott nem telepíthető; előbb frissítsd a rendszert." \
                "ZsSync works on the major Linux distributions with a .deb package: it needs an Ubuntu 24.04-based or newer system (for example Ubuntu, Linux Mint 22 or newer, Kubuntu). On older systems, for example Linux Mint 21.3, the repositories have no python3-pyqt6 package, so ZsSync cannot be installed there; upgrade the system first."
            err "Ha a rendszered már Ubuntu 24.04 alapú vagy újabb, lehet, hogy a csomaglisták nincsenek letöltve: frissítsd őket a Frissítéskezelőben vagy a Szoftverforrásokban, majd futtasd újra a telepítőt. A telepítő apt update-et és rendszerfrissítést soha nem futtat helyetted." \
                "If your system is already Ubuntu 24.04-based or newer, the package lists may simply not be downloaded: refresh them in the Update Manager or Software Sources, then re-run this installer. This installer never runs apt update or a system update for you."
            if [ "$DRY_RUN" = 1 ]; then
                msg "Dry-run: éles telepítéskor itt megállnék, semmit nem másolnék." \
                    "Dry-run: a real install would stop here and copy nothing."
            else
                err "Semmit nem másoltam." "Nothing was copied."
                exit 1
            fi
        fi
        msg "Ezt telepíteném (rendszerfrissítés nélkül, meglévő csomag frissítése nélkül):" \
            "I would install this (no system update, no upgrading installed packages):"
        echo "    sudo apt-get install --no-upgrade$missing_pkgs"
        msg "Előnézet (apt dry-run):" "Preview (apt dry-run):"
        # shellcheck disable=SC2086
        preview="$(apt-get install --no-upgrade --dry-run $missing_pkgs 2>/dev/null \
            | grep -E '^(Inst|Conf) ' || true)"
        if [ -n "$preview" ]; then
            echo "$preview"
        else
            msg "  (az apt előnézet üres vagy nem sikerült — lehet, hogy a csomaglisták nincsenek letöltve; a telepítő apt update-et soha nem futtat)" \
                "  (apt preview empty or failed — package lists may not be downloaded; this installer never runs apt update)"
        fi
        if [ "$DRY_RUN" = 1 ]; then
            msg "Dry-run: függőséget nem telepítettem." "Dry-run: no dependencies installed."
        else
            answer=""
            if [ "$ASSUME_YES" = 1 ]; then answer="y"; else
                msg "Telepítsem ezeket? [i/N]" "Install these? [y/N]"
                read -r answer || answer=""
            fi
            case "$answer" in
                i|I|y|Y|igen|yes)
                    # shellcheck disable=SC2086
                    if sudo apt-get install --no-upgrade $missing_pkgs; then
                        DEPS_OK=1
                    else
                        err "Hiba: a függőségek telepítése nem sikerült. A ZsSync Ubuntu 24.04 alapú vagy újabb rendszert igényel a nagy Linux disztribúciókon; régebbi rendszeren nincs python3-pyqt6 csomag. A ZsSync fájljait felmásolom, de indítani csak a függőségek után lehet; a telepítő hibával lép ki." \
                            "Error: dependency install failed. ZsSync needs an Ubuntu 24.04-based or newer system on the major Linux distributions; older systems have no python3-pyqt6 package. ZsSync files will still be copied, but it can only start once the dependencies exist; the installer will exit with an error."
                    fi
                    ;;
                *)
                    DEPS_DECLINED=1
                    msg "Rendben, nem telepítek függőséget. A ZsSync fájljait felmásolom; indítani a hiányzó függőségek telepítése után lehet." \
                        "OK, not installing dependencies. ZsSync files will be copied; it can start once the missing dependencies are installed."
                    ;;
            esac
        fi
    else
        msg "apt-get nem található; telepítsd kézzel:$missing_pkgs" \
            "apt-get not found; please install manually:$missing_pkgs"
    fi
else
    msg "Minden függőség megvan (python3 3.10+, PyQt6, fusermount, gio; az rclone becsomagolva érkezik, v$RCLONE_VERSION)." \
        "All dependencies are present (python3 3.10+, PyQt6, fusermount, gio; rclone is bundled, v$RCLONE_VERSION)."
fi

# --- dry-run: exact plan, nothing copied -----------------------------------------
if [ "$DRY_RUN" = 1 ]; then
    msg "Dry-run előnézet — ezt tenném:" "Dry-run preview — I would:"
    while IFS="$(printf '\t')" read -r src dest _mode; do
        if [ -f "$dest" ] && cmp -s "$src" "$dest"; then
            msg "    változatlan, kihagynám: $dest" \
                "    unchanged, would skip: $dest"
        elif [ -f "$dest" ]; then
            msg "    menteném, majd felülírnám: $dest" \
                "    would back up, then overwrite: $dest"
        else
            msg "    létrehoznám: $dest" "    would create: $dest"
        fi
    done < "$PLAN"
    msg "Dry-run kész, fájlt nem másoltam." "Dry-run done, no files copied."
    exit 0
fi

# --- copy: atomic per file, backup before overwrite, honest failure --------------
ICON_SIZE_DIRS=""
for sz in $APP_PNG_SIZES; do
    ICON_SIZE_DIRS="$ICON_SIZE_DIRS $DATA_HOME/icons/hicolor/${sz}x${sz}/apps"
done
for sz in $EMBLEM_PNG_SIZES; do
    ICON_SIZE_DIRS="$ICON_SIZE_DIRS $DATA_HOME/icons/hicolor/${sz}x${sz}/emblems"
done
ensure_dir_0755() {
    # Create $1 (and missing parents) with explicit 0755 on every
    # component we create, whatever the umask is. Existing shared
    # directories keep their mode; ZsSync's own APP_DIR tree is
    # always normalised to 0755. Array splitting: spaces in HOME
    # are safe.
    local target="$1" cur="" part
    local parts=() created=()
    IFS='/' read -ra parts <<< "$target"
    for part in "${parts[@]}"; do
        [ -n "$part" ] || continue
        cur="$cur/$part"
        if [ -L "$cur" ]; then
            case "$cur" in
                "$HOME"/*|"$DATA_HOME"/*)
                    err "Hiba: köztes symlink a célútvonalban, nem írok át rajta: $cur" \
                        "Error: intermediate symlink in destination path, not writing through it: $cur"
                    return 1 ;;
            esac
        fi
        [ -d "$cur" ] || created+=("$cur")
    done
    mkdir -p "$target" || return 1
    for cur in "${created[@]}"; do
        chmod 0755 "$cur" || return 1
    done
    case "$target" in
        "$APP_DIR"|"$APP_DIR"/*) chmod 0755 "$target" || return 1 ;;
    esac
    return 0
}
for d in "$APP_DIR" "$APP_DIR/assets" "$APP_DIR/vendor/rclone" "$BIN_DIR" "$DESKTOP_DIR" \
         "$ICONS_DIR" "$EMBLEMS_DIR" "$NEMO_DIR" $ICON_SIZE_DIRS; do
    if [ -L "$d" ]; then
        err "Hiba: a célmappa symlink, nem írok át rajta: $d" \
            "Error: destination directory is a symlink, not writing through it: $d"
        exit 1
    fi
    if ! ensure_dir_0755 "$d"; then
        err "Hiba: nem tudom létrehozni a mappát: $d" \
            "Error: cannot create directory: $d"
        err "A telepítés félbeszakadt; a már felmásolt fájlok rendben vannak. Javítsd a hibát, majd futtasd újra a telepítőt." \
            "Installation stopped; files already copied are fine. Fix the problem, then re-run the installer."
        exit 1
    fi
    # Stale temp files from a killed install (our exact pattern only).
    rm -f "$d"/.zssync-install-tmp.* 2>/dev/null || true
done

BACKUP_DIR=""
installed=0
unchanged=0
fail_dest=""
while IFS="$(printf '\t')" read -r src dest mode; do
    if [ -f "$dest" ] && cmp -s "$src" "$dest"; then
        unchanged=$((unchanged + 1))
        continue
    fi
    if [ -f "$dest" ]; then
        if [ -z "$BACKUP_DIR" ]; then
            BACKUP_DIR="$APP_DIR/.backup-$(date +%Y%m%d-%H%M%S)"
            [ -e "$BACKUP_DIR" ] && BACKUP_DIR="$BACKUP_DIR-$$"
            if [ -L "$BACKUP_DIR" ] || ! mkdir -p "$BACKUP_DIR" \
                    || ! chmod 0700 "$BACKUP_DIR"; then
                fail_dest="$dest"
                break
            fi
        fi
        flat="${dest#/}"
        flat="${flat//\//__}"
        if ! cp -p "$dest" "$BACKUP_DIR/$flat"; then
            fail_dest="$dest"
            break
        fi
    fi
    dest_dir="$(dirname "$dest")"
    CURRENT_TMP="$(mktemp "$dest_dir/.zssync-install-tmp.XXXXXX")" || {
        fail_dest="$dest"
        break
    }
    if ! cp "$src" "$CURRENT_TMP" || ! chmod "$mode" "$CURRENT_TMP" \
            || ! mv -f "$CURRENT_TMP" "$dest"; then
        fail_dest="$dest"
        break
    fi
    CURRENT_TMP=""
    installed=$((installed + 1))
done < "$PLAN"

if [ -n "$fail_dest" ]; then
    err "Hiba: nem sikerült telepíteni: $fail_dest" \
        "Error: failed to install: $fail_dest"
    err "A telepítés NEM készült el ($installed fájl felmásolva, $unchanged változatlan). Javítsd a hibát (jogosultság? hely?), majd futtasd újra a telepítőt — az újrafuttatás tisztán befejezi." \
        "Installation did NOT finish ($installed files copied, $unchanged unchanged). Fix the problem (permissions? space?), then re-run the installer — re-running finishes cleanly."
    exit 1
fi

# Best effort cache refresh; failure here must not fail the install.
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database "$DESKTOP_DIR" >/dev/null 2>&1 || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t "$DATA_HOME/icons/hicolor" >/dev/null 2>&1 || true
fi

msg "Kész. A ZsSync ide települt: $APP_DIR ($installed fájl felmásolva, $unchanged változatlan)" \
    "Done. ZsSync installed to: $APP_DIR ($installed files copied, $unchanged unchanged)"
if [ -n "$BACKUP_DIR" ]; then
    msg "A felülírt régi fájlok mentése itt van: $BACKUP_DIR" \
        "Backups of overwritten old files are here: $BACKUP_DIR"
fi
msg "Indítás: $LAUNCHER (vagy a menüből: ZsSync)" \
    "Start: $LAUNCHER (or from the menu: ZsSync)"
msg "Eltávolítás: ./uninstall.sh (a beállításokat és a tokeneket csak a --purge-data kapcsoló törli)" \
    "Remove: ./uninstall.sh (settings and tokens are deleted only with --purge-data)"
case ":$PATH:" in
    *":$BIN_DIR:"*) ;;
    *) msg "Megjegyzés: a $BIN_DIR nincs a PATH-ban, ezért teljes útvonallal indítsd, vagy a menüből." \
           "Note: $BIN_DIR is not on PATH, so start it with the full path or from the menu." ;;
esac

if [ "$DEPS_OK" != 1 ] && [ "$DEPS_DECLINED" != 1 ]; then
    err "Figyelem: a függőségek hiányoznak, ezért a ZsSync még nem indítható." \
        "Warning: dependencies are missing, so ZsSync cannot start yet."
    exit 1
fi
exit 0
