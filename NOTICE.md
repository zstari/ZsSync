# Third-party notices / Harmadik féltől származó összetevők

## English

ZsSync's own code is licensed under the MIT License; see
`LICENSE`. That licence covers only ZsSync's own code and does not
relicense the components below. This file is information, not
legal advice.

### rclone (MIT) — bundled / downloaded, unmodified

ZsSync uses an unmodified rclone binary, pinned to **v1.76.1**
(linux/amd64), as its cloud engine. The `.deb` and tarball packages
bundle it in `vendor/rclone/`; a git clone downloads the same
pinned release from the official site with `fetch-rclone.sh` and
verifies its SHA256 checksum. rclone is a project of Nick
Craig-Wood and contributors (<https://rclone.org/>) and is licensed
under the MIT License. Its licence text is in
`vendor/rclone/LICENSE`; source and checksums are recorded in
`vendor/rclone/VERSION.txt` and `vendor/rclone/SHA256SUMS`. The MIT
licence notice must be included in copies or substantial portions
of that component.

### PyQt6 (GPLv3) — system dependency, not included

The ZsSync interface imports PyQt6, which is **not** included in
this repository or package. It is a system dependency (Debian /
Ubuntu / Mint package: `python3-pyqt6`), licensed by Riverbank
Computing under the GNU General Public License version 3 (GPLv3),
with a commercial licence alternative. Distributing ZsSync together
with PyQt6, or as a combined work that requires PyQt6, is subject
to the GPLv3 terms for that distribution; ZsSync's MIT licence does
not override them. The full GPLv3 text ships with the
`python3-pyqt6` system package
(`/usr/share/doc/python3-pyqt6/copyright` on Debian/Ubuntu) and at
<https://www.gnu.org/licenses/gpl-3.0.html>. Check the PyQt6
licence before redistributing a combined package.

### Other system components (not included)

ZsSync also relies on system tools that are not part of this
repository and keep their own licences: Python 3, FUSE / fuse3
(`fusermount`), GLib (`gio`), Nemo (Linux Mint file manager), and
optionally libnotify, zenity and xclip. Provider names and
trademarks (Google Drive, OneDrive, MEGA, Box) belong to their
respective owners; see `LEGAL.md`.

---

## Magyar

A ZsSync saját kódja MIT licenc alatt áll; lásd `LICENSE`. Ez a
licenc csak a ZsSync saját kódjára vonatkozik, az alábbi
összetevőket nem licenceli újra. Ez a fájl tájékoztatás, nem jogi
tanács.

### rclone (MIT) — becsomagolva / letöltve, módosítás nélkül

A ZsSync felhőmotorja módosítatlan rclone bináris, **v1.76.1**
változatra rögzítve (linux/amd64). A `.deb` és tarball csomagok a
`vendor/rclone/` mappában csomagolják; git-klón esetén ugyanazt a
rögzített kiadást a `fetch-rclone.sh` tölti le a hivatalos
oldalról, SHA256 ellenőrzőösszeggel ellenőrizve. Az rclone Nick
Craig-Wood és közreműködői projektje (<https://rclone.org/>), MIT
licenc alatt. Licencszövege a `vendor/rclone/LICENSE` fájlban van;
a forrás és az ellenőrzőösszegek a `vendor/rclone/VERSION.txt` és
`vendor/rclone/SHA256SUMS` fájlokban szerepelnek. Az MIT
licencmegjegyzésnek az összetevő másolataiban, illetve lényeges
részeiben szerepelnie kell.

### PyQt6 (GPLv3) — rendszerfüggőség, nem része a csomagnak

A ZsSync felülete PyQt6-ot importál, amely **nem** része ennek a
repónak vagy csomagnak. Rendszerszintű függőség (Debian / Ubuntu /
Mint csomag: `python3-pyqt6`), a Riverbank Computing a GNU General
Public License 3. verziója (GPLv3) alatt licenceli, kereskedelmi
licenc alternatívával. A ZsSync PyQt6-tal együtt, vagy PyQt6-ot
igénylő kombinált műként történő terjesztésére a GPLv3 feltételei
vonatkoznak; a ZsSync MIT licence ezeket nem írja felül. A GPLv3
teljes szövege a `python3-pyqt6` rendszer-csomagban található
(`/usr/share/doc/python3-pyqt6/copyright` Debian/Ubuntu alatt) és a
<https://www.gnu.org/licenses/gpl-3.0.html> címen. Kombinált csomag
továbbterjesztése előtt ellenőrizd a PyQt6 licencét.

### Egyéb rendszerösszetevők (nem részei a csomagnak)

A ZsSync rendszereszközökre is támaszkodik, amelyek nem részei
ennek a repónak és saját licencük alatt állnak: Python 3, FUSE /
fuse3 (`fusermount`), GLib (`gio`), Nemo (Linux Mint fájlkezelő),
valamint opcionálisan libnotify, zenity és xclip. A szolgáltatói
nevek és védjegyek (Google Drive, OneDrive, MEGA, Box) a
tulajdonosaiké; lásd `LEGAL.md`.
