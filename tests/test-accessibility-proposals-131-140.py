#!/usr/bin/python3
"""Accessibility acceptance checks with sandboxed widgets and test devices."""
import json
from pathlib import Path
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from PyQt6.QtCore import QPoint, QTimer
from PyQt6.QtGui import QColor, QCursor
from PyQt6.QtTest import QSignalSpy, QTest
from PyQt6.QtWidgets import QApplication, QLineEdit, QPushButton, QVBoxLayout, QWidget

BASE = Path(__file__).resolve().parents[1]
PACKAGE = BASE / 'packages/linuxbr-system/files/usr/lib/linuxbr-system'
sys.path.insert(0, str(PACKAGE))

import accessibility_alerts as alerts
import accessibility_braille as braille
import accessibility_contrast as contrast
import accessibility_input as controlled
import accessibility_pointer as pointer
import accessibility_speech as speech
import accessibility_switch as switch
import accessibility_ups as ups


def editor(folder):
    app = QApplication([])
    window = QWidget()
    window.setWindowTitle('Controles da validação')
    layout = QVBoxLayout(window)
    ordinary = QLineEdit()
    ordinary.setAccessibleName('Campo comum de teste')
    protected = QLineEdit()
    protected.setEchoMode(QLineEdit.EchoMode.Password)
    protected.setAccessibleName('Campo de senha de teste')
    action = QPushButton('Ação de teste')
    for widget in (ordinary, protected, action):
        layout.addWidget(widget)
    changes = folder / 'valores.json'
    commands = folder / 'foco'
    counter = [0]

    def save():
        draft = changes.with_suffix('.provisorio')
        draft.write_text(json.dumps({'text': ordinary.text(), 'password': protected.text(), 'clicks': counter[0]}))
        os.replace(draft, changes)

    def clicked():
        counter[0] += 1
        save()

    def focus():
        if not commands.exists():
            return
        selected = commands.read_text()
        if selected not in ('comum', 'senha'):
            return
        commands.unlink()
        window.activateWindow()
        (ordinary if selected == 'comum' else protected).setFocus()
        (folder / 'foco-confirmado').write_text(selected)

    ordinary.textChanged.connect(save)
    protected.textChanged.connect(save)
    action.clicked.connect(clicked)
    window.resize(350, 140)
    window.show()
    window.activateWindow()
    ordinary.setFocus()
    save()
    timer = QTimer()
    timer.setInterval(80)
    timer.timeout.connect(focus)
    timer.start()
    print('Pronto', flush=True)
    return app.exec()


