# Security policy / Biztonsági szabályzat

## English

### Reporting a security problem

If you find a security problem in ZsSync (for example a way for
tokens to leak, files to be uploaded that should be excluded, or
sharing to grant more access than chosen), please report it
privately first instead of opening a public issue with details that
others could abuse:

- Use GitHub's private vulnerability reporting for this repository
  (Security tab → "Report a vulnerability"), if it is enabled.
- If that is not available, open a public issue that only says you
  have a security report and asks for a private channel — without
  exploit details, tokens, or personal data.

Please include: ZsSync version, Linux distribution, provider
(Google Drive / OneDrive / MEGA / Box / own NAS over
WebDAV, SMB or SFTP), steps to reproduce with a
test account and test files only, and what you expected versus what
happened. Never attach real tokens, passwords, client secrets, or
confidential files to a report.

There is no bug bounty and no guaranteed response time; this is a
small open-source project. Fixes are released as a new version with
regression tests, and the changelog says what was wrong in plain
language.

### How ZsSync handles secrets

- **No telemetry, no analytics, no own server.** ZsSync makes
  network connections only to the providers you connect (Google,
  Microsoft, MEGA, Box, or your own NAS over WebDAV, SMB or SFTP)
  for sign-in and sync, and to GitHub for the update check
  described below. Only when you install from a git clone does
  `fetch-rclone.sh` also download the pinned rclone release from
  the official `downloads.rclone.org` site and verify its SHA256
  checksum.
- **Update check and install.** If update notification is enabled
  in Settings (it can be turned off there), ZsSync queries the
  GitHub Releases API (`api.github.com`) at most once a day for
  the latest version number; no data about you is sent. Nothing
  is downloaded or installed unless you choose Install. On
  install, the `.deb` is downloaded only from the pinned GitHub
  release (`github.com`), its size and SHA256 checksum are
  verified against the release before installation, and the
  system asks for your password to install it. There is no
  silent system update and no password bypass.
- Sign-in tokens and passwords stay on your computer, in
  `~/.config/zssync/` with owner-only permissions (config file
  0600, folders 0700). They are never written to logs,
  notifications, error messages, or command lines.
- OAuth client secrets you enter are stored the same way, locally.
- Own-NAS credentials (WebDAV / SMB / SFTP address, user name and
  password) are stored locally in the same 0600 config. The NAS
  password is stored obscured — reversible obfuscation, not real
  encryption — as the wizard and the Help state plainly. Anyone
  who can read your config file can recover it.
- The encrypted folder's password is stored obscured (reversible)
  in the local config so the mount can start without asking every
  time; the program says this plainly in the dialog. Anyone who can
  read your config file can recover it — protect your account and
  disk (for example with disk encryption). The same applies to a
  MEGA two-factor code, which rclone stores in plain text in the
  0600 config; obscuring it was tested and breaks MEGA sign-in, so
  ZsSync documents this instead of pretending otherwise.
- Secret-looking files (`.env`, `*.key`, `*.pem`, `id_rsa*`,
  `rclone.conf`, token/credential files and similar, case
  insensitive) are excluded from mounts and sync folders by
  default, so they are not uploaded by accident. This is a safety
  net, not a guarantee: check what you put in a synced folder.
- The bundled rclone binary is pinned (v1.76.1) and its SHA256
  checksum is verified at install time and at runtime; ZsSync never
  falls back to a system rclone.
- Sharing defaults to restricted. Public links require explicit
  confirmation, cached links are re-checked before reuse, and
  revoking removes public access where the provider API allows it.

### Supported versions

Only the latest release receives security fixes. Please update
before reporting, and say which version you tested.

---

## Magyar

### Biztonsági probléma bejelentése

Ha biztonsági problémát találsz a ZsSyncben (például token
kiszivároghat, kizárandó fájl mégis feltöltődik, vagy a megosztás a
választottnál több hozzáférést ad), kérjük, először privátban
jelentsd, ne nyilvános hibajegyben, visszaélésre alkalmas
részletekkel:

- Használd a repó GitHub privát sebezhetőség-bejelentését
  (Security fül → „Report a vulnerability”), ha be van kapcsolva.
- Ha ez nem elérhető, nyiss nyilvános hibajegyet csak annyival, hogy
  biztonsági bejelentésed van és privát csatornát kérsz — kihasználási
  részletek, tokenek és személyes adatok nélkül.

A bejelentés tartalmazza: ZsSync verzió, Linux disztribúció,
szolgáltató (Google Drive / OneDrive / MEGA / Box / saját NAS
WebDAV, SMB vagy SFTP protokollal), reprodukálási
lépések kizárólag tesztfiókkal és tesztfájlokkal, és hogy mit
vártál, mi történt helyette. Valódi tokent, jelszót, kliens-titkot
vagy bizalmas fájlt soha ne csatolj a bejelentéshez.

