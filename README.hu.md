# ZsSync

Felhőszinkron Linuxra, a gyári Google Drive / OneDrive kliensek
élményével: felhőmappák a fájlkezelő oldalsávjában, fájlok csak
megnyitásra, állapotjelzések, kitűzés, helyi mappák automatikus
szinkronja. Magyar/angol felület az első változattól; a nyelv a
rendszert követi, a Beállításokban átkapcsolható.

*In English: [README.md](README.md)*

**1.2.5 verzió.** Kilépéskori összeomlás javítva (SIGABRT kilépéskor, Qt fatal hiba widget-megsemmisítéskor, éles jelentés 2026-12-25): a tálca helyi menüje most a főablak gyermeke és megmarad (a Qt nem veszi át a tulajdonjogát, ezért a régi szülő nélküli menü felszabadult és lógó mutatót hagyott), minden widget az alkalmazásobjektum fennállása alatt semmisül meg. Ez a kiadás tartalmazza az 1.2.4 rendszerkövetelmény-pontosítást is. Rendszerkövetelmény pontosítva egy Linux Mint 21.3-ról érkezett külső jelentés után: a ZsSync Linux Mint 22 vagy újabb (Ubuntu 24.04 alapú vagy újabb) rendszert igényel, mert a régebbi Mint kiadások tárolójában nincs `python3-pyqt6` csomag, ezért a .deb ott nem települ. A README, a Súgó és a telepítő most ezt egyértelműen kimondja magyarul és angolul, az `install.sh` pedig érthetően elmagyarázza a nem elérhető függőséget nyers apt-hiba helyett. Az 1.2.3 javította a betűméretet: a ZsSync most a rendszer betűtípusát, betűméretét és betűskáláját követi (a Cinnamon és a GNOME beállítását is olvassa, így az egyikben maradt alapérték nem fedi el a beállított skálát), a Beállításokban pedig betűméret-csúszka van (a rendszer méretének 80-150%-a, élő előnézettel), amely mentéskor azonnal érvénybe lép minden nézetben és párbeszédben. A cím- és kártyaméretek is együtt skálázódnak. Az 1.2.2 hozta az OneDrive bélyegképek valódi javítását: a Microsoft a Graph előnézeti képeket a regionális `*-mediap.svc.ms` médiahosztjairól szolgálja ki, amelyeket a bélyegkép-hosztlista elutasított, ezért egyetlen OneDrive előnézet sem érkezett meg (éles napló, 2026-12-25). Most csak ez a szűk végződés engedélyezett, csak https-sel, méret- és formátumkorláttal, tokenfejléc küldése nélkül. Ugyanez a kiadás javítja a Drive előnézeteket a mély fotós mappákban: a bélyegkép-/embléma-pásztázás korlátai nem éheztetik tovább a mappákat nagy meghajtókon, a Drive előnézet letöltése fejléc nélkül, az eredeti linkkel és a Drive saját thumbnail végpontjával is újrapróbálkozik, és a sikertelen előnézet hibavárakozása frissítés után nem blokkol. Az 1.2.1 hozta a bélyegkép-javítást minden szolgáltatóra: a Google Drive, OneDrive és Box előnézete megbízhatóan megjelenik Nemóban (tokenfrissítés lekérés előtt, hitelesített Drive-előnézet, OneDrive bélyegkép-hosztok), a sikertelen fájlok nem blokkolják az előnézeti sort, és a fotós mappák korlátozott háttérkörökben telnek fel teljes fájl letöltése nélkül. MEGA és NAS esetén a szolgáltató nem ad előnézetet, ott csak a már letöltött vagy kitűzött fájlok kapnak bélyegképet. Az 1.2.0 hozta a saját NAS támogatást (WebDAV, SMB, SFTP) varázslóval és mentés előtti kapcsolatteszttel, plusz a prémium, kereshető, tagolt Súgót magyarul és angolul minden fő funkcióra.
ikonokkal, fiókkártyák szolgáltató-ikonnal, csatolási állapottal,
tárhelycsíkkal és utolsó szinkronnal, „Új szolgáltatás
hozzáadása” kártya, rendezettebb Fájlok nézet (név, szinkronállapot,
méret, módosítás dátuma, keresés), és a rendszert követő
világos/sötét téma. Minden meglévő funkció megmarad: csatolás,
szinkron, alváskezelés, frissítés telepítése választással,
megosztás és kitűzés. Csak valós adat jelenik meg — kitalált
szolgáltató vagy gomb nincs. Az 1.1.2 javítja a kártyafeliratok
átfedését és levágását nagyobb betűskálán, világosabb kerettel
választja el a kártyákat és a Beállítások csoportjait, és
automatikus GitHub-kiadást hoz: egy `vX.Y.Z` címke létrehozásakor
a .deb a címkézett forrásból épül (előbb tesztek) és SHA256
ellenőrzőösszeggel publikálódik. A Beállításokban Rendszer/
Világos/Sötét téma-kapcsoló is van, bélyegkép pedig csak a
szolgáltató kis előnézetéből készül (custom-icon a csatolásban,
Fájlok nézet) — böngészéskor előnézetért sosem töltődik le
teljes fájl.

**Dokumentumok:** [Biztonság](SECURITY.md) · [Adatvédelem](PRIVACY.md) · [Jogi szöveg](LEGAL.md) · [Harmadik féltől származó összetevők](NOTICE.md) · [Közreműködés](CONTRIBUTING.md) · [English](README.md)

## Alapelvek

Stabil működés, biztonság, minimális erőforrásigény, felhasználóbarát
használat, magyar/angol mindenhol. Magától semmit nem tölt le — fájl
csak megnyitásra vagy kifejezett kitűzésre érkezik. (A szinkronmappa
automatikus szinkronja a te kifejezett beállításod: csak már tisztán
szinkronizált mappára fut, lásd lent.) A telepítő soha nem indít
rendszerfrissítést, és meglévő csomagot sem frissít. Nulla telemetria;
adat csak a csatlakoztatott szolgáltató felé megy.

## Funkciók

### Files on demand (Google Drive mag)

- Felhőmappa a Nemo oldalsávjában, saját ikonnal; a mappa listázza a
  felhő teljes tartalmát, de fájl csak megnyitásra töltődik le
  (rclone `mount`, `--vfs-cache-mode full`).
- Méretkorlátos gyorsítótár (alap helykorlát 20 GB, állítható; a
  korlát az összes fiók gyorsítótárára együtt vonatkozik, a kitűzött
  másolatok külön számítanak), a gyorsítótár élettartama,
  felhő-ellenőrzési gyakoriság (alap 5 perc) és opcionális
  sávszélesség-korlát, mind a Beállításokban.
