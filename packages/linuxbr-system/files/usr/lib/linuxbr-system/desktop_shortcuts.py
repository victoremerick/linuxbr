"""Inspect, change and export the shortcuts registered in this Plasma session."""
from dataclasses import dataclass
from html import escape
from pathlib import Path
import sys
import unicodedata

import dbus
from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon, QKeySequence, QTextDocument
from PyQt6.QtPrintSupport import QPrinter
from PyQt6.QtWidgets import (QApplication, QComboBox, QFileDialog, QFormLayout, QHBoxLayout,
                             QKeySequenceEdit, QLineEdit)

from explorer_integrity import publish_file
from explorer_tools import fill, table
from file_tools import message, plain_label
from file_workflows import WorkDialog, button
from visual_style import BUTTONS


SERVICE = 'org.kde.kglobalaccel'
INTERFACE = 'org.kde.KGlobalAccel'


@dataclass(frozen=True)
class Shortcut:
    identity: tuple
    current: tuple
    defaults: tuple

    @property
    def title(self):
        return self.identity[3] or self.identity[1]

    @property
    def component(self):
        return self.identity[2] or self.identity[0]


def from_wire(data):
    return tuple(tuple(int(key) for key in array if key) for (array,) in data if any(array))


def sequence_text(sequence):
    return QKeySequence(*sequence).toString(QKeySequence.SequenceFormat.NativeText)


def sequences_text(sequences):
    return ' · '.join(sequence_text(sequence) for sequence in sequences) if sequences else 'Sem atalho'


def as_wire(sequence):
    keys = tuple(sequence)
    if not 0 < len(keys) <= 4:
        raise ValueError('Informe até quatro combinações consecutivas.')
    words = [dbus.Int32(key) for key in keys + (0,) * (4 - len(keys))]
    return dbus.Struct((dbus.Array(words, signature='i'),), signature='ai')


def as_values(sequences):
    return dbus.Array([as_wire(sequence) for sequence in sequences], signature='(ai)')


def matches(first, second):
    smaller, larger = sorted((first, second), key=len)
    return any(larger[index:index + len(smaller)] == smaller for index in range(len(larger) - len(smaller) + 1))


def competing(records, proposed, identity=None):
    return [record for record in records if record.identity[:2] != identity
            and any(matches(old, new) for old in record.current for new in proposed)]


def normalize(value):
    return ''.join(char for char in unicodedata.normalize('NFD', value.casefold())
                   if not unicodedata.combining(char))


class Registry:
    def __init__(self, api=None):
        if api is None:
            bus = dbus.SessionBus()
            api = dbus.Interface(bus.get_object(SERVICE, '/kglobalaccel', introspect=False), INTERFACE)
        self.api = api

    def current(self, identity):
        return from_wire(self.api.shortcutKeys(dbus.Array(identity, signature='s'), timeout=3, signature='as'))

    def actions(self):
        records = []
        for component in self.api.allMainComponents(timeout=3):
            if len(component) != 4:
                continue
            actions = self.api.allActionsForComponent(dbus.Array(component, signature='s'), timeout=3, signature='as')
            for identity in actions:
                if len(identity) == 4:
                    values = dbus.Array(identity, signature='s')
                    defaults = from_wire(self.api.defaultShortcutKeys(values, timeout=3, signature='as'))
                    current = self.current(identity)
                    records.append(Shortcut(tuple(map(str, identity)), current, defaults))
        return sorted(records, key=lambda item: (item.component.casefold(), item.title.casefold()))

    def change(self, action, target):
        identity = action.identity
        current = self.current(identity)
        if current != action.current:
            raise ValueError('Este atalho mudou durante a edição. Atualize a lista.')
        proposed = tuple(dict.fromkeys(seq for seq in target if seq))
        additions = tuple(seq for seq in proposed if seq not in current)
        conflicts = competing(self.actions(), additions, identity[:2]) if additions else ()
        if conflicts:
            alternatives = '\n'.join(f'{item.component} · {item.title}' for item in conflicts)
            raise ValueError('Esta combinação entra em conflito com:\n' + alternatives)
        for sequence in additions:
            if not self.api.globalShortcutAvailable(as_wire(sequence), dbus.String(identity[0]),
                                                    timeout=3, signature='(ai)s'):
                raise ValueError('Esta combinação está reservada por outro contexto do Plasma.')
        self.api.setForeignShortcutKeys(dbus.Array(identity, signature='s'), as_values(proposed),
                                        timeout=3, signature='asa(ai)')
        active = self.current(identity)
        if set(active) != set(proposed):
            raise ValueError('O Plasma aplicou apenas parte da alteração. Atalhos atuais: ' + sequences_text(active))
        return active


