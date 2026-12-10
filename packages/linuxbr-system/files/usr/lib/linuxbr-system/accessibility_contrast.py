"""Review a Plasma color scheme through live controls and computed contrast."""
import configparser
import os
from pathlib import Path
import re
import subprocess
import sys

from PyQt6.QtGui import QColor, QIcon, QPalette
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFormLayout, QGroupBox, QHBoxLayout,
                             QLineEdit, QListWidget, QPushButton, QVBoxLayout)

from explorer_tools import fill, table
from file_tools import message, plain_label
from file_workflows import button, confirm
from visual_style import BUTTONS


IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.+-]{0,120}\Z')


def schemes():
    locations = [os.environ.get('XDG_DATA_HOME', str(Path.home() / '.local/share')),
                 *os.environ.get('XDG_DATA_DIRS', '/usr/local/share:/usr/share').split(':')]
    found = {}
    for base in locations:
        if not Path(base).is_absolute():
            continue
        for path in sorted((Path(base) / 'color-schemes').glob('*.colors')):
            if IDENTIFIER.fullmatch(path.stem):
                found.setdefault(path.stem, path)
    return found


def scheme(path):
    config = configparser.ConfigParser(interpolation=None, strict=False)
    config.optionxform = str
    with path.open(encoding='utf-8') as stream:
        config.read_file(stream)
    return config


def color(config, group, key):
    raw = config.get('Colors:' + group, key, fallback='')
    try:
        parts = [int(channel) for channel in raw.split(',')]
        if len(parts) in (3, 4) and all(0 <= channel <= 255 for channel in parts):
            return QColor(*parts)
    except ValueError:
        pass
    return None


def blend(top, background):
    alpha = top.alphaF()
    return tuple(alpha * channel + (1 - alpha) * under for
                 channel, under in zip((top.redF(), top.greenF(), top.blueF()), background))


def luminance(rgb):
    linear = [channel / 12.92 if channel <= 0.04045 else ((channel + .055) / 1.055) ** 2.4 for channel in rgb]
    return sum(coefficient * channel for coefficient, channel in zip((.2126, .7152, .0722), linear))


def contrast(foreground, background, base=(1, 1, 1)):
    surface = blend(background, base)
    levels = sorted((luminance(blend(foreground, surface)), luminance(surface)))
    return (levels[1] + .05) / (levels[0] + .05)


def samples(config):
    items = (
        ('Texto da janela', 'Window', 'ForegroundNormal', 'Window', 'BackgroundNormal', 4.5),
        ('Texto no campo', 'View', 'ForegroundNormal', 'View', 'BackgroundNormal', 4.5),
        ('Texto do botão', 'Button', 'ForegroundNormal', 'Button', 'BackgroundNormal', 4.5),
        ('Texto selecionado', 'Selection', 'ForegroundNormal', 'Selection', 'BackgroundNormal', 4.5),
        ('Seleção e lista', 'Selection', 'BackgroundNormal', 'View', 'BackgroundNormal', 3.0),
        ('Anel de foco no botão', 'Button', 'DecorationFocus', 'Window', 'BackgroundNormal', 3.0),
        ('Anel de foco no campo', 'View', 'DecorationFocus', 'View', 'BackgroundNormal', 3.0),
    )
    base = color(config, 'Window', 'BackgroundNormal')
    base = blend(base, (1, 1, 1)) if base else (1, 1, 1)
    for title, fore_group, fore_key, background_group, background_key, threshold in items:
        foreground, background = color(config, fore_group, fore_key), color(config, background_group, background_key)
        value = contrast(foreground, background, base) if foreground and background else None
        yield title, value, threshold


def preview_palette(config, initial):
    result = QPalette(initial)
    roles = {
        QPalette.ColorRole.Window: ('Window', 'BackgroundNormal'),
        QPalette.ColorRole.WindowText: ('Window', 'ForegroundNormal'),
        QPalette.ColorRole.Base: ('View', 'BackgroundNormal'),
        QPalette.ColorRole.AlternateBase: ('View', 'BackgroundAlternate'),
        QPalette.ColorRole.Text: ('View', 'ForegroundNormal'),
        QPalette.ColorRole.PlaceholderText: ('View', 'ForegroundInactive'),
        QPalette.ColorRole.Button: ('Button', 'BackgroundNormal'),
        QPalette.ColorRole.ButtonText: ('Button', 'ForegroundNormal'),
        QPalette.ColorRole.Highlight: ('Selection', 'BackgroundNormal'),
        QPalette.ColorRole.HighlightedText: ('Selection', 'ForegroundNormal'),
    }
    for role, (group, key) in roles.items():
        if shade := color(config, group, key):
            result.setColor(role, shade)
    return result


def current_scheme():
    result = subprocess.run(['/usr/bin/kreadconfig6', '--file', 'kdeglobals', '--group', 'General', '--key',
                             'ColorScheme', '--default', 'Breeze'], capture_output=True, text=True, timeout=5, check=True)
    return result.stdout.strip()


def apply_scheme(identifier):
    if not IDENTIFIER.fullmatch(identifier):
        raise ValueError('Escolha um esquema instalado no sistema.')
    result = subprocess.run(['/usr/bin/plasma-apply-colorscheme', identifier], capture_output=True,
                            text=True, timeout=10, check=False)
    if result.returncode:
        raise ValueError((result.stderr or result.stdout).strip() or 'O Plasma não aplicou as cores.')


