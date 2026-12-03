"""Dialogs: SFTP connection, remote folder picker, settings, confirm, results."""

from __future__ import annotations

import os
import posixpath
import stat as stmod

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices
from PyQt6.QtWidgets import (QButtonGroup, QCheckBox, QComboBox, QDialog,
                             QDialogButtonBox, QDoubleSpinBox, QFileDialog, QFormLayout, QFrame,
                             QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                             QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton,
                             QRadioButton, QSpinBox, QVBoxLayout, QWidget)

from ..core import secrets
from ..core.fs_sftp import HostKeyChanged, SFTPConfig, UnknownHostKey, trust_host_key
from ..core.guard import deletion_guard, plan_stats  # noqa: F401 (plan_stats re-exported)
from ..core.model import DEFAULT_EXCLUDES, CompareMethod, Options
from . import theme
from .util import (dispose_finished, esc, exec_dialog, human_size, human_time, icon, message, plain_label,
                   release_thread)
from .workers import ConnectWorker


def ask_trust_host(parent, exc: UnknownHostKey) -> bool:
    box = QMessageBox(parent)
    box.setIcon(QMessageBox.Icon.Question)
    box.setWindowTitle("Confirm server identity")
    box.setText(f"<b>First connection to {esc(exc.hostname)}</b>")
    box.setInformativeText(
        "BitTwin has not seen this server before. Check that the fingerprint below matches "
        "the server's key (on the server run <code>ssh-keygen -lf /etc/ssh/ssh_host_*_key.pub</code>)."
        f"<br><br>Key type: <b>{esc(exc.key_type)}</b><br>Fingerprint:<br><code>{esc(exc.fingerprint)}</code>"
        "<br><br>Trust this server and remember it?")
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
    box.button(QMessageBox.StandardButton.Yes).setText("Trust and connect")
    box.button(QMessageBox.StandardButton.No).setText("Cancel")
    box.setDefaultButton(QMessageBox.StandardButton.No)
    if exec_dialog(box) == QMessageBox.StandardButton.Yes:
        trust_host_key(exc.hostname, exc.key)
        return True
    return False


def _hline() -> QFrame:
    f = QFrame()
    f.setFrameShape(QFrame.Shape.HLine)
    f.setStyleSheet(f"color: {theme.colors()['border']};")
    return f


