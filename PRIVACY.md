# Privacy notice / Adatkezelési tájékoztató

## English

ZsSync is a desktop program that runs on your own computer. The
ZsSync project operates **no server, no account system, no
telemetry, no analytics, and no update check**. Nobody receives
your data from ZsSync except the cloud providers you connect
yourself.

### What ZsSync stores, and where (only on your computer)

- **Settings** (language, space limit, sync folders, options) in
  `~/.config/zssync/`.
- **Sign-in data** for the providers you connect: OAuth tokens,
  and where a provider needs it, passwords / two-factor codes, in
  the rclone config under `~/.config/zssync/` (file mode 0600,
  folders 0700). If you enter your own Google OAuth client ID and
  secret, those are stored there too.
- **Cache and pinned copies** of cloud files you opened or pinned,
  under `~/.local/share/zssync/`, limited by the space limit you
  set. Files are not downloaded just because you list a folder.
- **Logs and activity history** under
  `~/.local/share/zssync/logs/`, for troubleshooting. Logs do not
  contain tokens, passwords, or client secrets. They can contain
  file names and paths from your own folders, so treat a log file
  as private before sharing it.
- **Share-link records** (which file you shared, with which
  permission) locally, so cached links can be re-checked and
  revoked. E-mail addresses you invite are sent to the provider for
  the invitation and are not written to the log or activity list.

Deleting `~/.config/zssync/` and `~/.local/share/zssync/` (or
`./uninstall.sh --purge-data`) removes all of this from your
computer. It does not delete anything in your cloud accounts.

### Where network traffic goes

- Only to the providers you connect — Google, Microsoft, MEGA,
  Box — for sign-in, listing, download, upload, sharing and
  invitations, using rclone. What those providers do with your
  files and account data is governed by **their** privacy policies
  and terms, not by this notice.
- Small preview images (thumbnails) on the Files tab and in Nemo
  are fetched from the same provider's API (Google / Microsoft)
  with your own sign-in; the full file is not downloaded for a
  preview.
- If you install from a git clone, `fetch-rclone.sh` downloads the
  pinned rclone release from `downloads.rclone.org` once. That is
  a plain file download; no account or personal data is sent.
- Nothing else. No data is sent to the ZsSync authors.

### Encrypted folder

Files in the encrypted folder are encrypted on your computer
before upload (rclone crypt). The provider only sees encrypted
names and content. The password stays on your computer (stored
obscured, i.e. reversibly, in the local config — see
`SECURITY.md`). If you lose the password, nobody can recover those
files, including the ZsSync authors.

### Your choices

You decide which accounts to connect, which folders to sync, what
to pin, and what to share and with whom. Sharing defaults to
restricted; public links and e-mail invitations only happen when
you explicitly confirm them.

---

## Magyar

A ZsSync asztali program, a saját gépeden fut. A ZsSync projekt
**nem üzemeltet szervert, fiókrendszert, telemetriát, analitikát
és frissítés-ellenőrzést sem**. Az adataidat a ZsSynctől senki nem
kapja meg, csak azok a felhőszolgáltatók, amelyeket te magad
csatlakoztatsz.

### Mit tárol a ZsSync, és hol (csak a gépeden)

- **Beállítások** (nyelv, helykorlát, szinkronmappák, opciók) a
  `~/.config/zssync/` mappában.
- **Bejelentkezési adatok** a csatlakoztatott szolgáltatókhoz:
  OAuth tokenek, és ahol a szolgáltató igényli, jelszavak /
  kétlépcsős kódok, az rclone configban a `~/.config/zssync/`
  alatt (fájljogosultság 0600, mappák 0700). Ha saját Google OAuth
  kliensazonosítót és titkot adsz meg, azok is ott tárolódnak.
- **Gyorsítótár és kitűzött másolatok** a megnyitott vagy kitűzött
  felhőfájlokról, a `~/.local/share/zssync/` alatt, a beállított
  helykorlátig. Fájl nem töltődik le attól, hogy egy mappát
  listázol.
- **Naplók és tevékenység-előzmény** a
  `~/.local/share/zssync/logs/` alatt, hibakereséshez. A napló nem
  tartalmaz tokent, jelszót vagy kliens-titkot. A saját mappáid
  fájlneveit és útvonalait tartalmazhatja, ezért megosztás előtt
  kezeld privátként.
- **Megosztási linkek nyilvántartása** (melyik fájlt osztottad meg,
  milyen jogosultsággal) helyben, hogy a gyorsítótárazott link
  újraellenőrizhető és visszavonható legyen. A meghívott e-mail
  cím a szolgáltatóhoz megy a meghíváshoz, naplóba és
  tevékenységlistába nem kerül.

A `~/.config/zssync/` és `~/.local/share/zssync/` törlése (vagy
`./uninstall.sh --purge-data`) mindezt eltávolítja a gépedről. A
felhőfiókjaidban semmit nem töröl.

### Hova megy hálózati forgalom

- Csak a csatlakoztatott szolgáltatókhoz — Google, Microsoft,
  MEGA, Box — bejelentkezéshez, listázáshoz, letöltéshez,
  feltöltéshez, megosztáshoz és meghíváshoz, az rclone-on
  keresztül. Hogy ezek a szolgáltatók mit tesznek a fájljaiddal és
  fiókadataiddal, azt **az ő** adatkezelési tájékoztatóik és
  feltételeik szabályozzák, nem ez a tájékoztató.
- A Fájlok fülön és a Nemóban megjelenő kis előnézeti képeket
  (thumbnail) ugyanannak a szolgáltatónak az API-ja adja (Google /
  Microsoft), a saját bejelentkezéseddel; előnézethez a teljes fájl
  nem töltődik le.
- Git-klónból történő telepítéskor a `fetch-rclone.sh` egyszer
  letölti a rögzített rclone kiadást a `downloads.rclone.org`
  oldalról. Ez sima fájlletöltés; fiók- vagy személyes adat nem
  megy ki.
- Semmi más. A ZsSync készítőihez adat nem érkezik.

### Titkosított mappa

A titkosított mappa fájljai feltöltés előtt a gépeden titkosítódnak
(rclone crypt). A szolgáltató csak titkosított neveket és tartalmat
lát. A jelszó a gépeden marad (elfedve, azaz visszafejthetően
tárolva a helyi configban — lásd `SECURITY.md`). Ha a jelszót
elveszíted, azokat a fájlokat senki nem tudja visszaállítani, a
ZsSync készítői sem.

### A te döntéseid

Te döntöd el, melyik fiókot csatlakoztatod, melyik mappát
szinkronizálod, mit tűzöl ki, és mit osztasz meg kivel. A megosztás
alapból korlátozott; nyilvános link és e-mail meghívás csak a
kifejezett megerősítéseddel történik.
