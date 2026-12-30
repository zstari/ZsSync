# ZsSync

Felhőszinkron a nagy Linux disztribúciókra, a gyári Google Drive /
OneDrive kliensek
élményével: a felhőmappáid megjelennek a fájlkezelő oldalsávjában,
a fájlok csak megnyitásra töltődnek le, és minden magyarul és
angolul is elérhető.

*In English: [README.md](README.md)*

**Szolgáltatók:** Google Drive, OneDrive, MEGA, Box és saját NAS
(WebDAV, SMB vagy SFTP). Szolgáltatónként több fiók is
csatlakoztatható egyszerre, mindegyik saját oldalsáv-bejegyzéssel.

**Dokumentumok:** [Biztonság](SECURITY.md) ·
[Adatvédelem](PRIVACY.md) · [Jogi szöveg](LEGAL.md) ·
[Harmadik féltől származó összetevők](NOTICE.md) ·
[Közreműködés](CONTRIBUTING.md) · [English](README.md)

![ZsSync Fiókok nézet](docs/screenshots/zssync-accounts.png)

*Fiókok nézet.*

<img src="docs/screenshots/zssync-settings.png" alt="ZsSync Beállítások" width="560">

*Beállítások: nyelv, téma és betűméret.*

## Funkciók

- **Fájlok csak megnyitásra.** A felhőmappa mindent listáz, de fájl
  csak megnyitásra vagy kitűzésre töltődik le. Böngészéskor és
  fotóelőnézetnél sosem töltődik le teljes fájl: a bélyegkép a
  szolgáltató kis előnézeti képéből készül, ahol van ilyen.
- **Fájlkezelő-integráció** Nemóban, Nautilusban (GNOME) és
  Dolphinban (KDE): oldalsáv-bejegyzés és jobbklikkes műveletek
  mindháromban, állapotjelzések Nemóban és Nautilusban (zöld
  pipa = gépen van, kék felhő = csak felhőben, szinkron nyilak,
  hiba/ütközés és megosztás jel).
- **Fájlok nézet.** Jobb klikk menü megnyitással, kitűzéssel,
  megosztással, verziókkal, átnevezéssel és törléssel, több
  kijelölés, rendezés és szűrés, keresés az egész fiókban,
  előnézet, kattintható útvonal és húzd-és-ejtsd feltöltés.
- **Kitűzés.** Jobb klikk egy fájlon vagy mappán → *Mindig
  elérhető legyen* az offline másolathoz; a *Hely felszabadítása*
  törli a helyi másolatot. A fájl mindkét esetben a felhőben marad.
- **Helyi szinkronmappák.** Bármely helyi mappa kétirányban
  szinkronizálható egy felhőmappával. Az első szinkron mindig
  előnézetet mutat és jóváhagyást kér; ütközéskor mindkét változat
  megmarad, te választasz közülük, a törlés pedig visszaállítható
  biztonsági mentésbe kerül.
- **Megosztás.** Megosztási link a programból vagy jobb klikkre,
  nyilvános megtekintéssel/szerkesztéssel, korlátozott
  hozzáféréssel vagy e-mailes meghívással, ahol a szolgáltató
  engedi; a megosztás ugyanonnan vissza is vonható.
- **Titkosított mappa.** Meglévő fiók fölé létrehozott extra
  mappa, ahol a fájlok feltöltés előtt titkosítódnak, így a
  szolgáltató csak titkosított adatot lát.
- **Kuka és korábbi verziók** Google Drive és OneDrive esetén, a
  programból visszaállíthatóan.
- **Mindennapi kényelem:** tálcaikon, automatikus indulás,
  automatikus újracsatolás újraindítás és alvásból ébredés után,
  szünet alacsony akkumulátornál, állítható gyorsítótár-helykorlát,
  világos/sötét téma és betűméret (a rendszert követve vagy a
  Beállításokban megadva), kereshető Súgó, és frissítésjelzés
  telepítési választással — frissítéshez nem kell GitHubra menni.
- **Nulla telemetria.** Adat csak a csatlakoztatott szolgáltató
  felé megy. A telepítő soha nem indít rendszerfrissítést.

## Rendszerkövetelmény

