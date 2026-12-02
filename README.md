<div align="center">

<img src="assets/bittwin.svg" width="112" alt="BitTwin logo">

# BitTwin

**Verified, bit-for-bit folder synchronization for Linux.**

Sync folders between internal disks, USB drives and SFTP servers, and know that
every byte arrived exactly as it left.

[![CI](https://github.com/narl3yyy-svg/BitTwin/actions/workflows/ci.yml/badge.svg)](https://github.com/narl3yyy-svg/BitTwin/actions/workflows/ci.yml)
[![CodeQL](https://github.com/narl3yyy-svg/BitTwin/actions/workflows/codeql.yml/badge.svg)](https://github.com/narl3yyy-svg/BitTwin/actions/workflows/codeql.yml)
![Platform](https://img.shields.io/badge/platform-Kubuntu%20%7C%20Ubuntu%2024.04%2B-1d99f3)
![Qt](https://img.shields.io/badge/UI-Qt%206%20(PyQt6)-41cd52)
![Verification](https://img.shields.io/badge/verification-SHA--256-3a6df5)
![License](https://img.shields.io/badge/license-GPL--3.0-blue)

<img src="docs/screenshot-dark.png" alt="BitTwin main window (dark theme)" width="900">

</div>

---

## Why BitTwin?

Most sync tools trust that a write succeeded. BitTwin doesn't. Every file it copies is
streamed into a **hidden temp file** while its **SHA-256** is computed, **`fsync`ed**, **read
back from the drive** (bypassing the cache) and hashed again - and, by default, the source is
re-read too, to catch failing drives and flaky cables. Only when the hashes match **bit for
bit** is the temp file **atomically renamed** into place. If the archive is on, the old version
is kept in `.bittwin-archive` first (hard link, or a verified copy), so the path always holds
the old or the new file, even if the power fails at that moment. A failed check leaves the
destination untouched.

**BitTwin is fully manual.** No background service, no scheduler, no accounts, no telemetry.
It only does something when you press a button or run a command.

---

## What it does

| | |
|---|---|
| **Three sync modes** | **Mirror**, **Update** and **Two-way**, between folders, USB drives and **SFTP** servers (key file + passphrase, or password) |
| **Preview first** | **Compare** shows every planned copy, move, removal and conflict; right-click any row to change it. Nothing changes until **Synchronize** |
| **Verify bit for bit** | Hashes both sides and proves they're identical |
| **Scrub** | Finds silent corruption (bit rot) using the hashes BitTwin stored, and repairs it from the good side |
| **Moves and renames** | Renamed folders are renamed on the other side, not copied again |
| **Safety archive** | Replaced and removed files go to `.bittwin-archive/<date>/`; the **Archive** manager restores or prunes them |
| **Guards** | An empty source (unmounted drive) can't wipe the target; big removals need a second confirmation; conflicts wait for you |
| **Awkward drives** | FAT/exFAT/NTFS and other case-insensitive targets: name clashes (`Photo.JPG` / `photo.jpg`) and names they can't store are flagged, never merged |
| **Saved pairs** | Save both sides with their mode, direction, excludes and compare method; load in one click |
| **Command line** | `bittwin compare / sync / verify / scrub / pair`, same engine and checks |
| **Logs** | Every run writes a log with each copied file's verified SHA-256 |
| **Safe by design** | Stays inside the two folders, never follows symlinks, no root, host keys confirmed, secrets only in the system keyring (KDE Wallet or GNOME Keyring), names shown as plain text. Details: [SECURITY.md](SECURITY.md) |

---

## Install

Built for **Kubuntu**, tested on **Ubuntu 24.04 LTS and 26.04 LTS**, works on any Ubuntu with
KDE or GNOME. Only Ubuntu packages are used - no pip, no virtual environment.

```bash
git clone https://github.com/narl3yyy-svg/BitTwin.git
cd BitTwin
./run.sh                 # self-test, then start (nothing is installed)
./run.sh --no-test       # start immediately;  ./run.sh --test  only runs the self-tests
./install.sh             # install for your user: ~/.local/bin/bittwin + menu entry
./install.sh --uninstall # remove (keeps settings);  --purge  also removes settings and history
```

`run.sh` and `install.sh` offer to `apt install` missing packages and run the self-test suite
first (real copies, simulated corruption, a real SFTP server).

**`.deb` package:** each release has a signed `bittwin_<version>_all.deb`, or build one with
`tools/build-deb.sh` (needs only `dpkg-deb`), then `sudo apt install ./dist/bittwin_*_all.deb`.
It installs to `/usr` and pulls in the Ubuntu packages below. (No Flatpak: it would have to
bundle Paramiko and PyQt6 from outside Ubuntu.)

<details>
<summary><b>Dependencies</b></summary>

```bash
# Ubuntu / Kubuntu 25.04 and newer
sudo apt install python3 python3-pyqt6 python3-paramiko python3-keyring qt6-svg-plugins openssh-client
# Ubuntu / Kubuntu 24.04 LTS
sudo apt install python3 python3-pyqt6 python3-paramiko python3-keyring libqt6svg6 openssh-client
```

</details>

---

## How to use

<img src="docs/screenshot-light.png" alt="BitTwin main window (light theme)" width="900">

1. **Choose both sides**: **Folder…**, a drive from **Drives**, **SFTP…**, or drag a folder onto
   a panel. ⇄ swaps them. **Pairs** saves and loads a whole setup.
2. **Pick a mode** (and a direction for Mirror and Update), then press **Compare** (`F5`).
3. **Review** the list (filters: Changes, Needs attention, All, Identical; search box).
   Right-click a row to copy the other way, remove, or skip it.
4. **Synchronize** (`Ctrl+Enter`) and confirm. BitTwin compares again afterwards to prove the
   result. **Cancel** stops safely within the current file; finished files are complete and
   verified.

If the source is **empty** (e.g. a drive that isn't mounted), BitTwin won't remove everything on
the target unless you tick *Yes, really remove everything*. Removing more than 30 % of a side's
files (at least 10) or more than 1,000 files needs a second confirmation. Both apply with the
archive on, too.

| Mode | What it does | Removes files? |
|---|---|---|
| **Mirror** `→` / `←` | Makes the target an **exact copy** of the source | Yes, on the target (archived by default) |
| **Update** `→` / `←` | Copies **new and newer** files; a newer target file is kept and flagged | **Never** |
| **Two-way** `⇄` | Carries edits, new files **and deletions** both ways | Yes, propagated deletions (archived by default) |

**Sync history.** After every sync BitTwin remembers which files are in sync, with their verified
SHA-256 (`~/.local/state/BitTwin/pairs/`). Two-way uses it to tell a deletion from a new file -
on the first two-way sync there is no history, so nothing is deleted. The history belongs to the
**drive**, not its mount path (filesystem UUID + folder), so a stick that comes back as
`/media/you/USB1` keeps it.

**Scrub** re-reads every file whose size and date are exactly as recorded and compares it with the
stored hash. A mismatch means the storage corrupted it. Each file is reported as OK, **corrupted
on the left/right**, or *unknown* (no hash yet), and a corrupted copy can be **repaired** from the
side that still matches (the bad copy is archived). Run it whenever you like, e.g. every few
months for an archive drive.

**Moves.** A file moved or renamed on one side (Mirror, Two-way) is found by size and stored hash
and renamed on the other side. The old copy must still have that hash, otherwise it is copied
normally. Right-click turns a move back into a copy.

**Conflicts** (changed on both sides) are flagged and **skipped until you choose** a side. You can
turn on *newer file wins* in Settings; it only applies while the archive is on, so the other
version is always kept.

**Drives with Windows rules** (FAT, exFAT, NTFS, SMB shares) can't tell `Photo.JPG` from
`photo.jpg` and can't store `: ? " \ * < > |` or a trailing dot or space. Such files show up under
*Needs attention* instead of overwriting each other; a name that differs only in case is the same
file. Device names like `CON` are copied with a warning (Linux can store them, Windows can't open
them). Over SFTP a hidden probe file checks whether the server ignores case.

**Archive** (**☰ → Archive…**) lists the archive runs on each side (date, files, size). **Restore**
puts a file or a whole run back with the verified copy (a file there now is archived first).
**Prune** deletes runs older than N days or all but the newest N, after showing what will be
permanently deleted. Each card shows how much space its archive uses.

Also good to know: symbolic links are listed but never followed or copied; empty folders are
synced, special files ignored; permissions are copied where the drive supports them; folder dates
are set to the source's after a run; a file changing during its copy is detected and retried.

---

## Command line

`bittwin` with a command runs without a window, with the same engine, settings and checks:

```
bittwin compare LEFT RIGHT [--mode mirror|update|two-way] [--direction ltr|rtl] [--content] [--json]
bittwin sync    LEFT RIGHT [same options] [--yes] [--allow-mass-delete]
bittwin verify  LEFT RIGHT [--json]
bittwin scrub   LEFT RIGHT [--repair] [--json]
bittwin pair    list | run NAME [--yes] [--allow-mass-delete]
```

- A side is a folder or `sftp://user@host:port/path`, using the connection saved in the window
  and, if saved, the passphrase from the system keyring (else it asks). **Unknown server keys are
  refused**: confirm a new server once in the window.
- `sync` shows the plan and asks first (`--yes` skips that; required without a terminal). The
  mass-deletion guard needs `--allow-mass-delete`.
- **Exit codes:** `0` in sync / success, `1` differences (`compare`, `verify`), `2` errors, `3`
  corruption found (`scrub`, even if repaired), `130` cancelled. Ctrl+C stops safely within the
  current file; twice aborts.

---

## SFTP

Click **SFTP…** on either side and enter host, port, user, your **private key file** (e.g.
`~/.ssh/id_ed25519`, not the `.pub`) and its passphrase - or a password - and the remote folder
(**Browse…** picks it on the server). **Test connection** checks everything first.

- **Host keys:** the first time, BitTwin shows the server's fingerprint and asks you to confirm it
  (remembered in `~/.config/BitTwin/known_hosts`; `~/.ssh/known_hosts` is honoured too). If the
  key ever **changes**, BitTwin refuses to connect.
- **Passphrases are only saved if you ask:** tick *Save passphrase* to keep it encrypted in the
  **system keyring (KDE Wallet or GNOME Keyring)** - saved only after a successful connection,
  removed when you untick it. BitTwin's own files never hold secrets, and it never falls back to
  plain text.
- **What verification proves:** uploads are read back over the connection after the server is
  asked to `fsync` them. That proves the server received and stored the right bytes, but the
  server usually answers from its memory cache, so it doesn't prove they are on its disk.
- **Hash on the server** (Settings, off by default): with shell access, the server computes each
  hash itself (`sha256sum`, with `dd iflag=direct` to read its disk where possible) instead of a
  read-back. Faster for big files and it checks the disk - but **you trust the server's answer**.
  Without a shell it falls back to reading back.
- **Speed:** small files (under 1 MiB) are copied by six workers, each on its own SFTP channel,
  with about 10 requests per file (BitTwin 1.2 needed 16). Measured on the test server at 10 ms
  round-trip time: 2,000 small files in 41 s instead of 348 s.

---

## Settings

Open them from **☰** at the top right.

| Setting | Default | |
|---|---|---|
| Compare by | Size + date | **Bit for bit** hashes every file during each compare (slow, exact) |
| Time tolerance | 2 s | FAT/exFAT drives and SFTP store coarse timestamps |
| Keep replaced/removed files in `.bittwin-archive` | On | |
| Re-read the source after every copy | On | Catches failing drives and cables |
| SFTP: hash on the server | Off | See SFTP |
| Retries after a failed verification | 2 | |
| Two-way: newer file wins conflicts | Off | Only possible with the archive on |
| Ask twice before removing more than | 30 % / 1,000 files | Mass-deletion guard |
| Exclude patterns | `.Trash-*`, `lost+found`, … | One per line; names or paths (`*.tmp`, `cache/*`) |
| Theme | Follow system | |

| Stored where | |
|---|---|
| Settings, saved connections, saved pairs (`pairs.json`), known hosts | `~/.config/BitTwin/` |
| Run logs, sync history | `~/.local/state/BitTwin/` (**☰ → Open logs folder**) |
| Archived files | `.bittwin-archive/<date_time>/` inside each synced folder |

All private to your account. Nothing is ever sent anywhere except to the SFTP servers you add.

---

## Verifying a download

Each release has a `SHA256SUMS` file and a **signature** of it (`SHA256SUMS.minisig`, made
with [minisign](https://jedisct1.github.io/minisign/), or `SHA256SUMS.asc` with GPG).

**A checksum alone only detects corruption, not tampering:** anyone who could replace the
download could replace `SHA256SUMS` too. The signature is what shows the files come from
the maintainer, so check it first, with the public key from this repository
(`bittwin-release.pub`, also shown below) - not one taken from the same download page.

```bash
sudo apt install minisign
minisign -Vm SHA256SUMS -p bittwin-release.pub   # must say "Signature and comment signature verified"
sha256sum -c SHA256SUMS                          # then each file must say OK
```

Release public key (minisign, key ID `A79FA70E7E8634DB`):

```
RWTbNIZ+Dqefpw9VWJwzhl8wZmxg+eiExTMd8uh+IR0+fOPWepuPcCIR
```

Releases before 1.3.0 were not signed.

Releases are built and signed on the maintainer's machine with `tools/make-release.sh`;
the signing key never goes to CI.

---

## Project layout

```
BitTwin/
├── run.sh                 # portable run (self-test + start)
├── install.sh             # per-user install / uninstall
├── bittwin/
│   ├── core/              # sync engine, no GUI code
│   │   ├── fs_local.py    # local disks & drives
│   │   ├── fs_sftp.py     # SFTP backend (Paramiko), host-key checks
│   │   ├── planner.py     # mirror / update / two-way decisions
│   │   ├── executor.py    # verified copy → fsync → read-back → atomic rename
│   │   ├── baseline.py    # sync history (with verified hashes), keyed by identity.py
│   │   ├── scrub.py, archive.py, guard.py, pairs.py, fscaps.py
│   │   ├── sftp_compat.py # the only user of Paramiko's private API
│   │   └── session.py     # compare(), synchronize(), scrub(), repair()
│   ├── cli.py             # command line
│   └── gui/               # PyQt6 interface
├── assets/                # icon, desktop entry
├── docs/                  # screenshots
├── tools/make-release.sh  # builds the release files + signed SHA256SUMS
├── tools/build-deb.sh     # builds the .deb package with dpkg-deb
├── tests/                 # engine, SFTP, security and GUI tests (built-in test SFTP server)
├── .github/workflows/     # CI (tests on Ubuntu 24.04 + 26.04, Bandit, ShellCheck) and CodeQL
└── SECURITY.md            # security details and how to report a vulnerability
```

Run the tests any time with:

```bash
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -v
```

---

## License

[GNU GPL v3.0](LICENSE) © narl3yyy-svg
