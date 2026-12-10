#!/usr/bin/python3
import hashlib
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest.mock import patch

root=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'packages/linuxbr-system/files/usr/lib/linuxbr-system'))
import windows_runner as runner


def executable(path,machine=0x8664):
    header=bytearray(64);header[:2]=b'MZ';struct.pack_into('<I',header,60,64)
    path.write_bytes(header+b'PE\0\0'+struct.pack('<H',machine));return path


class CompatibilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.directory=Path(self.tmp.name)
        self.env=patch.dict(os.environ,{'XDG_DATA_HOME':self.tmp.name});self.env.start()
    def tearDown(self):self.env.stop();self.tmp.cleanup()

    def test_exe_architectures_and_argv(self):
        path=executable(self.directory/'Meu programa $(touch nope).exe')
        self.assertEqual(runner.inspect_windows_file(path)[1],'x64')
        self.assertEqual(runner.command_for('run',path),['wine',str(path)])
        self.assertEqual(runner.inspect_windows_file(executable(self.directory/'old.exe',0x14c))[1],'x86')

    def test_msi_is_not_launched_as_an_exe(self):
        path=self.directory/'installer.msi';path.write_bytes(bytes.fromhex('d0cf11e0a1b11ae1')+bytes(64))
        self.assertEqual(runner.command_for('run',path),['wine','msiexec','/i',str(path)])

    def test_installer_inspection_reads_pe_and_msi_without_running_them(self):
        import windows_inspection as inspection
        header = bytearray(64)
        header[:2] = b'MZ'
        struct.pack_into('<I', header, 60, 64)
        coff = bytearray(24)
        coff[:4] = b'PE\0\0'
        struct.pack_into('<H', coff, 4, 0xaa64)
        optional = bytearray(160)
        struct.pack_into('<H', coff, 20, len(optional))
        struct.pack_into('<H', optional, 0, 0x020b)
        struct.pack_into('<I', optional, 108, 6)
        end = len(header) + len(coff) + len(optional)
        struct.pack_into('<II', optional, 144, end, 16)
        certificate = struct.pack('<IHH', 16, 0x0200, 2) + bytes(8)
        exe = self.directory / 'examinar.exe'
        executable_data = header + coff + optional + certificate
        exe.write_bytes(executable_data)
        msi = self.directory / 'examinar.msi'
        msi.write_bytes(inspection.MSI_MAGIC + b'teste')
        readings = {('msiinfo', 'suminfo'): b'Template: x64;1033',
                    ('msiinfo', 'export'): b'ProductName\tEditor de ensaio\nProductVersion\t2.4.1\nManufacturer\tExemplo\n',
                    ('msiinfo', 'streams'): b'\x05DigitalSignature\n'}
        with patch.object(inspection, 'command', side_effect=lambda tool, args, *_: readings.get((tool, args[0]))), \
                patch.object(runner, 'command_for') as launch:
            pe = inspection.inspect_installer(exe)
            msi_record = inspection.inspect_installer(msi)
            launch.assert_not_called()
        self.assertEqual((pe['architecture'], pe['signature']), ('ARM64', 'encontrada'))
        self.assertEqual(pe['sha256'], hashlib.sha256(executable_data).hexdigest())
        self.assertEqual((msi_record['architecture'], msi_record['version'], msi_record['signature']),
                         ('x64 (64 bits)', '2.4.1', 'encontrada'))

    def test_gpu_options_are_limited_and_process_observation_requires_game_id(self):
        import windows_gpu as gpu
        import windows_graphics as graphics
        cards = gpu.choices([
            {'Name': 'GPU integrada de ensaio', 'Default': True, 'Environment': []},
            {'Name': 'GPU dedicada de ensaio', 'Default': False, 'Environment': ['DRI_PRIME', 'pci-0000_01_00_0']},
            {'Name': 'Entrada inválida', 'Default': False, 'Environment': ['LD_PRELOAD', 'intruso']},
        ])
        self.assertEqual(len(cards), 2)
        with patch.object(gpu, 'available', return_value=cards):
            self.assertEqual(graphics.steam_option('environment', 'normal', cards[1]['id']),
                             'DRI_PRIME=pci-0000_01_00_0 %command%')
            with self.assertRaisesRegex(ValueError, 'indisponível'):
                graphics.steam_option('environment', 'normal', 'ffffffffffffffff')
        proc = self.directory / 'proc'
        sysfs = self.directory / 'devices'
        for pid, game, pci, runtime in ((101, '1234', '0000:01:00.0', 9000), (102, '6789', '0000:03:00.0', 4000)):
            process = proc / str(pid)
            (process / 'fdinfo').mkdir(parents=True)
            (process / 'environ').write_bytes(f'SteamAppId={game}\0'.encode())
            (process / 'fdinfo/5').write_text(f'drm-pdev:\t{pci}\ndrm-engine-gfx:\t{runtime} ns\n')
        (sysfs / '0000:01:00.0').mkdir(parents=True)
        (sysfs / '0000:01:00.0/vendor').write_text('0x1002\n')
        (sysfs / '0000:01:00.0/device').write_text('0x9999\n')
        self.assertEqual(gpu.steam_observed('1234', proc, sysfs),
                         [dict(address='0000:01:00.0', vendor='0x1002', device='0x9999', activity=True)])

    def test_measurement_wraps_only_one_start_and_reports_a_distribution(self):
        import game_performance as measure
        session = measure.prepare('1234', 30)
        config = session['path'] / 'MangoHud.conf'
        self.assertIn('permit_upload=0', config.read_text())
        launch = measure.launch_option('1234', session['token'], 'DRI_PRIME=1 %command%')
        self.assertTrue(launch.startswith('DRI_PRIME=1 /usr/bin/python3 '))
        with (patch.object(measure.shutil, 'which', return_value='/usr/bin/mangohud'),
              patch.object(measure.os, 'geteuid', return_value=1234),
              patch.object(measure.os, 'execvpe', side_effect=RuntimeError('interceptado')) as recorded,
              patch.object(measure.os, 'execvp') as ordinary):
            with self.assertRaisesRegex(RuntimeError, 'interceptado'):
                measure.start('1234', session['token'], ['/usr/bin/true'])
            recorded.assert_called_once()
            self.assertEqual(recorded.call_args.args[2]['MANGOHUD_CONFIGFILE'], str(config))
            measure.start('1234', session['token'], ['/usr/bin/true'])
            ordinary.assert_called_once()
            recorded.assert_called_once()
        path = session['path'] / 'teste.csv'
        path.write_text('os,cpu,gpu,driver\nLinux BR,CPU de ensaio,GPU de ensaio,Mesa\n'
                        'fps,frametime,cpu_load,gpu_load\n100,10,20,40\n60,16,30,50\n25,40,40,80\n0,nan,0,0\n')
        result = measure.report(path)
        self.assertEqual((result['frames'], result['median'], result['dropped']), (3, 16, 1))
        self.assertEqual(result['system']['gpu'], 'GPU de ensaio')
        self.assertEqual(result['resources']['gpu_load'], ((40 + 50 + 80) / 3, 80))
        (session['path'] / 'teste_summary.csv').write_text('fps_avg,perc_1,perc_97\n61,45,79\n')
        self.assertEqual(measure.logs('1234'), [path])

    def test_game_save_restore_reviews_conflicts_and_rejects_tampered_backup(self):
        import game_saves as saves
        from migration_backend import transfer

        game = dict(id='1234', name='Jogo de ensaio', prefix=str(self.directory/'compat'))
        source = self.directory / '.local/share/Steam/userdata/12345/1234/remote'
        source.mkdir(parents=True)
        filename = source / 'checkpoint.sav'
        filename.write_bytes(b'checkpoint original')
        self.assertEqual([path for path, _ in saves.locations(game, self.directory)], [source])
        backups = self.directory / 'protecao'
        backups.mkdir()
        folder = saves.backup(game, [source], backups)
        entries = saves.read_backup(folder / saves.MANIFEST, '1234')
        with self.assertRaisesRegex(ValueError, 'outro jogo'):
            saves.read_backup(folder / saves.MANIFEST, '6789')
        filename.write_bytes(b'partida posterior')
        plan = saves.restore_plan(entries[0], source)
        self.assertEqual(plan['conflicts'], 1)
        result = transfer(plan, 'replace')
        self.assertEqual(result['status'], 'completed')
        self.assertEqual(filename.read_bytes(), b'checkpoint original')
        self.assertEqual((source / Path(result['copied'][0]['previous_copy']).name).read_bytes(), b'partida posterior')
        (entries[0]['source'] / 'checkpoint.sav').write_bytes(b'trocado')
        with self.assertRaisesRegex(ValueError, 'diferem'):
            saves.restore_plan(entries[0], source)

    def test_library_move_verifies_and_switches_manifest_preserving_original_files(self):
        import game_library as games

        old, new = (self.directory / path for path in ('Biblioteca antiga', 'Biblioteca nova'))
        for library in (old, new):
            (library / 'steamapps/common').mkdir(parents=True)
        game_folder = old / 'steamapps/common/Jogo'
        game_folder.mkdir()
        (game_folder / 'dados.bin').write_bytes(b'dados de ensaio')
        (game_folder / 'atalho').symlink_to('dados.bin')
        old_manifest = old / 'steamapps/appmanifest_1234.acf'
        old_manifest.write_text('"AppState"\n{\n"appid" "1234"\n"name" "Jogo"\n"installdir" "Jogo"\n}\n')
        new_manifest = new / 'steamapps/appmanifest_1234.acf'
        game = dict(id='1234', name='Jogo', library=str(old))
        with (patch.object(games, 'ensure_client_closed'), patch.object(games, 'libraries', return_value=[old, new])):
            proposal = games.plan(game, new)
            rename = games.rename
            def fails_before_publish(source, target):
                if target == new_manifest:
                    raise OSError('falha de gravação de ensaio')
                return rename(source, target)
            with patch.object(games, 'rename', side_effect=fails_before_publish):
                with self.assertRaisesRegex(OSError, 'falha de gravação'):
                    games.migrate(proposal)
            self.assertTrue(old_manifest.is_file())
            self.assertFalse(new_manifest.exists())
            self.assertFalse((new / 'steamapps/common/Jogo').exists())
            result = games.migrate(proposal)
        self.assertEqual(result['target'], str(new))
        self.assertFalse(old_manifest.exists())
        self.assertEqual((new / 'steamapps/common/Jogo/dados.bin').read_bytes(), b'dados de ensaio')
        self.assertEqual((new / 'steamapps/common/Jogo/atalho').readlink(), Path('dados.bin'))
        self.assertEqual((game_folder / 'dados.bin').read_bytes(), b'dados de ensaio')
        self.assertEqual(games.pending_moves(), [])

    def test_supplier_disclosures_are_separate_from_linuxbr_test_status(self):
        import game_requirements as games

        parser = games.StoreDisclosures()
        parser.feed('<div>Requires 3rd-Party Account:&nbsp;EA Account</div><div>Uses Kernel Level Anti-Cheat</div>'
                    '<script>Incorporates 3rd-party DRM: ignored</script>')
        self.assertEqual(parser.entries, ['Requires 3rd-Party Account: EA Account', 'Uses Kernel Level Anti-Cheat'])
        catalog = root/'packages/linuxbr-system/files/usr/share/linuxbr/windows/game-requirements-v1.json'
        with patch.object(games, 'PUBLISHED', catalog):
            listed = games.listed('1172470')
        self.assertIn('Javelin', listed['anticheat'])
        self.assertIn('Sem evidência', listed['evidence'])

    def test_invalid_and_unsupported_files(self):
        path=self.directory/'fake.exe';path.write_text('echo not a Windows program')
        with self.assertRaises(ValueError):runner.inspect_windows_file(path)
        with self.assertRaises(ValueError):runner.inspect_windows_file(executable(self.directory/'arm.exe',0xaa64))
        with self.assertRaises(ValueError):runner.command_for('delete')
        with self.assertRaises(ValueError):runner.environment_path('../../outside')

    def test_environments_are_separate_and_keep_names(self):
        a=runner.create_environment('Editor');b=runner.create_environment('Jogo','win32')
        self.assertNotEqual(a,b)
        self.assertEqual(runner.read_environment(b)['architecture'],'win32')
        self.assertCountEqual([name for _,name in runner.environments()],['Editor','Jogo'])

    def test_discover_per_user_installs_without_scanning_temp_or_links(self):
        identifier = runner.create_environment('Teste')
        local = runner.environment_path(identifier)/'prefix/drive_c/users/teste/AppData/Local'
        program = local/'SumatraPDF'
        program.mkdir(parents=True)
        expected = executable(program/'SumatraPDF.exe')
        (local/'Temp').mkdir()
        executable(local/'Temp'/'Auxiliar.exe')
        outside = self.directory/'fora-do-prefixo'
        outside.mkdir()
        executable(outside/'Fora.exe')
        (local/'pasta-compartilhada').symlink_to(outside, target_is_directory=True)
        results = runner.discover_programs(identifier)
        self.assertEqual([item['file'] for item in results], [str(expected)])

    def test_root_cannot_execute(self):
        with patch.object(os,'geteuid',return_value=0),patch.object(runner.subprocess,'call') as call:
            with self.assertRaises(ValueError):runner.run('invalid','run','file.exe')
            call.assert_not_called()

    def test_prefix_and_environment_are_controlled(self):
        identifier=runner.create_environment('Teste');prefix=runner.environment_path(identifier)/'prefix'
        prefix.mkdir();(prefix/'system.reg').touch();file=executable(self.directory/'program.exe')
        with patch.object(os,'geteuid',return_value=1000),patch.dict(os.environ,{'WINEPREFIX':'/wrong','WINEDLLOVERRIDES':'bad'}),patch.object(runner.subprocess,'call',return_value=0) as call:
            self.assertEqual(runner.run(identifier,'run',file),0)
            self.assertEqual(call.call_args.kwargs['env']['WINEPREFIX'],str(prefix))
            self.assertNotIn('WINEDLLOVERRIDES',call.call_args.kwargs['env'])
            self.assertFalse(call.call_args.kwargs.get('shell',False))

    def test_x64_refused_in_legacy_environment(self):
        identifier=runner.create_environment('Legado','win32');file=executable(self.directory/'program.exe')
        with patch.object(os,'geteuid',return_value=1000),patch.object(runner.subprocess,'call') as call:
            with self.assertRaises(ValueError):runner.run(identifier,'run',file)
            call.assert_not_called()

    def test_interface_and_installer_delegate(self):
        from PyQt6.QtWidgets import QApplication,QTabWidget
        import windows_compat
        from installer import Installer
        application=QApplication.instance() or QApplication([])
        with patch.object(windows_compat.shutil,'which',return_value='/usr/bin/wine'):
            window=windows_compat.WindowsCompatibility();file=executable(self.directory/'fixture.exe')
            window.file.setText(str(file));self.assertTrue(window.open_button.isEnabled())
            window.file.setText(str(self.directory/'missing.exe'));self.assertFalse(window.open_button.isEnabled())
            window.show();application.processEvents()
            self.assertTrue(window.grab().save(os.environ.get('WINDOWS_PREVIEW','/tmp/linuxbr-windows.png')))
            window.findChild(QTabWidget).setCurrentIndex(1);application.processEvents()
            self.assertLessEqual(window.height(),720)
            preview=Path(os.environ.get('WINDOWS_PREVIEW','/tmp/linuxbr-windows.png'))
            self.assertTrue(window.grab().save(str(preview.with_name('windows-games.png'))))
            window.close()
        installer=Installer(str(file))
        with patch('installer.QProcess.startDetached',return_value=(True,123)) as launch:
            installer.start();launch.assert_called_once_with('linuxbr-windows',[str(file)])


if __name__=='__main__':unittest.main()
