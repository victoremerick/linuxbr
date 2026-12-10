"""Pointer dwell with motion cancellation and a global reading ruler."""
from collections import namedtuple
import ctypes
import sys
import time
from uuid import uuid4

import dbus
from gi.repository import Gio, GLib
from PyQt6.QtCore import QPoint, QRect, QSettings, QTimer, Qt
from PyQt6.QtGui import QColor, QCursor, QIcon, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QCheckBox, QComboBox, QFormLayout, QHBoxLayout, QSlider, QSpinBox

from accessibility_input import KWinBridge, Overlay
from desktop_recording_backend import OBJECT, PORTAL, SESSION, Portal, close_handle
from file_tools import plain_label
from file_workflows import WorkDialog, button
from visual_style import BUTTONS


REMOTE_DEVICE = 'org.freedesktop.portal.RemoteDesktop'
Position = namedtuple('Position', 'x y')


def screen_locked():
    try:
        bus = dbus.SessionBus()
        proxy = bus.get_object('org.freedesktop.ScreenSaver', '/ScreenSaver', introspect=False)
        return bool(proxy.get_dbus_method('GetActive', 'org.freedesktop.ScreenSaver')(timeout=1))
    except dbus.DBusException:
        # There must be a reliable lock-state answer before an automatic click.
        return True


class DwellGate:
    def __init__(self, wait=.8, radius=6):
        self.wait, self.radius = wait, radius
        self.anchor = self.since = None

    def move(self, position, now):
        if self.anchor is None:
            self.anchor = position
            return False
        distance = max(abs(self.anchor.x - position.x), abs(self.anchor.y - position.y))
        if distance <= self.radius:
            return False
        interrupted = self.since is not None
        self.anchor, self.since = position, now
        return interrupted

    def progress(self, now):
        return min(1.0, (now - self.since) / self.wait) if self.since is not None else 0

    def take_click(self, now):
        if self.since is not None and now - self.since >= self.wait:
            self.since = None
            return True
        return False


class AuthorizedPointer:
    def __init__(self, connection, handle):
        self.connection, self.handle = connection, handle

    @classmethod
    def open(cls):
        bridge = Portal()
        handle = None
        bridge.context.push_thread_default()
        try:
            if not bridge.properties('AvailableDeviceTypes', REMOTE_DEVICE) & 2:
                raise ValueError('O portal da sessão não oferece controle local do ponteiro.')
            created = bridge.request('CreateSession', (), {'session_handle_token': GLib.Variant('s', 'linuxbr' + uuid4().hex)},
                                     REMOTE_DEVICE)
            handle = created.get('session_handle')
            if not isinstance(handle, str) or not handle.startswith(OBJECT + '/session/'):
                raise ValueError('O portal não abriu a sessão de ponteiro.')
            bridge.request('SelectDevices', (handle,), {'types': GLib.Variant('u', 2)}, REMOTE_DEVICE)
            selected = bridge.request('Start', (handle, ''), {}, REMOTE_DEVICE)
            if not int(selected.get('devices', 0)) & 2:
                raise ValueError('O clique por permanência precisa da permissão do ponteiro.')
            return cls(bridge.connection, handle)
        except (GLib.Error, ValueError):
            if handle:
                close_handle(bridge.connection, handle, SESSION)
            raise
        finally:
            bridge.context.pop_thread_default()

    def click(self):
        for state in (1, 0):
            self.connection.call_sync(PORTAL, OBJECT, REMOTE_DEVICE, 'NotifyPointerButton',
                                      GLib.Variant('(oa{sv}iu)', (self.handle, {}, 0x110, state)),
                                      GLib.VariantType.new('()'), Gio.DBusCallFlags.NONE, 1100, None)

    def close(self):
        close_handle(self.connection, self.handle, SESSION)


class XPointer:
    def __init__(self):
        self.x11 = ctypes.CDLL('libX11.so.6')
        self.xtest = ctypes.CDLL('libXtst.so.6')
        self.x11.XOpenDisplay.argtypes = [ctypes.c_char_p]
        self.x11.XOpenDisplay.restype = ctypes.c_void_p
        self.x11.XFlush.argtypes = [ctypes.c_void_p]
        self.x11.XCloseDisplay.argtypes = [ctypes.c_void_p]
        self.xtest.XTestFakeButtonEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_int, ctypes.c_ulong]
        self.xtest.XTestFakeButtonEvent.restype = ctypes.c_int
        self.display = self.x11.XOpenDisplay(None)
        if not self.display:
            raise ValueError('O servidor X11 do ponteiro está indisponível.')

    def click(self):
        pushed = self.xtest.XTestFakeButtonEvent(self.display, 1, 1, 0)
        released = self.xtest.XTestFakeButtonEvent(self.display, 1, 0, 0)
        self.x11.XFlush(self.display)
        if not pushed or not released:
            raise ValueError('A sessão X11 recusou o clique por permanência.')

    def close(self):
        if self.display:
            self.x11.XCloseDisplay(self.display)
            self.display = None


