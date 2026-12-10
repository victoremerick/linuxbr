#!/usr/bin/python3
"""Show the device certificate and the result of its activation."""

from datetime import datetime
import json

from PyQt6.QtCore import QProcess, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QLabel, QMessageBox, QPushButton, QVBoxLayout

from desktop_jobs import Command
from desktop_theme import initialize


PKEXEC = '/usr/bin/pkexec'
BACKEND = '/usr/lib/linuxbr-system/organization_identity.py'
STATES = {
    'off': 'O equipamento ainda não tem um certificado de identidade.',
    'pending': 'A ativação está pendente. Use Ativar identidade para retomar.',
    'expired': 'O certificado venceu. Peça à TI para verificar o cadastro do dispositivo.',
    'renew': 'O certificado está no período de renovação.',
    'valid': 'O serviço da organização confirmou a identidade atual do equipamento.',
}


class DeviceCertificate(QDialog):
    def __init__(self):
        super().__init__()
        self.resize(600, 340)
        self.setWindowTitle('Identidade do equipamento')
        self.setWindowIcon(QIcon.fromTheme('document-encrypt'))
        layout = QVBoxLayout(self)
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.details = QLabel(self)
        self.details.setWordWrap(True)
        self.details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.details, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        buttons.rejected.connect(self.reject)
        self.change = QPushButton('Ativar identidade', self)
        self.change.clicked.connect(self.confirm)
        buttons.addButton(self.change, QDialogButtonBox.ButtonRole.ActionRole)
        layout.addWidget(buttons)
        self.process = QProcess(self)
        self.process.finished.connect(self.updated)
        self.process.errorOccurred.connect(lambda _: self.show_error(self.process.errorString()))
        self.refresh()

    def refresh(self):
        self.status.setText('Consultando a identidade deste computador…')
        self.details.clear()
        self.change.setEnabled(False)
        self.process.start(PKEXEC, [BACKEND, 'status'])

    def show_error(self, error):
        self.status.setText(error or 'Não foi possível consultar a identidade da organização.')
        self.change.setEnabled(False)

    def updated(self, code, *_):
        if code:
            self.show_error(bytes(self.process.readAllStandardError()).decode('utf-8', 'replace').strip())
            return
        try:
            data = json.loads(bytes(self.process.readAllStandardOutput()))
            label = data['state']
            self.status.setText(STATES[label])
            if 'expires' in data:
                expires = datetime.fromisoformat(data['expires']).astimezone().strftime('%d/%m/%Y às %H:%M %Z')
                self.details.setText(f'Validade até {expires}\nImpressão digital SHA-256\n{data["fingerprint"]}')
            self.change.setText('Renovar certificado' if label == 'renew' else 'Ativar identidade')
            self.change.setEnabled(label in ('off', 'pending', 'renew') or bool(data.get('pending')))
        except (ValueError, TypeError, KeyError):
            self.show_error('Resposta de identidade inválida.')

    def confirm(self):
        action = self.change.text()
        if QMessageBox.question(self, action + '?',
                                'O Linux BR gera uma chave local e comprova o vínculo com a organização. '
                                'A renovação ocorre automaticamente antes do vencimento.',
                                defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.operation = Command(action, [PKEXEC, BACKEND, 'renew'], self,
                                 success_message='Identidade confirmada pelo serviço da organização.')
        self.operation.setModal(True)
        self.operation.completed.connect(lambda *_: self.refresh())


if __name__ == '__main__':
    app = QApplication([])
    initialize()
    window = DeviceCertificate()
    window.show()
    raise SystemExit(app.exec())
