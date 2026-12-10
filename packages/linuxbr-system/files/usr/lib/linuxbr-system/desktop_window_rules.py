"""Review and apply app-specific options through the KWin rule book."""
from contextlib import contextmanager
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from uuid import uuid4

import dbus
from PyQt6.QtCore import QLockFile, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QLineEdit,
                             QListWidget, QListWidgetItem, QSpinBox)

from desktop_productivity import desktop_state, valid_token
from file_tools import message, plain_label
from file_workflows import WorkDialog, button, confirm
from quick_commands import atomic_write
from visual_style import BUTTONS


KWIN = 'org.kde.KWin'
RULE_ID = re.compile(r'[A-Za-z0-9{}_.-]{1,100}\Z')
FOCUS = {'default': 'Preferência padrão', 'prevent': 'Reforçar a proteção contra troca automática',
         'never': 'Impedir que a janela receba foco'}


def rule_book():
    return Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config')) / 'kwinrulesrc'


def kwin(method, timeout=4):
    bus = dbus.SessionBus()
    proxy = bus.get_object(KWIN, '/KWin', introspect=False)
    return proxy.get_dbus_method(method, KWIN)(timeout=timeout)


def window_details():
    try:
        details = kwin('queryWindowInfo', timeout=45)
    except dbus.DBusException as error:
        if error.get_dbus_name() == 'org.kde.KWin.Error.UserCancel':
            return None
        raise
    return {'class': str(details.get('resourceClass', '')), 'title': str(details.get('caption', '')),
            'above': bool(details.get('keepAbove', False))}


def checked_rule(value):
    application = value['class'].strip()
    caption = value['title'].strip()
    width, height = value['width'], value['height']
    if (not application or len(application) > 180 or not application.isprintable()
            or application.lower() in ('linuxbr-window-rules', 'kwin', 'plasmashell', 'ksmserver')):
        raise ValueError('Selecione uma janela de aplicativo para aplicar a regra.')
    if (len(caption) > 180 or caption and not caption.isprintable()
            or value['focus'] not in FOCUS or type(value['above']) is not bool
            or type(width) is not int or type(height) is not int):
        raise ValueError('Confira a regra de título, tamanho ou foco.')
    if (width == 0) != (height == 0) or any(dimension and not 64 <= dimension <= 9000
                                               for dimension in (width, height)):
        raise ValueError('Defina largura e altura entre 64 e 9.000, ou informe zero nos dois campos.')
    if not (value['above'] or width or value['focus'] != 'default'):
        raise ValueError('Escolha pelo menos uma opção da regra.')
    return {**value, 'class': application.lower(), 'title': caption}


def entries(value):
    value = checked_rule(value)
    lines = {'Description': 'Linux BR · ' + value['class'], 'wmclass': value['class'], 'wmclassmatch': '1',
             'wmclasscomplete': 'false', 'title': value['title'], 'titlematch': '1' if value['title'] else '0',
             'above': str(value['above']).lower(), 'aboverule': '2' if value['above'] else '0',
             'minsize': f'{value["width"]},{value["height"]}', 'minsizerule': '2' if value['width'] else '0',
             'fsplevel': '3', 'fsplevelrule': '2' if value['focus'] == 'prevent' else '0',
             'acceptfocus': 'false', 'acceptfocusrule': '2' if value['focus'] == 'never' else '0'}
    return lines


def configure(file, group, key, value=None):
    executable = '/usr/bin/kreadconfig6' if value is None else '/usr/bin/kwriteconfig6'
    args = [executable, '--file', str(file), '--group', group, '--key', key]
    if value is not None:
        args.extend(['--', value])
    result = subprocess.run(args, capture_output=True, text=True, timeout=5, check=True)
    return result.stdout.rstrip('\n')


def order(file):
    raw = configure(file, 'General', 'rules')
    if not raw:
        count = configure(file, 'General', 'count')
        if count and (not count.isdigit() or int(count) > 400):
            raise ValueError('O registro de regras do KWin está incompleto.')
        return [str(index) for index in range(1, int(count or 0) + 1)]
    groups = raw.split(',')
    if len(groups) > 400 or not all(RULE_ID.fullmatch(item) for item in groups):
        raise ValueError('Abra o painel do KWin para administrar os grupos de regras existentes.')
    return groups


