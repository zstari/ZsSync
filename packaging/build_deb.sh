#!/usr/bin/env bash
# ZsSync .deb builder 1.3.0 / ZsSync .deb építő 1.3.0
#
# Builds packaging/zssync_1.3.0_amd64.deb with dpkg-deb. No network, no
# system update, no sudo. The package itself never runs a system update
# either: postinst/postrm only refresh the desktop/icon caches, best
# effort. prerm refuses removal AND upgrade while ZsSync is running
# or a ZsSync rclone mount is live (quit/unmount first; upgrading
# under the old instance left duplicate mounts, item 45), instead of deleting
# program files under a running instance or a live mount; user data
# (settings, tokens, cache, pinned copies) is never touched by any
# maintainer script, not even on purge.
#
# Reproducible: with the same SOURCE_DATE_EPOCH, two builds produce a
# byte-identical .deb. The maintainer field is neutral (no personal
# e-mail address anywhere in the package; the build checks this).
#
# dpkg-deb csomagot épít: packaging/zssync_1.3.0_amd64.deb. Hálózat,
# rendszerfrissítés és sudo nélkül. A csomag sem futtat rendszerfrissítést:
# a postinst/postrm csak az asztali/ikon gyorsítótárat frissíti, best
# effort. A prerm megtagadja az eltávolítást, amíg a ZsSync fut vagy
# ZsSync rclone csatolás él (előbb lépj ki / válaszd le), ahelyett hogy
# futó példány vagy élő csatolás alól törölne programfájlokat; a
# felhasználói adatokhoz (beállítás, token, gyorsítótár, kitűzött
# másolat) egyetlen maintainer szkript sem nyúl, purge esetén sem.
#
# Reprodukálható: azonos SOURCE_DATE_EPOCH mellett két építés
# bájtra azonos .deb-et ad. A maintainer mező semleges (személyes
# e-mail cím sehol nincs a csomagban; az építés ezt ellenőrzi).
set -eu

VERSION="1.3.0"
# Bundled rclone (0.5.3): pinned, checksum-verified, linux/amd64 --
# hence Architecture: amd64, not all. The system rclone is never
# used (Mint's v1.60.1 silently broke sign-in; tested with v1.76.1).
RCLONE_VERSION="1.76.1"
RCLONE_SHA256="61cf690cecc327eb3d9cfa0fcb2555f1a068c580ab59ae2bbd87f15ddd9c2192"
PKG_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_DIR="$(cd "$PKG_DIR/.." && pwd)"
BUILD_ROOT="$PKG_DIR/build"
STAGE="$BUILD_ROOT/zssync_${VERSION}_amd64"
OUTPUT="$PKG_DIR/zssync_${VERSION}_amd64.deb"
EPOCH="${SOURCE_DATE_EPOCH:-$(date +%s)}"

case "${LC_ALL:-${LANG:-}}" in
    hu*) HU=1 ;;
    *)   HU=0 ;;
esac
msg() { if [ "$HU" = 1 ]; then echo "$1"; else echo "$2"; fi; }

if ! command -v dpkg-deb >/dev/null 2>&1; then
    msg "Hiba: dpkg-deb nem található, a csomag nem építhető." \
        "Error: dpkg-deb not found, cannot build the package." >&2
    exit 1
fi

# --- required inputs, checked up front with a clear error ----------------------
PY_FILES="zssync_core.py zssync_accounts.py zssync_sync.py zssync_update.py zssync_trash.py zssync_pinned_refresh.py zssync_sleep.py zssync_app.py zssync.py"
missing=""
for f in $PY_FILES README.md README.hu.md LICENSE assets/zssync.svg; do
    [ -f "$SRC_DIR/$f" ] || missing="$missing $f"
done
for f in rclone LICENSE VERSION.txt SHA256SUMS; do
    [ -f "$SRC_DIR/vendor/rclone/$f" ] || missing="$missing vendor/rclone/$f"
done
for e in ok cloud sync error shared; do
    [ -f "$SRC_DIR/assets/emblem-zssync-$e.svg" ] || \
        missing="$missing assets/emblem-zssync-$e.svg"
done
if [ -n "$missing" ]; then
    msg "Hiba: hiányzó forrásfájlok:$missing" "Error: missing source files:$missing" >&2
    msg "A csomag nem épült meg. Pótold a fájlokat, majd futtasd újra." \
        "Package not built. Restore the files and run again." >&2
    exit 1
