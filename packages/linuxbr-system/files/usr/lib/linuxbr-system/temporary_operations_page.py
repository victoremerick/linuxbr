#!/usr/bin/python3
"""Review and redeem a single authorization for the current account."""

from datetime import datetime
import json
import os
import pwd
import subprocess

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QApplication, QDialog, QDialogButtonBox, QLabel, QListWidget, QListWidgetItem,
    QMessageBox, QPushButton, QVBoxLayout,
)

from desktop_jobs import Command, Query
from desktop_theme import initialize
from update_waves import read_config


BACKEND = ['/usr/bin/pkexec', '/usr/lib/linuxbr-system/temporary_operation.py']


def get_grants():
    result = subprocess.run([*BACKEND, 'list'], capture_output=True, check=False, text=True, timeout=20)
    if result.returncode:
        raise ValueError(result.stderr.strip() or 'Não foi possível consultar as autorizações da organização.')
    return json.loads(result.stdout)['grants']


class TemporaryOperations(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Autorizações temporárias')
        self.setWindowIcon(QIcon.fromTheme('appointment-soon'))
        self.resize(605, 395)
        layout = QVBoxLayout(self)
        account = pwd.getpwuid(os.getuid())
        try:
            device = (read_config() or {}).get('device', 'Cadastro pendente')
        except (OSError, ValueError):
            device = 'Cadastro indisponível'
        identity = QLabel(f'{device} · {account.pw_name} · UID {account.pw_uid}', self)
        identity.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        identity.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(identity)
        self.status = QLabel(self)
        self.status.setWordWrap(True)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.status)
        self.items = QListWidget(self)
        self.items.currentItemChanged.connect(self.selected)
        layout.addWidget(self.items, 1)
        self.details = QLabel(self)
        self.details.setWordWrap(True)
        self.details.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.details)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        buttons.rejected.connect(self.reject)
        self.refresh_button = QPushButton('Atualizar', self)
        self.run_button = QPushButton('Executar operação', self)
        buttons.addButton(self.refresh_button, QDialogButtonBox.ButtonRole.ActionRole)
        buttons.addButton(self.run_button, QDialogButtonBox.ButtonRole.ActionRole)
        layout.addWidget(buttons)
        self.refresh_button.clicked.connect(self.refresh)
        self.run_button.clicked.connect(self.run)
        self.refresh()

    def refresh(self):
        self.refresh_button.setEnabled(False)
        self.run_button.setEnabled(False)
        self.items.clear()
        self.status.setText('Consultando autorizações assinadas da organização…')
        self.query = Query(get_grants, self)
        self.query.result.connect(self.populate)
        self.query.failed.connect(self.failure)
        self.query.finished.connect(lambda: self.refresh_button.setEnabled(True))
        self.query.start()

    def populate(self, grants):
        self.status.setText('Escolha uma autorização disponível.' if grants else 'Nenhuma autorização em vigor para esta conta.')
        for grant in grants:
            item = QListWidgetItem(grant['label'])
            item.setData(Qt.ItemDataRole.UserRole, grant)
            self.items.addItem(item)

    def failure(self, message):
        self.status.setText(message)

    def selected(self, item, *_):
        self.run_button.setEnabled(item is not None)
        if item is None:
            self.details.clear()
            return
        data = item.data(Qt.ItemDataRole.UserRole)
        deadline = datetime.fromisoformat(data['expires']).astimezone().strftime('%d/%m às %H:%M')
        self.details.setText(f'{data["operator"]} · Até {deadline}\n{data["reason"]}')

    def run(self):
        item = self.items.currentItem()
        if item is None:
            return
        grant = item.data(Qt.ItemDataRole.UserRole)
        if QMessageBox.question(self, 'Usar esta autorização?', grant['label'],
                                defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.command = Command(grant['label'], [*BACKEND, 'run', grant['id']], self,
                               success_message='A operação aprovada foi concluída.')
        self.command.setModal(True)
        self.command.completed.connect(lambda *_: self.refresh())

    def reject(self):
        if self.query.isRunning():
            return
        super().reject()


if __name__ == '__main__':
    app = QApplication([])
    initialize()
    page = TemporaryOperations()
    page.show()
    raise SystemExit(app.exec())
