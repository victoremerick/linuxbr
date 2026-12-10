#!/usr/bin/python3
"""Configure and review the administrative network quarantine on this computer."""

from datetime import datetime
import json

from PyQt6.QtCore import QProcess, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QInputDialog, QLabel, QMessageBox, QPushButton, QVBoxLayout,
)

from desktop_jobs import Command
from desktop_theme import initialize


BACKEND = '/usr/lib/linuxbr-system/organization_quarantine.py'
PKEXEC = '/usr/bin/pkexec'
PHASES = {'applying': 'Aplicando isolamento', 'active': 'Equipamento isolado',
          'failed': 'Isolamento desfeito após falha no canal de gestão',
          'released': 'Isolamento encerrado', 'local-release': 'Isolamento encerrado localmente'}


class Quarantine(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Isolamento de rede')
        self.setWindowIcon(QIcon.fromTheme('network-offline'))
        self.resize(640, 370)
        layout = QVBoxLayout(self)
        self.status = QLabel(self)
        self.detail = QLabel(self)
        for label in (self.status, self.detail):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(label)
        layout.addStretch()
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        controls.rejected.connect(self.reject)
        self.arm = QPushButton('Preparar isolamento', self)
        self.release = QPushButton('Liberar rede agora', self)
        self.disarm = QPushButton('Desativar isolamento administrado', self)
        self.retry = QPushButton('Atualizar', self)
        self.arm.clicked.connect(lambda: self.query('list-addresses'))
        self.release.clicked.connect(self.release_now)
        self.disarm.clicked.connect(self.disarm_now)
        self.retry.clicked.connect(lambda: self.query('status'))
        for button in (self.arm, self.release, self.disarm, self.retry):
            controls.addButton(button, QDialogButtonBox.ButtonRole.ActionRole)
        layout.addWidget(controls)
        self.process = QProcess(self)
        self.process.finished.connect(self.result)
        self.process.errorOccurred.connect(lambda _: self.error(self.process.errorString()))
        self.query('status')

    def query(self, action):
        self.action = action
        for button in (self.arm, self.release, self.disarm, self.retry):
            button.setEnabled(False)
        self.status.setText('Verificando o canal de gestão…')
        self.process.start(PKEXEC, [BACKEND, action])

    def error(self, text):
        self.status.setText(text or 'Não foi possível conferir o estado do isolamento.')
        self.retry.setEnabled(True)

    def result(self, code, *_):
        if code:
            self.error(bytes(self.process.readAllStandardError()).decode('utf-8', 'replace').strip())
            return
        try:
            data = json.loads(bytes(self.process.readAllStandardOutput()))
            if self.action == 'list-addresses':
                self.choose_address(data['addresses'])
                return
            enabled = data['enabled']
            current = data['current']
            phase = current.get('phase') if current else None
            self.status.setText(PHASES.get(phase, 'Preparado para isolamento pela organização' if enabled
                                           else 'Isolamento administrado desativado'))
            details = [f'Endereço reservado para a gestão HTTPS · {data["ip"]}'] if enabled else []
            if current:
                expires = datetime.fromisoformat(current['expires']).astimezone().strftime('%d/%m/%Y às %H:%M %Z')
                details.extend([f'Prazo do pedido · {expires}', current.get('reason', '')])
            self.detail.setText('\n'.join(line for line in details if line))
            self.arm.setEnabled(not enabled)
            self.disarm.setEnabled(enabled)
            self.release.setEnabled(phase in ('active', 'applying', 'failed'))
            self.retry.setEnabled(True)
        except (KeyError, ValueError, TypeError):
            self.error('Resposta de isolamento inválida.')

    def choose_address(self, addresses):
        if not addresses:
            self.error('O endereço de gestão não tem um IP disponível.')
            return
        address, accepted = QInputDialog.getItem(self, 'Preparar isolamento', 'Endereço HTTPS reservado para a gestão',
                                                 addresses, editable=False)
        if not accepted:
            self.query('status')
            return
        prompt = 'Durante um isolamento solicitado pela TI, a comunicação de rede ficará restrita ao serviço de gestão. Preparar?'
        if QMessageBox.question(self, 'Permitir isolamento?', prompt, defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            self.query('status')
            return
        self.apply('Preparar isolamento', 'arm', address)

    def release_now(self):
        if QMessageBox.question(self, 'Liberar a rede?', 'O pedido atual será encerrado e a organização receberá um registro.',
                                defaultButton=QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.apply('Liberar rede', 'local-release')

    def disarm_now(self):
        if QMessageBox.question(self, 'Desativar isolamento?', 'A rede será liberada e o serviço de isolamento será desligado.',
                                defaultButton=QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.apply('Desativar isolamento administrado', 'disarm')

    def apply(self, title, *arguments):
        self.command = Command(title, [PKEXEC, BACKEND, *arguments], self,
                               success_message='Alteração de isolamento concluída.')
        self.command.setModal(True)
        self.command.completed.connect(lambda *_: self.query('status'))


if __name__ == '__main__':
    app = QApplication([])
    initialize()
    window = Quarantine()
    window.show()
    raise SystemExit(app.exec())
