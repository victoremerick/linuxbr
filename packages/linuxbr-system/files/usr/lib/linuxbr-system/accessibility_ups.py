"""Read an attached UPS through UPower and supervise the user-selected battery policy."""
from dataclasses import dataclass
from html import escape
from math import isfinite
import re
import subprocess
import sys
import time

import dbus
from PyQt6.QtCore import QCoreApplication, QTimer
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QFormLayout, QHBoxLayout,
                             QListWidget, QSpinBox, QVBoxLayout)

from desktop_productivity import desktop_state
from file_tools import message, plain_label
from file_workflows import button, confirm
from power_devices import PROPERTIES, UPOWER, UPOWER_PATH
from visual_style import BUTTONS


UP_DEVICE = UPOWER + '.Device'
LOGIN = 'org.freedesktop.login1'
LOGIN_PATH = '/org/freedesktop/login1'
SERVICE = 'linuxbr-ups.service'
UPS_PATH = re.compile(r'/org/freedesktop/UPower/devices/[a-zA-Z0-9_]{1,245}\Z')


@dataclass(frozen=True)
class Reading:
    path: str
    identity: str
    name: str
    charge: float
    discharging: bool


@dataclass(frozen=True)
class Policy:
    path: str = ''
    identity: str = ''
    warning: int = 40
    cutoff: int = 15
    seconds: int = 180
    automatic: bool = False


def interfaces(bus):
    manager = dbus.Interface(bus.get_object(UPOWER, UPOWER_PATH), UPOWER)
    properties = dbus.Interface(bus.get_object(UPOWER, UPOWER_PATH), PROPERTIES)
    return manager, properties


def readings(bus):
    manager, system = interfaces(bus)
    on_battery = bool(system.Get(UPOWER, 'OnBattery', timeout=3))
    found = []
    for path in manager.EnumerateDevices(timeout=3):
        if not UPS_PATH.fullmatch(path):
            continue
        properties = dbus.Interface(bus.get_object(UPOWER, path), PROPERTIES)
        try:
            info = properties.GetAll(UP_DEVICE, timeout=3)
        except dbus.DBusException:
            continue
        if info.get('Type') != 3 or not info.get('IsPresent', False):
            continue
        charge = float(info.get('Percentage', -1))
        if not isfinite(charge) or not 0 <= charge <= 100:
            continue
        name = ' '.join(str(info[key]) for key in ('Vendor', 'Model') if info.get(key)) or 'Nobreak USB'
        identity = '\n'.join(str(info.get(key, '')) for key in ('NativePath', 'Serial', 'Vendor', 'Model'))
        discharging = (on_battery and bool(info.get('PowerSupply', False)) and info.get('State') == 2)
        found.append(Reading(str(path), identity, name, charge, discharging))
    return found


def checked(policy):
    if policy.path and not UPS_PATH.fullmatch(policy.path):
        raise ValueError('Selecione um nobreak identificado pelo sistema.')
    if policy.path and not policy.identity:
        raise ValueError('O sistema não conseguiu identificar o dispositivo.')
    if (type(policy.warning) is not int or type(policy.cutoff) is not int or type(policy.seconds) is not int
            or type(policy.automatic) is not bool or not 2 <= policy.cutoff < policy.warning <= 95
            or not 30 <= policy.seconds <= 3600):
        raise ValueError('A carga do desligamento deve ficar abaixo da carga de aviso.')
    return policy


def policy(store=None):
    value = (store or desktop_state()).read().get('ups', {})
    return checked(Policy(**value))


def logind(bus):
    return dbus.Interface(bus.get_object(LOGIN, LOGIN_PATH), LOGIN + '.Manager')


def notification(title, body):
    subprocess.run(['/usr/bin/notify-send', '--app-name=Nobreak Linux BR', '--urgency=critical',
                    '--icon=battery-caution', '--', title, escape(body)], capture_output=True, check=False, timeout=6)


