# Contributing / Közreműködés

## English

Thanks for helping. ZsSync is a small project with a few firm
principles; contributions that follow them merge fastest.

### Principles

- **Stability, security, low resource use, user-friendliness** —
  in that spirit, every change. No telemetry, ever. Secrets never
  go to logs, notifications, error messages, or command lines.
- **Bilingual from the start:** every user-visible text exists in
  Hungarian and English. A new string in one language only is not
  done.
- **Honest failure:** if something cannot be done, say so plainly
  with the reason; never report success that did not happen.
- **Installers never run a system update.** Missing dependencies
  are shown, previewed, and asked about first.
- **Test before claiming done**, including unexpected events
  (network loss, battery drain, sleep/wake, kill during sync).
  Bug hunts produce a bug list first; fixes follow a decision.

### Development setup

```bash
git clone <repository-url> zssync && cd zssync
./fetch-rclone.sh            # pinned rclone v1.76.1, checksum-verified
python3 tools/make-icons.py  # PNG icons from the SVG sources
python3 -m unittest discover -s tests -v
```

Core logic is Qt-free and unit-tested with a fake rclone
(`zssync_core.py`, `zssync_accounts.py`, `zssync_sync.py`); the
PyQt6 interface is `zssync_app.py`, entry point `zssync.py`. Use a
test account and test folder for anything live — never test sync,
sharing, or deletion against real data first.

### Pull requests

- One topic per pull request, with regression tests for bug fixes.
- Say what you proved by running it, and what still needs a real
  Mint/Nemo machine to prove.
- Do not commit binaries, tokens, logs, or personal data; the
  `.gitignore` covers the usual cases, but check `git status`.
- Security problems: see `SECURITY.md`, report privately first.

By contributing, you agree that your contribution is licensed
under the MIT License (see `LICENSE`).

---

## Magyar

Köszönjük a segítséget. A ZsSync kis projekt néhány szilárd
alapelvvel; az ezeket követő hozzájárulások kerülnek be a
leggyorsabban.

### Alapelvek

- **Stabil működés, biztonság, alacsony erőforrás-igény,
  felhasználóbarát használat** — minden változtatás ebben a
  szellemben. Telemetria soha. Titok soha nem kerül naplóba,
  értesítésbe, hibaüzenetbe vagy parancssorba.
- **Kétnyelvű alapból:** minden felhasználónak látható szöveg
  magyarul és angolul is megvan. Az egy nyelven elkészült szöveg
  nincs kész.
- **Őszinte hiba:** ha valami nem tehető meg, világosan ki kell
  mondani az okával együtt; meg nem történt sikert soha nem
  jelentünk.
- **A telepítő soha nem futtat rendszerfrissítést.** A hiányzó
  függőséget előbb megmutatja, előnézetet ad, és kérdez.
- **Átadás előtt tesztelni**, váratlan eseményekre is
  (hálózatvesztés, akkumulátor-merülés, alvás/ébredés, szinkron
  közbeni leállítás). Hibavadászatnál előbb hibalista készül, a
  javítás döntés után következik.

### Fejlesztői környezet

```bash
git clone <repository-url> zssync && cd zssync
./fetch-rclone.sh            # rögzített rclone v1.76.1, ellenőrzőösszeggel
python3 tools/make-icons.py  # PNG ikonok az SVG forrásokból
python3 -m unittest discover -s tests -v
```

A maglogika Qt-mentes és hamis rclone-nal egységtesztelt
(`zssync_core.py`, `zssync_accounts.py`, `zssync_sync.py`); a
PyQt6 felület a `zssync_app.py`, belépési pont a `zssync.py`.
Éles próbához tesztfiókot és tesztmappát használj — szinkront,
megosztást vagy törlést soha ne valódi adaton tesztelj először.

### Pull requestek

- Egy téma egy pull requestben, hibajavításhoz regressziós
  tesztekkel.
- Írd le, mit bizonyítottál futtatással, és mihez kell még valódi
  Mint/Nemo gép.
- Binárist, tokent, naplót vagy személyes adatot ne commitolj; a
  `.gitignore` a szokásos eseteket fedi, de nézd meg a
  `git status` kimenetét.
- Biztonsági probléma: lásd `SECURITY.md`, először privátban
  jelentsd.

A közreműködéssel elfogadod, hogy a hozzájárulásod MIT licenc alatt
áll (lásd `LICENSE`).
