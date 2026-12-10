"""Review contacts and calendar events before creating a compatible collection."""

from pathlib import Path

from PyQt6.QtCore import Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QIcon
from PyQt6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QHeaderView, QHBoxLayout, QLabel,
                             QMessageBox, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

from migration_collections import review, save_new


class CollectionReview(QDialog):
    def __init__(self, source, parent=None):
        super().__init__(parent)
        self.source = Path(source)
        self.kind = self.source.suffix.lower()
        self.title_base = 'Contatos' if self.kind == '.vcf' else 'Calendário'
        self.pattern = f'{self.title_base} (*{self.kind})'
        self.setWindowTitle('Importar ' + self.title_base.lower())
        self.resize(850, 490)
        layout = QVBoxLayout(self)
        self.target_label = QLabel('Destino · nova coleção')
        self.target_label.setTextFormat(Qt.TextFormat.PlainText)
        self.target_label.setWordWrap(True)
        layout.addWidget(self.target_label)
        row = QHBoxLayout()
        compare = QPushButton(QIcon.fromTheme('document-open'), 'Usar coleção existente como destino…')
        compare.clicked.connect(self.choose_target)
        row.addWidget(compare)
        self.clear = QPushButton('Usar nova coleção')
        self.clear.clicked.connect(lambda: self.refresh(None))
        row.addWidget(self.clear)
        row.addStretch()
        layout.addLayout(row)
        self.table = QTableWidget(0, 4)
        self.table.setAccessibleName('Itens da coleção para importar')
        self.table.setHorizontalHeaderLabels(['Importar', self.title_base, 'Informação', 'Situação'])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        for column in (1, 2, 3):
            self.table.horizontalHeader().setSectionResizeMode(column, QHeaderView.ResizeMode.Stretch)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        layout.addWidget(self.table)
        note = QLabel('A coleção resultante é salva em um novo arquivo. Você pode abri-la no aplicativo de contatos ou calendário.')
        note.setWordWrap(True)
        layout.addWidget(note)
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        controls.rejected.connect(self.reject)
        self.commit_button = controls.addButton('Salvar coleção…', QDialogButtonBox.ButtonRole.AcceptRole)
        self.commit_button.clicked.connect(self.commit)
        layout.addWidget(controls)
        self.table.itemChanged.connect(self.recount)
        self.refresh(None)

    def choose_target(self):
        target, _ = QFileDialog.getOpenFileName(self, 'Escolher coleção existente', str(Path.home()), self.pattern)
        if target:
            try:
                self.refresh(Path(target))
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, self.windowTitle(), str(error))

    def refresh(self, target):
        self.plan = review(self.source, target)
        self.clear.setEnabled(target is not None)
        self.target_label.setText('Destino · ' + target.name if target else 'Destino · nova coleção')
        self.target_label.setToolTip(str(target or ''))
        self.table.blockSignals(True)
        self.table.setRowCount(len(self.plan['rows']))
        for index, row in enumerate(self.plan['rows']):
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable if not row['existing'] else Qt.ItemFlag.NoItemFlags)
            check.setCheckState(Qt.CheckState.Unchecked if row['duplicate'] else Qt.CheckState.Checked)
            self.table.setItem(index, 0, check)
            status = 'Já existe no destino' if row['existing'] else 'Duplicado na origem' if row['duplicate'] else 'Disponível para importar'
            for column, text in enumerate((row['title'], row['detail'], status), 1):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(index, column, item)
        self.table.blockSignals(False)
        self.recount()

    def selected(self):
        return [index for index in range(self.table.rowCount())
                if self.table.item(index, 0).checkState() == Qt.CheckState.Checked]

    def recount(self, *_):
        self.commit_button.setEnabled(bool(self.selected()))

    def commit(self):
        proposed = Path.home() / ('contatos-importados.vcf' if self.kind == '.vcf' else 'calendario-importado.ics')
        path, _ = QFileDialog.getSaveFileName(self, 'Salvar coleção para importar', str(proposed), self.pattern)
        if not path:
            return
        if not Path(path).suffix:
            path += self.kind
        try:
            result = save_new(path, self.plan, self.selected())
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, self.windowTitle(), str(error))
            return
        dialog = QMessageBox(QMessageBox.Icon.Information, self.windowTitle(), 'Coleção salva.',
                             QMessageBox.StandardButton.Close, self)
        open_button = dialog.addButton('Abrir coleção', QMessageBox.ButtonRole.ActionRole)
        dialog.exec()
        if dialog.clickedButton() == open_button:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(result.absolute())))
        self.accept()
