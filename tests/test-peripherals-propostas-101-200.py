#!/usr/bin/python3
"""Exercise the new peripheral workflows without physical devices."""
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import stat
import struct
import sys
import tempfile
from threading import Thread
from unittest import TestCase, main
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
ROOT = Path(__file__).resolve().parents[1] / 'packages'
sys.path.insert(0, str(ROOT / 'linuxbr-system/files/usr/lib/linuxbr-system'))
sys.path.insert(0, str(ROOT / 'linuxbr-drive-manager/files/usr/lib/linuxbr-drive-manager'))

from PyQt6.QtGui import QColor, QColorSpace, QImage
from PyQt6.QtWidgets import QApplication, QDialog
import bluetooth_audio
import color_profiles
import print_pin
import scan_duplex
import smb_offline
import smb_offline_ui


APP = QApplication.instance() or QApplication([])
PRINTER_FEATURES = [
    ('printer-name', print_pin.NAME, b'Printer in the test suite'),
    ('operations-supported', print_pin.ENUM, struct.pack('>I', print_pin.PRINT_JOB)),
    ('document-format-supported', print_pin.MIMETYPE, b'application/pdf'),
    ('job-password-supported', print_pin.INTEGER, struct.pack('>I', 8)),
    ('job-password-encryption-supported', print_pin.KEYWORD, b'none'),
    ('job-password-encryption-supported', print_pin.KEYWORD, b'sha2-256'),
]
COLOR_MONITORS = ['Output: 7 HDMI-A-1 2d100 enabled connected\n  ICC profile: /tmp/display.icc\n  Color profile source: ICC',
                  'Output: 9 eDP-1 e9ab disabled connected\n  ICC profile: incapable\n  Color profile source: incapable']


