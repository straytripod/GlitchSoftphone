"""Settings > Account…: the SIP account this phone registers."""

from pathlib import Path

from PySide6.QtGui import QIntValidator
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGroupBox,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
)

import dataclasses

from app.config import AccountConfig, ConfigError, _check_account

TRANSPORTS = (("UDP", "udp"), ("TCP", "tcp"), ("TLS (encrypted)", "tls"))
SRTP_CHOICES = (("Required", "required"), ("Optional", "optional"), ("Off", "off"))

INTRO = ("The extension details from your PBX administrator (in FusionPBX: "
         "Accounts → Extensions → your extension).")
SAVED_HINT = "Saved to settings.toml, readable only by you."
TLS_ONLY_HINT = "Only used with Connection: TLS (encrypted)."
UNENCRYPTED_HINT = {
    "udp": "Not encrypted: anyone on the network can listen to calls, and requests "
           "can be faked to look like they came from the PBX. Use TLS if your PBX "
           "offers it (Call encryption below needs TLS).",
    "tcp": "Not encrypted: anyone on the network can listen to calls. "
           "Use TLS if your PBX offers it (Call encryption below needs TLS).",
}


class AccountDialog(QDialog):
    def __init__(self, account: AccountConfig, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Account")

        self._server = QLineEdit(account.server)
        self._server.setPlaceholderText("pbx.example.com or 192.0.2.10")
        self._extension = QLineEdit(account.extension)
        self._extension.setPlaceholderText("101")
        self._password = QLineEdit(account.password)
        self._password.setEchoMode(QLineEdit.Password)
        self._display_name = QLineEdit(account.display_name)
        self._display_name.setPlaceholderText("Shown in the window title")
        self._transport = QComboBox()
        for label, value in TRANSPORTS:
            self._transport.addItem(label, value)
        # A new account starts on TLS (encrypted, and the only transport that
        # closes the forged-request gaps); an existing one keeps its choice.
        transport = account.transport if account.server else "tls"
        self._transport.setCurrentIndex(max(self._transport.findData(transport), 0))
        self._transport_hint = QLabel("")
        self._transport_hint.setWordWrap(True)
        self._transport_hint.setProperty("role", "muted")

        # Advanced: rarely needed, so grouped below.
        self._auth_username = QLineEdit(account.auth_username)
        self._auth_username.setPlaceholderText("Same as the extension")
        # A plain text field, not a QSpinBox: a port is typed, not stepped,
        # and a styled spin box without arrows shrinks its text field to 1 px
        # on Qt before 6.12.1 (the box looked empty and couldn't be clicked).
        # Empty = 0 = the transport's usual port (5060, or 5061 for TLS).
        self._port = QLineEdit(str(account.port) if account.port else "")
        self._port.setPlaceholderText("Default")
        self._port.setValidator(QIntValidator(1, 65535, self._port))
        self._ca_file = QLineEdit(account.tls_ca_file)
        self._ca_file.setPlaceholderText("The system's trusted certificates")
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        ca_row = QHBoxLayout()
        ca_row.addWidget(self._ca_file, stretch=1)
        ca_row.addWidget(browse)
        self._verify = QCheckBox("Check the PBX's certificate")
        self._verify.setChecked(account.tls_verify)
        self._srtp = QComboBox()
        for label, value in SRTP_CHOICES:
            self._srtp.addItem(label, value)
        self._srtp.setCurrentIndex(max(self._srtp.findData(account.srtp), 0))
        self._tls_widgets = (self._ca_file, browse, self._verify, self._srtp)

        form = QFormLayout()
        form.addRow("Server:", self._server)
        form.addRow("Extension:", self._extension)
        form.addRow("Password:", self._password)
        form.addRow("Your name:", self._display_name)
        form.addRow("Connection:", self._transport)
        form.addRow("", self._transport_hint)
        advanced = QGroupBox("Advanced")
        advanced_form = QFormLayout(advanced)
        advanced_form.addRow("Auth user name:", self._auth_username)
        advanced_form.addRow("Port:", self._port)
        advanced_form.addRow("CA certificate:", ca_row)
        advanced_form.addRow("", self._verify)
        advanced_form.addRow("Call encryption:", self._srtp)

        intro = QLabel(INTRO)
        intro.setWordWrap(True)
        hint = QLabel(SAVED_HINT)
        hint.setProperty("role", "muted")
        self._buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        self._buttons.accepted.connect(self.accept)
        self._buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addLayout(form)
        layout.addWidget(advanced)
        layout.addWidget(hint)
        self._problem = QLabel("")
        self._problem.setWordWrap(True)
        layout.addWidget(self._problem)
        layout.addWidget(self._buttons)

        for field in (self._server, self._extension, self._ca_file, self._display_name,
                      self._auth_username, self._password, self._port):
            field.textChanged.connect(self._check)
        self._transport.currentIndexChanged.connect(self._check)
        self._check()

    def account(self) -> AccountConfig:
        return AccountConfig(
            server=self._server.text().strip(),
            port=int(self._port.text() or 0),
            transport=self._transport.currentData(),
            extension=self._extension.text().strip(),
            auth_username=self._auth_username.text().strip(),
            password=self._password.text(),
            display_name=self._display_name.text().strip(),
            tls_ca_file=str(Path(ca).expanduser()) if (ca := self._ca_file.text().strip()) else "",
            tls_verify=self._verify.isChecked(),
            srtp=self._srtp.currentData(),
        )

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(self, "PBX CA certificate", str(Path.home()),
                                              "Certificates (*.pem *.crt *.cer);;All files (*)")
        if path:
            self._ca_file.setText(path)

    def _check(self):
        account = self.account()
        tls = account.transport == "tls"
        for widget in self._tls_widgets:
            widget.setEnabled(tls)
            # Say why it's greyed out: SRTP keys travel in the SIP messages,
            # so encryption and certificates only make sense over TLS.
            widget.setToolTip("" if tls else TLS_ONLY_HINT)
        hint = UNENCRYPTED_HINT.get(account.transport, "")
        self._transport_hint.setText(hint)
        self._transport_hint.setVisible(bool(hint))
        ca_ok = not (tls and account.tls_ca_file) or Path(account.tls_ca_file).expanduser().is_file()
        if tls:
            self._ca_file.setToolTip("" if ca_ok else "File not found")
        # The same checks as loading settings.toml, so a saved account can
        # never stop the app from starting (or slip odd characters into SIP).
        problem = ""
        try:
            _check_account(dataclasses.replace(account))
        except ConfigError as e:
            problem = str(e).replace("[account] ", "")
        save = self._buttons.button(QDialogButtonBox.Save)
        save.setEnabled(bool(account.server and account.extension) and ca_ok and not problem)
        save.setToolTip(problem)
        self._problem.setText(problem)