# ======================================================================= SFTP
class SFTPDialog(QDialog):
    def __init__(self, parent=None, saved: list[dict] | None = None,
                 current: SFTPConfig | None = None):
        super().__init__(parent)
        self.setWindowTitle("Connect to SFTP server")
        self.setMinimumWidth(560)
        self.saved = saved or []
        self.result_cfg: SFTPConfig | None = None
        self._fs = None
        self._worker = None
        self._then = None

        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(12)
        title = QLabel("SFTP connection")
        title.setObjectName("SectionTitle")
        sub = QLabel("Sync with a remote server or cloud drive over SSH. Your passphrase stays "
                     "in memory only, unless you choose to save it in your system's encrypted "
                     "password store.")
        sub.setObjectName("Muted")
        sub.setWordWrap(True)
        lay.addWidget(title)
        lay.addWidget(sub)

        self.saved_box = QComboBox()
        self.saved_box.addItem("New connection…")
        for s in self.saved:
            port = "" if int(s.get("port", 22)) == 22 else f":{s['port']}"
            self.saved_box.addItem(f"{s.get('username')}@{s.get('host')}{port}  {s.get('remote_path', '')}")
        self.saved_box.currentIndexChanged.connect(self._load_saved)

        form = QFormLayout()
        form.setHorizontalSpacing(14)
        form.setVerticalSpacing(10)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if self.saved:
            form.addRow("Saved", self.saved_box)

        self.host = QLineEdit()
        self.host.setPlaceholderText("server.example.com or 192.168.1.20")
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(22)
        self.port.setFixedWidth(100)
        hp = QHBoxLayout()
        hp.addWidget(self.host, 1)
        hp.addWidget(QLabel("Port"))
        hp.addWidget(self.port)
        form.addRow("Host", hp)

        self.user = QLineEdit()
        self.user.setPlaceholderText("username")
        form.addRow("Username", self.user)

        self.rb_key = QRadioButton("Private key file")
        self.rb_pw = QRadioButton("Password")
        self.rb_key.setChecked(True)
        grp = QButtonGroup(self)
        grp.addButton(self.rb_key)
        grp.addButton(self.rb_pw)
        ab = QHBoxLayout()
        ab.setSpacing(22)
        ab.addWidget(self.rb_key)
        ab.addWidget(self.rb_pw)
        ab.addStretch()
        form.addRow("Sign in with", ab)

        self.key = QLineEdit()
        self.key.setPlaceholderText("~/.ssh/id_ed25519")
        kb = QPushButton("Browse…")
        kb.clicked.connect(self._pick_key)
        kl = QHBoxLayout()
        kl.addWidget(self.key, 1)
        kl.addWidget(kb)
        self.key_row = QWidget()
        self.key_row.setLayout(kl)
        kl.setContentsMargins(0, 0, 0, 0)
        form.addRow("Key file", self.key_row)

        self.passphrase = QLineEdit()
        self.passphrase.setEchoMode(QLineEdit.EchoMode.Password)
        self.passphrase.setPlaceholderText("Leave empty if the key has no passphrase")
        form.addRow("Key passphrase", self.passphrase)

        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Password", self.password)

        self._store = secrets.backend_name()
        self.save_secret = QCheckBox()
        if not self._store:
            self.save_secret.setEnabled(False)
            self.save_secret.setToolTip("Needs a system keyring (KDE Wallet or GNOME Keyring) and "
                                        "the python3-keyring package. BitTwin never saves "
                                        "secrets as plain text.")
        form.addRow("", self.save_secret)

        self.remote = QLineEdit("/")
        self.remote.setPlaceholderText("/home/user/backup")
        rb = QPushButton("Browse…")
        rb.clicked.connect(self._browse_remote)
        rl = QHBoxLayout()
        rl.addWidget(self.remote, 1)
        rl.addWidget(rb)
        form.addRow("Remote folder", rl)
        lay.addLayout(form)

        self.remember = QCheckBox("Remember this connection (host, user, key file and folder)")
        self.remember.setChecked(True)
        lay.addWidget(self.remember)

        self.msg = plain_label("")
        self.msg.setWordWrap(True)
        self.msg.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self.msg)

        btns = QHBoxLayout()
        self.test_btn = QPushButton("Test connection")
        self.test_btn.clicked.connect(lambda: self._connect(None))
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.clicked.connect(self.reject)
        self.ok_btn = QPushButton("Use this server")
        self.ok_btn.setObjectName("Primary")
        self.ok_btn.setDefault(True)
        self.ok_btn.clicked.connect(lambda: self._connect(self._accept_ok))
        btns.addWidget(self.test_btn)
        btns.addStretch()
        btns.addWidget(self.cancel_btn)
        btns.addWidget(self.ok_btn)
        lay.addLayout(btns)

        self.rb_key.toggled.connect(self._auth_changed)
        self._auth_changed()
        if current is not None:
            self._fill(current.public_dict())
            if current.passphrase:
                self.passphrase.setText(current.passphrase)
            if current.password:
                self.password.setText(current.password)
        elif self.saved:
            self.saved_box.setCurrentIndex(1)

    # ---------------------------------------------------------------- form
    def _auth_changed(self):
        key = self.rb_key.isChecked()
        self.key_row.setEnabled(key)
        self.passphrase.setEnabled(key)
        self.password.setEnabled(not key)
        what = "passphrase" if key else "password"
        if self._store:
            self.save_secret.setText(f"Save {what} in {self._store}, encrypted")
            self.save_secret.setToolTip(f"Stored encrypted in {self._store}, never in "
                                        "BitTwin's own files.")
        else:
            self.save_secret.setText(f"Save {what} (no system keyring found)")

    def _fill(self, d: dict):
        self.host.setText(d.get("host", ""))
        self.port.setValue(int(d.get("port", 22)))
        self.user.setText(d.get("username", ""))
        (self.rb_pw if d.get("auth") == "password" else self.rb_key).setChecked(True)
        self.key.setText(d.get("key_path", ""))
        self.remote.setText(d.get("remote_path", "/") or "/")
        keep = bool(d.get("remember_secret")) and bool(self._store)
        self.save_secret.setChecked(keep)
        if keep:  # fetch the saved secret from the wallet (it may ask to unlock)
            secret = secrets.load(self.config())
            if secret:
                (self.passphrase if self.rb_key.isChecked() else self.password).setText(secret)

    def _load_saved(self, idx: int):
        if idx >= 1:
            self.passphrase.clear()
            self.password.clear()
            self._fill(self.saved[idx - 1])
            self._close_fs()

    def _pick_key(self):
        start = os.path.expanduser("~/.ssh")
        path, _ = QFileDialog.getOpenFileName(self, "Choose SSH private key",
                                              start if os.path.isdir(start) else os.path.expanduser("~"),
                                              "All files (*)")
        if path:
            self.key.setText(path)

    def config(self) -> SFTPConfig:
        return SFTPConfig(host=self.host.text().strip(), port=self.port.value(),
                          username=self.user.text().strip(),
                          auth="key" if self.rb_key.isChecked() else "password",
                          key_path=self.key.text().strip(),
                          passphrase=self.passphrase.text(), password=self.password.text(),
                          remote_path=self.remote.text().strip() or "/",
                          remember_secret=self.save_secret.isChecked() and bool(self._store))

    def _validate(self) -> str:
        c = self.config()
        if not c.host:
            return "Enter the server address."
        if not c.username:
            return "Enter your username."
        if c.auth == "key":
            if not c.key_path:
                return "Choose your SSH private key file."
            if not os.path.isfile(os.path.expanduser(c.key_path)):
                return "That key file does not exist."
            if c.key_path.endswith(".pub"):
                return "That is the public key (.pub). Choose the private key file instead."
        return ""

    def _set_msg(self, text: str, kind: str = "muted"):
        color = theme.colors().get(kind, theme.colors()["muted"])
        self.msg.setStyleSheet(f"color: {color};")
        self.msg.setText(text)

    # ----------------------------------------------------------- connect
    def _busy(self, busy: bool):
        for w in (self.test_btn, self.ok_btn):
            w.setEnabled(not busy)

    def _connect(self, then):
        err = self._validate()
        if err:
            self._set_msg(err, "danger")
            return
        self._close_fs()
        self._then = then
        self._busy(True)
        self._set_msg("Connecting…")
        self._worker = w = ConnectWorker(self.config(), self)
        w.done.connect(self._connected)
        w.failed.connect(self._connect_failed)
        w.finished.connect(lambda w=w: self._connect_finished(w))
        w.start()

    def _connect_finished(self, w):
        if self._worker is w:
            self._worker = None
        dispose_finished(w)

    def _connected(self, fs):
        if not self.isVisible():   # dialog already closed: never keep it open
            fs.close()
            return
        self._busy(False)
        self._fs = fs
        self.remote.setText(fs.root)
        free = fs.free_space()
        extra = f"  ·  {human_size(free)} free" if free is not None else ""
        self._set_msg(f"✓  Connected to {fs.cfg.host} - folder {fs.root}{extra}", "success")
        if self._then:
            self._then()

    def _connect_failed(self, exc):
        self._busy(False)
        if isinstance(exc, UnknownHostKey):
            if ask_trust_host(self, exc):
                self._connect(self._then)
            else:
                self._set_msg("Connection cancelled - server not trusted.", "warn")
            return
        if isinstance(exc, HostKeyChanged):
            message(self, "critical", "Server identity changed", str(exc))
        self._set_msg(f"✗  {exc}", "danger")

    def _accept_ok(self):
        cfg = self.config()
        cfg.remote_path = self._fs.root if self._fs else cfg.remote_path
        secret = cfg.passphrase if cfg.auth == "key" else cfg.password
        if cfg.remember_secret and secret:
            # Only reached after a successful connection, so only a working secret is saved.
            if not secrets.save(cfg, secret):
                cfg.remember_secret = False
                message(self, "warning", "Could not save",
                        f"The {'passphrase' if cfg.auth == 'key' else 'password'} could not be saved "
                        f"in {self._store}. BitTwin will ask for it again next time.")
        elif not cfg.remember_secret:
            secrets.forget(cfg)  # unticked: remove any previously saved secret
        self.result_cfg = cfg
        self._close_fs()
        self.accept()

    def _browse_remote(self):
        if self._fs is None:
            self._connect(self._browse_remote)
            return
        dlg = RemoteFolderDialog(self._fs, self.remote.text() or self._fs.root, self)
        if exec_dialog(dlg) == QDialog.DialogCode.Accepted:
            self.remote.setText(dlg.path)

    def _close_fs(self):
        if self._fs is not None:
            self._fs.close()
            self._fs = None

    def done(self, r):
        w = self._worker
        if w is not None and w.isRunning():
            w.wait(16000)
            if w.isRunning():
                # Still connecting: don't let a late connection stay open, and
                # don't destroy the running thread together with this dialog.
                for sig in (w.done, w.failed):
                    try:
                        sig.disconnect()
                    except TypeError:
                        pass
                w.done.connect(lambda fs: fs.close())
                release_thread(w)
            self._worker = None
        self._close_fs()
        super().done(r)