- Tálcaikon és ablak, egy példány fut (a második indítás előtérbe
  hozza az ablakot), automatikus indulás bejelentkezéskor
  (kapcsolható; ha a rendszerben kikapcsoltad, a ZsSync tiszteletben
  tartja és magától nem kapcsolja vissza).
- **Automatikus újracsatolás:** induláskor a korábban csatolt fiókok
  újra csatolódnak (kapcsolható), összeomlás vagy újraindítás után
  is. A már csatolt mappát felismeri, nem csatol rá duplán; az
  elakadt csatolást jelzi, és a félbehagyott rclone folyamatot nem
  hagyja árván.
- **Akkumulátor-, hálózat- és alváskezelés:** alacsony
  akkumulátorszintnél (alap küszöb 20%, állítható, UPower alapján) az
  automatikus műveletek szünetelnek — a kézi műveletet soha nem
  blokkolja. Hálózat elvesztésekor nem próbálkozik vég nélkül;
  hálózat visszatérésekor és alvásból ébredés után magától folytatja
  az automatikus szinkront és az újracsatolást.

### Állapotjelzések és kitűzés

- Emblémák Nemóban: zöld pipa (gépen van / kitűzve), kék felhő (csak
  felhőben), szinkron nyilak, piros jel (hiba/ütközés), megosztás jel.
  Az emblémaállapot csak metaadatból derül ki — a leolvasása soha nem
  tölt le fájltartalmat. Az emblémák csatolás, szinkron, kitűzés és
  megosztás után frissülnek.
- Jobb klikk Nemóban: **Mindig elérhető legyen** (kitűzés), **Hely
  felszabadítása**, **Szinkronizálás most**, **Megosztási link
  másolása**, **Megosztás visszavonása**.
- A kitűzés kifejezett offline másolatot tölt le; a hely
  felszabadítása törli a helyi másolatot. A gyorsítótár helykorlátjába
  a kitűzött másolatok nem számítanak bele.

### Helyi szinkronmappák

- Bármely helyi mappa hozzáadható kétirányú szinkronra egy
  felhőmappával (rclone `bisync`): a helyi módosítás felmegy, a
  felhőbeli lejön. A ZsSync saját beállításmappája (tokenek!), a
  csatolt felhőmappa és egymásba ágyazott mappák szinkronmappának nem
  adhatók meg — a program elutasítja őket.
- Az első szinkron mindig előnézettel indul és jóváhagyást kér — amíg
  nem mondasz igent, semmi nem változik. Megszakított vagy hibás
  szinkron után a következő futás szintén előnézetet és jóváhagyást
  kér. Tömeges törlésnél (alap: a fájlok több mint fele) szintén
  előnézet és jóváhagyás kell.
- **Automatikus szinkron** (alapból bekapcsolva, 15 percenként,
  állítható): csak olyan mappára fut, amely már legalább egyszer
  tisztán szinkronizált. Első és helyreállító szinkron soha nem fut
  magától.
- Ütközéskor nincs csendes felülírás: mindkét változat megmarad
  (`<név>.conflict1` / `.conflict2`), és az Ütközések fülön választhatod
  ki, melyik maradjon; a vesztes biztonsági mentésbe kerül, nem
  törlődik véglegesen.
- Törléskor a fájl előbb biztonsági mentésbe mozog; a mentések a
  programból listázhatók és visszaállíthatók (megőrzött verziók száma
  és kora állítható).
- Kizárási szabályok szerkeszthető alaplistával (`node_modules`,
  gyorsítótárak, ideiglenes fájlok, `.git`, …).
- Tevékenységnapló: mi szinkronizálódott, mikor, volt-e ütközés vagy
  hiba.
- Megosztási link jobb klikkre vagy a Fiókok fülről; a megosztott
  elemek jelzést kapnak, és a megosztás ugyanonnan vissza is vonható.

### Szolgáltatók, saját NAS, fiókok, varázsló

- Google Drive, OneDrive, MEGA, Box és saját NAS (WebDAV, SMB vagy
  SFTP, opcionálisan egy NAS-mappára gyökereztetve); szolgáltatónként
  több fiók is, mindegyik saját oldalsáv-bejegyzéssel és csatolási
  mappával. A NAS-varázsló mentés előtt teszteli a kapcsolatot;
  SFTP-nél az első csatlakozáskor rögzíti a szerver kulcsát (vagy a
  `~/.ssh/known_hosts` fájlt használja), későbbi kulcsváltozást
  megtagad.
- Első indítási varázsló: szolgáltató választása → bejelentkezés →
  kész. OAuth szolgáltatóknál a bejelentkezés böngészőben, a
  szolgáltató saját oldalán történik; a ZsSync a jelszavadat soha nem
  látja. A MEGA e-mailt és jelszót kér (+ 2FA, ha be van kapcsolva); a
  jelszó csak stdin-en megy az rclone-nak, és obscured formában kerül a
  ZsSync saját beállításmappájába (`~/.config/zssync/`, csak a
  tulajdonos olvashatja), naplóba soha. Sikertelen csatlakozás nem
  töröl meglévő fiókot, és félkész kapcsolatot sem hagy hátra.
- Tárhelyjelzés fiókonként (használt / összes / szabad), ahol a
  szolgáltató támogatja.
- Értesítés csak hibáról/ütközésről, kapcsolhatóan. A hibaüzenetekből
  és értesítésekből a titkok (token, jelszó) kiszűrődnek.
- **Titkosított mappa** (rclone `crypt`) meglévő fiók fölé: a
  szolgáltató csak titkosított fájlokat lát. Használat előtt olvasd el
  a varázslóban és lent a figyelmeztetést.
- Google Drive kuka listázása; a verzióelőzmény és a kuka
  visszaállítása egyébként a szolgáltató webes felületén történik
  (lásd a korlátokat).

### Csomagolás

- `.deb` csomag dupla kattintásos telepítéshez; a függőségek jönnek
  vele, a telepítés nem indít rendszerfrissítést. Eltávolításkor a
  csomag megtagadja a törlést, amíg a ZsSync fut vagy csatolás él —
  előbb lépj ki belőle.
- Felhasználói `install.sh` alternatíva (a ZsSyncnek magának nem kell
  sudo), őszinte hibajelzéssel és mentéssel felülírás előtt.
- Magyar/angol README, képernyőképek, jogi szöveg (lent).

## Telepítés

### Rendszerkövetelmény

