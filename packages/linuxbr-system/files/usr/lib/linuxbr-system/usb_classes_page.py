#!/usr/bin/python3
"""Configure USB classes and confirm accessibility after a timed trial."""

from datetime import datetime, timezone
import json

from PyQt6.QtCore import QProcess, Qt, QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QDialog, QDialogButtonBox, QGridLayout, QGroupBox, QLabel, QListWidget,
    QListWidgetItem, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from desktop_theme import initialize
from usb_classes import ALLOWED


HELPER = '/usr/lib/linuxbr-system/usb_classes.py'


class UsbClasses(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Controle de periféricos USB')
        self.setWindowIcon(QIcon.fromTheme('drive-removable-media-usb'))
        self.resize(800, 625)
        self.active_policy = False
        self.trial = None
        layout = QVBoxLayout(self)
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.classes = QGroupBox('Bloquear classes de periféricos', self)
        grid = QGridLayout(self.classes)
        self.checks = {}
        for index, (key, (name, _)) in enumerate(ALLOWED.items()):
            choice = self.checks[key] = QCheckBox(name, self.classes)
            grid.addWidget(choice, index // 2, index % 2)
        self.mixed = QCheckBox('Bloquear armazenamento com interface de teclado ou de rede', self.classes)
        grid.addWidget(self.mixed, len(ALLOWED) // 2 + 1, 0, 1, 2)
        layout.addWidget(self.classes)
        self.access = QGroupBox('Exceções do inventário atual', self)
        access = QVBoxLayout(self.access)
        help_text = QLabel('Teclados, apontadores e hubs atualmente autorizados ficam preservados. '
                           'Marque também os dispositivos que você usa para acessibilidade, como uma linha Braille.', self.access)
        help_text.setWordWrap(True)
        access.addWidget(help_text)
        self.devices = QListWidget(self.access)
        self.devices.setAccessibleName('Periféricos USB que podem ser mantidos como exceção')
        access.addWidget(self.devices, 1)
        layout.addWidget(self.access, 1)
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        controls.rejected.connect(self.reject)
        self.refresh_button = QPushButton('Atualizar inventário', self)
        self.preview_button = QPushButton('Revisar regras…', self)
        self.confirm_button = QPushButton('Manter política', self)
        self.revert_button = QPushButton('Desfazer teste', self)
        self.disable_button = QPushButton('Desativar política Linux BR', self)
        for button in (self.refresh_button, self.preview_button, self.confirm_button, self.revert_button, self.disable_button):
            controls.addButton(button, QDialogButtonBox.ButtonRole.ActionRole)
        self.refresh_button.clicked.connect(lambda: self.query('status'))
        self.preview_button.clicked.connect(self.revise)
        self.confirm_button.clicked.connect(self.keep)
        self.revert_button.clicked.connect(lambda: self.query('revert'))
        self.disable_button.clicked.connect(self.disable_policy)
        layout.addWidget(controls)
        self.timer = QTimer(self)
        self.timer.setInterval(1000)
        self.timer.timeout.connect(self.countdown)
        self.process = QProcess(self)
        self.process.finished.connect(self.finished)
        self.process.errorOccurred.connect(lambda _: self.failure(self.process.errorString()))
        self.process.started.connect(self.write_input)
        self.query('status')

    def query(self, action, *arguments, data=None):
        if self.process.state() != QProcess.ProcessState.NotRunning:
            return
        self.action, self.pending_input = action, data
        self.buttons(busy=True)
        self.status.setText('Conferindo a configuração USB…')
        self.process.start('/usr/bin/pkexec', [HELPER, action, *arguments])

    def write_input(self):
        if self.pending_input is not None:
            self.process.write(json.dumps(self.pending_input, ensure_ascii=False).encode())
        self.process.closeWriteChannel()

    def buttons(self, busy=False):
        self.refresh_button.setEnabled(not busy)
        for element in (self.classes, self.access, self.preview_button):
            element.setEnabled(not busy and not self.trial)
        self.confirm_button.setVisible(bool(self.trial))
        self.confirm_button.setEnabled(not busy and bool(self.trial and self.trial.get('id')))
        self.revert_button.setVisible(bool(self.trial))
        self.revert_button.setEnabled(not busy and bool(self.trial))
        self.disable_button.setVisible(self.active_policy and not self.trial)
        self.disable_button.setEnabled(not busy and self.active_policy and not self.trial)

    def countdown(self):
        if not self.trial or self.process.state() != QProcess.ProcessState.NotRunning:
            return
        expiry = datetime.fromisoformat(self.trial['until'])
        remaining = int((expiry - datetime.now(timezone.utc)).total_seconds())
        if remaining <= 0:
            self.timer.stop()
            self.query('status')
            return
        self.status.setText(f'Teste ativo por mais {remaining} s. Confira teclado, mouse e dispositivos de acessibilidade antes de manter a política.')

    def failure(self, message):
        self.status.setText(message or 'O controle de periféricos não pôde ser alterado.')
        self.buttons()

    def finished(self, code, *_):
        if code:
            self.failure(bytes(self.process.readAllStandardError()).decode('utf-8', 'replace').strip())
            return
        try:
            data = json.loads(bytes(self.process.readAllStandardOutput()))
            if self.action == 'status':
                self.show_status(data)
            elif self.action == 'preview':
                self.show_preview(data)
            elif self.action == 'trial':
                self.trial = data
                self.countdown()
                self.timer.start()
                self.buttons()
            else:
                self.trial = None
                self.timer.stop()
                self.query('status')
        except (KeyError, ValueError, TypeError):
            self.failure('Resposta de configuração USB inválida.')

    def show_status(self, data):
        self.trial = data['trial']
        self.active_policy = bool(data['policy'])
        policy = data['policy'] or {'classes': [], 'exceptions': [], 'mixed': False}
        for key, box in self.checks.items():
            box.setChecked(key in policy['classes'])
        self.mixed.setChecked(policy['mixed'])
        self.devices.clear()
        active = {device['token'] for device in data['devices']}
        for device in data['devices']:
            title = f"{device['name'] or 'Periférico USB'} · {device['vendor_product']}"
            keep = device['access'] and device['authorized']
            item = QListWidgetItem(title + (' · Preservado' if keep else ''))
            item.setData(Qt.ItemDataRole.UserRole, None if keep else device['token'])
            item.setCheckState(Qt.CheckState.Checked if keep or device['token'] in policy['exceptions'] else Qt.CheckState.Unchecked)
            if keep:
                item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            self.devices.addItem(item)
        missing = len(set(policy['exceptions']) - active)
        if self.trial:
            self.countdown()
            self.timer.start()
        else:
            self.timer.stop()
            if not self.active_policy:
                result = 'Nenhuma política de classes USB do Linux BR está ativa.'
            elif data['enforced']:
                result = 'Política USB do Linux BR em vigor.'
            else:
                result = 'Política USB salva. O serviço USBGuard está parado.'
            if missing:
                result += f' {missing} exceção(ões) estão desconectadas. Reconecte-as para manter essas exceções ao salvar.'
            self.status.setText(result)
        self.buttons()

    def revise(self):
        devices = (self.devices.item(index) for index in range(self.devices.count()))
        exceptions = [item.data(Qt.ItemDataRole.UserRole) for item in devices
                      if item.checkState() == Qt.CheckState.Checked and item.data(Qt.ItemDataRole.UserRole)]
        self.proposal = {'classes': [key for key, box in self.checks.items() if box.isChecked()],
                         'exceptions': exceptions, 'mixed': self.mixed.isChecked()}
        self.query('preview', data=self.proposal)

    def show_preview(self, data):
        dialog = QDialog(self)
        dialog.setWindowTitle('Revisar política USB')
        dialog.resize(670, 410)
        layout = QVBoxLayout(dialog)
        summary = QLabel(f'{len(data["protected"])} identificações USB serão preservadas. '
                         'A política USBGuard anterior será recuperada ao fim do teste se você não confirmar.', dialog)
        summary.setWordWrap(True)
        layout.addWidget(summary)
        rules = QPlainTextEdit(data['rules'], dialog)
        rules.setReadOnly(True)
        rules.setAccessibleName('Regras propostas do USBGuard')
        layout.addWidget(rules, 1)
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel, parent=dialog)
        controls.rejected.connect(dialog.reject)
        accept = controls.addButton('Testar por 90 segundos', QDialogButtonBox.ButtonRole.AcceptRole)
        accept.clicked.connect(dialog.accept)
        layout.addWidget(controls)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.query('trial', data={**self.proposal, 'confirm': data['token']})
        else:
            self.status.setText('Prévia fechada.')
            self.buttons()

    def keep(self):
        if self.trial and self.trial.get('id'):
            self.query('confirm', self.trial['id'])

    def disable_policy(self):
        if QMessageBox.question(self, 'Desativar política Linux BR?', 'O USBGuard voltará à configuração anterior.',
                                defaultButton=QMessageBox.StandardButton.No) == QMessageBox.StandardButton.Yes:
            self.query('disable')


if __name__ == '__main__':
    app = QApplication([])
    initialize()
    page = UsbClasses()
    page.show()
    raise SystemExit(app.exec())