class RemoteFolderDialog(QDialog):
    def __init__(self, fs, start: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Choose remote folder")
        self.resize(520, 480)
        self.fs = fs
        self.path = start
        lay = QVBoxLayout(self)
        lay.setContentsMargins(18, 16, 18, 16)
        top = QHBoxLayout()
        up = QPushButton(icon("go-up"), "Up")
        up.clicked.connect(self._up)
        self.where = QLineEdit()
        self.where.returnPressed.connect(lambda: self._go(self.where.text()))
        top.addWidget(up)
        top.addWidget(self.where, 1)
        lay.addLayout(top)
        self.list = QListWidget()
        self.list.itemDoubleClicked.connect(lambda it: self._go(it.data(Qt.ItemDataRole.UserRole)))
        lay.addWidget(self.list, 1)
        new = QPushButton(icon("folder-new"), "New folder…")
        new.clicked.connect(self._mkdir)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Ok).setText("Select this folder")
        bb.button(QDialogButtonBox.StandardButton.Ok).setObjectName("Primary")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        bottom = QHBoxLayout()
        bottom.addWidget(new)
        bottom.addStretch()
        bottom.addWidget(bb)
        lay.addLayout(bottom)
        self._go(start)

    def _go(self, path: str):
        try:
            path = self.fs.sftp.normalize(path)
            entries = self.fs.sftp.listdir_attr(path)
        except IOError as exc:
            message(self, "warning", "Cannot open folder", f"{path}\n\n{exc}")
            return
        self.path = path
        self.where.setText(path)
        self.list.clear()
        folder = icon("folder")
        for a in sorted(entries, key=lambda a: a.filename.lower()):
            if stmod.S_ISDIR(a.st_mode or 0) and not a.filename.startswith("."):
                it = QListWidgetItem(folder, a.filename)
                it.setData(Qt.ItemDataRole.UserRole, posixpath.join(path, a.filename))
                self.list.addItem(it)

    def _up(self):
        self._go(posixpath.dirname(self.path.rstrip("/")) or "/")

    def _mkdir(self):
        from PyQt6.QtWidgets import QInputDialog
        name, ok = QInputDialog.getText(self, "New folder", "Folder name:")
        if ok and name.strip():
            try:
                self.fs.sftp.mkdir(posixpath.join(self.path, name.strip()))
            except IOError as exc:
                message(self, "warning", "Could not create folder", str(exc))
            self._go(self.path)


