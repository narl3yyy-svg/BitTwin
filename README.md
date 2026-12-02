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

Most sync tools trust that a write succeeded. BitTwin doesn't. **Every file it copies goes
through the same checks before it's allowed to replace anything:**

1. The source is streamed into a **hidden temporary file** next to the destination,
   and its **SHA-256** is calculated on the way.
2. The temp file is **flushed and `fsync`ed** so the data is physically on the drive,
   then dropped from the Linux page cache.
3. The copy is **read back from the drive** and hashed again. Both hashes must match
   **bit for bit**.
4. *(on by default)* The **source is read a second time**, also bypassing the cache,
   to catch failing drives and flaky USB cables that return different data on each read.
5. Only then is the file's date and permissions applied and the temp file
   **atomically renamed** into place. If the archive is on, the old version is kept
   in the archive with a hard link (or a verified copy where the drive or server has
   no hard links) *before* the rename, so the file's path always holds either the old
   or the new version, even if the power fails at that moment.

If any check fails, the temp file is thrown away and the copy is retried. If it keeps
failing, the existing destination file is **left untouched** and the problem is reported.
A power cut or unplugged drive in the middle of a sync can never leave a half-written file
in place of a good one.

**BitTwin is fully manual.** It has no background service, no scheduler, no accounts and no
telemetry. It only does something when you press a button.

---

## Features

| | |
|---|---|
| **Three sync modes** | **Mirror**, **Update** and **Two-way** (see below) |
| **Two side-by-side panels** | Each side shows the selected folder, drive or server at the top, with free space |
| **Drives menu** | One click to pick any mounted USB drive, SSD or partition |
| **SFTP support** | Sync with a remote server or cloud drive over SSH using your **private key file + passphrase** (or a password) |
| **Preview before sync** | Compare first and see every planned copy, removal and conflict. Right-click any row to change what happens |
| **Bit-for-bit verify** | The **Verify bit for bit** button hashes both sides and proves they're identical |
| **Scrub (bit-rot check)** | Re-reads files that haven't changed since they were verified and compares them with the stored SHA-256; repairs a corrupted copy from the good side |
| **Safety archive** | Replaced and removed files are kept in `.bittwin-archive/<date>/`, not deleted |
| **Saved pairs** | **Pairs** menu: save both sides with mode, direction, excludes and compare method under a name; load in one click. Never runs on its own |
| **Conflict detection** | Two-way mode remembers the last sync and flags files changed on *both* sides |
| **Logs** | Every run writes a log with each copied file's verified SHA-256 |
| **Native look** | Qt 6, Breeze icons, follows your light/dark theme |

---

## Quick start

BitTwin is built for **Kubuntu** and is tested automatically on **Ubuntu 24.04 LTS and 26.04 LTS**.
It works on any Ubuntu/Debian system with KDE or GNOME.
It uses the Qt and SSH libraries that ship with the distribution, so there's no pip and no
virtual environment.

```bash
git clone https://github.com/narl3yyy-svg/BitTwin.git
cd BitTwin
./run.sh
```

### `./run.sh`: try it without installing

`run.sh` runs BitTwin straight from the folder. Nothing is installed or changed on your system.

1. Checks that Python 3, PyQt6 and Paramiko are present (and offers to `apt install` them if not).
2. Runs the built-in **self-test suite**: real copies, simulated corruption, cancellation and a
   real SFTP server with a passphrase-protected key.
3. Starts the app.

```bash
./run.sh                 # self-test, then start
./run.sh --no-test       # start immediately
./run.sh --test          # only run the self-tests
./run.sh ~/Photos /media/$USER/Backup/Photos   # start with both sides filled in
```

### `./install.sh`: install it when you like it

```bash
./install.sh             # install or update (for your user, no root needed)
./install.sh --uninstall # remove BitTwin, keep settings & logs
./install.sh --purge     # remove BitTwin and all its settings, logs and history
```

The installer runs the self-tests first, then adds:

