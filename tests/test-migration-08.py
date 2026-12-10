#!/usr/bin/python3
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'packages/linuxbr-system/files/usr/lib/linuxbr-system'))
from migration_backend import prepare, save_report, transfer
import migration_backend as migration
from unittest.mock import Mock, patch


class ImportFiles(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name); self.source = self.base/'Documentos do Windows'; self.source.mkdir()
        self.destination = self.base/'Destino'; self.destination.mkdir()
        self.file = self.source/'ação e açúcar.txt'; self.file.write_bytes('conteúdo brasileiro\n'.encode())

    def plan(self): return prepare([self.source], self.destination)

    def test_copies_unicode_verifies_bytes_preserves_origin_and_empty_folders(self):
        (self.source/'Vazia').mkdir()
        before = self.file.read_bytes(); stamp = self.file.stat().st_mtime_ns
        report = transfer(self.plan())
        self.assertEqual(report['status'], 'completed'); self.assertEqual(len(report['copied']), 1)
        target = self.destination/self.source.name/self.file.name
        self.assertEqual(target.read_bytes(), before); self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(target.stat().st_mtime_ns, stamp)
        self.assertEqual(report['copied'][0]['sha256'], hashlib.sha256(before).hexdigest())
        self.assertTrue((self.destination/self.source.name/'Vazia').is_dir())
        saved = Path(save_report(report, self.destination)); self.assertEqual(saved.stat().st_mode & 0o777, 0o600)
        self.assertEqual(json.loads(saved.read_text())['status'], 'completed')

    def test_conflict_policies_keep_skip_and_replace(self):
        first = transfer(self.plan()); self.assertEqual(first['status'], 'completed')
        self.file.write_text('nova versão')
        plan = self.plan()
        self.assertEqual(plan['sources'][0]['conflicts'], 1)
        skipped = transfer(self.plan(), 'skip'); self.assertEqual(len(skipped['skipped']), 1)
        old = self.destination/self.source.name/self.file.name
        self.assertNotEqual(old.read_text(), self.file.read_text())
        kept = transfer(self.plan(), 'keep'); self.assertEqual(len(kept['copied']), 1)
        self.assertIn('(2)', kept['copied'][0]['path'])
        replaced = transfer(self.plan(), 'replace'); self.assertEqual(len(replaced['copied']), 1)
        self.assertEqual(old.read_text(), self.file.read_text())
        previous = replaced['copied'][0]['previous_copy']
        self.assertIsNotNone(previous)
        self.assertNotEqual((self.destination/previous).read_text(), self.file.read_text())

    def test_rejects_overlapping_roots_and_duplicate_sources(self):
        for target in (self.source, self.source/'Dentro'):
            target.mkdir(exist_ok=True)
            with self.assertRaises(ValueError): prepare([self.source], target)
        with self.assertRaises(ValueError): prepare([self.source, self.source], self.destination)

    def test_cloud_placeholders_are_reported_without_opening_their_contents(self):
        placeholder = self.source / 'Somente on-line.docx'
        online_directory = self.source / 'Pasta on-line'
        placeholder.write_text('marcador')
        online_directory.mkdir()
        (online_directory / 'não enumerar.txt').write_text('conteúdo não disponível')
        def ntfs_attributes(path, attribute, **_):
            if not isinstance(path, int) and Path(path).name == placeholder.name:
                if attribute == 'system.ntfs_reparse_data':
                    return (0x9000201A).to_bytes(4, 'little')
                return (0x00400400).to_bytes(4, 'big')
            if not isinstance(path, int) and Path(path).name == online_directory.name:
                return (0x00001000).to_bytes(4, 'big')
            return (0x00000400 if not isinstance(path, int) else 0).to_bytes(4, 'big')
        with patch.object(migration.os, 'getxattr', side_effect=ntfs_attributes):
            plan = self.plan()
            self.assertEqual(len(plan['files']), 1)
            self.assertEqual(plan['files'][0]['parts'], [self.file.name])
            self.assertEqual({item['path']: item['status'] for item in plan['cloud_only']},
                             {placeholder.name: 'cloud', online_directory.name: 'offline'})
            report = transfer(plan)
        self.assertEqual(report['status'], 'partial')
        self.assertEqual(len(report['online_files_pending']), 2)
        self.assertEqual([path.name for path in (self.destination / self.source.name).iterdir()], [self.file.name])

    def test_windows_associations_map_only_document_types_and_revalidate_before_change(self):
        try:
            import migration_associations as associations
        except ImportError:
            self.skipTest('GObject indisponível no ambiente de ensaio')
        source = self.base / 'AppAssoc.xml'
        source.write_text('<?xml version="1.0" encoding="UTF-16"?><DefaultAssociations>'
                          '<Association Identifier=".jpeg" ApplicationName="Fotos"/>'
                          '<Association Identifier=".jpg" ApplicationName="Fotos"/>'
                          '<Association Identifier=".exe" ApplicationName="Executável"/>'
                          '<Association Identifier="https" ApplicationName="Navegador"/>'
                          '</DefaultAssociations>', encoding='utf-16')
        mapped = associations.dism_rows(source)
        self.assertEqual(mapped, {'image/jpeg': {'extensions': ['.jpeg', '.jpg'], 'windows': ['Fotos']}})
        handler = Mock()
        handler.get_display_name.return_value = 'Fotos'
        handler.set_as_default_for_type.return_value = True
        with patch.object(associations, 'handlers', return_value={'fotos.desktop': handler}), \
                patch.object(associations, 'current_default', side_effect=[('outro.desktop', 'Outro'),
                    ('alterado.desktop', 'Mudou'), ('outro.desktop', 'Outro'), ('fotos.desktop', 'Fotos')]):
            record, = associations.review(source)
            self.assertEqual(record['preferred'], 'fotos.desktop')
            change = ('image/jpeg', 'fotos.desktop', 'outro.desktop')
            self.assertIn('mudou', associations.apply_choices([change])[1][0][1])
            handler.set_as_default_for_type.assert_not_called()
            self.assertEqual(associations.apply_choices([change]), (['image/jpeg'], []))
        source.write_text('<!DOCTYPE DefaultAssociations><DefaultAssociations/>')
        with self.assertRaisesRegex(ValueError, 'Declarações adicionais'):
            associations.dism_rows(source)

    def test_contacts_review_preserves_existing_and_excludes_duplicate_emails(self):
        try:
            import vobject
        except ImportError:
            self.skipTest('vObject indisponível no ambiente de ensaio')
        from migration_collections import merge, review
        existing = self.base / 'existing.vcf'
        incoming = self.base / 'incoming.vcf'
        def vcard(name, email):
            return f'BEGIN:VCARD\r\nVERSION:3.0\r\nFN:{name}\r\nN:{name};;;;\r\nEMAIL:{email}\r\nEND:VCARD\r\n'
        existing.write_bytes(vcard('Pessoa existente', 'pessoa@example.test').encode())
        incoming.write_bytes((vcard('Duplicou', 'PESSOA@example.test')
                              + vcard('Nova pessoa', 'nova@example.test')
                              + vcard('Alternativa', 'nova@example.test')).encode())
        plan = review(incoming, existing)
        self.assertEqual([row['duplicate'] for row in plan['rows']], [True, False, True])
        with self.assertRaisesRegex(ValueError, 'duplicados'):
            merge(plan, [1, 2])
        result = list(vobject.readComponents(merge(plan, [1]).decode()))
        self.assertEqual([card.fn.value for card in result], ['Pessoa existente', 'Nova pessoa'])
        self.assertNotIn(b'Nova pessoa', existing.read_bytes())

    def test_calendar_deduplicates_by_uid_and_preserves_recurrence_overrides(self):
        try:
            from icalendar import Calendar
        except ImportError:
            self.skipTest('iCalendar indisponível no ambiente de ensaio')
        from migration_collections import merge, review
        existing = self.base / 'existing.ics'
        incoming = self.base / 'incoming.ics'
        header = 'BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Ensaio//PT\r\n'
        footer = 'END:VCALENDAR\r\n'
        def event(title, override=''):
            return ('BEGIN:VEVENT\r\nUID:visita@example.test\r\nDTSTART:20261118T100000Z\r\n'
                    f'DTSTAMP:20261117T220000Z\r\nSUMMARY:{title}\r\n{override}END:VEVENT\r\n')
        primary = event('Visita', 'RRULE:FREQ=WEEKLY;COUNT=5\r\n')
        exception = event('Horário revisado', 'RECURRENCE-ID:20261125T100000Z\r\n')
        existing.write_bytes((header + primary + footer).encode())
        incoming.write_bytes((header + primary + exception + footer).encode())
        plan = review(incoming, existing)
        self.assertEqual([row['duplicate'] for row in plan['rows']], [True, False])
        result = Calendar.from_ical(merge(plan, [1]))
        self.assertEqual([str(item['SUMMARY']) for item in result.walk('VEVENT')], ['Visita', 'Horário revisado'])
        self.assertNotIn('Horário revisado'.encode(), existing.read_bytes())

    def test_resume_keeps_verified_files_and_checks_numbered_conflicts(self):
        target = self.destination / self.source.name
        target.mkdir()
        (target / self.file.name).write_text('versão diferente', encoding='utf-8')
        initial = transfer(self.plan(), 'keep')
        copy = self.destination / initial['copied'][0]['path']
        self.assertIn('(2)', copy.name)
        plan = prepare([self.source], self.destination, policy='keep')
        self.assertEqual(plan['required_bytes'], 0)
        resumed = transfer(plan, 'keep')
        self.assertEqual(resumed['copied'], [])
        self.assertEqual(resumed['already_verified'], [initial['copied'][0]['path']])
        self.assertEqual(copy.read_bytes(), self.file.read_bytes())
        self.assertEqual(len(list(target.iterdir())), 2)

    def test_bookmark_export_preserves_web_links_without_active_html(self):
        from migration_bookmarks import browser_file, load_bookmarks
        fixture = self.base / 'bookmarks.html'
        fixture.write_text('<A HREF="https://example.test/?a=1&amp;b=2">Açúcar &lt;b&gt;</A>'
                           '<A HREF="javascript:void(0)">ignorar</A>'
                           '<A HREF="https://user:secret@example.test/">ignorar</A>', encoding='utf-8')
        links = load_bookmarks(fixture)
        self.assertEqual(links, {'https://example.test/?a=1&b=2': 'Açúcar <b>'})
        rendered = browser_file(links)
        self.assertIn('Açúcar &lt;b&gt;', rendered)
        self.assertNotIn('javascript:', rendered)
        self.assertNotIn('secret', rendered)

    def test_browser_profiles_are_read_without_changing_them(self):
        import sqlite3
        from migration_bookmarks import load_bookmark_source
        chromium = self.base/'Bookmarks'
        chromium.write_text(json.dumps({'roots': {'bookmark_bar': {'children': [
            {'type': 'url', 'name': 'Link', 'url': 'https://example.test/'},
            {'type': 'url', 'name': 'Igual', 'url': 'https://example.test/'},
            {'type': 'url', 'name': 'Local', 'url': 'file:///tmp/documento'},
        ]}}}))
        firefox = self.base/'places.sqlite'
        with sqlite3.connect(firefox) as connection:
            connection.executescript(
                "CREATE TABLE moz_places (id INTEGER, url TEXT);"
                "CREATE TABLE moz_bookmarks (id INTEGER, fk INTEGER, title TEXT, type INTEGER);"
                "INSERT INTO moz_places VALUES (1, 'https://example.test/');"
                "INSERT INTO moz_bookmarks VALUES (1, 1, 'Link', 1);")
        before = firefox.read_bytes()
        self.assertEqual(load_bookmark_source(chromium), {'https://example.test/': 'Link'})
        self.assertEqual(load_bookmark_source(firefox), {'https://example.test/': 'Link'})
        self.assertEqual(firefox.read_bytes(), before)

    def test_never_follows_source_links_or_special_files(self):
        outside = self.base/'fora.txt'; outside.write_text('preservado')
        (self.source/'atalho').symlink_to(outside)
        os.mkfifo(self.source/'fila')
        plan = self.plan(); self.assertEqual(len(plan['files']), 1); self.assertEqual(len(plan['skipped']), 2)
        self.assertEqual(transfer(plan)['status'], 'completed'); self.assertEqual(outside.read_text(), 'preservado')

    def test_changed_source_is_reported_without_publishing(self):
        plan = self.plan(); self.file.write_bytes(b'alterado')
        result = transfer(plan); self.assertEqual(result['status'], 'partial'); self.assertEqual(len(result['errors']), 1)
        self.assertFalse((self.destination/self.source.name/self.file.name).exists())

    def test_changed_source_with_restored_timestamp_is_not_missed(self):
        self.file.write_bytes(b'antes'); stamp = self.file.stat()
        plan = self.plan(); self.file.write_bytes(b'novo!'); os.utime(self.file, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
        report = transfer(plan)
        self.assertEqual(report['status'], 'partial'); self.assertEqual(report['copied'], [])

    def test_replacement_captures_concurrent_change_without_overwriting_it(self):
        transfer(self.plan()); target = self.destination/self.source.name/self.file.name
        plan = self.plan(); real = migration.rename_noreplace; changed = False
        def race(source_fd, source_name, target_fd, target_name):
            nonlocal changed
            if source_name == self.file.name and target_name.startswith('.linuxbr-anterior-') and not changed:
                changed = True; stamp = target.stat(); target.write_bytes(b'n' * stamp.st_size)
                os.utime(target, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            return real(source_fd, source_name, target_fd, target_name)
        with patch.object(migration, 'rename_noreplace', side_effect=race): report = transfer(plan, 'replace')
        self.assertTrue(changed); self.assertEqual(report['status'], 'partial')
        self.assertEqual(target.read_bytes(), b'n' * self.file.stat().st_size)

    def test_cancel_after_capturing_destination_restores_the_previous_name(self):
        transfer(self.plan()); target = self.destination/self.source.name/self.file.name; before = target.read_bytes()
        plan = self.plan(); real = migration.rename_noreplace; cancel = threading.Event()
        def intercept(source_fd, source_name, target_fd, target_name):
            result = real(source_fd, source_name, target_fd, target_name)
            if target_name.startswith('.linuxbr-anterior-'): cancel.set()
            return result
        with patch.object(migration, 'rename_noreplace', side_effect=intercept): report = transfer(plan, 'replace', cancel=cancel)
        self.assertEqual(report['status'], 'cancelled'); self.assertEqual(target.read_bytes(), before)
        self.assertEqual(list(target.parent.glob('.linuxbr-anterior-*')), [])

    def test_destination_link_is_not_followed_or_overwritten(self):
        target = self.destination/self.source.name; target.mkdir()
        outside = self.base/'arquivo protegido'; outside.write_text('preservado')
        (target/self.file.name).symlink_to(outside)
        result = transfer(self.plan(), 'replace')
        self.assertEqual(result['status'], 'partial'); self.assertEqual(outside.read_text(), 'preservado')
        self.assertTrue((target/self.file.name).is_symlink())

    def test_replaced_source_parent_cannot_escape_the_held_root(self):
        folder = self.source/'Pasta'; folder.mkdir(); (folder/'outro.txt').write_text('dentro')
        plan = self.plan(); folder.rename(self.source/'Pasta anterior')
        outside = self.base/'Externa'; outside.mkdir(); (outside/'outro.txt').write_text('fora')
        folder.symlink_to(outside, target_is_directory=True)
        result = transfer(plan)
        self.assertEqual(result['status'], 'partial'); self.assertEqual((outside/'outro.txt').read_text(), 'fora')
        self.assertFalse((self.destination/self.source.name/'Pasta'/'outro.txt').exists())

    def test_cancel_mid_file_removes_only_its_temporary_copy(self):
        self.file.write_bytes(b'a' * (3*1024*1024)); plan = self.plan(); cancel = threading.Event()
        result = transfer(plan, cancel=cancel, notify=lambda info: cancel.set())
        self.assertEqual(result['status'], 'cancelled'); self.assertEqual(result['copied'], [])
        self.assertEqual(self.file.stat().st_size, 3*1024*1024)
        self.assertEqual(list(self.destination.rglob('.linuxbr-import-*')), [])
        self.assertFalse((self.destination/self.source.name/self.file.name).exists())

    def test_rejects_missing_space_and_unknown_conflict_policy(self):
        plan = self.plan(); plan['enough_space'] = False
        with self.assertRaises(ValueError): transfer(plan)
        with self.assertRaises(ValueError): transfer(plan, 'inventada')


if __name__ == '__main__': unittest.main()