class DwellOverlay(Overlay):
    def __init__(self):
        super().__init__()
        self.position = QPoint()
        self.progress = 0
        self.cancelled = False
        self.setAccessibleName('Progresso do clique por permanência')

    def paintEvent(self, _event):
        if self.output is None:
            return
        point = self.position - self.output.geometry().topLeft()
        point += QPoint(19, 24)
        point.setX(max(3, min(self.width() - (184 if self.cancelled else 38), point.x())))
        point.setY(max(3, min(self.height() - 38, point.y())))
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        square = QRect(point.x(), point.y(), 34, 34)
        painter.setBrush(QColor(13, 22, 43, 225))
        painter.setPen(QPen(QColor('white'), 2))
        painter.drawEllipse(square)
        painter.setPen(QPen(QColor('#ffbb67' if self.cancelled else '#7ee1a8'), 4))
        painter.drawArc(square.adjusted(4, 4, -4, -4), 90 * 16, int(-360 * 16 * self.progress))
        if self.cancelled:
            label = square.translated(40, 0)
            label.setWidth(142)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(13, 22, 43, 225))
            painter.drawRoundedRect(label, 5, 5)
            painter.setPen(QColor('white'))
            painter.drawText(label, Qt.AlignmentFlag.AlignCenter, 'Movimento · cancelado')


