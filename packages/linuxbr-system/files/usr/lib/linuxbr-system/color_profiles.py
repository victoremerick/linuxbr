#!/usr/bin/python3
"""Per-monitor ICC preview and restoration using the KScreen backend."""
import argparse
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
import subprocess
import sys

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtGui import QColorSpace, QIcon
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel,
    QPushButton, QVBoxLayout,
)

import display_backend
from store_sources import atomic_write


ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
OUTPUT = re.compile(r'^Output:\s+(\d+)\s+(\S+)')
SOURCES = {'sRGB': 'Padrão sRGB', 'ICC': 'Perfil ICC', 'EDID': 'Dados do monitor (EDID)'}
MAX_ICC = 16 * 1024 ** 2
PREVIEW_SECONDS = 15


def parse_profiles(text):
    profiles = {}
    current = None
    for line in ANSI.sub('', text).splitlines():
        match = OUTPUT.match(line.strip())
        if match:
            current = profiles.setdefault(int(match[1]), {'name': match[2], 'path': '', 'source': ''})
            continue
        if current is None:
            continue
        key, _, value = line.strip().partition(': ')
        if key == 'ICC profile' and value not in ('none', 'incapable'):
            current['path'] = value
        if key == 'Color profile source' and value in SOURCES:
            current['source'] = value
    return profiles


def monitors():
    raw = subprocess.check_output(['/usr/bin/kscreen-doctor', '--outputs'], text=True, timeout=8,
                                  env=dict(os.environ, LC_ALL='C'))
    profiles = parse_profiles(raw)
    return [{**item, 'profile': profiles.get(int(item['id']), {'name': item.get('name'), 'source': '', 'path': ''})}
            for item in display_backend.outputs() if item.get('enabled')]


def same_monitor(expected, current):
    return (display_backend.output_name(expected) == display_backend.output_name(current)
            and display_backend.hardware_identity(expected) == display_backend.hardware_identity(current))


def checked_icc(filename):
    path = Path(filename).expanduser().resolve(strict=True)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), 'rb') as source:
        details = os.fstat(source.fileno())
        if not stat.S_ISREG(details.st_mode) or not 132 <= details.st_size <= MAX_ICC:
            raise ValueError('Selecione um perfil ICC de até 16 MiB.')
        data = source.read(MAX_ICC + 1)
    if (len(data) < 132 or len(data) > MAX_ICC or int.from_bytes(data[:4], 'big') != len(data)
        or data[36:40] != b'acsp' or data[12:16] != b'mntr' or data[16:20] != b'RGB '
        or not QColorSpace.fromIccProfile(data).isValid()):
        raise ValueError('Selecione um perfil ICC RGB válido para monitor.')
    return data


def install_profile(filename, root=None):
    contents = checked_icc(filename)
    if root is None:
        data = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share'))
        root = data / 'linuxbr/perfis-icc'
    root = Path(root).resolve()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    label = ''.join(char if char.isalnum() or char in '-_' else '-' for char in Path(filename).stem[:48])
    target = root / ((label or 'monitor') + '-' + sha256(contents).hexdigest()[:16] + '.icc')
    if target.is_symlink():
        raise ValueError('A pasta de perfis ICC contém um vínculo inválido.')
    if not target.exists() or target.read_bytes() != contents:
        atomic_write(target, contents, 0o600)
    return target


def command(identity, state):
    mode = state['source']
    filename = state['path']
    if type(identity) is not int or not 0 <= identity <= 9999 or mode not in SOURCES:
        raise ValueError('A tela selecionada não permite configurar perfis de cor.')
    if not isinstance(filename, str) or any(ord(char) < 32 for char in filename) or (filename and not Path(filename).is_absolute()):
        raise ValueError('O caminho do perfil ICC não é compatível com o monitor.')
    if mode == 'ICC' and not filename:
        raise ValueError('Selecione o arquivo de perfil ICC.')
    prefix = f'output.{identity}.'
    return [prefix + 'iccprofile.' + filename, prefix + 'colorProfileSource.' + mode]