- the program in `~/.local/share/bittwin`
- a `bittwin` command in `~/.local/bin`
- **BitTwin** in your application menu (*Utilities*), with its icon

### `.deb` package: install system-wide

Each GitHub release has a `bittwin_<version>_all.deb` (built by CI from the release tag),
or build one yourself with `tools/build-deb.sh` (only needs `dpkg-deb`, which every
Ubuntu has):

```bash
tools/build-deb.sh                                   # -> dist/bittwin_<version>_all.deb
sudo apt install ./dist/bittwin_<version>_all.deb    # pulls the Ubuntu packages below
```

It installs to `/usr` (`/usr/bin/bittwin`, the menu entry and icon) and depends only on
Ubuntu packages. `run.sh` and `install.sh` keep working as before. (There is no Flatpak:
a Flatpak would have to bundle Paramiko and PyQt6 from outside Ubuntu's packages.)

<details>
<summary><b>Dependencies</b> (installed automatically if missing)</summary>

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

1. **Choose the left side.** Click **Folder…**, pick a drive from **Drives**, connect with
   **SFTP…**, or just **drag a folder** onto the panel.
2. **Choose the right side** the same way. The ⇄ button swaps the two sides.
3. **Pick a mode** at the top (and a direction for Mirror and Update).
4. Press **Compare** (`F5`). Nothing is changed yet; you get a full preview.
5. Review the list. Use the filters (**Changes**, **Needs attention**, **All**, **Identical**)
   and the search box. **Right-click** any row to copy the other way, remove, or skip it.
6. Press **Synchronize** (`Ctrl+Enter`), check the summary, and confirm.
   If the source side is **empty** (for example a drive that isn't mounted), BitTwin
   refuses to remove everything on the target unless you tick *Yes, really remove
   everything*. If a run would remove more than 30% of a side's files (at least 10), or
   more than 1,000 files, it asks a second time. Both checks apply with the archive on,
   too; the thresholds are in Settings.
7. When it finishes, BitTwin **compares again automatically** to confirm both sides match.
   For complete certainty, press **Verify bit for bit**.

### Sync modes

| Mode | What it does | Deletes? |
|---|---|---|
| **Mirror** `→` / `←` | Makes the target an **exact copy** of the source. New and changed files are copied; files that exist only on the target are removed. | Yes, on the target (archived by default) |
| **Update** `→` / `←` | Copies files that are **new or newer** on the source. If the target's file is newer it's left alone and flagged. | **Never** |
| **Two-way** `⇄` | Keeps both sides identical. Edits, new files **and deletions** on either side are carried to the other. | Yes, deletions are propagated (archived by default) |

**How two-way sync tells a deletion from a new file:** after each sync BitTwin remembers what
both sides looked like (stored locally in `~/.local/state/BitTwin/pairs/`). The next time, a
file missing on one side that is *unchanged* on the other was deleted on purpose, so it's
removed from the other side too. On the very first two-way sync there's no history, so
BitTwin **never deletes anything**; it only adds what's missing on each side.
The history belongs to the **drive**, not to its mount path: for local folders it is
keyed by the filesystem's UUID and the folder's path on that filesystem, so a USB stick
that mounts as `/media/you/USB1` instead of `/media/you/USB` keeps its history. (Where
no UUID is available, e.g. on network mounts, the path is used. SFTP sides are keyed by
user, host, port and folder.)

**Scrub: finding silent corruption.** After every sync (in every mode) and every
*Verify bit for bit*, BitTwin remembers the verified SHA-256 of each file pair that is in
sync. **Scrub** re-reads every file whose size and date are still exactly as recorded
(straight from the drive, bypassing the cache) and compares it with that hash. If the
content changed although size and date didn't, nothing legitimate changed it: the drive
corrupted it. Scrub reports each file as OK, **corrupted on the left/right**, or
*unknown* (no hash stored yet, e.g. history from BitTwin 1.2), and offers to **repair** a
corrupted copy from the side that still matches, with the normal verified copy. The
corrupted file is kept in the archive. Scrub never runs on its own; press the button
when you want it (e.g. every few months for an archive drive). Over SFTP it reads files
back through the server, with the cache caveat described in the SFTP section.

**Moved and renamed files.** If a file was moved or renamed on one side since the last
sync (Mirror and Two-way), BitTwin finds it by size and stored SHA-256 and plans a
**Move** (a rename on the other side) instead of copying it again and removing the old
one, so renaming a folder of photos costs seconds instead of a full copy. Before
renaming, the old copy is re-read and must still have that exact hash; if it doesn't,
BitTwin falls back to a normal verified copy. Moves appear in the preview and can be
turned back into a copy with right-click. Update mode never moves (it never removes).

**Conflicts.** If a file was changed on *both* sides since the last sync, it's marked
**⚠ Conflict** and **skipped until you decide** (right-click → copy left or right). You can
turn on *newer file wins* in Settings; the older version then goes to the archive. That
option only works while the archive is on - without the archive a conflict could silently
destroy one side's edit, so it is shown as off and ignored.

---

## Command line

`bittwin` with a command runs without a window (also over SSH or in a terminal without a
display). It uses the same engine, settings and safety checks as the window:

```
bittwin compare LEFT RIGHT [--mode mirror|update|two-way] [--direction ltr|rtl] [--content] [--json]
bittwin sync    LEFT RIGHT [same options] [--yes] [--allow-mass-delete]
bittwin verify  LEFT RIGHT [--json]
bittwin scrub   LEFT RIGHT [--repair] [--json]
bittwin pair    list | run NAME [--yes] [--allow-mass-delete]
```

- A side is a folder or `sftp://user@host:port/path`. SFTP sides use the connection you
  saved in the window (key file) and, if you chose to save it, the passphrase from the
  system keyring; otherwise BitTwin asks for it in the terminal. **Unknown server keys
  are refused** on the command line: connect once in the window and confirm the
  fingerprint first.
- `sync` prints the plan and asks before changing anything (`--yes` skips the question;
  without a terminal `--yes` is required). The mass-deletion guard applies:
  a sync that would empty or largely empty a side needs `--allow-mass-delete`.
- **Exit codes:** `0` in sync / success, `1` differences found (`compare`, `verify`),
  `2` errors, `3` corruption found (`scrub`, also when `--repair` fixed it), `130`
  cancelled. **Ctrl+C** stops safely within the current file, like *Cancel*; press it
  twice to abort immediately.
- Only Python's own `argparse`: no new dependency. Like the window, it only does something
  when you run it: no background service, no scheduler.

---

## SFTP (remote servers and cloud drives)

Click **SFTP…** on either side:

| Field | |
|---|---|
| **Host / Port** | Server address and SSH port (usually `22`) |
| **Username** | Your account on the server |
| **Sign in with** | **Private key file** (recommended) or **Password** |
| **Key file** | Your **private** key, e.g. `~/.ssh/id_ed25519` (not the `.pub` file). Ed25519, ECDSA and RSA keys are supported |
| **Key passphrase** | The passphrase that unlocks the key. Leave it empty if the key has none |
| **Save passphrase in KDE Wallet** | Optional. Tick it so you don't have to type the passphrase every time (see below) |
| **Remote folder** | The folder on the server. Click **Browse…** to pick it from the server's folders |

- **Test connection** checks everything before you use it.
- The **first time** you connect to a server, BitTwin shows its **host-key fingerprint**
  and asks you to confirm it. Trusted servers are remembered in `~/.config/BitTwin/known_hosts`,
  and keys from your `~/.ssh/known_hosts` are recognised too.
- If a server's key **changes**, BitTwin **refuses to connect** and warns you (possible
  man-in-the-middle).
- **Your passphrase is only saved if you ask.** By default it stays in memory until you close
  BitTwin. If you tick **Save passphrase in KDE Wallet**, it's stored **encrypted in KDE Wallet**
  (or GNOME Keyring on GNOME), the same place your desktop keeps Wi-Fi and browser passwords.
  BitTwin's own settings file only ever holds the host, port, user, key path and folder.
  - It's saved only after a connection with it **succeeds**, so a typo is never stored.
  - **Untick** the box and press *Use this server* to delete it from the wallet again.
  - You can also see or remove it in **KDE Wallet Manager** under *BitTwin SFTP*.
  - If no secure password store is available, the option is greyed out. BitTwin never
    falls back to saving secrets as plain text.
- **What SFTP verification proves.** An upload is checked by reading the file back over
  the connection and comparing SHA-256 hashes, after asking the server to `fsync` it
  (OpenSSH supports this). That proves the **server received and stored exactly the
  right bytes**. It does *not* prove they are on the server's disk: the server normally
  answers the read from its memory cache, and BitTwin can't ask it to bypass that cache
  over plain SFTP. A disk on the server that silently corrupts data would only show up
  in a later **Verify bit for bit** (after the cache has been cleared, e.g. a reboot).
  Downloads to a local drive get the full check: the local copy is read back from the
  drive itself.
- **Faster uploads of many small files.** Small files (under 1 MiB) are copied by six
  workers at once, each on its own SFTP channel over the same connection, and each file
  needs about 10 requests instead of 16. Mkdirs, copies, removals and folder removals
  still happen in that order, and Cancel stops every worker within its current file.
- **Optional: hash on the server** (Settings, off by default). If your account has shell
  access, BitTwin can ask the server to compute each file's SHA-256 itself
  (`sha256sum`, reading with `dd iflag=direct` to bypass the server's cache where its
  filesystem allows) instead of reading the file back. That is much faster for big
  files and checks the server's *disk*. The trade-off: **you trust the server's
  answer**; a compromised server could report the expected hash for wrong data, which a
  read-back would catch. Without a shell or `sha256sum` it falls back to reading back.

---

## Settings

Open them from the **☰** menu at the top right.

| Setting | Default | |
|---|---|---|
| Compare by | Size + date | Switch to **bit for bit** to hash every file during each compare (slow, exact) |
| Time tolerance | 2 s | FAT/exFAT drives and SFTP store coarse timestamps |
| Keep replaced/removed files in `.bittwin-archive` | On | Recover anything a sync replaced or removed |
| Re-read the source after every copy | On | Catches failing drives and cables; costs one extra read |
| SFTP: hash on the server | Off | Server computes SHA-256 instead of a read-back (needs shell access; see SFTP) |
| Retries after a failed verification | 2 | |
| Two-way: newer file wins conflicts | Off | Only possible with the archive on (see Conflicts) |
| Ask twice before removing more than | 30 % / 1,000 files | Mass-deletion guard (see Quick start) |
| Exclude patterns | `.Trash-*`, `lost+found`, … | One per line. Matches names or paths (`*.tmp`, `node_modules`, `cache/*`) |
| Theme | Follow system | Light / Dark / System |

### Where things are stored

| | |
|---|---|
| Settings, saved connections & saved pairs | `~/.config/BitTwin/` (pairs in `pairs.json`, private to your account, no passphrases) |
| Run logs (with SHA-256 of every copied file) | `~/.local/state/BitTwin/logs/` (also available from **☰ → Open logs folder**) |
| Sync history (with verified SHA-256 per file, used by two-way and Scrub) | `~/.local/state/BitTwin/pairs/` |
| Archived files | `.bittwin-archive/<date_time>/` inside the synced folder |

Nothing is ever sent anywhere except to the SFTP servers you connect to yourself.

---

## Good to know

- **Symbolic links** are listed but never followed or copied, so a link can't pull files from
  outside the folder into the sync.
- **Empty folders** are synced. Special files (sockets, device nodes) are ignored.
- **Folder dates** on the target are set to the source's after a run (Mirror and Update;
  in Two-way for newly created folders), once every file is in place. Folder dates are
  never compared, so they can't make a folder show up as different.
