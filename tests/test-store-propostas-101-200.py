#!/usr/bin/env python3
"""Regression checks for the Loja's catalog, local activity and library."""
import gzip
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
from urllib.parse import parse_qs, urlsplit
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
FILES = Path(__file__).resolve().parents[1] / 'packages/linuxbr-system/files'
DATA = FILES / 'usr/share/linuxbr/store'
sys.path.insert(0, str(FILES / 'usr/lib/linuxbr-system'))

from PyQt6.QtWidgets import QApplication
import catalog_sources
import store_appimages
import store_backend
import store_browse
import store_conditions
import store_discovery
import store_frontend
import store_links
import store_migration
import store_offline
import webapps_backend


APP = QApplication.instance() or QApplication([])


def write_catalog(path, rows):
    path.write_bytes(gzip.compress(json.dumps(rows).encode(), mtime=0))


def reset_index():
    store_discovery.index.cache_clear()
    store_discovery.search.cache_clear()
    store_discovery.rows.cache_clear()


class LojaTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.index = self.root / 'discovery.json.gz'
        self.rows = [['linux', 'Debian', f'cliente-alfa-{index:03d}', f'Cliente Alfa {index:03d}', 'Utility',
                      f'https://packages.debian.org/trixie/cliente-alfa-{index:03d}'] for index in range(65)]
        self.rows.extend([
            ['windows', 'Scoop', 'main.cliente-alfa', 'Cliente Alfa Windows', 'Utility', 'https://scoop.sh/'],
            ['linux', 'Flathub', 'com.example.Alfa', 'Cliente Alfa Flatpak', 'Utility', 'https://flathub.org/'],
            ['linux', 'Debian', 'cliente-alfa-games', 'Cliente Alfa Games', 'Game', 'https://packages.debian.org/'],
        ])
        write_catalog(self.index, self.rows)
        for mocked in (patch.object(store_discovery, 'CATALOG', self.index),
                       patch.object(store_backend, 'CATALOG', DATA / 'catalog.json'),
                       patch.object(store_conditions, 'DATA', DATA / 'conditions.json'),
                       patch.object(webapps_backend, 'CATALOG', FILES / 'usr/share/linuxbr/webapps/catalog.json'),
                       patch.object(catalog_sources, 'entries', return_value=[]),
                       patch('webapp_icons.request_refresh'),
                       patch.object(store_frontend.Window, 'query_optional_inventory'),
                       patch.dict(os.environ, {'XDG_CONFIG_HOME': str(self.root), 'XDG_DATA_HOME': str(self.root),
                                               'XDG_STATE_HOME': str(self.root)})):
            mocked.start()
            self.addCleanup(mocked.stop)
        reset_index()
        store_conditions.documents.cache_clear()
        self.addCleanup(reset_index)
        self.addCleanup(store_conditions.documents.cache_clear)

    def window(self, mime=''):
        window = store_frontend.Window(mime)
        window.resize(1280, 768)
        window.show()

        def cleanup():
            for job in window.queries.copy():
                job.wait(3000)
            APP.processEvents()
            window.close()

        self.addCleanup(cleanup)
        APP.processEvents()
        return window

    def test_page_count_combined_filters_and_previous_position(self):
        window = self.window()
        window.navigation.setCurrentItem(window.links['discovery:' + store_discovery.CATEGORY])
        window.query.setText('cliente alfa')
        window.kind.setCurrentIndex(window.kind.findData('linux'))
        window.package_format.setCurrentIndex(window.package_format.findData('DEB'))
        window.category.setCurrentIndex(window.category.findData('Utilitários'))
        self.assertEqual(window.count.text(), '65 resultados')
        self.assertEqual(window.results.count(), 24)
        self.assertEqual(window.page_number.text(), 'Página 1 de 3')
        window.page_next.click()
        window.results.setCurrentRow(9)
        selected = window.selected()['id']
        window.navigation.setCurrentItem(window.links['preferences:'])
        window.navigation.setCurrentItem(window.links['discovery:' + store_discovery.CATEGORY])
        window.category.setCurrentIndex(window.category.findData('Utilitários'))
        self.assertEqual(window.page_number.text(), 'Página 2 de 3')
        self.assertEqual(window.selected()['id'], selected)
        window.page_next.click()
        self.assertEqual(window.results.count(), 17)
        self.assertFalse(window.page_next.isEnabled())

    def test_local_activity_and_new_results(self):
        store = store_browse.PrivateActivity(self.root / 'activity.json')
        item = {'id': 'test', 'name': 'Ferramenta'}
        store.wish(item, 'Snap', False, set())
        self.assertEqual(store.alerts(lambda *_: {'Snap'}), [])
        store.wish(item, 'Snap', True, set())
        self.assertEqual(store.alerts(lambda *_: {'Snap'}), [('Ferramenta', 'Snap')])
        self.assertEqual(store.alerts(lambda *_: {'Snap'}), [])
        self.assertEqual(stat.S_IMODE(store.path.stat().st_mode), 0o600)
        context = ('discovery', 'cliente alfa', 'linux', 'DEB', 'Utilitários')
        window = self.window()
        original = store_browse.result_ids(*window.snapshot(context))
        store.save_search('Cliente Alfa', context, original)
        expansion = self.index.with_name('discovery-expansion.json.gz')
        new = ['linux', 'Debian', 'cliente-alfa-novo', 'Cliente Alfa Novo', 'Utility', 'https://packages.debian.org/']
        write_catalog(expansion, [new])
        reset_index()
        actual = store_browse.result_ids(*window.snapshot(context))
        self.assertEqual(set(actual) - set(store.read()['searches']['Cliente Alfa']['seen']),
                         {'discovery:Debian:cliente-alfa-novo'})
        store.mark_seen('Cliente Alfa', actual)
        self.assertEqual(set(actual), set(store.read()['searches']['Cliente Alfa']['seen']))

    def test_discovery_link_selects_exact_item_on_later_page(self):
        duplicates = [[*row[:3], 'Cliente Alfa', *row[4:]] for row in self.rows[:65]]
        write_catalog(self.index, duplicates)
        reset_index()
        selected = store_discovery.index()[42]
        link = 'linuxbr-store://app/linuxbr-discovery/' + store_discovery.link_key(selected)
        resolved = store_links.find_entry([], *store_links.parse_link(link))
        self.assertEqual(resolved['discovery_id'], selected[2])
        window = self.window()
        store_frontend.open_store_link(window, link)
        self.assertEqual(window.result_page, 1)
        self.assertEqual(window.selected()['discovery_id'], selected[2])
        self.assertIsNone(store_links.find_entry([], 'linuxbr-discovery', '0' * 64))

    def test_mime_never_uses_configured_sources(self):
        with patch('store_repository.search') as external:
            window = self.window('application/pdf')
            self.assertEqual(window.results.count(), 1)
            self.assertEqual(window.selected()['id'], 'okular')
            self.assertIn('application/pdf', window.hero.text())
            window.start_repository_search()
            external.assert_not_called()

    def test_wishlist_retains_unavailable_web_item(self):
        window = self.window()
        entry = {'id': 'discovery:Site do serviço:example.org', 'name': 'Ficha removida', 'kind': 'web'}
        window.activity.wish(entry, 'Web', True, set())
        window.navigation.setCurrentItem(window.links['wishlist:'])
        self.assertEqual(window.selected()['name'], 'Ficha removida')
        self.assertTrue(window.selected()['missing_wish'])
        self.assertTrue(window.primary.isHidden())
        self.assertTrue(window.correct_record.isHidden())
        self.assertEqual(window.wish.text(), 'Editar na lista de desejos…')

    def test_license_billing_and_correction_target(self):
        rows = store_conditions.changes({'id': 'vault.bitwarden.com'})
        self.assertEqual(rows[0]['display_date'], '21/01/2026')
        self.assertEqual(rows[0]['publisher'], 'Bitwarden')
        self.assertFalse(store_conditions.changes({'id': 'fake-bitwarden'}))
        window = self.window('application/pdf')
        with patch.object(store_frontend.QDesktopServices, 'openUrl', return_value=True) as open_url:
            window.suggest_correction()
            target = urlsplit(open_url.call_args.args[0].toString())
            query = parse_qs(target.query)
            self.assertEqual(target.hostname, 'linuxbr.homedeveloper.com.br')
            self.assertEqual(query['app'], ['okular'])
            self.assertEqual(query['kind'], ['linux'])
            self.assertNotIn('arquivo', query)

    def test_appimage_registry_replacement_and_tamper(self):
        lib = store_appimages.AppImages(store_browse.PrivateActivity(self.root / 'activity.json'), self.root / 'shortcuts')
        first = self.root / 'Primeiro.AppImage'
        first.write_bytes(b'\x7fELF\x02\x01\x01\x00AI\x02original')
        second = self.root / 'Segundo.AppImage'
        second.write_bytes(b'\x7fELF\x02\x01\x01\x00AI\x02nova-copia')
        identifier = lib.register(first, 'Aplicativo de exemplo', '1.0', 'Origem conferida pela pessoa')
        self.assertTrue(lib.shortcut(identifier).is_file())
        self.assertEqual(lib.entries()[0]['appimage_version'], '1.0')
        lib.register(second, 'Aplicativo de exemplo', '2.0', key=identifier)
        self.assertIn(str(second), lib.entries()[0]['note'])
        self.assertTrue(first.is_file())
        second.write_bytes(second.read_bytes() + b'tamper')
        with self.assertRaisesRegex(ValueError, 'O arquivo mudou'):
            lib.launch(identifier)
        lib.forget(identifier)
        self.assertFalse(lib.shortcut(identifier).exists())
        self.assertTrue(second.is_file())

    def test_vlc_copy_preview_backup_and_changed_target(self):
        source = self.root / 'nativo/vlcrc'
        target = self.root / 'flatpak/vlcrc'
        for path in (source, target):
            path.parent.mkdir()
        source.write_text('fullscreen=1\nsub-language=pt-BR,en\nhttp-password=um-segredo\n', encoding='utf-8')
        target.write_text('fullscreen=0\n# original\n', encoding='utf-8')
        review = store_migration.preview(source, target)
        self.assertEqual(set(review.changes), {'fullscreen', 'sub-language'})
        target.write_text('fullscreen=0\n# alterado depois da prévia\n', encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'prévia'):
            store_migration.apply(review)
        backup = store_migration.apply(store_migration.preview(source, target))
        self.assertIn('# alterado', backup.read_text())
        self.assertIn('sub-language=pt-BR,en', target.read_text())
        self.assertNotIn('segredo', target.read_text())
        self.assertIn('segredo', source.read_text())

    def test_offline_catalog_rejects_other_architecture(self):
        bundle = self.root / 'kit'
        bundle.mkdir()
        (bundle / 'manifesto.json').write_text(json.dumps({'schema': 1, 'architecture': 'example'}))
        with self.assertRaisesRegex(ValueError, 'incompatível'):
            store_offline.verify(bundle)
        with self.assertRaisesRegex(ValueError, 'nomes válidos'):
            store_offline.names(['--config=/tmp/arg'])


if __name__ == '__main__':
    unittest.main()