# =================================================================== settings
class SettingsDialog(QDialog):
    def __init__(self, opts: Options, theme_choice: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("BitTwin settings")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        lay.setSpacing(14)

        from PyQt6.QtWidgets import QGroupBox
        g1 = QGroupBox("Comparison")
        f1 = QFormLayout(g1)
        self.compare = QComboBox()
        self.compare.addItem("Fast - file size and modification time", CompareMethod.TIME_SIZE.value)
        self.compare.addItem("Bit for bit - read and hash every file (slow, exact)",
                             CompareMethod.CONTENT.value)
        self.compare.setCurrentIndex(0 if opts.compare == CompareMethod.TIME_SIZE else 1)
        f1.addRow("Compare by", self.compare)
        self.tol = QDoubleSpinBox()
        self.tol.setRange(0, 3600)
        self.tol.setDecimals(1)
        self.tol.setSuffix(" s")
        self.tol.setValue(opts.time_tolerance)
        self.tol.setToolTip("FAT/exFAT drives and SFTP store coarse timestamps; 2 s is recommended.")
        f1.addRow("Time tolerance", self.tol)
        lay.addWidget(g1)

        g2 = QGroupBox("Safety")
        v2 = QVBoxLayout(g2)
        self.archive = QCheckBox("Keep replaced and removed files in a .bittwin-archive folder")
        self.archive.setChecked(opts.archive)
        self.reverify = QCheckBox("Re-read the source after every copy (detects failing drives / cables)")
        self.reverify.setChecked(opts.reverify_source)
        self.newer = QCheckBox("Two-way: resolve conflicts in favour of the newer file")
        self._newer_choice = opts.conflict_newer_wins
        self.newer.setChecked(opts.conflict_newer_wins)
        self.newer.toggled.connect(lambda on: setattr(self, "_newer_choice", on)
                                   if self.newer.isEnabled() else None)
        self.archive.toggled.connect(self._archive_toggled)
        self._archive_toggled(opts.archive)
        self.server_hash = QCheckBox("SFTP: hash on the server (needs shell access)")
        self.server_hash.setChecked(opts.server_hash)
        self.server_hash.setToolTip(
            "Instead of reading every uploaded file back over the connection, ask the server to\n"
            "compute its SHA-256 (sha256sum, reading from its disk with O_DIRECT where possible).\n"
            "Much faster for big files, and it checks the server's disk instead of its memory\n"
            "cache.\n\n"
            "Trade-off: you trust the server's answer. A compromised or buggy server could\n"
            "report the right hash for wrong data, which reading back would catch. Falls back\n"
            "to reading back automatically if the server has no shell or no sha256sum.")
        v2.addWidget(self.archive)
        v2.addWidget(self.reverify)
        v2.addWidget(self.newer)
        v2.addWidget(self.server_hash)
        rr = QHBoxLayout()
        rr.addWidget(QLabel("Retries after a failed verification"))
        self.retries = QSpinBox()
        self.retries.setRange(0, 10)
        self.retries.setValue(opts.retries)
        rr.addWidget(self.retries)
        rr.addStretch()
        v2.addLayout(rr)
        md = QHBoxLayout()
        md.addWidget(QLabel("Ask twice before removing more than"))
        self.mass_pct = QSpinBox()
        self.mass_pct.setRange(1, 100)
        self.mass_pct.setSuffix(" %")
        self.mass_pct.setValue(int(opts.mass_delete_percent))
        md.addWidget(self.mass_pct)
        md.addWidget(QLabel("of a side's files, or more than"))
        self.mass_count = QSpinBox()
        self.mass_count.setRange(1, 10_000_000)
        self.mass_count.setValue(opts.mass_delete_count)
        md.addWidget(self.mass_count)
        md.addWidget(QLabel("files"))
        md.addStretch()
        for w in (self.mass_pct, self.mass_count):
            w.setToolTip("Protects against syncing with the wrong folder or a drive that isn't "
                         "mounted. Applies even with the archive on.")
        v2.addLayout(md)
        note = QLabel("Every copy is always written to a temporary file, flushed to disk, read back "
                      "and checked with SHA-256 before it replaces anything. (On an SFTP server "
                      "the read-back usually comes from the server's memory cache, so it proves "
                      "the server received the right bytes.)")
        note.setObjectName("Muted")
        note.setWordWrap(True)
        v2.addWidget(note)
        lay.addWidget(g2)

        g3 = QGroupBox("Exclude (one pattern per line, e.g.  *.tmp   node_modules   cache/*)")
        v3 = QVBoxLayout(g3)
        self.excludes = QPlainTextEdit("\n".join(opts.excludes))
        self.excludes.setFixedHeight(110)
        reset = QPushButton("Restore defaults")
        reset.clicked.connect(lambda: self.excludes.setPlainText("\n".join(DEFAULT_EXCLUDES)))
        v3.addWidget(self.excludes)
        v3.addWidget(reset, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addWidget(g3)

        g4 = QGroupBox("Appearance")
        f4 = QFormLayout(g4)
        self.theme = QComboBox()
        for label, val in (("Follow system", "system"), ("Dark", "dark"), ("Light", "light")):
            self.theme.addItem(label, val)
        self.theme.setCurrentIndex(max(0, self.theme.findData(theme_choice)))
        f4.addRow("Theme", self.theme)
        lay.addWidget(g4)

        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        bb.button(QDialogButtonBox.StandardButton.Save).setObjectName("Primary")
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def _archive_toggled(self, on: bool) -> None:
        """Newer-wins needs the archive: shown off (and disabled) without it."""
        self.newer.setEnabled(on)
        self.newer.blockSignals(True)
        self.newer.setChecked(self._newer_choice if on else False)
        self.newer.blockSignals(False)
        self.newer.setToolTip(
            "When a file was changed on both sides, copy the newer one over the older one\n"
            "(the older one is kept in the archive). Off: conflicts are skipped until you\n"
            "choose a side with right-click." if on else
            "Not available while the archive is off: resolving a conflict would then\n"
            "permanently overwrite one side's changes.")

    def apply_to(self, opts: Options) -> str:
        opts.compare = CompareMethod(self.compare.currentData())
        opts.time_tolerance = self.tol.value()
        opts.archive = self.archive.isChecked()
        opts.reverify_source = self.reverify.isChecked()
        opts.conflict_newer_wins = self._newer_choice
        opts.retries = self.retries.value()
        opts.server_hash = self.server_hash.isChecked()
        opts.mass_delete_percent = float(self.mass_pct.value())
        opts.mass_delete_count = self.mass_count.value()
        pats = [p.strip() for p in self.excludes.toPlainText().splitlines() if p.strip()]
        for must in (".bittwin-archive", "*.bittwin-tmp"):
            if must not in pats:
                pats.insert(0, must)
        opts.excludes = pats
        return self.theme.currentData()


# ==================================================================== confirm


class ConfirmDialog(QDialog):
    def __init__(self, items, opts: Options, info: dict, left_label: str, right_label: str,
                 mode_name: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Start synchronization?")
        self.setMinimumWidth(560)
        c = theme.colors()
        st = plan_stats(items)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 18)
        lay.setSpacing(12)
        t = QLabel(f"Ready to sync  ·  {mode_name}")
        t.setObjectName("SectionTitle")
        lay.addWidget(t)
        paths = QLabel(f"<span style='color:{c['muted']}'>Left</span>&nbsp;&nbsp;{esc(left_label)}<br>"
                       f"<span style='color:{c['muted']}'>Right</span>&nbsp;{esc(right_label)}")
        paths.setWordWrap(True)
        lay.addWidget(paths)
        lay.addWidget(_hline())

        grid = QGridLayout()
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(8)
        verb = "Archive" if opts.archive else "Permanently delete"
        rows = [
            ("Copy to right  →", f"{st['ltr']:,} files", human_size(st['ltr_bytes']), st["ltr"], "accent"),
            ("←  Copy to left", f"{st['rtl']:,} files", human_size(st['rtl_bytes']), st["rtl"], "accent"),
            ("New folders", f"{st['mk_l'] + st['mk_r']:,}", "", st["mk_l"] + st["mk_r"], "accent"),
            ("Move / rename on right", f"{st['mv_r']:,} files", "", st["mv_r"], "accent"),
            ("Move / rename on left", f"{st['mv_l']:,} files", "", st["mv_l"], "accent"),
            (f"{verb} on right", f"{st['del_r']:,} items", "", st["del_r"], "danger"),
            (f"{verb} on left", f"{st['del_l']:,} items", "", st["del_l"], "danger"),
            ("Skipped", f"{st['skip']:,}", "", st["skip"], "muted"),
        ]
        r = 0
        for label, count, size, n, color in rows:
            if not n:
                continue
            a = QLabel(label)
            b = QLabel(f"<b style='color:{c[color]}'>{count}</b>")
            s = QLabel(size)
            s.setObjectName("Muted")
            grid.addWidget(a, r, 0)
            grid.addWidget(b, r, 1)
            grid.addWidget(s, r, 2)
            r += 1
        lay.addLayout(grid)

        warnings = []
        if not opts.archive and (st["del_l"] or st["del_r"]):
            warnings.append(f"<b style='color:{c['danger']}'>Archive is turned off - removed files "
                            "will be permanently deleted.</b>")
        if info.get("free_right") is not None and st["ltr_bytes"] > info["free_right"]:
            warnings.append(f"<b style='color:{c['danger']}'>Not enough free space on the right "
                            f"({human_size(info['free_right'])} free).</b>")
        if info.get("free_left") is not None and st["rtl_bytes"] > info["free_left"]:
            warnings.append(f"<b style='color:{c['danger']}'>Not enough free space on the left "
                            f"({human_size(info['free_left'])} free).</b>")
        lay.addWidget(_hline())
        verify = QLabel("✓  Every file is verified with SHA-256 after copying"
                        + (" and the source is re-read." if opts.reverify_source else "."))
        verify.setStyleSheet(f"color: {c['success']};")
        lay.addWidget(verify)
        for w in warnings:
            lab = QLabel(w)
            lab.setWordWrap(True)
            lay.addWidget(lab)

        # Mass-deletion guard (same rules as the command line). Shown even
        # with the archive on.
        self.guard = deletion_guard(items, opts, hints=info.get("side_hints"))
        self.really = None
        for msg in self.guard.messages:
            lab = QLabel(f"<b style='color:{c['danger']}'>⚠ {esc(msg)}</b>")
            lab.setWordWrap(True)
            lay.addWidget(lab)
        if self.guard.empty_source:
            self.really = QCheckBox("Yes, really remove everything")
            lay.addWidget(self.really)

        bb = QHBoxLayout()
        bb.addStretch()
        cancel = QPushButton("Cancel")
        cancel.clicked.connect(self.reject)
        go = QPushButton("Start sync")
        go.setObjectName("Primary")
        go.setDefault(not self.guard.needs_second_confirmation)
        go.clicked.connect(self._go)
        self.go_btn = go
        if self.really is not None:
            go.setEnabled(False)
            self.really.toggled.connect(go.setEnabled)
            cancel.setDefault(True)
        bb.addWidget(cancel)
        bb.addWidget(go)
        lay.addLayout(bb)

    def _go(self) -> None:
        if self.guard.mass_delete and not self.guard.empty_source:
            n = self.guard.removed_left + self.guard.removed_right
            box = QMessageBox(QMessageBox.Icon.Warning, "Remove this many files?",
                              f"This sync removes {n:,} files. That is a lot more than usual - "
                              "please make sure the right folders are selected and that no drive "
                              "is missing.\n\nRemove them?",
                              QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.button(QMessageBox.StandardButton.Yes).setText(f"Remove {n:,} files")
            box.setDefaultButton(QMessageBox.StandardButton.No)
            if exec_dialog(box) != QMessageBox.StandardButton.Yes:
                return
        self.accept()


class ResultDialog(QDialog):
    def __init__(self, summary, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Sync finished")
        self.setMinimumWidth(540)
        c = theme.colors()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 18)
        lay.setSpacing(12)
        if summary.cancelled:
            head, color = "Sync cancelled", c["warn"]
            sub = "Files that finished copying are complete and verified. Nothing is half-written."
        elif summary.failed:
            head, color = f"Finished with {summary.failed} problem(s)", c["danger"]
            sub = "Files that failed were left untouched at the destination."
        else:
            head, color = "Everything is in sync", c["success"]
            sub = (f"All {summary.verified:,} copied files were verified bit for bit (SHA-256)."
                   if summary.verified else "No files needed copying.")
        t = QLabel(head)
        t.setStyleSheet(f"font-size: 15pt; font-weight: 700; color: {color};")
        lay.addWidget(t)
        s = QLabel(sub)
        s.setWordWrap(True)
        s.setObjectName("Muted")
        lay.addWidget(s)

        grid = QGridLayout()
        grid.setHorizontalSpacing(24)
        stats = [("Copied", f"{summary.copied:,}"), ("Data", human_size(summary.copied_bytes)),
                 ("Verified", f"{summary.verified:,}"), ("Removed", f"{summary.deleted:,}"),
                 ("Folders", f"{summary.dirs_created:,}"), ("Failed", f"{summary.failed:,}")]
        if getattr(summary, "moved", 0):
            stats.insert(4, ("Moved", f"{summary.moved:,}"))
        for i, (k, v) in enumerate(stats):
            box = QVBoxLayout()
            val = QLabel(v)
            val.setObjectName("StatValue")
            lab = QLabel(k)
            lab.setObjectName("StatLabel")
            box.addWidget(val)
            box.addWidget(lab)
            grid.addLayout(box, 0, i)
        lay.addLayout(grid)

        if summary.errors:
            lst = QPlainTextEdit("\n".join(f"{p}: {e}" for p, e in summary.errors))
            lst.setReadOnly(True)
            lst.setFixedHeight(140)
            lay.addWidget(lst)

        bb = QHBoxLayout()
        if summary.log_path:
            log = QPushButton(icon("text-x-log", "document-open"), "Open log")
            log.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(summary.log_path)))
            bb.addWidget(log)
        bb.addStretch()
        ok = QPushButton("Done")
        ok.setObjectName("Primary")
        ok.clicked.connect(self.accept)
        bb.addWidget(ok)
        lay.addLayout(bb)


# ====================================================================== scrub
class ScrubDialog(QDialog):
    """Result of a Scrub. Accepting with .repair = True asks for a repair."""

    def __init__(self, report, left_label: str, right_label: str, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Scrub results")
        self.setMinimumWidth(600)
        self.repair = False
        c = theme.colors()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 22, 24, 18)
        lay.setSpacing(12)
        bad = report.corrupted
        fixable = [it for it in bad if it.repairable]
        if report.cancelled:
            head, color = "Scrub cancelled", c["warn"]
        elif bad:
            head, color = f"{len(bad):,} corrupted file(s) found", c["danger"]
        else:
            head, color = "No corruption found", c["success"]
        t = QLabel(head)
        t.setStyleSheet(f"font-size: 15pt; font-weight: 700; color: {color};")
        lay.addWidget(t)
        sub = QLabel("Every file whose size and date are unchanged since BitTwin last verified it "
                     "was read again from the drive and compared with its stored SHA-256.")
        sub.setWordWrap(True)
        sub.setObjectName("Muted")
        lay.addWidget(sub)
        grid = QGridLayout()
        grid.setHorizontalSpacing(24)
        stats = [("OK", f"{report.ok:,}"),
                 ("Corrupted left", f"{len(report.corrupt_left):,}"),
                 ("Corrupted right", f"{len(report.corrupt_right):,}"),
                 ("Unknown (no hash yet)", f"{report.unknown:,}"),
                 ("Read", human_size(report.checked_bytes))]
        for i, (k, v) in enumerate(stats):
            box = QVBoxLayout()
            val = QLabel(v)
            val.setObjectName("StatValue")
            lab = QLabel(k)
            lab.setObjectName("StatLabel")
            box.addWidget(val)
            box.addWidget(lab)
            grid.addLayout(box, 0, i)
        lay.addLayout(grid)
        if report.unknown:
            hint = QLabel("Files without a stored hash get one the next time they are copied, or "
                          "when you run Verify bit for bit.")
            hint.setWordWrap(True)
            hint.setObjectName("Muted")
            lay.addWidget(hint)
        lines = []
        for it in bad:
            where = " and ".join(s for s, st in (("left", it.left), ("right", it.right))
                                 if st == "corrupt")
            fix = {"ltr": " - can be restored from the left",
                   "rtl": " - can be restored from the right"}.get(it.repairable,
                                                                  " - no good copy left")
            lines.append(f"{it.rel}: corrupted on {where}{fix}")
        for it in report.errors:
            lines.append(f"{it.rel}: could not be read ({it.error})")
        if lines:
            lst = QPlainTextEdit("\n".join(lines))  # plain text: names never become HTML
            lst.setReadOnly(True)
            lst.setFixedHeight(160)
            lay.addWidget(lst)
        bb = QHBoxLayout()
        bb.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        bb.addWidget(close)
        if fixable:
            rep = QPushButton(icon("tools-wizard", "document-revert"),
                              f"Repair {len(fixable):,} file(s)")
            rep.setObjectName("Primary")
            rep.setToolTip("Copy each corrupted file again from the side that still matches its "
                           "stored hash, with the normal verified copy.\nThe corrupted file is "
                           "kept in .bittwin-archive.")
            rep.clicked.connect(self._repair)
            bb.addWidget(rep)
        lay.addLayout(bb)

    def _repair(self):
        self.repair = True
        self.accept()


# ====================================================================== pairs
class PairsDialog(QDialog):
    """Rename and delete saved folder pairs."""

    def __init__(self, parent=None):
        super().__init__(parent)
        from ..core import pairs
        self.pairs = pairs
        self.setWindowTitle("Saved pairs")
        self.setMinimumWidth(560)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        self.list = QListWidget()
        lay.addWidget(self.list)
        self.detail = plain_label()
        self.detail.setObjectName("Muted")
        self.detail.setWordWrap(True)
        lay.addWidget(self.detail)
        bb = QHBoxLayout()
        self.rename_btn = QPushButton(icon("edit-rename"), "Rename…")
        self.delete_btn = QPushButton(icon("edit-delete"), "Delete")
        self.rename_btn.clicked.connect(self._rename)
        self.delete_btn.clicked.connect(self._delete)
        bb.addWidget(self.rename_btn)
        bb.addWidget(self.delete_btn)
        bb.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        bb.addWidget(close)
        lay.addLayout(bb)
        self.list.currentRowChanged.connect(self._show)
        self._reload()

    def _reload(self, select: str = "") -> None:
        self.list.clear()
        for p in self.pairs.load_all():
            it = QListWidgetItem(p.name)        # plain text
            it.setData(Qt.ItemDataRole.UserRole, p.name)
            self.list.addItem(it)
            if p.name == select:
                self.list.setCurrentItem(it)
        if self.list.currentRow() < 0 and self.list.count():
            self.list.setCurrentRow(0)
        self._show()

    def _name(self) -> str:
        it = self.list.currentItem()
        return it.data(Qt.ItemDataRole.UserRole) if it else ""

    def _show(self, *_):
        p = self.pairs.get(self._name()) if self._name() else None
        self.rename_btn.setEnabled(p is not None)
        self.delete_btn.setEnabled(p is not None)
        if p is None:
            self.detail.setText("No saved pairs yet. Use Pairs → Save current as pair….")
            return
        arrow = "⇄" if p.mode.value == "two_way" else ("→" if p.direction.value == "ltr" else "←")
        self.detail.setText(f"{p.left.label}  {arrow}  {p.right.label}\n"
                            f"{p.mode.value.replace('_', '-')}, compare by "
                            f"{'content' if p.compare.value == 'content' else 'size + date'}, "
                            f"{len(p.excludes)} exclude patterns")

    def _rename(self):
        from PyQt6.QtWidgets import QInputDialog
        old = self._name()
        new, ok = QInputDialog.getText(self, "Rename pair", "New name:", text=old)
        if not ok or not new.strip() or new.strip() == old:
            return
        try:
            self.pairs.rename(old, new)
        except (ValueError, KeyError, OSError) as exc:
            message(self, "warning", "Could not rename", str(exc))
            return
        self._reload(new.strip())

    def _delete(self):
        name = self._name()
        box = QMessageBox(QMessageBox.Icon.Question, "Delete pair?",
                          f"Delete the saved pair \"{name}\"?\n\nOnly the saved settings are "
                          "removed - no files are touched.",
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        if exec_dialog(box) == QMessageBox.StandardButton.Yes:
            self.pairs.delete(name)
            self._reload()


# ==================================================================== archive
class ArchiveDialog(QDialog):
    """Browse .bittwin-archive runs on one side, restore files, prune old runs."""

    def __init__(self, sides: list, parent=None):
        """sides: [(name, Location)] of the sides that are set."""
        super().__init__(parent)
        from PyQt6.QtWidgets import QTreeWidget
        self.sides = sides
        self.runs = []
        self.worker = None
        self.setWindowTitle("Archive")
        self.setMinimumSize(720, 480)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        top = QHBoxLayout()
        top.addWidget(QLabel("Side"))
        self.side = QComboBox()
        for name, loc in sides:
            self.side.addItem(f"{name}:  {loc.label}")
        self.side.currentIndexChanged.connect(self.reload)
        top.addWidget(self.side, 1)
        lay.addLayout(top)
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Run / file", "Files", "Size"])
        self.tree.setColumnWidth(0, 420)
        self.tree.itemSelectionChanged.connect(self._sel_changed)
        lay.addWidget(self.tree, 1)
        self.info = plain_label("")
        self.info.setObjectName("Muted")
        self.info.setWordWrap(True)
        lay.addWidget(self.info)
        bb = QHBoxLayout()
        self.restore_btn = QPushButton(icon("document-revert", "edit-undo"), "Restore…")
        self.restore_btn.setToolTip("Copy the selected file or run back to its original place "
                                    "with the verified copy.\nA file that is there now is "
                                    "archived first.")
        self.restore_btn.clicked.connect(self._restore)
        self.prune_btn = QPushButton(icon("edit-delete"), "Prune…")
        self.prune_btn.setToolTip("Permanently delete old archive runs (asks first)")
        self.prune_btn.clicked.connect(self._prune)
        bb.addWidget(self.restore_btn)
        bb.addWidget(self.prune_btn)
        bb.addStretch()
        close = QPushButton("Close")
        close.clicked.connect(self.accept)
        bb.addWidget(close)
        lay.addLayout(bb)
        self.reload()

    # ------------------------------------------------------------ workers
    def _loc(self):
        return self.sides[self.side.currentIndex()][1]

    def _run(self, fn, done, busy_text):
        from .workers import TaskWorker
        self.info.setText(busy_text)
        for b in (self.restore_btn, self.prune_btn, self.side):
            b.setEnabled(False)
        w = TaskWorker(self._loc(), None, lambda fs, _none, wk: fn(fs, wk), self)
        w.done.connect(done)
        w.failed.connect(self._failed)
        w.finished.connect(self._finished)
        self.worker = w
        w.start()

    def _finished(self):
        w, self.worker = self.worker, None
        dispose_finished(w)
        self.side.setEnabled(True)
        self.prune_btn.setEnabled(bool(self.runs))
        self._sel_changed()

    def _failed(self, exc):
        self.info.setText("")
        message(self, "critical", "Archive", str(exc))

    def done(self, r):  # QDialog.done: closing while busy cancels safely
        if self.worker is not None:
            self.worker.cancel()
            self.worker.wait(60000)
            release_thread(self.worker)   # detached if it is still finishing
            self.worker = None
        super().done(r)

    # ------------------------------------------------------------ listing
    def reload(self, *_):
        from ..core import archive
        self.tree.clear()
        self._run(lambda fs, wk: archive.list_runs(fs, wk.cancelled), self._show,
                  "Reading the archive…")

    def _show(self, runs):
        from PyQt6.QtWidgets import QTreeWidgetItem
        self.runs = runs
        self.tree.clear()
        for r in reversed(runs):               # newest first
            when = human_time(r.when) if r.when else r.stamp
            top = QTreeWidgetItem([when, f"{r.count:,}", human_size(r.size)])
            top.setData(0, Qt.ItemDataRole.UserRole, (r.stamp, None))
            for e in r.files:
                child = QTreeWidgetItem([e.rel, "", human_size(e.size)])  # plain text
                child.setData(0, Qt.ItemDataRole.UserRole, (r.stamp, e.rel))
                top.addChild(child)
            self.tree.addTopLevelItem(top)
        total = sum(r.size for r in runs)
        files = sum(r.count for r in runs)
        self.info.setText(f"{len(runs):,} archive runs, {files:,} files, {human_size(total)}"
                          if runs else "The archive on this side is empty.")

    def _selected(self):
        items = self.tree.selectedItems()
        return items[0].data(0, Qt.ItemDataRole.UserRole) if items else None

    def _sel_changed(self):
        self.restore_btn.setEnabled(self.worker is None and self._selected() is not None)

    # ------------------------------------------------------------ actions
    def _restore(self):
        from ..core import archive
        sel = self._selected()
        if not sel:
            return
        stamp, rel = sel
        what = rel if rel else f"all {next(r.count for r in self.runs if r.stamp == stamp):,} " \
                                f"files of this run"
        box = QMessageBox(QMessageBox.Icon.Question, "Restore from the archive?",
                          f"Restore {what} to the original place?\n\nA file that is there now "
                          "is kept in the archive first. The archived copy stays in the archive.",
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        if exec_dialog(box) != QMessageBox.StandardButton.Yes:
            return
        paths = [rel] if rel else None
        self._run(lambda fs, wk: archive.restore(fs, stamp, paths, wk.cancelled),
                  self._restored, "Restoring…")

    def _restored(self, res):
        if res.errors:
            message(self, "warning", "Restore finished with problems",
                    "\n".join(f"{p}: {e}" for p, e in res.errors[:20]))
        else:
            message(self, "info", "Restored",
                    f"{len(res.restored):,} file(s) restored and verified (SHA-256).")
        _later(self.reload)

    def _prune(self):
        from ..core import archive
        dlg = PruneDialog(self)
        if not exec_dialog(dlg):
            return
        doomed = archive.prune_plan(self.runs, dlg.days(), dlg.keep())
        if not doomed:
            message(self, "info", "Nothing to delete", "No archive run matches.")
            return
        files = sum(r.count for r in doomed)
        size = sum(r.size for r in doomed)
        box = QMessageBox(QMessageBox.Icon.Warning, "Permanently delete archive runs?",
                          f"This permanently deletes {len(doomed):,} archive run(s) with "
                          f"{files:,} file(s), freeing {human_size(size)}.\n\nThese old "
                          "versions cannot be recovered afterwards.",
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.button(QMessageBox.StandardButton.Yes).setText(f"Delete {human_size(size)}")
        box.setDefaultButton(QMessageBox.StandardButton.No)
        if exec_dialog(box) != QMessageBox.StandardButton.Yes:
            return
        stamps = [r.stamp for r in doomed]
        self._run(lambda fs, wk: archive.delete_runs(fs, stamps, wk.cancelled),
                  lambda n: _later(self.reload), "Deleting…")


def _later(fn):
    from PyQt6.QtCore import QTimer
    QTimer.singleShot(0, fn)


class PruneDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Prune the archive")
        lay = QVBoxLayout(self)
        lay.setContentsMargins(22, 20, 22, 18)
        self.by_age = QRadioButton("Delete runs older than")
        self.by_count = QRadioButton("Keep only the newest")
        self.by_age.setChecked(True)
        self.age = QSpinBox()
        self.age.setRange(1, 36500)
        self.age.setValue(90)
        self.age.setSuffix(" days")
        self.count = QSpinBox()
        self.count.setRange(0, 100000)
        self.count.setValue(10)
        self.count.setSuffix(" runs")
        for radio, spin in ((self.by_age, self.age), (self.by_count, self.count)):
            row = QHBoxLayout()
            row.addWidget(radio)
            row.addWidget(spin)
            row.addStretch()
            lay.addLayout(row)
        note = QLabel("You'll see exactly what will be deleted before anything happens.")
        note.setObjectName("Muted")
        lay.addWidget(note)
        bb = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok |
                              QDialogButtonBox.StandardButton.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)

    def days(self):
        return float(self.age.value()) if self.by_age.isChecked() else None

    def keep(self):
        return self.count.value() if self.by_count.isChecked() else None