- **USB sticks and Windows drives (FAT, exFAT, NTFS) and SMB shares** can't tell
  `Photo.JPG` from `photo.jpg`, and can't store names with `: ? " \ * < > |` or a trailing
  dot or space. BitTwin detects these drives and flags such files under **Needs
  attention** (*Name clash (case)* / *Name not allowed on target*) instead of letting one
  file silently overwrite another. A name that differs only in case on the two sides is
  treated as the same file. Windows device names such as `CON` or `NUL` are copied (Linux
  can store them) with a warning that Windows won't open them. On SFTP, BitTwin checks
  with a hidden probe file whether the server ignores case.
- **Permissions** are copied where the destination supports them. FAT/exFAT/NTFS drives
  don't, which is harmless; the file contents are what's verified.
- If a source file **changes during the copy**, BitTwin notices, discards the copy and
  retries. If it changed since the comparison, it asks you to compare again.
- **Cancel** stops safely after the current file. Files already copied are complete and
  verified; the one in progress is discarded.
- **Archive manager** (**☰ → Archive…**): lists the archive runs on each side (date, file
  count, size). **Restore** puts a single file or a whole run back where it was, using the
  verified copy; a file that is there now is archived first, and the archived copy stays.
  **Prune** deletes runs older than N days, or all but the newest N, after showing exactly
  how many files and how much space will be permanently deleted. Nothing is ever pruned
  automatically. The space the archive uses is shown on each side's card after a compare.
  (You can still open `.bittwin-archive` in Dolphin; press `Ctrl+H` to show hidden folders.)

