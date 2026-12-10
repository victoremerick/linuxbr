#!/usr/bin/python3
"""Manage locally saved copies of network folders."""
import argparse
from datetime import datetime
from pathlib import PurePosixPath
import sys
from urllib.parse import unquote, urlsplit

from PyQt6.QtCore import QThread, QTimer, QUrl, Qt, pyqtSignal
from PyQt6.QtGui import QDesktopServices, QIcon
from PyQt6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QInputDialog, QLabel, QMessageBox, QProgressBar,
    QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout,
)

from smb_offline import OfflineFolders, source_url


class CopyThread(QThread):
    completed = pyqtSignal(object)
    failed = pyqtSignal(str)

    def __init__(self, store, url, parent):
        super().__init__(parent)
        self.store = store
        self.url = url

    def run(self):
        try:
            self.completed.emit(self.store.refresh(self.url))
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.failed.emit(str(error))


class Window(QDialog):
    def __init__(self, store=None):
        super().__init__()
        self.setWindowTitle('Pastas de rede offline')
        self.setWindowIcon(QIcon.fromTheme('folder-sync'))
        self.resize(790, 450)
        self.store = store if store is not None else OfflineFolders()
        self.job = None
        self.entries = []
        layout = QVBoxLayout(self)
        description = QLabel('Guarde pastas de rede para leitura. Atualize as cópias quando estiver conectado ao compartilhamento.')
        description.setWordWrap(True)
        layout.addWidget(description)
        self.table = QTableWidget(0, 3)
        self.table.setAccessibleName('Pastas de rede salvas para leitura')
        self.table.setHorizontalHeaderLabels(['Pasta de rede', 'Última atualização', 'Arquivos'])
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.setColumnWidth(0, 290)
        self.table.setColumnWidth(1, 180)
        self.table.itemSelectionChanged.connect(self.update_actions)
        self.table.itemDoubleClicked.connect(self.open_copy)
        layout.addWidget(self.table)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.setAccessibleName('Atualização da cópia em andamento')
        self.progress.hide()
        layout.addWidget(self.progress)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        actions = QHBoxLayout()
        self.add_button = QPushButton(QIcon.fromTheme('folder-new'), 'Adicionar pasta…')
        self.open_button = QPushButton(QIcon.fromTheme('document-open'), 'Abrir cópia')
        self.update_button = QPushButton(QIcon.fromTheme('view-refresh'), 'Atualizar cópia')
        self.forget_button = QPushButton(QIcon.fromTheme('edit-delete'), 'Remover cópia…')
        for button, action in ((self.add_button, self.add), (self.open_button, self.open_copy),
                               (self.update_button, self.update_copy), (self.forget_button, self.forget)):
            button.clicked.connect(action)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.load()

    def load(self, preferred=''):
        self.entries = self.store.entries()
        self.table.setRowCount(len(self.entries))
        chooser = 0
        for index, row in enumerate(self.entries):
            url = urlsplit(row['url'])
            leaf = PurePosixPath(unquote(url.path)).name
            caption = f'{leaf} · {url.hostname}'
            stamp = datetime.fromisoformat(row['updated']).astimezone().strftime('%d/%m/%Y às %H:%M')
            for column, value in enumerate((caption, stamp, str(row['files']))):
                cell = QTableWidgetItem(value)
                cell.setToolTip(row['url'])
                self.table.setItem(index, column, cell)
            if row['url'] == preferred:
                chooser = index
        if self.entries:
            self.table.selectRow(chooser)
        self.status.setText('Selecione a cópia que deseja abrir ou atualizar.' if self.entries
                            else 'Nenhuma pasta disponível offline. Adicione um endereço SMB.')
        self.update_actions()

    def selected(self):
        index = self.table.currentRow()
        return self.entries[index] if 0 <= index < len(self.entries) else None

    def update_actions(self):
        available = self.job is None
        self.add_button.setEnabled(available)
        self.open_button.setEnabled(self.selected() is not None)
        for button in (self.update_button, self.forget_button):
            button.setEnabled(available and self.selected() is not None)

    def add(self):
        url, confirmed = QInputDialog.getText(self, 'Guardar pasta offline', 'Endereço da pasta de rede',
                                               text='smb://')
        if confirmed:
            self.offer(url)

    def offer(self, value):
        try:
            url = source_url(value)
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            return
        existing = next((index for index, row in enumerate(self.entries) if row['url'] == url), None)
        if existing is not None:
            self.table.selectRow(existing)
            self.status.setText('Esta pasta já tem uma cópia. Você pode abri-la ou atualizá-la.')
            return
        notice = QMessageBox(self)
        notice.setWindowTitle('Guardar pasta offline')
        notice.setIcon(QMessageBox.Icon.Question)
        notice.setTextFormat(Qt.TextFormat.PlainText)
        notice.setText('Guardar uma cópia somente para leitura de\n' + url + '?')
        notice.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
        notice.button(QMessageBox.StandardButton.Yes).setText('Guardar cópia')
        notice.button(QMessageBox.StandardButton.Cancel).setText('Cancelar')
        if notice.exec() == QMessageBox.StandardButton.Yes:
            self.start(url)

    def start(self, source):
        if self.job is not None:
            return
        job = CopyThread(self.store, source, self)
        self.job = job
        job.completed.connect(self.copied)
        job.failed.connect(self.status.setText)
        job.finished.connect(self.finished)
        job.finished.connect(job.deleteLater)
        self.progress.show()
        self.status.setText('Copiando arquivos. Informe os dados de acesso na janela do Explorador, se solicitados.')
        self.update_actions()
        job.start()

    def copied(self, row):
        self.load(row['url'])
        self.status.setText(f"Cópia atualizada · {row['files']} arquivos disponíveis para leitura.")

    def finished(self):
        self.job = None
        self.progress.hide()
        self.update_actions()

    def open_copy(self):
        row = self.selected()
        if row and not QDesktopServices.openUrl(QUrl.fromLocalFile(str(row['path']))):
            self.status.setText('Não foi possível abrir a cópia no Explorador.')

    def update_copy(self):
        if row := self.selected():
            self.start(row['url'])

    def forget(self):
        row = self.selected()
        if row and QMessageBox.question(self, 'Remover cópia offline',
                'Remover os arquivos salvos neste computador?') == QMessageBox.StandardButton.Yes:
            try:
                self.store.forget(row['url'])
                self.load()
            except (OSError, ValueError) as error:
                self.status.setText(str(error))

    def reject(self):
        if self.job is None:
            super().reject()
        else:
            self.status.setText('Aguarde a atualização terminar ou minimize esta janela.')

    def closeEvent(self, event):
        if self.job is None:
            super().closeEvent(event)
        else:
            event.ignore()
            self.status.setText('Aguarde a atualização terminar ou minimize esta janela.')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--pasta')
    args = parser.parse_args()
    app = QApplication(sys.argv)
    app.setDesktopFileName('linuxbr-smb-offline')
    window = Window()
    window.show()
    if args.pasta:
        QTimer.singleShot(0, lambda: window.offer(args.pasta))
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