@contextmanager
def locked_book(path):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = QLockFile(str(path) + '.lock')
    if not lock.tryLock(1200):
        raise ValueError('O painel de regras do KWin está salvando alterações. Tente novamente.')
    try:
        if path.is_symlink() or path.exists() and not path.is_file():
            raise ValueError('O registro de regras não é um arquivo pessoal comum.')
        yield
    finally:
        lock.unlock()


class WindowRules:
    def __init__(self, store=None, path=None, reload=None):
        self.store = store or desktop_state()
        self.path = path or rule_book()
        self.reload = reload or (lambda: kwin('reconfigure'))

    def saved(self):
        return self.store.read().get('window_rules', {})

    def change(self, identifier, proposed):
        if not identifier:
            if proposed is None:
                raise ValueError('Selecione uma regra para remover.')
            identifier = uuid4().hex
        valid_token(identifier)
        proposed = checked_rule(proposed) if proposed else None
        with self.store.exclusive(), locked_book(self.path):
            state = self.store.read()
            owned = state.setdefault('window_rules', {})
            previous = owned.get(identifier)
            initial = self.path.read_text(encoding='utf-8') if self.path.exists() else ''
            with tempfile.TemporaryDirectory(prefix='.linuxbr-regras-', dir=self.path.parent) as folder:
                file = Path(folder) / 'regras'
                file.write_text(initial, encoding='utf-8')
                groups = order(file)
                if previous and (identifier not in groups or any(configure(file, identifier, key) != value
                                        for key, value in entries(previous).items())):
                    raise ValueError('A regra mudou em outro painel. Confira a configuração do KWin.')
                if proposed is None:
                    if not previous:
                        return None
                    groups.remove(identifier)
                    del owned[identifier]
                else:
                    if identifier not in groups:
                        if len(groups) >= 400:
                            raise ValueError('O limite de grupos do registro de regras foi atingido.')
                        groups.append(identifier)
                    for key, value in entries(proposed).items():
                        configure(file, identifier, key, value)
                    configure(file, identifier, 'Enabled', 'true')
                    owned[identifier] = proposed
                configure(file, 'General', 'rules', ','.join(groups))
                configure(file, 'General', 'count', str(len(groups)))
                if order(file) != groups:
                    raise ValueError('O registro do KWin não aceitou a alteração.')
                new_value = file.read_text(encoding='utf-8')
            atomic_write(self.path, new_value)
            try:
                self.reload()
                self.store.write(state)
            except (OSError, dbus.DBusException, ValueError):
                atomic_write(self.path, initial)
                self.reload()
                raise
        return identifier if proposed is not None else None


