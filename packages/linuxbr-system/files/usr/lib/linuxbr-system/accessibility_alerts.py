"""Configure visible and tactile feedback for categorized Plasma alerts."""
import argparse
import ctypes
import os
from pathlib import Path
import re
import sys

from PyQt6.QtCore import QLockFile, QPoint, QRect, QTimer, Qt
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QComboBox, QDialog, QFormLayout, QHBoxLayout, QVBoxLayout

from accessibility_input import Overlay
from desktop_productivity import desktop_state
from file_tools import message, plain_label
from file_workflows import button
from gamepad_test import SDLController
from visual_style import BUTTONS


TYPES = {'call': 'Chamada recebida', 'alarm': 'Alarme'}
VISUAL = {'off': 'Desativado', 'ribbon': 'Faixa de aviso', 'outline': 'Contorno e faixa'}
VIBRATION = {'off': 'Desativado', 'pulse': 'Pulso curto', 'double': 'Dois pulsos', 'long': 'Pulso longo'}
PULSES = {'pulse': [(0, 280)], 'double': [(0, 230), (510, 230)], 'long': [(0, 740)]}
DEVICE_ID = re.compile('[a-f0-9]{64}\\Z')


def selected_patterns(raw, category):
    value = raw.get(category, {})
    visual, haptic = value.get('visual', 'off'), value.get('tactile', 'off')
    device = raw.get('device', '')
    if visual not in VISUAL or haptic not in VIBRATION or not isinstance(device, str):
        raise ValueError('Os padrões de sinalização estão inválidos.')
    return visual, haptic, device


def capable(controller):
    method = getattr(controller.library, 'SDL_GameControllerHasRumble', None)
    if method is None:
        return False
    method.argtypes = [ctypes.c_void_p]
    method.restype = ctypes.c_int
    return bool(controller.controller and method(controller.controller))


def controllers():
    controller = SDLController()
    found = []
    try:
        for index, title in controller.devices():
            try:
                identifier, serial = controller.open(index)
                if capable(controller):
                    found.append((identifier, title, serial))
            except ValueError:
                continue
        counts = {identifier: sum(other[0] == identifier for other in found) for identifier, _, _ in found}
        return [(key, name) for key, name, _ in found if counts[key] == 1]
    finally:
        controller.shutdown()


def open_feedback(identifier):
    if not DEVICE_ID.fullmatch(identifier):
        raise ValueError('Escolha um dispositivo de vibração.')
    selected = None
    probe = SDLController()
    try:
        for index, _ in probe.devices():
            try:
                key, _ = probe.open(index)
            except ValueError:
                continue
            if key == identifier and capable(probe):
                if selected is not None:
                    raise ValueError('Há dois controles iguais. Mantenha conectado apenas o que você deseja usar.')
                selected = index
        if selected is None:
            raise ValueError('O controle escolhido não está disponível para vibração.')
        probe.open(selected)
        return probe
    except BaseException:
        probe.shutdown()
        raise