A ZsSync **Linux Mint 22 vagy újabb** rendszert igényel (vagy más
Ubuntu 24.04 alapú vagy újabb rendszert), 64 bites Intel/AMD
(amd64) gépen. A régebbi Mint kiadások — például a Linux Mint
21.3 — tárolójában nincs `python3-pyqt6` csomag, ezért a ZsSync ott
nem telepíthető; a .deb telepítése teljesítetlen függőség hibával
megáll. Előbb frissíts Mint 22-re vagy újabbra. Az `install.sh`
ezt még másolás előtt ellenőrzi, és nyers apt-hiba helyett
érthetően elmagyarázza.

### A lehetőség: .deb (javasolt)

Dupla kattintás a `zssync_1.2.5_amd64.deb` fájlra a fájlkezelőben, vagy:

```bash
sudo apt install ./zssync_1.2.5_amd64.deb
```

A függőségeket (python3 ≥ 3.10, PyQt6, fuse3, libglib2.0-bin;
javasolt: Nemo, libnotify, zenity, xclip) a csomagkezelő telepíti.
Az rclone **nem** függőség: a ZsSync saját, rögzített v1.76.1-et
csomagol (amd64), telepítéskor ellenőrzőösszeggel ellenőrizve, mert a
disztribúciós rclone csomag évekkel régebbi lehet. Ez nem futtat
rendszerfrissítést. Az automatikus indulást és a Nemo jobb
klikk akciókat a ZsSync első indításkor állítja be a saját home
mappádban.

### B lehetőség: install.sh (felhasználói, sudo nélkül)

```bash
tar -xzf zssync-1.2.5.tar.gz && cd zssync-1.2.5 && ./install.sh
```

A `~/.local/lib/zssync` alá telepít, indítóval a `~/.local/bin/zssync`
helyen, menübejegyzéssel, ikonokkal, emblémaikonokkal és az öt Nemo
jobb klikk akcióval. Egyedi `XDG_DATA_HOME` esetén a menübejegyzés,
ikonok és akciók oda kerülnek (relatív XDG útvonalat a telepítő — az
XDG szabvány szerint — figyelmen kívül hagy).

A telepítő előbb ellenőrzi a függőségeket (python3 3.10+, PyQt6,
fusermount, gio; az rclone becsomagolt és ellenőrzőösszeggel
ellenőrzött, csak amd64 — más architektúrán őszintén jelzi és semmit
nem telepít). Ha valami hiányzik, megmutatja pontosan, mit
telepítene, apt dry-run előnézetet ad, és előbb kérdez; soha nem
futtat `apt update` / `apt upgrade` parancsot, és meglévő csomagot nem
frissít (`--no-upgrade`). Az `./install.sh --dry-run` pontos előnézet
(mit hozna létre, mit mentene és írna felül, hol ütközne); a `--yes`
igent mond a függőségkérdésre.

Őszinteségi szabályok: sikertelen másolásnál a telepítő hibát jelez és
nem 0 kilépési kóddal lép ki, nem írja ki, hogy „Kész”. Ha bármely
célhelyen symlink van, még másolás előtt megáll — symlinken át soha
nem ír. Meglévő, eltérő fájl felülírása előtt mentést készít a
`~/.local/lib/zssync/.backup-<időbélyeg>` mappába, és kiírja az
útvonalát. A telepítő újrafuttatása biztonságos (idempotens),
megszakított telepítés után is tisztán befejezi.

Indítás a menüből, vagy `zssync` / `~/.local/bin/zssync` paranccsal.

### C lehetőség: git-klónból (a repóban nincs bináris)

```bash
git clone <repository-url> zssync && cd zssync && ./install.sh
```

A repó nem tartalmaz bináris fájlokat. Telepítéskor az `install.sh`
észreveszi, mi hiányzik, és előbb előkészíti, hiba esetén őszintén
megállva: a `fetch-rclone.sh` letölti a rögzített rclone v1.76.1
változatot (linux/amd64) a hivatalos `downloads.rclone.org`
oldalról, és a zipet meg a binárist is ellenőrzi a rögzített SHA256
ellenőrzőösszegekkel, a `tools/make-icons.py` pedig előállítja a PNG
ikonokat az `assets/` mappában lévő SVG forrásokból (rsvg-convert,
inkscape, resvg, cairosvg vagy a PyQt6 QtSvg modulja közül az első
elérhetővel). Mindkét szkriptet kézzel is futtathatod telepítés
előtt. Egyik sem futtat rendszerfrissítést, és sudo sem kell
hozzájuk. Utána minden ugyanaz, mint a B lehetőségnél.

## Első indítás: a varázsló

Első indításkor (amíg nincs fiók) a varázsló nyílik: szolgáltató
választása, majd bejelentkezés.

- **Google Drive / OneDrive / Box:** a bejelentkezés böngészőben, a
  szolgáltató saját oldalán történik. Google esetén opcionális, de
  javasolt a saját OAuth `client_id` / `client_secret` (lásd a
  korlátokat). Mindkettőt üresen hagyva az rclone közös client_id-ját
  próbálja.
- **MEGA:** e-mail, jelszó és 2FA kód, ha használsz.
- **Titkosított mappa:** később, a Fiókok fülről hozható létre meglévő
  fiók fölé, saját jelszóval.

Csatlakozás után a fiók mappája megjelenik a Nemo oldalsávjában az
általad adott néven. További fiók bármikor hozzáadható a Fiókok
fülről; a varázsló is onnan nyitható újra (parancssorból a `--wizard`
kapcsoló kényszeríti).

## Mindennapi használat

- **Fiókok fül:** fióklista állapottal és tárhellyel,
  csatlakozás/leválasztás, csatolás indítása/leállítása, mappa
  megnyitása, megosztási link, megosztás visszavonása, kuka (Drive)
  vagy a szolgáltató webes felületének megnyitása, titkosított mappa
  hozzáadása, fiók eltávolítása megerősítéssel. A fiók eltávolítása
  leválaszt és törli a bejelentkezési adatot, de kitűzött másolatot
  soha nem töröl.
- **Kitűzés:** jobb klikk a felhőmappában lévő fájlon/mappán →
  *Mindig elérhető legyen (ZsSync)*. A másolat most letöltődik és
  offline is megmarad. A *Hely felszabadítása* törli a helyi másolatot;
  a fájl a felhőben marad.
- **Szinkronmappák fül:** helyi mappa hozzáadása, fiók és felhőbeli
  útvonal választása, kizárások ellenőrzése, az első szinkron
  előnézetének átnézése és jóváhagyása. Később az automatikus szinkron
  magától fut; kézzel a *Szinkronizálás most* gombbal indítható; a
  biztonsági mentések itt állíthatók vissza.
