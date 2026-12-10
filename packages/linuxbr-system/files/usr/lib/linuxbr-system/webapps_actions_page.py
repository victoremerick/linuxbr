"""Review the site's declared actions before adding them to its menu."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QDialog, QDialogButtonBox, QLabel, QListWidget, QListWidgetItem,
                             QPushButton, QVBoxLayout)

from desktop_jobs import Query
import webapps_actions as actions
import webapps_backend as backend


class ActionPreferences(QDialog):
    def __init__(self, identifier, parent=None):
        super().__init__(parent)
        self.identifier = identifier
        item = backend.read_record(identifier)
        self.checked = {row['id'] for row in actions.saved(item)}
        self.job = None
        self.setWindowTitle('Ações do aplicativo no menu Iniciar')
        self.resize(660, 470)
        layout = QVBoxLayout(self)
        note = QLabel('Escolha as ações do site que devem aparecer no menu de contexto deste aplicativo.')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.list = QListWidget()
        self.list.setAccessibleName('Ações do manifesto do aplicativo')
        layout.addWidget(self.list, 1)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.refresh = QPushButton('Consultar manifesto do site')
        self.refresh.clicked.connect(self.load)
        layout.addWidget(self.refresh)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.save)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        self.show_actions(actions.saved(item))

    def show_actions(self, rows):
        self.list.clear()
        for row in rows:
            item = QListWidgetItem(row['name'])
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if row['id'] in self.checked else Qt.CheckState.Unchecked)
            item.setToolTip(row['url'])
            item.setData(Qt.ItemDataRole.UserRole, row)
            self.list.addItem(item)
        self.status.setText(f'{len(rows)} ações disponíveis.' if rows else 'Consulte o manifesto para carregar ações disponíveis.')

    def load(self):
        if self.job is not None:
            return
        self.status.setText('Consultando o manifesto público do site…')
        self.refresh.setEnabled(False)
        self.buttons.setEnabled(False)
        self.job = Query(lambda: actions.discover(self.identifier), self)
        self.job.result.connect(self.show_actions)
        self.job.failed.connect(self.status.setText)
        self.job.finished.connect(self.finished)
        self.job.start()

    def finished(self):
        self.job.deleteLater()
        self.job = None
        self.refresh.setEnabled(True)
        self.buttons.setEnabled(True)

    def save(self):
        rows = [item.data(Qt.ItemDataRole.UserRole) for index in range(self.list.count())
                if (item := self.list.item(index)).checkState() == Qt.CheckState.Checked]
        try:
            actions.approve(self.identifier, rows)
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
            return
        self.accept()

    def reject(self):
        if self.job is None:
            super().reject()
