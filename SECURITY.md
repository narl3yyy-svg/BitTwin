# Security Policy

BitTwin copies and deletes files, so security and data safety are taken seriously.
This file is the detailed reference for both; the README only summarises it.

## Supported versions

| Version | Supported |
|---|---|
| Latest release on `main` | ✅ |
| Older versions | ❌ Please update |

## Reporting a vulnerability

**Please do not open a public issue for security problems.**

Report it privately through GitHub instead:

1. Go to the repository's **Security** tab.
2. Click **Report a vulnerability**.
3. Describe the problem, how to reproduce it, and the impact you expect.

You'll get a reply as soon as possible. Once a fix is released you'll be credited,
unless you'd rather stay anonymous.

## What counts as a security issue

For example:

- BitTwin reading, writing or deleting anything **outside the two folders you chose**
- A way for an SFTP server or a crafted file/folder name to make BitTwin do that
- A way to make a corrupted copy pass verification, or to lose a file that a sync
  should have kept (in the target or the archive)
- Passphrases, passwords or private keys being written to disk or logs (other than in
  the system keyring, when the user chooses that)
- SFTP host-key checking being bypassed

## How BitTwin protects you

### Nothing runs unless you ask

- **No network access** except to SFTP servers you add yourself. No telemetry, no update
  checks, no accounts.
- **No background service and no scheduler.** The window and the `bittwin` command line
  only act when you run them. Archive pruning only happens when you ask for it.
- **Never needs root.** `install.sh` installs into your home folder and asks before
  running `sudo apt` for missing Ubuntu packages. The `.deb` is installed by you with apt.

### Staying inside the chosen folders

- Every relative path is validated: names containing `/`, `..`, NUL or empty parts are
  rejected, including names sent by an SFTP server (a malicious server can't make BitTwin
  write outside the folder; there is a test with such a server).
- Symbolic links are never followed or copied. BitTwin refuses to write through a folder
  that is a symbolic link, locally and on SFTP servers, and refuses a
  `.bittwin-archive` that is a symbolic link.
- Temp files are created exclusively (`O_EXCL`), so a symlink planted at a temp name is
  never followed.

### Verified, crash-safe writes

- Each copy goes to a hidden temp file, is `fsync`ed, read back and SHA-256-checked
  (optionally the source is re-read too), then atomically renamed into place. A failed
  check discards the temp file and leaves the destination untouched.
- **Local drives:** the read-back bypasses the page cache, so it checks what is on the
  media.
- **SFTP:** the read-back goes through the server, which usually answers from its page
  cache. It proves the server received and stored the right bytes, not that its disk
  holds them.
- **Optional server-side hashing** (off by default) runs `sha256sum` on the SFTP server
  through `exec_command`, with `dd iflag=direct` where the filesystem allows, so the hash
  comes from the server's disk. Only two fixed command forms are sent; the one variable
  part, the path, is validated and quoted with `shlex.quote`. With it on, upload
  verification relies on the **server's report** instead of bytes BitTwin read itself, so
  only enable it for servers you trust.
- **With the archive on**, the old version is hard-linked into `.bittwin-archive` (or, where
  the drive or server has no hard links, copied there and verified) *before* the new file
  is renamed over it, so the path always holds the old or the new version, even across a
  crash. Only if even that copy fails (for example the drive is full) does BitTwin fall
  back to moving the old file first, which leaves a short window without a file at that
  path; the log says when this happened.
- **SFTP servers without `posix-rename`:** BitTwin renames the old file aside, renames the
  new one in, then removes the aside file - it never deletes the old file first. Only a
  server that really lacks the extension gets this fallback; any other rename error is
  reported, not worked around.
- A copy whose destination appeared after the comparison is archived, not silently
  overwritten.

### Guards against losing data by mistake

- **Mass-deletion guard:** a sync whose source side is empty (e.g. an unmounted drive's
  folder) is blocked until you explicitly confirm; a sync removing more than 30 % of a
  side's files or more than 1,000 files needs a second confirmation (`--allow-mass-delete`
  on the command line). This applies with the archive on, too.
- **Two-way conflicts** are skipped until you decide. *Newer file wins* is off by default
  and never applies while the archive is off, so a conflict can't silently destroy one
  side's edit.
- **Case-insensitive and FAT/exFAT/NTFS targets:** names that would collide (`Photo.JPG` /
  `photo.jpg`) or can't be stored there are skipped and flagged, instead of one file
  overwriting another.
- **Moves** are only done when the old copy still has the exact SHA-256 of the moved file;
  otherwise BitTwin falls back to a normal verified copy.
- **Restore and repair** use the same verified copy, and archive the file they replace.

### Servers and secrets

- **SFTP host keys** are confirmed on first contact in the window. A changed key blocks
  the connection. The command line never trusts a new key.
- **Secrets stay in memory** unless you tick *Save passphrase*. Saved secrets go only to
  the **system keyring (KDE Wallet or GNOME Keyring)** via `python3-keyring`, never to
  BitTwin's own files. Plain-text keyring backends are refused. Saved connections and
  saved pairs hold no secrets.
- Settings, logs, saved pairs and sync history are readable by your account only
  (`0700` / `0600`). The sync history lists file names with their SHA-256; a hash can
  confirm that you hold a *known* file, so it is kept as private as the logs.

### Display and code

- **Untrusted names are shown as plain text** in the window, never rendered as HTML; the
  command line escapes control characters in names.
- All use of Paramiko's private API is in one module (`bittwin/core/sftp_compat.py`) with
  documented fallbacks, tested on Paramiko 2.x and 4.x.
- Every change is checked automatically by the test suite (including attack tests:
  malicious SFTP server, symlink escapes, crafted names, crash and fault injection),
  **CodeQL**, **Bandit** and **ShellCheck** on Ubuntu 24.04 and 26.04 (see the Actions tab).

## Limits

- File names and folder paths appear in BitTwin's local log files
  (`~/.local/state/BitTwin/logs`). Those files are private to your account.
- Python can't reliably wipe secrets from memory, so a passphrase stays in memory
  until BitTwin closes.
- BitTwin protects against tricks *during* a sync. It can't protect files from
  another program that has your user permissions.
- Over SFTP without server-side hashing, BitTwin can't see the server's disk, only what the
  server returns.

## Release integrity

Release files are listed in `SHA256SUMS`, which is signed with the maintainer's minisign
key (or GPG) on the maintainer's machine; CI never holds a signing key. **A checksum by
itself only detects corruption, not tampering** - verify the signature with the public key
published in the README before trusting the checksums. See *Verifying a download* in the
README.