- **Tevékenység / Ütközések fül:** a tevékenységnapló, és a döntésre
  váró ütközésmásolatok (eredeti megtartása / ütközésmásolat
  megtartása; a másik változat biztonsági mentésbe kerül, nem
  törlődik).
- **Megosztás:** Fiókok fül → *Megosztási link másolása*, vagy jobb
  klikk → *Megosztási link másolása (ZsSync)* gyors nyilvános
  megtekintő linkhez. A párbeszédben fájlt/mappát választasz, majd
  jogosultságot: nyilvános megtekintés, nyilvános szerkesztés,
  korlátozott (csak meghívottak), vagy meghívás e-mail címmel
  megtekintésre/szerkesztésre. Szolgáltatónként más engedett (Drive:
  minden; OneDrive: nyilvános megtekintés/szerkesztés + meghívás, a
  korlátozott linkhez munkahelyi/iskolai fiók kellhet; Box:
  nyilvános megtekintés + meghívás, nyilvános szerkesztő link nincs;
  MEGA/titkosított mappa: szolgáltató weboldala), a párbeszéd ezt
  őszintén jelzi. Küldés előtt mindig megerősítést kér a program, a
  címzettel és jogosultsággal. A link gyorsítótárazott, újra kérve
  azonnal megvan. Visszavonás: jobb klikk → *Megosztás visszavonása
  (ZsSync)*, vagy a Fiókok fül gombja; a meghívottak hozzáférése a
  szolgáltató weboldalán szüntethető meg.
- **Titkosított mappa:** a benne lévő fájlok feltöltés előtt
  titkosítódnak (rclone `crypt`, szabványos fájlnév-titkosítás); a
  szolgáltató csak titkosított szöveget és titkosított neveket lát.
  **Figyelem: ha elveszíted a crypt jelszót, az adat
  visszaállíthatatlan — nincs jelszó-visszaállítás, senki nem tudja
  visszaállítani helyetted.** Őrizd a jelszót (és a második jelszót,
  ha adtál meg) jelszókezelőben vagy biztonságos helyen felírva — ne
  csak abban a felhőben, amit véd. Először eldobható mappával
  próbáld ki.
- **Titkosított mappa helyreállítása új gépen:** telepítsd a
  ZsSyncet, csatlakoztasd ugyanazt az alapfiókot (pl. Google Drive)
  a varázslóval, majd Fiókok fül → *Titkosított mappa hozzáadása*
  ugyanazzal a felhőmappa-névvel (alapból `ZsSyncVault`) és ugyanazzal
  a jelszóval. A program jelzi, hogy a mappa nem üres —
  helyreállításkor folytasd. Rossz jelszót érthető hibával elutasít,
  fiók nem jön létre. A régi beállításaid/tokenjeid nem kellenek:
  csak az alapfiók bejelentkezése és a titkosítási jelszó. Ez a
  helyreállítási út valódi rclone-os teszttel bizonyított (vault
  létrehozása, újracsatlakozás üres configgal, fájl visszaolvasása;
  rossz jelszó elutasítva).
- **Csatolás és könyvjelző:** a csatolt mappa egyszer szerepel az
  oldalsávban, Eszközök alatt, leválasztás gombbal. Ez nem
  könyvjelző: a csatolás élő kapcsolat a felhővel, a leválasztás
  megszünteti, a fájlok a felhőben maradnak. A ZsSync nem tesz hozzá
  duplázódó könyvjelző-bejegyzést.
- **Súgó / Névjegy:** a *Súgó* gomb közérthetően elmagyarázza a fő
  funkciókat és a helyreállítást; a *Névjegy* mutatja a verziót, a
  licencet és a becsomagolt rclone verzióját. Mindkettő magyarul és
  angolul.

## Saját Google OAuth-kliens (lépésről lépésre)

Miért kell? A ZsSync motorja, az rclone közös Google-kliensét a Google kivezeti és erősen korlátozza: bejelentkezéskor „403 rate_limit_exceeded” hiba jöhet, és a bejelentkezés nem sikerül. Saját klienssel a saját Google-fiókod kvótáját használod, ez a megbízható út. Egyszer kell megcsinálni, kb. 10 perc, ingyenes. A Client ID és Client secret csak a gépeden, a ZsSync saját, csak általad olvasható beállításfájljában tárolódik.