class PrinterProtocol(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_POST(self):
        body = self.rfile.read(int(self.headers['Content-Length']))
        request, attrs, boundary = print_pin.parse(body)
        identity = struct.unpack_from('>I', body, 4)[0]
        self.server.calls.append((request, attrs, body[boundary:]))
        if request == print_pin.GET_PRINTER_ATTRIBUTES:
            fields = self.server.features
        elif request == print_pin.PRINT_JOB:
            fields = [('job-id', print_pin.INTEGER, struct.pack('>I', 71))]
        elif request == print_pin.GET_JOB_ATTRIBUTES:
            fields = [('job-state', print_pin.ENUM, struct.pack('>I', 4)),
                      ('job-state-reasons', print_pin.KEYWORD, b'job-password-wait')]
        else:
            fields = []
        packet = print_pin.serialize(0, identity, [print_pin.CHARACTER_SET, print_pin.NATURAL_LANGUAGE, *fields])
        self.send_response(200)
        self.send_header('Content-Type', 'application/ipp')
        self.send_header('Content-Length', str(len(packet)))
        self.end_headers()
        self.wfile.write(packet)


class PeripheralTest(TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.scratch = Path(directory.name)

    def test_smb_read_only_refresh_survives_interrupted_copy(self):
        content = b'primeiro'
        interrupt = False

        def copy(url, dest):
            self.assertEqual(url, 'smb://servidor/equipe/Procedimentos')
            dest.mkdir()
            (dest / 'documento.txt').write_bytes(content)
            if interrupt:
                raise OSError('rede interrompida')

        store = smb_offline.OfflineFolders(self.scratch / 'offline', copy)
        first = store.refresh('smb://Servidor/equipe/Procedimentos')
        self.assertEqual(first['files'], 1)
        doc = first['path'] / 'documento.txt'
        self.assertEqual(stat.S_IMODE(doc.stat().st_mode), 0o400)
        self.assertEqual(stat.S_IMODE(first['path'].stat().st_mode), 0o500)
        interrupt = True
        with self.assertRaisesRegex(OSError, 'rede'):
            store.refresh(first['url'])
        self.assertEqual(store.entries()[0]['path'], first['path'])
        self.assertEqual(doc.read_bytes(), b'primeiro')
        interrupt = False
        content = b'atualizado'
        second = store.refresh(first['url'])
        self.assertEqual((second['path'] / 'documento.txt').read_bytes(), content)
        self.assertEqual(doc.read_bytes(), b'primeiro')
        window = smb_offline_ui.Window(store)
        self.assertEqual(window.table.rowCount(), 1)
        self.assertTrue(window.open_button.isEnabled())
        window.close()
        store.forget(second['url'])
        self.assertEqual(store.entries(), [])

    def test_smb_rejects_special_paths_and_links(self):
        for invalid in ('smb://login:senha@host/share', 'file:///tmp/safe', 'smb://host/a/%2e%2e'):
            with self.assertRaises(ValueError):
                smb_offline.source_url(invalid)
        outside = self.scratch / 'outside.txt'
        outside.write_text('preservado')

        def copy(_, target):
            target.mkdir()
            (target / 'reference.txt').symlink_to(outside)

        store = smb_offline.OfflineFolders(self.scratch / 'offline', copy)
        with self.assertRaisesRegex(ValueError, 'vínculo'):
            store.refresh('smb://host/share')
        self.assertEqual(outside.read_text(), 'preservado')
        self.assertFalse(store.entries())

    def test_icc_profiles_and_preview_restored_after_timeout(self):
        found = color_profiles.parse_profiles('\n'.join(COLOR_MONITORS))
        self.assertEqual(found[7]['source'], 'ICC')
        self.assertFalse(found[9]['source'])
        original = self.scratch / 'display.icc'
        display = QColorSpace(QColorSpace.NamedColorSpace.SRgb)
        original.write_bytes(bytes(display.iccProfile()))
        target = color_profiles.install_profile(original, self.scratch / 'saved')
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(target.read_bytes(), original.read_bytes())
        with self.assertRaises(ValueError):
            color_profiles.command(7, {'source': 'ICC', 'path': 'relative'})
        screen = dict(id=7, name='HDMI-A-1', profile={'source': 'sRGB', 'path': ''})
        state = {'source': 'ICC', 'path': str(target)}
        with (patch.object(color_profiles, 'monitors', return_value=[screen]),
              patch.object(color_profiles, 'apply_color') as managed,
              patch.object(color_profiles, 'PREVIEW_SECONDS', 1)):
            window = color_profiles.Window('HDMI-A-1')
            window.preview(state)
            self.assertEqual([call.args[1] for call in managed.call_args_list], [state, screen['profile']])
            self.assertIn('restaurada', window.status.text())

    def test_icc_acceptance_keeps_profile(self):
        screen = dict(id=7, name='HDMI-A-1', profile={'source': 'sRGB', 'path': ''})
        with (patch.object(color_profiles, 'monitors', return_value=[screen]),
              patch.object(color_profiles, 'apply_color') as managed,
              patch.object(color_profiles.Preview, 'exec', return_value=QDialog.DialogCode.Accepted)):
            window = color_profiles.Window()
            window.preview({'source': 'ICC', 'path': str(self.scratch / 'alternate.icc')})
            self.assertEqual(managed.call_count, 1)
            self.assertIn('Perfil mantido', window.status.text())

    def printer(self, features):
        server = ThreadingHTTPServer(('127.0.0.1', 0), PrinterProtocol)
        server.calls = []
        server.features = features
        process = Thread(target=server.serve_forever, daemon=True)
        process.start()

        def close():
            server.shutdown()
            server.server_close()
            process.join()

        self.addCleanup(close)
        return server, f'ipp://127.0.0.1:{server.server_port}/ipp/print'

    def test_print_pin_fidelity_capabilities_and_confirmation_over_http(self):
        remote, address = self.printer(PRINTER_FEATURES)
        path = self.scratch / 'documento.pdf'
        path.write_bytes(b'%PDF-1.7\nDocumento sintetico\n%%EOF\n')
        self.assertEqual(print_pin.print_with_pin(address, path, '3784'), (71, True))
        self.assertEqual([row[0] for row in remote.calls], [print_pin.GET_PRINTER_ATTRIBUTES, print_pin.PRINT_JOB,
                                                          print_pin.GET_JOB_ATTRIBUTES])
        _, command, document = remote.calls[1]
        self.assertEqual(command['job-password'], [(print_pin.OCTETS, hashlib.sha256(b'3784').digest())])
        self.assertEqual(command['ipp-attribute-fidelity'], [(print_pin.BOOLEAN, b'\x01')])
        self.assertEqual(document, path.read_bytes())

    def test_print_without_pin_capability_sends_no_document(self):
        remote, address = self.printer([row for row in PRINTER_FEATURES if not row[0].startswith('job-password')])
        with self.assertRaisesRegex(ValueError, 'não anunciou'):
            print_pin.print_with_pin(address, self.scratch / 'untouched.pdf', '3784')
        self.assertEqual([row[0] for row in remote.calls], [print_pin.GET_PRINTER_ATTRIBUTES])

    def test_print_capability_retries_with_ipp_1_1(self):
        features = {}
        for name, kind, value in PRINTER_FEATURES:
            features.setdefault(name, []).append((kind, value))
        with patch.object(print_pin, 'ipp', side_effect=[(0x0503, {}), (0, features)]) as transport:
            device = print_pin.capability('ipp://printer.lab/ipp/print')
            self.assertEqual(device.version, (1, 1))
            self.assertEqual([call.kwargs['version'] for call in transport.call_args_list], [(2, 0), (1, 1)])

    def test_bluetooth_profile_and_tone_are_specific_to_device(self):
        fone = 'bluez_card.12_34_56_78_AB_CD'
        sink = 'bluez_output.12_34_56_78_AB_CD.1'
        mode = 'a2dp-sink'
        card = {'name': fone, 'index': 5, 'active_profile': mode, 'properties': {'device.description': 'Fone demonstrativo'},
                'profiles': {'a2dp-sink': {'description': 'Estéreo'}, 'headset-head-unit': {'description': 'Chamadas'},
                             'not-available': {'available': 'no'}}}
        speaker = {'name': sink, 'card': 5, 'properties': {'api.bluez5.codec': 'sbc_xq'}}
        mic = {'name': 'bluez_input.12_34_56_78_AB_CD.1', 'card': 5}

        def pulse(*args):
            if args[0] == 'set-card-profile':
                self.assertEqual(args[1], fone)
                card['active_profile'] = args[2]
                speaker['properties']['api.bluez5.codec'] = 'msbc'
                return ''
            return json.dumps({'cards': [card], 'sinks': [speaker], 'sources': [mic]}[args[-1]])

        def play(command, **_):
            self.assertIn('--device=' + sink, command)
            self.assertEqual(Path(command[-1]).read_bytes()[:4], b'RIFF')

        with patch.object(bluetooth_audio, 'pactl', side_effect=pulse):
            before = bluetooth_audio.list_devices()[0]
            self.assertEqual(before['codec'], 'SBC XQ')
            self.assertEqual(len(before['profiles']), 2)
            after = bluetooth_audio.switch(fone, 'headset-head-unit')[0]
            self.assertEqual(after['codec'], 'mSBC')
            self.assertEqual(after['recording'][0], mic)
            with patch.object(bluetooth_audio.subprocess, 'run', side_effect=play):
                self.assertEqual(bluetooth_audio.test_playback(fone), sink)

    def test_duplex_source_and_rotation_pdf(self):
        self.assertEqual(scan_duplex.sources('    --source Flatbed|ADF Front|ADF Duplex [Flatbed]'),
                         ('Flatbed', 'ADF Front', 'ADF Duplex'))
        self.assertEqual(scan_duplex.duplex_options('    --source Flatbed|ADF Front|ADF Duplex [Flatbed]'),
                         ('--source=ADF Duplex',))
        self.assertEqual(scan_duplex.duplex_options('    --source Flatbed|Automatic Document Feeder [Flatbed]\n'
                                                  '    --duplex[=(yes|no)] [inactive]'),
                         ('--source=Automatic Document Feeder', '--duplex=yes'))
        path = self.scratch / 'original.png'
        sample = QImage(330, 550, QImage.Format.Format_RGB32)
        sample.fill(QColor('navy'))
        self.assertTrue(sample.save(str(path)))
        first = scan_duplex.Page(path, 'Frente')
        second = scan_duplex.Page(path, 'Verso', 90)
        image = scan_duplex.image_for(second)
        self.assertEqual((image.width(), image.height()), (550, 330))
        output = self.scratch / 'duas-paginas.pdf'
        scan_duplex.write_pdf([second, first], output)
        data = output.read_bytes()
        self.assertTrue(data.startswith(b'%PDF-'))
        self.assertEqual(len(re.findall(rb'/Type\s*/Page\b', data)), 2)
        with self.assertRaises(ValueError):
            scan_duplex.write_pdf([scan_duplex.Page(self.scratch / 'missing.png', 'Ausente')], output)
        self.assertEqual(output.read_bytes(), data)


if __name__ == '__main__':
    main()