class ContrastPanel(QDialog):
    def __init__(self, available=None):
        super().__init__()
        self.setWindowTitle('Contraste e prévia de tema')
        self.setWindowIcon(QIcon.fromTheme('preferences-desktop-color'))
        self.resize(750, 670)
        self.available = schemes() if available is None else available
        self.previous = None
        self.base = QPalette(QApplication.palette())
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label('Escolha um tema e navegue pela prévia com Tab. Confira os níveis medidos antes de aplicar.'))
        row = QFormLayout()
        self.chooser = QComboBox()
        for identifier, filename in self.available.items():
            try:
                data = scheme(filename)
                name = data.get('General', 'Name[pt_BR]', fallback=data.get('General', 'Name', fallback=identifier))
            except (configparser.Error, OSError, UnicodeError):
                continue
            self.chooser.addItem(name, identifier)
        row.addRow('Esquema de cores', self.chooser)
        layout.addLayout(row)
        self.preview = QGroupBox('Prévia de controles')
        self.preview.setAutoFillBackground(True)
        sample = QFormLayout(self.preview)
        self.entry = QLineEdit('Texto de exemplo em um campo')
        sample.addRow('Campo', self.entry)
        self.ordinary = QPushButton('Botão de exemplo')
        self.ordinary.setAutoDefault(False)
        sample.addRow(self.ordinary)
        self.check = QCheckBox('Preferência selecionada')
        self.check.setChecked(True)
        sample.addRow(self.check)
        self.list = QListWidget()
        self.list.addItems(['Item selecionado', 'Outro item da lista'])
        self.list.setCurrentRow(0)
        self.list.setFixedHeight(70)
        self.list.setAccessibleName('Itens de exemplo para conferir a seleção')
        sample.addRow(self.list)
        layout.addWidget(self.preview)
        self.results = table(['Controle', 'Contraste', 'Alvo', 'Situação'])
        layout.addWidget(self.results, 1)
        self.status = plain_label('')
        layout.addWidget(self.status)
        commands = QHBoxLayout()
        self.restore_button = button('Restaurar anterior', 'edit-undo', self.restore)
        self.restore_button.setEnabled(False)
        commands.addWidget(self.restore_button)
        commands.addStretch(1)
        self.apply_button = button('Aplicar tema…', 'dialog-ok-apply', self.apply)
        commands.addWidget(self.apply_button)
        commands.addWidget(button('Fechar', 'window-close', self.close))
        layout.addLayout(commands)
        self.chooser.currentIndexChanged.connect(self.render)
        self.render()

    def render(self, *_):
        identifier = self.chooser.currentData()
        if not identifier:
            self.status.setText('Nenhum esquema instalado pôde ser lido.')
            self.apply_button.setEnabled(False)
            return
        config = scheme(self.available[identifier])
        palette = preview_palette(config, self.base)
        self.preview.setPalette(palette)
        for target, widget in (('Button', self.ordinary), ('View', self.entry)):
            base_shade = color(config, target, 'BackgroundNormal')
            text_shade = color(config, target, 'ForegroundNormal')
            focus = color(config, target, 'DecorationFocus')
            if base_shade and text_shade and focus:
                control = type(widget).__name__
                widget.setStyleSheet(f'{control} {{ background: {base_shade.name()}; color: {text_shade.name()};'
                                     f'border: 1px solid palette(mid); padding: 6px; }}'
                                     f'\n{control}:focus {{ border: 2px solid {focus.name()}; }}')
        data = list(samples(config))
        self.measured = data
        rows = [(name, f'{value:.2f}:1' if value is not None else 'Sem cor disponível', f'{threshold:.1f}:1',
                 'Atende' if value is not None and value >= threshold else 'Revisar') for name, value, threshold in data]
        fill(self.results, rows)
        self.status.setText('A prévia está ativa nesta janela.')
        self.apply_button.setEnabled(True)

    def apply(self):
        identifier = self.chooser.currentData()
        issues = [item for item, value, threshold in self.measured if value is None or value < threshold]
        if not confirm(self, 'Aplicar esquema de cores', 'Confira os controles que precisam de revisão antes de aplicar.',
                       issues or ['Os controles avaliados atingiram os alvos de contraste.']):
            return
        try:
            previous = current_scheme()
            apply_scheme(identifier)
            self.previous = previous
            self.restore_button.setEnabled(previous != identifier)
            self.status.setText('Tema aplicado.')
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            message(self, 'Contraste do tema', str(error), warning=True)

    def restore(self):
        if self.previous:
            try:
                apply_scheme(self.previous)
                self.previous = None
                self.restore_button.setEnabled(False)
                self.status.setText('Tema anterior restaurado.')
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                message(self, 'Contraste do tema', str(error), warning=True)


def main():
    app = QApplication([sys.argv[0]])
    app.setDesktopFileName('linuxbr-theme-contrast')
    app.setStyleSheet(BUTTONS)
    ContrastPanel().exec()
    return 0


if __name__ == '__main__':
    sys.exit(main())
