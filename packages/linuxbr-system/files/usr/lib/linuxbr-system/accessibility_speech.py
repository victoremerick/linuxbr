"""Control local captions and focused-field dictation."""
from collections import deque
import selectors
import sys
from threading import Event
import time

from gi.repository import GLib
from PyQt6.QtCore import QRect, QThread, QTimer, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QCursor, QFont, QIcon, QPainter
from PyQt6.QtWidgets import (QApplication, QComboBox, QDoubleSpinBox, QFormLayout, QHBoxLayout,
                             QLineEdit, QSpinBox)

from accessibility_input import KWinBridge, Overlay, atspi_api, current_field, insert_dictation, safe_editable
from accessibility_speech_backend import Speech, microphone, prepare, ready
from desktop_productivity import desktop_state
from desktop_recording_backend import audio_sources
from file_tools import plain_label
from file_workflows import WorkDialog, button
from visual_style import BUTTONS


class SpeechWorker(QThread):
    changed = pyqtSignal(bool, str)
    opened = pyqtSignal()
    failed = pyqtSignal(str)

    def __init__(self, source, parent=None):
        super().__init__(parent)
        self.source = source
        self.stop_requested = Event()
        self.discard = False

    def stop(self, discard=False):
        self.discard |= discard
        self.stop_requested.set()

    def run(self):
        speech = None
        try:
            speech = Speech()
            if self.stop_requested.is_set():
                return
            with microphone(self.source) as stream, selectors.DefaultSelector() as poll:
                poll.register(stream.stdout, selectors.EVENT_READ)
                self.opened.emit()
                while not self.stop_requested.is_set():
                    if not poll.select(timeout=.16):
                        continue
                    pcm = stream.stdout.read1(4096)
                    if not pcm:
                        raise ValueError('A captura da fonte de áudio foi interrompida.')
                    final, text = speech.feed(pcm)
                    if text:
                        self.changed.emit(final, text)
                if not self.discard and (final := speech.finish()):
                    self.changed.emit(True, final)
        except (OSError, ValueError, AttributeError) as error:
            self.failed.emit(str(error))
        finally:
            if speech is not None:
                speech.close()


