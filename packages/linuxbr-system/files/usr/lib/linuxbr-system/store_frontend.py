#!/usr/bin/python3
"""Application storefront with library, source management and native operations."""
import argparse
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlencode
from PyQt6.QtCore import Qt,QSize,QTimer,QProcess,QSignalBlocker,QMimeDatabase,QUrl
from PyQt6.QtGui import QIcon,QFont,QFontMetrics,QKeySequence,QShortcut,QDesktopServices
from PyQt6.QtWidgets import (QApplication,QDialog,QDialogButtonBox,QFileDialog,QWidget,QVBoxLayout,QHBoxLayout,QLabel,QListWidget,
    QListWidgetItem,QStackedWidget,QSplitter,QPushButton,QCheckBox,QFormLayout,QMessageBox,QStyledItemDelegate,QStyleOptionViewItem,QStyle,QSizePolicy,QInputDialog)
from store import Window as OperationsWindow
import store_backend as backend
import catalog_sources
import store_collections
import store_discovery
import store_repository
import store_optional
import store_products
import store_browse as browse
import store_mime
import store_conditions
from store_browse_ui import BrowseUI
from store_library_ui import LibraryUI
from store_source_page import Sources
from desktop_jobs import Query,Command
from firmware_page import Firmware


def category_icon(name):
    return {'Imagem e criação':'applications-graphics','Internet e comunicação':'applications-internet','Jogos':'applications-games','Música e vídeo':'applications-multimedia','Trabalho e estudo':'applications-office','Escritório':'applications-office','Produtividade':'applications-office','Utilitários':'applications-utilities','Desenvolvimento':'applications-development','Educação':'applications-education','Sistema':'applications-system'}.get(name,'applications-other')


class CardDelegate(QStyledItemDelegate):
    def paint(self,painter,option,index):
        style=QStyleOptionViewItem(option);self.initStyleOption(style,index);style.icon=QIcon();style.text=''
        (style.widget.style() if style.widget else QApplication.style()).drawControl(QStyle.ControlElement.CE_ItemViewItem,style,painter,style.widget)


