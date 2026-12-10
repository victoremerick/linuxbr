"""Let an installed webapp receive links within a chosen site path."""

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFormLayout,
                             QLabel, QLineEdit, QMessageBox, QPushButton, QVBoxLayout)

import webapps_backend as backend
import webapps_links as links


class LinkSettings(QDialog):
    def __init__(self, identifier, parent=None):
        super().__init__(parent)
        self.identifier = identifier
        app = backend.read_record(identifier)
        existing = links.scope_for(identifier)
        self.setWindowTitle('Links recebidos pelo aplicativo web')
        self.setWindowIcon(QIcon.fromTheme('insert-link'))
        self.resize(650, 325)
        layout = QVBoxLayout(self)
        title = QLabel(app['name'])
        title.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(title)
        self.allow = QCheckBox('&Receber links deste site')
        self.allow.setChecked(bool(existing))
        layout.addWidget(self.allow)
        form = QFormLayout()
        self.address = QLineEdit(existing or app['url'])
        self.address.setMaxLength(2048)
        self.address.setEnabled(bool(existing))
        self.allow.toggled.connect(self.address.setEnabled)
        form.addRow('Endereço &base', self.address)
        layout.addLayout(form)
        note = QLabel('O endereço e as páginas abaixo dele abrirão neste aplicativo. Quando houver mais de um perfil, escolha quais abrir. Os demais links seguem para o navegador.')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.activation = QPushButton(QIcon.fromTheme('preferences-desktop-default-applications'), '')
        self.activation.clicked.connect(self.toggle_handler)
        layout.addWidget(self.activation)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.refresh()

    def refresh(self):
        self.active = links.handler_enabled()
        self.activation.setText('Restaurar navegador como padrão' if self.active else 'Ativar tratamento de links para esta conta')

    def toggle_handler(self):
        message = ('Restaurar os navegadores que estavam associados aos links HTTP e HTTPS?' if self.active else
                   'Ativar o tratamento de links nesta conta? Os endereços que não correspondem a um webapp seguirão para seu navegador atual.')
        if QMessageBox.question(self, self.windowTitle(), message,
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        try:
            links.set_handler(not self.active)
            self.status.setText('Alteração salva nesta conta.')
        except Exception as error:
            self.status.setText(str(error))
        self.refresh()

    def save(self):
        try:
            links.set_scope(self.identifier, self.address.text() if self.allow.isChecked() else '')
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            return
        self.accept()
