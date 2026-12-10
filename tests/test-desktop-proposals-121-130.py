#!/usr/bin/python3
"""Desktop acceptance fixtures with the real Qt widgets and KConfig client."""
from contextlib import contextmanager
from pathlib import Path
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

PROJECT = Path(__file__).resolve().parents[1]
LIB = PROJECT / 'packages/linuxbr-system/files/usr/lib/linuxbr-system'
sys.path.insert(0, str(LIB))

import action
import desktop_agenda as agenda
import desktop_panels as panels
import desktop_presentation as presentation
import desktop_productivity as productivity
import desktop_shortcuts as shortcuts
import desktop_window_rules as rules
from file_workflows_backend import State


APP = QApplication([])


class DesktopFlows(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.state = State(self.root / 'estado')

    def test_121_distinguishes_screens_and_preserves_snapshot_on_disable(self):
        geometry = [0, 0, 1280, 768]
        screen = {'number': 0, 'geometry': geometry}
        bar = {'id': 1, 'screen': 0, 'dedicated': False, 'tasks': [
            {'id': 10, 'type': 'org.kde.plasma.icontasks', 'index': 1,
             'values': {'launchers': ['applications:org.kde.dolphin.desktop']}}]}
        view = panels.match_outputs({'screens': [screen]}, [('HDMI-A-1', tuple(geometry))])
        self.assertEqual(view, [('HDMI-A-1', screen)])
        self.assertEqual(panels.match_outputs({'screens': [screen]}, [('A', tuple(geometry)), ('B', tuple(geometry))])[0][0], '')
        with patch.object(panels, 'shell_script', return_value={'applied': True}) as plasma:
            panels.apply_mode('HDMI-A-1', screen, [bar], 'off', self.state)
            panels.apply_mode('HDMI-A-1', screen, [], 'screen', self.state)
        backup = plasma.call_args.args[0]['backup']
        self.assertEqual(backup[0]['index'], 1)
        self.assertEqual(backup[0]['values']['launchers'], ['applications:org.kde.dolphin.desktop'])

    def test_122_quicklist_deleting_entry_preserves_local_file(self):
        first = self.root / 'documento com espaço.txt'
        first.write_text('dados de teste')
        folder = self.root / 'Documentos'
        folder.mkdir()
        item = productivity.QuickList('org.kde.kate.desktop', self.state)
        item.add([first, folder, first])
        self.assertEqual(len(item.items()), 2)
        label = item.json_items()[1]
        self.assertNotIn(str(self.root), str(item.json_items()))
        key = next(key for key, path in item.items().items() if path == str(first))
        self.assertEqual(action.action_from_url(f'linuxbr-action:///quick-list/org.kde.kate.desktop/{key}'),
                         f'quick-list/org.kde.kate.desktop/{key}')
        item.remove(key)
        self.assertTrue(first.exists())
        self.assertEqual(len(item.items()), 1)
        self.assertIn('id', label)
        with self.assertRaises(ValueError):
            action.action_from_url('linuxbr-action:///quick-list/../script.desktop')

    def test_124_refuses_conflicts_then_changes_and_resets_only_target(self):
        first = ('kwin', 'id1', 'Janelas', 'Trocar janela')
        second = ('dolphin', 'id2', 'Explorador', 'Abrir pasta')
        effective = {first: ((202,), (404,)), second: ((203,),)}
        defaults = {first: ((404,),), second: ((203,),)}
        api = Mock()
        api.allMainComponents.return_value = [('kwin', '', 'Janelas', ''), ('dolphin', '', 'Explorador', '')]
        api.allActionsForComponent.side_effect = lambda group, **_: [first] if group[0] == 'kwin' else [second]
        api.shortcutKeys.side_effect = lambda identity, **_: [(list(item),) for item in effective[tuple(identity)]]
        api.defaultShortcutKeys.side_effect = lambda identity, **_: [(list(item),) for item in defaults[tuple(identity)]]
        api.globalShortcutAvailable.return_value = True
        api.setForeignShortcutKeys.side_effect = lambda identity, values, **_: effective.update({tuple(identity): shortcuts.from_wire(values)})
        registry = shortcuts.Registry(api)
        current = lambda: next(item for item in registry.actions() if item.identity == first)
        with self.assertRaisesRegex(ValueError, 'Abrir pasta'):
            registry.change(current(), ((203,),))
        api.setForeignShortcutKeys.assert_not_called()
        self.assertEqual(registry.change(current(), ((405,), (404,))), ((405,), (404,)))
        self.assertEqual(effective[second], ((203,),))
        self.assertEqual(registry.change(current(), current().defaults), ((404,),))
        self.assertTrue(shortcuts.matches((203,), (202, 203, 404)))

    def test_127_staged_native_rule_and_reversal_preserve_legacy_entries(self):
        path = self.root / 'kwinrulesrc'
        path.write_text('[General]\ncount=1\n\n[1]\nDescription=Regra existente\nwmclass=outro\n')
        reload = Mock()
        backend = rules.WindowRules(self.state, path, reload)
        desired = {'class': 'org.kde.Kate', 'title': 'Esboço', 'above': True, 'width': 800,
                   'height': 600, 'focus': 'prevent'}
        identifier = backend.change(None, desired)
        self.assertEqual(rules.order(path), ['1', identifier])
        self.assertEqual(rules.configure(path, identifier, 'minsize'), '800,600')
        self.assertEqual(rules.configure(path, identifier, 'fsplevel'), '3')
        self.assertEqual(rules.configure(path, identifier, 'aboverule'), '2')
        self.assertEqual(rules.configure(path, identifier, 'title'), 'Esboço')
        self.assertEqual(backend.saved()[identifier]['class'], 'org.kde.kate')
        backend.change(identifier, None)
        self.assertEqual(rules.order(path), ['1'])
        self.assertEqual(rules.configure(path, '1', 'Description'), 'Regra existente')
        self.assertEqual(backend.saved(), {})
        self.assertEqual(reload.call_count, 2)
        with self.assertRaises(ValueError):
            backend.change(None, {**desired, 'class': 'plasmashell'})

    def test_128_due_reminder_notified_once_and_subject_is_argument(self):
        registry = agenda.Reminders(self.state)
        time = 100_000
        later = registry.schedule('Reunião com número 9', time + 1000, now=time - 1)
        registry.schedule('  Auditoria  de   março ', time, now=time - 1)
        sent = Mock(return_value=False)
        self.assertEqual(registry.deliver(sent, now=time), 0)
        sent.return_value = True
        self.assertEqual(registry.deliver(sent, now=time), 1)
        self.assertEqual(registry.deliver(sent, now=time), 0)
        self.assertEqual(registry.pending()[0][0], later)
        registry.remove(later)
        self.assertEqual(registry.pending(), [])
        route = "linuxbr-action:///agenda-reminder/1795000000/Reuni%C3%A3o%20de%20mar%C3%A7o"
        self.assertEqual(action.action_from_url(route), route.split('///', 1)[1])
        with self.assertRaises(ValueError):
            action.action_from_url('linuxbr-action:///agenda-reminder/1795000000/Texto%0aExec')

    def test_129_qt_note_autosaves_and_hiding_is_reversible(self):
        store = productivity.NoteStore(self.state)
        manager = productivity.Notes(store)
        key = store.create()
        manager.show_note(key)
        note = manager.windows[key]
        note.title.setText('Rascunho da reunião')
        note.text.setPlainText('Assunto citado no rascunho')
        QTest.qWait(450)
        self.assertEqual(store.list()[key]['text'], 'Assunto citado no rascunho')
        note.close()
        self.assertFalse(store.list()[key]['shown'])
        manager.search.setText('citado')
        self.assertEqual(manager.items.count(), 1)
        manager.show_note(key)
        self.assertTrue(store.list()[key]['shown'])
        manager.flush()
        note.close()
        self.assertTrue(store.list()[key]['shown'])

    def test_130_releases_selected_display_and_power_lease(self):
        geometry = (-1280, 0, 1280, 1024)
        bus = Mock()
        power = Mock()
        lock = Mock(cookie=16)
        with patch.object(presentation, 'Hold', return_value=lock):
            session = presentation.PresentationSession(bus, power)
        session.start(geometry)
        name = 'org.linuxbr.Presentation.Screen.g_n1280_p0_p1280_p1024'
        bus.registerService.assert_called_once_with(name)
        self.assertEqual(lock.set.call_args.args[1], 5)
        session.stop()
        bus.unregisterService.assert_called_once_with(name)
        lock.set.assert_called_with(None)
        self.assertFalse(session.channel)

    def test_139_exports_searchable_html_and_printable_pdf(self):
        from PyQt6.QtGui import QKeySequence

        qkey = QKeySequence.fromString('Ctrl+Alt+F10')[0].toCombined()
        row = shortcuts.Shortcut(('kwin', 'a', 'Janelas & áreas', '<Abrir janela>'), ((qkey,),), ())
        html = shortcuts.content([row], interactive=True)
        self.assertIn('type="search"', html)
        self.assertIn('Ctrl+Alt+F10', html)
        self.assertIn('Janelas &amp; áreas', html)
        self.assertNotIn('<Abrir janela>', html)
        pdf = self.root / 'mapa.pdf'

        @contextmanager
        def staged(destination, _suffix):
            yield destination

        with patch.object(shortcuts, 'publish_file', side_effect=staged):
            shortcuts.export_map([row], pdf, pdf=True)
        self.assertTrue(pdf.read_bytes().startswith(b'%PDF-'))


class NativeRegistry(unittest.TestCase):
    @unittest.skipUnless(os.environ.get('LINUXBR_TEST_GLOBALACCEL'), 'sessão KDE isolada ausente')
    def test_124_real_kglobalaccel_reads_updates_and_restores(self):
        import dbus
        daemon = os.environ['LINUXBR_TEST_GLOBALACCEL']
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        seed = Path(workspace.name) / 'kglobalshortcutsrc'
        seed.write_text('[LinuxBRAceite]\n_k_friendly_name=Atalhos de laboratório\n'
                        'ProvaEditar=Ctrl+Alt+F10,Ctrl+Alt+F10,Conferir janela\n'
                        'ProvaConflito=Ctrl+Alt+F9,Ctrl+Alt+F9,Consultar diretório\n')
        environment = {**os.environ, 'XDG_CONFIG_HOME': workspace.name}
        process = subprocess.Popen([daemon], env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        self.addCleanup(process.stderr.close)
        self.addCleanup(process.wait, timeout=10)
        self.addCleanup(process.terminate)
        bus = dbus.SessionBus()
        for _ in range(100):
            if bus.name_has_owner(shortcuts.SERVICE):
                break
            self.assertIsNone(process.poll(), process.stderr.read().decode() if process.poll() is not None else '')
            time.sleep(0.04)
        self.assertTrue(bus.name_has_owner(shortcuts.SERVICE))
        registry = shortcuts.Registry()
        action_before = next(record for record in registry.actions() if record.identity[1] == 'ProvaEditar')
        from PyQt6.QtGui import QKeySequence
        new = QKeySequence.fromString('Ctrl+Alt+F11')[0].toCombined()
        clash = QKeySequence.fromString('Ctrl+Alt+F9')[0].toCombined()
        self.assertTrue(action_before.current)
        with self.assertRaisesRegex(ValueError, 'Consultar diretório'):
            registry.change(action_before, ((clash,),))
        self.assertEqual(registry.change(action_before, ((new,),)), ((new,),))
        updated = next(record for record in registry.actions() if record.identity == action_before.identity)
        self.assertEqual(registry.change(updated, updated.defaults), updated.defaults)


if __name__ == '__main__':
    unittest.main(verbosity=2)
