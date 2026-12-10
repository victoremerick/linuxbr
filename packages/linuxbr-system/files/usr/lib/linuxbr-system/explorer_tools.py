"""Explorer tools and preview dialogs for local files."""
import argparse
from collections import Counter
import os
from pathlib import Path
import sys

from PyQt6.QtCore import QLocale, Qt, QUrl
from PyQt6.QtGui import QDesktopServices, QIcon
from PyQt6.QtWidgets import (QAbstractItemView, QApplication, QCheckBox, QComboBox, QDialog, QFileDialog,
                             QFormLayout, QHeaderView, QHBoxLayout, QLineEdit, QListWidget, QProgressBar,
                             QSpinBox, QTableWidget, QTableWidgetItem, QTreeWidget, QTreeWidgetItem, QWidget)

from explorer_archive import extract_archive, inspect_archive
from explorer_documents import camera_plan, import_camera, inspect_metadata, searchable_pdf, write_metadata_copy
from explorer_integrity import create_manifest, duplicates, folder_space, join_file, split_file, trash_duplicates, verify_manifest
from explorer_shortcuts import plan_shortcuts, repair_shortcut
from explorer_trash import Retention, clean_retention, review_retention
from file_tools import message, plain_label
from file_workflows import WorkDialog, button, confirm, local_selection
from storage_cleanup import trash_volumes
from visual_style import BUTTONS


def size_text(value):
    precision = 1 if value >= 1024 else 0
    return QLocale('pt_BR').formattedDataSize(value, precision)


def selected_folder(items):
    if not items:
        return Path.home()
    if len(items) == 1:
        return items[0] if items[0].is_dir() else items[0].parent
    return Path(os.path.commonpath([item.parent for item in items]))


def reveal(path):
    QDesktopServices.openUrl(QUrl.fromLocalFile(str(path)))


def table(headers):
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
    widget.horizontalHeader().setStretchLastSection(True)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setAlternatingRowColors(True)
    widget.verticalHeader().hide()
    return widget


def fill(widget, rows):
    widget.clearContents()
    widget.setRowCount(len(rows))
    for index, values in enumerate(rows):
        for column, value in enumerate(values):
            item = QTableWidgetItem(str(value))
            item.setToolTip(str(value))
            widget.setItem(index, column, item)
    for column in range(len(rows[0]) - 1 if rows else 0):
        widget.resizeColumnToContents(column)
        widget.setColumnWidth(column, min(widget.columnWidth(column), 380))


class ExplorerDialog(WorkDialog):
    def __init__(self, title, description, parent=None):
        super().__init__(title, parent)
        self.setWindowIcon(QIcon.fromTheme('system-file-manager'))
        self.layout.addWidget(plain_label(description))
        self.form = QFormLayout()
        self.layout.addLayout(self.form)
        self.reviewed = None
        self.action = None

    def clear_review(self):
        self.reviewed = None
        if self.action:
            self.action.setEnabled(False)

    def field(self, label, value='', kind='folder', extensions='Todos os arquivos (*)'):
        control = QLineEdit(str(value))
        control.setPlaceholderText('Digite ou escolha o caminho')
        control.textChanged.connect(self.clear_review)
        row = QHBoxLayout()
        row.addWidget(control, 1)

        def choose():
            if kind == 'folder':
                path = QFileDialog.getExistingDirectory(self, label, control.text())
            elif kind == 'file':
                path, _ = QFileDialog.getOpenFileName(self, label, control.text(), extensions)
            else:
                path, _ = QFileDialog.getSaveFileName(self, label, control.text(), extensions)
            if path:
                control.setText(path)

        row.addWidget(button('Procurar…', 'document-open', choose))
        self.form.addRow(label, row)
        return control

    def controls_row(self, entries):
        row = QHBoxLayout()
        for title, icon, callback in entries:
            control = button(title, icon, callback)
            row.addWidget(control)
        row.addStretch(1)
        self.layout.addLayout(row)
        return control

    def path(self, field):
        value = field.text()
        location = Path(value).expanduser()
        if not value or not location.is_absolute():
            message(self, 'Caminho necessário', 'Escolha um arquivo ou pasta por seu caminho completo.', warning=True)
            return None
        return location

    def collect(self, *fields):
        paths = []
        for field in fields:
            path = self.path(field)
            if path is None:
                return ()
            paths.append(path)
        return tuple(paths)

    def complete_file(self, path):
        self.status.setText(f'Arquivo criado em {path}.')


