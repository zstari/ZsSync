# ZsSync

Cloud sync for the major Linux distributions, built to feel like the
official Google Drive /
OneDrive clients: your cloud folders appear in the file manager
sidebar, files download only when you open them, and everything is
available in Hungarian and English.

*Magyarul: [README.hu.md](README.hu.md)*

**Providers:** Google Drive, OneDrive, MEGA, Box, and your own NAS
(WebDAV, SMB or SFTP). Several accounts per provider can be connected
at once, each with its own sidebar entry.

**Documents:** [Security](SECURITY.md) · [Privacy](PRIVACY.md) ·
[Legal](LEGAL.md) · [Third-party notices](NOTICE.md) ·
[Contributing](CONTRIBUTING.md) · [Magyarul](README.hu.md)

![ZsSync accounts view](docs/screenshots/zssync-accounts.png)

*Accounts view (Hungarian interface shown; English is also available).*

<img src="docs/screenshots/zssync-settings.png" alt="ZsSync settings" width="560">

*Settings: language, theme and font size.*

## Features

- **Files on demand.** The cloud folder lists everything, but a file
  is downloaded only when you open it or pin it. Browsing and photo
  previews never download whole files: thumbnails come from the
  provider's small preview image where available.
- **File-manager integration** in Nemo, Nautilus (GNOME) and
  Dolphin (KDE): sidebar entry and right-click actions in all
  three, status emblems in Nemo and Nautilus (green tick = on
  this computer, blue cloud = cloud only, sync arrows,
  error/conflict and shared marks).
- **Files view.** Right-click menu with open, pin, share,
  versions, rename and delete, multi-select, sorting and
  filtering, search across the whole account, preview, clickable
  path and drag-and-drop upload.
- **Pinning.** Right-click a file or folder → *Always keep on this
  device* for an offline copy; *Free up space* removes the local
  copy again. The file stays in the cloud either way.
- **Local sync folders.** Any local folder can sync two ways with a
  cloud folder. The first sync always shows a preview and asks for
  approval; conflicts keep both versions for you to choose between,
  and deletions go to a restorable backup first.
- **Sharing.** Copy a share link from the app or the right-click
  menu, choose public view/edit, restricted access or an e-mail
  invitation where the provider allows it, and revoke sharing from
  the same places.
- **Encrypted folder.** An extra folder on top of an existing
  account where files are encrypted before upload, so the provider
  only ever sees encrypted data.
- **Trash and earlier versions** for Google Drive and OneDrive,
  restorable from the app.
- **Everyday comforts:** tray icon, autostart, automatic remount
  after restart and after waking from sleep, pause on low battery,
  adjustable cache space limit, light/dark theme and font size
  (following the system, or set in Settings), searchable Help, and
  update notification with an install choice — no need to visit
  GitHub to update.
- **No telemetry.** Data goes only to the provider you connected.
  The installer never runs a system update.

## System requirements

ZsSync works on the **major Linux distributions** with a .deb
package: Ubuntu and Ubuntu-based systems (for example Linux Mint
22 or newer, Kubuntu) and Debian-based systems, 64-bit Intel/AMD
(amd64). It needs an Ubuntu 24.04-based or newer system where the
`python3-pyqt6` package is available. Older systems — for example
Linux Mint 21.3 — do not have that package, so ZsSync cannot be
installed there; the .deb install stops with an unmet-dependency
error. Upgrade the system first in that case.

## Install