Hibadíj nincs, garantált válaszidő sincs; ez egy kis nyílt forrású
projekt. A javítás új verzióban érkezik regressziós tesztekkel, a
változásnapló pedig érthetően elmondja, mi volt a hiba.

### Hogyan kezeli a ZsSync a titkokat

- **Nincs telemetria, nincs analitika, nincs saját szerver.** A
  ZsSync csak a csatlakoztatott szolgáltatókhoz (Google,
  Microsoft, MEGA, Box, vagy saját NAS WebDAV, SMB vagy SFTP
  protokollal) kapcsolódik bejelentkezéshez és szinkronhoz, és a
  GitHubhoz az alábbi frissítés-ellenőrzéshez. Csak git-klónból
  történő telepítéskor tölti le a `fetch-rclone.sh` a rögzített
  rclone kiadást a hivatalos `downloads.rclone.org` oldalról,
  SHA256 ellenőrzőösszeggel ellenőrizve.
- **Frissítés-ellenőrzés és telepítés.** Ha a frissítésjelzés be
  van kapcsolva a Beállításokban (ott ki is kapcsolható), a
  ZsSync naponta legfeljebb egyszer lekérdezi a GitHub Releases
  API-t (`api.github.com`) a legújabb verziószámért; rólad
  semmilyen adatot nem küld. Letöltés és telepítés csak akkor
  történik, ha a Telepítés gombot választod. Telepítéskor a
  `.deb` csak a rögzített GitHub-kiadásból (`github.com`)
  töltődik le, méretét és SHA256 ellenőrzőösszegét telepítés
  előtt a kiadáshoz ellenőrzi, a telepítéshez pedig a rendszer
  kér jelszót. Csendes rendszerfrissítés nincs, a jelszót nem
  kerüli meg.
- A bejelentkezési tokenek és jelszavak a gépeden maradnak, a
  `~/.config/zssync/` mappában, csak a tulajdonos által olvasható
  jogosultsággal (config fájl 0600, mappák 0700). Naplóba,
  értesítésbe, hibaüzenetbe és parancssorba soha nem kerülnek.
- A megadott OAuth kliens-titkok ugyanígy, helyben tárolódnak.
- A saját NAS hitelesítő adatai (WebDAV / SMB / SFTP cím,
  felhasználónév és jelszó) helyben, ugyanabban a 0600-as
  configban tárolódnak. A NAS-jelszó elfedve tárolódik —
  visszafejthető obfuszkálással, nem valódi titkosítással —,
  ahogy a varázsló és a Súgó is világosan kimondja. Aki a config
  fájlodat el tudja olvasni, a jelszót is vissza tudja fejteni.
- A titkosított mappa jelszava elfedve (visszafejthetően) tárolódik a
  helyi configban, hogy a csatolás ne kérdezze minden alkalommal; a
  program ezt a párbeszédablakban világosan kiírja. Aki a config
  fájlodat el tudja olvasni, a jelszót is vissza tudja fejteni —
  védd a fiókodat és a lemezedet (például lemeztitkosítással).
  Ugyanez igaz a MEGA kétlépcsős kódjára, amelyet az rclone nyílt
  szövegben tárol a 0600-as configban; az elfedése tesztelve lett és
  elrontja a MEGA bejelentkezést, ezért a ZsSync ezt őszintén
  leírja ahelyett, hogy mást állítana.
- A titoknak látszó fájlok (`.env`, `*.key`, `*.pem`, `id_rsa*`,
  `rclone.conf`, token-/hitelesítő fájlok és hasonlók, kis- és
  nagybetűtől függetlenül) alapból ki vannak zárva a csatolásokból
  és szinkronmappákból, hogy véletlenül ne töltődjenek fel. Ez
  biztonsági háló, nem garancia: nézd meg, mit teszel szinkronizált
  mappába.
- A becsomagolt rclone bináris rögzített (v1.76.1), SHA256
  ellenőrzőösszegét telepítéskor és futás közben is ellenőrzi a
  program; rendszer-rclone-ra soha nem esik vissza.
- A megosztás alapból korlátozott. Nyilvános linkhez kifejezett
  megerősítés kell, a gyorsítótárazott linket újrahasználat előtt
  újraellenőrzi, a visszavonás pedig megszünteti a nyilvános
  hozzáférést, ahol a szolgáltatói API engedi.

### Támogatott verziók

Biztonsági javítást csak a legújabb kiadás kap. Bejelentés előtt
frissíts, és írd meg, melyik verziót tesztelted.