class Duplicates(ExplorerDialog):
    def __init__(self, items, parent=None):
        super().__init__('Arquivos duplicados', 'Compare o conteúdo dos arquivos e marque as cópias que deseja mover à Lixeira.', parent)
        self.root = self.field('Pasta para pesquisar', selected_folder(items))
        self.results = QTreeWidget()
        self.results.setHeaderLabels(['Grupo e caminho', 'Tamanho'])
        self.results.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.layout.addWidget(self.results, 1)
        self.action = self.controls_row([('Procurar duplicados', 'system-search', self.scan),
                                         ('Mover marcados à Lixeira', 'user-trash', self.send_trash)])
        self.action.setEnabled(False)

    def scan(self):
        if directory := self.path(self.root):
            self.clear_review()
            self.results.clear()
            self.run(lambda: duplicates(directory), self.display)

    def display(self, data):
        self.reviewed = data
        self.results.clear()
        for number, group in enumerate(data, 1):
            heading = QTreeWidgetItem(self.results, [f'Grupo {number} · {len(group.paths)} cópias', size_text(group.size)])
            for path in group.paths:
                item = QTreeWidgetItem(heading, [str(path)])
                item.setData(0, Qt.ItemDataRole.UserRole, str(path))
                item.setCheckState(0, Qt.CheckState.Unchecked)
                item.setToolTip(0, str(path))
            heading.setExpanded(True)
        self.action.setEnabled(bool(data))
        self.status.setText(f'{len(data)} grupos de arquivos com conteúdo idêntico.')

    def send_trash(self):
        data = self.reviewed
        marked = []
        for index in range(self.results.topLevelItemCount()):
            group = self.results.topLevelItem(index)
            selected = [group.child(child) for child in range(group.childCount())
                        if group.child(child).checkState(0) == Qt.CheckState.Checked]
            if len(selected) == group.childCount():
                self.status.setText('Conserve ao menos uma cópia de cada grupo.')
                return
            marked.extend(item.data(0, Qt.ItemDataRole.UserRole) for item in selected)
        if not marked:
            self.status.setText('Marque pelo menos uma cópia.')
            return
        if confirm(self, 'Mover arquivos à Lixeira', 'As cópias marcadas serão movidas à Lixeira.', marked):
            self.clear_review()
            self.run(lambda: trash_duplicates(data, [Path(path) for path in marked]), self.trash_complete)

    def trash_complete(self, number):
        self.results.clear()
        self.status.setText(f'{number} itens movidos à Lixeira.')


class Integrity(ExplorerDialog):
    def __init__(self, items, parent=None):
        super().__init__('Manifesto de integridade', 'Gere um manifesto SHA-256 ou confira o manifesto a partir da pasta correspondente em outro local.', parent)
        root = selected_folder(items)
        self.items = items
        if len(items) == 1 and items[0].is_dir():
            self.items = []
        self.root = self.field('Pasta de referência', root)
        self.output = self.field('Salvar manifesto em', '', 'save', 'Manifesto JSON (*.json)')
        self.manifest = self.field('Manifesto para conferir', '', 'file', 'Manifesto JSON (*.json)')
        scope = f'{len(self.items)} itens selecionados no Explorador.' if self.items else 'A criação inclui todos os arquivos comuns da pasta de referência.'
        self.layout.addWidget(plain_label(scope))
        self.results = table(['Caminho relativo', 'Integridade'])
        self.layout.addWidget(self.results, 1)
        self.controls_row([('Criar manifesto', 'document-save-as', self.create),
                           ('Conferir manifesto', 'security-high', self.verify)])

    def create(self):
        if paths := self.collect(self.root, self.output):
            root, output = paths
            self.run(lambda: create_manifest(root, self.items, output),
                     lambda count: self.status.setText(f'{count} arquivos registrados em {output}.'))

    def verify(self):
        if paths := self.collect(self.root, self.manifest):
            self.run(lambda: verify_manifest(*paths), self.display)

    def display(self, rows):
        fill(self.results, rows)
        counts = Counter(result for _, result in rows)
        self.status.setText(' · '.join(f'{number} {label.lower()}' for label, number in counts.items()))


