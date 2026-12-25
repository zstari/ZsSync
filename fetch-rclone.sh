#!/usr/bin/env bash
# fetch-rclone.sh — download ZsSync's pinned rclone into vendor/rclone/.
#
# A git clone of ZsSync contains no binaries. This script fetches the
# exact rclone release ZsSync is tested with (v1.76.1, linux/amd64)
# from the official rclone download site and verifies BOTH the zip
# and the extracted binary against recorded SHA256 checksums before
# anything is put in place. On any mismatch or download failure it
# stops honestly and leaves no partial binary behind.
# It never runs a system update and needs no sudo.
#
# A ZsSync git-klónja nem tartalmaz binárisokat. Ez a szkript letölti
# azt a pontos rclone kiadást, amellyel a ZsSync tesztelve van
# (v1.76.1, linux/amd64) a hivatalos rclone letöltési oldalról, és
# a zipet ÉS a kicsomagolt binárist is ellenőrzi a rögzített SHA256
# ellenőrzőösszegekkel, mielőtt bármit a helyére tenne. Eltérés vagy
# letöltési hiba esetén őszintén megáll, félkész binárist nem hagy.
# Rendszerfrissítést soha nem futtat, sudo nem kell hozzá.
set -u
umask 022

RCLONE_VERSION="1.76.1"
ZIP_NAME="rclone-v${RCLONE_VERSION}-linux-amd64.zip"
ZIP_URL="https://downloads.rclone.org/v${RCLONE_VERSION}/${ZIP_NAME}"
ZIP_SHA256="76e009a1d5d9325eeec3f9e0f6140c48f7b06a8cc66cec4d8ce8f1024ffa6c31"
BIN_SHA256="61cf690cecc327eb3d9cfa0fcb2555f1a068c580ab59ae2bbd87f15ddd9c2192"

SRC_DIR="$(cd -P "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEST_DIR="$SRC_DIR/vendor/rclone"

case "${LC_ALL:-${LANG:-}}" in
    hu*) HU=1 ;;
    *)   HU=0 ;;
esac
msg() { if [ "$HU" = 1 ]; then echo "$1"; else echo "$2"; fi; }
err() { msg "$1" "$2" >&2; }

# Already present and correct: nothing to do (idempotent).
if [ -f "$DEST_DIR/rclone" ] && command -v sha256sum >/dev/null 2>&1; then
    actual="$(sha256sum "$DEST_DIR/rclone" | cut -d' ' -f1)"
    if [ "$actual" = "$BIN_SHA256" ]; then
        msg "Az rclone v$RCLONE_VERSION már megvan és az ellenőrzőösszeg rendben: $DEST_DIR/rclone" \
            "rclone v$RCLONE_VERSION is already present and its checksum is OK: $DEST_DIR/rclone"
        exit 0
    fi
    err "A meglévő vendor/rclone/rclone ellenőrzőösszege nem egyezik, ezért újra letöltöm a rögzített változatot." \
        "The existing vendor/rclone/rclone checksum does not match, so I will download the pinned release again."
fi

case "$(uname -m)" in
    x86_64|amd64) ;;
    *)
        err "Hiba: a rögzített rclone 64 bites Intel/AMD (amd64) gépre készült, ez a gép viszont $(uname -m). Nem töltök le semmit." \
            "Error: the pinned rclone is for 64-bit Intel/AMD (amd64) computers, but this machine is $(uname -m). Downloading nothing."
        exit 1
        ;;
esac

for tool in sha256sum unzip; do
    if ! command -v "$tool" >/dev/null 2>&1; then
        err "Hiba: hiányzik a(z) $tool eszköz, nélküle nem tudom ellenőrizni/kicsomagolni a letöltést. Telepítsd a szokásos módon, majd futtasd újra. (Ez a szkript rendszerfrissítést nem futtat.)" \
            "Error: the $tool tool is missing, without it I cannot verify/unpack the download. Install it the usual way, then re-run. (This script never runs a system update.)"
        exit 1
    fi
done
if ! command -v curl >/dev/null 2>&1 && ! command -v wget >/dev/null 2>&1; then
    err "Hiba: sem curl, sem wget nincs, nem tudok letölteni. Telepítsd valamelyiket a szokásos módon, majd futtasd újra." \
        "Error: neither curl nor wget is available, I cannot download. Install one of them the usual way, then re-run."
    exit 1
fi

# Never write through a symlink at the destination.
if [ -L "$DEST_DIR" ] || [ -L "$SRC_DIR/vendor" ]; then
    err "Hiba: a vendor mappa symlink, nem írok át rajta." \
        "Error: the vendor directory is a symlink, not writing through it."
    exit 1
fi

TMP="$(mktemp -d "${TMPDIR:-/tmp}/zssync-fetch-rclone.XXXXXX")" || {
    err "Hiba: nem tudok ideiglenes mappát létrehozni." \
        "Error: cannot create a temporary directory."
    exit 1
}
trap 'rm -rf "$TMP"' EXIT
trap 'err "Megszakítva, semmit nem tettem a helyére." "Interrupted, nothing was put in place."; exit 130' INT TERM

