"""Library actions for portable apps and preference migration."""
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QLabel, QLineEdit, QListWidget,
    QListWidgetItem, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from desktop_jobs import Query
from store_appimages import AppImages
from store_backend import NATIVE_PACKAGES
import store_migration
import store_offline
import store_products


class LibraryUI:
    def setup_library(self, action_layout):
        self.appimages = AppImages(self.activity)
        self.library_actions = QPushButton(QIcon.fromTheme('folder-open'), 'Gerenciar biblioteca')
        menu = QMenu(self.library_actions)
        menu.addAction('Registrar AppImage…', lambda: self.register_appimage())
        menu.addAction('Preparar aplicativos para uso offline…', self.export_offline_kit)
        menu.addAction('Conferir conjunto offline…', self.verify_offline_kit)
        self.library_actions.setMenu(menu)
        action_layout.addWidget(self.library_actions)
        self.library_actions.hide()
        self.manage_appimage = QPushButton(QIcon.fromTheme('configure'), 'Gerenciar AppImage')
        menu = QMenu(self.manage_appimage)
        menu.addAction('Trocar cópia selecionada…', self.replace_appimage)
        menu.addAction('Remover da biblioteca e do menu…', self.forget_appimage)
        self.manage_appimage.setMenu(menu)
        self.detail_layout.insertWidget(self.detail_layout.count() - 1, self.manage_appimage)
        self.migrate = QPushButton(QIcon.fromTheme('document-import'), 'Migrar preferências do VLC…')
        self.migrate.clicked.connect(self.migrate_vlc)
        self.detail_layout.insertWidget(self.detail_layout.count() - 1, self.migrate)

    def library_task(self, caption, callback, result):
        job = Query(callback, self)
        self.queries.add(job)
        progress = QDialog(self)
        progress.setWindowTitle(caption)
        progress.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
        body = QVBoxLayout(progress)
        body.addWidget(QLabel('Aguarde enquanto a Loja confere os arquivos.'))
        progress.setModal(True)
        progress.show()
        job.result.connect(lambda value: (progress.accept(), result(value)))
        job.failed.connect(lambda error: (progress.accept(), QMessageBox.warning(self, caption, error)))
        job.finished.connect(lambda: self.queries.discard(job))
        job.finished.connect(job.deleteLater)
        job.start()

    def export_offline_kit(self):
        item = self.selected() or {}
        chosen = item.get('repository_package') or NATIVE_PACKAGES.get(item.get('id'))
        dialog = QDialog(self)
        dialog.setWindowTitle('Preparar aplicativos para uso offline')
        dialog.resize(520, 440)
        layout = QVBoxLayout(dialog)
        message = QLabel('Selecione os aplicativos que deseja levar. A Loja confere os pacotes e as dependências do Debian main.')
        message.setWordWrap(True)
        layout.addWidget(message)
        options = QListWidget()
        options.setSelectionMode(QListWidget.SelectionMode.MultiSelection)
        options.setAccessibleName('Aplicativos Debian para uso offline')
        layout.addWidget(options)
        candidates = {NATIVE_PACKAGES[entry['id']]: entry['name'] for entry in self.base_entries
                      if entry['id'] in NATIVE_PACKAGES}
        if chosen:
            candidates[chosen] = item['name']
        for package, name in sorted(candidates.items(), key=lambda pair: pair[1].casefold()):
            option = QListWidgetItem(name)
            option.setData(Qt.ItemDataRole.UserRole, package)
            options.addItem(option)
            option.setSelected(chosen == package)
        form = QFormLayout()
        extra = QLineEdit()
        extra.setPlaceholderText('Separe os nomes por espaço')
        form.addRow('Outros pacotes (opcional)', extra)
        layout.addLayout(form)
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        controls.button(QDialogButtonBox.StandardButton.Cancel).setText('Cancelar')
        controls.addButton('Escolher mídia…', QDialogButtonBox.ButtonRole.AcceptRole)
        controls.accepted.connect(dialog.accept)
        controls.rejected.connect(dialog.reject)
        layout.addWidget(controls)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            selected = [option.data(Qt.ItemDataRole.UserRole) for option in options.selectedItems()]
            picked = store_offline.names(selected + extra.text().split())
        except ValueError as error:
            QMessageBox.warning(self, 'Preparar conjunto offline', str(error))
            return
        directory = QFileDialog.getExistingDirectory(self, 'Escolher pasta na mídia externa')
        if directory:
            self.library_task('Preparar conjunto offline', lambda: store_offline.export(picked, directory),
                              self.offline_exported)

    def offline_exported(self, result):
        notice = QMessageBox(self)
        notice.setIcon(QMessageBox.Icon.Information)
        notice.setWindowTitle('Conjunto offline preparado')
        notice.setTextFormat(Qt.TextFormat.PlainText)
        notice.setText(f"{result['packages']} pacotes conferidos · {result['bytes'] / (1024 ** 2):.1f} MiB\n"
                       f"{result['directory']}\n\nAbra a Loja no destino e escolha Conferir conjunto offline.")
        notice.exec()

    def verify_offline_kit(self):
        directory = QFileDialog.getExistingDirectory(self, 'Escolher pasta do conjunto offline')
        if directory:
            self.library_task('Conferir conjunto offline', lambda: store_offline.verify(directory), self.offline_verified)

    def offline_verified(self, result):
        notice = QMessageBox(self)
        notice.setIcon(QMessageBox.Icon.Information)
        notice.setWindowTitle('Conjunto offline conferido')
        notice.setTextFormat(Qt.TextFormat.PlainText)
        detail = f"{result['packages']} pacotes correspondem aos índices assinados.\nAplicativos: " + ', '.join(result['requested'])
        if result['expired']:
            detail += '\nA validade dos índices terminou para: ' + ', '.join(result['expired']) + '.'
        notice.setText(detail)
        notice.setDetailedText('\n'.join(result['paths']))
        preview = notice.addButton('Simular instalação neste computador', QMessageBox.ButtonRole.ActionRole)
        notice.addButton(QMessageBox.StandardButton.Close)
        notice.exec()
        if notice.clickedButton() is preview:
            self.library_task('Simular instalação offline', lambda: store_offline.preview_installation(result['paths']),
                              self.show_offline_preview)

    def show_offline_preview(self, summary):
        dialog = QDialog(self)
        dialog.setWindowTitle('Prévia de instalação offline')
        dialog.resize(650, 390)
        layout = QVBoxLayout(dialog)
        view = QPlainTextEdit(summary)
        view.setReadOnly(True)
        layout.addWidget(view)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def register_appimage(self, key=None, record=None):
        filename, _ = QFileDialog.getOpenFileName(self, 'Escolher AppImage', '', 'AppImages (*.AppImage *.appimage);;Todos os arquivos (*)')
        if not filename:
            return
        record = record or {'name': Path(filename).stem}
        dialog = QDialog(self)
        dialog.setWindowTitle('Registrar AppImage')
        form = QFormLayout(dialog)
        name = QLineEdit(record['name'])
        name.setMaxLength(120)
        version = QLineEdit(record.get('version', ''))
        version.setMaxLength(100)
        source = QLineEdit(record.get('source', ''))
        source.setMaxLength(400)
        path = QLabel(filename)
        path.setTextFormat(Qt.TextFormat.PlainText)
        path.setWordWrap(True)
        form.addRow('Arquivo', path)
        form.addRow('Nome', name)
        form.addRow('Versão (opcional)', version)
        form.addRow('Origem (opcional)', source)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            fields = name.text(), version.text(), source.text()
            self.library_task('Registrar AppImage', lambda: self.appimages.register(filename, *fields, key=key),
                              lambda _: self.refresh())

    def replace_appimage(self):
        item = self.selected()
        if item and item.get('appimage_id'):
            key = item['appimage_id']
            try:
                record = self.activity.read()['appimages'][key]
            except (OSError, ValueError, KeyError):
                QMessageBox.warning(self, 'AppImage', 'Este registro não está mais disponível.')
                return
            self.register_appimage(key, record)

    def forget_appimage(self):
        item = self.selected()
        if item and item.get('appimage_id') and QMessageBox.question(
                self, 'Remover AppImage', 'Remover o registro e o atalho? O arquivo continua na pasta atual.') == QMessageBox.StandardButton.Yes:
            self.library_task('Remover AppImage', lambda: self.appimages.forget(item['appimage_id']), lambda _: self.refresh())

    def select_library(self, item):
        appimage = bool(item and item.get('appimage_id'))
        self.manage_appimage.setVisible(appimage)
        self.migrate.setVisible(bool(item and store_products.key(item) == 'vlc'))
        if appimage:
            self.website.hide()
            self.manage_native.hide()
            self.stage_install.hide()
            self.primary.setText('Abrir AppImage')
            self.primary.setIcon(QIcon.fromTheme('media-playback-start'))

    def migrate_vlc(self):
        self.library_task('Localizar formatos do VLC', lambda: list(store_migration.installed()), self.choose_vlc_formats)

    def choose_vlc_formats(self, formats):
        if len(formats) < 2:
            QMessageBox.information(self, 'Migrar preferências do VLC',
                                    'Instale dois formatos de VLC entre DEB, Flatpak e Snap para revisar a migração.')
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Migrar preferências do VLC')
        body = QFormLayout(dialog)
        notice = QLabel('Encerre o VLC nos dois formatos antes de aplicar a migração.')
        notice.setWordWrap(True)
        body.addRow(notice)
        source = QComboBox()
        destination = QComboBox()
        source.addItems(formats)
        destination.addItems(formats)
        destination.setCurrentIndex(1)
        body.addRow('Copiar de', source)
        body.addRow('Para', destination)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        review = buttons.addButton('Revisar mudanças', QDialogButtonBox.ButtonRole.AcceptRole)
        compare = lambda: review.setEnabled(source.currentIndex() != destination.currentIndex())
        source.currentIndexChanged.connect(compare)
        destination.currentIndexChanged.connect(compare)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        body.addRow(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        target = destination.currentText()
        try:
            plan = store_migration.preview(store_migration.configuration(source.currentText()),
                                           store_migration.configuration(target))
        except (OSError, ValueError) as error:
            QMessageBox.warning(self, 'Migrar preferências do VLC', str(error))
            return
        if not plan.changes:
            QMessageBox.information(self, 'Migrar preferências do VLC', 'Não há preferências compatíveis para copiar.')
            return
        preview = QDialog(self)
        preview.setWindowTitle(f'Revisar a migração para VLC ({target})')
        preview.resize(570, 320)
        layout = QVBoxLayout(preview)
        viewer = QPlainTextEdit('\n'.join(f'{label}\n    {old if old is not None else "(padrão)"} → {new}'
                                           for label, old, new in plan.labels()))
        viewer.setReadOnly(True)
        layout.addWidget(viewer)
        note = QLabel('A Loja guardará uma cópia da configuração anterior do destino. O formato de origem continuará instalado.')
        note.setWordWrap(True)
        layout.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        buttons.addButton('Copiar preferências', QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(preview.accept)
        buttons.rejected.connect(preview.reject)
        layout.addWidget(buttons)
        if preview.exec() == QDialog.DialogCode.Accepted:
            self.library_task('Copiar preferências do VLC', lambda: store_migration.apply(plan),
                              lambda backup: self.migration_finished(target, backup))

    def migration_finished(self, target, backup):
        notice = QMessageBox(self)
        notice.setWindowTitle('Preferências copiadas')
        notice.setText(f'Abra o VLC no formato {target} para conferir suas preferências.')
        if backup:
            notice.setDetailedText(str(backup))
        launch = notice.addButton('Abrir VLC', QMessageBox.ButtonRole.AcceptRole)
        notice.addButton(QMessageBox.StandardButton.Close)
        notice.exec()
        if notice.clickedButton() is launch:
            self.run(list(store_migration.COMMANDS[target]))