class Recycle(ExplorerDialog):
    def __init__(self, items, parent=None):
        super().__init__('Retenção da Lixeira', 'Defina os limites, confira a lista e marque os itens para exclusão definitiva.', parent)
        self.settings = Retention()
        self.volumes = QComboBox()
        for path, mount in sorted(trash_volumes().items()):
            label = 'Pasta pessoal' if mount is None else str(mount)
            self.volumes.addItem(f'{label} · {path}', path)
        self.form.addRow('Volume', self.volumes)
        self.days = self.limit('Idade máxima', 36_500, ' dias')
        self.space = self.limit('Espaço máximo', 10_000_000, ' MiB')
        self.results = table(['Excluir', 'Local original', 'Data', 'Espaço', 'Motivo'])
        self.layout.addWidget(self.results, 1)
        self.action = self.controls_row([('Salvar limites', 'document-save', self.save),
                                         ('Revisar retenção', 'document-preview', self.scan),
                                         ('Excluir marcados', 'edit-delete', self.clean)])
        self.volumes.currentIndexChanged.connect(self.read_policy)
        self.read_policy()
        if not self.volumes.count():
            self.status.setText('A conta atual ainda não possui uma Lixeira em um volume montado.')

    def limit(self, label, maximum, suffix):
        control = QSpinBox()
        control.setRange(0, maximum)
        control.setSpecialValueText('Sem limite')
        control.setSuffix(suffix)
        control.valueChanged.connect(self.clear_review)
        self.form.addRow(label, control)
        return control

    def read_policy(self):
        self.clear_review()
        fill(self.results, [])
        if volume := self.volumes.currentData():
            values = self.settings.load(volume)
            self.days.setValue(values['days'])
            self.space.setValue(values['limit_mib'])

    def save(self):
        if volume := self.volumes.currentData():
            values = self.days.value(), self.space.value()
            self.run(lambda: self.settings.save(volume, *values), lambda _: self.status.setText('Limites salvos para este volume.'))

    def scan(self):
        if volume := self.volumes.currentData():
            values = self.days.value(), self.space.value()
            self.clear_review()
            self.run(lambda: review_retention(volume, *values), self.display)

    def display(self, result):
        rows, skipped, snapshot = result
        self.reviewed = rows, snapshot
        fill(self.results, [('', entry.path, entry.deleted.strftime('%d/%m/%Y %H:%M'), size_text(entry.size), entry.reason)
                            for entry in rows])
        for index in range(len(rows)):
            self.results.item(index, 0).setCheckState(Qt.CheckState.Unchecked)
        self.action.setEnabled(bool(rows))
        self.status.setText(f'{len(rows)} itens excedem os limites. {skipped} itens ficaram fora da análise.')

    def clean(self):
        rows, snapshot = self.reviewed
        marked = [row for index, row in enumerate(rows)
                  if self.results.item(index, 0).checkState() == Qt.CheckState.Checked]
        if not marked:
            self.status.setText('Marque os itens para excluir.')
            return
        if confirm(self, 'Excluir definitivamente', 'Confirme os itens da Lixeira que serão excluídos.',
                   [row.path for row in marked]):
            args = self.volumes.currentData(), self.days.value(), self.space.value()
            self.clear_review()
            self.run(lambda: clean_retention(*args, snapshot, marked), self.cleaned)

    def cleaned(self, result):
        fill(self.results, [])
        self.status.setText(f'{result["removed"]} entradas excluídas. {result["changed_or_retained"]} entradas preservadas.')
        if result['errors']:
            message(self, 'Resultado da limpeza', '\n'.join(result['errors']), warning=True)