1. Nyisd meg a Google Cloud Console-t: console.cloud.google.com — jelentkezz be azzal a Google-fiókkal, amelynek a Drive-ját használni szeretnéd.
2. Fent, a projektválasztónál hozz létre új projektet (New Project), adj neki nevet (pl. ZsSync), és válaszd ki.
3. Engedélyezd a Drive API-t: APIs & Services → Library → keresd meg: Google Drive API → Enable.
4. OAuth consent screen: APIs & Services → OAuth consent screen. User type: External. App name: ZsSync. User support email: a saját e-mail címed. Developer contact email: szintén a saját címed. Mentsd el.
5. Data Access oldal: Add or remove scopes → lent: Manually add scopes → írd be pontosan ezt: https://www.googleapis.com/auth/drive → Add to table → Update → Save. (Ez adja a teljes Drive-hozzáférést, amivel a szinkron működik; a csak saját fájlokra szóló drive.file ehhez nem elég.)
6. Ha a Google indoklást kér (justification), írd be: „Drive sync client for my own Google Drive files on my Linux computer.” (Saját Drive-fájlok szinkronizáló kliense a saját Linux gépemen.)
7. Publikáld az alkalmazást: OAuth consent screen → Publish app → megerősítés. Így nem jár le 7 naponta a bejelentkezés. A Google ellenőrzése (verification) nem kötelező saját használatra; enélkül bejelentkezéskor figyelmeztetés jelenik meg, lásd a 10. pontot.
8. Kliens létrehozása: APIs & Services → Credentials → Create credentials → OAuth client ID → Application type: Desktop app → név: ZsSync → Create.
9. A megjelenő Client ID-t és Client secretet másold be a ZsSync varázslójába (Google Drive oldal, Saját OAuth client_id / client_secret mezők), majd lépj tovább a bejelentkezésre.
10. A böngészőben jelentkezz be és engedélyezd a hozzáférést. Ha „A Google nem ellenőrizte ezt az alkalmazást” (Google hasn't verified this app) figyelmeztetés jön: Advanced (Speciális) → Continue / Go to ZsSync (unsafe) → Allow (Engedélyezés). Ez azért van, mert a saját, nem ellenőrzött alkalmazásodról van szó — a saját gépeden futó ZsSync kap hozzáférést a saját Drive-odhoz.
Tipp: a Client ID/secret párost őrizd meg (pl. jelszókezelőben); új gépen ugyanezt írod be a varázslóba, nem kell újat készíteni.

## Beállítások

Nyelv (HU/EN), gyorsítótár helykorlátja (összes fiókra együtt),
gyorsítótár élettartama, felhő-ellenőrzési gyakoriság,
sávszélesség-korlát, automatikus szinkron és időköze, automatikus
újracsatolás induláskor, automatikus műveletek szüneteltetése alacsony
akkumulátornál és a küszöb, tömeges törlés jóváhagyási küszöbe,
megőrzött biztonsági mentések, automatikus indulás, értesítések, és a
szinkronmappák kizárási listája.

## Eltávolítás

- `.deb`-ből telepítve: távolítsd el a csomagkezelővel
  (`sudo apt remove zssync`). Ha a ZsSync fut vagy csatolás él, a
  csomag megtagadja az eltávolítást és megmondja, mit tegyél (lépj ki
  a ZsSyncből, válaszd le a mappákat, próbáld újra). A csomag
  eltávolítása — purge esetén is — soha nem nyúl a home mappádban lévő
  beállításokhoz, tokenekhez, gyorsítótárhoz és kitűzött másolatokhoz.
- `install.sh`-val telepítve: futtasd az `./uninstall.sh` parancsot.
  Leválaszt minden fiókot, törli a ZsSync saját fájljait, a Nemo
  akciókat, az emblémaikonokat és az oldalsáv-könyvjelzőket (mások
  könyvjelzői megmaradnak; ismeretlen fájlt a program mappájában nem
  töröl). Ha a ZsSync fut, vagy a leválasztás nem sikerül, az
  eltávolító megáll és semmit nem töröl — élő csatolás alól nem
  törlünk.

  A beállítások, bejelentkezési tokenek, gyorsítótár, naplók és
  kitűzött másolatok a te adataid: **a `--yes` önmagában soha nem
  törli őket.** Törlésükhöz külön kapcsoló kell:

  ```bash
  ./uninstall.sh --yes              # csak programfájlok, adat marad
  ./uninstall.sh --purge-data       # beállítás/token/gyorsítótár is törlődik,
                                    # kitűzött másolat csak külön igenre
  ./uninstall.sh --purge-data --yes # minden törlődik, kitűzött is
  ./uninstall.sh --dry-run          # csak előnézet, semmit nem töröl
  ```

  Kapcsoló nélkül az eltávolító rákérdez az adatokra (alapból nem), a
  kitűzött másolatokra mindig külön figyelmeztetéssel. A `--purge` a
  `--purge-data` régi neve, ugyanazt jelenti.

## Biztonsági korlátok (őszinte lista)

- **A cél Mint gépen még nem tesztelt.** A FUSE csatolás, a Nemo
  oldalsáv-bejegyzések, az emblémák megjelenése/frissülése, az
  előnézeti képek viselkedése, az UPower akkumulátorjelzés, az
  alvás/ébredés és mind a négy szolgáltató valódi OAuth bejelentkezése
  csak egységtesztekkel bizonyított a build VM-en, amelyen nincs FUSE.
  A bizonyítás a lenti tesztlista.
- **A tokenek a gépeden vannak**, a `~/.config/zssync/` mappában, csak
  a tulajdonos által olvashatóan (0600/0700 jogosultság). Aki a
  felhasználói fiókodhoz hozzáfér, a felhőfiókjaidhoz is hozzáférhet
  rajtuk keresztül — a gép zárolása és a lemeztitkosítás a te
  védelmed. A ZsSync a titkokat kiszűri a naplókból és hibaüzenetekből,
  de a tokenfájl maga érzékeny.
- **A megosztási link nyilvános.** A megerősítő dialógus csak akkor
  jelenik meg, ha van zenity vagy kdialog a gépen; nélkülük a link
  megerősítés nélkül készül, de az értesítés és a visszavonási út
  akkor is megjelenik (értesítéshez libnotify és bekapcsolt
  értesítések kellenek). A vágólapra másoláshoz xclip vagy wl-copy
  kell; ha hiányzik, a ZsSync ezt őszintén jelzi.
- **Előnézeti képek Nemóban.** A ZsSync minden felhőmappára
  mappánkénti előnézet-tiltást ír
  (`metadata::show-thumbnails=false`) és lista nézetet
  alapértelmez. A jelenlegi Nemóból kikerült a globális
  `per-folder` érték, ezért az egykattintásos átállítás lekérdezi
  az engedélyezett értékeket (`gsettings range`), és ahol a
  `per-folder` hiányzik, az `inherit-show-thumbnails` öröklést
  kapcsolja be: az almappák követik a felhőgyökér tiltását, a
  saját mappáidban az előnézet marad. Ezt csak a gomb
  megnyomásakor változtatja meg. Szolgáltatói előnézeti kép
  (Drive/OneDrive) a ZsSync Fájlok fülén és a csatoláson belül
  egyedi ikon metaadatként Nemóban is megjelenik (alapból be,
  Beállításokban kapcsolható; helyi fájlt sosem érint).
  Kísérleti saját `.thumbnailer` is kapcsolható a
  Beállításokban; alapból ki van kapcsolva, mert a
  thumbnailer-regisztráció MIME-típusonként az egész rendszerre
  szól, és a felhőmappák előnézet-tiltása miatt a Nemo esetleg
  meg sem hívja. Hogy a Nemo ikonnézetben valóban mutatja-e az
  egyedi ikont, éles megerősítést igényel.
- **Az automatikus szinkron csak tisztán szinkronizált mappára fut**,
  de a szinkron természeténél fogva a törlés és a felülírás is
  szinkronizálódik (mentéssel). Ha egy helyi mappa véletlenül
  kiürül, a tömeges-törlés védelem előnézetet kér; a mentésekből a
  törölt fájlok visszaállíthatók, de a ZsSync nem helyettesíti a
  biztonsági mentést.
- **Az akkumulátor-szünet UPowerre épül.** Ha a gépen nincs UPower
  vagy nem ad töltöttséget, a szünet nem lép életbe; az automatikus
  műveletek ilyenkor hálózatról és akkumulátorról is futnak.
- **Az OneDrive meghajtóválasztás törékeny.** Böngészős bejelentkezés
  után az rclone interaktívan kérdezi, melyik meghajtót használja; a
  ZsSync az első/alapértelmezett választ adja és ellenőrzi az
  eredményt, hiba esetén a részleges remote-ot takarítja. Több
  meghajtós üzleti/SharePoint környezetben kézi rclone beállítás
  kellhet.
- **A verzióelőzmény és a kuka visszaállítása a legtöbb szolgáltatónál
  csak webes:** az rclone nem tudja. A Google Drive kukája listázható
  a ZsSyncben; a visszaállítás és a régi változatok a szolgáltató
  webes felületén érhetők el. A ZsSync saját szinkron-mentései
  (törölt/ütközés-vesztes fájlok) helyben vannak és a programból
  visszaállíthatók.
- **A kitűzött másolatok külön tárolóban vannak**
  (`~/.local/share/zssync/pinned/`), nem a csatolt mappán belül.
  Offline másolatok: a kitűzött másolat szerkesztése nem tölt fel;
  szerkesztéshez a csatolt mappában lévő fájlt használd. Az
  eltávolítás megőrzi őket, hacsak kifejezetten nem törlöd.
- **Csatolt állapotban a hely felszabadítása** törli a kitűzést és a
  kitűzött másolatot, de a csatolt fiók VFS gyorsítótár-bejegyzését nem
  bántja (a helykorlát idővel kiszorítja). Azonnali
  gyorsítótár-takarításhoz előbb válaszd le a csatolást.
- **A Google közös client_id-ját kivezetik / erősen korlátozzák** (az
  rclone dokumentációja szerint 2026-ban megszűnik; újabb hírek
  szerint 2027. április 1-től erősen korlátozott). A saját client_id a
  biztonságos út: <https://rclone.org/drive/> („Making your own
  client_id”).