fi

# Version must agree everywhere; a mismatch is a build error, not a
# silently mislabelled package.
core_version="$(sed -n 's/^__version__ = "\([^"]*\)".*/\1/p' \
    "$SRC_DIR/zssync_core.py" | head -1)"
if [ "$core_version" != "$VERSION" ]; then
    msg "Hiba: verzióeltérés: build_deb.sh=$VERSION, zssync_core.py=$core_version" \
        "Error: version mismatch: build_deb.sh=$VERSION, zssync_core.py=$core_version" >&2
    exit 1
fi

# The bundled binary must be exactly the recorded one.
if command -v sha256sum >/dev/null 2>&1; then
    actual_sha="$(sha256sum "$SRC_DIR/vendor/rclone/rclone" | cut -d' ' -f1)"
    if [ "$actual_sha" != "$RCLONE_SHA256" ]; then
        msg "Hiba: a becsomagolt rclone ellenőrzőösszege nem egyezik; az építés megáll." \
            "Error: bundled rclone checksum mismatch; build aborted." >&2
        exit 1
    fi
fi

# --- clean staging area (only inside packaging/build) ----------------------------
case "$STAGE" in
    "$PKG_DIR"/build/*) ;;
    *) msg "Hiba: váratlan build útvonal: $STAGE" "Error: unexpected build path: $STAGE" >&2; exit 1 ;;
esac
rm -rf "$STAGE"
mkdir -p \
    "$STAGE/DEBIAN" \
    "$STAGE/usr/lib/zssync/assets" \
    "$STAGE/usr/lib/zssync/vendor/rclone" \
    "$STAGE/usr/bin" \
    "$STAGE/usr/share/applications" \
    "$STAGE/usr/share/icons/hicolor/scalable/apps" \
    "$STAGE/usr/share/icons/hicolor/scalable/emblems" \
    "$STAGE/usr/share/nemo/actions" \
    "$STAGE/usr/share/kio/servicemenus" \
    "$STAGE/usr/share/doc/zssync"

# --- program files -----------------------------------------------------------------
for f in $PY_FILES; do
    install -m 0644 "$SRC_DIR/$f" "$STAGE/usr/lib/zssync/$f"
done
chmod 0755 "$STAGE/usr/lib/zssync/zssync.py"
for svg in "$SRC_DIR"/assets/*.svg "$SRC_DIR"/assets/*.png; do
    install -m 0644 "$svg" "$STAGE/usr/lib/zssync/assets/$(basename "$svg")"
done
install -m 0755 "$SRC_DIR/vendor/rclone/rclone" \
    "$STAGE/usr/lib/zssync/vendor/rclone/rclone"
for f in LICENSE VERSION.txt SHA256SUMS; do
    install -m 0644 "$SRC_DIR/vendor/rclone/$f" \
        "$STAGE/usr/lib/zssync/vendor/rclone/$f"
done
install -m 0644 "$SRC_DIR/assets/zssync.svg" \
    "$STAGE/usr/share/icons/hicolor/scalable/apps/zssync.svg"
for sz in 16 22 24 32 48 64 128 256; do
    mkdir -p "$STAGE/usr/share/icons/hicolor/${sz}x${sz}/apps"
    install -m 0644 "$SRC_DIR/assets/zssync-$sz.png" \
        "$STAGE/usr/share/icons/hicolor/${sz}x${sz}/apps/zssync.png"
done
# Nemo only displays emblems whose name starts with emblem-; keep
# the prefix on the installed files (0.5.5 fix, item 10).
for prov in drive onedrive mega box crypt; do
    install -m 0644 "$SRC_DIR/assets/zssync-$prov.svg" \
        "$STAGE/usr/share/icons/hicolor/scalable/apps/zssync-$prov.svg"
    for sz in 16 22 24 32 48 64 128 256; do
        mkdir -p "$STAGE/usr/share/icons/hicolor/${sz}x${sz}/apps"
        install -m 0644 "$SRC_DIR/assets/zssync-$prov-$sz.png" \
            "$STAGE/usr/share/icons/hicolor/${sz}x${sz}/apps/zssync-$prov.png"
    done
done
for src in "$SRC_DIR"/assets/emblem-*.svg; do
    base="$(basename "$src")"
    install -m 0644 "$src" \
        "$STAGE/usr/share/icons/hicolor/scalable/emblems/$base"
done
for e in ok cloud sync error shared; do
    for sz in 16 22 24 32 48 64; do
        mkdir -p "$STAGE/usr/share/icons/hicolor/${sz}x${sz}/emblems"
        install -m 0644 "$SRC_DIR/assets/emblem-zssync-$e-$sz.png" \
            "$STAGE/usr/share/icons/hicolor/${sz}x${sz}/emblems/emblem-zssync-$e.png"
    done
done

cat > "$STAGE/usr/bin/zssync" <<'EOF'
#!/usr/bin/env bash
exec python3 /usr/lib/zssync/zssync.py "$@"
EOF
chmod 0755 "$STAGE/usr/bin/zssync"

cat > "$STAGE/usr/share/applications/zssync.desktop" <<'EOF'
[Desktop Entry]
Type=Application
Name=ZsSync
Comment=Cloud sync for the major Linux distributions: Google Drive, OneDrive, MEGA, Box and NAS, files on demand
Comment[hu]=Felhőszinkron a nagy Linux disztribúciókra: Google Drive, OneDrive, MEGA, Box és NAS, fájlok csak megnyitásra
Exec=zssync
Icon=zssync
Terminal=false
Categories=Network;FileTools;
Keywords=cloud;sync;drive;onedrive;mega;box;felhő;szinkron;
EOF
chmod 0644 "$STAGE/usr/share/applications/zssync.desktop"
if command -v desktop-file-validate >/dev/null 2>&1; then
    desktop-file-validate "$STAGE/usr/share/applications/zssync.desktop"
fi

# --- Nemo right-click actions (same texts as the program installs) -------------------
make_nemo_action() {
    # $1 action, $2 Name, $3 Name[hu], $4 Comment, $5 Comment[hu]
    cat > "$STAGE/usr/share/nemo/actions/zssync-$1.nemo_action" <<EOF
[Nemo Action]
Name=$2
Name[hu]=$3
Comment=$4
Comment[hu]=$5
Exec=zssync --action $1 %F
Quote=double
Selection=any
Extensions=any
Icon-Name=zssync
EOF
    chmod 0644 "$STAGE/usr/share/nemo/actions/zssync-$1.nemo_action"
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

# --- Dolphin (KDE) service menu (same texts, executable for Plasma 6) -------------
cat > "$STAGE/usr/share/kio/servicemenus/zssync.desktop" <<'EOF'
[Desktop Entry]
Type=Service
MimeType=all/allfiles;inode/directory;
Actions=pin;free;sync;share;unshare;
X-KDE-Submenu=ZsSync
X-KDE-Submenu[hu]=ZsSync
Icon=zssync

[Desktop Action pin]
Name=Always keep on this device (ZsSync)
Name[hu]=Mindig elérhető legyen (ZsSync)
Icon=zssync
Exec=zssync --action pin %F

[Desktop Action free]
Name=Free up space (ZsSync)
Name[hu]=Hely felszabadítása (ZsSync)
Icon=zssync
Exec=zssync --action free %F

[Desktop Action sync]
Name=Sync now (ZsSync)
Name[hu]=Szinkronizálás most (ZsSync)
Icon=zssync
Exec=zssync --action sync %F

[Desktop Action share]
Name=Copy share link (ZsSync)
Name[hu]=Megosztási link másolása (ZsSync)
Icon=zssync
Exec=zssync --action share %F

[Desktop Action unshare]
Name=Revoke sharing (ZsSync)
Name[hu]=Megosztás visszavonása (ZsSync)
Icon=zssync
Exec=zssync --action unshare %F
EOF
chmod 0755 "$STAGE/usr/share/kio/servicemenus/zssync.desktop"

# --- documentation ---------------------------------------------------------------------
install -m 0644 "$SRC_DIR/LICENSE" "$STAGE/usr/share/doc/zssync/LICENSE"
install -m 0644 "$SRC_DIR/README.md" "$STAGE/usr/share/doc/zssync/README.md"
install -m 0644 "$SRC_DIR/README.hu.md" "$STAGE/usr/share/doc/zssync/README.hu.md"

{
    echo "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/"
    echo "Upstream-Name: ZsSync"
    echo ""
    echo "Files: *"
    echo "Copyright: 2026 Zsolt Tari"
    echo "Comment: ZsSync's own code. The MIT licence below covers"
    echo " only ZsSync's own code; see the PyQt6 and rclone stanzas"
    echo " for the third-party components and distribution terms."
    echo "License: MIT"
    sed 's/^/ /; s/^ $/ ./' "$SRC_DIR/LICENSE"
    echo ""
    echo "Files: (system dependency, not shipped in this package)"
    echo "Copyright: Riverbank Computing Limited and contributors"
    echo "Comment: PyQt6, imported by the ZsSync interface, is a"
    echo " system dependency (python3-pyqt6), not part of this"
    echo " package. Distributing ZsSync together with PyQt6 (or as"
    echo " a combined work requiring PyQt6) is subject to the GPLv3"
    echo " terms for that distribution; the MIT licence above does"
    echo " not override them. Full text:"
    echo " /usr/share/doc/python3-pyqt6/copyright (system package)"
    echo " and https://www.gnu.org/licenses/gpl-3.0.html"
    echo "License: GPL-3"
    echo " This package depends on PyQt6 under the GNU General"
    echo " Public License version 3. This stanza is information,"
    echo " not legal advice; check the PyQt6 licence before"
    echo " redistributing a combined package."
    echo ""
    echo "Files: usr/lib/zssync/vendor/rclone/*"
    echo "Comment: Bundled rclone v$RCLONE_VERSION (linux/amd64), unmodified,"
    echo " from https://downloads.rclone.org/v$RCLONE_VERSION/ (SHA256 in"
    echo " vendor/rclone/SHA256SUMS). ZsSync always runs this copy, never"
    echo " the system rclone."
    echo "License: MIT"
    sed 's/^/ /; s/^ $/ ./' "$SRC_DIR/vendor/rclone/LICENSE"
} > "$STAGE/usr/share/doc/zssync/copyright"
chmod 0644 "$STAGE/usr/share/doc/zssync/copyright"

CHANGELOG_DATE="$(LC_ALL=C date -R -d "@$EPOCH" 2>/dev/null || LC_ALL=C date -R)"
cat > "$BUILD_ROOT/changelog" <<EOF
zssync ($VERSION) unstable; urgency=medium

  * File-manager integration in Nemo, Nautilus (GNOME) and
    Dolphin (KDE); update install handles a busy mount with
    retries and a clear message; shorter About; font size
    follows the system reliably after restart and update.
  * Fájlkezelő-integráció Nemóban, Nautilusban (GNOME) és
    Dolphinban (KDE); a frissítéstelepítés foglalt csatolásnál
    újrapróbálkozik és érthető üzenetet ad; rövidebb Névjegy;
    a betűméret újraindítás és frissítés után is követi a
    rendszert.
  * 1.2.4 (item 68): system requirements clarified after an external
    Linux Mint 21.3 report (no python3-pyqt6 there): Linux Mint 22 or
    newer (Ubuntu 24.04-based or newer), amd64, stated in the README,
    Help, package description and installer; install.sh explains an
    unavailable dependency in plain Hungarian/English instead of a
    raw apt error and copies nothing in that case.
  * 1.2.4 (68. tétel): rendszerkövetelmény pontosítva külső Linux
    Mint 21.3 jelentés után (ott nincs python3-pyqt6): Linux Mint 22
    vagy újabb (Ubuntu 24.04 alapú vagy újabb), amd64, kimondva a
    README-ben, a Súgóban, a csomagleírásban és a telepítőben; az
    install.sh a nem elérhető függőséget érthető magyar/angol
    szöveggel jelzi nyers apt-hiba helyett, és ilyenkor semmit nem
    másol.
  * 1.0.2 (items 48-52): update notification (switchable, no
    telemetry, at most once a day, never installs by itself);
    step-by-step own-Google-client wizard with Console links,
    one-click scope/justification copy and format checks; trash
    and earlier versions with restore in the program (Drive API,
    OneDrive versions API, honest web pointer elsewhere, never
    silent overwrite); pinned copies auto-refresh with local-edit
    protection; sleep watch rebuilt on gdbus monitor +
    systemd-inhibit delay inhibitor after the QtDBus subscription
    failed live on Mint (item 52), with the failure reason logged
    and shown to the user.
  * 1.0.2 (48-52. tétel): frissítésjelzés (kapcsolható, telemetria
    nélkül, naponta legfeljebb egyszer, magától nem telepít);
    lépésenkénti saját-Google-kliens varázsló Console linkekkel,
    egykattintásos scope/indoklás másolással és
    formátumellenőrzéssel; kuka és korábbi verziók visszaállítással
    a programban (Drive API, OneDrive verzió API, máshol őszinte
    webes jelzés, csendes felülírás nélkül); kitűzött másolatok
    automatikus frissítése helyi-módosítás védelemmel; az
    alvásfigyelés gdbus monitor + systemd-inhibit delay inhibitor
    útra építve, miután a QtDBus feliratkozás élesben megbukott
    Minten (52. tétel), a hiba oka naplózva és a felhasználónak
    jelezve.

zssync (0.5.10) unstable; urgency=medium

  * Sleep fix (item 47): logind delay inhibitor, orderly parallel
    mount shutdown before sleep within a 3.5 s budget (lazy detach
    fallback), inhibitor always released, dirty cache preserved,
    mounts restored after wake. Items 1-46 and every security-audit
    finding re-verified with regression tests.
  * Alvásjavítás (47. tétel): logind delay inhibitor, csatolások
    rendezett párhuzamos leállítása alvás előtt 3,5 mp
    költségvetéssel (lazy leválasztás tartalékkal), inhibitor
    mindig elengedve, dirty gyorsítótár megőrizve, csatolások
    ébredéskor visszaállítva. Az 1-46. tétel és a biztonsági audit
    minden pontja regressziós tesztekkel újraellenőrizve.
  * Security-audit fix release (2026-12-23 audit + items 45-46):
    crypt dialog with a real password-confirmation field, the salt
    field renamed and explained (salt != password, obscured storage
    stated, 12-character minimum, weak-password warning); restricted
    sharing by default, public confirmations default to No, real
    yes/no second confirmation for root sharing, unshare warns that
    e-mail invitees keep access; installer and .deb prerm refuse to
    upgrade under a running instance, startup recognises old
    instances/duplicate mounts and offers cleanup, instance lock
    fails closed; installer directory modes are umask-independent,
    intermediate symlinks refused in install/uninstall; low battery
    and sleep stop the running sync; Nemo provider previews via
    scoped custom-icon (default on) plus an opt-in experimental
    thumbnailer (default off); LICENSE/copyright state PyQt6 GPLv3
    and bundled rclone MIT honestly.
  * Biztonsági audit javító kiadás (2026-12-23-i audit + 45-46.
    tétel): titkosított mappa valódi jelszó-megerősítő mezővel, a
    sómező átnevezve és elmagyarázva (só != jelszó, obfuszkált
    tárolás kimondva, 12 karakteres minimum, gyenge jelszó
    figyelmeztetés); korlátozott megosztás alapértelmezésként,
    nyilvános megerősítés alapgombja Nem, gyökérmegosztásnál valódi
    igen/nem második megerősítés, visszavonásnál jelzés, hogy az
    e-mailben meghívottak hozzáférése megmarad; a telepítő és a
    .deb prerm futó példány alatt nem frissít, induláskor régi
    példány/duplikált csatolás felismerése és felajánlott
    takarítás, példányzár fail-closed; telepített mappák joga
    umask-független, köztes symlink elutasítva telepítéskor és
    eltávolításkor; alacsony akku és alvás a futó szinkront is
    megállítja; szolgáltatói előnézet Nemóban csatolásra szűkített
    custom-iconnal (alapból be) és kapcsolható kísérleti
    thumbnailerrel (alapból ki); a LICENSE/copyright őszintén
    jelzi a PyQt6 GPLv3 és a becsomagolt rclone MIT licencét.

 -- ZsSync Contributors  $CHANGELOG_DATE

zssync (0.5.6) unstable; urgency=medium

  * Fix release from the live 0.5.5 test (items 29-30): OneDrive
    sign-in picks the real drive, not an internal metadata drive on
    personal accounts, retries the next candidate when Microsoft
    rejects one, and logs the reason; tray icon by theme name so
    Cinnamon shows the ZsSync icon instead of a generic gear;
    thumbnail warning no longer clips; emblems breadth-first so
    every root file/folder gets one.
  * Javító kiadás az élő 0.5.5 teszt alapján (29-30. tétel): az
    OneDrive bejelentkezés a valódi meghajtót választja, nem belső
    metaadat-meghajtót személyes fióknál, elutasításnál a következő
    jelölttel próbál újra, az ok naplózva; tálcaikon témaikon-névvel,
    így Cinnamon alatt a ZsSync ikon látszik fogaskerék helyett; az
    előnézeti kép figyelmeztetése nem vágódik le; emblémák
    szélességi sorrendben, minden gyökér fájl/mappa kap.

 -- ZsSync Contributors  $CHANGELOG_DATE

zssync (0.5.5) unstable; urgency=medium

  * Fix release from the live 0.5.4 test (items 9-28): clipping-free
    larger windows, Files tab with contents/last+next sync, grouped
    settings with explanations, own ZsSync icon (PNG sizes, tray,
    notifications), emblem icons keep their emblem- prefix (Nemo
    shows them), duplicate right-click actions and duplicate sidebar
    entry removed with migration, faster folder navigation and
    fresher dates (poll/dir-cache tuning), thumbnail downloads
    blocked per folder with an explicit opt-in switch, activity log
    shows mount downloads/uploads, trash no longer greys out the UI,
    share picker with permission choice (public view/edit,
    restricted) and e-mail invitations via the provider APIs where
    allowed, cached share links, connect errors always logged with
    an understandable message and Details.
  * Javító kiadás az élő 0.5.4 teszt alapján (9-25. tétel):
    levágásmentes nagyobb ablakok, Fájlok fül tartalommal és
    utolsó/következő szinkronnal, csoportosított beállítások
    magyarázatokkal, saját ZsSync ikon (PNG méretek, tálca,
    értesítések), az emblémaikonok megtartják az emblem- előtagot
    (a Nemo így mutatja őket), duplázódó jobb klikkes menü és
    oldalsáv-bejegyzés megszüntetve migrációval, gyorsabb
    mappanavigáció és frissebb dátumok (poll/dir-cache hangolás),
    előnézeti kép letöltése mappánként tiltva, kifejezett
    bekapcsoló gombbal, az aktivitásnapló mutatja a csatoláson
    belüli letöltést/feltöltést, a kuka nem szürkíti ki a
    felületet, megosztás fájlválasztóval és jogosultságválasztással
    (nyilvános megtekintés/szerkesztés, korlátozott) és e-mailes
    meghívással a szolgáltató API-ján, ahol engedett, gyorsítótárazott
    megosztási linkek, csatlakozási hiba mindig naplózva, érthető
    üzenettel és Részletekkel.

 -- ZsSync Contributors  $CHANGELOG_DATE

zssync (0.5.4) unstable; urgency=medium

  * Own OAuth client passed at backend level so sign-in really uses
    it; inherited rclone environment can no longer override it.
  * Saját OAuth kliens backend-szinten átadva, hogy a bejelentkezés
    valóban azt használja; örökölt rclone környezet nem írhatja felül.

 -- ZsSync Contributors  $CHANGELOG_DATE

zssync (0.5.3) unstable; urgency=medium

  * Connection rebuilt on rclone's non-interactive config state
    machine; operation-lock leak fixed; second launch focuses the
    existing window.
  * Csatlakozás az rclone nem interaktív állapotgépére építve;
    zárolásszivárgás javítva; második indítás a meglévő ablakot
    hozza előtérbe.

 -- ZsSync Contributors  $CHANGELOG_DATE

zssync (0.5.2) unstable; urgency=medium

  * Fix release from the first target-machine test: bundled pinned
    rclone, readable type, clipping-free windows, ZsSync name,
    exact sign-in error under Details.
  * Javító kiadás az első célgépes teszt alapján: becsomagolt
    rögzített rclone, olvasható betű, levágásmentes ablakok, ZsSync
    név, pontos bejelentkezési hiba a Részletek alatt.

 -- ZsSync Contributors  $CHANGELOG_DATE

zssync (0.5.1) unstable; urgency=medium

  * Bug-fix release after an independent re-test: automatic sync and
    auto-remount, battery/network/sleep awareness, emblem refresh,
    concurrency and symlink guards, honest installer/uninstaller
    (settings and tokens are never deleted by --yes alone; see
    --purge-data), XDG handling, unshare right-click action with a
    public-link confirmation, neutral maintainer, prerm refuses
    removal while ZsSync is running or mounted.
  * Hibajavító kiadás független újra-tesztelés után: automatikus
    szinkron és újracsatolás, akkumulátor/hálózat/alvás kezelés,
    emblémafrissítés, egyidejűségi és symlink-védelem, őszinte
    telepítő/eltávolító (a beállítást és tokent a --yes önmagában
    soha nem törli; lásd --purge-data), XDG-kezelés, megosztás-
    visszavonás jobb klikkre nyilvános-link megerősítéssel, semleges
    maintainer, a prerm futó vagy csatolt ZsSync mellett megtagadja
    az eltávolítást.

 -- ZsSync Contributors  $CHANGELOG_DATE

zssync (0.5.0) unstable; urgency=medium

  * Stages 1-5: Google Drive, OneDrive, MEGA and Box accounts with files
    on demand, status emblems and pinning, local sync folders with
    conflict handling, first-run wizard, encrypted folder (rclone crypt),
    Hungarian/English interface, .deb packaging.
  * 1-5. szakasz: Google Drive, OneDrive, MEGA és Box fiókok files on
    demand működéssel, állapotjelzések és kitűzés, helyi szinkronmappák
    ütközéskezeléssel, első indítási varázsló, titkosított mappa
    (rclone crypt), magyar/angol felület, .deb csomagolás.

 -- ZsSync Contributors  $CHANGELOG_DATE
EOF
gzip -9 -n -c "$BUILD_ROOT/changelog" > "$STAGE/usr/share/doc/zssync/changelog.gz"
chmod 0644 "$STAGE/usr/share/doc/zssync/changelog.gz"

# --- control + maintainer scripts --------------------------------------------------------
INSTALLED_SIZE="$(du -sk "$STAGE/usr" | cut -f1)"
cat > "$STAGE/DEBIAN/control" <<EOF
Package: zssync
Version: $VERSION
Section: net
Priority: optional
Architecture: amd64
Installed-Size: $INSTALLED_SIZE
Depends: python3 (>= 3.10), python3-pyqt6, fuse3, libglib2.0-bin
Recommends: libnotify-bin, zenity, xclip
Suggests: nemo, nautilus, dolphin, python3-nautilus
Maintainer: ZsSync Contributors
Description: ZsSync — cloud sync for the major Linux distributions
 ZsSync brings the official-client experience to the major Linux
 distributions (Ubuntu and Ubuntu-based systems such as Linux Mint and
 Kubuntu, Debian-based systems): Google Drive, OneDrive, MEGA, Box and
 your own NAS in the file manager (Nemo, Nautilus, Dolphin), files on
 demand (a file downloads only when opened), status emblems, pinning
 for offline use, local folders synced both ways with conflict copies
 and backups, sharing links, storage indicator, activity log and an
 optional encrypted folder. Hungarian and English interface. Nothing
 downloads on its own and no telemetry is sent.
 Requires an Ubuntu 24.04-based or newer system with python3-pyqt6,
 amd64; older systems such as Linux Mint 21.3 do not have that package.
 The rclone engine is bundled (pinned, checksum-verified, amd64);
 the system rclone is never used.
 .
 Magyarul: felhőszinkron a nagy Linux disztribúciókra (Google Drive,
 OneDrive, MEGA, Box, saját NAS), fájlok csak megnyitásra töltődnek le,
 magyar/angol felülettel. Ubuntu 24.04 alapú vagy újabb rendszer kell
 hozzá python3-pyqt6 csomaggal, amd64 gépen; régebbi rendszeren, például
 Linux Mint 21.3-on, ez a csomag nincs meg.
EOF
chmod 0644 "$STAGE/DEBIAN/control"

cat > "$STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/sh
# Best-effort cache refresh only. Never runs a system update, never
# touches user data. Per-user autostart and file-manager actions are set up by
# ZsSync itself on first start, in the user's own home.
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t /usr/share/icons/hicolor || true
fi
exit 0
EOF

cat > "$STAGE/DEBIAN/prerm" <<'EOF'
#!/bin/sh
# Refuse removal AND upgrade while ZsSync is running or a ZsSync
# rclone mount is live: replacing program files under a running
# instance / live mount left duplicate instances and duplicate
# mounts (item 45, 666 MB). The user quits ZsSync (which unmounts
# or remembers mounts for auto-remount) and retries. User data (settings,
# tokens, cache, pinned copies) is never touched here.
# ZSSYNC_PROC_DIR exists only so tests can use a fake /proc.
set -e
PROC_DIR="${ZSSYNC_PROC_DIR:-/proc}"
action="${1:-}"

zssync_running=""
for cmdline in "$PROC_DIR"/[0-9]*/cmdline; do
    [ -r "$cmdline" ] || continue
    # cmdline is NUL-separated; the ZsSync GUI is python3 .../zssync.py
    # and its mounts are rclone ... --config .../zssync/rclone.conf.
    line="$(tr '\0' ' ' < "$cmdline" 2>/dev/null || true)"
    case "$line" in
        *python3*zssync.py*|*python*zssync.py*)
            # Not the package manager itself, not an editor: the
            # entry point must be an argument, not a substring of a
            # longer file name.
            case "$line" in
                *"zssync.py "*|*"zssync.py") zssync_running=1 ;;
            esac
            ;;
        *rclone*" mount "*zssync/rclone.conf*)
            zssync_running=1
            ;;
    esac