class Archives(ExplorerDialog):
    def __init__(self, items, parent=None):
        super().__init__('Revisar arquivo compactado', 'Confira os caminhos e o espaço necessário. Escolha um nome de pasta novo para extrair.', parent)
        incoming = items[0] if items and not items[0].is_dir() else ''
        self.archive = self.field('Arquivo ZIP ou TAR', incoming, 'file')
        destination = incoming.with_suffix('') if incoming else ''
        self.destination = self.field('Nova pasta de destino', destination, 'save')
        self.results = table(['Caminho no arquivo', 'Tamanho expandido', 'Situação'])
        self.layout.addWidget(self.results, 1)
        self.action = self.controls_row([('Revisar conteúdo', 'document-preview', self.scan),
                                         ('Extrair', 'archive-extract', self.extract)])
        self.action.setEnabled(False)

    def scan(self):
        if paths := self.collect(self.archive, self.destination):
            self.clear_review()
            self.run(lambda: inspect_archive(*paths), self.display)

    def display(self, plan):
        self.reviewed = plan
        fill(self.results, [(item.name, size_text(item.size) if not item.directory else 'Pasta', item.problem or 'Pronto')
                            for item in plan.members])
        self.action.setEnabled(plan.ready)
        issue = ' Já existe um item no destino.' if plan.destination_exists else ''
        self.status.setText(f'{len(plan.members)} itens ocupam {size_text(plan.size)} após a extração.{issue}')

    def extract(self):
        if source := self.path(self.archive):
            reviewed = self.reviewed
            self.clear_review()
            self.run(lambda: extract_archive(source, reviewed), self.complete_file)


class Parts(ExplorerDialog):
    def __init__(self, items, parent=None):
        super().__init__('Dividir e reunir arquivos', 'Divida em partes de tamanho compatível com sua mídia e reúna usando o manifesto SHA-256.', parent)
        self.source = self.field('Arquivo para dividir', items[0] if items and not items[0].is_dir() else '', 'file')
        self.folder = self.field('Nova pasta para as partes', '', 'save')
        self.maximum = QSpinBox()
        self.maximum.setRange(1, 1_000_000)
        self.maximum.setValue(100)
        self.maximum.setSuffix(' MiB')
        self.form.addRow('Tamanho máximo por parte', self.maximum)
        self.manifest = self.field('Manifesto para reunir', '', 'file', 'Manifesto JSON (*.json)')
        self.destination = self.field('Salvar arquivo reunido em', '', 'save')
        self.controls_row([('Dividir arquivo', 'document-send', self.divide), ('Reunir partes', 'document-import', self.join)])
        self.layout.addStretch(1)

    def divide(self):
        if paths := self.collect(self.source, self.folder):
            size = self.maximum.value() * 1024 ** 2
            self.run(lambda: split_file(*paths, size),
                     lambda count: self.status.setText(f'{count} partes e manifesto gravados em {paths[1]}.'))

    def join(self):
        if paths := self.collect(self.manifest, self.destination):
            self.run(lambda: join_file(*paths), lambda digest: self.status.setText(f'Arquivo reunido e verificado. SHA-256 {digest}.'))


