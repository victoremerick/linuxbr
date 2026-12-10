"""Pagination and personal lists in the Loja window."""
from PyQt6.QtCore import QSignalBlocker, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout, QInputDialog,
    QLabel, QListWidget, QListWidgetItem, QMenu, QMessageBox, QPushButton, QVBoxLayout,
)

import store_browse as browse
import store_discovery
import store_products


class BrowseUI:
    def setup_browse(self, filters, layout):
        self.package_format = QComboBox()
        self.package_format.setAccessibleName('Formato do aplicativo')
        self.package_format.addItem('Todos os formatos', '')
        self.package_format.addItems(browse.FORMATS)
        for index, name in enumerate(browse.FORMATS, 1):
            self.package_format.setItemData(index, name)
        self.package_format.currentIndexChanged.connect(self.refresh)
        filters.addWidget(self.package_format)

        actions = QHBoxLayout()
        self.page_previous = QPushButton(QIcon.fromTheme('go-previous'), 'Anterior')
        self.page_previous.clicked.connect(lambda: self.turn_page(-1))
        self.page_number = QLabel()
        self.page_number.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_next = QPushButton(QIcon.fromTheme('go-next'), 'Próxima')
        self.page_next.clicked.connect(lambda: self.turn_page(1))
        for button in (self.page_previous, self.page_next):
            button.setMinimumHeight(32)
        self.page_controls = (self.page_previous, self.page_number, self.page_next)
        for control in self.page_controls:
            actions.addWidget(control)
        actions.addStretch()
        self.library_action_layout = actions
        self.search_actions = QPushButton(QIcon.fromTheme('system-search'), 'Pesquisas salvas')
        menu = QMenu(self.search_actions)
        self.save_search_action = menu.addAction('Salvar consulta atual…', self.save_current_search)
        menu.addAction('Abrir pesquisas salvas…', self.show_saved_searches)
        self.seen_action = menu.addAction('Marcar resultados como vistos', self.mark_current_search_seen)
        self.seen_action.setEnabled(False)
        self.search_actions.setMenu(menu)
        actions.addWidget(self.search_actions)
        layout.addLayout(actions)

    def browse_context(self):
        navigation = self.navigation.currentItem()
        section = navigation.data(Qt.ItemDataRole.UserRole)[0] if navigation else 'catalog'
        return (section, self.query.text().strip(), self.kind.currentData() or '',
                self.package_format.currentData() or '', self.category.currentData() or '')

    def turn_page(self, offset):
        self.result_page += offset
        self.page_changed = True
        self.refresh()

    def show_page(self, total):
        count = browse.pages(total)
        self.page_previous.setEnabled(self.result_page > 0)
        self.page_next.setEnabled(self.result_page + 1 < count)
        self.page_number.setText(f'Página {self.result_page + 1} de {count}')
        visible = self.pages.currentIndex() == 0
        for control in self.page_controls:
            control.setVisible(visible and count > 1)
        self.save_search_action.setEnabled(visible and self.browse_context()[0] in ('catalog', 'category', 'discovery'))

    def capture_page(self):
        current = self.selected()
        if self.last_browse_context is not None and current:
            self.page_positions[self.last_browse_context] = (
                self.result_page, current, self.results.verticalScrollBar().value())
            if len(self.page_positions) > 24:
                self.page_positions.pop(next(iter(self.page_positions)))

    def private_error(self, error):
        QMessageBox.warning(self, 'Atividade da Loja', str(error))

    def snapshot(self, context):
        section, *terms = context
        discovery_only = section == 'discovery' or terms[-1] == store_discovery.CATEGORY
        use_discovery = discovery_only or any(terms)
        return browse.result_set(self.base_entries, terms, discovery_only, use_discovery)

    def save_current_search(self):
        name, accepted = QInputDialog.getText(self, 'Salvar pesquisa', 'Nome da consulta',
                                              text=self.query.text().strip())
        name = name.strip()
        if not accepted:
            return
        try:
            if name in self.activity.read()['searches'] and QMessageBox.question(
                    self, 'Substituir pesquisa', f'Atualizar a consulta salva “{name}”?') != QMessageBox.StandardButton.Yes:
                return
            context = self.browse_context()
            self.activity.save_search(name, context, browse.result_ids(*self.snapshot(context)))
        except (OSError, ValueError) as error:
            self.private_error(error)

    def show_saved_searches(self):
        try:
            entries = self.activity.read()['searches']
            additions = {name: set(browse.result_ids(*self.snapshot(saved['filters']))) - set(saved['seen'])
                         for name, saved in entries.items()}
        except (OSError, ValueError, KeyError, TypeError) as error:
            self.private_error(error)
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Pesquisas salvas')
        dialog.resize(430, 300)
        layout = QVBoxLayout(dialog)
        label = QLabel('Consulte os novos resultados no catálogo deste computador.')
        label.setWordWrap(True)
        layout.addWidget(label)
        rows = QListWidget()
        rows.setAccessibleName('Pesquisas salvas neste computador')
        layout.addWidget(rows)
        for name, new in sorted(additions.items()):
            item = QListWidgetItem(f'{name} · {len(new)} novos' if new else name)
            item.setData(Qt.ItemDataRole.UserRole, name)
            rows.addItem(item)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        open_button = buttons.addButton('Abrir', QDialogButtonBox.ButtonRole.AcceptRole)
        remove = buttons.addButton('Excluir pesquisa', QDialogButtonBox.ButtonRole.DestructiveRole)
        open_button.setEnabled(bool(entries))
        remove.setEnabled(bool(entries))
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        rows.itemDoubleClicked.connect(dialog.accept)
        rows.setCurrentRow(0)

        def delete():
            current = rows.currentItem()
            if current and QMessageBox.question(dialog, 'Excluir pesquisa',
                    'Remover esta pesquisa salva?') == QMessageBox.StandardButton.Yes:
                try:
                    self.activity.delete('searches', current.data(Qt.ItemDataRole.UserRole))
                except (OSError, ValueError) as error:
                    self.private_error(error)
                    return
                rows.takeItem(rows.currentRow())
                open_button.setEnabled(bool(rows.count()))
                remove.setEnabled(bool(rows.count()))

        remove.clicked.connect(delete)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted or not rows.currentItem():
            return
        name = rows.currentItem().data(Qt.ItemDataRole.UserRole)
        section, query, kind, package_format, category = entries[name]['filters']
        self.navigation.setCurrentItem(self.links['discovery:' + store_discovery.CATEGORY]
                                       if section == 'discovery' else self.links['catalog:'])
        controls = (self.query, self.kind, self.package_format, self.category)
        blockers = [QSignalBlocker(control) for control in controls]
        self.query.setText(query)
        for control, value in zip(controls[1:], (kind, package_format, category)):
            control.setCurrentIndex(max(0, control.findData(value)))
        del blockers
        self.active_search = (name, self.browse_context())
        self.new_results = additions[name]
        self.seen_action.setEnabled(bool(self.new_results))
        self.refresh()
        self.query.setFocus()

    def mark_current_search_seen(self):
        if self.active_search is None:
            return
        try:
            name, context = self.active_search
            self.activity.mark_seen(name, browse.result_ids(*self.snapshot(context)))
        except (OSError, ValueError) as error:
            self.private_error(error)
            return
        self.new_results.clear()
        self.seen_action.setEnabled(False)
        self.refresh()

    def wishlist_sources(self, key, record):
        if key in store_products.PRODUCTS:
            return {package_format for package_format, _ in store_products.variants(key, self.base_entries)}
        item = next((entry for entry in self.base_entries if entry['id'] == record['id']), None)
        if item:
            return browse.formats(item)
        if record['id'].startswith('appimage:'):
            return {'AppImage'} if record['id'][9:] in self.activity.read()['appimages'] else set()
        return {store_discovery.FORMATS.get(row[1]) for row in store_discovery.index()
                if browse.entry_id(row) == record['id']}

    def edit_wish(self):
        item = self.selected()
        if not item:
            return
        key = browse.identity(item)
        try:
            saved = self.activity.read()['wishlist'].get(key, {})
        except (OSError, ValueError) as error:
            self.private_error(error)
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Lista de desejos')
        layout = QFormLayout(dialog)
        label = QLabel(item['name'])
        label.setTextFormat(Qt.TextFormat.PlainText)
        layout.addRow(label)
        preferred = QComboBox()
        preferred.addItems(('Sem preferência', *browse.FORMATS))
        preferred.setCurrentIndex(max(0, preferred.findText(saved.get('preferred', ''))))
        layout.addRow('Formato preferido', preferred)
        alerts = QCheckBox('Avisar nesta Loja quando o formato aparecer')
        alerts.setChecked(bool(saved.get('alert')))
        alerts.setEnabled(preferred.currentIndex() > 0)
        preferred.currentIndexChanged.connect(lambda index: alerts.setEnabled(index > 0))
        layout.addRow(alerts)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        if saved:
            remove = buttons.addButton('Remover da lista', QDialogButtonBox.ButtonRole.DestructiveRole)
            remove.clicked.connect(lambda: dialog.done(2))
        layout.addRow(buttons)
        result = dialog.exec()
        try:
            if result == 2:
                self.activity.delete('wishlist', key)
            elif result == QDialog.DialogCode.Accepted:
                selected_format = preferred.currentText() if preferred.currentIndex() else ''
                self.activity.wish(item, selected_format, bool(selected_format and alerts.isChecked()),
                                   self.wishlist_sources(key, item) if not item.get('missing_wish') else set())
            if result:
                self.read_wishes()
                self.refresh()
        except (OSError, ValueError) as error:
            self.private_error(error)

    def read_wishes(self):
        try:
            self.wishes = self.activity.read()['wishlist']
        except (OSError, ValueError):
            self.wishes = {}

    def missing_wishes(self, entries):
        current = {item['id'] for item in entries}
        if self.wishes:
            current.update(browse.entry_id(row) for row in store_discovery.index())
        return [dict(id=record['id'], name=record['name'], kind=record.get('kind', 'linux'),
                     category='Lista de desejos', description='Esta ficha saiu do catálogo local.',
                     source='Catálogo indisponível', note='Você pode manter ou remover o item da lista.',
                     icon='bookmark-missing', missing_wish=True, wish_key=key)
                for key, record in self.wishes.items() if record['id'] not in current]

    def notify_wishes(self):
        self.read_wishes()
        self.select()
        if not any(item.get('alert') for item in self.wishes.values()):
            return
        try:
            alerts = self.activity.alerts(self.wishlist_sources)
        except (OSError, ValueError) as error:
            self.private_error(error)
            return
        if alerts:
            notice = QMessageBox(self)
            notice.setIcon(QMessageBox.Icon.Information)
            notice.setWindowTitle('Lista de desejos')
            notice.setTextFormat(Qt.TextFormat.PlainText)
            notice.setText('Formatos disponíveis no catálogo:\n' + '\n'.join(
                f'{name} · {package_format}' for name, package_format in alerts))
            notice.exec()
