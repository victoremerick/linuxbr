"""Exercise disk images using temporary regular files only."""

from contextlib import contextmanager
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'packages/linuxbr-boot-tools/files/usr/lib/linuxbr-boot'))
import disk_image as images
import disk_rehearsal as rehearsal


class Imaging(unittest.TestCase):
    def fake_disk(self, path, serial):
        properties = {'path': path, 'size': 16 * 1024 ** 2, 'ro': False, 'log-sec': 512,
                      'model': 'Disco de teste', 'serial': serial, 'wwn': None, 'maj:min': '240:15',
                      'pttype': 'gpt', 'parts': [], 'busy': False}
        properties['hardware'] = images.identifier(properties)
        return properties

    def test_destination_requires_matching_geometry_and_excludes_original(self):
        source = self.fake_disk('/dev/test-a', 'LABSENDER')
        destination = self.fake_disk('/dev/test-b', 'LABRECEIVER')
        data = {'sha256': 'a' * 64, 'source': source, 'layout': {'label': 'gpt', 'parts': [{'start': 2048}]}}
        token = images.choose_target(data, destination)
        self.assertEqual(len(token), 64)
        with self.assertRaisesRegex(ValueError, 'diferente'):
            images.choose_target(data, source)
        with self.assertRaisesRegex(ValueError, 'setor lógico'):
            images.choose_target(data, dict(destination, **{'log-sec': 4096}))
        changed = dict(destination, parts=[{'path': '/dev/test-b1'}])
        self.assertNotEqual(images.choose_target(data, changed), token)

    @unittest.skipUnless(os.geteuid() == 0 and shutil.which('sfdisk') and shutil.which('ddrescue'),
                         'A amostra em arquivo exige fdisk, GDDRescue e o isolamento de laboratório administrador')
    def test_real_rescue_of_file_and_verified_byte_copy(self):
        identity = self.fake_disk('/dev/test-a', 'LABSENDER')
        with tempfile.TemporaryDirectory() as base:
            directory = Path(base)
            source = directory / 'source.raw'
            with source.open('wb') as file:
                file.truncate(identity['size'])
            subprocess.run(['sfdisk', '--no-reread', '--no-tell-kernel', str(source)],
                           input=b'label: gpt\nunit: sectors\n\nstart=2048, size=16384, type=linux\n',
                           capture_output=True, check=True)
            expected = hashlib.sha256(source.read_bytes()).hexdigest()
            destination = directory / 'image'
            written = directory / 'replacement.raw'

            @contextmanager
            def with_fixture(_, write):
                if write:
                    raise AssertionError('O arquivo que representa a origem deve ser aberto em leitura.')
                with source.open('rb') as file:
                    yield file.fileno()

            with (patch.object(images, 'disk_for', return_value=identity),
                  patch.object(images, 'held_disk', side_effect=with_fixture),
                  patch.object(images, 'tools', side_effect=shutil.which)):
                data = images.capture(identity['path'], destination)
                self.assertTrue(data['complete'])
                self.assertEqual(data['map'], {'rescued': identity['size'], 'bad': 0, 'pending': 0})
                self.assertEqual(data['sha256'], expected)
                with images.image_folder(destination) as folder:
                    descriptor, verified = images.complete_image(folder, True)
                    try:
                        with written.open('w+b') as new:
                            images.copy_image(descriptor, new.fileno(), verified['source']['size'])
                            self.assertEqual(images.sha256_file(new.fileno(), verified['source']['size']), expected)
                    finally:
                        os.close(descriptor)
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), expected)
            self.assertEqual(hashlib.sha256(written.read_bytes()).hexdigest(), expected)

    def test_isolated_qemu_arguments_declare_networkless_and_overlay_only(self):
        args = rehearsal.machine_args(Path('/tmp/test-overlay.qcow2'), 'bios', 'sata', 512, 'tcg')
        self.assertEqual(args[args.index('-nic') + 1], 'none')
        self.assertEqual(args[args.index('-sandbox') + 1], 'on')
        self.assertIn('test-overlay.qcow2', args[args.index('-blockdev') + 1])
        self.assertIn('logical_block_size=512', ' '.join(args))

    @unittest.skipUnless(os.geteuid() == 0 and shutil.which('sfdisk') and shutil.which('ddrescue'),
                         'Retomar o mapa exige Debian com GDDRescue e sfdisk')
    def test_native_retry_resumes_saved_map_and_keeps_good_ranges(self):
        identity = self.fake_disk('/dev/test-resume', 'RESUMEQA')
        size = identity['size']
        with tempfile.TemporaryDirectory() as base:
            root = Path(base)
            source, destination = root / 'source.raw', root / 'interrupted'
            with source.open('wb') as stream:
                stream.truncate(size)
            subprocess.run(['sfdisk', '--no-reread', '--no-tell-kernel', str(source)],
                           input=b'label: gpt\nunit: sectors\n\nstart=2048, size=16384, type=linux\n',
                           capture_output=True, check=True)
            with source.open('r+b') as stream:
                for position, token in ((256 * 1024, b'good range'), (512 * 2048, b'previous read error'),
                                        (512 * 4096, b'not yet attempted')):
                    stream.seek(position)
                    stream.write(token)
            prefix = 1024 * 1024
            destination.mkdir(mode=0o700)
            with source.open('rb') as origin, (destination / images.RAW).open('wb') as partial:
                partial.write(origin.read(prefix))
                partial.truncate(size)
            (destination / images.MAP).write_text(f'0x{prefix:08X} ? 1\n'
                f'0x00000000 0x{prefix:08X} +\n0x{prefix:08X} 0x00000200 -\n'
                f'0x{prefix + 512:08X} 0x{size - prefix - 512:08X} ?\n', encoding='ascii')
            with images.image_folder(destination, control=True) as folder:
                images.save_manifest(folder, {'schema': 1, 'source': identity, 'complete': False})
                self.assertEqual(images.map_status(folder, size), {'rescued': prefix, 'bad': 512, 'pending': size - prefix - 512})

            @contextmanager
            def held_fixture(_, write):
                self.assertFalse(write)
                with source.open('rb') as stream:
                    yield stream.fileno()

            with (patch.object(images, 'disk_for', return_value=identity),
                  patch.object(images, 'held_disk', side_effect=held_fixture),
                  patch.object(images, 'tools', side_effect=shutil.which)):
                resumed = images.capture(identity['path'], destination, resume=True, retry=True)
            self.assertTrue(resumed['complete'])
            self.assertEqual(resumed['map'], {'rescued': size, 'bad': 0, 'pending': 0})
            self.assertEqual(resumed['sha256'], hashlib.sha256(source.read_bytes()).hexdigest())


if __name__ == '__main__':
    unittest.main(verbosity=2)
