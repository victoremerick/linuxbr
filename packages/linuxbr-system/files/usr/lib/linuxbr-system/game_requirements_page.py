"""Inspect supplier disclosures for the selected Steam game."""

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QIcon
from PyQt6.QtWidgets import (QDialog, QDialogButtonBox, QLabel, QPlainTextEdit,
                             QPushButton, QVBoxLayout)

from desktop_jobs import Query
from game_requirements import current_disclosures, listed


class GameRequirements(QDialog):
    def __init__(self, game, parent=None):
        super().__init__(parent)
        self.game = game['id']
        self.job = None
        data = listed(self.game)
        self.setWindowTitle('Requisitos, DRM e antitrapaça')
        self.resize(710, 470)
        layout = QVBoxLayout(self)
        for value in (game['name'], data['evidence'],
                      ('DRM e conta · ' + data['drm']) if data.get('drm') else '',
                      ('Antitrapaça · ' + data['anticheat']) if data.get('anticheat') else '',
                      ('Verificado em ' + data['date']) if data.get('date') else ''):
            if value:
                row = QLabel(value)
                row.setTextFormat(Qt.TextFormat.PlainText)
                row.setWordWrap(True)
                layout.addWidget(row)
        self.report = QPlainTextEdit()
        self.report.setReadOnly(True)
        self.report.setAccessibleName('Condições publicadas na ficha do jogo')
        self.report.setPlaceholderText('Consulte a ficha da Steam para verificar as condições publicadas no momento.')
        layout.addWidget(self.report, 1)
        self.check = QPushButton(QIcon.fromTheme('view-refresh'), 'Consultar ficha Steam')
        self.check.clicked.connect(self.update_disclosure)
        layout.addWidget(self.check)
        see = QPushButton(QIcon.fromTheme('internet-web-browser'), 'Abrir página do jogo na Steam')
        see.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(data['steam'])))
        layout.addWidget(see)
        if data.get('source') and data['source'] != data['steam']:
            provider = QPushButton('Abrir informação do fornecedor')
            provider.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(data['source'])))
            layout.addWidget(provider)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)

    def update_disclosure(self):
        if self.job is not None:
            return
        self.report.setPlainText('Consultando a página pública do jogo…')
        self.check.setEnabled(False)
        self.job = Query(lambda: current_disclosures(self.game), self)
        self.job.result.connect(self.present_data)
        self.job.failed.connect(self.report.setPlainText)
        self.job.finished.connect(self.finished)
        self.job.start()

    def present_data(self, values):
        self.report.setPlainText('\n'.join(values) if values else
                                 'A consulta automática não encontrou avisos explícitos. Confira os requisitos e os termos na página da Steam.')

    def finished(self):
        self.job.deleteLater()
        self.job = None
        self.check.setEnabled(True)

    def reject(self):
        if self.job is None:
            super().reject()