Download the latest `.deb` from the
[Releases](https://github.com/zstari/ZsSync/releases) page and
double-click it in the file manager, or:

```bash
sudo apt install ./zssync_1.4.0_amd64.deb
```

Dependencies are installed by the package manager; installing never
triggers a system update. Autostart and the file-manager right-click
actions (Nemo, Nautilus, Dolphin) are set up by ZsSync itself on
first start, in your own home folder.

Alternative, without sudo: unpack the source archive and run
`./install.sh`. It checks dependencies first, shows exactly what it
would do, and asks before installing anything. `./install.sh
--dry-run` is a preview that copies nothing. From a git clone the
same script also fetches the bundled sync engine and generates the
icons, with checksum verification.

## First run

On first start a wizard opens: pick a provider, then sign in.

- **Google Drive / OneDrive / Box:** sign-in happens in the browser
  on the provider's own page; ZsSync never sees your password.
- **MEGA:** e-mail, password and 2FA code if you use one.
- **Own NAS:** enter the address, username and password, choose
  WebDAV, SMB or SFTP, and test the connection before saving.
- **Encrypted folder:** created later from the Accounts view, on
  top of an existing account, with its own password.

After connecting, the account's folder appears in the file manager sidebar.
Add more accounts any time from the Accounts view.

### Your own Google OAuth client (recommended)

Google heavily rate-limits the shared sign-in client of ZsSync's
sync engine, so Google sign-in can fail. With your own free client
you use your own account's quota — the reliable path. It takes
about ten minutes, once:

1. Open [Google Cloud Console](https://console.cloud.google.com),
   sign in, and create a new project (for example "ZsSync").
2. APIs & Services → Library → enable the **Google Drive API**.
3. APIs & Services → OAuth consent screen: user type **External**,
   app name **ZsSync**, your own e-mail as support and developer
   contact. Save.
4. Data Access → Add or remove scopes → manually add exactly
   `https://www.googleapis.com/auth/drive`, then Save.
5. Publish the app (OAuth consent screen → Publish app) so the
   sign-in does not expire every seven days.
6. APIs & Services → Credentials → Create credentials → OAuth
   client ID → **Desktop app**, name **ZsSync**.
7. Copy the Client ID and Client secret into the ZsSync wizard,
   then sign in in the browser. If Google warns the app is not
   verified, choose Advanced → Continue → Allow: it is your own
   app, on your own computer, accessing your own Drive.

Keep the Client ID/secret pair (for example in a password manager);
on a new computer you enter the same pair, no need to create a new
one. Both are stored only on your computer.

## Everyday use

- **Accounts:** state and storage per account, mount/unmount, open
  folder, sharing link, revoke sharing, trash and earlier versions,
  add encrypted folder, remove account. Removing an account deletes
  its sign-in data but never your pinned copies.
- **Files:** browse the mounted folder in your file manager as usual, or use the
  Files view in ZsSync to see sync state, size and modified date.
- **Sync folders:** add a local folder, review the first-sync
  preview, approve it; after that, automatic sync runs on its own.
  Backups and conflicts are managed in the app.
- **Activity:** a plain-language log of what synced, and conflicts
  waiting for your decision.
- **Settings:** language, theme, font size, cache space limit,
  automatic sync and remount, battery pause, notifications,
  exclusions, and update checks.
- **Help:** searchable, in Hungarian and English, covering every
  main feature and troubleshooting.

**Encrypted folder warning:** if you lose the encryption password,
the data cannot be recovered — there is no reset, and nobody can
recover it for you. Keep the password in a password manager, and
try the feature with a throwaway folder first. On a new computer,
connect the same base account and add the encrypted folder again
with the same cloud folder name and password.

## Security and limitations

- Sign-in tokens and passwords are stored only on your computer, in
  files readable only by you. Anyone with access to your user
  account could reach your cloud accounts through them — screen
  lock and disk encryption are your protection. See
  [SECURITY.md](SECURITY.md) and [PRIVACY.md](PRIVACY.md).
- A share link is public to anyone who has it until you revoke it.
- MEGA and NAS provide no preview image, so there only downloaded
  or pinned files show a thumbnail.
- Google Docs/Sheets files do not sync as ordinary files; open
  them in the browser.
- Cloud changes are noticed within minutes, not seconds. Offline,
  only pinned and cached files open.
- Status emblems appear in Nemo and Nautilus; Dolphin has
  right-click actions and a sidebar entry, but no emblems.
- ZsSync is not a backup replacement: sync also syncs deletions
  and overwrites (with restorable backups). Keep backups of
  important files, and start with a test folder.

## Uninstall

Installed from `.deb`: `sudo apt remove zssync` (quit ZsSync
first). Installed with `install.sh`: run `./uninstall.sh`. Either
way your settings, sign-in data, cache and pinned copies in your
home folder are kept unless you explicitly delete them
(`./uninstall.sh --purge-data`).

## Development

```bash
python3 -m unittest discover -s tests
./packaging/build_deb.sh
```

Releases are automatic: pushing a version tag builds the .deb from
the tagged source and publishes it with its SHA256 checksum.

## Legal

ZsSync is an independent open-source project, not affiliated with
Google, Microsoft, MEGA or Box. Product names and trademarks belong
to their owners; your use of each provider remains subject to that
provider's terms.

ZsSync's own code is free software under the MIT License (see
`LICENSE`). The interface uses PyQt6 (GPLv3, a system dependency,
not bundled) and the bundled rclone (MIT, unmodified upstream; see
`NOTICE.md`).

**No warranty:** the software is provided "as is", without warranty
of any kind; the authors are not liable for data loss or other
damage.