- **A Google Docs/Sheets fájlok** nem szinkronizálódnak rendes
  fájlként; azokat böngészőben kell megnyitni. Ez minden Linux
  megoldásnál így van.
- A felhőbeli változás észlelése perces, nem másodperces. Internet
  nélkül csak a kitűzött és gyorsítótárban lévő fájlok nyílnak meg.
- Az emblémák Nemo/GVFS funkció; más fájlkezelőben (Nautilus, Dolphin)
  ebben a verzióban nem garantáltak.
- Az rclone interaktív bejelentkezési kérdéssorait az rclone v1.76.1
  verzióval a böngészős lépésig ellenőriztük; más verzió eltérhet. A
  létrehozott remote-okat a program utólag ellenőrzi és hiba esetén
  takarítja. A ZsSync mindig a becsomagolt rclone-ját futtatja, soha a
  rendszerét; ha a becsomagolt példány hiányzik és csak ősi
  rendszer-rclone található, érthető üzenettel elutasít a bejelentkezés
  közbeni elhasalás helyett. A csomag ezért csak amd64.

## Kézi tesztlista

Először tesztfiókkal / tesztmappával, ne éles adatokkal. Haladj
szakaszok szerint; ahol kéri, jegyezd fel a gyorsítótár méretét:

```bash
du -sh ~/.cache/zssync
```

### csatolás és files on demand

1. Telepítés (.deb dupla kattintással, külön az `install.sh` is);
   ellenőrizd, hogy nem futott rendszerfrissítés, és a hiányzó
   függőségeket előbb megmutatta és megkérdezte. `install.sh --dry-run`
   pontos előnézetet ad, semmit nem másol.
2. Varázsló: Google Drive csatlakozás böngészőben; az oldalsáv-
   bejegyzés megjelenik, a többi könyvjelződ érintetlen.
3. **Listázás nem tölt le:** jegyezd fel a gyorsítótár méretét, nyisd
   meg a felhőmappát lista nézetben, görgess körbe, nézd meg újra —
   fájltartalommal nem nőhet.
4. **Előnézeti kép ellenőrzés:** fotós mappánál jegyezd fel a méretet,
   nyisd meg ikonos nézetben, várj, nézd meg újra. Ha nőtt, az
   előnézeti képek letöltöttek; jelezd:
   `gsettings get org.nemo.preferences show-image-thumbnails`.
5. **Megnyitás letölt:** nyiss meg egy fájlt; nő a gyorsítótár, a fájl
   rendesen megnyílik.
6. **Helyi módosítás felmegy / felhőbeli módosítás lejön:** módosíts
   egy kis szövegfájlt mindkét oldalon, várj legfeljebb az ellenőrzési
   gyakoriságot, ellenőrizd.
7. **Helykorlát:** kis gyorsítótár-korlát, újracsatolás, több nagy fájl
   megnyitása, a gyorsítótár a korlát körül marad (több fióknál
   együtt is).
8. **Tiszta leválasztás** az ablakból; a mappa üres, a Nemo nem akad.
9. **Újraindítás és automatikus újracsatolás:** csatolt állapotban
   lépj ki és indítsd újra a ZsSyncet — a fiók magától újra csatol.
   Gép újraindítása: az automatikus indulás a beállítást követi, a
   csatolás helyreáll. Második indítás előtérbe hozza az ablakot.
   Nyelvváltás HU/EN mindent vált.
10. **Hálózat és alvás:** csatolt állapotban kapcsold ki a Wi-Fi-t,
    várj, kapcsold vissza — a csatolás és az automatikus szinkron
    magától helyreáll, hibaüzenet-özön nélkül. Altasd el a gépet
    csatolt állapotban, ébreszd fel — ugyanez.
11. **Akkumulátor:** húzd ki a töltőt a küszöb feletti töltöttséggel,
    majd állítsd a küszöböt a töltöttség fölé: az automatikus szinkron
    szünetel, a kézi *Szinkronizálás most* továbbra is működik.

### emblémák és kitűzés

12. Emblémák látszanak Nemóban: felhőben lévő fájlon felhő, megnyitott
    fájlon pipa; emblémafrissülés megnyitás/kitűzés/megosztás után.
13. Jobb klikk **Mindig elérhető legyen** egy mappán; offline (vagy
    leválasztás után) nyisd meg a kitűzött másolatot innen:
    `~/.local/share/zssync/pinned/`.
14. **Hely felszabadítása** törli a kitűzött másolatot; a fájl a
    felhőben marad.
15. A helykorlát kitűzött másolatok mellett is él (a kitűzött nem
    számít bele).

### szinkronmappák

16. Helyi tesztmappa hozzáadása; az első szinkron előnézete a várt
    változásokat mutatja, jóváhagyás előtt semmi nem történik;
    jóváhagyás után mindkét oldal egyezik. Próbáld meg szinkronmappának
    megadni a `~/.config/zssync` mappát és a csatolt felhőmappát is —
    mindkettőt el kell utasítania.
17. **Automatikus szinkron:** módosíts egy fájlt a szinkronmappában,
    és várd meg az automatikus időközt (vagy állítsd 1 percre): magától
    szinkronizálódik, tevékenységnapló-bejegyzéssel.