class DwellPanel(WorkDialog):
    def __init__(self):
        super().__init__('Clique por permanência')
        self.resize(635, 345)
        self.setWindowIcon(QIcon.fromTheme('input-mouse'))
        self.receiver = None
        self.gate = DwellGate()
        self.position = None
        self.cancel_until = 0
        self.suppress_until = 0
        self.overlay = DwellOverlay()
        self.bridge = KWinBridge('permanencia', self)
        self.bridge.cursor.connect(self.move)
        self.bridge.activated.connect(self.end)
        self.bridge.initialized.connect(self.tracking_ready)
        self.wayland = QApplication.platformName().startswith('wayland')
        self.layout.addWidget(plain_label('Mova o ponteiro até o alvo e mantenha-o parado. Mover de novo cancela o clique pendente.'))
        form = QFormLayout()
        self.delay = QSpinBox()
        self.delay.setRange(300, 5000)
        self.delay.setSingleStep(50)
        self.delay.setValue(850)
        self.delay.setSuffix(' ms')
        form.addRow('Espera para clicar', self.delay)
        self.radius = QSpinBox()
        self.radius.setRange(1, 25)
        self.radius.setValue(6)
        self.radius.setSuffix(' px')
        form.addRow('Tolerância ao movimento', self.radius)
        self.layout.addLayout(form)
        row = QHBoxLayout()
        self.toggle_button = button('Ativar', 'media-playback-start', self.toggle)
        row.addWidget(self.toggle_button)
        row.addStretch(1)
        self.layout.addLayout(row)
        self.test = button('Área de teste', 'input-mouse', self.test_press)
        self.layout.addWidget(self.test)
        self.count = 0
        self.ticker = QTimer(self)
        self.ticker.setInterval(24)
        self.ticker.timeout.connect(self.tick)
        self.arm_timeout = QTimer(self)
        self.arm_timeout.setSingleShot(True)
        self.arm_timeout.timeout.connect(lambda: self.end('O KWin não iniciou o rastreamento do ponteiro.'))
        self.prefs = QSettings('LinuxBR', 'Clique por permanencia')
        self.delay.setValue(self.prefs.value('delay', 850, type=int))
        self.radius.setValue(self.prefs.value('radius', 6, type=int))

    def toggle(self):
        if self.receiver:
            self.end()
        elif self.wayland:
            self.run(AuthorizedPointer.open, self.started)
        elif QApplication.platformName() == 'xcb':
            try:
                self.started(XPointer())
            except (OSError, ValueError) as error:
                self.status.setText(str(error))
        else:
            self.status.setText('Abra o painel em uma sessão gráfica Wayland ou X11.')

    def started(self, authorized):
        self.receiver = authorized
        self.gate = DwellGate(self.delay.value() / 1000, self.radius.value())
        self.suppress_until = time.monotonic() + .25
        if self.wayland:
            try:
                self.bridge.start(cursor=True, shortcut={'keys': 'Meta+Alt+P', 'label': 'Parar clique por permanência'})
                self.arm_timeout.start(4000)
                self.status.setText('Aguardando o ponteiro do KWin…')
            except (OSError, ValueError) as error:
                self.end(str(error))
            return
        self.tracking_ready(True)

    def tracking_ready(self, healthy):
        self.arm_timeout.stop()
        if not healthy:
            self.end('O atalho de parada está em uso. Ajuste os atalhos do Plasma.')
            return
        self.toggle_button.setText('Desativar')
        self.status.setText('Clique por permanência ativo.' +
                            (' Super+Alt+P desativa o recurso.' if self.wayland else ''))
        self.ticker.start()

    def move(self, point):
        if self.receiver:
            self.position = point
            now = time.monotonic()
            if self.gate.move(Position(point.x(), point.y()), now):
                self.cancel_until = now + .45

    def tick(self):
        if not self.receiver:
            return
        if not self.wayland:
            self.move(QCursor.pos())
        if self.position is None:
            return
        now = time.monotonic()
        if self.gate.since is not None or now < self.cancel_until:
            self.overlay.position = self.position
            self.overlay.progress = self.gate.progress(now)
            self.overlay.cancelled = now < self.cancel_until
            self.overlay.display(QApplication.screenAt(self.position))
        else:
            self.overlay.hide()
        if self.gate.take_click(now) and now >= self.suppress_until:
            if screen_locked():
                self.end('O estado da tela bloqueada não permite continuar com cliques automáticos.')
                return
            try:
                self.receiver.click()
                self.overlay.hide()
            except (GLib.Error, OSError, ValueError) as error:
                self.end(str(error))

    def test_press(self):
        self.count += 1
        self.test.setText(f'Área de teste · {self.count} cliques registrados')

    def end(self, reason='Clique por permanência desativado.'):
        self.ticker.stop()
        self.arm_timeout.stop()
        self.overlay.hide()
        self.bridge.stop()
        if self.receiver:
            self.receiver.close()
        self.receiver = None
        self.position = None
        self.toggle_button.setText('Ativar')
        self.status.setText(reason)

    def reject(self):
        if self.worker is None:
            self.end()
            self.prefs.setValue('delay', self.delay.value())
            self.prefs.setValue('radius', self.radius.value())
            super().reject()

    def closeEvent(self, event):
        event.ignore()
        self.reject()


