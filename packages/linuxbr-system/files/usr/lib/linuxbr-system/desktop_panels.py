"""Configure Plasma task managers per connected display."""
import json
from pathlib import Path
import sys

from PyQt6.QtDBus import QDBusConnection, QDBusMessage
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QComboBox, QDialog, QFormLayout, QHBoxLayout, QVBoxLayout

from desktop_productivity import desktop_state
from file_tools import message, plain_label
from file_workflows import button
from visual_style import BUTTONS


MODES = {'off': 'Sem barra de tarefas', 'screen': 'Janelas deste monitor', 'all': 'Janelas de todos os monitores'}


def shell_script(job=None, bus=None):
    script = 'const linuxbrJob = ' + json.dumps(job, ensure_ascii=True) + ';\n'
    script += Path(__file__).with_suffix('.js').read_text(encoding='utf-8')
    request = QDBusMessage.createMethodCall('org.kde.plasmashell', '/PlasmaShell',
                                            'org.kde.PlasmaShell', 'evaluateScript')
    request.setArguments([script])
    result = (bus or QDBusConnection.sessionBus()).call(request, timeout=3500)
    if result.type() == QDBusMessage.MessageType.ErrorMessage:
        raise ValueError('O Plasma não respondeu ao configurar a barra de tarefas.')
    try:
        output = json.loads(result.arguments()[0].strip())
    except (IndexError, ValueError, AttributeError) as error:
        raise ValueError('O Plasma respondeu com uma configuração não reconhecida.') from error
    if 'error' in output:
        raise ValueError(output['error'])
    return output


def match_outputs(snapshot, outputs):
    matches = []
    for row in snapshot['screens']:
        geometry = tuple(row['geometry'])
        names = [name for name, dimensions in outputs if dimensions == geometry]
        label = names[0] if len(names) == 1 else ''
        matches.append((label, row))
    return matches


def screen_outputs():
    return [(screen.name(), screen.geometry().getRect()) for screen in QApplication.screens()]


def current_mode(panels):
    tasks = [task for panel in panels for task in panel['tasks']]
    if not tasks:
        return 'off'
    modes = {'screen' if str(task['values'].get('showOnlyCurrentScreen', False)).lower() == 'true' else 'all'
             for task in tasks}
    return modes.pop() if len(modes) == 1 else None


def saved_tasks(panels):
    return [{'panel': panel['id'], 'type': entry['type'], 'index': entry['index'], 'values': entry['values']}
            for panel in panels for entry in panel['tasks']]


def apply_mode(identifier, screen, panels, mode, state=None):
    if not identifier or mode not in MODES:
        raise ValueError('Escolha um monitor identificado e o modo da barra.')
    state = state or desktop_state()
    with state.exclusive():
        values = state.read()
        preferences = values.setdefault('taskbar', {})
        members = saved_tasks(panels)
        if mode == 'off' and members:
            preferences[identifier] = members
            state.write(values)
        backups = preferences.get(identifier) or [{'panel': None, 'type': 'org.kde.plasma.icontasks',
                                                     'values': {'launchers': (members[0]['values'].get('launchers', [])
                                                                            if members else [])}}]
        plan = {'number': screen['number'], 'geometry': screen['geometry'],
                'previous': panels, 'mode': mode, 'backup': backups}
        if shell_script(plan).get('applied') is not True:
            raise ValueError('O Plasma não confirmou a alteração.')


class PanelSettings(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Barra de tarefas por monitor')
        self.setWindowIcon(QIcon.fromTheme('preferences-desktop-display'))
        self.resize(580, 255)
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label('Escolha em que monitores a barra de tarefas aparece e quais janelas ela lista.'))
        form = QFormLayout()
        self.screens = QComboBox()
        self.screens.currentIndexChanged.connect(self.load_mode)
        form.addRow('Monitor', self.screens)
        self.modes = QComboBox()
        for mode, label in MODES.items():
            self.modes.addItem(label, mode)
        form.addRow('Mostrar', self.modes)
        layout.addLayout(form)
        self.status = plain_label('')
        layout.addWidget(self.status)
        layout.addStretch(1)
        row = QHBoxLayout()
        row.addWidget(button('Atualizar monitores', 'view-refresh', self.refresh))
        row.addStretch(1)
        self.apply = button('Aplicar', 'dialog-ok-apply', self.save)
        row.addWidget(self.apply)
        row.addWidget(button('Fechar', 'window-close', self.close))
        layout.addLayout(row)
        self.snapshot = {'panels': []}
        QApplication.instance().screenAdded.connect(self.refresh)
        QApplication.instance().screenRemoved.connect(self.refresh)
        self.refresh()

    def refresh(self, *_):
        previously = self.screens.currentText()
        self.screens.blockSignals(True)
        self.screens.clear()
        try:
            self.snapshot = shell_script()
            for connector, screen in match_outputs(self.snapshot, screen_outputs()):
                number = screen['number']
                label = connector or f'Monitor {number + 1} · sem identificação exclusiva'
                self.screens.addItem(label, (connector, screen))
            index = self.screens.findText(previously)
            if index >= 0:
                self.screens.setCurrentIndex(index)
        except (OSError, ValueError) as error:
            self.status.setText(str(error))
        self.screens.blockSignals(False)
        if self.screens.count():
            self.load_mode()
        else:
            self.apply.setEnabled(False)

    def load_mode(self, *_):
        selection = self.screens.currentData()
        if not selection:
            return
        connector, screen = selection
        panels = self.panels(screen['number'])
        self.modes.setCurrentIndex(self.modes.findData(current_mode(panels)))
        self.apply.setEnabled(bool(connector) and not self.snapshot['locked'])
        if not connector:
            self.status.setText('Separe as telas espelhadas para identificar este monitor.')
        elif self.snapshot['locked']:
            self.status.setText('Desbloqueie os componentes do Plasma para configurar a barra.')
        else:
            self.status.setText('Os outros componentes do painel são preservados.')

    def panels(self, number):
        return [panel for panel in self.snapshot['panels'] if panel['screen'] == number]

    def save(self):
        connector, screen = self.screens.currentData()
        try:
            apply_mode(connector, screen, self.panels(screen['number']), self.modes.currentData())
            self.refresh()
            self.status.setText(f'Barra de tarefas atualizada em {connector}.')
        except (OSError, ValueError) as error:
            message(self, 'Barra de tarefas', str(error), warning=True)


def main():
    app = QApplication([sys.argv[0]])
    app.setDesktopFileName('linuxbr-taskbar-settings')
    app.setStyleSheet(BUTTONS)
    PanelSettings().exec()
    return 0


if __name__ == '__main__':
    sys.exit(main())
