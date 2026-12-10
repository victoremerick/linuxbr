"""Record an authorized window or monitor and review the local video."""
import os
from pathlib import Path
import shutil
import sys
import tempfile
import time

from PyQt6.QtCore import Qt, QTimer, QUrl
from PyQt6.QtGui import QDesktopServices, QIcon
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
from PyQt6.QtMultimediaWidgets import QVideoWidget
from PyQt6.QtWidgets import QApplication, QComboBox, QFileDialog, QFormLayout, QHBoxLayout, QSlider

from desktop_recording_backend import Portal, Recording, audio_sources, gst_api
from explorer_integrity import publish_file
from file_tools import message, plain_label
from file_workflows import WorkDialog, button, confirm
from visual_style import BUTTONS


class ScreenRecorder(WorkDialog):
    def __init__(self):
        super().__init__('Gravador de tela')
        self.setWindowIcon(QIcon.fromTheme('media-record'))
        self.resize(735, 555)
        base = Path(os.environ.get('XDG_CACHE_HOME', Path.home() / '.cache')) / 'linuxbr/gravacoes'
        base.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.temporary = tempfile.TemporaryDirectory(prefix='sessao-', dir=base)
        self.video_path = Path(self.temporary.name) / 'previa.webm'
        self.capture = None
        self.paused = False
        self.finished_at = None
        self.ready = False
        self.exported = False
        self.layout.addWidget(plain_label('Escolha a origem. O sistema pedirá que você confirme a janela ou o monitor antes de gravar.'))
        form = QFormLayout()
        self.source = QComboBox()
        self.source.addItem('Monitor inteiro', 1)
        self.source.addItem('Uma janela', 2)
        form.addRow('Gravar', self.source)
        self.audio = QComboBox()
        self.audio.addItem('Sem áudio', '')
        for label, device in audio_sources():
            self.audio.addItem(label, device)
        form.addRow('Áudio', self.audio)
        self.layout.addLayout(form)

        row = QHBoxLayout()
        self.start_button = button('Selecionar e gravar…', 'media-record', self.start)
        self.pause_button = button('Pausar', 'media-playback-pause', self.toggle_pause)
        self.stop_button = button('Parar gravação', 'media-playback-stop', self.finish_capture)
        for control in (self.start_button, self.pause_button, self.stop_button):
            row.addWidget(control)
        row.addStretch(1)
        self.layout.addLayout(row)

        self.video = QVideoWidget()
        self.video.setAccessibleName('Prévia da gravação')
        self.layout.addWidget(self.video, 1)
        self.player = QMediaPlayer(self)
        self.output = QAudioOutput(self)
        self.output.setVolume(0.6)
        self.player.setAudioOutput(self.output)
        self.player.setVideoOutput(self.video)
        self.player.errorOccurred.connect(self.playback_error)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setAccessibleName('Posição da prévia')
        self.slider.setRange(0, 0)
        self.player.durationChanged.connect(lambda milliseconds: self.slider.setRange(0, milliseconds))
        self.player.positionChanged.connect(self.slider.setValue)
        self.slider.sliderMoved.connect(self.player.setPosition)
        self.layout.addWidget(self.slider)
        preview = QHBoxLayout()
        self.play_button = button('Reproduzir prévia', 'media-playback-start', self.play)
        self.open_button = button('Abrir em outro reprodutor', 'video-x-generic', self.open_preview)
        self.export_button = button('Exportar gravação…', 'document-export', self.export)
        preview.addWidget(self.play_button)
        preview.addWidget(self.open_button)
        preview.addStretch(1)
        preview.addWidget(self.export_button)
        self.layout.addLayout(preview)
        self.ticker = QTimer(self)
        self.ticker.setInterval(120)
        self.ticker.timeout.connect(self.review_pipeline)
        self.adjust_controls()

    def adjust_controls(self):
        working = self.capture is not None
        active = working and self.finished_at is None
        self.start_button.setEnabled(not working)
        self.source.setEnabled(not working)
        self.audio.setEnabled(not working)
        self.pause_button.setEnabled(active)
        self.stop_button.setEnabled(active)
        self.slider.setEnabled(self.ready)
        for control in (self.play_button, self.open_button, self.export_button):
            control.setEnabled(self.ready)

    def confirm_discard(self):
        return (not self.ready or self.exported or confirm(
            self, 'Descartar gravação', 'A gravação atual ainda não foi exportada. Deseja descartá-la?', [self.video_path.name]))

    def start(self):
        if self.capture or not self.confirm_discard():
            return
        try:
            gst_api()
        except ValueError as error:
            self.status.setText(str(error))
            return
        kind, device = self.source.currentData(), self.audio.currentData()
        parent = f'x11:{int(self.winId()):x}' if QApplication.platformName() == 'xcb' else ''
        self.run(lambda: Portal().select(kind, parent), lambda stream: self.begin(stream, device))

    def begin(self, stream, audio):
        self.player.stop()
        self.player.setSource(QUrl())
        self.ready = self.exported = False
        self.video_path.unlink(missing_ok=True)
        try:
            self.capture = Recording(self.video_path, stream, audio)
            self.capture.set_recording(True)
        except (OSError, ValueError) as error:
            stream.close()
            self.reset_capture()
            self.status.setText(str(error))
            return
        self.paused = False
        self.finished_at = None
        self.status.setText('Gravando janela ou monitor.')
        self.pause_button.setText('Pausar')
        self.pause_button.setIcon(QIcon.fromTheme('media-playback-pause'))
        self.adjust_controls()
        self.ticker.start()

    def toggle_pause(self):
        if not self.capture:
            return
        try:
            self.capture.set_recording(self.paused)
        except ValueError as error:
            self.abort(str(error))
            return
        self.paused = not self.paused
        self.status.setText('Gravação pausada.' if self.paused else 'Gravando janela ou monitor.')
        self.pause_button.setText('Continuar' if self.paused else 'Pausar')
        self.pause_button.setIcon(QIcon.fromTheme('media-playback-start' if self.paused else 'media-playback-pause'))

    def finish_capture(self):
        if not self.capture:
            return
        try:
            self.capture.stop()
        except ValueError as error:
            self.abort(str(error))
            return
        self.finished_at = time.monotonic()
        self.status.setText('Finalizando o arquivo de vídeo…')
        self.adjust_controls()

    def review_pipeline(self):
        try:
            if self.capture.event():
                self.reset_capture()
                if not self.video_path.is_file() or self.video_path.stat().st_size < 256:
                    self.abort('A gravação não contém imagens suficientes.')
                    return
                self.ready = True
                self.player.setSource(QUrl.fromLocalFile(str(self.video_path)))
                self.status.setText('Gravação pronta para revisar e exportar.')
                self.adjust_controls()
            elif self.finished_at is not None and time.monotonic() - self.finished_at > 12:
                self.abort('O sistema não conseguiu finalizar o arquivo de gravação.')
        except (OSError, ValueError) as error:
            self.abort(str(error))

    def reset_capture(self):
        self.ticker.stop()
        if self.capture is not None:
            self.capture.close()
            self.capture = None
        self.finished_at = None
        self.adjust_controls()

    def abort(self, reason):
        self.ready = False
        self.reset_capture()
        self.status.setText(reason)

    def play(self):
        if self.player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
            self.play_button.setText('Reproduzir prévia')
        else:
            self.player.play()
            self.play_button.setText('Pausar prévia')

    def playback_error(self, _error, text):
        if text:
            self.status.setText('A prévia interna falhou. Você pode revisar em outro reprodutor. ' + text)

    def open_preview(self):
        QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.video_path)))

    def export(self):
        path, _ = QFileDialog.getSaveFileName(self, 'Exportar gravação', 'Gravação.webm', 'Vídeo WebM (*.webm)')
        if not path:
            return
        target = Path(path)
        if target.suffix.lower() != '.webm':
            target = target.with_suffix('.webm')

        def copy():
            with publish_file(target, '.webm') as staged:
                shutil.copyfile(self.video_path, staged)
            return target

        def done(saved):
            self.exported = True
            self.status.setText(f'Gravação exportada em {saved}.')

        self.run(copy, done)

    def reject(self):
        if self.worker:
            return
        if self.capture and not confirm(self, 'Encerrar gravação', 'Deseja encerrar a gravação e revisar o vídeo?', ['Finalizar gravação']):
            return
        if self.capture:
            self.finish_capture()
        elif self.confirm_discard():
            self.player.stop()
            self.player.setSource(QUrl())
            self.temporary.cleanup()
            super().reject()

    def closeEvent(self, event):
        event.ignore()
        self.reject()


def main():
    app = QApplication([sys.argv[0]])
    app.setApplicationName('Gravador de tela')
    app.setDesktopFileName('linuxbr-screen-recorder')
    app.setStyleSheet(BUTTONS)
    try:
        ScreenRecorder().exec()
    except (OSError, ValueError) as error:
        message(None, 'Gravador de tela', str(error), warning=True)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