def restore_value(monitor):
    state = monitor['profile']
    result = {'source': state['source'], 'path': state['path']}
    if result['source'] == 'ICC' and not Path(result['path']).is_file():
        raise ValueError('A tela usa um perfil cujo arquivo não está acessível para restauração.')
    command(int(monitor['id']), result)
    return result


def apply_color(expected, target):
    before = next((match for match in monitors() if same_monitor(expected, match)), None)
    if not before or before['profile']['source'] not in SOURCES:
        raise ValueError('A tela desconectou ou deixou de oferecer perfis ICC.')
    subprocess.run(['/usr/bin/kscreen-doctor', *command(int(before['id']), target)], check=True,
                   capture_output=True, text=True, timeout=12)
    after = next((match for match in monitors() if same_monitor(expected, match)), None)
    if not after or not all(after['profile'][key] == target[key] for key in ('source', 'path')):
        raise ValueError('O compositor não confirmou a aplicação deste perfil na tela escolhida.')


class Preview(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Prévia de cores do monitor')
        self.resize(525, 240)
        self.remaining = PREVIEW_SECONDS
        box = QVBoxLayout(self)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        box.addWidget(self.notice)
        samples = QHBoxLayout()
        for name, color in [('Branco', '#ffffff'), ('Cinza', '#808080'), ('Preto', '#141414'),
                            ('Vermelho', '#e44032'), ('Verde', '#21a46c'), ('Azul', '#396bdd')]:
            column = QVBoxLayout()
            patch = QFrame()
            patch.setMinimumSize(56, 56)
            patch.setStyleSheet(f'background-color:{color};border-radius:5px;border:1px solid palette(mid)')
            patch.setAccessibleName(name)
            column.addWidget(patch)
            label = QLabel(name)
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            column.addWidget(label)
            samples.addLayout(column)
        box.addLayout(samples)
        actions = QHBoxLayout()
        revert = QPushButton('Restaurar configuração anterior')
        revert.setDefault(True)
        revert.clicked.connect(self.reject)
        actions.addWidget(revert)
        keep = QPushButton('Manter perfil')
        keep.clicked.connect(self.accept)
        actions.addWidget(keep)
        box.addLayout(actions)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.countdown()

    def countdown(self):
        self.notice.setText(f'Confira as cores e a legibilidade. A configuração anterior volta em {self.remaining} segundos.')

    def tick(self):
        self.remaining -= 1
        if self.remaining <= 0:
            self.reject()
        else:
            self.countdown()

    def exec(self):
        self.timer.start(1000)
        try:
            return super().exec()
        finally:
            self.timer.stop()


class Window(QDialog):
    def __init__(self, selected=''):
        super().__init__()
        self.setWindowTitle('Perfis de cor por monitor')
        self.setWindowIcon(QIcon.fromTheme('preferences-desktop-color'))
        self.resize(650, 325)
        self.rows = []
        self.filename = ''
        body = QVBoxLayout(self)
        intro = QLabel('Escolha o perfil ICC para a tela e confira as cores antes de mantê-lo.')
        intro.setWordWrap(True)
        body.addWidget(intro)
        form = QFormLayout()
        self.screen = QComboBox()
        self.screen.setAccessibleName('Monitor')
        self.screen.currentIndexChanged.connect(self.selection)
        form.addRow('Monitor', self.screen)
        self.current = QLabel()
        self.current.setTextFormat(Qt.TextFormat.PlainText)
        self.current.setWordWrap(True)
        form.addRow('Em uso', self.current)
        self.file_label = QLabel('Nenhum arquivo selecionado')
        self.file_label.setTextFormat(Qt.TextFormat.PlainText)
        self.file_label.setWordWrap(True)
        form.addRow('Perfil selecionado', self.file_label)
        body.addLayout(form)
        actions = QHBoxLayout()
        choose = QPushButton(QIcon.fromTheme('document-open'), 'Selecionar ICC…')
        choose.clicked.connect(self.choose)
        actions.addWidget(choose)
        self.test = QPushButton(QIcon.fromTheme('document-preview'), 'Testar perfil')
        self.test.clicked.connect(self.test_profile)
        actions.addWidget(self.test)
        self.default = QPushButton(QIcon.fromTheme('edit-undo'), 'Testar padrão sRGB')
        self.default.clicked.connect(lambda: self.preview({'source': 'sRGB', 'path': ''}))
        actions.addWidget(self.default)
        body.addLayout(actions)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        body.addWidget(self.status)
        refresh = QPushButton(QIcon.fromTheme('view-refresh'), 'Detectar monitores')
        refresh.clicked.connect(lambda: self.refresh())
        body.addWidget(refresh, 0, Qt.AlignmentFlag.AlignLeft)
        body.addStretch()
        self.refresh(selected)

    def refresh(self, selected=''):
        old = selected or self.screen.currentText()
        try:
            self.rows = monitors()
            self.status.clear()
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            self.rows = []
            self.status.setText('Nenhum compositor com informações de cor disponíveis foi encontrado.')
        self.screen.blockSignals(True)
        self.screen.clear()
        for item in self.rows:
            name = display_backend.output_name(item)
            self.screen.addItem(name)
        self.screen.setCurrentIndex(max(0, self.screen.findText(old)))
        self.screen.blockSignals(False)
        self.selection()

    def selected(self):
        index = self.screen.currentIndex()
        return self.rows[index] if 0 <= index < len(self.rows) else None

    def selection(self):
        item = self.selected()
        state = item['profile'] if item else {}
        source = SOURCES.get(state.get('source'))
        self.current.setText((source + (' · ' + Path(state['path']).name if state.get('path') else ''))
                             if source else 'O compositor não anunciou suporte ICC nesta tela.')
        self.test.setEnabled(bool(source and self.filename))
        self.default.setEnabled(bool(source and state['source'] != 'sRGB'))

    def choose(self):
        filename, _ = QFileDialog.getOpenFileName(self, 'Escolher perfil ICC do monitor', '',
                                                  'Perfis de cor (*.icc *.icm *.ICC *.ICM)')
        if filename:
            self.filename = filename
            self.file_label.setText(Path(filename).name)
            self.selection()

    def test_profile(self):
        try:
            stored = install_profile(self.filename)
            self.preview({'source': 'ICC', 'path': str(stored)})
        except (OSError, ValueError) as error:
            self.status.setText(str(error))

    def preview(self, target):
        monitor = self.selected()
        if not monitor:
            return
        try:
            before = restore_value(monitor)
        except (ValueError, OSError) as error:
            self.status.setText(str(error))
            return
        if before == target:
            self.status.setText('O perfil selecionado já está em uso.')
            return
        confirmed = False
        try:
            apply_color(monitor, target)
            preview = Preview(self)
            screen = next((screen for screen in QApplication.screens()
                           if screen.name() == display_backend.output_name(monitor)), None)
            if screen:
                preview.move(screen.availableGeometry().center() - preview.rect().center())
            confirmed = preview.exec() == QDialog.DialogCode.Accepted
            message = 'Perfil mantido para o monitor.' if confirmed else 'Configuração anterior restaurada.'
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            message = 'Não foi possível testar o perfil. ' + str(error)
        if not confirmed:
            try:
                apply_color(monitor, before)
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                message = 'A tela não confirmou a restauração. ' + str(error)
        self.refresh()
        self.status.setText(message)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--monitor', default='')
    args = parser.parse_args()
    app = QApplication(sys.argv)
    app.setDesktopFileName('linuxbr-color-profiles')
    window = Window(args.monitor)
    window.show()
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