class RulePanel(WorkDialog):
    def __init__(self, rules=None):
        super().__init__('Regras das janelas')
        self.rules = rules or WindowRules()
        self.setWindowIcon(QIcon.fromTheme('preferences-system-windows'))
        self.resize(675, 560)
        self.layout.addWidget(plain_label('Selecione uma janela aberta, ajuste as opções e revise a regra antes de aplicar.'))
        self.layout.addWidget(button('Selecionar janela na tela', 'edit-select', self.select_window))
        self.saved = QListWidget()
        self.saved.setAccessibleName('Regras criadas no Linux BR')
        self.saved.itemSelectionChanged.connect(self.load)
        self.layout.addWidget(self.saved, 1)
        form = QFormLayout()
        self.application = QLineEdit()
        self.application.setAccessibleName('Classe do aplicativo')
        self.application.setMaxLength(180)
        form.addRow('Aplicativo', self.application)
        self.title = QLineEdit()
        self.title.setAccessibleName('Título exato da janela')
        self.title.setPlaceholderText('Todas as janelas deste aplicativo')
        self.title.setMaxLength(180)
        form.addRow('Somente o título exato', self.title)
        self.above = QCheckBox('Manter acima das outras janelas')
        form.addRow(self.above)
        dimensions = QHBoxLayout()
        self.width = self.size_control('Largura mínima')
        self.height = self.size_control('Altura mínima')
        dimensions.addWidget(self.width)
        dimensions.addWidget(self.height)
        form.addRow('Tamanho mínimo', dimensions)
        self.focus = QComboBox()
        for code, description in FOCUS.items():
            self.focus.addItem(description, code)
        form.addRow('Foco', self.focus)
        self.layout.addLayout(form)
        commands = QHBoxLayout()
        commands.addWidget(button('Nova regra', 'document-new', self.clear))
        commands.addWidget(button('Revisar e aplicar…', 'document-preview', self.save))
        commands.addWidget(button('Desfazer regra…', 'edit-undo', self.remove))
        self.layout.addLayout(commands)
        self.refresh()

    def size_control(self, name):
        widget = QSpinBox()
        widget.setAccessibleName(name)
        widget.setRange(0, 9000)
        widget.setSuffix(' px')
        widget.setSpecialValueText('Automático')
        return widget

    def refresh(self, identifier=None):
        self.saved.clear()
        for key, rule in self.rules.saved().items():
            item = QListWidgetItem(rule['class'] + (f' · {rule["title"]}' if rule['title'] else ''))
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.saved.addItem(item)
            if key == identifier:
                self.saved.setCurrentItem(item)

    def active(self):
        item = self.saved.currentItem()
        return item.data(Qt.ItemDataRole.UserRole) if item and item.isSelected() else None

    def set_fields(self, values):
        self.application.setText(values.get('class', ''))
        self.title.setText(values.get('title', ''))
        self.above.setChecked(values.get('above', False))
        self.width.setValue(values.get('width', 0))
        self.height.setValue(values.get('height', 0))
        self.focus.setCurrentIndex(self.focus.findData(values.get('focus', 'default')))

    def load(self):
        if identifier := self.active():
            self.set_fields(self.rules.saved()[identifier])

    def clear(self):
        self.saved.clearSelection()
        self.set_fields({})
        self.application.setFocus()

    def select_window(self):
        self.clear()
        self.run(window_details, self.display_window)

    def display_window(self, values):
        if not values:
            self.status.setText('Seleção cancelada.')
            return
        self.set_fields(values)
        self.status.setText(f'Janela selecionada · {values["title"]}')

    def save(self):
        try:
            value = checked_rule({'class': self.application.text(), 'title': self.title.text(),
                                  'above': self.above.isChecked(), 'width': self.width.value(),
                                  'height': self.height.value(), 'focus': self.focus.currentData()})
        except ValueError as error:
            self.status.setText(str(error))
            return
        details = [f'Aplicativo · {value["class"]}', f'Janela · {value["title"] or "Todas do aplicativo"}',
                   f'Manter acima · {"Sim" if value["above"] else "Preferência padrão"}',
                   f'Tamanho mínimo · {value["width"]} × {value["height"]}' if value['width'] else 'Tamanho mínimo · Automático',
                   'Foco · ' + FOCUS[value['focus']]]
        if confirm(self, 'Prévia da regra', 'Confira quais janelas receberão estas opções.', details):
            identifier = self.active()
            self.run(lambda: self.rules.change(identifier, value), self.applied)

    def remove(self):
        identifier = self.active()
        if identifier and confirm(self, 'Desfazer regra', 'O KWin voltará a usar as preferências anteriores para estas janelas.',
                                  [self.saved.currentItem().text()]):
            self.run(lambda: self.rules.change(identifier, None), self.applied)

    def applied(self, identifier):
        self.refresh(identifier)
        if identifier is None:
            self.clear()
        self.status.setText('Regra aplicada.' if identifier else 'Regra desfeita.')


def main():
    app = QApplication([sys.argv[0]])
    app.setDesktopFileName('linuxbr-window-rules')
    app.setStyleSheet(BUTTONS)
    try:
        RulePanel().exec()
    except (OSError, ValueError) as error:
        message(None, 'Regras das janelas', str(error), warning=True)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
