# ZsSync

Cloud sync for Linux, built to feel like the official Google Drive /
OneDrive clients: cloud folders in the file manager sidebar, files on
demand, status emblems, pinning, automatic local-folder sync.
Hungarian/English interface from the first version; the language
follows the system and can be switched in Settings.

*Magyarul: [README.hu.md](README.hu.md)*

**Version 1.2.5.** Exit crash fixed (SIGABRT on quit, Qt fatal error in widget destruction, live report 2026-12-25): the tray context menu is now parented to the main window and kept alive (Qt does not take ownership of it, so the old parentless menu was freed and left a dangling pointer), and all widgets are destroyed while the application object still exists. This release also includes the 1.2.4 system-requirements clarification. System requirements clarified after an external report from Linux Mint 21.3: ZsSync needs Linux Mint 22 or newer (Ubuntu 24.04-based or newer), because older Mint releases have no `python3-pyqt6` package, so the .deb cannot install there. The README, Help and installer now say this plainly in Hungarian and English, and `install.sh` explains an unavailable dependency instead of showing a raw apt error. Version 1.2.3 fixed the font size: ZsSync now follows the system font family, font size and text scale (both the Cinnamon and GNOME settings are read, so a default left in one can no longer mask the scale you set), and Settings has a font-size slider (80-150% of the system size, with a live preview) that applies immediately on save in every view and dialog. Title and card sizes scale with the chosen size too. Version 1.2.2 fixed OneDrive thumbnails for real: Microsoft serves Graph preview images from its regional `*-mediap.svc.ms` media hosts, which the thumbnail host allowlist refused, so no OneDrive preview arrived (live log, 2026-12-25). Only that narrow suffix is now allowed, https-only, size- and format-capped, with no token header sent. The same release fixes Drive previews in deep photo folders: the thumbnail/emblem scan limits no longer starve folders on big drives, Drive preview download retries without the Authorization header, with the original link, and via Drive's own thumbnail endpoint, and failed-preview backoff no longer blocks retries after an update. Version 1.2.1 brought the thumbnail fix for every provider: Google Drive, OneDrive and Box previews fetch reliably in Nemo (token refresh before lookup, authenticated Drive preview, OneDrive thumbnail hosts), failed files no longer block the preview queue, and photo folders fill up in bounded background rounds without downloading whole files. MEGA and NAS offer no provider preview, so there only already downloaded or pinned files get a thumbnail. Version 1.2.0 added own NAS support (WebDAV, SMB, SFTP) with a wizard and a connection test before saving, plus a premium, searchable, sectioned Help in Hungarian and English covering every main feature.
icons, account cards with provider icon, mounted state, storage
bar and last sync, an "add a new service" card, a tidier Files
view (name, sync state, size, modified date, search), and a
light/dark theme that follows the system. Every existing feature
stays: mounting, sync, sleep handling, update install choice,
sharing and pinning. Only real data is shown — no invented
providers or buttons. Version 1.1.2 fixes card label overlap and
clipping at larger font scales, separates cards and Settings
groups with clearer borders, and adds automatic GitHub releases:
pushing a `vX.Y.Z` tag builds the .deb from the tagged source
(tests first) and publishes it with its SHA256 checksum. Settings also has a System/Light/Dark theme switch,
and thumbnails come only from the provider's small preview
(custom-icon in the mount, Files view) — browsing never
downloads a whole file for a preview.

**Documents:** [Security](SECURITY.md) · [Privacy](PRIVACY.md) · [Legal](LEGAL.md) · [Third-party notices](NOTICE.md) · [Contributing](CONTRIBUTING.md) · [Magyarul](README.hu.md)

## Principles

Stability, security, minimal resource use, user-friendly behaviour,
Hungarian/English everywhere. Nothing downloads on its own — a file is
fetched only when you open it or explicitly pin it. (Automatic sync
of a sync folder is your explicit setting: it runs only for folders
that already synced cleanly, see below.) The installer never runs a
system update and never upgrades installed packages. No telemetry;
data goes only to the provider you connected.

## Features

### Files on demand (Google Drive core)

- Cloud folder in the Nemo sidebar with its own icon; the folder lists
  everything in the cloud, but a file downloads only when opened
  (rclone `mount`, `--vfs-cache-mode full`).
