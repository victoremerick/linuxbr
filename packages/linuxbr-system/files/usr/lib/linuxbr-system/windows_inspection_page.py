"""Show file and signature metadata independently of the Wine runner."""

from pathlib import Path

from PyQt6.QtCore import QLocale, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QDialog, QDialogButtonBox, QFormLayout, QLabel,
                             QPlainTextEdit, QVBoxLayout, QWidget)

from desktop_jobs import Query
from windows_inspection import inspect_installer


class InstallerInspection(QDialog):
    def __init__(self, filename, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Inspecionar instalador Windows')
        self.setWindowIcon(QIcon.fromTheme('document-preview'))
        self.resize(720, 510)
        layout = QVBoxLayout(self)
        self.status = QLabel('Lendo o instalador e calculando o SHA-256…')
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        details = QWidget()
        form = QFormLayout(details)
        form.setContentsMargins(0, 0, 0, 0)
        self.rows = {}
        for key, title in (('path', 'Arquivo'), ('name', 'Produto'), ('format', 'Formato'), ('size', 'Tamanho'),
                           ('architecture', 'Arquitetura'), ('version', 'Versão'), ('publisher', 'Fabricante declarado'),
                           ('signature', 'Assinatura incorporada'), ('sha256', 'SHA-256')):
            value = QLabel('—')
            value.setTextFormat(Qt.TextFormat.PlainText)
            value.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            value.setWordWrap(True)
            form.addRow(title, value)
            self.rows[key] = value
        layout.addWidget(details)
        self.certificates = QPlainTextEdit()
        self.certificates.setReadOnly(True)
        self.certificates.setAccessibleName('Certificados incluídos na assinatura')
        self.certificates.setPlaceholderText('Certificados incluídos na assinatura')
        layout.addWidget(self.certificates, 1)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.buttons.rejected.connect(self.reject)
        self.buttons.setEnabled(False)
        layout.addWidget(self.buttons)
        self.job = Query(lambda: inspect_installer(filename), self)
        self.job.result.connect(self.show_details)
        self.job.failed.connect(self.status.setText)
        self.job.finished.connect(self.complete)
        self.job.start()

    def show_details(self, record):
        record['size'] = QLocale().formattedDataSize(record['size'])
        self.rows['path'].setToolTip(record['path'])
        record['path'] = Path(record['path']).name
        for key, value in self.rows.items():
            value.setText(record.get(key) or 'Indisponível')
        self.certificates.setPlainText('\n'.join(record['certificates']))
        self.status.setText('Inspeção concluída. Compare o SHA-256 com o valor informado pelo fornecedor.')

    def complete(self):
        self.job.deleteLater()
        self.job = None
        self.buttons.setEnabled(True)

    def reject(self):
        if self.job is None:
            super().reject()

    def closeEvent(self, event):
        if self.job is not None:
            event.ignore()
        else:
            super().closeEvent(event)