class RulerOverlay(Overlay):
    def __init__(self):
        super().__init__()
        self.center = 0
        self.band = 52
        self.opacity = 65
        self.setAccessibleName('Régua de leitura')

    def paintEvent(self, _event):
        painter = QPainter(self)
        shade = QColor(17, 31, 55, round(255 * self.opacity / 100))
        start, end = max(0, self.center - self.band // 2), min(self.height(), self.center + self.band // 2)
        painter.fillRect(QRect(0, 0, self.width(), start), shade)
        painter.fillRect(QRect(0, end, self.width(), self.height() - end), shade)
        painter.setPen(QPen(QColor('#79c6ff'), 2))
        painter.drawLine(0, start, self.width(), start)
        painter.drawLine(0, end, self.width(), end)


class RulerPanel(WorkDialog):
    def __init__(self):
        super().__init__('Régua de leitura')
        self.resize(575, 355)
        self.setWindowIcon(QIcon.fromTheme('view-grid'))
        self.overlay = RulerOverlay()
        self.point = None
        self.enabled = False
        self.bridge = KWinBridge('regua', self)
        self.bridge.cursor.connect(self.on_cursor)
        self.wayland = QApplication.platformName().startswith('wayland')
        self.layout.addWidget(plain_label('Realce uma faixa do texto enquanto lê. Desmarque seguir o ponteiro para ajustar a posição com as setas.'))
        form = QFormLayout()
        self.follow = QCheckBox('Seguir o ponteiro')
        self.follow.setChecked(True)
        self.follow.toggled.connect(self.update_ruler)
        form.addRow(self.follow)
        self.screen = QComboBox()
        self.screen.currentIndexChanged.connect(self.update_ruler)
        form.addRow('Monitor da régua fixa', self.screen)
        self.height_control = QSpinBox()
        self.height_control.setRange(20, 280)
        self.height_control.setValue(52)
        self.height_control.setSuffix(' px')
        self.height_control.valueChanged.connect(self.update_ruler)
        form.addRow('Altura da faixa', self.height_control)
        self.opacity = QSpinBox()
        self.opacity.setRange(10, 90)
        self.opacity.setValue(55)
        self.opacity.setSuffix('%')
        self.opacity.valueChanged.connect(self.update_ruler)
        form.addRow('Opacidade ao redor', self.opacity)
        self.vertical = QSlider(Qt.Orientation.Horizontal)
        self.vertical.setRange(0, 100)
        self.vertical.setValue(50)
        self.vertical.setAccessibleName('Posição vertical da régua')
        self.vertical.valueChanged.connect(self.update_ruler)
        form.addRow('Posição vertical', self.vertical)
        self.layout.addLayout(form)
        self.toggle_button = button('Ativar régua', 'view-grid', self.toggle)
        self.layout.addWidget(self.toggle_button)
        self.layout.addStretch()
        self.ticker = QTimer(self)
        self.ticker.setInterval(38)
        self.ticker.timeout.connect(self.update_ruler)
        self.prefs = QSettings('LinuxBR', 'Regua de leitura')
        self.height_control.setValue(self.prefs.value('height', 52, type=int))
        self.opacity.setValue(self.prefs.value('opacity', 55, type=int))
        self.vertical.setValue(self.prefs.value('position', 50, type=int))
        self.follow.setChecked(self.prefs.value('follow', True, type=bool))
        app = QApplication.instance()
        app.screenAdded.connect(self.refresh_screens)
        app.screenRemoved.connect(self.refresh_screens)
        self.refresh_screens()

    def refresh_screens(self, *_):
        choice = self.screen.currentText()
        self.screen.blockSignals(True)
        self.screen.clear()
        for screen in QApplication.screens():
            self.screen.addItem(screen.name() or 'Monitor', screen)
        self.screen.setCurrentIndex(max(0, self.screen.findText(choice)))
        self.screen.blockSignals(False)
        self.update_ruler()

    def toggle(self):
        if self.enabled:
            self.end()
            return
        self.enabled = True
        self.toggle_button.setText('Desativar régua')
        self.ticker.start()
        self.update_ruler()

    def on_cursor(self, point):
        self.point = point
        if self.enabled and self.follow.isChecked():
            self.render(point)

    def render(self, point=None):
        screen = QApplication.screenAt(point) if point is not None else self.screen.currentData()
        if not screen:
            self.overlay.hide()
            return
        area = screen.geometry()
        self.overlay.center = point.y() - area.y() if point is not None else round(area.height() * self.vertical.value() / 100)
        self.overlay.band = self.height_control.value()
        self.overlay.opacity = self.opacity.value()
        self.overlay.display(screen)

    def update_ruler(self, *_):
        if hasattr(self, 'vertical'):
            self.vertical.setEnabled(not self.follow.isChecked())
            self.screen.setEnabled(not self.follow.isChecked())
        if not self.enabled:
            return
        if self.follow.isChecked():
            if self.wayland:
                if not self.bridge.enabled:
                    try:
                        self.bridge.start(cursor=True)
                    except (OSError, ValueError) as error:
                        self.status.setText(str(error))
                        self.follow.setChecked(False)
                        return
                if self.point is not None:
                    self.render(self.point)
            else:
                self.render(QCursor.pos())
        else:
            self.bridge.stop()
            self.render()

    def end(self):
        self.enabled = False
        self.ticker.stop()
        self.bridge.stop()
        self.overlay.hide()
        self.toggle_button.setText('Ativar régua')

    def reject(self):
        self.end()
        self.prefs.setValue('height', self.height_control.value())
        self.prefs.setValue('opacity', self.opacity.value())
        self.prefs.setValue('position', self.vertical.value())
        self.prefs.setValue('follow', self.follow.isChecked())
        super().reject()

    def closeEvent(self, event):
        event.ignore()
        self.reject()


def main():
    app = QApplication([sys.argv[0]])
    app.setStyleSheet(BUTTONS)
    if sys.argv[1:] == ['--regua']:
        app.setDesktopFileName('linuxbr-reading-ruler')
        panel = RulerPanel()
    else:
        app.setDesktopFileName('linuxbr-dwell-click')
        panel = DwellPanel()
    panel.exec()
    return 0


if __name__ == '__main__':
    sys.exit(main())
