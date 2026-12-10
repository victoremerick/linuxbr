"""Scan the visible accessible controls in the active application."""
import sys
import time

from gi.repository import GLib
from PyQt6.QtCore import QPoint, QRect, QSettings, QTimer, Qt
from PyQt6.QtGui import QColor, QCursor, QIcon, QKeySequence, QPainter, QPen
from PyQt6.QtWidgets import QApplication, QFormLayout, QHBoxLayout, QKeySequenceEdit, QSpinBox

from accessibility_input import KWinBridge, Overlay, active_windows, atspi_api, descendants
from accessibility_pointer import screen_locked
from file_tools import plain_label
from file_workflows import WorkDialog, button
from visual_style import BUTTONS


ROLES = ('PUSH_BUTTON', 'PUSH_BUTTON_MENU', 'TOGGLE_BUTTON', 'CHECK_BOX', 'RADIO_BUTTON',
         'LINK', 'MENU_ITEM', 'CHECK_MENU_ITEM', 'RADIO_MENU_ITEM', 'SLIDER', 'PAGE_TAB',
         'LIST_ITEM', 'TREE_ITEM', 'COMBO_BOX', 'ENTRY', 'SWITCH')


def can_scan(atspi, control):
    states = control.get_state_set()
    roles = [getattr(atspi.Role, role, None) for role in ROLES]
    return control.get_role() in roles and all(states.contains(value) for value in
        (atspi.StateType.SHOWING, atspi.StateType.ENABLED, atspi.StateType.SENSITIVE))


def scan_controls(atspi, window):
    found = []
    for item in descendants([window], limit=500):
        try:
            if can_scan(atspi, item):
                found.append(item)
                if len(found) >= 100:
                    break
        except GLib.Error:
            continue
    return found


def perform(atspi, control):
    control.clear_cache()
    if not can_scan(atspi, control):
        return False
    action = control.get_action_iface()
    if action is not None:
        meaningful = {'click', 'press', 'activate', 'toggle', 'open', 'select', 'jump'}
        for index in range(action.get_n_actions()):
            if (action.get_action_name(index) or '').casefold() in meaningful:
                return bool(action.do_action(index))
    component = control.get_component_iface()
    return bool(component and component.grab_focus())


def outline_target(atspi, node):
    iface = node.get_component_iface()
    geometry = iface.get_extents(atspi.CoordType.SCREEN) if iface else None
    return QRect(geometry.x, geometry.y, geometry.width, geometry.height) if geometry else QRect()


class Ring(Overlay):
    def __init__(self):
        super().__init__()
        self.outline = QRect()
        self.control = ''
        self.setAccessibleName('Controle selecionado pela varredura')

    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        if self.outline.isValid() and self.output:
            target = self.outline.translated(-self.output.geometry().topLeft())
            painter.setPen(QPen(QColor('#171a24'), 6))
            painter.drawRoundedRect(target.adjusted(-2, -2, 2, 2), 5, 5)
            painter.setPen(QPen(QColor('#78d5ff'), 3))
            painter.drawRoundedRect(target.adjusted(-2, -2, 2, 2), 5, 5)
        label = QRect(18, 18, min(460, self.width() - 36), 42)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(13, 20, 35, 230))
        painter.drawRoundedRect(label, 9, 9)
        painter.setPen(QColor('white'))
        painter.drawText(label.adjusted(15, 0, -8, 0), Qt.AlignmentFlag.AlignVCenter, self.control[:70])