class Camera(ExplorerDialog):
    def __init__(self, items, parent=None):
        super().__init__('Importar da câmera ou do cartão', 'Selecione a pasta do cartão montado. As cópias serão organizadas por ano, mês e dia.', parent)
        self.source = self.field('Pasta da câmera ou cartão', selected_folder(items) if items else '')
        self.destination = self.field('Pasta de destino')
        self.results = table(['Arquivo na origem', 'Data e origem', 'Situação', 'Destino'])
        self.layout.addWidget(self.results, 1)
        self.action = self.controls_row([('Revisar importação', 'document-preview', self.scan),
                                         ('Copiar itens novos', 'camera-photo', self.copy)])
        self.action.setEnabled(False)

    def scan(self):
        if paths := self.collect(self.source, self.destination):
            self.clear_review()
            self.run(lambda: camera_plan(*paths), self.display)

    def display(self, rows):
        self.reviewed = rows
        fill(self.results, [(row.source.name, f'{row.date} · {row.origin}', row.status, row.destination) for row in rows])
        count = sum(row.status == 'Copiar' for row in rows)
        self.action.setEnabled(bool(count))
        self.status.setText(f'{len(rows)} arquivos revisados. {count} prontos para copiar.')

    def copy(self):
        if paths := self.collect(self.source, self.destination):
            reviewed = self.reviewed
            self.clear_review()
            self.run(lambda: import_camera(*paths, reviewed), self.copied)

    def copied(self, result):
        count, issues = result
        self.status.setText(f'{count} arquivos importados. {len(issues)} itens precisam de revisão.')
        if issues:
            message(self, 'Importação parcial', '\n'.join(issues), warning=True)


class Metadata(ExplorerDialog):
    def __init__(self, items, parent=None):
        super().__init__('Exportar sem metadados selecionados', 'Revise as informações conhecidas e marque os grupos a remover da cópia.', parent)
        self.source = self.field('Imagem ou PDF original', items[0] if items and not items[0].is_dir() else '', 'file')
        self.output = self.field('Salvar cópia em', '', 'save')
        self.groups = {}
        row = QHBoxLayout()
        for key, label in [('local', 'Localização'), ('author', 'Autoria'), ('history', 'Histórico de edição')]:
            control = QCheckBox(label)
            control.setEnabled(False)
            self.groups[key] = control
            row.addWidget(control)
        row.addStretch(1)
        self.layout.addLayout(row)
        self.results = table(['Grupo', 'Campo', 'Valor'])
        self.layout.addWidget(self.results, 1)
        self.action = self.controls_row([('Ler metadados', 'document-properties', self.scan),
                                         ('Exportar cópia', 'document-export', self.copy)])
        self.action.setEnabled(False)
        self.output.textChanged.disconnect(self.clear_review)

    def scan(self):
        if path := self.path(self.source):
            self.clear_review()
            self.run(lambda: inspect_metadata(path), self.display)

    def display(self, data):
        rows = []
        self.reviewed = data
        for group, control in self.groups.items():
            control.setChecked(False)
            control.setEnabled(bool(data[group]))
            for key, value in data[group].items():
                rows.append((control.text(), key, value))
        fill(self.results, rows)
        self.action.setEnabled(bool(rows))
        self.status.setText(f'{len(rows)} campos disponíveis para revisar.')

    def copy(self):
        selected = [name for name, control in self.groups.items() if control.isChecked()]
        if not selected:
            self.status.setText('Marque os grupos que deseja remover.')
            return
        if paths := self.collect(self.source, self.output):
            self.run(lambda: write_metadata_copy(*paths, selected), self.complete_file)