18. Módosítás mindkét oldalon szinkron előtt → ütközésmásolatok
    keletkeznek, az Ütközések fülön listázva; oldj fel mindkét
    irányban egyszer; a vesztes mentésbe kerül, nem törlődik.
19. Fájl törlése helyben, szinkron, visszaállítás a mentéslistából.
    Sok fájl törlése egyszerre → előnézet és jóváhagyás kell.
20. Kizárt fájl (`*.tmp`, `node_modules/…`) nem szinkronizálódik.
21. A tevékenységnapló mutatja a szinkronokat, ütközéseket, hibát.
22. Jobb klikkes megosztás: megerősítő dialógus jelenik meg (zenity),
    „Nem” esetén nem készül link; „Igen” esetén a link vágólapra
    kerül, értesítés figyelmeztet a nyilvános jellegre, a megosztás
    jel megjelenik. **Megosztás visszavonása** jobb klikkre: a link
    ezután nem nyílik meg böngészőben.

### szolgáltatók és varázsló

23. OneDrive (figyeld a meghajtóválasztást), MEGA (2FA-val és anélkül,
    ha lehet) és Box csatlakozás; mindegyik saját oldalsáv-bejegyzést
    kap; listázás nem tölt le (gyorsítótár-ellenőrzés fiókonként).
    Szándékosan rossz jelszóval próbált csatlakozás nem töröl meglévő
    fiókot és nem hagy félkész kapcsolatot.
24. Ugyanazon szolgáltató második fiókja megfér az elsővel; a
    tárhelyjelzés fiókonként hihető.
25. Titkosított mappa tesztfiókon: fájl feltöltése, a szolgáltató webes
    felületén csak titkosított tartalom látszik; rossz jelszó
    viselkedése értett; jelszó biztonságban.
26. Értesítés kényszerített hibánál/ütközésnél; a kapcsoló működik.
27. Drive kuka listázása mutatja a törölt tesztfájlt; visszaállítás
    weben.

### csomagolás és eltávolítás

28. A `.deb` dupla kattintással települ tiszta Minten; menübejegyzés,
    ikon, öt Nemo akció megvan; nincs rendszerfrissítés. Futó ZsSync
    mellett `sudo apt remove zssync` megtagadja az eltávolítást és
    megmondja, mit tegyél; kilépés után az eltávolítás sikerül, a
    beállítás/token/kitűzött másolat megmarad.
29. `install.sh` kétszer egymás után (idempotens, második futás 0 fájlt
    másol); symlinkelt indító esetén a telepítő megáll és semmit nem
    ír felül. `uninstall.sh --yes` után nem marad programfájl, akció,
    embléma, könyvjelző, és a beállítás/token/kitűzött megmarad;
    `--purge-data` a beállítást/tokent törli, a kitűzött csak külön
    igenre; `--purge-data --yes` mindent töröl.
30. Üresjárati erőforrás: a tálcaalkalmazás közel 0% CPU, ha semmi nem
    történik.
31. Offline indítás / nincs hálózat: érthető hiba, nincs akadás, nincs
    adatvesztés; újracsatlakozás után helyreáll.
32. **0.5.2 ellenőrzések:** a betűk jól olvashatók a rendszer
    betűméret-arányával (1,2-es aránynál is); egyetlen gomb vagy szöveg
    sem vágódik le a főablakban és a varázslóban, magyarul és angolul;
    a megjelenített név mindenhol ZsSync; a nyelvváltás a Beállítások
    első sora; Google-csatlakozásnál megnyílik a böngészős
    bejelentkezés (a becsomagolt rclone fut, nem a rendszeré), hiba
    esetén a **Részletek** mutatja a pontos, titokmentesített okot.

33. **0.5.3 ellenőrzések:** Google/OneDrive/Box csatlakozásnál valóban
    megnyílik a böngészős bejelentkezés (megosztott és saját
    client_id esetén is); MEGA jelszóval/2FA-val csatlakozik;
    megszakított vagy sikertelen csatlakozás után a **Try again**
    azonnal működik (nincs „already running”); a ZsSync második
    indítása hibaértesítés nélkül hozza előtérbe a meglévő ablakot.

34. **0.5.4 ellenőrzések:** kitöltött saját client_id/client_secret
    esetén a varázsló jelzi, hogy a bejelentkezés a saját OAuth
    klienssel indul, és a böngészős bejelentkezés tényleg azt
    használja (nincs közös klienses korlátozási hiba); üres mezőknél
    jelzi, hogy a közös kliens lesz használva.
35. **0.5.5 ellenőrzések:** nincs levágott szöveg 1,2 betűskálán
    (főablak, varázsló, beállítások); felhő/pipa emblémák látszanak
    Nemóban (ha nem, egyszer `nemo --quit` újraindítás); jobb klikkes
    menüpontok egyszer szerepelnek; Google Drive egyszer az
    oldalsávban; a Fájlok fül listázza a csatolást utolsó/következő
    szinkronnal, a Szinkronizálás most működik; a mappanavigáció
    gyors, a módosítási dátum frissül szerkesztés+feltöltés után; a
    gyorsítótár kicsi marad fotós mappa listázása után (előnézeti
    képek); tálca/értesítés a ZsSync ikont mutatja; a Kuka után
    visszatér a felület; OneDrive csatlakozás vagy működik, vagy
    érthető hibát mutat Részletekkel (és a próbálkozás benne van a
    naplóban); megosztás fájlválasztóval és jogosultságválasztással
    működik, második linkkérés azonnali, az e-mailes meghívás
    megérkezik és a választott megtekintést/szerkesztést adja
    (először második fiókkal/címmel teszteld).
36. **0.5.6 ellenőrzések:** az OneDrive csatlakozás a böngészős
    „Success!” oldal után végigmegy (személyes fiókkal is); a tálcán
    a ZsSync felhő ikon látszik, nem fogaskerék (frissítéskor előbb
    lépj ki a régi példányból); az ablak alján az előnézeti kép
    figyelmeztetése teljesen olvasható/görgethető; az emblémák
    minden gyökér fájlon és mappán megjelennek Nemóban, nem csak
    néhányon. Ha az emblémák továbbra sem látszanak: lépj ki a
    ZsSyncből, telepítsd, indítsd el, várj egy percet csatolt
    mappával, majd indítsd újra egyszer a Nemót (`nemo --quit`) és
    nyisd meg újra a felhőmappát (ikonos nézetben legnagyobbak a
    jelzések). Ha még mindig nincs: a főablak most figyelmeztetést
    mutat, és a napló
    (`grep -i emblem ~/.local/share/zssync/logs/zssync.log`)
    megmondja az okot — küldd el azt a sort.