done

if [ -n "$zssync_running" ]; then
    case "$action" in
        remove|deconfigure|upgrade)
            echo "ZsSync is running or a ZsSync cloud folder is still mounted." >&2
            echo "Quit ZsSync first (tray icon -> Quit), unmount its folders," >&2
            echo "then retry. Nothing was deleted or upgraded." >&2
            echo "A ZsSync fut, vagy egy ZsSync felhőmappa még csatolva van." >&2
            echo "Előbb lépj ki a ZsSyncből (tálcaikon -> Kilépés), válaszd le" >&2
            echo "a mappáit, majd próbáld újra. Semmi nem törlődött és nem frissült." >&2
            exit 1
            ;;
    esac
fi
exit 0
EOF

cat > "$STAGE/DEBIAN/postrm" <<'EOF'
#!/bin/sh
# Best-effort cache refresh only. User data is never deleted here, not
# even on purge: settings, tokens, cache and pinned copies stay in the
# user's home (delete them with uninstall.sh --purge-data from the
# source tarball, or manually). ZsSync has no system-wide config, so
# there is nothing for purge to remove.
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q -t /usr/share/icons/hicolor || true
fi
case "${1:-}" in
    remove|purge)
        echo "ZsSync removed. Your settings, sign-in tokens, cache and pinned"
        echo "offline copies in your home folder were kept."
        echo "A ZsSync eltávolítva. A home mappádban lévő beállítások,"
        echo "bejelentkezési tokenek, gyorsítótár és kitűzött másolatok megmaradtak."
        ;;