class StorageMap(ExplorerDialog):
    def __init__(self, items, parent=None):
        super().__init__('Mapa de espaço em disco', 'Compare o espaço ocupado pelas subpastas. Selecione uma linha para abrir a pasta no Explorador.', parent)
        self.root = self.field('Pasta para analisar', selected_folder(items))
        self.device = QCheckBox('Ignorar outros volumes montados dentro da pasta')
        self.device.setChecked(True)
        self.form.addRow(self.device)
        self.results = table(['Pasta', 'Espaço usado', 'Arquivos', 'Proporção'])
        self.results.doubleClicked.connect(self.open_folder)
        self.layout.addWidget(self.results, 1)
        self.controls_row([('Analisar espaço', 'drive-harddisk', self.scan), ('Abrir selecionada', 'folder-open', self.open_folder)])
        self.directory = None

    def scan(self):
        if root := self.path(self.root):
            device = self.device.isChecked()
            self.run(lambda: (root, *folder_space(root, device)), self.display)

    def display(self, result):
        self.directory, rows, errors = result
        total = sum(size for _, size, _ in rows)
        fill(self.results, [(name or 'Arquivos nesta pasta', size_text(size), count, '')
                            for name, size, count in rows])
        for index, (name, size, _) in enumerate(rows):
            progress = QProgressBar()
            progress.setRange(0, 1000)
            progress.setValue(round(1000 * size / total) if total else 0)
            progress.setFormat(f'{(100 * size / total if total else 0):.1f}%')
            progress.setAccessibleName(f'Proporção de {name or "arquivos nesta pasta"}')
            self.results.setCellWidget(index, 3, progress)
            self.results.item(index, 0).setData(Qt.ItemDataRole.UserRole, name or '')
        self.status.setText(f'{size_text(total)} em {sum(count for _, _, count in rows)} arquivos.' +
                            (f' {errors} locais não puderam ser lidos.' if errors else ''))

    def open_folder(self, *_):
        item = self.results.item(self.results.currentRow(), 0)
        if item is not None and self.directory:
            reveal(self.directory / item.data(Qt.ItemDataRole.UserRole))


class ScanPdf(ExplorerDialog):
    def __init__(self, items, parent=None):
        super().__init__('Criar PDF pesquisável', 'Escolha um PDF digitalizado ou imagens, confira a ordem e reconheça o texto em português.', parent)
        self.pages = QListWidget()
        self.pages.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.pages.addItems([str(path) for path in items if not path.is_dir()])
        self.layout.addWidget(self.pages, 1)
        self.controls_row([('Adicionar páginas', 'list-add', self.add), ('Remover página', 'list-remove', self.remove),
                           ('Subir', 'go-up', lambda: self.move(-1)), ('Descer', 'go-down', lambda: self.move(1))])
        self.output = self.field('Salvar PDF em', '', 'save', 'Documento PDF (*.pdf)')
        self.controls_row([('Criar PDF pesquisável', 'application-pdf', self.create)])

    def add(self):
        paths, _ = QFileDialog.getOpenFileNames(self, 'Escolher páginas', str(Path.home()),
                                                'Páginas (*.pdf *.jpg *.jpeg *.png *.tiff *.tif *.bmp *.webp *.gif *.jp2)')
        self.pages.addItems(paths)

    def remove(self):
        if self.pages.currentRow() >= 0:
            self.pages.takeItem(self.pages.currentRow())

    def move(self, direction):
        index = self.pages.currentRow()
        if index >= 0 and 0 <= index + direction < self.pages.count():
            self.pages.insertItem(index + direction, self.pages.takeItem(index))
            self.pages.setCurrentRow(index + direction)

    def create(self):
        if output := self.path(self.output):
            paths = [Path(self.pages.item(index).text()) for index in range(self.pages.count())]
            self.run(lambda: searchable_pdf(paths, output), self.complete_file)


