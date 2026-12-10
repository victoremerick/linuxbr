"""Review save folders and restore a selected game's progress."""

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QFileDialog, QHBoxLayout,
                             QLabel, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
                             QVBoxLayout)

from desktop_jobs import Query
import game_saves
from migration_backend import transfer


class GameSaves(QDialog):
    def __init__(self, game, parent=None):
        super().__init__(parent)
        self.game = game
        self.job = None
        self.after_job = None
        self.setWindowTitle('Salvamentos do jogo')
        self.setWindowIcon(QIcon.fromTheme('document-save'))
        self.resize(735, 470)
        layout = QVBoxLayout(self)
        description = QLabel(game['name'] + '\nSelecione as pastas de progresso que deseja proteger. Feche este jogo antes de copiar ou restaurar os salvamentos.')
        description.setTextFormat(Qt.TextFormat.PlainText)
        description.setWordWrap(True)
        layout.addWidget(description)
        self.sources = QListWidget()
        self.sources.setAccessibleName('Pastas de progresso do jogo')
        for path, label in game_saves.locations(game):
            self.add_source(path, label)
        layout.addWidget(self.sources, 1)
        row = QHBoxLayout()
        self.add = QPushButton(QIcon.fromTheme('folder-new'), 'Adicionar pasta…')
        self.add.clicked.connect(self.browse_saves)
        row.addWidget(self.add)
        self.create = QPushButton(QIcon.fromTheme('document-save'), 'Criar cópia…')
        self.create.clicked.connect(self.create_backup)
        row.addWidget(self.create)
        self.restore = QPushButton(QIcon.fromTheme('document-revert'), 'Restaurar salvamentos…')
        self.restore.clicked.connect(self.choose_backup)
        row.addWidget(self.restore)
        row.addStretch()
        layout.addLayout(row)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status.setWordWrap(True)
        self.status.setText('Revise as pastas encontradas.' if self.sources.count() else 'Selecione manualmente a pasta onde o jogo guarda seu progresso.')
        layout.addWidget(self.status)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.sources.itemChanged.connect(self.update_actions)
        self.update_actions()

    def add_source(self, path, label):
        item = QListWidgetItem(f'{label} · {path}')
        item.setData(Qt.ItemDataRole.UserRole, str(path))
        item.setToolTip(str(path))
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Checked)
        self.sources.addItem(item)

    def selected(self):
        return [item.data(Qt.ItemDataRole.UserRole) for i in range(self.sources.count())
                if (item := self.sources.item(i)).checkState() == Qt.CheckState.Checked]

    def update_actions(self, *_):
        ready = self.job is None
        for widget in (self.sources, self.add, self.restore, self.buttons):
            widget.setEnabled(ready)
        self.create.setEnabled(ready and bool(self.selected()))

    def browse_saves(self):
        target = QFileDialog.getExistingDirectory(self, 'Adicionar pasta de salvamentos', str(Path.home()))
        if target and all(self.sources.item(i).data(Qt.ItemDataRole.UserRole) != target for i in range(self.sources.count())):
            self.add_source(Path(target), 'Pasta escolhida')
            self.update_actions()

    def launch(self, title, callback, done):
        self.status.setText(title)
        self.job = Query(callback, self)
        self.job.result.connect(lambda result: self.store_result(done, result))
        self.job.failed.connect(self.status.setText)
        self.job.finished.connect(self.finished)
        self.update_actions()
        self.job.start()

    def store_result(self, done, result):
        self.after_job = done, result

    def create_backup(self):
        destination = QFileDialog.getExistingDirectory(self, 'Escolher onde salvar a cópia', str(Path.home()))
        if destination:
            source = self.selected()
            self.launch('Copiando e conferindo o progresso do jogo…',
                        lambda: game_saves.backup(self.game, source, destination),
                        lambda result: self.status.setText(f'Cópia conferida e salva em {result}.'))

    def choose_backup(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Selecionar manifesto da cópia de progresso', str(Path.home()),
                                             'Progresso Linux BR (progresso-linuxbr.json)')
        if not path:
            return
        try:
            entries = game_saves.read_backup(path, self.game['id'])
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Escolher uma pasta da cópia')
        layout = QVBoxLayout(dialog)
        selected = QComboBox()
        selected.setAccessibleName('Pasta da cópia de progresso')
        for item in entries:
            selected.addItem(item['label'], item)
        layout.addWidget(selected)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        entry = selected.currentData()
        candidate = next((str(path) for path, _ in game_saves.locations(self.game)
                          if str(path) == entry.get('path')), str(Path.home()))
        target = QFileDialog.getExistingDirectory(self, 'Escolher a pasta de salvamentos de destino', candidate)
        if target:
            self.launch('Conferindo o conteúdo da cópia e os conflitos…',
                        lambda: game_saves.restore_plan(entry, target), self.confirm_restore)

    def confirm_restore(self, plan):
        dialog = QDialog(self)
        dialog.setWindowTitle('Revisar restauração de progresso')
        layout = QVBoxLayout(dialog)
        target = str(Path(plan['destination']) / plan['sources'][0]['label'])
        info = QLabel(f"Destino · {target}\n{len(plan['files'])} arquivos conferidos · {plan['conflicts']} nomes em conflito")
        info.setTextFormat(Qt.TextFormat.PlainText)
        info.setWordWrap(True)
        layout.addWidget(info)
        policy = QComboBox()
        policy.setAccessibleName('O que fazer quando houver um arquivo com o mesmo nome')
        policy.addItem('Guardar os arquivos restaurados com nomes diferentes', 'keep')
        policy.addItem('Restaurar os nomes originais e guardar versões anteriores', 'replace')
        policy.addItem('Manter os arquivos atuais com o mesmo nome', 'skip')
        layout.addWidget(policy)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        run = buttons.addButton('Restaurar progresso', QDialogButtonBox.ButtonRole.AcceptRole)
        run.setEnabled(plan['enough_space'])
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            selected_policy = policy.currentData()
            self.launch('Restaurando os salvamentos escolhidos…', lambda: transfer(plan, selected_policy), self.restored)
        else:
            self.status.setText('Restauração cancelada antes da cópia.')

    def finished(self):
        self.job.deleteLater()
        self.job = None
        self.update_actions()
        pending, self.after_job = self.after_job, None
        if pending is not None:
            done, result = pending
            done(result)

    def restored(self, result):
        self.status.setText(f"{len(result['copied'])} arquivos copiados · {len(result['already_verified'])} já conferidos · "
                            f"{len(result['skipped'])} ignorados · {len(result['errors'])} erros.")
        if result['errors']:
            self.status.setText(self.status.text() + '\n' + result['errors'][0]['error'])

    def reject(self):
        if self.job is None:
            super().reject()
