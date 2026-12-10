"""Pinned file lists and personal desktop notes."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
from uuid import UUID, uuid4

from PyQt6.QtCore import Qt, QTimer, pyqtClassInfo, pyqtSlot
from PyQt6.QtDBus import QDBusConnection, QDBusMessage
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QApplication, QCheckBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout,
                             QLineEdit, QListWidget, QListWidgetItem, QPlainTextEdit, QVBoxLayout)

from file_tools import message, plain_label
from file_workflows import button, confirm
from file_workflows_backend import State
from quick_commands import APP_ID
from visual_style import BUTTONS


def desktop_state():
    base = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share'))
    return State(base / 'linuxbr/produtividade')


def valid_application(application):
    if not isinstance(application, str) or len(application) > 250 or not APP_ID.fullmatch(application):
        raise ValueError('Selecione um aplicativo instalado.')
    return application


def application_info(application):
    from gi.repository import Gio
    app = Gio.DesktopAppInfo.new(valid_application(application))
    if app is None:
        raise ValueError('Este aplicativo não está disponível no sistema.')
    return app


def valid_token(token):
    try:
        if len(token) == 32 and UUID(hex=token).hex == token:
            return token
    except (TypeError, ValueError):
        pass
    raise ValueError('Atalho inválido.')


class QuickList:
    def __init__(self, application, state=None):
        self.application = valid_application(application)
        self.state = state or desktop_state()

    def items(self):
        return self.state.read().get('quicklists', {}).get(self.application, {})

    def add(self, paths):
        selected = [Path(path).resolve(strict=True) for path in paths]
        if any(not (path.is_file() or path.is_dir()) for path in selected):
            raise ValueError('Escolha arquivos comuns ou pastas locais.')
        with self.state.update() as value:
            members = value.setdefault('quicklists', {}).setdefault(self.application, {})
            previous = set(members.values())
            additional = sorted({str(path) for path in selected} - previous)
            if len(members) + len(additional) > 24:
                raise ValueError('A lista aceita até 24 arquivos e pastas.')
            members.update({uuid4().hex: path for path in additional})

    def remove(self, token):
        with self.state.update() as value:
            members = value.setdefault('quicklists', {}).setdefault(self.application, {})
            members.pop(valid_token(token), None)

    def open(self, token):
        from gi.repository import Gio
        target = self.items().get(valid_token(token), '')
        if not target:
            raise ValueError('O item foi removido da lista rápida.')
        path = Path(target)
        if not (path.is_file() or path.is_dir()):
            raise ValueError('O arquivo ou pasta está indisponível.')
        app = application_info(self.application)
        if path.is_dir():
            Gio.AppInfo.launch_default_for_uri(path.as_uri(), None)
        elif app.supports_files() or app.supports_uris():
            if not app.launch([Gio.File.new_for_path(str(path))], None):
                raise ValueError('O aplicativo não confirmou a abertura do arquivo.')
        else:
            raise ValueError('Este aplicativo não anuncia suporte a abrir um arquivo pelo atalho.')

    def json_items(self):
        return [{'id': key, 'name': Path(path).name or '/', 'folder': Path(path).is_dir()}
                for key, path in self.items().items()]


class QuickListDialog(QDialog):
    def __init__(self, application):
        super().__init__()
        self.model = QuickList(application)
        app = application_info(application)
        self.setWindowTitle(f'Lista rápida · {app.get_display_name()}')
        self.setWindowIcon(QIcon.fromTheme('pin'))
        self.resize(650, 385)
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label('Fixe documentos e pastas neste aplicativo. As pastas abrem no Explorador.'))
        self.items = QListWidget()
        self.items.itemActivated.connect(self.open)
        layout.addWidget(self.items, 1)
        row = QHBoxLayout()
        row.addWidget(button('Fixar arquivos…', 'document-open', self.add_files))
        row.addWidget(button('Fixar pasta…', 'folder-open', self.add_folder))
        row.addWidget(button('Remover da lista', 'window-unpin', self.remove))
        row.addStretch(1)
        row.addWidget(button('Fechar', 'window-close', self.accept))
        layout.addLayout(row)
        self.refresh()

    def refresh(self):
        self.items.clear()
        for key, path in self.model.items().items():
            item = QListWidgetItem(QIcon.fromTheme('folder' if Path(path).is_dir() else 'text-x-generic'), path)
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.items.addItem(item)

    def add_files(self):
        paths, _ = QFileDialog.getOpenFileNames(self, 'Escolher documentos', str(Path.home()))
        self.add_paths(paths)

    def add_folder(self):
        choice = QFileDialog.getExistingDirectory(self, 'Escolher pasta', str(Path.home()))
        if choice:
            self.add_paths([choice])

    def add_paths(self, paths):
        if not paths:
            return
        try:
            self.model.add(paths)
            self.refresh()
        except (OSError, ValueError) as error:
            message(self, 'Lista rápida', str(error), warning=True)

    def remove(self):
        if item := self.items.currentItem():
            self.model.remove(item.data(Qt.ItemDataRole.UserRole))
            self.refresh()

    def open(self, item):
        try:
            self.model.open(item.data(Qt.ItemDataRole.UserRole))
        except Exception as error:
            message(self, 'Lista rápida', str(error), warning=True)


class NoteStore:
    def __init__(self, state=None):
        self.state = state or desktop_state()

    def list(self):
        return self.state.read().get('notes', {})

    def create(self):
        with self.state.update() as state:
            notes = state.setdefault('notes', {})
            if len(notes) >= 250:
                raise ValueError('O limite é de 250 rascunhos. Exclua um para criar outro.')
            identifier = uuid4().hex
            notes[identifier] = {'title': '', 'text': '', 'shown': True, 'on_top': False}
            return identifier

    def change(self, identifier, **changes):
        limits = {'title': 100, 'text': 200_000}
        if not changes or not changes.keys() <= {'title', 'text', 'shown', 'on_top'}:
            raise ValueError('Alteração de rascunho desconhecida.')
        for name, value in changes.items():
            if name in limits and (not isinstance(value, str) or len(value) > limits[name]):
                raise ValueError('O texto excede o tamanho aceito.')
            if name in ('shown', 'on_top') and type(value) is not bool:
                raise ValueError('Estado de rascunho inválido.')
        with self.state.update() as state:
            state['notes'][valid_token(identifier)].update(changes)

    def delete(self, identifier):
        with self.state.update() as state:
            state.setdefault('notes', {}).pop(valid_token(identifier), None)


class Note(QDialog):
    def __init__(self, owner, identifier, value):
        super().__init__()
        self.owner, self.identifier = owner, identifier
        self.resize(360, 285)
        self.setWindowIcon(QIcon.fromTheme('accessories-text-editor'))
        self.setWindowTitle(value['title'] or 'Rascunho')
        layout = QVBoxLayout(self)
        self.title = QLineEdit(value['title'])
        self.title.setMaxLength(100)
        self.title.setPlaceholderText('Título do rascunho')
        self.title.setAccessibleName('Título')
        layout.addWidget(self.title)
        self.text = QPlainTextEdit(value['text'])
        self.text.setPlaceholderText('Escreva seu rascunho')
        self.text.setAccessibleName('Conteúdo do rascunho')
        layout.addWidget(self.text, 1)
        row = QHBoxLayout()
        self.on_top = QCheckBox('Sempre visível')
        self.on_top.setChecked(value['on_top'])
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, value['on_top'])
        row.addWidget(self.on_top)
        row.addStretch(1)
        row.addWidget(button('Ocultar', 'window-minimize', self.close))
        layout.addLayout(row)
        self.autosave = QTimer(self)
        self.autosave.setInterval(350)
        self.autosave.setSingleShot(True)
        self.autosave.timeout.connect(self.save)
        self.title.textChanged.connect(self.schedule)
        self.text.textChanged.connect(self.schedule)
        self.on_top.toggled.connect(self.change_level)
        self.deleting = False

    def schedule(self, *_):
        if len(self.text.toPlainText()) > 200_000:
            self.text.undo()
            self.owner.status.setText('O rascunho atingiu o limite de 200.000 caracteres.')
            return
        self.autosave.start()

    def save(self):
        self.autosave.stop()
        if self.deleting:
            return
        try:
            self.owner.store.change(self.identifier, title=self.title.text(), text=self.text.toPlainText(),
                                    on_top=self.on_top.isChecked())
            self.setWindowTitle(self.title.text() or 'Rascunho')
            self.owner.status.setText('Rascunho salvo.')
            self.owner.refresh()
        except (OSError, KeyError, ValueError) as error:
            self.owner.status.setText(f'Não foi possível salvar. {error}')

    def change_level(self, enabled):
        visible = self.isVisible()
        self.setWindowFlag(Qt.WindowType.WindowStaysOnTopHint, enabled)
        if visible:
            self.show()
        self.save()

    def closeEvent(self, event):
        if not self.deleting:
            self.save()
            if not self.owner.exiting:
                self.owner.set_shown(self.identifier, False)
        super().closeEvent(event)


NOTES_DBUS = 'org.linuxbr.Notas'


@pyqtClassInfo('D-Bus Interface', NOTES_DBUS)
class Notes(QDialog):
    def __init__(self, model=None):
        super().__init__()
        self.store = model or NoteStore()
        self.windows = {}
        self.exiting = False
        self.setWindowTitle('Rascunhos')
        self.setWindowIcon(QIcon.fromTheme('accessories-text-editor'))
        self.resize(660, 470)
        layout = QVBoxLayout(self)
        self.search = QLineEdit()
        self.search.setPlaceholderText('Pesquisar no título ou no conteúdo')
        self.search.setAccessibleName('Pesquisar rascunhos')
        self.search.textChanged.connect(self.refresh)
        layout.addWidget(self.search)
        self.items = QListWidget()
        self.items.itemActivated.connect(self.show_item)
        layout.addWidget(self.items, 1)
        row = QHBoxLayout()
        row.addWidget(button('Novo rascunho', 'document-new', self.add))
        row.addWidget(button('Mostrar', 'window-restore', self.show_item))
        row.addWidget(button('Ocultar', 'window-minimize', self.hide_item))
        row.addWidget(button('Excluir…', 'edit-delete', self.delete_item))
        row.addStretch(1)
        row.addWidget(button('Fechar', 'window-close', self.close))
        layout.addLayout(row)
        self.status = plain_label('')
        layout.addWidget(self.status)
        self.refresh()

    def refresh(self, *_):
        current = self.selected()
        self.items.clear()
        needle = self.search.text().strip().casefold()
        for key, value in self.store.list().items():
            if needle not in (value['title'] + '\n' + value['text']).casefold():
                continue
            title = value['title'] or 'Rascunho'
            text = ' '.join(value['text'].split())[:80]
            label = title + (f' · {text}' if text else '')
            if not value['shown']:
                label += ' · Oculto'
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.items.addItem(item)
            if key == current:
                self.items.setCurrentItem(item)

    def selected(self):
        item = self.items.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item else None

    def add(self):
        try:
            self.show_note(self.store.create())
        except (OSError, ValueError) as error:
            message(self, 'Rascunhos', str(error), warning=True)

    def show_note(self, identifier):
        if identifier not in self.windows:
            self.windows[identifier] = Note(self, identifier, self.store.list()[identifier])
        note = self.windows[identifier]
        self.set_shown(identifier, True)
        note.show()
        note.raise_()
        note.activateWindow()

    def set_shown(self, identifier, show):
        try:
            self.store.change(identifier, shown=show)
            self.refresh()
        except (OSError, KeyError, ValueError) as error:
            self.status.setText(str(error))

    def show_item(self, *_):
        if identifier := self.selected():
            self.show_note(identifier)

    def hide_item(self):
        if identifier := self.selected():
            if identifier in self.windows:
                self.windows[identifier].close()
            else:
                self.set_shown(identifier, False)

    def delete_item(self):
        identifier = self.selected()
        if not identifier:
            return
        title = self.store.list()[identifier]['title'] or 'Rascunho'
        if confirm(self, 'Excluir rascunho', 'Excluir definitivamente o rascunho selecionado?', [title]):
            self.store.delete(identifier)
            if note := self.windows.pop(identifier, None):
                note.deleting = True
                note.close()
                note.deleteLater()
            self.refresh()

    def restore(self):
        for identifier, value in self.store.list().items():
            if value['shown']:
                self.show_note(identifier)

    @pyqtSlot()
    def showManager(self):
        self.show()
        self.raise_()
        self.activateWindow()

    def flush(self):
        self.exiting = True
        for note in self.windows.values():
            if note.autosave.isActive():
                note.save()


def main():
    parser = argparse.ArgumentParser(description='Rascunhos e listas rápidas')
    parser.add_argument('action', choices=('notes', 'quick-data', 'quick-edit', 'quick-open'))
    parser.add_argument('application', nargs='?')
    parser.add_argument('token', nargs='?')
    parser.add_argument('--restaurar', action='store_true')
    args = parser.parse_args()
    if args.action == 'quick-data':
        try:
            print(json.dumps(QuickList(args.application).json_items(), ensure_ascii=True))
        except (OSError, ValueError):
            return 1
        return 0
    app = QApplication([sys.argv[0]])
    app.setStyleSheet(BUTTONS)
    if args.action != 'notes':
        app.setDesktopFileName('linuxbr-quick-lists')
        try:
            if args.action == 'quick-edit':
                QuickListDialog(args.application).exec()
            else:
                QuickList(args.application).open(args.token)
        except Exception as error:
            message(None, 'Lista rápida', str(error), warning=True)
            return 1
        return 0

    app.setDesktopFileName('linuxbr-notes')
    if args.restaurar:
        try:
            if not any(item['shown'] for item in NoteStore().list().values()):
                return 0
        except (OSError, KeyError, ValueError):
            return 1
    session = QDBusConnection.sessionBus()
    if session.isConnected() and not session.registerService(NOTES_DBUS):
        if args.restaurar:
            return 0
        request = QDBusMessage.createMethodCall(NOTES_DBUS, '/Notas', NOTES_DBUS, 'showManager')
        return 0 if session.send(request) else 1
    try:
        manager = Notes()
        if session.isConnected():
            session.registerObject('/Notas', manager, QDBusConnection.RegisterOption.ExportAllSlots)
        manager.restore()
        if not args.restaurar:
            manager.show()
        app.commitDataRequest.connect(lambda _: manager.flush())
        app.aboutToQuit.connect(manager.flush)
        return app.exec()
    except (OSError, ValueError) as error:
        message(None, 'Rascunhos', str(error), warning=True)
        return 1


if __name__ == '__main__':
    sys.exit(main())
