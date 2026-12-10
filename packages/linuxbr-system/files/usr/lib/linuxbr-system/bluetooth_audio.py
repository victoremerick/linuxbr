#!/usr/bin/python3
"""Bluetooth playback and headset profiles using the active audio server."""
import json
import math
from pathlib import Path
import re
import struct
import subprocess
import sys
import tempfile
import time
import wave

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QComboBox, QDialog, QFormLayout, QHBoxLayout, QLabel, QPushButton, QVBoxLayout

from audio import pactl
from desktop_jobs import Query


CARD_NAME = re.compile(r'bluez_card\.[A-Za-z0-9_.-]{1,100}')
PROFILE_NAME = re.compile(r'[a-zA-Z0-9_.+-]{1,150}')
SINK_NAME = re.compile(r'[A-Za-z0-9_.:-]{1,240}')
CODECS = {'sbc_xq': 'SBC XQ', 'sbc-xq': 'SBC XQ', 'msbc': 'mSBC', 'cvsd': 'CVSD',
          'aptx_hd': 'aptX HD', 'aptx': 'aptX', 'ldac': 'LDAC', 'aac': 'AAC', 'lc3': 'LC3'}


def purpose(profile):
    value = profile.lower().replace('_', '-')
    if 'a2dp' in value or value.startswith('high-fidelity'):
        return 'Mídia estéreo (A2DP)'
    if any(key in value for key in ('headset', 'handsfree', 'hfp', 'hsp')):
        return 'Chamadas com fone e microfone (HFP/HSP)'
    if 'bap' in value or 'lc3' in value:
        return 'Bluetooth LE Audio'
    return 'Perfil do dispositivo'


def profile_options(card):
    profiles = card.get('profiles') or {}
    if isinstance(profiles, list):
        profiles = {value['name']: value for value in profiles if isinstance(value, dict) and 'name' in value}
    result = []
    for name, profile in profiles.items():
        if not PROFILE_NAME.fullmatch(name) or name == 'off' or profile.get('available') in ('no', False):
            continue
        result.append({'id': name, 'title': profile.get('description') or name, 'purpose': purpose(name)})
    return result


def associated(card, row):
    if row.get('card') is not None and card.get('index') is not None and row['card'] == card['index']:
        return True
    prefix = card['name'].split('.', 1)[1].casefold()
    name = row.get('name', '').casefold()
    return any(name.startswith(value + prefix + '.') or name == value + prefix
               for value in ('bluez_output.', 'bluez_input.', 'bluez_sink.', 'bluez_source.'))


def codec_for(card, sinks, sources):
    for row in sinks + sources + [card]:
        properties = row.get('properties', {})
        codec = properties.get('api.bluez5.codec') or properties.get('bluetooth.codec')
        if isinstance(codec, str) and re.fullmatch(r'[A-Za-z0-9 ._+-]{1,70}', codec):
            return CODECS.get(codec.casefold(), codec.upper())
    return ''


def list_devices():
    cards, sinks, sources = [json.loads(pactl('--format=json', 'list', value))
                             for value in ('cards', 'sinks', 'sources')]
    result = []
    for card in cards:
        name = card.get('name', '')
        if not CARD_NAME.fullmatch(name):
            continue
        active = card.get('active_profile')
        if isinstance(active, dict):
            active = active.get('name')
        playback = [row for row in sinks if associated(card, row)]
        recording = [row for row in sources if associated(card, row) and not row.get('name', '').endswith('.monitor')]
        result.append({'id': name, 'index': card.get('index'), 'active': active or '',
                       'name': card.get('properties', {}).get('device.description') or name,
                       'profiles': profile_options(card), 'codec': codec_for(card, playback, recording),
                       'playback': playback, 'recording': recording})
    return result


def switch(card_id, profile_id):
    current = next((item for item in list_devices() if item['id'] == card_id), None)
    if not current or not any(option['id'] == profile_id for option in current['profiles']):
        raise ValueError('O perfil escolhido saiu da lista de modos disponíveis.')
    pactl('set-card-profile', card_id, profile_id)
    for attempt in range(4):
        if attempt:
            time.sleep(0.25)
        updated = list_devices()
        if any(item['id'] == card_id and item['active'] == profile_id for item in updated):
            return updated
    raise ValueError('O serviço de áudio não confirmou a troca de perfil.')


def tone(path):
    rate = 16000
    with wave.open(str(path), 'wb') as output:
        output.setparams((1, 2, rate, 0, 'NONE', 'not compressed'))
        data = [struct.pack('<h', round(2800 * min(1, i / 500, (rate - i) / 500) * math.sin(2 * math.pi * 440 * i / rate)))
                for i in range(rate)]
        output.writeframes(b''.join(data))


