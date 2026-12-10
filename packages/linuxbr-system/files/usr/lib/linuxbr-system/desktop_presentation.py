"""Keep a presentation session active and suppress pop-ups on its selected monitor."""
from math import ceil
import sys
import time

import dbus
from PyQt6.QtCore import QTimer, pyqtClassInfo, pyqtSlot
from PyQt6.QtDBus import QDBusConnection, QDBusMessage
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QComboBox, QDialog, QFormLayout, QHBoxLayout, QSpinBox, QVBoxLayout

from file_tools import message, plain_label
from file_workflows import button
from power_devices import Hold, POLICY, POLICY_PATH
from visual_style import BUTTONS


SERVICE = 'org.linuxbr.Presentation'
APP_NAME = 'Modo de apresentação do Linux BR'


def screen_service(geometry):
    coordinates = '_'.join(('n' if item < 0 else 'p') + str(abs(item)) for item in geometry)
    return SERVICE + '.Screen.g_' + coordinates


class PresentationSession:
    def __init__(self, bus=None, session=None):
        self.power_bus = session or dbus.SessionBus(private=True)
        self.bus = bus or QDBusConnection.sessionBus()
        self.inhibit = Hold(self.power_bus, POLICY, POLICY_PATH, 'AddInhibition', 'ReleaseInhibition')
        self.channel = ''
        self.geometry = None

    def start(self, geometry):
        if self.channel:
            raise ValueError('Já existe uma apresentação em andamento.')
        channel = screen_service(geometry)
        if not self.bus.registerService(channel):
            raise ValueError('A proteção de avisos já está em uso neste monitor.')
        self.channel, self.geometry = channel, geometry
        try:
            self.hold()
        except (dbus.DBusException, ValueError):
            self.stop()
            raise

    def hold(self):
        self.inhibit.set(self.geometry, dbus.UInt32(5), APP_NAME, 'Apresentação em andamento')
        if self.inhibit.cookie is None:
            raise ValueError('O serviço de energia do Plasma está indisponível.')

    def stop(self):
        try:
            self.inhibit.set(None)
        finally:
            if self.channel:
                self.bus.unregisterService(self.channel)
                self.channel = ''
            self.geometry = None


@pyqtClassInfo('D-Bus Interface', SERVICE)
class Presentation(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Modo de apresentação')
        self.setWindowIcon(QIcon.fromTheme('video-display'))
        self.resize(610, 255)
        self.session = None
        self.active = None
        self.end_at = 0
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label('A apresentação mantém a sessão ativa e oculta os avisos visuais no monitor escolhido.'))
        form = QFormLayout()
        self.screens = QComboBox()
        self.screens.currentIndexChanged.connect(self.update_start)
        form.addRow('Monitor compartilhado', self.screens)
        self.duration = QSpinBox()
        self.duration.setRange(5, 480)
        self.duration.setValue(60)
        self.duration.setSuffix(' minutos')
        form.addRow('Encerrar após', self.duration)
        layout.addLayout(form)
        self.status = plain_label('')
        layout.addWidget(self.status)
        layout.addStretch(1)
        row = QHBoxLayout()
        self.start_button = button('Iniciar apresentação', 'media-playback-start', self.start)
        self.stop_button = button('Encerrar', 'media-playback-stop', lambda: self.stop())
        row.addWidget(self.start_button)
        row.addWidget(self.stop_button)
        row.addStretch(1)
        row.addWidget(button('Fechar', 'window-close', self.close))
        layout.addLayout(row)
        self.ticker = QTimer(self)
        self.ticker.setInterval(2000)
        self.ticker.timeout.connect(self.refresh_active)
        self.stop_button.setEnabled(False)
        self.refresh_outputs()
        QApplication.instance().screenAdded.connect(self.refresh_outputs)
        QApplication.instance().screenRemoved.connect(self.remove_screen)

    def update_start(self, *_):
        if not hasattr(self, 'start_button'):
            return
        screen = self.screens.currentData()
        frames = [item.geometry() for item in QApplication.screens()]
        exclusive = screen is not None and frames.count(screen.geometry()) == 1
        self.start_button.setEnabled(exclusive and self.active is None)
        if screen is not None and not exclusive and self.active is None:
            self.status.setText('Separe os monitores espelhados para escolher uma única saída.')

    def refresh_outputs(self, *_):
        current = self.screens.currentData()
        self.screens.blockSignals(True)
        self.screens.clear()
        for screen in QApplication.screens():
            name = screen.name() or 'Monitor'
            dimensions = screen.geometry().size()
            self.screens.addItem(f'{name} · {dimensions.width()} × {dimensions.height()}', screen)
            if screen == current:
                self.screens.setCurrentIndex(self.screens.count() - 1)
        self.screens.blockSignals(False)
        self.update_start()

    def remove_screen(self, screen):
        if self.active == screen:
            self.stop('O monitor compartilhado foi desconectado. A apresentação terminou.')
        self.refresh_outputs()

    def start(self):
        screen = self.screens.currentData()
        if screen is None or [item.geometry() for item in QApplication.screens()].count(screen.geometry()) != 1:
            return
        try:
            self.session = PresentationSession()
            self.session.start(screen.geometry().getRect())
        except (dbus.DBusException, ValueError) as error:
            if self.session:
                self.session.power_bus.close()
                self.session = None
            message(self, 'Modo de apresentação', str(error), warning=True)
            return
        self.active = screen
        self.end_at = time.monotonic() + self.duration.value() * 60
        self.screens.setEnabled(False)
        self.duration.setEnabled(False)
        self.stop_button.setEnabled(True)
        self.start_button.setEnabled(False)
        self.ticker.start()
        self.refresh_active()

    def refresh_active(self):
        if self.active is None:
            return
        if self.active.geometry().getRect() != self.session.geometry:
            self.stop('A configuração do monitor compartilhado mudou. Faça uma nova seleção.')
            return
        count = max(0, ceil(self.end_at - time.monotonic()))
        self.status.setText(f'Apresentação em {self.active.name()} · {count // 60:02d}:{count % 60:02d} restantes.')
        if not count:
            self.stop('Tempo de apresentação encerrado.')
            return
        try:
            self.session.hold()
        except (dbus.DBusException, ValueError):
            self.stop('O serviço de energia mudou. Inicie novamente a apresentação.')

    def stop(self, reason='Apresentação encerrada.'):
        self.ticker.stop()
        if self.session:
            try:
                self.session.stop()
            except dbus.DBusException:
                pass
            finally:
                self.session.power_bus.close()
                self.session = None
        self.active = None
        self.status.setText(reason)
        self.screens.setEnabled(True)
        self.duration.setEnabled(True)
        self.stop_button.setEnabled(False)
        self.update_start()

    def done(self, result):
        self.stop()
        super().done(result)

    @pyqtSlot()
    def showPanel(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()


def main():
    app = QApplication([sys.argv[0]])
    app.setDesktopFileName('linuxbr-presentation')
    app.setStyleSheet(BUTTONS)
    bus = QDBusConnection.sessionBus()
    if not bus.isConnected():
        message(None, 'Modo de apresentação', 'A sessão gráfica não está disponível.', warning=True)
        return 1
    if not bus.registerService(SERVICE):
        request = QDBusMessage.createMethodCall(SERVICE, '/Presentation', SERVICE, 'showPanel')
        return 0 if bus.send(request) else 1
    panel = Presentation()
    bus.registerObject('/Presentation', panel, QDBusConnection.RegisterOption.ExportAllSlots)
    panel.exec()
    return 0


if __name__ == '__main__':
    sys.exit(main())