class CaptionDisplay(Overlay):
    def __init__(self):
        super().__init__()
        self.text = ''
        self.position = 'bottom'
        self.font_size = 32
        self.setAccessibleName('Legendas locais')

    def paintEvent(self, _event):
        if not self.text:
            return
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        font = QFont(painter.font())
        font.setPixelSize(self.font_size)
        painter.setFont(font)
        flags = Qt.AlignmentFlag.AlignHCenter | Qt.TextFlag.TextWordWrap
        width = min(int(self.width() * .84), 1150)
        measured = painter.boundingRect(QRect(0, 0, width - 32, self.height()), flags, self.text)
        height = measured.height() + 24
        center_top = {'top': 32, 'bottom': self.height() - height - 48, 'center': (self.height() - height) // 2}
        rect = QRect((self.width() - width) // 2, max(12, center_top[self.position]), width, height)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(13, 22, 39, 230))
        painter.drawRoundedRect(rect, 9, 9)
        painter.setPen(QColor(255, 255, 255))
        painter.drawText(rect.adjusted(12, 12, -12, -12), flags, self.text)


class DictationDisplay(Overlay):
    def __init__(self):
        super().__init__()
        self.setAccessibleName('Microfone ativo')

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        info = QRect(self.width() // 2 - 100, 18, 200, 42)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(13, 22, 39, 230))
        painter.drawRoundedRect(info, 9, 9)
        painter.setBrush(QColor('#ef737b'))
        painter.drawEllipse(info.x() + 14, info.y() + 15, 12, 12)
        painter.setPen(QColor('white'))
        painter.drawText(info.adjusted(36, 0, -8, 0), Qt.AlignmentFlag.AlignVCenter, 'Microfone ativo')


SPEECH_SOURCES = {'top': 'Em cima', 'center': 'No centro', 'bottom': 'Embaixo'}
SHORTCUT = 'Meta+Alt+D'


class SpeechPanel(WorkDialog):
    def __init__(self, mode):
        name = 'Ditado por voz' if mode == 'dictation' else 'Legendas locais'
        super().__init__(name)
        self.mode = mode
        self.setWindowIcon(QIcon.fromTheme('audio-input-microphone' if mode == 'dictation' else 'media-view-subtitles'))
        self.resize(700, 440)
        self.settings = desktop_state()
        self.reader = None
        self.destination = None
        self.atspi = None
        self.last_text = 0
        self.queue = deque()
        self.overlay = DictationDisplay() if mode == 'dictation' else CaptionDisplay()
        self.bridge = KWinBridge('ditado', self) if mode == 'dictation' else None
        if self.bridge:
            self.bridge.activated.connect(self.keyboard)
            self.bridge.initialized.connect(self.shortcut_ready)
        self.ready_alarm = QTimer(self)
        self.ready_alarm.setSingleShot(True)
        self.ready_alarm.timeout.connect(self.shortcut_failed)
        if mode == 'dictation':
            explanation = ('Ative o atalho, focalize um campo de texto compatível e pressione Super+Alt+D para ditar. '
                           'Pressione o mesmo atalho para parar. Campos de senha ficam bloqueados.')
        else:
            explanation = 'Escolha um microfone ou o som do sistema para mostrar legendas em português. A fala é processada neste computador.'
        self.layout.addWidget(plain_label(explanation))
        form = QFormLayout()
        self.sources = QComboBox()
        form.addRow('Fonte de áudio' if mode != 'dictation' else 'Microfone', self.sources)
        self.monitor = QComboBox()
        for screen in QApplication.screens():
            self.monitor.addItem(screen.name() or 'Monitor', screen)
        if self.mode != 'dictation':
            form.addRow('Monitor das legendas', self.monitor)
            self.position = QComboBox()
            for name, label in SPEECH_SOURCES.items():
                self.position.addItem(label, name)
            form.addRow('Posição', self.position)
            self.size_control = QSpinBox()
            self.size_control.setRange(16, 76)
            self.size_control.setSuffix(' px')
            form.addRow('Tamanho do texto', self.size_control)
            self.delay = QDoubleSpinBox()
            self.delay.setRange(0, 10)
            self.delay.setSingleStep(.2)
            self.delay.setDecimals(1)
            self.delay.setSuffix(' s')
            form.addRow('Atraso', self.delay)
            for source in (self.monitor.currentIndexChanged, self.position.currentIndexChanged,
                           self.size_control.valueChanged, self.delay.valueChanged):
                source.connect(self.preview)
        else:
            self.demo = QLineEdit()
            self.demo.setPlaceholderText('Campo de teste para ditado')
            self.demo.setAccessibleName('Campo de teste de ditado')
            form.addRow('Teste local', self.demo)
        self.layout.addLayout(form)
        row = QHBoxLayout()
        self.prepare_button = button('Preparar português…', 'system-software-install', self.prepare_language)
        row.addWidget(self.prepare_button)
        row.addWidget(button('Atualizar fontes', 'view-refresh', self.refresh_sources))
        self.toggle_button = button(
            'Ativar atalho' if mode == 'dictation' else 'Iniciar legendas', 'audio-input-microphone',
            self.toggle_shortcut if mode == 'dictation' else self.toggle_capture)
        row.addWidget(self.toggle_button)
        self.layout.addLayout(row)
        self.layout.addStretch(1)
        self.ticker = QTimer(self)
        self.ticker.setInterval(100)
        self.ticker.timeout.connect(self.tick)
        self.refresh_sources()
        self.load_preferences()
        self.ticker.start()
        self.status.setText('Português disponível.' if ready() else 'Prepare o pacote de português antes de iniciar.')

    def refresh_sources(self):
        selection = self.sources.currentData()
        self.sources.clear()
        self.sources.addItem('Escolha a fonte', '')
        for name, source in audio_sources():
            if self.mode != 'dictation' or not source.endswith('.monitor'):
                self.sources.addItem(name, source)
        self.sources.setCurrentIndex(max(0, self.sources.findData(selection)))

    def load_preferences(self):
        value = self.settings.read().get('speech', {}).get(self.mode, {})
        self.sources.setCurrentIndex(max(0, self.sources.findData(value.get('source'))))
        if self.mode != 'dictation':
            self.position.setCurrentIndex(max(0, self.position.findData(value.get('position', 'bottom'))))
            self.size_control.setValue(value.get('size', 32))
            self.delay.setValue(value.get('delay', 0.0))

    def save_preferences(self):
        values = {'source': self.sources.currentData()}
        if self.mode != 'dictation':
            values.update(position=self.position.currentData(), size=self.size_control.value(), delay=self.delay.value())
        with self.settings.update() as store:
            store.setdefault('speech', {})[self.mode] = values

    def prepare_language(self):
        if self.reader:
            return
        if ready():
            self.status.setText('O pacote de português está disponível.')
            return
        from file_workflows import confirm
        if confirm(self, 'Preparar reconhecimento de português', 'Baixar aproximadamente 38 MB para reconhecer voz sem internet?',
                   ['Biblioteca de reconhecimento e dados de português conferidos por SHA-256.']):
            self.run(prepare, lambda _: self.status.setText('Português pronto para uso offline.'))

    def toggle_shortcut(self):
        if self.bridge.enabled:
            self.stop_capture(True)
            self.bridge.stop()
            self.ready_alarm.stop()
            self.toggle_button.setText('Ativar atalho')
            self.status.setText('Atalho do microfone desativado.')
            return
        if not self.sources.currentData() or not ready():
            self.status.setText('Prepare português e selecione um microfone para ativar o ditado.')
            return
        try:
            self.atspi = atspi_api()
            self.bridge.start(shortcut={'keys': SHORTCUT, 'label': 'Iniciar ou parar ditado'})
            self.ready_alarm.start(3800)
            self.status.setText('Aguardando o atalho do KWin…')
        except (OSError, ValueError) as error:
            self.status.setText(str(error))

    def shortcut_ready(self, success):
        self.ready_alarm.stop()
        if not success:
            self.shortcut_failed()
            return
        self.toggle_button.setText('Desativar atalho')
        self.status.setText('Atalho ativo. Focalize um campo e pressione Super+Alt+D.')

    def shortcut_failed(self):
        self.bridge.stop()
        self.toggle_button.setText('Ativar atalho')
        self.status.setText('O atalho não está disponível. Confira os atalhos globais do Plasma.')

    def keyboard(self):
        if self.reader:
            self.stop_capture()
        else:
            try:
                self.destination = current_field(self.atspi)
                if self.destination is None:
                    raise ValueError('Focalize um campo acessível de texto comum. O microfone permanece desligado.')
                self.begin_capture()
            except (GLib.Error, ValueError) as error:
                self.status.setText(str(error))

    def toggle_capture(self):
        if self.reader:
            self.stop_capture()
        else:
            self.begin_capture()

    def begin_capture(self):
        source = self.sources.currentData()
        if not source or not ready():
            self.status.setText('Prepare português e escolha a fonte de áudio.')
            return
        self.reader = SpeechWorker(source, self)
        self.reader.opened.connect(self.active)
        self.reader.changed.connect(self.speech)
        self.reader.failed.connect(self.fail)
        self.reader.finished.connect(self.stopped)
        self.reader.start()
        self.status.setText('Iniciando o reconhecimento local…')

    def active(self):
        if self.mode == 'dictation':
            self.overlay.display(QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen())
            self.status.setText('Microfone ativo. Super+Alt+D interrompe o ditado.')
        else:
            self.toggle_button.setText('Parar legendas')
            self.status.setText('Legendas ativas. Aguardando fala…')

    def speech(self, final, text):
        if self.mode == 'dictation':
            if not final or self.destination is None:
                return
            try:
                if not insert_dictation(self.atspi, self.destination, text + ' '):
                    raise ValueError('O campo mudou ou deixou de aceitar texto.')
            except (GLib.Error, ValueError) as error:
                self.stop_capture(True)
                self.status.setText(str(error))
            return
        self.queue.append((time.monotonic() + self.delay.value(), text))

    def fail(self, why):
        self.status.setText(why)

    def stop_capture(self, discard=False):
        if self.reader:
            self.reader.stop(discard)
        if discard:
            self.destination = None

    def stopped(self):
        self.reader.deleteLater()
        self.reader = None
        self.destination = None
        self.queue.clear()
        self.overlay.hide()
        if self.mode != 'dictation':
            self.toggle_button.setText('Iniciar legendas')
        if self.status.text().startswith(('Microfone ativo', 'Legendas ativas')):
            self.status.setText('Captura encerrada.')

    def preview(self, *_):
        if self.mode != 'dictation' and hasattr(self, 'size_control'):
            self.overlay.font_size = self.size_control.value()
            self.overlay.position = self.position.currentData()
            if self.overlay.text:
                self.overlay.display(self.monitor.currentData())

    def tick(self):
        now = time.monotonic()
        if self.mode == 'dictation':
            if self.reader and not safe_editable(self.atspi, self.destination):
                self.stop_capture(True)
                self.status.setText('O foco mudou. A captura do microfone foi interrompida.')
            return
        while self.queue and self.queue[0][0] <= now:
            _, self.overlay.text = self.queue.popleft()
            self.last_text = now
            self.overlay.display(self.monitor.currentData())
        if self.overlay.isVisible() and now - self.last_text > 4:
            self.overlay.hide()

    def reject(self):
        if self.worker:
            return
        self.stop_capture(True)
        if self.reader and not self.reader.wait(3000):
            self.status.setText('Encerrando o dispositivo de áudio…')
            return
        if self.bridge:
            self.bridge.stop()
        self.overlay.hide()
        try:
            self.save_preferences()
        except OSError:
            pass
        super().reject()

    def closeEvent(self, event):
        event.ignore()
        self.reject()


def main():
    app = QApplication([sys.argv[0]])
    mode = 'dictation' if sys.argv[1:] == ['--ditado'] else 'captions'
    app.setDesktopFileName('linuxbr-dictation' if mode == 'dictation' else 'linuxbr-captions')
    app.setStyleSheet(BUTTONS)
    SpeechPanel(mode).exec()
    return 0


if __name__ == '__main__':
    sys.exit(main())