def content(rows, interactive):
    records = ''.join('<tr><td>' + escape(item.component) + '</td><td>' + escape(item.title) +
                      '</td><td>' + escape(sequences_text(item.current)) + '</td></tr>'
                      for item in rows if item.current)
    tools = ('''
<label for="busca">Pesquisar por ação, área ou combinação</label>
<input id="busca" type="search" autocomplete="off"/>
<button type="button" onclick="window.print()">Imprimir</button>
<script>
const field = document.getElementById("busca");
const clean = value => value.toLowerCase().normalize("NFD").replace(/[\\u0300-\\u036f]/g, "");
field.addEventListener("input", () => {
    const query = clean(field.value.trim());
    document.querySelectorAll("tbody tr").forEach(row => row.hidden = !clean(row.textContent).includes(query));
});
</script>''' if interactive else '')
    return '''<!doctype html><html lang="pt-BR"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>Mapa de atalhos do Linux BR</title><style>
body { font-family: sans-serif; color: #17223a; padding: 1rem; max-width: 68rem; margin: auto; }
table { border-collapse: collapse; width: 100%; margin-top: 1rem; }
td, th { border: 1px solid #687487; padding: 0.4rem; text-align: left; }
th { background-color: #e7effd; }
input, button { font: inherit; padding: 0.4rem; margin: 0.2rem; }
@media print { label, input, button { display: none; } tr { break-inside: avoid; } }
</style></head><body><h1>Mapa de atalhos do Linux BR</h1>
<p>Combinações globais aplicadas na sessão, por área e ação.</p>''' + tools + '''
<table><thead><tr><th>Área</th><th>Ação</th><th>Atalhos</th></tr></thead><tbody>''' + records + '</tbody></table></body></html>'


def export_map(rows, output, pdf=False):
    with publish_file(output, '.pdf' if pdf else '.html') as temporary:
        source = content(rows, not pdf)
        if pdf:
            printer = QPrinter(QPrinter.PrinterMode.HighResolution)
            printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
            printer.setOutputFileName(str(temporary))
            document = QTextDocument()
            document.setHtml(source)
            document.print(printer)
        else:
            temporary.write_text(source, encoding='utf-8')