class Accessibility(unittest.TestCase):
    def test_131_caption_layout_displays_text_on_requested_monitor(self):
        caption = speech.CaptionDisplay()
        screen = QApplication.primaryScreen()
        caption.text = 'Legendas em português'
        caption.font_size = 39
        caption.position = 'top'
        caption.display(screen)
        QApplication.processEvents()
        image = caption.grab().toImage()
        self.assertIs(caption.output, screen)
        self.assertEqual(image.width(), screen.geometry().width())
        self.assertGreater(image.pixelColor(image.width() // 2, 35).alpha(), 0)
        self.assertEqual(image.pixelColor(4, image.height() - 5).alpha(), 0)
        caption.hide()

    def test_132_password_and_focus_are_checked_before_reading_or_writing(self):
        from types import SimpleNamespace
        mock = Mock()
        role = SimpleNamespace(PASSWORD_TEXT=9, ENTRY=1, TEXT=2, PARAGRAPH=3)
        state = SimpleNamespace(FOCUSED=8, EDITABLE=7, SENSITIVE=6)
        atspi = SimpleNamespace(Role=role, StateType=state)
        mock.get_role.return_value = role.PASSWORD_TEXT
        self.assertFalse(controlled.insert_dictation(atspi, mock, 'texto de teste'))
        mock.get_text_iface.assert_not_called()
        mock.get_editable_text_iface.assert_not_called()
        mock.get_role.return_value = role.ENTRY
        mock.get_state_set.return_value.contains.return_value = False
        self.assertFalse(controlled.safe_editable(atspi, mock))
        mock.get_state_set.return_value.contains.return_value = True
        mock.get_attributes.return_value = {'text-input-type': 'password'}
        self.assertFalse(controlled.safe_editable(atspi, mock))
        mock.get_attributes.return_value = {}
        mock.get_text_iface.return_value.get_caret_offset.return_value = 4
        self.assertTrue(controlled.insert_dictation(atspi, mock, 'ação'))
        mock.get_editable_text_iface.return_value.insert_text.assert_called_once_with(4, 'ação', 4)

    @unittest.skipUnless(os.environ.get('LINUXBR_TEST_ATSPI'), 'sessão AT-SPI isolada ausente')
    def test_132_133_real_qt_focus_and_switch_action(self):
        atspi = controlled.atspi_api()
        with tempfile.TemporaryDirectory() as place:
            root = Path(place)
            app = subprocess.Popen([sys.executable, __file__, '--editor', str(root)], stdout=subprocess.PIPE,
                                   stderr=subprocess.PIPE, text=True)
            try:
                self.assertEqual(app.stdout.readline().strip(), 'Pronto')
                ordinary = None
                for _ in range(45):
                    ordinary = controlled.current_field(atspi)
                    if ordinary:
                        break
                    time.sleep(.08)
                self.assertIsNotNone(ordinary, 'campo acessível não detectado')
                self.assertEqual(ordinary.get_name(), 'Campo comum de teste')
                self.assertTrue(controlled.insert_dictation(atspi, ordinary, 'texto aprovado'))
                windows = controlled.active_windows(atspi)
                controls = switch.scan_controls(atspi, windows[0])
                action = next(item for item in controls if item.get_name() == 'Ação de teste')
                self.assertTrue(switch.perform(atspi, action))
                for _ in range(35):
                    if json.loads((root / 'valores.json').read_text())['clicks'] == 1:
                        break
                    time.sleep(.05)
                (root / 'foco').write_text('senha')
                for _ in range(45):
                    ack = root / 'foco-confirmado'
                    if ack.exists() and ack.read_text() == 'senha':
                        break
                    time.sleep(.06)
                self.assertIsNone(controlled.current_field(atspi))
                self.assertFalse(controlled.insert_dictation(atspi, ordinary, 'texto inválido'))
                output = json.loads((root / 'valores.json').read_text())
                self.assertEqual(output, {'text': 'texto aprovado', 'password': '', 'clicks': 1})
            finally:
                app.terminate()
                app.communicate(timeout=4)

    def test_134_dwell_cancels_on_movement_and_requires_rearm(self):
        detector = pointer.DwellGate(.8, 6)
        self.assertFalse(detector.move(pointer.Position(9, 9), 0))
        self.assertFalse(detector.take_click(2))
        self.assertFalse(detector.move(pointer.Position(25, 9), 2))
        self.assertGreater(detector.progress(2.25), .2)
        self.assertTrue(detector.move(pointer.Position(45, 9), 2.5))
        self.assertFalse(detector.take_click(2.9))
        self.assertTrue(detector.take_click(3.4))
        self.assertFalse(detector.take_click(6))

    def test_134_real_x11_press_on_isolated_display(self):
        if QApplication.platformName() != 'xcb':
            self.skipTest('execute em uma tela X11 isolada')
        control = QPushButton('Alvo da validação')
        control.resize(180, 75)
        control.show()
        QTest.qWait(100)
        clicked = QSignalSpy(control.clicked)
        QCursor.setPos(control.mapToGlobal(control.rect().center()))
        QTest.qWait(50)
        client = pointer.XPointer()
        try:
            client.click()
            QTest.qWait(100)
            self.assertEqual(len(clicked), 1)
        finally:
            client.close()
            control.close()

    def test_135_ruler_changes_band_and_translucency(self):
        overlay = pointer.RulerOverlay()
        screen = QApplication.primaryScreen()
        overlay.center = 215
        overlay.band = 54
        overlay.opacity = 50
        overlay.display(screen)
        QApplication.processEvents()
        image = overlay.grab().toImage()
        self.assertIn(image.pixelColor(50, 10).alpha(), (127, 128))
        self.assertEqual(image.pixelColor(50, 215).alpha(), 0)
        overlay.center += 35
        overlay.band = 28
        overlay.update()
        QApplication.processEvents()
        image = overlay.grab().toImage()
        self.assertEqual(image.pixelColor(50, 250).alpha(), 0)
        self.assertGreater(image.pixelColor(50, 215).alpha(), 0)
        overlay.hide()

    def test_136_published_color_scheme_and_wcag_contrast(self):
        path = BASE / 'packages/linuxbr-desktop/files/usr/share/color-schemes/LinuxBRClean.colors'
        results = list(contrast.samples(contrast.scheme(path)))
        self.assertEqual(len(results), 7)
        self.assertAlmostEqual(contrast.contrast(QColor('black'), QColor('white')), 21)
        self.assertAlmostEqual(contrast.contrast(QColor('white'), QColor('white')), 1)
        self.assertGreater(results[0][1], 4.5)
        self.assertTrue(all(value is not None for _, value, _ in results))

    def test_137_distinct_alert_patterns_and_haptic_test(self):
        fake = Mock(controller=123)
        fake.library.SDL_GameControllerRumble.return_value = 0
        with patch.object(alerts, 'open_feedback', return_value=fake):
            visible = alerts.SignalRun('call', 'outline', 'double', '1' * 64, QApplication.primaryScreen())
            QTest.qWait(610)
            self.assertEqual(fake.library.SDL_GameControllerRumble.call_count, 2)
            self.assertEqual(visible.overlay.category, 'call')
            visible.close()
        fake.shutdown.assert_called_once()
        self.assertEqual(alerts.selected_patterns({}, 'alarm'), ('off', 'off', ''))
        self.assertFalse(any(listed == alerts.PULSES['double'] for listed in (alerts.PULSES['pulse'], alerts.PULSES['long'])))

    def test_138_real_braille_translation_and_command_trial(self):
        try:
            module, louis = braille.apis()
        except ValueError:
            self.skipTest('instale a biblioteca de tradução e a API Braille')
        spelling = braille.translate(louis, 'pt-pt-g1.utb', 'Leitura em português')
        literary = braille.translate(louis, 'pt.tbl', 'Leitura em português')
        self.assertNotEqual(spelling, literary)
        tty = Mock(displaySize=(6, 1))
        test = braille.BrailleTrial(module, tty, spelling)
        test.start()
        self.assertEqual(len(tty.writeDots.call_args.args[0]), 6)
        self.assertEqual(test.advance(1), spelling[6:12])
        test.close()
        tty.leaveTtyMode.assert_called_once()
        tty.closeConnection.assert_called_once()

    def test_140_warning_critical_grace_and_cancel_on_recovery(self):
        model = ups.Supervisor()
        setting = ups.Policy('/org/freedesktop/UPower/devices/ups_test', 'ID-1', 40, 15, 30, True)
        sample = lambda charge, discharging=True: ups.Reading(setting.path, setting.identity, 'Teste', charge, discharging)
        self.assertEqual(model.update(setting, sample(41), 0), [])
        self.assertEqual(model.update(setting, sample(38), 5), ['warning'])
        self.assertEqual(model.update(setting, sample(14), 10), ['critical'])
        self.assertEqual(model.update(setting, sample(14), 15), [])
        self.assertEqual(model.update(setting, sample(14, False), 20), [])
        self.assertEqual(model.update(setting, sample(14), 25), ['warning', 'critical'])
        self.assertEqual(model.update(setting, sample(14), 45), ['critical'])
        for second in range(50, 75, 5):
            self.assertEqual(model.update(setting, sample(14), second), [])
        self.assertEqual(model.update(setting, sample(14), 75), ['shutdown'])
        self.assertEqual(model.update(setting, sample(14), 80), [])
        self.assertIsNone(ups.matching([ups.Reading(setting.path, 'outro', 'Teste', 8, True)], setting))


if __name__ == '__main__':
    if sys.argv[1:2] == ['--editor']:
        sys.exit(editor(Path(sys.argv[2])))
    app = QApplication([])
    unittest.main(verbosity=2)
