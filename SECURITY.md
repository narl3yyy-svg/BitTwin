# Security Policy

BitTwin copies and deletes files, so security and data safety are taken seriously.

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
- A way to make a corrupted copy pass verification
- Passphrases, passwords or private keys being written to disk or logs (other than in
  the desktop's encrypted password store, when the user chooses that)
- SFTP host-key checking being bypassed

## How BitTwin protects you

- **No network access** except to SFTP servers you add yourself. No telemetry,
  no update checks, no accounts.
- **Never needs root.** `install.sh` installs into your home folder. It asks before
  running `sudo apt` for missing Ubuntu packages.
- **Stays inside the chosen folders.** Names containing `/`, `..` or NUL from a server
  are rejected, every path is validated, symbolic links are never followed, and BitTwin
  refuses to write through a folder that is a symbolic link.
- **Verified writes.** Each copy goes to a temp file, is `fsync`ed, read back and
  SHA-256-checked, then atomically renamed into place. On local drives the read-back
  bypasses the page cache, so it checks what is on the media. Over SFTP the read-back
  goes through the server, which usually answers from its page cache: it proves the
  server received the right bytes, not that its disk holds them.
- **Optional server-side hashing** (off by default) runs `sha256sum` on the SFTP server
  through `exec_command`. Paths are validated and quoted with `shlex.quote`, and only two
  fixed command forms are ever sent. With it on, upload verification relies on the
  server's report instead of bytes BitTwin read itself, so only enable it for servers
  you trust. With the archive on, the old
  version is hard-linked (or, without hard-link support, copied and verified) into the
  archive first, so the path is never empty. Only if even that copy fails (for example
  the drive is full) does BitTwin fall back to moving the old file first, which leaves
  a short window without a file at that path; the log says when this happened.
  On SFTP servers without `posix-rename`, BitTwin renames the old file aside, renames
  the new one in, then removes the aside file - it never deletes the old file first.
- **SFTP host keys** are confirmed on first contact. A changed key blocks the connection.
- **Secrets stay in memory** unless the user ticks *Save passphrase*. Saved secrets go
  only to the desktop's encrypted password store (KDE Wallet / GNOME Keyring via
  `python3-keyring`), never to BitTwin's own files. Plain-text keyring backends are refused.
  Settings, logs and sync history are readable by your account only (`0700`/`0600`).
  The sync history lists file names with their SHA-256; a hash can confirm that you hold
  a *known* file, so it is kept as private as the logs.
- **Untrusted names are shown as plain text**, never rendered as HTML.
- Every change is checked automatically by the test suite, **CodeQL**, **Bandit** and
  **ShellCheck** (see the Actions tab).

## Limits

- File names and folder paths appear in BitTwin's local log files
  (`~/.local/state/BitTwin/logs`). Those files are private to your account.
- Python can't reliably wipe secrets from memory, so a passphrase stays in memory
  until BitTwin closes.
- BitTwin protects against tricks *during* a sync. It can't protect files from
  another program that has your user permissions.

## Release integrity

Release files are listed in `SHA256SUMS`, which is signed with the maintainer's
minisign key (or GPG) on the maintainer's machine; CI never holds a signing key. A
checksum by itself only detects corruption - verify the signature with the public key
published in the repository's README before trusting the checksums. See *Verifying a
download* in the README.