class AlertOverlay(Overlay):
    def __init__(self, category, mode):
        super().__init__()
        self.category, self.mode = category, mode
        self.setAccessibleName(TYPES[category])

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        accent = QColor('#83d5ff' if self.category == 'call' else '#ffce78')
        if self.mode == 'outline':
            painter.setPen(QPen(QColor(10, 19, 35), 11))
            painter.drawRect(self.rect().adjusted(6, 6, -7, -7))
            painter.setPen(QPen(accent, 5))
            painter.drawRect(self.rect().adjusted(6, 6, -7, -7))
        pane = QRect(max(12, self.width() // 2 - 165), 22, min(330, self.width() - 24), 59)
        painter.setPen(QPen(accent, 2))
        painter.setBrush(QColor(10, 19, 35, 235))
        painter.drawRoundedRect(pane, 10, 10)
        painter.setFont(QFont('Sans Serif', 19, QFont.Weight.DemiBold))
        painter.setPen(QColor('white'))
        painter.drawText(pane, Qt.AlignmentFlag.AlignCenter, TYPES[self.category])


class SignalRun:
    def __init__(self, category, visual, vibration, identifier, screen):
        self.overlay = None
        self.driver = None
        self.timers = []
        self.health = ''
        if visual != 'off':
            self.overlay = AlertOverlay(category, visual)
            self.overlay.display(screen)
        if vibration != 'off':
            try:
                self.driver = open_feedback(identifier)
                for offset, duration in PULSES[vibration]:
                    timer = QTimer()
                    timer.setSingleShot(True)
                    timer.timeout.connect(lambda length=duration: self.pulse(length))
                    self.timers.append(timer)
                    timer.start(offset)
            except (OSError, ValueError) as error:
                self.health = str(error)

    def pulse(self, duration):
        if self.driver and self.driver.library.SDL_GameControllerRumble(
                self.driver.controller, 0x4200, 0x6400, duration) != 0:
            self.health = 'O dispositivo recusou a vibração.'

    def close(self):
        for timer in self.timers:
            timer.stop()
        self.timers.clear()
        if self.overlay:
            self.overlay.hide()
            self.overlay.deleteLater()
            self.overlay = None
        if self.driver:
            self.driver.shutdown()
            self.driver = None


class AlertPanel(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Sinais visuais e táteis')
        self.setWindowIcon(QIcon.fromTheme('preferences-system-notifications'))
        self.resize(680, 420)
        self.store = desktop_state()
        self.current = None
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label('Atribua sinais a chamadas e alarmes reconhecidos pela sessão. A vibração usa controles compatíveis por USB ou Bluetooth.'))
        form = QFormLayout()
        self.device = QComboBox()
        form.addRow('Dispositivo tátil', self.device)
        self.configuration = {}
        opts = self.store.read().get('alert_signals', {})
        for category, label in TYPES.items():
            visual, tactile, _ = selected_patterns(opts, category)
            row = QHBoxLayout()
            v = self.option(VISUAL, visual, label + ' · sinal visual')
            t = self.option(VIBRATION, tactile, label + ' · sinal tátil')
            row.addWidget(v, 1)
            row.addWidget(t, 1)
            row.addWidget(button('Testar', 'media-playback-start', lambda _, event=category: self.test(event)))
            self.configuration[category] = (v, t)
            form.addRow(label, row)
        layout.addLayout(form)
        self.status = plain_label('')
        layout.addWidget(self.status)
        layout.addStretch(1)
        controls = QHBoxLayout()
        controls.addWidget(button('Atualizar controles', 'view-refresh', self.discover))
        controls.addStretch(1)
        controls.addWidget(button('Salvar padrões', 'document-save', self.save))
        controls.addWidget(button('Fechar', 'window-close', self.close))
        layout.addLayout(controls)
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.finish)
        self.discover()
        choice = self.device.findData(opts.get('device', ''))
        self.device.setCurrentIndex(max(0, choice))

    @staticmethod
    def option(values, selected, name):
        control = QComboBox()
        control.setAccessibleName(name)
        for key, label in values.items():
            control.addItem(label, key)
        control.setCurrentIndex(control.findData(selected))
        return control

    def discover(self):
        selected = self.device.currentData() or ''
        self.device.clear()
        self.device.addItem('Sem dispositivo', '')
        try:
            for identifier, name in controllers():
                self.device.addItem(name, identifier)
        except (OSError, ValueError):
            self.status.setText('Nenhum controle de vibração está disponível.')
        self.device.setCurrentIndex(max(0, self.device.findData(selected)))

    def finish(self):
        if self.current:
            error = self.current.health
            self.current.close()
            self.current = None
            self.status.setText(error or 'Teste de sinalização concluído.')

    def test(self, category):
        self.finish()
        visual, tactile = (widget.currentData() for widget in self.configuration[category])
        if visual == tactile == 'off':
            self.status.setText('Escolha pelo menos um padrão para testar.')
            return
        if tactile != 'off' and not self.device.currentData():
            self.status.setText('Escolha um dispositivo de vibração.')
            return
        self.current = SignalRun(category, visual, tactile, self.device.currentData(), self.screen())
        self.timer.start(1800)
        self.status.setText('Testando sinal de ' + TYPES[category].lower() + '.')

    def save(self):
        values = {'device': self.device.currentData()}
        for category, (visual, tactile) in self.configuration.items():
            values[category] = {'visual': visual.currentData(), 'tactile': tactile.currentData()}
        if not values['device'] and any(values[item]['tactile'] != 'off' for item in TYPES):
            self.status.setText('Escolha um dispositivo para o padrão tátil.')
            return
        with self.store.update() as state:
            state['alert_signals'] = values
        self.status.setText('Padrões de chamadas e alarmes salvos.')

    def done(self, result):
        self.finish()
        super().done(result)


def emit(category, x, y):
    values = desktop_state().read().get('alert_signals', {})
    visual, tactile, device = selected_patterns(values, category)
    if visual == tactile == 'off':
        return 0
    app = QApplication([sys.argv[0]])
    app.setDesktopFileName('linuxbr-alert-signals')
    base = Path(os.environ.get('XDG_RUNTIME_DIR', '/run/user/' + str(os.geteuid())))
    lock = QLockFile(str(base / 'linuxbr-sinal-' + category + '.lock'))
    if not lock.tryLock(0):
        return 0
    app.setQuitOnLastWindowClosed(False)
    screen = QApplication.screenAt(QPoint(x, y)) or QApplication.primaryScreen()
    signal = SignalRun(category, visual, tactile, device, screen)
    QTimer.singleShot(1800, app.quit)
    app.aboutToQuit.connect(signal.close)
    result = app.exec()
    lock.unlock()
    return result


def main():
    parser = argparse.ArgumentParser(description='Sinais visuais e táteis')
    parser.add_argument('--emitir', choices=TYPES)
    parser.add_argument('x', type=int, nargs='?', default=0)
    parser.add_argument('y', type=int, nargs='?', default=0)
    args = parser.parse_args()
    if args.emitir:
        return emit(args.emitir, args.x, args.y)
    app = QApplication([sys.argv[0]])
    app.setDesktopFileName('linuxbr-alert-signals')
    app.setStyleSheet(BUTTONS)
    try:
        AlertPanel().exec()
    except (OSError, ValueError) as error:
        message(None, 'Sinais visuais e táteis', str(error), warning=True)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