esac
exit 0
EOF
chmod 0755 "$STAGE/DEBIAN/postinst" "$STAGE/DEBIAN/prerm" "$STAGE/DEBIAN/postrm"

# --- no personal data in the package -----------------------------------------------------
# An e-mail address anywhere in the staged tree fails the build: the
# maintainer is neutral and no token/setting may ever be packaged.
if grep -rInE '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}' "$STAGE" \
        >/dev/null 2>&1; then
    msg "Hiba: e-mail cím található a csomagban; az építés megáll." \
        "Error: an e-mail address was found in the package; build aborted." >&2
    grep -rInE '[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}' "$STAGE" >&2 || true
    exit 1
fi

# --- build (reproducible for a fixed SOURCE_DATE_EPOCH) ----------------------------------
# Directory permissions must be 0755 regardless of the builder's umask
# (dpkg-deb rejects a DEBIAN directory with e.g. 0770). 00755 also
# clears a setgid bit inherited from a setgid parent directory, which
# plain 0755 preserves on directories (dpkg-deb rejects 2755).
find "$STAGE" -type d -exec chmod 00755 {} +
find "$STAGE" -exec touch -h -d "@$EPOCH" {} +
rm -f "$OUTPUT"
dpkg-deb --root-owner-group --build "$STAGE" "$OUTPUT" >/dev/null
dpkg-deb --info "$OUTPUT" >/dev/null
touch -d "@$EPOCH" "$OUTPUT" 2>/dev/null || true

SIZE="$(stat -c %s "$OUTPUT")"
msg "Kész: $OUTPUT ($SIZE bájt)" "Done: $OUTPUT ($SIZE bytes)"
msg "Ellenőrzés: dpkg-deb --info $OUTPUT && dpkg-deb --contents $OUTPUT" \
    "Verify: dpkg-deb --info $OUTPUT && dpkg-deb --contents $OUTPUT"