class SwitchPanel(WorkDialog):
    def __init__(self):
        super().__init__('Navegação por acionador')
        self.setWindowIcon(QIcon.fromTheme('preferences-desktop-accessibility'))
        self.resize(680, 460)
        self.atspi = self.target = None
        self.controls_list = []
        self.index = -1
        self.stage = 'off'
        self.last_press = 0
        self.overlay = Ring()
        self.bridge = KWinBridge('acionador', self)
        self.bridge.activated.connect(self.pressed)
        self.bridge.initialized.connect(self.registered)
        self.waiting = QTimer(self)
        self.waiting.setSingleShot(True)
        self.waiting.timeout.connect(lambda: self.registered(False))
        self.layout.addWidget(plain_label('Escolha a tecla que o acionador envia. Teste o botão físico antes de iniciar a varredura em um aplicativo.'))
        form = QFormLayout()
        self.keys = QKeySequenceEdit()
        self.keys.setMaximumSequenceLength(1)
        self.keys.setAccessibleName('Tecla enviada pelo acionador')
        form.addRow('Tecla do acionador', self.keys)
        self.rate = QSpinBox()
        self.rate.setRange(250, 8000)
        self.rate.setSingleStep(150)
        self.rate.setSuffix(' ms')
        form.addRow('Tempo por controle', self.rate)
        self.layout.addLayout(form)
        row = QHBoxLayout()
        self.test_button = button('Testar acionador', 'input-keyboard', lambda: self.arm('test'))
        self.activate = button('Ativar varredura', 'media-playback-start', lambda: self.arm('waiting'))
        self.disable = button('Desativar', 'media-playback-stop', self.stop)
        row.addWidget(self.test_button)
        row.addWidget(self.activate)
        row.addWidget(self.disable)
        row.addStretch(1)
        self.layout.addLayout(row)
        self.progress = plain_label('')
        self.progress.setAccessibleName('Controle em destaque')
        self.layout.addWidget(self.progress)
        self.layout.addStretch(1)
        self.ticker = QTimer(self)
        self.ticker.timeout.connect(self.next_control)
        self.prefs = QSettings('LinuxBR', 'Acionador')
        self.keys.setKeySequence(QKeySequence(self.prefs.value('keys', 'F12', type=str)))
        self.rate.setValue(self.prefs.value('rate', 1250, type=int))
        self.rate.valueChanged.connect(self.ticker.setInterval)
        self.disable.setEnabled(False)

    def arm(self, stage):
        if self.stage != 'off':
            self.stop()
        keys = self.keys.keySequence().toString(QKeySequence.SequenceFormat.PortableText)
        if not keys:
            self.status.setText('Pressione a tecla ou a combinação enviada pelo acionador.')
            return
        try:
            self.atspi = None if stage == 'test' else atspi_api()
            self.stage = stage
            self.bridge.start(shortcut={'keys': keys, 'label': 'Acionador de acessibilidade'})
            self.waiting.start(4000)
            self.disable.setEnabled(True)
            self.keys.setEnabled(False)
        except (OSError, ValueError) as error:
            self.stop()
            self.status.setText(str(error))

    def registered(self, available):
        self.waiting.stop()
        if not available:
            self.stop()
            self.status.setText('O KWin não recebeu o acionador. Verifique se a tecla está livre nos atalhos globais.')
        elif self.stage == 'test':
            self.status.setText('Pressione o acionador para conferir a resposta.')
        else:
            self.status.setText('Abra o aplicativo que deseja controlar e pressione o acionador para começar.')

    def pressed(self):
        now = time.monotonic()
        if now - self.last_press < .2:
            return
        self.last_press = now
        if self.stage == 'test':
            self.stop()
            self.status.setText('Acionador recebido. O teste foi concluído.')
            return
        if self.stage not in ('waiting', 'scan'):
            return
        if screen_locked():
            self.stop()
            self.status.setText('A varredura terminou ao bloquear a tela.')
            return
        try:
            if self.stage == 'waiting':
                self.stage = 'scan'
                self.next_control()
                self.ticker.start(self.rate.value())
                return
            window = self.active_window()
            if not (window and window == self.target and self.controls_list and 0 <= self.index < len(self.controls_list)):
                self.next_control()
                return
            if perform(self.atspi, self.controls_list[self.index]):
                self.status.setText('Ação executada.')
            else:
                self.status.setText('O controle escolhido deixou de oferecer esta ação.')
        except (GLib.Error, ValueError) as error:
            self.status.setText(str(error))

    def active_window(self):
        return next(iter(active_windows(self.atspi)), None)

    def next_control(self):
        try:
            window = self.active_window()
            if window is None:
                self.overlay.hide()
                self.progress.setText('Nenhuma janela acessível em foco.')
                return
            if self.target != window or self.index + 1 >= len(self.controls_list):
                self.controls_list = scan_controls(self.atspi, window)
                self.target, self.index = window, -1
            if not self.controls_list:
                self.overlay.hide()
                self.progress.setText('Nenhum controle disponível nesta janela.')
                return
            self.index += 1
            item = self.controls_list[self.index]
            name = item.get_name() or item.get_localized_role_name() or 'Controle'
            self.overlay.control = name
            self.overlay.outline = outline_target(self.atspi, item)
            self.progress.setText(f'{self.index + 1} de {len(self.controls_list)} · {name}')
            screen = QApplication.screenAt(self.overlay.outline.center()) if self.overlay.outline.isValid() else None
            self.overlay.display(screen or QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen())
        except (GLib.Error, ValueError):
            self.overlay.hide()
            self.target = None
            self.progress.setText('A janela mudou. Retome o foco para continuar.')

    def stop(self):
        self.ticker.stop()
        self.waiting.stop()
        self.bridge.stop()
        self.overlay.hide()
        self.stage = 'off'
        self.target = None
        self.progress.setText('')
        self.keys.setEnabled(True)
        self.disable.setEnabled(False)
        self.status.setText('Varredura desativada.')

    def reject(self):
        self.stop()
        self.prefs.setValue('keys', self.keys.keySequence().toString(QKeySequence.SequenceFormat.PortableText))
        self.prefs.setValue('rate', self.rate.value())
        super().reject()

    def closeEvent(self, event):
        event.ignore()
        self.reject()


def main():
    app = QApplication([sys.argv[0]])
    app.setDesktopFileName('linuxbr-switch-control')
    app.setStyleSheet(BUTTONS)
    SwitchPanel().exec()
    return 0


if __name__ == '__main__':
    sys.exit(main())
