#!/usr/bin/env python3
"""Regression checks for the read-only installer preflight."""

import importlib.util
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
from types import SimpleNamespace
from unittest import TestCase, main, skipUnless
from unittest.mock import mock_open, patch


ROOT = Path(__file__).resolve().parents[1]
HELPER = ROOT / 'packages/linuxbr-calamares-settings/desktop-installation/preflight.py'
spec = importlib.util.spec_from_file_location('preflight', HELPER)
preflight = importlib.util.module_from_spec(spec)
spec.loader.exec_module(preflight)
spec = importlib.util.spec_from_file_location('recovery_key', HELPER.with_name('recovery_key.py'))
recovery_key = importlib.util.module_from_spec(spec)
spec.loader.exec_module(recovery_key)


class StorageTests(TestCase):
    def test_device_identity_detects_same_path_replacements_and_size_changes(self):
        disk = {'type': 'disk', 'path': '/dev/vda', 'maj:min': '252:0', 'disk-seq': 15,
                'size': 64 * 1024**3, 'log-sec': 512, 'serial': None, 'wwn': None}
        ignored = {'type': 'loop', 'path': '/dev/loop0'}
        def capture(*devices):
            data = json.dumps(dict(blockdevices=list(devices)))
            with patch.object(preflight.subprocess, 'run', return_value=SimpleNamespace(stdout=data)):
                return preflight.disk_identities()
        baseline = capture(disk, ignored)
        self.assertEqual(baseline, capture(ignored, disk))
        self.assertEqual(baseline[0]['sequence'], 15)
        self.assertNotEqual(baseline, capture(ignored))
        self.assertNotEqual(baseline, capture(dict(disk, **{'disk-seq': 16}), ignored))
        self.assertNotEqual(baseline, capture(dict(disk, size=80 * 1024**3), ignored))
        with self.assertRaisesRegex(ValueError, 'identificar'):
            capture(dict(disk, **{'disk-seq': None}))
    def test_volume_types_and_extents(self):
        rows = {'blockdevices': [
            dict(type='loop', path='/dev/loop0'),
            dict(type='disk', path='/dev/vda', size=64 * 1024**3, model=' Disco virtual  ',
                 vendor='Teste', tran='virtio', children=[
                     dict(type='part', path='/dev/vda1', fstype='BitLocker', size=32 * 1024**3, start=2048),
                     dict(type='part', path='/dev/vda2', fstype='crypto_LUKS', size=8 * 1024**3, start=2048 + 32 * 2**21),
                     dict(type='part', path='/dev/vda3', fstype='ntfs', size=8 * 1024**3, start=2048 + 40 * 2**21),
                 ]),
        ]}
        with patch.object(preflight, 'hibernation', return_value='hibernated') as test:
            disk, = preflight.storage_model(rows)
        self.assertEqual(disk['model'], 'Disco virtual')
        self.assertEqual(disk['vendor'], 'Teste')
        self.assertEqual(disk['transport'], 'virtio')
        self.assertEqual(disk['volumes'][0]['start'], 1024**2)
        self.assertEqual([row['protection'] for row in disk['volumes']],
                         ['bitlocker', 'luks', 'hibernated'])
        test.assert_called_once_with('/dev/vda3')

    def test_hibernation_reads_only_a_bounded_header(self):
        for data, status in [(b'HIBR' + bytes(4092), 'hibernated'),
                             (bytes(4096), 'inactive'), (b'', 'unknown')]:
            with (
                self.subTest(status=status),
                patch.object(Path, 'stat', return_value=SimpleNamespace(st_mode=stat.S_IFBLK)),
                patch.object(preflight.subprocess, 'Popen') as command,
            ):
                child = command.return_value.__enter__.return_value
                child.stdout = mock_open(read_data=data)()
                self.assertEqual(preflight.hibernation('/dev/vda1'), status)
                arguments = command.call_args.args[0]
                self.assertIn('/usr/bin/ntfscat', arguments)
                self.assertNotIn('--readwrite', arguments)
                child.stdout.read.assert_called_once_with(4096)

    def test_reject_paths_outside_block_devices(self):
        with (
            patch.object(Path, 'stat', return_value=SimpleNamespace(st_mode=stat.S_IFREG)),
            patch.object(preflight.subprocess, 'Popen') as command,
        ):
            self.assertEqual(preflight.hibernation('/tmp/plain'), 'unknown')
            self.assertEqual(preflight.hibernation('/dev/null'), 'unknown')
        command.assert_not_called()


class RecoveryKeyTests(TestCase):
    @skipUnless(os.environ.get('LINUXBR_QA_CRYPTSETUP'), 'informe um cryptsetup de laboratório')
    def test_key_slot_validates_original_and_new_secret_against_real_luks(self):
        executable = os.environ['LINUXBR_QA_CRYPTSETUP']
        with tempfile.TemporaryDirectory() as folder:
            disk = Path(folder) / 'luks-fixture.raw'
            with disk.open('xb') as stream:
                stream.truncate(24 * 1024 * 1024)
            old_key = 'senha de ensaio descartável'
            subprocess.run([executable, '--batch-mode', '--type', 'luks1', '--pbkdf-force-iterations', '1000',
                            '--key-file', '-', 'luksFormat', str(disk)], input=old_key.encode(),
                           check=True, capture_output=True, timeout=20)
            identifier = subprocess.check_output([executable, 'luksUUID', str(disk)], text=True, timeout=10).strip()
            new_key = 'ABCD-EFGH-JKLM-NPQR-STUV-WXYZ-2345-6789'
            value = {'recovery_key': new_key, 'volumes': [{'uuid': identifier, 'device': str(disk), 'password': old_key}]}

            def real_crypt(arguments, descriptors):
                return subprocess.run([executable, '--batch-mode', *arguments], pass_fds=descriptors,
                                      capture_output=True, timeout=35)
            with (
                patch.object(recovery_key, 'open_volume', side_effect=lambda path: os.open(path, os.O_RDWR)),
                patch.object(recovery_key, 'cryptsetup', side_effect=real_crypt) as command,
            ):
                incorrect = dict(value, volumes=[dict(value['volumes'][0], uuid='6574581f-22e0-4492-80ca-fadd54bc06fe')])
                with self.assertRaisesRegex(ValueError, 'identidade'):
                    recovery_key.provision(incorrect)
                self.assertFalse(any('luksAddKey' in attempt.args[0] for attempt in command.call_args_list))
                recovery_key.provision(value)
                recovery_key.provision(value)
                self.assertEqual(sum('luksAddKey' in attempt.args[0] for attempt in command.call_args_list), 1)
                self.assertFalse(any(old_key in attempt.args[0] or new_key in attempt.args[0] for attempt in command.call_args_list))
            for key in (old_key, new_key):
                subprocess.run([executable, '--batch-mode', 'open', '--test-passphrase', '--key-file', '-', str(disk)],
                               input=key.encode(), check=True, capture_output=True, timeout=20)


if __name__ == '__main__':
    main()