msg "rclone v$RCLONE_VERSION letöltése innen: $ZIP_URL" \
    "Downloading rclone v$RCLONE_VERSION from: $ZIP_URL"
if command -v curl >/dev/null 2>&1; then
    curl -fL --proto '=https' --tlsv1.2 -o "$TMP/$ZIP_NAME" "$ZIP_URL" || {
        err "Hiba: a letöltés nem sikerült. Ellenőrizd a netkapcsolatot, majd futtasd újra; semmit nem tettem a helyére." \
            "Error: the download failed. Check your network connection, then re-run; nothing was put in place."
        exit 1
    }
else
    wget --https-only -O "$TMP/$ZIP_NAME" "$ZIP_URL" || {
        err "Hiba: a letöltés nem sikerült. Ellenőrizd a netkapcsolatot, majd futtasd újra; semmit nem tettem a helyére." \
            "Error: the download failed. Check your network connection, then re-run; nothing was put in place."
        exit 1
    }
fi

zip_actual="$(sha256sum "$TMP/$ZIP_NAME" | cut -d' ' -f1)"
if [ "$zip_actual" != "$ZIP_SHA256" ]; then
    err "Hiba: a letöltött zip ellenőrzőösszege nem egyezik a rögzített értékkel, ezért nem használom. Semmit nem tettem a helyére." \
        "Error: the downloaded zip checksum does not match the recorded value, so I will not use it. Nothing was put in place."
    exit 1
fi
msg "A zip ellenőrzőösszege rendben." "Zip checksum OK."

unzip -q "$TMP/$ZIP_NAME" -d "$TMP/unpacked" || {
    err "Hiba: a zip kicsomagolása nem sikerült, semmit nem tettem a helyére." \
        "Error: unpacking the zip failed, nothing was put in place."
    exit 1
}
BIN_SRC="$TMP/unpacked/rclone-v${RCLONE_VERSION}-linux-amd64/rclone"
LIC_SRC="$TMP/unpacked/rclone-v${RCLONE_VERSION}-linux-amd64/LICENSE.txt"
if [ ! -f "$BIN_SRC" ]; then
    err "Hiba: a zipben nincs ott az rclone bináris a várt helyen, semmit nem tettem a helyére." \
        "Error: the rclone binary is not in the zip at the expected place, nothing was put in place."
    exit 1
fi
bin_actual="$(sha256sum "$BIN_SRC" | cut -d' ' -f1)"
if [ "$bin_actual" != "$BIN_SHA256" ]; then
    err "Hiba: a kicsomagolt rclone ellenőrzőösszege nem egyezik a rögzített értékkel, ezért nem használom. Semmit nem tettem a helyére." \
        "Error: the unpacked rclone checksum does not match the recorded value, so I will not use it. Nothing was put in place."
    exit 1
fi
msg "A bináris ellenőrzőösszege rendben." "Binary checksum OK."

mkdir -p "$DEST_DIR" || {
    err "Hiba: nem tudom létrehozni: $DEST_DIR" \
        "Error: cannot create: $DEST_DIR"
    exit 1
}
# Atomic put-in-place: temp file in the same directory, then rename.
tmp_bin="$(mktemp "$DEST_DIR/.rclone-tmp.XXXXXX")" || exit 1
if ! cp "$BIN_SRC" "$tmp_bin" || ! chmod 0755 "$tmp_bin" \
        || ! mv -f "$tmp_bin" "$DEST_DIR/rclone"; then
    rm -f "$tmp_bin"
    err "Hiba: nem sikerült a helyére tenni az rclone binárist." \
        "Error: failed to put the rclone binary in place."
    exit 1
fi
# Licence text from the same verified zip (only if not already there,
# so a repo checkout's copy is never silently replaced).
if [ -f "$LIC_SRC" ] && [ ! -f "$DEST_DIR/LICENSE" ]; then
    cp "$LIC_SRC" "$DEST_DIR/LICENSE" && chmod 0644 "$DEST_DIR/LICENSE" || true
fi
if [ ! -f "$DEST_DIR/VERSION.txt" ]; then
    cat > "$DEST_DIR/VERSION.txt" <<EOF
rclone v$RCLONE_VERSION (linux/amd64), bundled with ZsSync
Source: $ZIP_URL
Zip SHA256: $ZIP_SHA256
Binary SHA256: $BIN_SHA256
Licence: MIT (see LICENSE in this folder)
Upstream: https://rclone.org/ — ZsSync always uses this bundled copy,
never the (possibly much older) system rclone.
EOF
    chmod 0644 "$DEST_DIR/VERSION.txt" || true
fi
if [ ! -f "$DEST_DIR/SHA256SUMS" ]; then
    printf '%s  %s\n%s  %s\n' "$ZIP_SHA256" "$ZIP_NAME" \
        "$BIN_SHA256" "rclone" > "$DEST_DIR/SHA256SUMS"
    chmod 0644 "$DEST_DIR/SHA256SUMS" || true
fi

msg "Kész: $DEST_DIR/rclone (v$RCLONE_VERSION, ellenőrzőösszeg rendben)" \
    "Done: $DEST_DIR/rclone (v$RCLONE_VERSION, checksum OK)"
exit 0
