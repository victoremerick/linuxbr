"""Present UEFI firmware entries and change only their boot order."""

import json

from PyQt6.QtCore import QProcess, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QComboBox, QDialog, QFormLayout, QHBoxLayout, QHeaderView,
                             QLabel, QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)


class FirmwarePage(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Sistemas de inicialização UEFI')
        self.setWindowIcon(QIcon.fromTheme('system-reboot'))
        self.resize(760, 480)
        self.process = None
        self.record = None
        layout = QVBoxLayout(self)
        self.status = QLabel('Consulte as entradas registradas no firmware. A consulta pede autorização administrativa.')
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.table = QTableWidget(0, 3)
        self.table.setAccessibleName('Entradas de inicialização UEFI')
        self.table.setHorizontalHeaderLabels(['Identificador', 'Entrada', 'Estado'])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table)
        form = QFormLayout()
        self.default = QComboBox()
        self.default.currentIndexChanged.connect(self.update_actions)
        form.addRow('Sistema &padrão', self.default)
        layout.addLayout(form)
        actions = QHBoxLayout()
        self.read_button = self.button(actions, 'view-refresh', 'Consultar firmware', lambda: self.submit())
        self.save_button = self.button(actions, 'document-save', 'Salvar padrão', lambda: self.submit('set-default'))
        self.restore_button = self.button(actions, 'edit-undo', 'Restaurar ordem anterior', lambda: self.submit('restore'))
        actions.addStretch()
        self.close_button = self.button(actions, 'window-close', 'Fechar', self.reject)
        layout.addLayout(actions)
        self.update_actions()

    def button(self, layout, icon, caption, callback):
        button = QPushButton(QIcon.fromTheme(icon), caption)
        button.clicked.connect(callback)
        button.setAutoDefault(False)
        layout.addWidget(button)
        return button

    def update_actions(self):
        ready = self.process is None
        change = bool(ready and self.record and self.record['available'] and not self.record['live'])
        self.read_button.setEnabled(ready)
        self.default.setEnabled(change)
        self.save_button.setEnabled(change and self.default.currentData() is not None
                                    and self.default.currentData() != self.record['order'][0])
        self.restore_button.setEnabled(change and self.record['can_restore'])
        self.close_button.setEnabled(ready)

    def submit(self, action=None):
        if self.process is not None:
            return
        request = None
        if action:
            request = dict(action=action, revision=self.record['revision'], id=self.default.currentData())
            message = ('Restaurar a ordem anterior registrada pelo Linux BR?' if action == 'restore' else
                       f"Colocar {self.default.currentText()} em primeiro na ordem de inicialização UEFI?")
            answer = QMessageBox.question(self, self.windowTitle(), message,
                                           QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                           QMessageBox.StandardButton.Cancel)
            if answer != QMessageBox.StandardButton.Yes:
                return
        self.status.setText('Aguardando autorização e resposta do firmware…')
        self.process = process = QProcess(self)
        arguments = ['/usr/bin/python3', '/usr/lib/linuxbr-boot/firmware_boot.py']
        if request is None:
            arguments.append('--status')
        else:
            def send():
                process.write(json.dumps(request).encode())
                process.closeWriteChannel()
            process.started.connect(send)
        process.finished.connect(lambda code, _: self.finished(process, code))
        process.errorOccurred.connect(lambda error: self.finished(process, -1)
                                      if error == QProcess.ProcessError.FailedToStart else None)
        self.update_actions()
        process.start('/usr/bin/pkexec', arguments)

    def show_record(self, result):
        self.record = result
        self.default.clear()
        self.table.setRowCount(len(result['entries']))
        for index, row in enumerate(result['entries']):
            identifier = row['id']
            states = []
            if not row['active']:
                states.append('Desativada')
            if identifier == result['current']:
                states.append('Em uso')
            if result['order'] and identifier == result['order'][0]:
                states.append('Primeira na ordem')
            if identifier == result['next']:
                states.append('Próximo boot')
            if row['windows']:
                states.append('Windows')
            for column, value in enumerate((identifier, row['name'], ' · '.join(states))):
                self.table.setItem(index, column, QTableWidgetItem(value))
            if row['selectable'] and identifier in result['order']:
                self.default.addItem(f"{row['name']} ({identifier})", identifier)
        if result['order']:
            self.default.setCurrentIndex(self.default.findData(result['order'][0]))
        windows = any(row['windows'] for row in result['entries'])
        message = 'Entrada do Windows encontrada no firmware.' if windows else 'Nenhuma entrada do Windows foi identificada no firmware.'
        if result['live']:
            message += ' Altere a ordem após concluir a instalação do sistema.'
        elif not result['available']:
            message += ' A ordem atual não pôde ser confirmada.'
        self.status.setText(message)

    def finished(self, process, code):
        if self.process is not process:
            return
        try:
            if code:
                error = bytes(process.readAllStandardError()).decode('utf-8', 'replace').strip()
                raise ValueError(error or 'Consulta cancelada ou não autorizada.')
            self.show_record(json.loads(bytes(process.readAllStandardOutput())))
        except (ValueError, KeyError, TypeError) as error:
            self.record = None
            self.status.setText(str(error))
        self.process = None
        process.deleteLater()
        self.update_actions()

    def reject(self):
        if self.process is None:
            super().reject()