A ZsSync a **nagy Linux disztribúciókon** működik .deb csomaggal:
Ubuntu és Ubuntu alapú rendszerek (például Linux Mint 22 vagy
újabb, Kubuntu), Debian alapú rendszerek, 64 bites Intel/AMD
(amd64) gépen. Ubuntu 24.04 alapú vagy újabb rendszer kell, ahol
elérhető a `python3-pyqt6` csomag. Régebbi rendszeren — például
Linux Mint 21.3-on — ez nincs meg, ezért a ZsSync ott nem
telepíthető; a .deb telepítése teljesítetlen függőség hibával
megáll. Ilyenkor előbb frissítsd a rendszert.

## Telepítés

Töltsd le a legújabb `.deb` csomagot a
[Releases](https://github.com/zstari/ZsSync/releases) oldalról, és
kattints rá duplán a fájlkezelőben, vagy:

```bash
sudo apt install ./zssync_1.4.0_amd64.deb
```

A függőségeket a csomagkezelő telepíti; a telepítés nem indít
rendszerfrissítést. Az automatikus indulást és a fájlkezelő
jobbklikkes műveleteket (Nemo, Nautilus, Dolphin) a ZsSync első
indításkor állítja be a saját home mappádban.

Alternatíva sudo nélkül: csomagold ki a forrásarchívumot, és
futtasd az `./install.sh` parancsot. Előbb ellenőrzi a
függőségeket, megmutatja pontosan, mit tenne, és kérdez, mielőtt
bármit telepítene. Az `./install.sh --dry-run` előnézet, semmit
nem másol. Git-klónból ugyanez a szkript a becsomagolt
szinkronmotort is letölti és az ikonokat is legenerálja,
ellenőrzőösszeg-ellenőrzéssel.

## Első indítás

Első indításkor varázsló nyílik: szolgáltató választása, majd
bejelentkezés.

- **Google Drive / OneDrive / Box:** a bejelentkezés böngészőben,
  a szolgáltató saját oldalán történik; a ZsSync a jelszavadat
  soha nem látja.
- **MEGA:** e-mail, jelszó és 2FA kód, ha használsz.
- **Saját NAS:** cím, felhasználónév és jelszó megadása, WebDAV,
  SMB vagy SFTP választása, mentés előtti kapcsolatteszt.
- **Titkosított mappa:** később, a Fiókok nézetből hozható létre
  meglévő fiók fölé, saját jelszóval.

Csatlakozás után a fiók mappája megjelenik a fájlkezelő oldalsávjában.
További fiók bármikor hozzáadható a Fiókok nézetből.

### Saját Google OAuth-kliens (javasolt)

A Google erősen korlátozza a ZsSync szinkronmotorjának közös
bejelentkezési kliensét, ezért a Google-bejelentkezés elhasalhat.
Saját, ingyenes klienssel a saját fiókod kvótáját használod — ez
a megbízható út. Egyszer kell megcsinálni, kb. tíz perc:

1. Nyisd meg a [Google Cloud Console](https://console.cloud.google.com)
   oldalt, jelentkezz be, és hozz létre új projektet (például
   „ZsSync”).
2. APIs & Services → Library → engedélyezd a **Google Drive
   API**-t.
3. APIs & Services → OAuth consent screen: user type **External**,
   alkalmazásnév **ZsSync**, a saját e-mail címed támogatási és
   fejlesztői kapcsolatként. Mentsd el.
4. Data Access → Add or remove scopes → kézzel add hozzá pontosan
   ezt: `https://www.googleapis.com/auth/drive`, majd mentsd el.
5. Publikáld az alkalmazást (OAuth consent screen → Publish app),
   így a bejelentkezés nem jár le hétnaponta.
6. APIs & Services → Credentials → Create credentials → OAuth
   client ID → **Desktop app**, név **ZsSync**.
7. A Client ID-t és Client secretet másold be a ZsSync
   varázslójába, majd jelentkezz be a böngészőben. Ha a Google
   figyelmeztet, hogy az alkalmazás nincs ellenőrizve, válaszd az
   Advanced → Continue → Allow lehetőséget: a saját
   alkalmazásodról van szó, a saját gépeden, a saját Drive-odhoz.

A Client ID/secret párost őrizd meg (például jelszókezelőben); új
gépen ugyanezt írod be, nem kell újat készíteni. Mindkettő csak a
gépeden tárolódik.

## Mindennapi használat

- **Fiókok:** állapot és tárhely fiókonként, csatolás indítása és
  leállítása, mappa megnyitása, megosztási link, megosztás
  visszavonása, kuka és korábbi verziók, titkosított mappa
  hozzáadása, fiók eltávolítása. A fiók eltávolítása törli a
  bejelentkezési adatot, de a kitűzött másolataidat soha.
- **Fájlok:** a csatolt mappát a fájlkezelőben böngészed a megszokott
  módon, vagy a ZsSync Fájlok nézetében látod a szinkronállapotot,
  méretet és módosítási dátumot.
- **Szinkronmappák:** helyi mappa hozzáadása, az első szinkron
  előnézetének átnézése és jóváhagyása; utána az automatikus
  szinkron magától fut. A biztonsági mentések és ütközések a
  programban kezelhetők.
- **Tevékenység:** közérthető napló arról, mi szinkronizálódott,
  és a döntésedre váró ütközések.
- **Beállítások:** nyelv, téma, betűméret, gyorsítótár-helykorlát,
  automatikus szinkron és újracsatolás, akkumulátor-szünet,
  értesítések, kizárások és frissítéskeresés.
- **Súgó:** kereshető, magyarul és angolul, minden fő funkcióra
  és hibaelhárításra.

**Figyelem a titkosított mappához:** ha elveszíted a titkosítási
jelszót, az adat visszaállíthatatlan — nincs jelszó-visszaállítás,
senki nem tudja visszaállítani helyetted. Őrizd a jelszót
jelszókezelőben, és először eldobható mappával próbáld ki a
funkciót. Új gépen csatlakoztasd ugyanazt az alapfiókot, és add
hozzá újra a titkosított mappát ugyanazzal a felhőmappa-névvel és
jelszóval.

## Biztonság és korlátok

- A bejelentkezési tokenek és jelszavak csak a gépeden
  tárolódnak, csak általad olvasható fájlokban. Aki a
  felhasználói fiókodhoz hozzáfér, a felhőfiókjaidhoz is
  hozzáférhet rajtuk keresztül — a gép zárolása és a
  lemeztitkosítás a te védelmed. Lásd a [SECURITY.md](SECURITY.md)
  és [PRIVACY.md](PRIVACY.md) dokumentumot.
- A megosztási link nyilvános mindenkinek, aki megkapja, amíg
  vissza nem vonod.
- A MEGA és a NAS nem ad előnézeti képet, ott csak a letöltött
  vagy kitűzött fájlok kapnak bélyegképet.
- A Google Docs/Sheets fájlok nem szinkronizálódnak rendes
  fájlként; azokat böngészőben kell megnyitni.
- A felhőbeli változás észlelése perces, nem másodperces. Internet
  nélkül csak a kitűzött és gyorsítótárban lévő fájlok nyílnak
  meg.
- Az állapotjelzések Nemóban és Nautilusban jelennek meg;
  Dolphinban jobb klikk akciók és oldalsáv van, állapotjelzés nincs.
- A ZsSync nem helyettesíti a biztonsági mentést: a törlés és a
  felülírás is szinkronizálódik (visszaállítható mentéssel).
  Fontos fájlokról legyen mentésed, és először tesztmappával
  próbáld ki.

## Eltávolítás

`.deb`-ből telepítve: `sudo apt remove zssync` (előbb lépj ki a
ZsSyncből). `install.sh`-val telepítve: futtasd az
`./uninstall.sh` parancsot. Mindkét esetben a home mappádban lévő
beállítások, bejelentkezési adatok, gyorsítótár és kitűzött
másolatok megmaradnak, hacsak kifejezetten nem törlöd őket
(`./uninstall.sh --purge-data`).

## Fejlesztés

```bash
python3 -m unittest discover -s tests
./packaging/build_deb.sh
```

A kiadás automatikus: egy verziócímke létrehozásakor a .deb a
címkézett forrásból épül, és SHA256 ellenőrzőösszeggel
publikálódik.

## Jogi szöveg

A ZsSync független nyílt forráskódú projekt, nem áll kapcsolatban
a Google, a Microsoft, a MEGA vagy a Box céggel. A terméknevek és
védjegyek a tulajdonosaiké; az egyes szolgáltatók használatára
továbbra is az adott szolgáltató feltételei vonatkoznak.

A ZsSync saját kódja szabad szoftver MIT licenc alatt (lásd
`LICENSE`). A felület PyQt6-ot használ (GPLv3, rendszerfüggőség,
nem része a csomagnak), a becsomagolt rclone MIT licencű,
módosítatlan eredeti (lásd `NOTICE.md`).

**Garancia nélkül:** a szoftver „ahogy van” alapon érhető el,
mindenféle garancia nélkül; a szerzők nem felelnek adatvesztésért
vagy egyéb kárért.