---

## Security & privacy

BitTwin is designed to be safe to run on your own files:

| | |
|---|---|
| **Stays in its lane** | Only reads and writes inside the two folders you choose. File names from servers are validated (`/`, `..` and similar tricks are rejected), symbolic links are never followed, and BitTwin refuses to write through a folder that is a symbolic link. |
| **No phoning home** | No telemetry, no update checks, no accounts, no background service. The only network connections are to SFTP servers you add. |
| **No root** | Runs as your user. `install.sh` installs into your home folder and **asks first** before using `sudo apt` for missing Ubuntu packages. |
| **Secrets stay secret** | SSH passphrases and passwords stay in memory, unless you choose to save them **encrypted in KDE Wallet / GNOME Keyring**. They're never written to BitTwin's own files. Settings, logs and sync history are private to your account (`0700` / `0600`). |
| **Server identity** | You confirm a new SFTP server's fingerprint once. If it ever changes, BitTwin refuses to connect. |
| **Safe display** | File names are always shown as plain text, so a crafted name can't inject content into the window. |
| **Checked on every change** | The [test suite](tests/) (including attack tests: malicious SFTP server, symlink escapes, crafted names) runs on Ubuntu 24.04 and 26.04, along with **CodeQL**, **Bandit** and **ShellCheck**. Results are public in the [Actions tab](https://github.com/narl3yyy-svg/BitTwin/actions). |

Found a security problem? Please report it privately as described in [SECURITY.md](SECURITY.md).

### Verifying a download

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

Release public key (minisign):

```
(added with the first signed release - until then, releases are not signed)
```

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
│   │   ├── baseline.py    # two-way sync history
│   │   └── session.py     # compare() and synchronize()
│   └── gui/               # PyQt6 interface
├── assets/                # icon, desktop entry
├── docs/                  # screenshots
├── tools/make-release.sh  # builds the release files + signed SHA256SUMS
├── tools/build-deb.sh     # builds the .deb package with dpkg-deb
├── tests/                 # engine, SFTP, security and GUI tests (built-in test SFTP server)
├── .github/workflows/     # CI (tests on Ubuntu 24.04 + 26.04, Bandit, ShellCheck) and CodeQL
└── SECURITY.md            # how to report a vulnerability
```

Run the tests any time with:

```bash
python3 -m unittest discover -s tests -v
```

---

## License

[GNU GPL v3.0](LICENSE) © narl3yyy-svg