- Size-limited cache (default 20 GB, adjustable; the limit covers all
  accounts' caches together, pinned copies count separately), cache
  lifetime, cloud check interval (default 5 minutes) and optional
  bandwidth limit, all in Settings.
- Tray icon + window, single instance (a second launch brings the
  window forward), autostart at login (switchable; if you disabled it
  in the system, ZsSync respects that and never re-enables it).
- **Automatic remount:** accounts mounted before are remounted at
  start (switchable), also after a crash or reboot. An already-mounted
  folder is recognised and never mounted twice; a stuck mount is
  reported and no orphan rclone process is left behind.
- **Battery, network and sleep awareness:** on low battery (default
  threshold 20%, adjustable, via UPower) automatic work pauses — a
  manual action is never blocked. On network loss it does not retry
  endlessly; when the network returns and after waking from sleep,
  automatic sync and remounting resume on their own.

### Status emblems and pinning

- Emblems in Nemo: green tick (on this machine / pinned), blue cloud
  (cloud only), sync arrows, red mark (error/conflict), shared mark.
  Emblem state is derived from metadata only — reading it never
  downloads file contents. Emblems refresh after mount, sync, pin and
  share actions.
- Right-click in Nemo: **Always keep on this device** (pin),
  **Free up space**, **Sync now**, **Copy share link**,
  **Revoke sharing**.
- Pinning downloads an explicit offline copy; freeing space removes
  the local copy again. The cache space limit does not count pinned
  copies.

### Local sync folders

- Add any local folder for two-way sync with a cloud folder
  (rclone `bisync`): local changes upload, cloud changes download.
  ZsSync's own config folder (tokens!), a mounted cloud folder and
  nested folders are refused as sync folders.
- First sync always starts with a preview and needs your approval —
  nothing is changed before you say yes. After an interrupted or
  failed sync the next run also asks with a preview. Mass deletion
  (default: more than half the files) needs preview + approval too.
- **Automatic sync** (on by default, every 15 minutes, adjustable):
  runs only for folders that already synced cleanly at least once.
  First and recovery syncs never run on their own.
- Conflicts never overwrite silently: both versions are kept
  (`<name>.conflict1` / `.conflict2`) and listed in the Conflicts tab,
  where you choose which one stays; the loser is moved to a backup,
  never deleted outright.
- Deletions move the file into a backup folder first; backups can be
  listed and restored from the app (kept versions and age are
  adjustable).
- Exclusion rules with an editable default list (`node_modules`,
  caches, temp files, `.git`, …).
- Activity log: what synced, when, and whether there was a conflict
  or an error.
- Sharing link from the right-click menu or the Accounts tab; shared
  items get a mark, and sharing can be revoked from the same places.

### Providers, own NAS, accounts, wizard

- Google Drive, OneDrive, MEGA, Box and your own NAS (WebDAV, SMB
  or SFTP, optionally rooted in one folder on the NAS); multiple
  accounts per provider, each with its own sidebar entry and mount
  folder. The NAS wizard tests the connection before saving; SFTP
  pins the server key on first connection (or uses your
  `~/.ssh/known_hosts`) and refuses later key changes.
- First-run wizard: choose provider → sign in → done. OAuth providers
  sign in in the browser on the provider's own page; ZsSync never
  sees your password. MEGA uses e-mail + password (+ 2FA if enabled);
  the password is handed to rclone on stdin only and stored obscured
  in ZsSync's own config (`~/.config/zssync/`, owner-only
  permissions), never in a log. A failed connect never deletes an
  existing account and leaves no half-created remote behind.
- Storage indicator per account (used / total / free) where the
  provider supports it.
- Notifications on error/conflict only, switchable. Secrets (tokens,
  passwords) are redacted from error messages and notifications.
- **Encrypted folder** (rclone `crypt`) on top of an existing account:
  the provider only ever sees encrypted files. Read the warning in
  the wizard and below before using it.
- Trash listing for Google Drive; version history and trash restore
  otherwise live on the provider's web interface (see limitations).

### Packaging

- `.deb` package for double-click install; dependencies come with it,
  and installing never triggers a system update. On removal the
  package refuses while ZsSync is running or a mount is live — quit
  ZsSync first.
- User-level `install.sh` alternative (no sudo for ZsSync itself),
  with honest error reporting and backups before overwriting.
- Hungarian/English README, screenshots, legal notes (below).

## Install

### System requirements

ZsSync needs **Linux Mint 22 or newer** (or another Ubuntu
24.04-based or newer system), 64-bit Intel/AMD (amd64). Older Mint
releases — for example Linux Mint 21.3 — do not have the
`python3-pyqt6` package in their repositories, so ZsSync cannot be
installed there; the .deb install stops with an unmet-dependency
error. Upgrade to Mint 22 or newer first. `install.sh` checks this
before copying anything and explains it in plain language instead
of showing a raw apt error.

