"""Local input helpers shared by accessibility controls."""
from collections import deque
import json
from pathlib import Path
import re
import tempfile
from uuid import uuid4

from gi.repository import GLib
from PyQt6.QtCore import QObject, QPoint, Qt, pyqtClassInfo, pyqtSignal, pyqtSlot
from PyQt6.QtDBus import QDBusConnection
from PyQt6.QtWidgets import QApplication, QWidget

from window_groups import call


INTERFACE = 'org.linuxbr.Accessibility.Controls'
KNOW_SCRIPT = re.compile(r'linuxbr-acessibilidade-[a-z]{1,24}\Z')
SCRIPTING = 'org.kde.kwin.Scripting'


@pyqtClassInfo('D-Bus Interface', INTERFACE)
class KWinBridge(QObject):
    activated = pyqtSignal()
    cursor = pyqtSignal(QPoint)
    initialized = pyqtSignal(bool)

    def __init__(self, purpose, parent=None):
        super().__init__(parent)
        self.bus = QDBusConnection.sessionBus()
        self.service = INTERFACE + '.p' + uuid4().hex
        self.route = '/Accessibility' + uuid4().hex
        self.plugin = 'linuxbr-acessibilidade-' + purpose
        if not KNOW_SCRIPT.fullmatch(self.plugin):
            raise ValueError('Controle de acessibilidade inválido.')
        self.enabled = False
        self.directory = None
        self.script_id = None

    @pyqtSlot(str, str)
    def report(self, category, payload):
        if not self.enabled:
            return
        if category == 'activate':
            self.activated.emit()
        elif category == 'ready':
            self.initialized.emit(payload == 'true')
        elif category == 'cursor':
            try:
                x, y = (int(value) for value in payload.split(','))
            except ValueError:
                return
            if max(abs(x), abs(y)) <= 100_000:
                self.cursor.emit(QPoint(x, y))

    def start(self, cursor=False, shortcut=None):
        if self.enabled:
            return
        if not self.bus.registerService(self.service):
            raise ValueError('O canal de acessibilidade da sessão gráfica está indisponível.')
        if not self.bus.registerObject(self.route, self, QDBusConnection.RegisterOption.ExportAllSlots):
            self.bus.unregisterService(self.service)
            raise ValueError('O canal de acessibilidade já está em uso.')
        self.enabled = True
        try:
            self.directory = tempfile.TemporaryDirectory(prefix='linuxbr-acessibilidade-')
            path = Path(self.directory.name) / 'controles.js'
            config = {'destination': self.service, 'route': self.route, 'interface': INTERFACE,
                      'cursor': cursor, 'shortcut': shortcut, 'action': self.plugin}
            source = Path(__file__).with_suffix('.js').read_text(encoding='utf-8')
            path.write_text('const linuxbr = ' + json.dumps(config, ensure_ascii=True) + ';\n' + source, encoding='utf-8')
            if call(self.bus, '/Scripting', SCRIPTING, 'isScriptLoaded', [self.plugin]) == [True]:
                call(self.bus, '/Scripting', SCRIPTING, 'unloadScript', [self.plugin])
            self.script_id, = call(self.bus, '/Scripting', SCRIPTING, 'loadScript', [str(path), self.plugin])
            if self.script_id < 0:
                raise ValueError('O KWin não carregou este controle de acessibilidade.')
            call(self.bus, '/Scripting/Script' + str(self.script_id), 'org.kde.kwin.Script', 'run', [])
        except (OSError, ValueError):
            self.stop()
            raise

    def stop(self):
        if not self.enabled:
            return
        self.enabled = False
        if self.script_id is not None and self.script_id >= 0:
            try:
                call(self.bus, '/Scripting', SCRIPTING, 'unloadScript', [self.plugin], timeout=1000)
            except ValueError:
                pass
        self.script_id = None
        self.bus.unregisterObject(self.route)
        self.bus.unregisterService(self.service)
        if self.directory:
            self.directory.cleanup()
            self.directory = None


def atspi_api():
    try:
        import gi
        gi.require_version('Atspi', '2.0')
        from gi.repository import Atspi
    except (ImportError, ValueError) as error:
        raise ValueError('O serviço de acessibilidade AT-SPI não está disponível.') from error
    Atspi.init()
    Atspi.set_timeout(300, 800)
    return Atspi


def children(node, limit=200):
    for index in range(min(node.get_child_count(), limit)):
        if child := node.get_child_at_index(index):
            yield child


def active_windows(atspi):
    desktop = atspi.get_desktop(0)
    if desktop is None:
        return []
    active = []
    for app in children(desktop, 80):
        try:
            for window in children(app, 40):
                if window.get_state_set().contains(atspi.StateType.ACTIVE):
                    active.append(window)
        except GLib.Error:
            continue
    return active


def descendants(windows, limit=650):
    stack = deque(windows)
    count = 0
    while stack and count < limit:
        count += 1
        current = stack.popleft()
        if current is None:
            continue
        yield current
        try:
            stack.extend(children(current))
        except GLib.Error:
            continue


def safe_editable(atspi, field):
    if field is None:
        return False
    try:
        field.clear_cache()
        role = field.get_role()
        if role == atspi.Role.PASSWORD_TEXT or role not in (atspi.Role.ENTRY, atspi.Role.TEXT, atspi.Role.PARAGRAPH):
            return False
        states = field.get_state_set()
        if not all(states.contains(state) for state in
                   (atspi.StateType.FOCUSED, atspi.StateType.EDITABLE, atspi.StateType.SENSITIVE)):
            return False
        attributes = field.get_attributes() or {}
        return not any(str(attributes.get(name, '')).casefold() in ('true', 'password', 'protected', 'secret')
                       for name in ('password', 'protected', 'type', 'text-input-type', 'input-type'))
    except GLib.Error:
        return False


def current_field(atspi):
    for focused in descendants(active_windows(atspi)):
        try:
            if focused.get_state_set().contains(atspi.StateType.FOCUSED) and safe_editable(atspi, focused):
                return focused
        except GLib.Error:
            continue
    return None


def insert_dictation(atspi, field, value):
    if not value or not safe_editable(atspi, field):
        return False
    text = field.get_text_iface()
    editor = field.get_editable_text_iface()
    if text is None or editor is None:
        return False
    offset = text.get_caret_offset()
    if offset < 0 or not safe_editable(atspi, field):
        return False
    return bool(editor.insert_text(offset, value, len(value)))


class Overlay(QWidget):
    def __init__(self):
        super().__init__(None, Qt.WindowType.Tool | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.WindowDoesNotAcceptFocus
                         | Qt.WindowType.WindowTransparentForInput)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.output = None

    def display(self, screen):
        if screen is None:
            self.hide()
            return
        geometry = screen.geometry()
        if self.output != screen or not self.isVisible() or self.geometry() != geometry:
            self.output = screen
            self.winId()
            self.windowHandle().setScreen(screen)
            self.setGeometry(geometry)
            if QApplication.platformName().startswith('wayland'):
                self.showFullScreen()
            else:
                self.show()
        self.update()