class Shortcuts(ExplorerDialog):
    def __init__(self, items, parent=None):
        super().__init__('Reparar atalhos quebrados', 'Busque links locais quebrados e escolha os novos destinos encontrados pelo nome.', parent)
        self.root = self.field('Pasta onde estão os atalhos', selected_folder(items))
        self.destination = self.field('Nova pasta para procurar os destinos')
        self.results = table(['Atalho', 'Destino antigo', 'Novo destino'])
        self.layout.addWidget(self.results, 1)
        self.action = self.controls_row([('Pesquisar atalhos', 'system-search', self.scan),
                                         ('Atualizar selecionados', 'emblem-symbolic-link', self.repair)])
        self.action.setEnabled(False)

    def scan(self):
        if paths := self.collect(self.root, self.destination):
            self.clear_review()
            self.run(lambda: plan_shortcuts(*paths), self.display)

    def display(self, matches):
        self.reviewed = matches
        fill(self.results, [(row.shortcut.path, row.shortcut.target, '') for row in matches])
        for index, match in enumerate(matches):
            choices = QComboBox()
            choices.setAccessibleName(f'Novo destino para {match.shortcut.path.name}')
            choices.addItem('Não alterar' if match.candidates else 'Destino não encontrado', None)
            for path in match.candidates:
                choices.addItem(str(path), path)
            self.results.setCellWidget(index, 2, choices)
        self.action.setEnabled(any(match.candidates for match in matches))
        self.status.setText(f'{len(matches)} atalhos quebrados encontrados. Confira cada novo destino.')

    def repair(self):
        reviewed = self.reviewed
        updates = [(match, self.results.cellWidget(index, 2).currentData()) for index, match in enumerate(reviewed)]
        updates = [(match, target) for match, target in updates if target]
        if not updates:
            self.status.setText('Escolha um novo destino em pelo menos uma linha.')
            return
        if not confirm(self, 'Atualizar atalhos', 'Confira os novos destinos:',
                       [f'{match.shortcut.path.name} → {target}' for match, target in updates]):
            return
        self.clear_review()

        def run():
            count, issues = 0, []
            for match, target in updates:
                try:
                    repair_shortcut(match, target)
                    count += 1
                except (OSError, ValueError) as error:
                    issues.append(f'{match.shortcut.path.name}: {error}')
            return count, issues

        self.run(run, self.repaired)

    def repaired(self, result):
        count, issues = result
        fill(self.results, [])
        self.status.setText(f'{count} atalhos atualizados. {len(issues)} itens precisam de revisão.')
        if issues:
            message(self, 'Resultado da atualização', '\n'.join(issues), warning=True)


TOOLS = {
    'duplicados': ('Arquivos duplicados', 'edit-find', Duplicates),
    'integridade': ('Manifestos de integridade', 'security-high', Integrity),
    'lixeira': ('Retenção da Lixeira', 'user-trash', Recycle),
    'compactados': ('Revisar arquivo compactado', 'archive-extract', Archives),
    'partes': ('Dividir e reunir arquivos', 'document-send', Parts),
    'camera': ('Importar da câmera ou cartão', 'camera-photo', Camera),
    'metadados': ('Exportar sem metadados selecionados', 'document-properties', Metadata),
    'espaco': ('Mapa de espaço em disco', 'drive-harddisk', StorageMap),
    'pdf': ('Criar PDF pesquisável', 'application-pdf', ScanPdf),
    'atalhos': ('Reparar atalhos quebrados', 'emblem-symbolic-link', Shortcuts),
}


class Toolbox(ExplorerDialog):
    def __init__(self, items, parent=None):
        super().__init__('Ferramentas do Explorador', 'Selecione a operação para seus arquivos e pastas.', parent)
        self.items = items
        for title, icon, factory in TOOLS.values():
            self.layout.addWidget(button(title, icon, lambda _, action=factory: action(self.items, self).exec()))
        self.layout.addStretch(1)


def main():
    parser = argparse.ArgumentParser(description='Ferramentas do Explorador')
    parser.add_argument('tool', nargs='?', choices=TOOLS)
    parser.add_argument('items', nargs='*')
    args = parser.parse_args()
    app = QApplication([sys.argv[0]])
    app.setApplicationName('Ferramentas do Explorador')
    app.setDesktopFileName('linuxbr-explorer-tools')
    app.setStyleSheet(BUTTONS)
    if os.geteuid() == 0:
        message(None, 'Conta pessoal necessária', 'Abra as ferramentas do Explorador na sua conta de usuário.', warning=True)
        return 1
    items = local_selection(args.items)
    factory = TOOLS[args.tool][2] if args.tool else Toolbox
    try:
        dialog: QDialog = factory(items)
        dialog.exec()
    except (OSError, ValueError) as error:
        message(None, 'Ferramentas do Explorador', str(error), warning=True)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
