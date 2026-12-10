#!/usr/bin/env python3
import sys
from pathlib import Path
from types import SimpleNamespace as N
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'packages/linuxbr-system/files/usr/lib/linuxbr-system'))
import apt_pkg
apt_pkg.init_system()
import release_update as update

def package(name, current='1.1.1~alpha1', target='1.2.0~alpha1+update1', trusted=True):
    origin=N(trusted=trusted, origin='LinuxBR', label='Linux BR')
    return N(name=name,is_installed=current is not None,installed=N(version=current),candidate=N(version=target,origins=[origin]))

class Cache(dict):
    def __iter__(self):
        return iter(self.values())

class ReleaseTests(unittest.TestCase):
    def cache(self):
        return Cache({n:package(n) for n in ('linuxbr-desktop-edition','linuxbr-release','linuxbr-system')})
    def test_complete_installed_components(self):
        value=update.plan(self.cache())
        self.assertEqual(value['status'],'available')
        self.assertEqual(len(value['packages']),3)
        self.assertTrue(all(s.endswith('=1.2.0~alpha1+update1') for s in value['packages']))
    def test_no_downgrade(self):
        cache=self.cache();cache['linuxbr-desktop-edition'].installed.version='1.3.0'
        self.assertEqual(update.plan(cache)['packages'],[])
    def test_rejects_untrusted_release(self):
        cache=self.cache();cache['linuxbr-desktop-edition'].candidate.origins[0].trusted=False
        with self.assertRaises(ValueError):update.plan(cache)
    def test_rejects_mixed_versions(self):
        cache=self.cache();cache['linuxbr-release'].candidate.version='1.2.0~alpha2'
        with self.assertRaises(ValueError):update.plan(cache)
    def test_rejects_ambiguous_edition(self):
        cache=self.cache();cache['linuxbr-server']=package('linuxbr-server')
        with self.assertRaises(ValueError):update.plan(cache)
    def test_unrelated_apps_not_selected(self):
        cache=self.cache();cache['firefox-esr']=package('firefox-esr')
        self.assertFalse(any('firefox' in spec for spec in update.plan(cache)['packages']))
    def test_no_removal_or_snapshot_when_simulation_rejects(self):
        value=update.plan(self.cache())
        with patch.dict(sys.modules,{'snapshot_service':N(require_update_conditions=lambda:None)}), patch.object(update.shutil,'disk_usage',return_value=N(free=8*1024**3)), patch.object(update,'run',return_value='Remv important-app [1.0]\n'), patch.object(update,'snapshot') as snapshot:
            with self.assertRaises(ValueError):update.perform(value)
            snapshot.assert_not_called()

class IntegrationContracts(unittest.TestCase):
    def test_updates_route_is_native(self):
        import settings_catalog
        page=next(p for p in settings_catalog.PAGES if p['id']=='updates')
        self.assertEqual(page['route'],['embedded','release-updates'])
    def test_administrator_can_pause_without_refreshing_apt(self):
        import tempfile,json
        with tempfile.TemporaryDirectory() as directory:
            config=Path(directory)/'release-updates.json';config.write_text('{"schema":1,"automatic":true}')
            with patch.object(update,'CONFIG',config),patch.object(update.os,'geteuid',return_value=0),patch.object(sys,'argv',['release-update','disable-automatic']),patch.object(update,'run') as command:
                self.assertEqual(update.main(),0)
                self.assertIs(json.loads(config.read_text())['automatic'],False)
                command.assert_not_called()
    def test_non_administrator_cannot_change_policy(self):
        with patch.object(update.os,'geteuid',return_value=1000),patch.object(sys,'argv',['release-update','disable-automatic']):
            with self.assertRaises(PermissionError):update.main()

class PostUpdateHealth(unittest.TestCase):
    def test_dns_failure_does_not_report_success_and_keeps_recovery(self):
        import tempfile
        cache=Cache({n:package(n) for n in ('linuxbr-desktop-edition','linuxbr-release','linuxbr-system')})
        value=update.plan(cache)
        def command(argv,**kwargs):
            if argv[0].endswith('getent'):raise RuntimeError('DNS indisponivel')
            if argv[0].endswith('dpkg-query'):return value['target']
            return ''
        with tempfile.TemporaryDirectory() as directory,patch.object(update,'STATE',Path(directory)/'status.json'),patch.dict(sys.modules,{'snapshot_service':N(require_update_conditions=lambda:None)}),patch.object(update.shutil,'disk_usage',return_value=N(free=8*1024**3)),patch.object(update,'snapshot',return_value={'type':'btrfs'}),patch.object(update,'save'),patch.object(update,'run',side_effect=command),patch.object(update.subprocess,'run',return_value=N(returncode=0)):
            with self.assertRaises(RuntimeError):update.perform(value)
            self.assertEqual(value['recovery']['type'],'btrfs')
            self.assertNotEqual(value['status'],'completed')

class RecoveryPolicy(unittest.TestCase):
    def test_snapshot_pauses_updates_without_changing_running_policy(self):
        import tempfile,json
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory);running=base/'running.json';running.write_text('{"automatic":true}')
            snapshot=base/'snapshot';config=snapshot/'etc/linuxbr/release-updates.json';config.parent.mkdir(parents=True);config.write_text('{"schema":1,"automatic":true,"custom":"preserve"}')
            update.pause_recovered_updates(snapshot,'1.2.0~alpha5')
            value=json.loads(config.read_text())
            self.assertIs(value['automatic'],False)
            self.assertEqual(value['paused_after_recovery'],'1.2.0~alpha5')
            self.assertEqual(value['custom'],'preserve')
            self.assertIs(json.loads(running.read_text())['automatic'],True)
    def test_snapshot_policy_rejects_symlink_escape(self):
        import tempfile,json
        with tempfile.TemporaryDirectory() as directory:
            base=Path(directory);snapshot=base/'snapshot';snapshot.mkdir();outside=base/'outside';outside.mkdir();config=outside/'release-updates.json';config.write_text('{"automatic":true}')
            (snapshot/'etc').mkdir();(snapshot/'etc/linuxbr').symlink_to(outside,target_is_directory=True)
            with self.assertRaises(ValueError):update.pause_recovered_updates(snapshot,'1.2.0~alpha5')
            self.assertIs(json.loads(config.read_text())['automatic'],True)

if __name__=='__main__':unittest.main(verbosity=2)