class Supervisor:
    def __init__(self):
        self.warned = False
        self.started = None
        self.last = None
        self.policy = None
        self.attempted = False

    def update(self, setting, observed, now):
        if setting != self.policy or not observed or not observed.discharging:
            self.warned = self.attempted = False
            self.policy, self.started, self.last = setting, None, None
        if not observed or not observed.discharging:
            return []
        if self.last is not None and now - self.last > 13:
            self.started = None
        self.last = now
        actions = []
        if observed.charge > setting.warning:
            self.warned = False
        elif not self.warned:
            actions.append('warning')
            self.warned = True
        if not setting.automatic or observed.charge > setting.cutoff:
            self.started, self.attempted = None, False
        elif self.started is None:
            self.started = now
            actions.append('critical')
        elif not self.attempted and now - self.started >= setting.seconds:
            self.attempted = True
            actions.append('shutdown')
        return actions


def matching(available, setting):
    return next((item for item in available if item.path == setting.path and item.identity == setting.identity), None)


def run_service():
    app = QCoreApplication([sys.argv[0]])
    system = dbus.SystemBus()
    supervisor = Supervisor()

    def update():
        try:
            setting = policy()
            reading = matching(readings(system), setting) if setting.path else None
            for action in supervisor.update(setting, reading, time.monotonic()):
                if action == 'warning':
                    notification('Nobreak na bateria', f'{reading.name} tem {reading.charge:.0f}% de carga.')
                elif action == 'critical':
                    notification('Carga crítica do nobreak', f'O desligamento ocorrerá em {setting.seconds} segundos se a carga não se recuperar.')
                else:
                    current_setting = policy()
                    observed = matching(readings(system), current_setting)
                    if (current_setting == setting and observed and observed.discharging
                            and observed.charge <= current_setting.cutoff):
                        if logind(system).CanPowerOff(timeout=3) == 'yes':
                            logind(system).PowerOff(dbus.Boolean(False), timeout=5)
                        else:
                            notification('Desligamento automático indisponível', 'Desligue o computador antes de acabar a carga.')
        except (OSError, ValueError, dbus.DBusException, subprocess.SubprocessError):
            # Restart the waiting period after a missing or unusable observation.
            supervisor.started = supervisor.last = None

    timer = QTimer()
    timer.setInterval(5000)
    timer.timeout.connect(update)
    timer.start()
    update()
    return app.exec()


def required_command(enabled):
    verb = 'enable' if enabled else 'disable'
    subprocess.run(['/usr/bin/systemctl', '--user', verb, '--now', SERVICE], capture_output=True, timeout=10, check=True)