### Option A: .deb (recommended)

Double-click `zssync_1.2.5_amd64.deb` in the file manager, or:

```bash
sudo apt install ./zssync_1.2.5_amd64.deb
```

Dependencies (python3 ≥ 3.10, PyQt6, fuse3, libglib2.0-bin; Nemo,
libnotify, zenity and xclip recommended) are installed by the
package manager. rclone is **not** a dependency: ZsSync bundles its
own pinned v1.76.1 (amd64) and verifies its checksum at install
time, because distribution rclone packages can be years too old. This does not run a system update. Autostart and the
Nemo right-click actions are set up by ZsSync itself on first start,
in your own home folder.

### Option B: install.sh (user-level, no sudo)

```bash
tar -xzf zssync-1.2.5.tar.gz && cd zssync-1.2.5 && ./install.sh
```

Installs under `~/.local/lib/zssync` with a launcher at
`~/.local/bin/zssync`, a menu entry, icons, emblem icons and the five
Nemo right-click actions. With a custom `XDG_DATA_HOME` the menu
entry, icons and actions go there (a relative XDG path is ignored,
per the XDG specification).

The installer checks dependencies first (python3 3.10+, PyQt6,
fusermount, gio; rclone is bundled and checksum-verified, amd64
only — on other architectures it says so honestly and installs
nothing). If something is missing it shows exactly
what it would install, shows an apt dry-run preview and asks before
doing anything; it never runs `apt update` / `apt upgrade` and does
not upgrade already-installed packages (`--no-upgrade`).
`./install.sh --dry-run` is an exact preview (what would be created,
backed up and overwritten, and where it would conflict); `--yes`
answers yes to the dependency question.

Honesty rules: a failed copy is reported as an error with a non-zero
exit code, never as "Done". A symlink at any destination aborts the
install before anything is copied — the installer never writes
through a symlink. Before overwriting an existing different file it
backs it up to `~/.local/lib/zssync/.backup-<timestamp>` and prints
the path. Re-running is safe (idempotent), also after an interrupted
install.

Start ZsSync from the menu or with `zssync` / `~/.local/bin/zssync`.

### Option C: from a git clone (no binaries in the repository)

```bash
git clone <repository-url> zssync && cd zssync && ./install.sh
```

