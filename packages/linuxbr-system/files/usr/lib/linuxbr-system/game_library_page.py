"""Choose another registered library and review a verified move."""

from pathlib import Path

from PyQt6.QtCore import QLocale, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel,
                             QHBoxLayout, QInputDialog, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout)

from desktop_jobs import Query
import game_library as library
from windows_games import installed_games, libraries


class LibraryMove(QDialog):
    def __init__(self, game, parent=None):
        super().__init__(parent)
        self.game = game
        self.in_progress = None
        self.plans = None
        self.setWindowTitle('Mover jogos para outra unidade')
        self.setWindowIcon(QIcon.fromTheme('drive-harddisk'))
        self.resize(740, 510)
        layout = QVBoxLayout(self)
        self.note = QLabel(game['name'] + '\nFeche a Steam. Escolha uma biblioteca já adicionada em Configurações → Armazenamento, na Steam.')
        self.note.setTextFormat(Qt.TextFormat.PlainText)
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        form = QFormLayout()
        source = QLabel(game['library'])
        source.setTextFormat(Qt.TextFormat.PlainText)
        source.setWordWrap(True)
        form.addRow('Biblioteca atual', source)
        self.target = QComboBox()
        for path in libraries():
            if path != Path(game['library']):
                self.target.addItem(str(path), str(path))
        form.addRow('&Biblioteca de destino', self.target)
        self.all = QCheckBox('Mover &todos os títulos desta biblioteca')
        form.addRow(self.all)
        layout.addLayout(form)
        row = QHBoxLayout()
        self.review = QPushButton(QIcon.fromTheme('document-preview'), 'Conferir espaço e conteúdo')
        self.review.clicked.connect(self.check_move)
        row.addWidget(self.review)
        self.commit = QPushButton(QIcon.fromTheme('go-next'), 'Copiar, conferir e mover…')
        self.commit.clicked.connect(self.confirm)
        row.addWidget(self.commit)
        row.addStretch()
        layout.addLayout(row)
        self.preview = QPlainTextEdit()
        self.preview.setReadOnly(True)
        self.preview.setAccessibleName('Prévia da movimentação da biblioteca')
        layout.addWidget(self.preview, 1)
        self.status = QLabel('Adicione outra biblioteca na Steam e volte a esta tela.' if not self.target.count() else '')
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.target.currentIndexChanged.connect(self.invalidate)
        self.all.toggled.connect(self.invalidate)
        self.ready()

    def ready(self):
        idle = self.in_progress is None
        self.review.setEnabled(idle and bool(self.target.count()))
        self.commit.setEnabled(idle and bool(self.plans))
        for control in (self.target, self.all, self.buttons):
            control.setEnabled(idle)

    def invalidate(self, *_):
        self.plans = None
        self.preview.clear()
        self.ready()

    def run(self, status, callback, done):
        self.status.setText(status)
        self.in_progress = Query(callback, self)
        self.in_progress.result.connect(done)
        self.in_progress.failed.connect(self.status.setText)
        self.in_progress.finished.connect(self.finished)
        self.ready()
        self.in_progress.start()

    def check_move(self):
        destination = self.target.currentData()
        multiple = self.all.isChecked()
        self.invalidate()
        def prepare():
            games = [row for row in installed_games() if row['library'] == self.game['library']] if multiple else [self.game]
            plans = [library.plan(game, destination) for game in games]
            if not plans:
                raise ValueError('Nenhum jogo disponível nesta biblioteca.')
            if sum(row['bytes'] for row in plans) + 64 * 1024**2 > plans[0]['free']:
                raise ValueError('O espaço livre no destino não comporta todos os jogos selecionados.')
            return plans
        self.run('Conferindo bibliotecas e o espaço necessário…', prepare, self.checked)

    def checked(self, plans):
        self.plans = plans
        locale = QLocale()
        rows = [f"{row['title']} · {locale.formattedDataSize(row['bytes'])}" for row in plans]
        rows.append('')
        rows.append('Espaço necessário · ' + locale.formattedDataSize(sum(row['bytes'] for row in plans)))
        rows.append('Espaço livre · ' + locale.formattedDataSize(plans[0]['free']))
        self.preview.setPlainText('\n'.join(rows))
        self.status.setText('A Steam usará o destino após a conferência do conteúdo. Os arquivos anteriores permanecem disponíveis na origem.')

    def confirm(self):
        if QMessageBox.question(self, self.windowTitle(),
                f'Copiar e verificar {len(self.plans)} jogos e mudar a biblioteca de abertura?',
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        plans, self.plans = self.plans, None
        def move():
            result = []
            for row in plans:
                try:
                    changed = library.migrate(row)
                except (OSError, ValueError) as error:
                    result.append(row['title'] + ' · ' + str(error))
                else:
                    result.append(row['title'] + ' · biblioteca ativa em ' + changed['target'])
            return result
        self.run('Copiando e verificando os arquivos. Aguarde antes de abrir a Steam novamente…', move, self.moved)

    def moved(self, result):
        self.preview.setPlainText('\n'.join(result))
        self.status.setText('Confira as bibliotecas de cada jogo na Steam.')

    def finished(self):
        self.in_progress.deleteLater()
        self.in_progress = None
        self.ready()

    def reject(self):
        if self.in_progress is None:
            super().reject()


def recover(parent):
    moves = library.pending_moves()
    if not moves:
        QMessageBox.information(parent, 'Movimentações pendentes', 'Nenhuma movimentação pendente.')
        return
    app, accepted = QInputDialog.getItem(parent, 'Movimentações pendentes', 'Identificador Steam', moves, editable=False)
    if accepted:
        try:
            status = library.recover_pending(app)
        except (OSError, ValueError) as error:
            QMessageBox.warning(parent, 'Movimentações pendentes', str(error))
        else:
            QMessageBox.information(parent, 'Movimentações pendentes', status)