def test_playback(card_id):
    picked = next((item for item in list_devices() if item['id'] == card_id), None)
    if not picked or not picked['playback']:
        raise ValueError('Este perfil não oferece uma saída de som ativa.')
    output = picked['playback'][0].get('name', '')
    if not SINK_NAME.fullmatch(output):
        raise ValueError('A saída de som Bluetooth deixou de estar disponível.')
    with tempfile.TemporaryDirectory(prefix='linuxbr-tom-bluetooth-') as directory:
        sample = Path(directory) / 'teste.wav'
        tone(sample)
        subprocess.run(['/usr/bin/paplay', '--device=' + output, '--client-name=Teste Bluetooth Linux BR', str(sample)],
                       check=True, timeout=10, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
    return output


class Window(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Áudio Bluetooth')
        self.setWindowIcon(QIcon.fromTheme('audio-headphones'))
        self.resize(720, 365)
        self.devices = []
        self.process = None
        body = QVBoxLayout(self)
        guidance = QLabel('Use A2DP para ouvir em estéreo. Para chamadas, escolha um modo HFP ou HSP que disponibilize o microfone.')
        guidance.setWordWrap(True)
        body.addWidget(guidance)
        form = QFormLayout()
        self.device = QComboBox()
        self.device.setAccessibleName('Dispositivo de áudio Bluetooth')
        form.addRow('Dispositivo', self.device)
        self.profile = QComboBox()
        self.profile.setAccessibleName('Perfil de áudio Bluetooth')
        self.profile.setMinimumContentsLength(20)
        self.profile.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        form.addRow('Selecionar perfil', self.profile)
        self.active = QLabel()
        self.codec = QLabel()
        self.paths = QLabel()
        for label in (self.active, self.codec, self.paths):
            label.setWordWrap(True)
            label.setTextFormat(Qt.TextFormat.PlainText)
        form.addRow('Modo em uso', self.active)
        form.addRow('Codec em uso', self.codec)
        form.addRow('Som e microfone', self.paths)
        body.addLayout(form)
        buttons = QHBoxLayout()
        self.apply_button = QPushButton(QIcon.fromTheme('dialog-ok'), 'Aplicar perfil')
        self.apply_button.clicked.connect(self.apply)
        self.sound_button = QPushButton(QIcon.fromTheme('audio-volume-high'), 'Ouvir som de teste')
        self.sound_button.clicked.connect(self.play)
        self.refresh_button = QPushButton(QIcon.fromTheme('view-refresh'), 'Detectar dispositivos')
        self.refresh_button.clicked.connect(self.refresh)
        for button in (self.apply_button, self.sound_button, self.refresh_button):
            buttons.addWidget(button)
        body.addLayout(buttons)
        self.status = QLabel('Consultando o serviço de áudio…')
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        body.addWidget(self.status)
        body.addStretch()
        self.device.currentIndexChanged.connect(self.show_device)
        self.profile.currentIndexChanged.connect(self.actions)
        self.refresh()

    def work(self, task, completed):
        if self.process is not None:
            return
        job = self.process = Query(task, self)
        job.result.connect(completed)
        job.failed.connect(self.failed)
        job.finished.connect(self.finished)
        job.finished.connect(job.deleteLater)
        self.actions()
        job.start()

    def failed(self, _error):
        self.status.setText('A operação de áudio não terminou. Confira a conexão Bluetooth e tente novamente.')

    def finished(self):
        self.process = None
        self.actions()

    def refresh(self):
        self.status.setText('Consultando o serviço de áudio…')
        self.work(list_devices, self.loaded)

    def loaded(self, rows):
        selection = self.device.currentData()
        self.devices = rows
        self.device.blockSignals(True)
        self.device.clear()
        for item in rows:
            self.device.addItem(item['name'], item['id'])
        self.device.setCurrentIndex(max(0, self.device.findData(selection)))
        self.device.blockSignals(False)
        self.show_device()
        self.status.setText('Perfis atualizados.' if rows else 'Nenhum dispositivo de áudio Bluetooth está conectado.')

    def selected(self):
        key = self.device.currentData()
        return next((item for item in self.devices if item['id'] == key), None)

    def show_device(self):
        selected = self.selected()
        self.profile.blockSignals(True)
        self.profile.clear()
        if selected:
            for option in selected['profiles']:
                title = option['purpose'] + ' · ' + option['title']
                self.profile.addItem(title, option['id'])
                self.profile.setItemData(self.profile.count() - 1, title, Qt.ItemDataRole.ToolTipRole)
            self.profile.setCurrentIndex(max(0, self.profile.findData(selected['active'])))
        self.profile.blockSignals(False)
        self.active.setText(purpose(selected['active']) if selected and selected['active'] else 'Indisponível')
        self.codec.setText((selected['codec'] if selected else '') or 'Não informado pelo serviço de áudio')
        self.paths.setText(' · '.join((('Som disponível' if selected['playback'] else 'Sem saída de som'),
                                       ('Microfone disponível' if selected['recording'] else 'Sem entrada de microfone')))
                           if selected else 'Indisponíveis')
        self.actions()

    def actions(self):
        selected = self.selected()
        ready = self.process is None
        self.apply_button.setEnabled(bool(ready and selected and self.profile.currentData() and
                                           self.profile.currentData() != selected['active']))
        self.sound_button.setEnabled(bool(ready and selected and selected['playback']))
        self.refresh_button.setEnabled(ready)

    def apply(self):
        item = self.selected()
        if item and self.profile.currentData():
            target = self.profile.currentData()
            self.status.setText('Aplicando o modo escolhido…')
            self.work(lambda: switch(item['id'], target), self.loaded)

    def play(self):
        item = self.selected()
        if item:
            self.status.setText('Tocando o som de teste no dispositivo escolhido…')
            self.work(lambda: test_playback(item['id']),
                      lambda _: self.status.setText('Som de teste enviado à saída Bluetooth.'))

    def reject(self):
        if self.process is None:
            super().reject()

    def closeEvent(self, event):
        if self.process is None:
            super().closeEvent(event)
        else:
            event.ignore()


def main():
    app = QApplication(sys.argv)
    app.setDesktopFileName('linuxbr-bluetooth-audio')
    window = Window()
    window.show()
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