class Window(BrowseUI, LibraryUI, OperationsWindow):
    def __init__(self, initial_mime=''):
        from desktop_theme import initialize
        initialize()
        self.ready=False;self.queries=set();self.repository_cache={};self.repository_errors={};self.requested=set();self.only_favorites=False;self.dialogs=[];self.metadata_cache={};self.metadata_requested=set()
        self.collection = None
        self.optional_entries = []
        self.optional_errors = []
        self.optional_epoch = 0
        self.optional_query = None
        self.pending_installs = {}
        self.comparison_entries = {}
        self.activity = browse.PrivateActivity()
        self.wishes = {}
        self.page_positions = {}
        self.last_browse_context = None
        self.result_page = 0
        self.page_changed = False
        self.active_search = None
        self.new_results = set()
        self.mime_type = ''
        self.preferences_path=Path(os.environ.get('XDG_CONFIG_HOME',str(Path.home()/'.config')))/'linuxbr/store.json'
        try:self.preferences=json.loads(self.preferences_path.read_text())
        except (OSError,ValueError):self.preferences={}
        if not isinstance(self.preferences,dict):self.preferences={}
        self.favorites={v for v in self.preferences.get('favorites',[]) if isinstance(v,str)} if isinstance(self.preferences.get('favorites',[]),list) else set();super().__init__()
        self.base_entries=self.entries+catalog_sources.entries();self.entries=self.base_entries;self.resize(1180,680)
        for category in sorted({item['category'] for item in self.base_entries}
                               | {'Fontes configuradas', 'Ferramentas de terminal', store_discovery.CATEGORY}
                               | set(store_discovery.CATEGORY_NAMES)):
            if self.category.findData(category)<0:self.category.addItem(category,category)
        self.search_timer=QTimer(self);self.search_timer.setSingleShot(True);self.search_timer.setInterval(450);self.search_timer.timeout.connect(self.start_repository_search)
        old=self.takeCentralWidget();splitter=old.findChild(QSplitter);main=QWidget();self.setCentralWidget(main);layout=QHBoxLayout(main);layout.setContentsMargins(0,0,0,0);layout.setSpacing(0)
        side=QWidget();side.setFixedWidth(max(196,min(300,self.fontMetrics().horizontalAdvance('Configurações')+64)));self.navigation_side=side
        column=QVBoxLayout(side);column.setContentsMargins(12,22,12,16)
        title_font=QFont(self.font());title_font.setPointSizeF(max(12,self.font().pointSizeF()+2))
        brand=QLabel('Loja Linux BR');brand.setFont(title_font);brand.setStyleSheet('font-weight:700;padding:8px 6px');column.addWidget(brand)
        self.navigation=QListWidget();self.navigation.setFrameShape(self.navigation.Shape.NoFrame);self.navigation.setSpacing(4);self.navigation.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff);self.navigation.setWordWrap(True);self.navigation.setTextElideMode(Qt.TextElideMode.ElideNone);column.addWidget(self.navigation,1);layout.addWidget(side)
        right=QWidget();body=QVBoxLayout(right);body.setContentsMargins(24,20,24,16);body.setSpacing(12);layout.addWidget(right,1)
        self.hero=QLabel('Encontre seu próximo aplicativo\nProgramas Linux, sites com janela própria e opções para Windows.');self.hero.setFont(title_font);self.hero.setWordWrap(True);self.hero.setMinimumHeight(96);self.hero.setStyleSheet('font-weight:600;padding:20px;border-radius:12px;color:white;background:qlineargradient(x1:0,y1:0,x2:1,y2:1,stop:0 #095ba7,stop:1 #267d94);');body.addWidget(self.hero)
        filters=QHBoxLayout();self.query.setPlaceholderText('Pesquisar aplicativos, sites e programas…');self.query.setMinimumHeight(38);filters.addWidget(self.query,1);filters.addWidget(self.kind);filters.addWidget(self.category);body.addLayout(filters)
        self.setup_browse(filters, body)
        for control in (self.kind,self.category,self.package_format):
            control.setSizeAdjustPolicy(control.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            control.setMinimumContentsLength(16 if control in (self.category, self.package_format) else 10)
            for index in range(control.count()):control.setItemData(index,control.itemText(index),Qt.ItemDataRole.ToolTipRole)
            control.setToolTip(control.currentText());control.currentTextChanged.connect(control.setToolTip)
        self.repository_note=QLabel();self.repository_note.setWordWrap(True);self.repository_note.setTextFormat(Qt.TextFormat.PlainText)
        self.repository_note.setAccessibleName('Estado da consulta nas fontes');self.repository_note.hide();body.addWidget(self.repository_note)
        self.view.setParent(main);self.view.hide();self.pages=QStackedWidget();body.addWidget(self.pages,1);self.pages.addWidget(splitter);splitter.setSizes([540,350])
        self.results.setViewMode(self.results.ViewMode.IconMode);self.results.setResizeMode(self.results.ResizeMode.Adjust);self.results.setMovement(self.results.Movement.Static);self.results.setWrapping(True);self.results.setSpacing(10);self.results.setGridSize(QSize(238,158));self.results.setMinimumWidth(270)
        self.results.setItemDelegate(CardDelegate(self.results))
        self.results.setStyleSheet('QListWidget { border:0;background:transparent; } QListWidget::item { border:1px solid palette(mid);border-radius:10px;background:palette(base); } QListWidget::item:selected { border:2px solid palette(highlight);background:palette(alternate-base); }')
        self.favorite=QPushButton(QIcon.fromTheme('rating'),'Adicionar aos favoritos');self.favorite.clicked.connect(self.toggle_favorite);self.detail_layout.insertWidget(0,self.favorite)
        self.stage_install = QPushButton(QIcon.fromTheme('list-add'), 'Adicionar à fila de instalação…')
        self.stage_install.clicked.connect(self.stage_selected_install)
        self.detail_layout.insertWidget(1, self.stage_install)
        self.product_formats = QPushButton(QIcon.fromTheme('view-list-details'), 'Formatos do produto…')
        self.product_formats.clicked.connect(self.show_product_formats)
        self.detail_layout.insertWidget(2, self.product_formats)
        comparison = QHBoxLayout()
        self.compare_pick = QPushButton(QIcon.fromTheme('list-add'), 'Adicionar para comparar')
        self.compare_pick.clicked.connect(self.toggle_comparison)
        comparison.addWidget(self.compare_pick, 1)
        self.compare_show = QPushButton(QIcon.fromTheme('view-split-left-right'), 'Comparar (0)')
        self.compare_show.clicked.connect(self.show_comparison)
        self.compare_show.setEnabled(False)
        comparison.addWidget(self.compare_show)
        self.detail_layout.insertLayout(3, comparison)
        self.license_button=QPushButton(QIcon.fromTheme('text-x-generic'),'Ler licenças do pacote');self.license_button.clicked.connect(self.show_license);self.detail_layout.insertWidget(self.detail_layout.count()-1,self.license_button)
        self.wish = QPushButton(QIcon.fromTheme('bookmark-new'), 'Adicionar à lista de desejos…')
        self.wish.clicked.connect(self.edit_wish)
        self.detail_layout.insertWidget(self.detail_layout.count() - 1, self.wish)
        self.conditions = QPushButton(QIcon.fromTheme('document-properties'), 'Mudanças de licença e cobrança…')
        self.conditions.clicked.connect(self.show_conditions)
        self.detail_layout.insertWidget(self.detail_layout.count() - 1, self.conditions)
        self.correct_record = QPushButton(QIcon.fromTheme('document-edit'), 'Sugerir correção da ficha…')
        self.correct_record.clicked.connect(self.suggest_correction)
        self.detail_layout.insertWidget(self.detail_layout.count() - 1, self.correct_record)
        self.setup_library(self.library_action_layout)
        detail_area=splitter.widget(1);panel=QWidget();splitter.replaceWidget(1,panel);detail=QVBoxLayout(panel);detail.setContentsMargins(8,4,0,0);detail.setSpacing(10)
        for widget in (self.heading,self.primary,self.manage_native,self.manage_windows,self.new_session,self.installer):
            self.detail_layout.removeWidget(widget);detail.addWidget(widget)
        self.primary.setMinimumHeight(38);self.primary.setStyleSheet('QPushButton { background:palette(highlight);color:palette(highlighted-text);border:0;border-radius:6px;padding:8px; } QPushButton:disabled { background:palette(mid); }')
        detail.addWidget(detail_area,1)
        self.heading.setStyleSheet('font-weight:600;');self.heading.setFont(title_font)
        for label in (self.heading,self.description,self.note,self.source,self.metadata):
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred);label.setMinimumWidth(0)
        self.installer.setText('Abrir EXE / MSI…');self.installer.setToolTip('Escolha o arquivo EXE ou MSI que você já baixou para abrir no Wine.')
        self.manage_native.setText('Gerenciar aplicativo…');self.manage_windows.setText('Ambiente Wine…')
        self.remove_button.setText('Remover atalho…')
        for button in detail_area.widget().findChildren(QPushButton):
            button.setSizePolicy(QSizePolicy.Policy.Ignored,QSizePolicy.Policy.Preferred);button.setMinimumWidth(0);button.setToolTip(button.text())
        self.sources=Sources(self);self.pages.addWidget(self.sources)
        self.sources.optional_changed.connect(self.optional_sources_changed)
        preferences=QWidget();form=QFormLayout(preferences);self.compact=QCheckBox('Usar cartões compactos');self.compact.setChecked(bool(self.preferences.get('compact')));self.compact.toggled.connect(self.save_preferences);form.addRow(QLabel('Preferências da Loja'));form.addRow(self.compact)
        note=QLabel('Instalações e atualizações são confirmadas pelos gerenciadores nativos. Os programas Windows usam o site oficial e o ambiente escolhido. Sites mantêm contas em perfis separados do Chromium.');note.setWordWrap(True);form.addRow(note);self.pages.addWidget(preferences)
        self.firmware_page=Firmware(self);self.pages.addWidget(self.firmware_page)
        from webapp_updates import WebUpdates
        self.web_updates=WebUpdates(self);self.pages.addWidget(self.web_updates)
        footer=QHBoxLayout();footer.addWidget(self.count,1)
        self.review_installs = QPushButton(QIcon.fromTheme('view-list-details'), 'Revisar fila (0)')
        self.review_installs.setEnabled(False)
        self.review_installs.clicked.connect(self.review_install_queue)
        footer.addWidget(self.review_installs)
        self.portable_buttons = []
        for caption, importing in [('Exportar aplicativos…', False), ('Importar aplicativos…', True)]:
            button = QPushButton(QIcon.fromTheme('document-import' if importing else 'document-export'), caption)
            button.clicked.connect(lambda _checked=False, mode=importing: self.portable_list(mode))
            button.hide()
            self.portable_buttons.append(button)
            footer.addWidget(button)
        self.retry_search=QPushButton(QIcon.fromTheme('view-refresh'),'Repetir consulta')
        self.retry_search.setAccessibleName('Repetir consulta nas fontes de aplicativos');self.retry_search.clicked.connect(self.repeat_repository_search);self.retry_search.hide();footer.addWidget(self.retry_search)
        help_button = QPushButton(QIcon.fromTheme('help-contents'), 'Ajuda')
        help_button.setToolTip('Abrir a ajuda desta página (F1)')
        help_button.clicked.connect(self.open_wiki)
        footer.addWidget(help_button)
        QShortcut(QKeySequence('F1'), self, activated=self.open_wiki)
        refresh=QPushButton(QIcon.fromTheme('view-refresh'),'Atualizar catálogo');refresh.clicked.connect(self.reload_catalog);footer.addWidget(refresh);body.addLayout(footer)
        self.links={}
        for caption,icon,data in [('Início','go-home',('catalog','')),('Biblioteca','applications-all',('installed','')),('Favoritos','rating',('favorites','')),('Downloads e histórico','folder-download',('downloads','')),('Atualizações','system-software-update',('updates','')),('Revisões de webapps','internet-web-browser',('web-updates','')),('Firmware','preferences-devices-cpu',('firmware','')),('Fontes','network-server',('sources','')),('Configurações','configure',('preferences',''))]:self.nav_item(caption,icon,data)
        self.nav_item('Lista de desejos', 'bookmarks-organize', ('wishlist', ''))
        if initial_mime:
            self.mime_type = initial_mime
            self.nav_item('Abrir tipo de arquivo', 'document-open', ('mime', ''))
        self.nav_item(store_discovery.CATEGORY, 'system-search', ('discovery', store_discovery.CATEGORY))
        for name, (icon, _) in store_collections.COLLECTIONS.items():
            self.nav_item('Coleção · ' + name, icon, ('collection', name))
        for category in sorted({item['category'] for item in self.base_entries}):self.nav_item(category,category_icon(category),('category',category))
        self.navigation.currentItemChanged.connect(self.navigate)
        old.deleteLater()
        self.ready = True
        self.navigation.setCurrentItem(self.links['mime:' if initial_mime else 'catalog:'])
        if not initial_mime:
            QTimer.singleShot(300, self.notify_wishes)

    def nav_item(self,caption,icon,data):
        height=self.fontMetrics().boundingRect(0,0,max(100,self.navigation_side.width()-76),2000,int(Qt.TextFlag.TextWordWrap),caption).height()+20
        item=QListWidgetItem(QIcon.fromTheme(icon),caption);item.setToolTip(caption);item.setData(Qt.ItemDataRole.UserRole,data);item.setSizeHint(QSize(150,max(42,height)));self.navigation.addItem(item);self.links[data[0]+':'+data[1]]=item

    def open_wiki(self):
        item = self.navigation.currentItem()
        key = item.data(Qt.ItemDataRole.UserRole)[0] if item else None
        guide = {'sources': 'fontes-loja', 'installed': 'migrar-aplicativos', 'web-updates': 'webapps'}.get(key, 'loja')
        if not QProcess.startDetached('linuxbr-wiki', [guide])[0]:
            QMessageBox.warning(self, 'Ajuda indisponível', 'Não foi possível abrir a Wiki do Linux BR.')

    def navigate(self,item,*_):
        if not item:return
        key,category=item.data(Qt.ItemDataRole.UserRole);self.only_favorites=key=='favorites'
        self.collection = category if key == 'collection' else None
        self.search_actions.setVisible(key not in ('sources','preferences','firmware','web-updates'))
        self.library_actions.setVisible(key == 'installed')
        for button in self.portable_buttons:
            button.setVisible(key == 'installed')
        if key in ('sources','preferences','firmware','web-updates'):
            self.capture_page()
            self.pages.setCurrentIndex({'sources':1,'preferences':2,'firmware':3,'web-updates':4}[key]);self.hero.setText(item.text());self.query.setEnabled(False);self.kind.setEnabled(False);self.category.setEnabled(False)
            self.package_format.setEnabled(False)
            for control in self.page_controls:
                control.hide()
            if key=='sources':self.sources.refresh()
            if key=='web-updates':self.web_updates.refresh()
            return
        self.pages.setCurrentIndex(0);self.query.setEnabled(True);self.kind.setEnabled(True);self.category.setEnabled(True)
        self.package_format.setEnabled(True)
        blockers = [QSignalBlocker(control) for control in (self.view, self.category, self.query)]
        self.view.setCurrentIndex(1 if key=='installed' else 0)
        self.category.setCurrentIndex(max(0,self.category.findData(category)));self.hero.setText({'installed':'Sua biblioteca\nAplicativos deste computador, programas Windows e perfis web.', 'favorites':'Seus favoritos\nAcesse os aplicativos que você marcou.', 'wishlist':'Sua lista de desejos\nAs preferências e os avisos ficam neste computador.', 'discovery':'Catálogo ampliado\nPesquise programas Linux, aplicativos Windows e webapps por nome.'}.get(key,'Encontre seu próximo aplicativo\nEscolha uma categoria ou pesquise nas fontes configuradas.'))
        if key == 'discovery':
            self.query.setFocus()
            reviewed = store_discovery.snapshot_date()
            if reviewed:
                self.hero.setText('Catálogo ampliado\nConsulta offline de ' + reviewed +
                                  ' · instalações e sites podem exigir internet.')
        if key == 'mime':
            self.hero.setText(f'Aplicativos para este tipo de arquivo\n{self.mime_type}')
            self.query.clear()
        if self.collection:
            self.category.setCurrentIndex(0)
            self.category.setEnabled(False)
            self.query.clear()
            self.hero.setText(item.text() + '\nAbra a ficha para revisar o aplicativo e escolher a instalação.')
        if key in ('updates','downloads'):
            self.open_updates() if key=='updates' else self.downloads()
        del blockers
        self.refresh()
        if key == 'installed':
            self.query_optional_inventory()
        self.refresh()

    def optional_sources_changed(self):
        self.optional_epoch += 1
        self.repository_cache.clear()
        self.repository_errors.clear()
        self.optional_entries = []
        self.optional_errors = []
        self.metadata_cache = {key: value for key, value in self.metadata_cache.items()
                               if not key.startswith(('snap:', 'brew:'))}
        if self.view.currentData() == 'installed':
            self.query_optional_inventory()
        if self.pages.currentIndex() == 1:
            self.sources.refresh()
        self.refresh()

    def query_optional_inventory(self):
        if self.optional_query or not any(store_optional.enabled(name) for name in store_optional.PROVIDERS):
            return
        epoch = self.optional_epoch
        task = Query(store_optional.inventory, self)
        self.optional_query = task
        self.queries.add(task)

        def loaded(value):
            if epoch == self.optional_epoch:
                self.optional_entries, self.optional_errors = value

        def finished():
            self.optional_query = None
            self.queries.discard(task)
            if self.view.currentData() == 'installed':
                if epoch != self.optional_epoch:
                    self.query_optional_inventory()
                self.refresh()
            task.deleteLater()

        task.result.connect(loaded)
        task.failed.connect(lambda _: loaded(([], ['Não foi possível consultar as fontes opcionais.'])))
        task.finished.connect(finished)
        task.start()

    def portable_list(self, importing, filename=None):
        import store_portable as portable
        if importing:
            if filename is None:
                filename, _ = QFileDialog.getOpenFileName(self, 'Importar lista de aplicativos', '', 'JSON (*.json)')
            if not filename:
                return
            callback = lambda: portable.review(portable.load(filename))
        else:
            callback = lambda: [(row, 'Exportável') for row in portable.exportable()]
        query = Query(callback, self)
        self.queries.add(query)
        query.result.connect(lambda rows: self.review_portable_list(rows, importing))
        query.failed.connect(lambda error: QMessageBox.warning(self, 'Lista de aplicativos', error))
        query.finished.connect(lambda: self.queries.discard(query))
        query.finished.connect(query.deleteLater)
        query.start()

    def review_portable_list(self, rows, importing):
        from store_operations import Operations
        from store_portable import INSTALLABLE, MANUAL, MAX_APPS, MAX_BYTES, install_request
        from store_sources import atomic_write

        if not rows:
            QMessageBox.information(self, 'Lista de aplicativos', 'Nenhum aplicativo elegível na lista.')
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Revisar reinstalação' if importing else 'Selecionar aplicativos para exportar')
        dialog.resize(740, 450)
        layout = QVBoxLayout(dialog)
        note = QLabel('A lista preserva origem e escopo de Flatpak, Snap e Homebrew. '
                      'Pacotes DEB, aplicativos web e programas Wine são referências para escolha manual.')
        note.setWordWrap(True)
        layout.addWidget(note)
        listing = QListWidget()
        listing.setWordWrap(True)
        layout.addWidget(listing)
        for row, state in rows:
            manager = {'flatpak': 'Flatpak', 'snap': 'Snap', 'brew': 'Homebrew',
                       'deb': 'DEB', 'web': 'Webapp', 'windows': 'Wine'}[row.get('manager', 'flatpak')]
            scope = 'sua conta' if row['scope'] == 'user' else 'sistema'
            version = row.get('version') or row.get('commit', '') or 'não informada'
            identity = f"{row.get('name', row['ref'])} · {manager} · {scope} · {row['origin']}"
            if row.get('manager') == 'snap':
                identity += f" · {row['channel']} · {row['confinement']}"
            entry = QListWidgetItem(f'{identity}\nVersão registrada {version}\n{state}')
            entry.setData(Qt.ItemDataRole.UserRole, row)
            if state == 'Exportável' or state.startswith(INSTALLABLE):
                entry.setFlags(entry.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                entry.setCheckState(Qt.CheckState.Unchecked)
            else:
                entry.setFlags(entry.flags() & ~Qt.ItemFlag.ItemIsUserCheckable)
            listing.addItem(entry)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText(
            'Adicionar selecionados à fila' if importing else 'Salvar seleção…')
        if importing:
            sources = buttons.addButton('Revisar fontes…', QDialogButtonBox.ButtonRole.ActionRole)
            sources.setIcon(QIcon.fromTheme('network-server'))
            def review_sources():
                dialog.reject()
                self.navigation.setCurrentItem(self.links['sources:'])
            sources.clicked.connect(review_sources)
            if any(row.get('manager') in MANUAL for row, _ in rows):
                search = buttons.addButton('Pesquisar na Loja', QDialogButtonBox.ButtonRole.ActionRole)
                search.setIcon(QIcon.fromTheme('edit-find'))

                def search_manual():
                    selected = listing.currentItem()
                    if not selected:
                        return
                    row = selected.data(Qt.ItemDataRole.UserRole)
                    manager = row.get('manager')
                    if manager not in MANUAL:
                        return
                    dialog.reject()
                    self.navigation.setCurrentItem(self.links['catalog:'])
                    self.kind.setCurrentIndex(self.kind.findData('linux' if manager == 'deb' else manager))
                    self.query.setText(row['ref'].split(':')[0] if manager == 'deb' else row['name'])

                def update_search(item, *_):
                    search.setEnabled(bool(item and item.data(Qt.ItemDataRole.UserRole).get('manager') in MANUAL))

                search.clicked.connect(search_manual)
                listing.currentItemChanged.connect(update_search)
                update_search(listing.currentItem())
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        selected = [entry.data(Qt.ItemDataRole.UserRole) for entry in
                    (listing.item(index) for index in range(listing.count()))
                    if entry.checkState() == Qt.CheckState.Checked]
        if not selected:
            return
        if len(selected) > MAX_APPS:
            QMessageBox.warning(self, 'Lista de aplicativos', 'Selecione até 200 aplicativos.')
            return
        if importing:
            requests = []
            for row in selected:
                classic = row.get('confinement') == 'classic'
                if classic and QMessageBox.question(self, 'Confirmar Snap classic',
                        f"Instalar “{row['ref']}” pela Snap Store em modo classic? Esse modo dá acesso ampliado "
                        'aos arquivos e recursos do sistema. Confirme somente se confiar no publicador.',
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                        QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
                    return
                requests.append(install_request(row, classic_confirmed=classic))
            if not hasattr(self, 'operations'):
                self.operations = Operations(self)
            if not self.operations.add_requests(requests):
                QMessageBox.information(self, 'Lista de aplicativos', 'Os aplicativos selecionados já estão na fila.')
            return
        filename, _ = QFileDialog.getSaveFileName(self, 'Salvar lista de aplicativos',
            str(Path.home() / 'linuxbr-aplicativos.json'), 'JSON (*.json)')
        if filename:
            try:
                data = (json.dumps(dict(schema=2, apps=selected), ensure_ascii=False, indent=2) + '\n').encode()
                if len(data) > MAX_BYTES:
                    raise ValueError('A lista excede o tamanho permitido. Selecione menos aplicativos.')
                atomic_write(Path(filename), data, 0o600)
            except (OSError, ValueError) as error:
                QMessageBox.warning(self, 'Lista de aplicativos', str(error))

    def refresh(self, *_):
        if not getattr(self,'ready',False):return
        if self.pages.currentIndex() != 0:
            return
        context = self.browse_context()
        section, query, kind, package_format, category = context
        if self.active_search and context != self.active_search[1]:
            self.active_search = None
            self.new_results.clear()
            self.seen_action.setEnabled(False)
        if context != self.last_browse_context:
            self.capture_page()
            self.result_page, previous, scroll = self.page_positions.get(context, (0, None, 0))
        elif self.page_changed:
            previous, scroll = None, 0
        else:
            previous, scroll = self.selected(), self.results.verticalScrollBar().value()
        self.last_browse_context = context
        self.page_changed = False
        extra=self.repository_cache.get(query,[])
        installed = self.view.currentData() == 'installed'
        optional = self.optional_entries if installed else extra
        self.entries = self.base_entries + [item for item in optional
            if not item.get('optional_target') or store_optional.enabled(item['optional_target']['manager'])]
        discovery_only = section == 'discovery' or category == store_discovery.CATEGORY
        wanted_ids = None
        use_discovery = False
        if self.collection:
            self.entries = store_collections.entries_for(self.base_entries, self.collection)
        elif section == 'mime':
            self.entries = store_mime.suggestions(self.mime_type, self.base_entries)
        elif section == 'wishlist':
            self.read_wishes()
            wanted_ids = {record['id'] for record in self.wishes.values()}
            self.entries = list(self.base_entries)
            try:
                self.entries += self.appimages.entries()
            except (OSError, ValueError):
                pass
            self.entries += self.missing_wishes(self.entries)
            use_discovery = True
        elif self.only_favorites:
            wanted_ids = self.favorites
        elif installed:
            self.entries = backend.installed_entries(self.entries)
            try:
                self.entries += self.appimages.entries()
            except (OSError, ValueError):
                pass
        else:
            use_discovery = bool(discovery_only or kind or package_format or category or len(query) >= 2)
        if not installed and not discovery_only:
            self.entries = store_collections.with_equivalents(self.entries, query)
        local, external = browse.result_set(self.entries, (query, kind, package_format, category),
                                            discovery_only and section != 'wishlist', use_discovery, wanted_ids)
        count = len(local) + len(external)
        self.result_page = max(0, min(self.result_page, browse.pages(count) - 1))
        super().refresh(matches=browse.page(local, external, self.result_page), previous=previous, scroll=scroll)
        self.show_page(count)
        local_only = discovery_only or self.collection is not None or section in ('wishlist', 'mime')
        errors = [] if local_only else self.optional_errors if installed else self.repository_errors.get(query,[])
        status = ' · consultando fontes…' if not local_only and query in self.requested else ' · consulta incompleta' if errors else ''
        new = len(self.new_results)
        self.count.setText(f'{count:,} '.replace(',', '.') + ('resultado' if count == 1 else 'resultados') +
                           (f' · {new} novos' if new else '') + status)
        self.count.setToolTip('\n'.join(errors));self.retry_search.setVisible(bool(errors));self.retry_search.setEnabled(query not in self.requested)
        self.repository_note.setText(' '.join(errors));self.repository_note.setVisible(bool(errors))
        card_width=max(228,min(420,self.fontMetrics().horizontalAdvance('Aplicativos e programas')+48))
        card_height=132 if self.compact.isChecked() else 148
        for index in range(self.results.count()):
            item=self.results.item(index);entry=item.data(Qt.ItemDataRole.UserRole);item.setData(Qt.ItemDataRole.AccessibleTextRole,entry['name']);card=QWidget();card.setFixedWidth(card_width);card.setAccessibleName(entry['name']);card.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents);card.setStyleSheet('background:transparent;');body=QVBoxLayout(card);body.setContentsMargins(16,12,16,10);header=QHBoxLayout();icon=QLabel();icon.setPixmap(item.icon().pixmap(40,40));icon.setObjectName('appIcon');header.addWidget(icon);header.addStretch()
            target = entry.get('optional_target')
            badge_text = entry.get('discovery_provider') if entry['kind'] == 'linux' else None
            badge = QLabel(store_optional.PROVIDERS[target['manager']][0] if target else
                           badge_text or {'linux':'Linux','web':'Web','windows':'Windows'}[entry['kind']])
            header.addWidget(badge);body.addLayout(header)
            name=QLabel(entry['name']);name.setTextFormat(Qt.TextFormat.PlainText);name.setWordWrap(True);name.setStyleSheet('font-weight:600;');body.addWidget(name);label=QLabel(('Novo · ' if entry['id'] in self.new_results else '') + entry['category']);label.setTextFormat(Qt.TextFormat.PlainText);label.setWordWrap(True);body.addWidget(label);body.addStretch();item.setToolTip(entry['name']+'\n'+entry['description']);self.results.setItemWidget(item,card)
            card_height=max(card_height,body.totalHeightForWidth(card_width))
        for index in range(self.results.count()):self.results.item(index).setSizeHint(QSize(card_width,card_height))
        self.results.setGridSize(QSize(card_width+10,card_height+10))
        self.results.doItemsLayout()
        self.results.verticalScrollBar().setValue(scroll)
        if 2<=len(query)<=100 and not installed and not local_only and not self.only_favorites and query not in self.repository_cache and query not in self.requested:self.search_timer.start()

    def start_repository_search(self):
        query=self.query.text().strip()
        if self.collection or self.browse_context()[0] in ('discovery', 'wishlist', 'mime') or self.category.currentData() == store_discovery.CATEGORY:return
        if len(self.queries)>=2:self.search_timer.start();return
        if query in self.requested or query in self.repository_cache or len(query)<2:return
        epoch = self.optional_epoch
        self.requested.add(query);task=Query(lambda:store_repository.search(query,with_status=True),self);self.queries.add(task)
        def loaded(value):
            self.requested.discard(query)
            if epoch != self.optional_epoch:
                if self.query.text().strip() == query:
                    self.refresh()
                return
            rows=value.get('rows',[]) if isinstance(value,dict) else value
            self.repository_errors[query]=value.get('errors',[]) if isinstance(value,dict) else []
            self.repository_cache[query]=rows;self.requested.discard(query)
            while len(self.repository_cache)>40:
                oldest=next(iter(self.repository_cache));self.repository_cache.pop(oldest);self.repository_errors.pop(oldest,None)
            if self.query.text().strip()==query:self.refresh()
        task.result.connect(loaded);task.failed.connect(lambda _:loaded(dict(rows=[],errors=['A consulta não terminou. Confira as fontes e tente novamente.'])));task.finished.connect(lambda:self.queries.discard(task));task.finished.connect(task.deleteLater);task.start()

    def repeat_repository_search(self):
        query=self.query.text().strip()
        if query in self.requested:return
        self.repository_cache.pop(query,None);self.repository_errors.pop(query,None)
        self.start_repository_search();self.refresh()

    def select(self,*args):
        super().select(*args)
        if not getattr(self,'ready',False):return
        item=self.selected();self.favorite.setVisible(bool(item));self.favorite.setText('Remover favorito' if item and item['id'] in self.favorites else 'Favoritar')
        self.wish.setVisible(bool(item))
        self.wish.setText('Editar na lista de desejos…' if item and browse.identity(item) in self.wishes
                          else 'Adicionar à lista de desejos…')
        self.conditions.setVisible(bool(store_conditions.changes(item)))
        self.correct_record.setVisible(store_conditions.correctable(item))
        self.product_formats.setVisible(bool(store_products.key(item)))
        self.stage_install.setVisible(bool(item and item.get('kind') == 'linux'))
        self.compare_pick.setEnabled(bool(item) and (item['id'] in self.comparison_entries or len(self.comparison_entries) < 3))
        self.compare_pick.setText('Remover da comparação' if item and item['id'] in self.comparison_entries else 'Adicionar para comparar')
        self.compare_show.setText(f'Comparar ({len(self.comparison_entries)})')
        self.compare_show.setEnabled(len(self.comparison_entries) >= 2)
        self.source.setVisible(not bool(item and item.get('discovery_provider')))
        if item and item.get('discovery_provider'):
            self.favorite.hide()
            self.show_metadata(self.metadata_for(item))
            if item['kind'] != 'web':
                self.website.hide()
                self.primary.setText('Consultar manifesto ' + item['discovery_provider'] if item['kind'] == 'windows' else 'Consultar fonte do pacote')
                self.primary.setIcon(QIcon.fromTheme('internet-web-browser'))
            if item['kind'] == 'linux':
                self.manage_native.hide()
                self.stage_install.hide()
        target = item.get('optional_target') if item else None
        if item and item.get('lifecycle') and not target:
            self.stage_install.hide()
            self.manage_native.hide()
            self.primary.setText('Consultar descontinuação')
        if target and self.primary.text() == 'Instalar aplicativo…':
            if target['installed']:
                self.primary.setText('Gerenciar aplicativo…')
            elif target.get('blocked_reason'):
                self.primary.setText('Ver requisitos do Snap…')
        self.note.setText(self.note.text().replace('O Discover oferece outras fontes e pacotes.','Consulte as fontes configuradas na Loja.'))
        self.metadata.setText(self.metadata.text().replace('ou o Discover','na origem da instalação'))
        if self.primary.text().startswith('Baixar instalador'):
            self.primary.setToolTip(self.primary.text());self.primary.setText('Baixar instalador…')
        details=self.metadata_cache.get(item['id'],{}) if item else {};self.license_button.setVisible(bool(details.get('copyright_file')))
        if details:self.show_metadata(details)
        self.select_library(item)
        if item and item.get('missing_wish'):
            for button in (self.primary, self.website, self.manage_native, self.stage_install, self.installer,
                           self.favorite, self.product_formats, self.migrate, self.compatibility):
                button.hide()
        if not item:
            message = ('Ainda não há aplicativos associados a este tipo no catálogo local.'
                       if self.mime_type and self.browse_context()[0] == 'mime'
                       else 'Tente outro nome, finalidade ou categoria.')
            self.description.setText(message)

    def activate(self):
        item = self.selected()
        if item and item.get('missing_wish'):
            return
        if item and item.get('appimage_id'):
            self.library_task('Abrir AppImage', lambda: self.appimages.launch(item['appimage_id']), lambda _: None)
            return
        if item and item.get('lifecycle') and not item.get('optional_target'):
            self.open_source()
            return
        if item and item.get('discovery_provider') and item['kind'] == 'linux':
            self.open_source()
            return
        super().activate()

    def toggle_comparison(self):
        item = self.selected()
        if not item:
            return
        if item['id'] in self.comparison_entries:
            del self.comparison_entries[item['id']]
        elif len(self.comparison_entries) < 3:
            self.comparison_entries[item['id']] = item.copy()
        self.select()

    def show_comparison(self):
        from PyQt6.QtWidgets import QHeaderView, QTableWidget, QTableWidgetItem

        entries = list(self.comparison_entries.values())
        if len(entries) < 2:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Comparar aplicativos')
        dialog.resize(865, 460)
        layout = QVBoxLayout(dialog)
        fields = ['Licença', 'Idioma', 'Requisitos', 'Uso offline', 'Formatos de arquivo']
        listing = QTableWidget(len(fields), len(entries), dialog)
        listing.setAccessibleName('Comparação de aplicativos selecionados')
        listing.setVerticalHeaderLabels(fields)
        listing.setHorizontalHeaderLabels([entry['name'] for entry in entries])
        listing.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        listing.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for column, entry in enumerate(entries):
            values = store_products.comparison(entry, self.metadata_cache.get(entry['id'], {}))
            for row, value in enumerate(values):
                listing.setItem(row, column, QTableWidgetItem(value))
        listing.resizeRowsToContents()
        layout.addWidget(listing)
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        controls.rejected.connect(dialog.reject)
        clear = controls.addButton('Limpar seleção', QDialogButtonBox.ButtonRole.ResetRole)
        clear.clicked.connect(dialog.accept)
        layout.addWidget(controls)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.comparison_entries.clear()
            self.select()

    def show_product_formats(self):
        product = store_products.key(self.selected())
        if not product:
            return
        from PyQt6.QtWidgets import QHeaderView, QTableWidget, QTableWidgetItem
        from PyQt6.QtGui import QDesktopServices
        from PyQt6.QtCore import QUrl

        rows = list(store_products.variants(product, self.base_entries))
        for option in self.optional_entries:
            target = option.get('optional_target') or {}
            if store_products.key(option) == product:
                for index, (format_name, item) in enumerate(rows):
                    if store_products.FORMATS.get(target.get('manager')) == format_name:
                        rows[index] = format_name, dict(item, **option)
                        break
        dialog = QDialog(self)
        name = store_products.PRODUCTS[product]['name']
        dialog.setWindowTitle(name + ' — formatos e origens')
        dialog.resize(720, 385)
        body = QVBoxLayout(dialog)
        title = QLabel(name)
        title.setStyleSheet('font-size: 20px; font-weight: 600')
        body.addWidget(title)
        listing = QTableWidget(len(rows), 4)
        listing.setHorizontalHeaderLabels(['Formato', 'Origem', 'Identificador ou edição', 'Mantenedor / verificação'])
        listing.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        listing.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        listing.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        listing.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        for index, (format_name, item) in enumerate(rows):
            provenance = ' · '.join(filter(None, (item.get('publisher'), item.get('source_verification'))))
            values = (format_name, item.get('discovery_provider') or 'Site do fornecedor',
                      item.get('discovery_id') or item['name'], provenance or 'Consultar origem')
            for column, value in enumerate(values):
                listing.setItem(index, column, QTableWidgetItem(value))
        body.addWidget(listing)
        note = QLabel('A fonte informa disponibilidade, mantenedor e verificação de integridade do formato escolhido.')
        note.setWordWrap(True)
        body.addWidget(note)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText('Fechar')
        buttons.rejected.connect(dialog.reject)
        website = buttons.addButton('Consultar origem', QDialogButtonBox.ButtonRole.ActionRole)
        website.setEnabled(bool(rows))
        website.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl(rows[listing.currentRow()][1]['source'])) if listing.currentRow() >= 0 else None)
        native = next((item for item in self.base_entries if item['id'] == product), None)
        if native:
            manage = buttons.addButton('Gerenciar formatos Linux…', QDialogButtonBox.ButtonRole.ActionRole)
            def manage_native():
                dialog.accept()
                if not hasattr(self, 'operations'):
                    from store_operations import Operations
                    self.operations = Operations(self)
                self.operations.set_item(native)
            manage.clicked.connect(manage_native)
        body.addWidget(buttons)
        if rows:
            listing.selectRow(0)
        dialog.exec()

    def stage_selected_install(self):
        item = self.selected()
        if not item:
            return
        job = Query(lambda: backend.package_targets(item), self)
        self.queries.add(job)
        self.stage_install.setEnabled(False)
        job.result.connect(lambda targets: self.choose_install_target(item, targets))
        job.failed.connect(lambda detail: QMessageBox.warning(self, 'Consulta indisponível', detail))
        job.finished.connect(lambda: self.stage_install.setEnabled(True))
        job.finished.connect(lambda: self.queries.discard(job))
        job.finished.connect(job.deleteLater)
        job.start()

    def choose_install_target(self, item, targets):
        from store_transactions import checked_request
        eligible = [target for target in targets if not target['installed'] and not target.get('blocked_reason')]
        if not eligible:
            QMessageBox.information(self, 'Fila de instalação', 'Nenhuma origem disponível para instalar este aplicativo.')
            return
        labels = [target['label'] for target in eligible]
        label, ok = QInputDialog.getItem(self, 'Origem da instalação', item['name'], labels, editable=False)
        if not ok:
            return
        target = eligible[labels.index(label)]
        try:
            request = checked_request(dict(target, action='install', name=target.get('name', item['name'])))
        except ValueError as error:
            QMessageBox.warning(self, 'Instalação não identificada', str(error))
            return
        key = tuple(request[field] for field in ('manager', 'target', 'scope', 'origin'))
        self.pending_installs[key] = (request, label)
        self.update_install_queue()

    def update_install_queue(self):
        count = len(self.pending_installs)
        self.review_installs.setText(f'Revisar fila ({count})')
        self.review_installs.setEnabled(count > 0)

    def review_install_queue(self):
        from store_operations import Operations
        dialog = QDialog(self)
        dialog.setWindowTitle('Fila de instalação')
        dialog.resize(680, 460)
        body = QVBoxLayout(dialog)
        note = QLabel('Revise as origens. Retire da fila os itens que não deseja instalar agora.')
        note.setWordWrap(True)
        body.addWidget(note)
        listing = QListWidget()
        listing.setAccessibleName('Aplicativos na fila')
        listing.setWordWrap(True)
        for key, (request, label) in self.pending_installs.items():
            row = QListWidgetItem(f'{request["name"]}\n{label}')
            row.setData(Qt.ItemDataRole.UserRole, key)
            listing.addItem(row)
        body.addWidget(listing)
        actions = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        actions.button(QDialogButtonBox.StandardButton.Ok).setText('Confirmar instalações')
        actions.button(QDialogButtonBox.StandardButton.Cancel).setText('Cancelar')
        actions.button(QDialogButtonBox.StandardButton.Ok).setEnabled(listing.count() > 0)
        for button in actions.buttons():
            button.setAutoDefault(False)
        actions.accepted.connect(dialog.accept)
        actions.rejected.connect(dialog.reject)
        remove = actions.addButton('Retirar selecionado', QDialogButtonBox.ButtonRole.ActionRole)
        remove.setAutoDefault(False)
        remove.setEnabled(False)
        listing.currentRowChanged.connect(lambda row: remove.setEnabled(row >= 0))

        def remove_selected():
            row = listing.currentRow()
            if row < 0:
                return
            key = tuple(listing.takeItem(row).data(Qt.ItemDataRole.UserRole))
            self.pending_installs.pop(key, None)
            self.update_install_queue()
            actions.button(QDialogButtonBox.StandardButton.Ok).setEnabled(listing.count() > 0)

        remove.clicked.connect(remove_selected)
        body.addWidget(actions)
        listing.setCurrentRow(0)
        listing.setFocus()
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        requests = []
        for request, label in self.pending_installs.values():
            request = request.copy()
            if request['manager'] == 'snap' and request.get('confinement') == 'classic':
                if QMessageBox.question(self, 'Confirmar Snap classic',
                        f'{label}\n\nO modo classic permite acesso ampliado aos arquivos e recursos do sistema. Continuar?',
                        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                        QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
                    return
                request['classic_confirmed'] = True
            requests.append(request)
        if not hasattr(self, 'operations'):
            self.operations = Operations(self)
        self.operations.add_requests(requests)
        self.pending_installs.clear()
        self.update_install_queue()

    def metadata_for(self,item):
        if item.get('missing_wish'):
            return dict(type=backend.KINDS[item['kind']], origin=item['source'], version='Indisponível', size='Indisponível')
        if item.get('appimage_id'):
            return dict(type='Linux · AppImage', origin=item['source'], version=item['appimage_version'],
                        size=f"{item['appimage_size'] / (1024 ** 2):.1f} MiB")
        provider = item.get('discovery_provider')
        if provider:
            from store_format_tests import discovery_assessment
            return dict(type=backend.KINDS[item['kind']], origin=provider,
                        version='Consulte a fonte', size='Consulte a fonte',
                        compatibility=discovery_assessment(item))
        identifier=item['id'];basic=dict(type=backend.KINDS[item['kind']],origin=item.get('source','Não informada'),version='Consultando metadados locais…',size='Consultando metadados locais…')
        if identifier in self.metadata_cache:return self.metadata_cache[identifier]
        if self.ready and identifier not in self.metadata_requested:
            self.metadata_requested.add(identifier);task=Query(lambda:backend.package_metadata(item),self);self.queries.add(task)
            def loaded(value):
                self.metadata_cache[identifier]=value;self.metadata_requested.discard(identifier)
                current=self.selected()
                if current and current['id']==identifier:self.show_metadata(value)
            task.result.connect(loaded);task.failed.connect(lambda _:loaded(dict(basic,version='Metadados não disponíveis.',size='Não informado.')));task.finished.connect(lambda:self.queries.discard(task));task.finished.connect(task.deleteLater);task.start()
        return basic

    def show_metadata(self,details):
        fields=[('type','Tipo'),('origin','Origem'),('version','Versão'),('size','Tamanho'),('publisher','Fornecedor / mantenedor'),('license','Licença')]
        if details.get('compatibility'):fields.append(('compatibility','Compatibilidade'))
        self.metadata.setText('\n'.join(label+': '+details.get(key,'Não informado.') for key,label in fields))
        self.license_button.setVisible(bool(details.get('copyright_file')))

    def show_license(self):
        from PyQt6.QtWidgets import QDialog,QPlainTextEdit,QDialogButtonBox
        item=self.selected();path=self.metadata_cache.get(item['id'],{}).get('copyright_file') if item else None
        if not path:return
        try:
            if not Path(path).is_relative_to('/usr/share/doc'):raise ValueError('Caminho de licença inválido.')
            with Path(path).open(encoding='utf-8',errors='replace') as stream:text=stream.read(1048576)
            dialog=QDialog(self);dialog.setWindowTitle('Licenças de '+item['name']);dialog.resize(800,600);body=QVBoxLayout(dialog);view=QPlainTextEdit(text);view.setReadOnly(True);body.addWidget(view);buttons=QDialogButtonBox(QDialogButtonBox.StandardButton.Close);buttons.rejected.connect(dialog.reject);body.addWidget(buttons);dialog.exec()
        except (OSError,ValueError) as error:QMessageBox.warning(self,'Licença não disponível',str(error))

    def show_conditions(self):
        item = self.selected()
        changes = store_conditions.changes(item)
        if not changes:
            return
        dialog = QDialog(self)
        dialog.setWindowTitle('Mudanças de licença e cobrança')
        dialog.resize(500, 300)
        layout = QVBoxLayout(dialog)
        for row in changes:
            heading = QLabel(f"{row['kind']} · {row['display_date']} · {row['publisher']}")
            heading.setTextFormat(Qt.TextFormat.PlainText)
            layout.addWidget(heading)
            description = QLabel(row['summary'])
            description.setTextFormat(Qt.TextFormat.PlainText)
            description.setWordWrap(True)
            layout.addWidget(description)
            link = QPushButton(QIcon.fromTheme('internet-web-browser'), f"Consultar publicação de {row['publisher']}")
            link.clicked.connect(lambda _checked=False, source=row['source']: QDesktopServices.openUrl(QUrl(source)))
            layout.addWidget(link)
        layout.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.button(QDialogButtonBox.StandardButton.Close).setText('Fechar')
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def suggest_correction(self):
        item = self.selected()
        if not store_conditions.correctable(item):
            return
        params = urlencode(dict(corrigir='1', kind=item['kind'], name=item['name'],
                                app=item.get('discovery_id') or item.get('signed_app') or item['id'],
                                reference=item.get('url') or item['source']))
        if not QDesktopServices.openUrl(QUrl('https://linuxbr.homedeveloper.com.br/loja/?' + params)):
            QMessageBox.warning(self, 'Sugerir correção', 'Não foi possível abrir o formulário da Loja.')

    def refresh_icons(self):
        super().refresh_icons()
        if not getattr(self,'ready',False):return
        for i in range(self.results.count()):
            item=self.results.item(i);card=self.results.itemWidget(item)
            if card:
                label=card.findChild(QLabel,'appIcon')
                if label:label.setPixmap(item.icon().pixmap(40,40))

    def save_preferences(self,*_):
        if not getattr(self,'ready',False):return
        from store_sources import atomic_write
        self.preferences.update(favorites=sorted(self.favorites),compact=self.compact.isChecked());self.preferences_path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        atomic_write(self.preferences_path,json.dumps(self.preferences).encode(),0o600)
        self.refresh()

    def toggle_favorite(self):
        item=self.selected()
        if not item:return
        if item['id'] in self.favorites:self.favorites.remove(item['id'])
        else:self.favorites.add(item['id'])
        self.save_preferences();self.select()

    def reload_catalog(self):
        self.base_entries=backend.catalog()+catalog_sources.entries();self.repository_cache.clear();self.repository_errors.clear()
        store_discovery.index.cache_clear()
        store_discovery.rows.cache_clear()
        store_discovery.search.cache_clear()
        store_products.discovered.cache_clear()
        current=self.category.currentData();self.category.blockSignals(True)
        for index in range(self.navigation.count()-1,-1,-1):
            item=self.navigation.item(index);kind,value=item.data(Qt.ItemDataRole.UserRole)
            if kind=='category':self.links.pop(kind+':'+value,None);self.navigation.takeItem(index)
        for category in sorted({item['category'] for item in self.base_entries}):
            if self.category.findData(category)<0:self.category.addItem(category,category)
            self.nav_item(category,category_icon(category),('category',category))
        self.category.setCurrentIndex(max(0,self.category.findData(current)));self.category.blockSignals(False);self.refresh()
        self.notify_wishes()

    def downloads(self):
        from store_operations import Operations
        if not hasattr(self,'operations'):self.operations=Operations(self)
        self.operations.show_history();self.operations.show();self.operations.raise_()

    def firmware(self,command):
        if command[-1]=='update' and QMessageBox.question(self,'Atualizar firmware','O fwupd apresentará as atualizações disponíveis. Mantenha o computador ligado e conectado à energia. Continuar?',QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.Cancel,QMessageBox.StandardButton.Cancel)!=QMessageBox.StandardButton.Yes:return
        dialog=Command('Firmware dos dispositivos',command,self);self.dialogs.append(dialog)

    def closeEvent(self,event):
        if self.queries or self.sources.jobs or self.firmware_page.jobs or self.web_updates.jobs or any(d.process.state()!=d.process.ProcessState.NotRunning for d in self.dialogs+self.sources.commands+self.firmware_page.commands if not __import__('PyQt6.sip',fromlist=['isdeleted']).isdeleted(d)):
            event.ignore();QMessageBox.information(self,'Operação em andamento','Aguarde a consulta ou a operação concluir antes de fechar.');return
        super().closeEvent(event)


def open_store_link(window, value):
    from store_links import parse_link, find_entry
    try:
        source, identifier = parse_link(value)
        entry = find_entry(window.base_entries, source, identifier)
        if entry is None:
            window.navigation.setCurrentItem(window.links['sources:'])
            QMessageBox.information(window, 'Aplicativo não encontrado',
                'O aplicativo não está nos catálogos habilitados deste computador. Confira e atualize as fontes da Loja. Nenhuma fonte foi adicionada pelo link.')
            return
        if source == 'linuxbr-discovery':
            window.navigation.setCurrentItem(window.links['discovery:' + store_discovery.CATEGORY])
            controls = (window.query, window.kind, window.package_format, window.category)
            blockers = [QSignalBlocker(control) for control in controls]
            window.query.setText(entry['name'])
            for control, value in zip(controls[1:], (entry['kind'], entry['package_format'], store_discovery.CATEGORY)):
                control.setCurrentIndex(max(0, control.findData(value)))
            del blockers
            window.refresh()
            context = window.browse_context()
            _, found = window.snapshot(context)
            position = next((index for index, row in enumerate(found) if browse.entry_id(row) == entry['id']), None)
            if position is not None:
                page, index = divmod(position, browse.PAGE_SIZE)
                window.turn_page(page - window.result_page)
                window.results.setCurrentRow(index)
            return
        window.navigation.setCurrentItem(window.links['catalog:'])
        window.query.setText(entry['name'])
        for index in range(window.results.count()):
            if window.results.item(index).data(Qt.ItemDataRole.UserRole)['id'] == entry['id']:
                window.results.setCurrentRow(index)
                break
    except ValueError as error:
        QMessageBox.warning(window, 'Link da Loja', str(error))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('uri',nargs='?');parser.add_argument('--installed',action='store_true');parser.add_argument('--updates',action='store_true');parser.add_argument('--sources',action='store_true');parser.add_argument('--firmware',action='store_true');parser.add_argument('--search',default='')
    parser.add_argument('--importar-lista', metavar='ARQUIVO', help='Revisar uma lista portátil de aplicativos.')
    parser.add_argument('--abrir-appimage', metavar='ATALHO', help='Abrir um AppImage registrado na biblioteca.')
    mime = parser.add_mutually_exclusive_group()
    mime.add_argument('--mime', metavar='TIPO', help='Buscar aplicativos para o tipo MIME informado.')
    mime.add_argument('--mime-do-arquivo', metavar='ARQUIVO', help='Detectar o tipo MIME no computador e buscar aplicativos.')
    args=parser.parse_args()
    app=QApplication(sys.argv);app.setDesktopFileName('linuxbr-store')
    if not QIcon.themeName():QIcon.setThemeName('breeze')
    if args.abrir_appimage:
        from store_appimages import AppImages
        try:
            AppImages().launch(args.abrir_appimage)
        except (OSError, ValueError) as error:
            QMessageBox.warning(None, 'Abrir AppImage', str(error))
            sys.exit(1)
        sys.exit(0)
    initial_mime = args.mime or ''
    if args.mime_do_arquivo:
        path = Path(args.mime_do_arquivo)
        if not path.is_file():
            parser.error('Escolha um arquivo local existente.')
        initial_mime = QMimeDatabase().mimeTypeForFile(str(path)).name()
    if initial_mime:
        try:
            initial_mime = store_mime.normalized(initial_mime)
        except ValueError as error:
            parser.error(str(error))
    window=Window(initial_mime);window.show()
    if args.search:window.query.setText(args.search)
    for flag,key in [(args.installed,'installed'),(args.updates,'updates'),(args.sources,'sources'),(args.firmware,'firmware')]:
        if flag:window.navigation.setCurrentItem(window.links[key+':'])
    if args.uri:QTimer.singleShot(0,lambda:open_store_link(window,args.uri))
    if args.importar_lista:
        window.navigation.setCurrentItem(window.links['installed:'])
        QTimer.singleShot(0, lambda: window.portable_list(True, args.importar_lista))
    sys.exit(app.exec())