class UPSPanel(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Nobreak e bateria de reserva')
        self.setWindowIcon(QIcon.fromTheme('battery-charging'))
        self.resize(680, 520)
        self.configuration = policy()
        self.last = None
        self.first = True
        self.preview = False
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label('Conecte o nobreak pelo cabo de dados. Confira a carga e ajuste os avisos ou o desligamento por bateria crítica.'))
        form = QFormLayout()
        self.device = QComboBox()
        self.device.currentIndexChanged.connect(self.read_status)
        form.addRow('Dispositivo', self.device)
        self.warning = self.threshold(self.configuration.warning)
        form.addRow('Avisar a partir de', self.warning)
        self.cutoff = self.threshold(self.configuration.cutoff)
        form.addRow('Carga crítica', self.cutoff)
        self.waiting = QSpinBox()
        self.waiting.setRange(30, 3600)
        self.waiting.setSuffix(' segundos')
        self.waiting.setValue(self.configuration.seconds)
        form.addRow('Espera antes de desligar', self.waiting)
        self.automatic = QCheckBox('Ativar desligamento automático ao permanecer na carga crítica')
        self.automatic.setChecked(self.configuration.automatic)
        form.addRow(self.automatic)
        layout.addLayout(form)
        self.status = plain_label('')
        layout.addWidget(self.status)
        self.events = QListWidget()
        self.events.setAccessibleName('Eventos de teste do nobreak')
        layout.addWidget(self.events, 1)
        row = QHBoxLayout()
        row.addWidget(button('Atualizar dispositivos', 'view-refresh', self.discover))
        row.addWidget(button('Testar eventos e aviso', 'preferences-system-notifications', self.test))
        row.addStretch(1)
        row.addWidget(button('Salvar política…', 'document-save', self.save))
        row.addWidget(button('Fechar', 'window-close', self.close))
        layout.addLayout(row)
        self.ticker = QTimer(self)
        self.ticker.setInterval(3000)
        self.ticker.timeout.connect(self.discover)
        self.ticker.start()
        self.discover()

    @staticmethod
    def threshold(value):
        widget = QSpinBox()
        widget.setRange(2, 95)
        widget.setValue(value)
        widget.setSuffix('%')
        return widget

    def discover(self):
        saved = self.device.currentData()
        target = (saved.path, saved.identity) if saved else (self.configuration.path, self.configuration.identity) if self.first else None
        self.first = False
        self.device.blockSignals(True)
        self.device.clear()
        self.device.addItem('Sem política para um dispositivo', None)
        try:
            for device in readings(dbus.SystemBus()):
                self.device.addItem(device.name, device)
                if target == (device.path, device.identity):
                    self.device.setCurrentIndex(self.device.count() - 1)
            if self.device.count() == 1:
                self.status.setText('Nenhum nobreak com leitura de bateria foi detectado.')
        except (OSError, ValueError, dbus.DBusException):
            self.status.setText('O serviço de dispositivos de energia está indisponível.')
        finally:
            self.device.blockSignals(False)
        self.read_status()

    def read_status(self, *_):
        if item := self.device.currentData():
            mode = 'Na bateria' if item.discharging else 'Aguardando descarga ou conectado à rede'
            self.status.setText(f'{mode} · {item.charge:.1f}% de carga')
            if self.preview and item != self.last:
                self.events.addItem(f'{time.strftime("%H:%M:%S")} · {mode} · {item.charge:.1f}%')
                while self.events.count() > 100:
                    self.events.takeItem(0)
                self.events.scrollToBottom()
        self.last = self.device.currentData()

    def test(self):
        self.preview = True
        self.last = None
        self.read_status()
        try:
            notification('Aviso de teste do nobreak', 'A notificação chegou. A política de energia está intacta.')
            self.events.addItem('Aviso de teste acionado. Desconecte o nobreak da rede para observar a leitura de descarga, se desejar.')
        except (OSError, subprocess.SubprocessError) as error:
            self.status.setText(str(error))

    def save(self):
        device = self.device.currentData()
        selected = Policy(device.path if device else '', device.identity if device else '', self.warning.value(),
                          self.cutoff.value(), self.waiting.value(), self.automatic.isChecked() and device is not None)
        try:
            checked(selected)
            if selected.automatic and logind(dbus.SystemBus()).CanPowerOff(timeout=3) != 'yes':
                raise ValueError('A sessão atual não pode desligar o computador automaticamente.')
            if selected.automatic and not confirm(
                    self, 'Ativar desligamento automático', 'O computador será desligado quando a descarga permanecer no limite escolhido.',
                    [device.name, f'{selected.cutoff}% durante {selected.seconds} segundos']):
                return
            store = desktop_state()
            with store.update() as state:
                previous = state.get('ups')
                state['ups'] = vars(selected)
            try:
                required_command(bool(selected.path))
            except (OSError, subprocess.SubprocessError):
                with store.update() as state:
                    if state.get('ups') == vars(selected):
                        if previous is not None:
                            state['ups'] = previous
                        else:
                            state.pop('ups', None)
                raise ValueError('Não foi possível atualizar o monitoramento da sessão.')
            self.configuration = selected
            self.status.setText('Política do nobreak atualizada.')
        except (OSError, ValueError, dbus.DBusException) as error:
            message(self, 'Nobreak', str(error), warning=True)


def main():
    if sys.argv[1:] == ['--monitorar']:
        return run_service()
    app = QApplication([sys.argv[0]])
    app.setDesktopFileName('linuxbr-ups-panel')
    app.setStyleSheet(BUTTONS)
    try:
        UPSPanel().exec()
    except (OSError, ValueError) as error:
        message(None, 'Nobreak', str(error), warning=True)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