37. **0.5.6 zárolás/gyorsítótár ellenőrzések:** LibreOffice fájl
    megnyitása a felhőmappában nem tölt fel `.~lock.*#` fájlt (az
    Aktivitásban nincs ilyen feltöltés); Aktivitás → Zárolási fájlok
    takarítása megtalálja és megerősítés után törli a felhőben lévő
    zárolási fájlokat; az Aktivitás bejegyzései magyarul olvashatók,
    nem nyers kóddal; a Gyorsítótár részletei megmutatja a
    legnagyobb gyorsítótárazott fájlokat, az ürítés leválasztott
    fióknál helyet szabadít fel, kitűzött másolatot sosem töröl.
38. **0.5.9 ellenőrzések:** az egykattintásos előnézet-átállítás
    sikerül (nem kér kézi beállítást); fotós/videós felhőmappába
    belépve a gyorsítótár nem nő; a Fájlok fül Drive/OneDrive
    esetén kis szolgáltatói előnézeti képet mutat teljes fájl
    letöltése nélkül; zöld pipát csak a tényleg gépen lévő fájl
    kap, a csak felhőben lévő felhőt mutat; a memóriaigény
    (`ps`) kisebb, mint 0.5.7 alatt (Python + rclone csatolások).

40. **0.5.10 ellenőrzések:** csatolt állapotban altatás: a gép elalszik, ébredéskor a csatolások maguktól visszaállnak, a fájlok elérhetők; ismételt altatás/ébredés is rendben. Ha nem: `grep -i sleep ~/.local/share/zssync/logs/zssync.log` utolsó sorai az okot mutatják.
39. **0.5.9 ellenőrzések:** frissítés előtt lépj ki a ZsSyncből
    (a telepítő futás közben megtagadja); a korlátozott
    megosztási link ténylegesen ne nyíljon meg bárkinek; fotós
    mappába lépve kis szolgáltatói előnézet látszódjon Nemóban
    gyorsítótár-növekedés nélkül; sok fájl törlése valós
    törlésszámmal kérdezzen; frissítés után ne legyen duplikált
    csatolás (`ps` fiókonként egy rclone-t mutasson).

41. **1.0.0 ellenőrzések:** Névjegy → Frissítés keresése őszintén válaszol (naprakész / új kiadás / keresés sikertelen); a frissítésjelzés kikapcsolása a Beállításokban megállítja az automatikus keresést; a varázsló Google oldalának gombjai a megfelelő Console oldalakat nyitják, a Scope/Indoklás másolása vágólapra tesz; hibás Client ID érthető hibát ad; Fiókok → Kuka és korábbi verziók Drive/OneDrive esetén listázza a kukát és egy fájl verzióit, megerősítés után visszaállít azonos nevű élő fájl felülírása nélkül; a felhőben módosult kitűzött fájl magától frissül, a helyben módosított kitűzött másolat ütközésként jelentkezik és megmarad, a felhőből törölt kitűzött másolata is megmarad.
42. **Box éles ellenőrzés (bizonyított 2026-12-25):** a Box csatlakozás és csatolás működik; mind a négy szolgáltató + a titkosított mappa egyszerre csatolva, oldalsávban mindegyik egyszer. Továbbra is nyitott: a képernyőképen állapotjelzés (felhő/pipa) nem látszott a mappákon, és az oldalsáv ikonja általános meghajtóikon maradt, nem saját felhőikon — élesben még nem bizonyított.

## Fejlesztés

A mag logika Qt-tól független és hamis rclone-nal egységtesztelt
(`zssync_core.py`, `zssync_accounts.py`, `zssync_sync.py`); a PyQt6
felület a `zssync_app.py`, a belépési pont a `zssync.py`. A
telepítő/eltávolító viselkedését teszt-HOME-os próbák bizonyítják
(`tests/test_packaging.py`):

```bash
python3 -m unittest discover -s tests -v
./packaging/build_deb.sh   # packaging/zssync_1.2.5_amd64.deb készül
SOURCE_DATE_EPOCH=1767225600 ./packaging/build_deb.sh  # reprodukálható
```

A kiadás automatikus: egy `vX.Y.Z` címke (a programverzióval
egyezően) elindítja a `.github/workflows/release.yml`
munkafolyamatot, amely lefuttatja a teszteket, SHA256
ellenőrzéssel letölti a rögzített rclone-t, legenerálja az
ikonokat, megépíti a .deb-et és GitHub release-t publikál a
csomaggal és az ellenőrzőösszegével. A munkafolyamat meglévő
címkére kézzel is indítható.

## Jogi szöveg

A ZsSync független nyílt forráskódú projekt. Nem áll kapcsolatban a
Google, a Microsoft, a MEGA vagy a Box céggel, és azok nem támogatják
vagy hagyják jóvá. A Google Drive, OneDrive, MEGA, Box és minden más
terméknév és védjegy a tulajdonosaiké. A ZsSync az rclone-on keresztül
használja a szolgáltatók nyilvános felületeit; az egyes szolgáltatók
használatára továbbra is az adott szolgáltató feltételei vonatkoznak.

A ZsSync saját kódja szabad szoftver MIT licenc alatt (lásd
`LICENSE`). A felület PyQt6-ot használ, amely GPLv3 licencű; a
PyQt6 rendszerfüggőség, nem része a csomagnak, de a ZsSync
PyQt6-tal együtt történő terjesztésének követnie kell a GPLv3
feltételeit (lásd `LICENSE`; ez nem jogi tanács).
**Garancia nélkül:** a szoftver „ahogy van” alapon érhető el, mindenféle
garancia nélkül; a szerzők nem felelnek adatvesztésért vagy egyéb
kárért. A szinkronizáló szoftver hibás működés esetén adatot
pusztíthat — legyen biztonsági mentésed, és először tesztfiókkal /
tesztmappával próbáld ki, mielőtt éles fájlokat bízol rá. Ha egy
titkosított mappa jelszava elvész, azt az adatot senki nem tudja
visszaállítani.

További dokumentumok: [`SECURITY.md`](SECURITY.md) (biztonsági
probléma bejelentése, titkok kezelése), [`PRIVACY.md`](PRIVACY.md)
(mit tárol helyben, hova megy hálózati forgalom — nincs telemetria,
nincs saját szerver), [`NOTICE.md`](NOTICE.md) (harmadik féltől
származó összetevők: rclone MIT, PyQt6 GPLv3),
[`LEGAL.md`](LEGAL.md) (felelősségkizárás, szolgáltatói
feltételek), [`CONTRIBUTING.md`](CONTRIBUTING.md) (közreműködés).
