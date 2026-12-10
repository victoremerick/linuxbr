#!/usr/bin/python3
"""Acceptance checks for the local-file Explorer workflows."""
from datetime import datetime
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile


PROJECT = Path(__file__).resolve().parents[1]
PACKAGE = PROJECT / 'packages/linuxbr-system/files/usr'
sys.path.insert(0, str(PACKAGE / 'lib/linuxbr-system'))

import explorer_archive as archives
import explorer_documents as documents
import explorer_integrity as integrity
import explorer_shortcuts as shortcuts
import explorer_trash as trash
from file_workflows_backend import State
import storage_cleanup


class ExplorerWorkflows(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)

    def directory(self, name):
        path = self.root / name
        path.mkdir(parents=True)
        return path

    def test_111_only_identical_content_and_manual_retention(self):
        items = self.directory('originais')
        a, b, c, link = [items / name for name in ('a.txt', 'b.txt', 'c.txt', 'link.txt')]
        for path, content in [(a, b'igual'), (b, b'igual'), (c, b'outra')]:
            path.write_bytes(content)
        link.hardlink_to(a)
        groups = integrity.duplicates(items)
        self.assertEqual(len(groups), 1)
        first, second = groups[0].paths
        self.assertEqual(second, b)
        with patch.object(integrity.subprocess, 'run') as trash_call:
            with self.assertRaisesRegex(ValueError, 'Conserve'):
                integrity.trash_duplicates(groups, (first, second))
            trash_call.assert_not_called()
        with patch.dict(os.environ, {'XDG_DATA_HOME': str(self.directory('dados'))}):
            self.assertEqual(integrity.trash_duplicates(groups, (second,)), 1)
        self.assertFalse(second.exists())
        self.assertEqual(first.read_bytes(), b'igual')
        self.assertEqual(c.read_bytes(), b'outra')

    def test_112_manifest_integrity_three_states_and_refusal_to_escape(self):
        first, second = self.directory('primeira'), self.directory('segunda')
        (first / 'ítem 1.txt').write_text('inteiro')
        (first / 'alterado').write_bytes(b'1')
        (first / 'pasta').mkdir()
        (first / 'pasta' / 'sumiu').write_bytes(b'y')
        (second / 'ítem 1.txt').write_text('inteiro')
        (second / 'alterado').write_bytes(b'2')
        manifest = self.root / 'manifesto.json'
        self.assertEqual(integrity.create_manifest(first, [first / 'pasta', first / 'ítem 1.txt', first / 'alterado'], manifest), 3)
        self.assertEqual(dict(integrity.verify_manifest(second, manifest)), {
            'ítem 1.txt': 'Íntegro', 'alterado': 'Alterado', 'pasta/sumiu': 'Ausente'})
        (second / 'pasta').symlink_to(first / 'pasta', target_is_directory=True)
        self.assertEqual(dict(integrity.verify_manifest(second, manifest))['pasta/sumiu'], 'Não foi possível conferir')
        rows = json.loads(manifest.read_text())
        rows['files'][0]['path'] = '../externo'
        manifest.write_text(json.dumps(rows))
        with self.assertRaises(ValueError):
            integrity.verify_manifest(second, manifest)

    def trash_item(self, root, name, date, size):
        (root / 'files').mkdir(exist_ok=True, parents=True)
        (root / 'info').mkdir(exist_ok=True)
        (root / 'files' / name).write_bytes(b'a' * size)
        (root / 'info' / f'{name}.trashinfo').write_text(f'[Trash Info]\nPath=pasta/{name}\nDeletionDate={date}\n')

    def test_113_trash_retention_separate_volume_and_stale_previews(self):
        first, second = self.directory('volumeA'), self.directory('volumeB')
        folder_a, folder_b = [path / f'.Trash-{os.geteuid()}' for path in (first, second)]
        self.trash_item(folder_a, 'antigo', '2026-01-01T01:02:03', 1024)
        self.trash_item(folder_a, 'grande', '2026-09-09T01:02:03', 2 * 1024 ** 2)
        self.trash_item(folder_b, 'outro', '2025-01-01T01:02:03', 1024)
        (folder_a / 'files' / 'sem-metadados').touch()
        prefs = trash.Retention(State(self.directory('preferencias')))
        prefs.save(folder_a, 90, 1)
        prefs.save(folder_b, 365, 10)
        self.assertEqual(prefs.load(folder_b)['days'], 365)
        now = datetime(2026, 10, 1)
        with patch.object(integrity, 'mount_folders', return_value={first, second}):
            self.assertEqual(storage_cleanup.trash_volumes()[folder_a], first)
            rows, skipped, plan = trash.review_retention(folder_a, 90, 1, now)
            self.assertEqual([(item.name, item.reason) for item in rows], [('antigo', 'Limite de idade'), ('grande', 'Limite de espaço')])
            self.assertEqual(skipped, 1)
            (folder_a / 'files' / 'antigo').write_bytes(b'mudou')
            with self.assertRaisesRegex(ValueError, 'mudou'):
                trash.clean_retention(folder_a, 90, 1, plan, rows, now)
            rows, _, plan = trash.review_retention(folder_a, 90, 1, now)
            result = trash.clean_retention(folder_a, 90, 1, plan, rows[:1], now)
        self.assertEqual(result['errors'], [])
        self.assertFalse((folder_a / 'files' / 'antigo').exists())
        self.assertFalse((folder_a / 'info' / 'antigo.trashinfo').exists())
        self.assertTrue((folder_a / 'files' / 'grande').exists())
        self.assertTrue((folder_b / 'files' / 'outro').exists())
        self.assertTrue((folder_a / 'files' / 'sem-metadados').exists())

    def test_114_archive_reports_blocked_paths_and_extracts_atomically(self):
        unsafe = self.root / 'bloqueado.zip'
        with zipfile.ZipFile(unsafe, 'w') as archive:
            archive.writestr('../fora', b'dados')
            archive.writestr('colisao', b'arquivo')
            archive.writestr('colisao/filho', b'dados')
        destination = self.root / 'saida'
        review = archives.inspect_archive(unsafe, destination)
        self.assertFalse(review.ready)
        self.assertEqual(sum(bool(item.problem) for item in review.members), 2)
        with self.assertRaises(ValueError):
            archives.extract_archive(unsafe, review)
        self.assertFalse(destination.exists())
        self.assertFalse((self.root / 'fora').exists())
        good = self.root / 'integro.zip'
        with zipfile.ZipFile(good, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('./pasta/', b'')
            archive.writestr('./pasta/um.txt', b'documento')
        review = archives.inspect_archive(good, destination)
        self.assertTrue(review.ready)
        self.assertEqual(review.size, 9)
        self.assertEqual(archives.extract_archive(good, review), destination)
        self.assertEqual((destination / 'pasta/um.txt').read_bytes(), b'documento')
        self.assertTrue(archives.inspect_archive(good, destination).destination_exists)
        with self.assertRaises(ValueError):
            archives.extract_archive(good, review)

    def test_114_tar_relative_items_and_symbolic_link(self):
        path = self.root / 'origem.tar.gz'
        with tarfile.open(path, 'w:gz') as archive:
            entry = tarfile.TarInfo('./arquivo')
            entry.size = 3
            archive.addfile(entry, io.BytesIO(b'abc'))
        target = self.root / 'destino-tar'
        archives.extract_archive(path, archives.inspect_archive(path, target))
        self.assertEqual((target / 'arquivo').read_bytes(), b'abc')
        with tarfile.open(path, 'w:gz') as archive:
            entry = tarfile.TarInfo('link')
            entry.type = tarfile.SYMTYPE
            entry.linkname = '../fora'
            archive.addfile(entry)
        self.assertFalse(archives.inspect_archive(path, self.root / 'outro').ready)

    def test_115_split_rejoin_and_refuse_a_changed_part(self):
        original = self.root / 'filme.bin'
        content = bytes(range(251)) * 23_001
        original.write_bytes(content)
        parts = self.root / 'partes'
        self.assertEqual(integrity.split_file(original, parts, 1024 ** 2), 6)
        self.assertEqual(max(path.stat().st_size for path in parts.glob('parte-*')), 1024 ** 2)
        manifest = parts / 'partes.linuxbr.json'
        output = self.root / 'restaurado.bin'
        self.assertEqual(integrity.join_file(manifest, output), sha256(content).hexdigest())
        self.assertEqual(output.read_bytes(), original.read_bytes())
        broken = parts / 'parte-00002'
        broken.write_bytes(b'x' * broken.stat().st_size)
        with self.assertRaisesRegex(ValueError, 'integridade'):
            integrity.join_file(manifest, self.root / 'alterado')
        self.assertFalse((self.root / 'alterado').exists())

    def test_116_camera_uses_capture_date_and_keeps_originals(self):
        from PIL import Image
        source, destination = self.directory('cartao/DCIM'), self.directory('Imagens')
        first, duplicate = source / 'foto-janeiro.jpg', source / 'foto-igual.jpg'
        image = Image.new('RGB', (40, 30), (80, 90, 150))
        exif = image.getexif()
        exif[36867] = '2026:01:07 12:13:14'
        image.save(first, exif=exif)
        shutil.copyfile(first, duplicate)
        original_hash = integrity.checksum(first)[1]
        plan = documents.camera_plan(source, destination)
        self.assertEqual({item.status for item in plan}, {'Copiar', 'Cópia na seleção'})
        self.assertTrue(all(item.date == '2026/01/07' and item.origin == 'Captura' for item in plan))
        self.assertEqual(documents.import_camera(source, destination, plan), (1, []))
        self.assertEqual(integrity.checksum(plan[0].destination)[1], original_hash)
        self.assertEqual(integrity.checksum(first)[1], original_hash)
        self.assertTrue(duplicate.exists())
        self.assertTrue(all(item.status == 'Já importado' for item in documents.camera_plan(source, destination)))

    @unittest.skipUnless(shutil.which('exiftool'), 'ExifTool não instalado')
    def test_117_image_copy_removes_author_but_keeps_location(self):
        from PIL import Image
        original = self.root / 'entrada.jpg'
        image = Image.new('RGB', (40, 30), (80, 90, 150))
        image.save(original)
        subprocess.run(['exiftool', '-overwrite_original', '-Artist=Autoria de teste', '-GPSLatitude=23',
            '-GPSLatitudeRef=S', '-GPSLongitude=46', '-GPSLongitudeRef=W', str(original)],
            check=True, capture_output=True)
        before = documents.inspect_metadata(original)
        self.assertIn('Autoria de teste', before['author'].values())
        self.assertTrue(before['local'])
        original_hash = integrity.checksum(original)[1]
        output = self.root / 'copia.jpg'
        documents.write_metadata_copy(original, output, ['author'])
        after = documents.inspect_metadata(output)
        self.assertEqual(after['author'], {})
        self.assertEqual(after['local'], before['local'])
        self.assertEqual(integrity.checksum(original)[1], original_hash)
        self.assertEqual(Image.open(output).tobytes(), Image.open(original).tobytes())

    def test_117_pdf_rewrite_removes_both_author_locations(self):
        try:
            import pikepdf
        except ImportError:
            self.skipTest('pikepdf não instalado')
        original, output = self.root / 'entrada.pdf', self.root / 'copia.pdf'
        with pikepdf.new() as pdf:
            pdf.add_blank_page()
            with pdf.open_metadata(set_pikepdf_as_editor=False) as metadata:
                metadata['dc:creator'] = ['Identidade de teste']
                metadata['xmp:CreatorTool'] = 'Scanner de teste'
            pdf.save(original)
        before = documents.inspect_metadata(original)
        self.assertIn('/Author', before['author'])
        self.assertTrue(any('Identidade de teste' in value for value in before['author'].values()))
        documents.write_metadata_copy(original, output, ['author'])
        after = documents.inspect_metadata(output)
        self.assertEqual(after['author'], {})
        self.assertEqual(after['history'], before['history'])
        self.assertNotIn(b'Identidade de teste', output.read_bytes())
        with pikepdf.open(output) as pdf:
            self.assertEqual(len(pdf.pages), 1)

    def test_118_space_accounts_for_mount_and_shared_inode(self):
        root = self.directory('origem')
        local, nested = self.directory('origem/local'), self.directory('origem/montagem')
        (local / 'arquivo').write_bytes(os.urandom(6000))
        (local / 'atalho').hardlink_to(local / 'arquivo')
        (nested / 'arquivo').write_bytes(os.urandom(9000))
        with patch.object(integrity, 'mount_folders', return_value={nested}):
            rows, errors = integrity.folder_space(root, True)
            self.assertEqual(errors, 0)
            self.assertEqual(rows, [('local', (local / 'arquivo').stat().st_blocks * 512, 1)])
            combined, _ = integrity.folder_space(root, False)
            self.assertEqual({row[0] for row in combined}, {'local', 'montagem'})

    @unittest.skipUnless(all(shutil.which(program) for program in ('ocrmypdf', 'tesseract', 'pdftotext', 'img2pdf')), 'OCR local não instalado')
    def test_119_portuguese_text_layer_and_original_visible_page(self):
        from PIL import Image, ImageDraw, ImageFont
        image = Image.new('L', (2480, 3508), 255)
        font = ImageFont.truetype('/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', 96)
        draw = ImageDraw.Draw(image)
        draw.text((140, 190), 'Relatório de manutenção', fill=0, font=font)
        draw.text((140, 345), 'Português e documentação', fill=0, font=font)
        source = self.root / 'digitalizacao.png'
        image.save(source, dpi=(300, 300))
        original = integrity.checksum(source)[1]
        output = self.root / 'pesquisavel.pdf'
        documents.searchable_pdf([source], output)
        extracted = subprocess.check_output(['pdftotext', str(output), '-'], text=True)
        self.assertIn('Relatório de manutenção', extracted)
        self.assertIn('Português e documentação', extracted)
        subprocess.run(['pdfimages', '-png', str(output), str(self.root / 'camada')], check=True, capture_output=True)
        restored = Image.open(self.root / 'camada-000.png').convert('L')
        self.assertEqual(restored.size, image.size)
        self.assertEqual(restored.tobytes(), image.tobytes())
        self.assertEqual(integrity.checksum(source)[1], original)

    def test_120_shortcut_review_ambiguity_and_preserve_details(self):
        folder, target = self.directory('atalhos'), self.directory('novo')
        unique, another = target / 'Meu arquivo.txt', target / 'outros' / 'Meu arquivo.txt'
        another.parent.mkdir()
        unique.write_text('bem-vindo')
        another.write_text('alternativa')
        link = folder / 'atalho.desktop'
        link.write_text('[Desktop Entry]\nType=Link\nName=Nome preservado\nURL=file:///antiga/Meu%20arquivo.txt\nIcon=folder\n')
        s_link = folder / 'simbolico'
        s_link.symlink_to('../antigo/Meu arquivo.txt')
        matches = {item.shortcut.path: item for item in shortcuts.plan_shortcuts(folder, target)}
        self.assertEqual(set(matches[link].candidates), {unique, another})
        self.assertTrue(link.read_text().endswith('Icon=folder\n'))
        shortcuts.repair_shortcut(matches[link], another)
        self.assertIn(f'URL={another.as_uri()}', link.read_text())
        self.assertIn('Name=Nome preservado', link.read_text())
        self.assertTrue(link.read_text().endswith('Icon=folder\n'))
        shortcuts.repair_shortcut(matches[s_link], unique)
        self.assertEqual(s_link.resolve(), unique)
        with self.assertRaises(ValueError):
            shortcuts.repair_shortcut(matches[s_link], unique)


if __name__ == '__main__':
    unittest.main(verbosity=2)