The repository contains no binary files. On install, `install.sh`
notices what is missing and prepares it first, honestly stopping if
that fails: `fetch-rclone.sh` downloads the pinned rclone v1.76.1
(linux/amd64) from the official `downloads.rclone.org` site and
verifies both the zip and the binary against recorded SHA256
checksums, and `tools/make-icons.py` generates the PNG icons from
the SVG sources in `assets/` (using rsvg-convert, inkscape, resvg,
cairosvg, or PyQt6's QtSvg — whichever is available). You can also
run both scripts by hand before installing. Neither script runs a
system update or needs sudo. Everything after that is the same as
Option B.

## First run: the wizard

On first start (no accounts yet) the wizard opens: pick a provider,
then sign in.

- **Google Drive / OneDrive / Box:** sign-in happens in the browser on
  the provider's own page. Optional but recommended for Google: your
  own OAuth `client_id` / `client_secret` (see limitations). Leave
  both empty to try rclone's shared client_id.
- **MEGA:** e-mail, password and 2FA code if you use one.
- **Encrypted folder:** created later from the Accounts tab, on top of
  an existing account, with its own password.

After connecting, the account's folder appears in the Nemo sidebar
under the name you gave it. Add more accounts any time from the
Accounts tab; the wizard can also be reopened there (`--wizard` on
the command line forces it).

## Everyday use

- **Accounts tab:** account list with state and storage, connect /
  disconnect, mount / unmount, open folder, sharing link, revoke
  sharing, trash (Drive) or open the provider's web interface, add
  encrypted folder, remove account (with confirmation). Removing an
  account unmounts it and deletes its sign-in data, but never deletes
  pinned copies.
- **Pinning:** right-click a file or folder in the cloud folder →
  *Always keep on this device (ZsSync)*. The copy is downloaded now
  and stays available offline. *Free up space* removes the local
  copy; the file stays in the cloud.
- **Sync folders tab:** add a local folder, choose account and cloud
  path, review exclusions, look at the first-sync preview and approve
  it. Later, automatic sync runs on its own; *Sync now* runs it
  manually; backups can be restored here.
- **Activity / Conflicts tab:** the activity log, and conflict copies
  waiting for your decision (keep original / keep conflict copy; the
  other version goes to a backup, it is not deleted).
- **Sharing:** Accounts tab → *Copy share link*, or right-click →
  *Copy share link (ZsSync)* for a quick public view link. In the
  dialog you pick the file/folder, then the permission: public view,
  public edit, restricted (invited people only), or invite by
  e-mail address to view/edit. What each provider allows differs
  (Drive: all; OneDrive: public view/edit + invite, restricted may
  need a work/school account; Box: public view + invite, no public
  edit link; MEGA/encrypted folder: provider website) and the dialog
  says so honestly. Sending always needs your confirmation with the
  recipient and permission shown. Links are cached, so asking again
  is instant. Revoke via right-click → *Revoke sharing (ZsSync)* or
  the Accounts tab button; invited people keep access until removed
  on the provider's website.
- **Encrypted folder:** files in it are encrypted before upload
  (rclone `crypt`, standard filename encryption); the provider sees
  only ciphertext and encrypted names. **Warning: if you lose the
  crypt password, the data is unrecoverable — there is no reset, and
  nobody can recover it for you.** Keep the password (and the second
  password, if you set one) in a password manager or written down
  somewhere safe — not only in the cloud it protects. Test with a
  throwaway folder first.
- **Recovering the encrypted folder on a new computer:** install
  ZsSync, connect the same base account (e.g. Google Drive) with the
  wizard, then Accounts tab → *Add encrypted folder* with the same
  cloud folder name (default `ZsSyncVault`) and the same password.
  The program notes the folder is not empty — for recovery, continue.
  A wrong password is refused with a clear error and creates no
  account. Your old settings/tokens are not needed: only the base
  account sign-in and the encryption password. This recovery path is
  proven by a real-rclone test (create vault, reconnect from empty
  config, read the file back; wrong password refused).
- **Mount vs bookmark:** the mounted folder appears once in the
  sidebar, under Devices with an eject button. It is not a bookmark:
  mounting is a live connection to the cloud, unmounting ends it, and
  the files stay in the cloud. ZsSync does not add a duplicate
  bookmark entry.
- **Help / About:** the *Help* button explains the main features and
  recovery in plain language; *About* shows the version, licence and
  the bundled rclone version. Both in Hungarian and English.

## Your own Google OAuth client (step by step)

Why? Google is retiring and heavily rate-limiting the shared Google client of ZsSync's engine, rclone: sign-in can fail with “403 rate_limit_exceeded”. With your own client you use your own Google account's quota — the reliable path. One-time setup, about 10 minutes, free. The Client ID and Client secret are stored only on your computer, in ZsSync's own owner-only config file.

1. Open Google Cloud Console: console.cloud.google.com — sign in with the Google account whose Drive you want to use.
2. At the top, in the project picker, create a new project (New Project), name it (e.g. ZsSync), and select it.
3. Enable the Drive API: APIs & Services → Library → search: Google Drive API → Enable.
4. OAuth consent screen: APIs & Services → OAuth consent screen. User type: External. App name: ZsSync. User support email: your own e-mail. Developer contact email: your own e-mail too. Save.
5. Data Access page: Add or remove scopes → at the bottom: Manually add scopes → enter exactly: https://www.googleapis.com/auth/drive → Add to table → Update → Save. (This grants full Drive access, which sync needs; the own-files-only drive.file scope is not enough.)
6. If Google asks for a justification, enter: “Drive sync client for my own Google Drive files on my Linux computer.”
7. Publish the app: OAuth consent screen → Publish app → confirm. This stops the sign-in expiring every 7 days. Google verification is not required for your own use; without it a warning appears at sign-in, see step 10.
8. Create the client: APIs & Services → Credentials → Create credentials → OAuth client ID → Application type: Desktop app → name: ZsSync → Create.
9. Copy the Client ID and Client secret shown into the ZsSync wizard (Google Drive page, Your own OAuth client_id / client_secret fields), then continue to sign-in.
10. Sign in in the browser and allow access. If “Google hasn't verified this app” appears: Advanced → Continue / Go to ZsSync (unsafe) → Allow. This is because it is your own unverified app — ZsSync on your own computer gets access to your own Drive.
Tip: keep the Client ID/secret pair (e.g. in a password manager); on a new computer you enter the same pair in the wizard, no need to create a new one.

## Settings

Language (HU/EN), cache space limit (all accounts together), cache
lifetime, cloud check interval, bandwidth limit, automatic sync and
its interval, automatic remount at start, pausing automatic work on
low battery and its threshold, mass-deletion approval threshold, kept
backups, autostart, notifications, and the exclusion list for sync
folders.

## Uninstall

- Installed from `.deb`: remove it with the package manager
  (`sudo apt remove zssync`). While ZsSync is running or a mount is
  live, the package refuses removal and tells you what to do (quit
  ZsSync, unmount its folders, retry). Package removal — even purge —
  never touches your settings, tokens, cache or pinned copies in your
  home folder.
- Installed with `install.sh`: run `./uninstall.sh`. It unmounts every
  account, removes ZsSync's own files, Nemo actions, emblem icons and
  sidebar bookmarks (other bookmarks are kept; unknown files in the
  program folder are not deleted). If ZsSync is running or an unmount
  fails, the uninstaller stops and deletes nothing — we never delete
  under a live mount.

  Settings, sign-in tokens, cache, logs and pinned copies are your
  data: **`--yes` alone never deletes them.** Deleting them needs the
  separate switch:

  ```bash
  ./uninstall.sh --yes              # program files only, data kept
  ./uninstall.sh --purge-data       # settings/token/cache deleted too,
                                    # pinned copies only on their own yes
  ./uninstall.sh --purge-data --yes # everything deleted, pinned included
  ./uninstall.sh --dry-run          # preview only, deletes nothing
  ```

  With no switches the uninstaller asks about the data (default no),
  with a separate warning for pinned copies. `--purge` is the old
  name of `--purge-data` and means the same.

## Security limitations (honest list)

- **Not yet tested on the target Mint machine.** FUSE mounting, the
  Nemo sidebar entries, emblem display/refresh, thumbnail behaviour,
  UPower battery reporting, sleep/wake and real OAuth sign-in for all
  four providers are proven only by unit tests on the build VM, which
  has no FUSE. The test list below is the proof still owed.
- **Tokens live on your machine**, in `~/.config/zssync/`, readable
  only by the owner (0600/0700). Anyone with access to your user
  account could reach your cloud accounts through them — screen lock
  and disk encryption are your protection. ZsSync redacts secrets
  from logs and error messages, but the token file itself is
  sensitive.
- **A sharing link is public.** The confirmation dialog appears only
  when zenity or kdialog is present; without them the link is created
  without confirmation, but the notification and revoke path still
  appear (notifications need libnotify and notifications enabled).
  Clipboard copy needs xclip or wl-copy; if missing, ZsSync says so
  honestly.
- **Thumbnails in Nemo.** ZsSync writes a per-folder thumbnail
  opt-out (`metadata::show-thumbnails=false`) on every cloud folder
  and defaults them to list view. Current Nemo removed the global
  `per-folder` value, so the one-click switch in ZsSync probes the
  allowed values (`gsettings range`) and, where `per-folder` is
  gone, enables `inherit-show-thumbnails` so subfolders follow the
  cloud root opt-out while your own folders keep thumbnails. It
  only changes that setting when you click the button. Provider
  thumbnails (Drive/OneDrive) appear in the ZsSync Files tab and,
  inside mounts, as custom-icon metadata in Nemo (on by default,
  switchable in Settings; local files are never touched). An
  experimental own `.thumbnailer` can be enabled in Settings; it
  is off by default because thumbnailer registration is per MIME
  type for every folder on the system, and Nemo may not call it
  while cloud folders opt out of thumbnails. Whether Nemo shows
  the custom icon in icon view needs live confirmation.
- **Automatic sync runs only for cleanly synced folders**, but by
  the nature of sync, deletions and overwrites sync too (with
  backups). If a local folder is emptied by accident, the
  mass-deletion guard asks with a preview; deleted files can be
  restored from backups, but ZsSync is not a backup replacement.
- **The battery pause relies on UPower.** Without UPower, or if it
  reports no charge level, the pause never engages and automatic work
  runs on battery too.
- **OneDrive drive selection is fragile.** After browser sign-in,
  rclone asks interactively which drive to use; ZsSync answers with
  the first/default choice and verifies the result, cleaning up a
  partial remote on failure. Business/SharePoint setups with several
  drives may need manual rclone configuration.
- **Version history and trash restore are web-only** for most
  providers: rclone cannot do them. Google Drive trash can be listed
  in ZsSync; restoring and old versions happen on the provider's web
  interface. ZsSync's own sync backups (deleted/conflict losers) are
  local and restorable in the app.
- **Pinned copies live in a separate store**
  (`~/.local/share/zssync/pinned/`), not inside the mounted folder.
  They are offline copies: editing a pinned copy does not upload it;
  edit the file in the mounted folder for that. Uninstall keeps them
  unless you explicitly delete them.
- **Freeing space while mounted** removes the pin and the pinned
  copy, but the VFS cache entry of a mounted account is left alone
  (the cache limit evicts it over time). Unmount first for an
  immediate cache cleanup.
- **Google's shared client_id is being retired / heavily
  rate-limited** (rclone's docs say it stops working during 2026;
  newer reports say heavy rate-limiting from 1 April 2027). Your own
  client_id is the safe route: <https://rclone.org/drive/> ("Making
  your own client_id").
- **Google Docs/Sheets files** do not sync as ordinary files; open
  them in the browser. This is true of every Linux solution.
- Cloud changes are noticed in minutes, not seconds. Offline, only
  pinned and cached files open.
- Emblems are a Nemo/GVFS feature; other file managers (Nautilus,
  Dolphin) are not guaranteed in this version.
- The rclone interactive sign-in sequences were verified against
  the bundled rclone v1.76.1 up to the browser step. Created
  remotes are verified afterwards and cleaned up on failure.
  ZsSync always runs its bundled rclone, never the system one; if
  the bundled copy is missing and only an ancient system rclone is
  found, it refuses with an understandable message instead of
  failing mid-sign-in. The package is amd64-only for this reason.

## Manual test checklist

Use a test account / test folder first, not real data. Work through
the stages in order; note the cache size where asked:

```bash
du -sh ~/.cache/zssync
```

### mount and files on demand

1. Install (`.deb` double-click, and separately `install.sh`); confirm
   no system update ran and missing dependencies were shown and asked
   about first. `install.sh --dry-run` gives an exact preview and
   copies nothing.
2. Wizard: connect Google Drive in the browser; the sidebar entry
   appears, other bookmarks untouched.
3. **Listing downloads nothing:** note cache size, open the cloud
   folder in list view, scroll around, check again — no growth by
   file contents.
4. **Thumbnail check:** photo folder, note cache size, open in icon
   view, wait, check again. If it grew, thumbnails downloaded; report
   `gsettings get org.nemo.preferences show-image-thumbnails`.
5. **Opening downloads:** open one file; cache grows, file opens.
6. **Local change uploads / cloud change downloads:** edit a small
   text file on each side, wait up to the check interval, verify.
7. **Space limit:** small cache limit, remount, open several large
   files, cache stays around the limit (also across accounts
   together).
8. **Clean unmount** from the window; folder empty, Nemo does not hang.
9. **Restart and automatic remount:** quit ZsSync while mounted and
   start it again — the account remounts on its own. Reboot:
   autostart matches the setting, the mount recovers. Second launch
   brings the window forward. Language switch HU/EN changes
   everything.
10. **Network and sleep:** while mounted, turn Wi-Fi off, wait, turn
    it back on — mount and automatic sync recover on their own,
    without an error flood. Suspend while mounted, wake — same.
11. **Battery:** unplug above the threshold, then set the threshold
    above the current charge: automatic sync pauses, manual
    *Sync now* still works.

### emblems and pinning

12. Emblems visible in Nemo: cloud-only file shows cloud, opened file
    shows tick; emblem refresh after opening/pinning/sharing.
13. Right-click **Always keep on this device** on a folder; go offline
    (or unmount) and open the pinned copy from
    `~/.local/share/zssync/pinned/`.
14. **Free up space** removes the pinned copy; file remains in cloud.
15. Cache limit still respected with pinned copies present (pinned
    does not count into the limit).

### sync folders

16. Add a local test folder; first-sync preview shows the expected
    changes and nothing happens before approval; approve and verify
    both sides. Try adding `~/.config/zssync` and the mounted cloud
    folder as sync folders — both must be refused.
17. **Automatic sync:** edit a file in the sync folder and wait for
    the automatic interval (or set it to 1 minute): it syncs on its
    own, with an activity-log entry.
18. Edit on both sides before syncing → conflict copies appear, listed
    in the Conflicts tab; resolve both ways once; loser ends up in
    backup, not deleted.
19. Delete a file locally, sync, restore it from the backup list.
    Delete many files at once → preview and approval required.
20. Excluded file (`*.tmp`, `node_modules/…`) does not sync.
21. Activity log shows the syncs, conflicts and any error.
22. Right-click sharing: confirmation dialog appears (zenity); "No"
    creates no link; "Yes" puts the link on the clipboard, a
    notification warns it is public, the shared mark appears.
    **Revoke sharing** by right-click: the link no longer opens in
    the browser.

### providers and wizard

23. Connect OneDrive (watch the drive-selection step), MEGA (with and
    without 2FA if possible) and Box; each gets its own sidebar entry;
    listing downloads nothing (cache check per account). A connect
    attempt with a deliberately wrong password must not delete an
    existing account or leave a half-created remote.
24. Second account of the same provider coexists; storage indicator
    plausible per account.
25. Encrypted folder on a test account: upload a file, check on the
    provider's web interface that only ciphertext is visible; wrong
    password behaviour understood; password stored safely.
26. Notification appears on a forced error/conflict; switch works.
27. Drive trash listing shows a deleted test file; restore via web.

### packaging and removal

28. `.deb` installs by double-click on a clean-ish Mint; menu entry,
    icon, five Nemo actions present; no system update. While ZsSync
    runs, `sudo apt remove zssync` refuses removal and says what to
    do; after quitting, removal succeeds and settings/token/pinned
    copies are kept.
29. `install.sh` twice in a row (idempotent, second run copies 0
    files); with a symlinked launcher the installer stops and
    overwrites nothing. After `uninstall.sh --yes` no program files,
    actions, emblems or bookmarks remain, and settings/token/pinned
    are kept; `--purge-data` deletes settings/token, pinned only on
    its own yes; `--purge-data --yes` deletes everything.
30. Idle resource use: tray app near 0% CPU when nothing happens.
31. Offline start / no network: understandable error, no hang, no
    data loss; reconnect recovers.
32. **0.5.2 checks:** letters are comfortably readable at the desktop
    text scale (also at 1.2); no button or text is clipped in the main
    window or the wizard, in Hungarian or English; the displayed name
    is ZsSync everywhere; language switching is the first row in
    Settings; Google connect opens the browser sign-in (the bundled
    rclone runs, not the system one), and on failure **Details** shows
    the exact, secret-redacted reason.

33. **0.5.3 checks:** Google/OneDrive/Box connect really opens the
    browser sign-in (shared and own client_id alike); MEGA connects
    with password/2FA; cancelling or failing a connect, then pressing
    **Try again**, works immediately (no "already running"); launching
    ZsSync a second time brings the existing window to the front
    without an error notification.

34. **0.5.4 checks:** with your own client_id/client_secret filled
    in, the wizard says sign-in uses your own OAuth client and the
    browser sign-in really uses it (no shared-client rate-limit
    error); with empty fields it says the shared client will be used.
35. **0.5.5 checks:** no clipped text at 1.2 text scale (main
    window, wizard, settings); cloud/tick emblems visible in Nemo
    (restart Nemo once with `nemo --quit` if not); right-click menu
    items appear once; Google Drive once in the sidebar; Files tab
    lists the mount with last/next sync and Sync now works; folder
    navigation feels fast and Date Modified updates after
    edit+upload; cache stays small after listing a photo folder
    (thumbnails); tray/notification show the ZsSync icon; Trash
    returns the window to normal; OneDrive connect either works or
    shows an understandable error with Details (and the attempt is
    in the log); share picker + permission choice works, a second
    link request is instant, e-mail invitation arrives and grants
    view/edit as chosen (test with a second account/address first).
36. **0.5.6 checks:** OneDrive connect completes after the browser
    "Success!" page (personal account included); tray shows the
    ZsSync cloud icon, not a gear (quit the old instance first when
    upgrading); the thumbnail warning at the window bottom is fully
    readable/scrollable; emblems appear on all root files and
    folders in Nemo, not just a few. If emblems still do not show:
    quit ZsSync, install, start it, wait a minute with the folder
    mounted, then restart Nemo once (`nemo --quit`) and reopen the
    cloud folder (icon view shows emblems largest). If still none,
    the main window now shows an emblem warning and the log
    (`grep -i emblem ~/.local/share/zssync/logs/zssync.log`) says
    why — send that line.
37. **0.5.6 lock/cache checks:** opening a LibreOffice file in the
    cloud folder no longer uploads a `.~lock.*#` file (Activity
    shows no such upload); Activity → Clean up lock files finds and,
    after confirmation, deletes lock files already in the cloud;
    Activity entries read in your language, not raw codes; Cache
    details lists the largest cached files, Clear cache frees space
    for unmounted accounts and never touches pinned copies.

38. **0.5.9 checks:** the one-click thumbnail switch succeeds
    (no manual setting); entering a photo/video cloud folder does
    not grow the cache; the Files tab shows small provider
    thumbnails on Drive/OneDrive without downloading whole files;
    only files really on this computer show a green tick, cloud-only
    files show a cloud; memory use in `ps` is lower than 0.5.7
    (Python + rclone mounts).

40. **0.5.10 checks:** suspend while mounted: the machine sleeps, mounts restore themselves after wake and files are reachable; repeated suspend/wake also works. If not, the last `grep -i sleep ~/.local/share/zssync/logs/zssync.log` lines show the reason.
39. **0.5.9 checks:** quit ZsSync before upgrading (the installer
    refuses while it runs); a restricted share link really stops
    opening for anyone; entering a photo folder shows small
    provider previews in Nemo without cache growth; deleting many
    files asks with the real deletion count; no duplicate mounts
    after upgrade (`ps` shows one rclone per account).

41. **1.0.0 checks:** About → Check for updates answers honestly (up to date / new release / check failed); turning the update notification off in Settings stops the automatic check; the wizard's Google page buttons open the right Console pages and Copy scope/justification fill the clipboard; a malformed Client ID gives an understandable error; Accounts → Trash and earlier versions lists the trash and a file's versions on Drive/OneDrive and restores after confirmation without overwriting a same-named live file; a pinned file changed in the cloud refreshes by itself, a locally edited pinned copy is reported as a conflict and kept, and a cloud-deleted pinned copy stays.
42. **Box live check (proven 2026-12-25):** Box sign-in and mount work; all four providers plus the encrypted folder mounted at once, each once in the sidebar. Still open: status emblems (cloud/tick) were not visible on folders in the screenshot, and the sidebar icon stayed the generic drive icon instead of ZsSync's own cloud icon — not yet proven live.

## Development

Core logic is Qt-free and unit-tested with a fake rclone
(`zssync_core.py`, `zssync_accounts.py`, `zssync_sync.py`, `zssync_update.py`, `zssync_trash.py`, `zssync_pinned_refresh.py`); the PyQt6
interface is `zssync_app.py`, entry point `zssync.py`. Installer and
uninstaller behaviour is proven by test-HOME trials
(`tests/test_packaging.py`):

```bash
python3 -m unittest discover -s tests -v
./packaging/build_deb.sh   # builds packaging/zssync_1.2.5_amd64.deb
SOURCE_DATE_EPOCH=1767225600 ./packaging/build_deb.sh  # reproducible
```

Releases are automatic: pushing a `vX.Y.Z` tag (matching the
program version) runs `.github/workflows/release.yml`, which runs
the tests, fetches the pinned rclone with SHA256 verification,
generates the icons, builds the .deb and publishes a GitHub
release with the package and its checksum. The workflow can also
be started by hand for an existing tag.

## Legal

ZsSync is an independent open-source project. It is not affiliated
with, endorsed by or connected to Google, Microsoft, MEGA or Box.
Google Drive, OneDrive, MEGA, Box and all other product names and
trademarks belong to their respective owners. ZsSync uses the
providers' public interfaces via rclone; your use of each provider
remains subject to that provider's terms.

ZsSync's own code is free software under the MIT License (see
`LICENSE`). The interface uses PyQt6, which is GPLv3-licensed;
PyQt6 is a system dependency and is not bundled in the package,
but distributing ZsSync together with PyQt6 must follow the GPLv3
terms (see `LICENSE`; this is not legal advice).
The bundled rclone v1.76.1 is unmodified upstream software under
the MIT License too (see `vendor/rclone/LICENSE`, source and
checksums in `vendor/rclone/VERSION.txt` / `SHA256SUMS`); rclone is
a project of Nick Craig-Wood and contributors
(<https://rclone.org/>).
**No warranty:** the software is provided "as is", without warranty of
any kind; the authors are not liable for data loss or other damage.
Sync software can destroy data if it misbehaves — keep backups, and
start with a test account / test folder before trusting it with real
files. If you lose an encrypted folder's password, that data cannot
be recovered by anyone.

More documents: [`SECURITY.md`](SECURITY.md) (reporting a security
problem, how secrets are handled), [`PRIVACY.md`](PRIVACY.md)
(what is stored locally, where network traffic goes — no telemetry,
no own server), [`NOTICE.md`](NOTICE.md) (third-party components:
rclone MIT, PyQt6 GPLv3), [`LEGAL.md`](LEGAL.md) (disclaimer,
provider terms), [`CONTRIBUTING.md`](CONTRIBUTING.md).