class ShortcutPanel(WorkDialog):
    def __init__(self, registry=None):
        super().__init__('Atalhos globais e mapa de teclas')
        self.registry = registry
        self.setWindowIcon(QIcon.fromTheme('preferences-desktop-keyboard'))
        self.resize(845, 530)
        self.rows = []
        self.layout.addWidget(plain_label('Confira as ações e as combinações em uso. A redefinição atua somente sobre a ação selecionada.'))
        self.find = QLineEdit()
        self.find.setPlaceholderText('Pesquisar ação, área ou combinação')
        self.find.setAccessibleName('Pesquisar atalhos')
        self.find.textChanged.connect(self.refresh_rows)
        self.layout.addWidget(self.find)
        self.results = table(['Área', 'Ação', 'Atalhos atuais', 'Padrão'])
        self.results.itemSelectionChanged.connect(self.selection)
        self.layout.addWidget(self.results, 1)
        form = QFormLayout()
        self.original = QComboBox()
        form.addRow('Combinação a substituir', self.original)
        self.sequence = QKeySequenceEdit()
        self.sequence.setAccessibleName('Pressione uma nova combinação')
        self.sequence.editingFinished.connect(self.check)
        form.addRow('Nova combinação', self.sequence)
        self.layout.addLayout(form)
        row = QHBoxLayout()
        for text, icon, callback in (
                ('Conferir conflito', 'security-high', self.check), ('Aplicar combinação', 'dialog-ok-apply', self.change),
                ('Remover combinação', 'list-remove', self.remove), ('Restaurar padrão da ação', 'edit-undo', self.reset)):
            row.addWidget(button(text, icon, callback))
        self.layout.addLayout(row)
        actions = QHBoxLayout()
        actions.addWidget(button('Atualizar', 'view-refresh', self.load))
        actions.addStretch(1)
        actions.addWidget(button('Exportar lista pesquisável…', 'document-export', lambda: self.export(False)))
        actions.addWidget(button('PDF para impressão…', 'document-print', lambda: self.export(True)))
        self.layout.addLayout(actions)

    def api(self):
        return self.registry or Registry()

    def load(self):
        self.run(lambda: self.api().actions(), self.loaded)

    def loaded(self, items):
        self.rows = items
        self.refresh_rows()
        self.status.setText(f'{len(items)} ações registradas na sessão.')

    def refresh_rows(self, *_):
        previous = self.selected()
        needle = normalize(self.find.text().strip())
        self.shown = [item for item in self.rows
                      if needle in normalize(f'{item.component} {item.title} {sequences_text(item.current)}')]
        fill(self.results, [(item.component, item.title, sequences_text(item.current), sequences_text(item.defaults))
                            for item in self.shown])
        for index, item in enumerate(self.shown):
            if previous and previous.identity == item.identity:
                self.results.selectRow(index)
                break
        self.selection()

    def selected(self):
        index = self.results.currentRow()
        return self.shown[index] if hasattr(self, 'shown') and 0 <= index < len(self.shown) else None

    def selection(self):
        self.original.clear()
        if item := self.selected():
            for current in item.current:
                self.original.addItem(sequence_text(current), current)
        self.original.addItem('Adicionar nova combinação', None)
        self.sequence.clear()

    def entered(self):
        keys = self.sequence.keySequence()
        return tuple(keys[index].toCombined() for index in range(keys.count()))

    def check(self):
        action = self.selected()
        candidate = self.entered()
        if not candidate:
            return
        blocked = competing(self.rows, [candidate], action.identity[:2] if action else None)
        if blocked:
            descriptions = ' · '.join(f'{item.component}: {item.title}' for item in blocked)
            self.status.setText(f'Conflito de {sequence_text(candidate)} com {descriptions}.')
        else:
            self.status.setText(f'Nenhum conflito na lista atual para {sequence_text(candidate)}.')

    def change(self):
        action, candidate, old = self.selected(), self.entered(), self.original.currentData()
        if action and candidate:
            keys = tuple(candidate if key == old else key for key in action.current)
            self.update(action, keys if old else keys + (candidate,))

    def remove(self):
        action, old = self.selected(), self.original.currentData()
        if action and old:
            self.update(action, tuple(item for item in action.current if item != old))

    def reset(self):
        if action := self.selected():
            self.update(action, action.defaults)

    def update(self, action, keys):
        def apply():
            registry = self.api()
            registry.change(action, keys)
            return registry.actions()

        self.run(apply, self.loaded)

    def export(self, pdf):
        suffix = 'pdf' if pdf else 'html'
        filters = 'Documento PDF (*.pdf)' if pdf else 'Página HTML (*.html)'
        path, _ = QFileDialog.getSaveFileName(self, 'Salvar mapa de atalhos', f'mapa-de-atalhos.{suffix}', filters)
        if path:
            output = Path(path)
            if output.suffix.lower() != '.' + suffix:
                output = output.with_suffix('.' + suffix)
            try:
                export_map(self.rows, output, pdf)
                self.status.setText(f'Mapa de atalhos salvo em {output}.')
            except (OSError, ValueError) as error:
                message(self, 'Exportar mapa de atalhos', str(error), warning=True)


def main():
    app = QApplication([sys.argv[0]])
    app.setApplicationName('Atalhos globais')
    app.setDesktopFileName('linuxbr-desktop-shortcuts')
    app.setStyleSheet(BUTTONS)
    panel = ShortcutPanel()
    panel.load()
    panel.exec()
    return 0


if __name__ == '__main__':
    sys.exit(main())
