"""Choose installed programs for the document types in a Windows export."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QComboBox, QDialog, QDialogButtonBox, QHeaderView, QLabel, QMessageBox,
                             QTableWidget, QTableWidgetItem, QVBoxLayout)

from migration_associations import apply_choices, review


class AssociationReview(QDialog):
    def __init__(self, source, parent=None):
        super().__init__(parent)
        self.rows = review(source)
        if not self.rows:
            raise ValueError('O arquivo não contém associações de documentos reconhecidas neste computador.')
        self.setWindowTitle('Migrar programas padrão para documentos')
        self.resize(1040, 520)
        layout = QVBoxLayout(self)
        note = QLabel('Escolha um aplicativo instalado para cada grupo de arquivos que deseja alterar.')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.table = QTableWidget(len(self.rows), 5)
        self.table.setAccessibleName('Programas padrão importados do Windows')
        self.table.setHorizontalHeaderLabels(['Alterar', 'Arquivos', 'No Windows', 'Padrão atual', 'Novo programa'])
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        for index in range(5):
            self.table.horizontalHeader().setSectionResizeMode(index, QHeaderView.ResizeMode.Stretch if index >= 3 else QHeaderView.ResizeMode.ResizeToContents)
        layout.addWidget(self.table)
        self.choices = []
        for index, row in enumerate(self.rows):
            selected = QTableWidgetItem()
            selected.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable if row['options'] else Qt.ItemFlag.NoItemFlags)
            selected.setCheckState(Qt.CheckState.Unchecked)
            self.table.setItem(index, 0, selected)
            for column, text in enumerate((', '.join(row['extensions']), ', '.join(row['windows']), row['current_name']), 1):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                self.table.setItem(index, column, item)
            combo = QComboBox()
            combo.setAccessibleName('Novo programa para ' + ', '.join(row['extensions']))
            combo.addItem('Selecione um programa' if row['options'] else 'Nenhum programa compatível instalado', None)
            for identifier, name in row['options']:
                combo.addItem(name, identifier)
            if row['preferred'] is not None:
                combo.setCurrentIndex(combo.findData(row['preferred']))
            combo.setEnabled(bool(row['options']))
            combo.currentIndexChanged.connect(self.update_confirmation)
            self.table.setCellWidget(index, 4, combo)
            self.choices.append((row, selected, combo))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.rejected.connect(self.reject)
        self.save = buttons.addButton('Aplicar selecionados', QDialogButtonBox.ButtonRole.AcceptRole)
        self.save.clicked.connect(self.commit)
        layout.addWidget(buttons)
        self.table.itemChanged.connect(self.update_confirmation)
        self.update_confirmation()

    def selected(self):
        return [(row['mime'], combo.currentData(), row['current']) for row, check, combo in self.choices
                if check.checkState() == Qt.CheckState.Checked]

    def update_confirmation(self, *_):
        choices = self.selected()
        self.save.setEnabled(bool(choices) and all(new and new != current for _, new, current in choices))

    def commit(self):
        accepted, errors = apply_choices(self.selected())
        if errors:
            message = f'{len(accepted)} tipos de arquivo atualizados.\n' + '\n'.join(f'{mime} · {error}' for mime, error in errors)
            box = QMessageBox(QMessageBox.Icon.Warning, self.windowTitle(), message, QMessageBox.StandardButton.Ok, self)
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.exec()
        else:
            QMessageBox.information(self, self.windowTitle(), f'{len(accepted)} tipos de arquivo atualizados.')
        self.accept()
