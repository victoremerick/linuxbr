#!/usr/bin/env python3
"""Exercise template ingestion and the read-only migration preflight."""

import json
from contextlib import nullcontext
from datetime import date, timedelta
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace as Fake
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET

SOURCE = Path(__file__).resolve().parents[1] / 'packages'
sys.path[:0] = [str(SOURCE / 'linuxbr-system/files/usr/lib/linuxbr-system'),
                str(SOURCE / 'linuxbr-boot-tools/files/usr/lib/linuxbr-boot')]

import virtualization_backend as backend
import virtualization_backup as backups
import virtualization_catalog as catalog
import virtualization_cloud_init as cloud
import virtualization_filters as filters
import virtualization_guest_access as access
import virtualization_lab as laboratory
import virtualization_maintenance as maintenance_plan
import virtualization_migration_check as migration
import virtualization_operations as operations
import virtualization_ovf as ovf
import virtualization_pci as pci
import virtual_media_delegate as media


class AdminTemplates(unittest.TestCase):
    def test_revision_stays_in_domain_metadata(self):
        profile = catalog.check(catalog.BUILTIN[0])
        spec = {**profile, 'name': 'Lab', 'pool': 'default', 'volume': 'lab.qcow2',
                'managed_template': (profile['id'], profile['revision'])}
        xml = ET.fromstring(backend.domain_xml(spec, {'kind': 'kvm', 'machine': 'q35'}))
        self.assertEqual(xml.find('metadata/' + backend.TEMPLATE_DEFAULTS).attrib,
                         {'id': profile['id'], 'revision': profile['revision']})
        self.assertEqual(xml.findtext('memory'), '4096')
        with self.assertRaisesRegex(ValueError, 'Recurso fora'):
            catalog.check({**profile, 'memory': True})

    @unittest.skipUnless(os.geteuid() == 0, 'o catálogo de teste requer propriedade administrativa')
    def test_non_admin_template_rejected_and_managed_revision_loaded(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory)
            profile = {**catalog.BUILTIN[0], 'revision': '2.0', 'network': 'lab'}
            candidate = target / (profile['id'] + '.json')
            candidate.write_text(json.dumps(profile))
            insecure = target / 'insecure.json'
            insecure.symlink_to(candidate)
            rows, errors = catalog.catalog(False, target)
            self.assertEqual(rows, [profile])
            self.assertIn('proteção administrativa', errors[0])


CAPS = """<domainCapabilities>
    <machine>pc-q35-9.2</machine><arch>x86_64</arch>
    <vcpu max='32'/><os><enum name='firmware'><value>efi</value></enum></os>
    <cpu><mode name='host-model' supported='yes'><model>EPYC</model>
        <feature policy='require' name='xsave'/></mode></cpu>
</domainCapabilities>"""
VM = """<domain type='kvm'><os firmware='efi'><type arch='x86_64' machine='pc-q35-9.2'>hvm</type></os>
    <cpu mode='host-model'/><vcpu>4</vcpu><memory unit='MiB'>2048</memory>
    <devices><interface type='network'><source network='lab'/></interface>
    <disk type='file' device='disk'><target dev='sda'/></disk></devices></domain>"""


def host(name):
    return f'<capabilities><host><uuid>{name}</uuid></host></capabilities>'


def fixtures():
    source = Fake(connection=Fake(getCapabilities=lambda: host('source'),
                  getDomainCapabilities=lambda *_: CAPS))
    guest = Fake(name=lambda: 'VM QA', UUIDString=lambda: 'vm-id', hasManagedSaveImage=lambda _: False,
                 isActive=lambda: True, XMLDesc=lambda _: VM, listAllSnapshots=lambda _: [],
                 blockInfo=lambda *_: [100, 20, 20])
    network = Fake(name=lambda: 'lab', isActive=lambda: True)
    target = Fake(getCapabilities=lambda: host('destination'), listAllDomains=lambda _: [],
                  getDomainCapabilities=lambda *_: CAPS, compareHypervisorCPU=lambda *_: 2,
                  listAllNetworks=lambda _: [network], getInfo=lambda: ['x86_64', 32768],
                  getFreeMemory=lambda: 8192 * 1024 ** 2)
    return source, guest, target


class Migration(unittest.TestCase):
    def test_passes_on_matching_cpu_firmware_and_network(self):
        source, guest, target = fixtures()
        report = migration.evaluate(source, guest, 'qemu+ssh://qa@host/system', target, 'shared')
        states = {item['area']: item['status'] for item in report}
        self.assertEqual(states['CPU'], 'ok')
        self.assertEqual(states['UEFI'], 'ok')
        self.assertEqual(states['Rede da VM'], 'ok')
        self.assertEqual(states['Recursos'], 'ok')
        self.assertEqual(states['Armazenamento'], 'review')
        self.assertIn('xsave', migration.cpu_profile(ET.fromstring(VM), ET.fromstring(CAPS)))

    def test_blocks_duplicate_hardware_identity_and_network_conflict(self):
        source, guest, target = fixtures()
        target.getCapabilities = lambda: host('source')
        target.listAllDomains = lambda _: [guest]
        target.listAllNetworks = lambda _: []
        target.compareHypervisorCPU = lambda *_: 0
        target.getInfo = lambda: ['x86_64', 1024]
        report = migration.evaluate(source, guest, 'qemu+ssh://qa@host/system', target, 'shared')
        for area in ('Conectividade', 'CPU', 'Identidade da VM', 'Recursos', 'Rede da VM'):
            self.assertEqual(next(item['status'] for item in report if item['area'] == area), 'blocked')


class DiskLimits(unittest.TestCase):
    def setUp(self):
        self.root = ET.fromstring(VM)
        self.writes = []
        self.manager = Fake(editable=lambda _: None,
                            xml=lambda _: ET.tostring(self.root, encoding='unicode'),
                            replace_xml=lambda _, xml: self.writes.append(xml),
                            domain=lambda _: Fake(isActive=lambda: False))

    def limits(self, **changes):
        return {key: changes.get(key, '0') for key in operations.DISK_LIMITS}

    def test_disk_limits_roundtrip_and_leave_other_disk_untouched(self):
        second = ET.SubElement(self.root.find('devices'), 'disk', device='disk')
        ET.SubElement(second, 'target', dev='vdb')
        state = operations.disk_limits(self.manager, 'guest', 'sda')
        self.assertIsNone(state['effective'])
        operations.set_disk_limits(self.manager, 'guest', 'sda', state['source'],
                                   self.limits(read_iops_sec='750', write_bytes_sec='12582912'))
        self.root = ET.fromstring(self.writes[0])
        disk = operations.managed_disk(self.root, 'sda')
        self.assertEqual(disk.findtext('iotune/read_iops_sec'), '750')
        self.assertEqual(disk.findtext('iotune/write_bytes_sec'), '12582912')
        self.assertIsNone(operations.managed_disk(self.root, 'vdb').find('iotune'))
        state = operations.disk_limits(self.manager, 'guest', 'sda')
        operations.set_disk_limits(self.manager, 'guest', 'sda', state['source'], self.limits())
        self.assertIsNone(operations.managed_disk(ET.fromstring(self.writes[1]), 'sda').find('iotune'))

    def test_preserve_advanced_and_detect_stale_disk(self):
        before = operations.disk_limits(self.manager, 'guest', 'sda')
        disk = operations.managed_disk(self.root, 'sda')
        ET.SubElement(ET.SubElement(disk, 'iotune'), 'total_iops_sec').text = '20'
        now = operations.disk_limits(self.manager, 'guest', 'sda')
        self.assertTrue(now['advanced'])
        with self.assertRaisesRegex(ValueError, 'foi alterado'):
            operations.set_disk_limits(self.manager, 'guest', 'sda', before['source'], self.limits())
        with self.assertRaisesRegex(ValueError, 'avançados'):
            operations.set_disk_limits(self.manager, 'guest', 'sda', now['source'], self.limits())
        with self.assertRaisesRegex(ValueError, 'número inteiro'):
            operations.set_disk_limits(self.manager, 'guest', 'sda', now['source'], self.limits(read_iops_sec='-2'))
        self.assertEqual(self.writes, [])


class StartupSequence(unittest.TestCase):
    database = '10000000-0000-0000-0000-000000000001'
    service = '10000000-0000-0000-0000-000000000002'
    independent = '10000000-0000-0000-0000-000000000003'

    def rules(self):
        return {self.service: {'requires': [self.database], 'probe': 'running', 'timeout': 30},
                self.database: {'requires': [], 'probe': 'agent', 'timeout': 90},
                self.independent: {'requires': [], 'probe': 'running', 'timeout': 15}}

    def test_incomplete_dependency_stays_waiting_without_blocking_independent_vm(self):
        names = {self.database: 'Banco', self.service: 'Serviço', self.independent: 'Independente'}
        starts = []
        progress = []
        manager = Fake(domains=lambda: [dict(id=key, name=name, autostart=False) for key, name in names.items()],
                       domain=lambda key: Fake(isActive=lambda: False, id=key),
                       action=lambda key, verb: starts.append((key, verb)), progress=progress.append)
        with patch.object(operations, 'wait_ready', side_effect=lambda _, probe, *__:
                          'Agente não respondeu.' if probe == 'agent' else None):
            result = operations.startup_sequence(manager, self.rules())
        rows = {item['name']: item for item in result}
        self.assertIn('Banco', rows['Serviço']['detail'])
        self.assertFalse(rows['Serviço']['ready'])
        self.assertTrue(rows['Independente']['ready'])
        self.assertEqual(starts, [(self.database, 'start'), (self.independent, 'start')])
        self.assertEqual(progress[-1], 100)

    def test_cycle_is_rejected_and_saved_sequences_are_host_bound(self):
        steps = self.rules()
        steps[self.database]['requires'].append(self.service)
        with self.assertRaisesRegex(ValueError, 'ciclo'):
            operations.order_sequence(steps)
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'XDG_CONFIG_HOME': directory}):
            operations.save_sequence('qemu:///system', self.rules())
            self.assertEqual(operations.read_sequence('qemu:///system'), self.rules())
            self.assertEqual(operations.read_sequence('qemu:///session'), {})


class VirtualHardware(unittest.TestCase):
    def test_pci_reports_complete_groups_and_bound_host_drivers(self):
        group = '''<iommuGroup number="8"><address domain="0x0" bus="0x05" slot="0x00" function="0x0"/>
                   <address domain="0x0" bus="0x05" slot="0x00" function="0x1"/></iommuGroup>'''
        raw = '''<device><driver><name>{driver}</name></driver><capability type="pci">
                 <domain>0</domain><bus>5</bus><slot>0</slot><function>{function}</function>
                 <product>QA VGA</product>{group}</capability></device>'''
        graphics = pci.node_device(raw.format(driver='amdgpu', function=0, group=group))
        audio = pci.node_device(raw.format(driver='vfio-pci', function=1, group=group))
        first = pci.groups_from_inventory([graphics], {})[0]
        self.assertIn('não foi informado por completo', first['detail'])
        self.assertIn('VFIO', pci.groups_from_inventory([graphics, audio], {})[0]['detail'])
        graphics['driver'] = 'vfio-pci'
        self.assertTrue(pci.groups_from_inventory([graphics, audio], {})[0]['eligible'])
        self.assertFalse(pci.groups_from_inventory([graphics, audio], {audio['bdf']: ['Outra VM']})[0]['eligible'])

    def test_nwfilter_encodes_both_directions_and_refuses_external_rules(self):
        own = '52:54:00:12:34:56'
        addresses = filters.peer_addresses(['52:54:00:12:34:57', '52:54:00:12:34:58'], own)
        xml = filters.filter_xml('linuxbr-fw-test', addresses)
        root = ET.fromstring(xml)
        self.assertEqual(root.find("rule[@direction='out']/mac").get('srcmacaddr'), '$MAC')
        self.assertEqual(len(root.findall("rule[@direction='in']/mac")), 2)
        self.assertEqual(filters.filter_rules(xml, 'linuxbr-fw-test'), addresses)
        with self.assertRaisesRegex(ValueError, 'unicast'):
            filters.peer_addresses([own], own)
        with self.assertRaisesRegex(ValueError, 'diverge'):
            filters.filter_rules(xml.replace('dstmacaddr', 'srcmacaddr'), 'linuxbr-fw-test')

    def test_lab_overlay_uses_named_backing_disk_and_zero_initial_allocation(self):
        target = StartupSequence.database
        base = Fake(XMLDesc=lambda _: '<volume><target><format type="raw"/></target></volume>',
                    path=lambda: '/srv/virt/base.raw', info=lambda: (0, 8388608, 8388608))
        pool = Fake(createXML=lambda text, _: ET.fromstring(text))
        xml = laboratory.new_overlay(Fake(volume_permissions=lambda _: None), pool, target, 'sda', base)
        self.assertEqual(xml.findtext('allocation'), '0')
        self.assertEqual(xml.findtext('backingStore/path'), '/srv/virt/base.raw')
        self.assertEqual(xml.find('backingStore/format').get('type'), 'raw')
        self.assertIn(target.replace('-', ''), xml.findtext('name'))


class PortableExports(unittest.TestCase):
    @unittest.skipUnless(shutil.which('qemu-img'), 'qemu-img necessário para converter um disco de teste')
    def test_ovf_real_vmdk_and_sha256_manifest(self):
        xml = VM.replace('<target dev=', '<source file="/lab/original.raw"/><target dev=')
        domain = Fake(isPersistent=lambda: True, listAllSnapshots=lambda _: [], isActive=lambda: False,
                      name=lambda: 'Convidado portátil')
        manager = Fake(xml=lambda _: xml, domain=lambda _: domain, editable=lambda _: None)
        capacity = 8 * 1024 ** 2
        native = Fake(XMLDesc=lambda _: f'<volume><physical>{capacity}</physical><target><format type="raw"/></target></volume>',
                      info=lambda: (0, capacity, capacity))
        state = Fake(file_volume=lambda _: nullcontext(native))

        def download(_, __, target):
            with target.open('wb') as stream:
                stream.truncate(capacity)

        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'package'
            with patch.object(ovf, 'State', return_value=state), patch.object(ovf, 'download', side_effect=download):
                result = ovf.export(manager, 'qa-vm', path)
            root = ET.parse(result['path']).getroot()
            self.assertEqual(root.find(f'{{{ovf.OVF}}}DiskSection/{{{ovf.OVF}}}Disk').get(f'{{{ovf.OVF}}}capacity'), str(capacity))
            checksums = (path / 'linuxbr-vm.mf').read_text().splitlines()
            self.assertEqual(len(checksums), 2)
            disk = path / 'disk-1.vmdk'
            self.assertIn('SHA256(disk-1.vmdk)= ' + hashlib.sha256(disk.read_bytes()).hexdigest(), checksums)

    @unittest.skipUnless(shutil.which('xorriso') and Path('/dev/shm').is_dir(), 'xorriso e memória temporária necessários')
    def test_nocloud_seed_uses_ram_and_exact_network_profile(self):
        values = {'hostname': 'qa-vm', 'mac': '52:54:00:12:34:56', 'dhcp': False,
                  'key': '', 'address': '192.168.77.5/24', 'gateway': '192.168.77.1', 'dns': '1.1.1.1'}
        profile = cloud.settings(values)
        with self.assertRaisesRegex(ValueError, 'mesma sub-rede'):
            cloud.settings(dict(values, gateway='192.168.80.1'))
        with tempfile.TemporaryDirectory(dir='/dev/shm') as directory:
            folder = Path(directory)
            path = cloud.build_seed(folder, profile, 'linuxbr-qa')
            self.assertTrue(str(path).startswith('/dev/shm/'))
            report = subprocess.run(['xorriso', '-indev', 'stdio:' + str(path), '-pvd_info'], text=True,
                                    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
            self.assertEqual(report.returncode, 0, report.stdout)
            self.assertIn('CIDATA', report.stdout)
            config = json.loads((folder / 'seed/network-config').read_bytes())
            self.assertEqual(config['ethernets']['linuxbr']['addresses'], ['192.168.77.5/24'])
            self.assertEqual(config['ethernets']['linuxbr']['match']['macaddress'], values['mac'])


class HostOperations(unittest.TestCase):
    def test_failed_application_backup_resumes_vm_after_orderly_shutdown(self):
        states = {'running': True}
        events = []
        domain = Fake(hasManagedSaveImage=lambda _: False, isActive=lambda: states['running'])

        def action(_, kind):
            events.append(kind)
            states['running'] = True

        def shutdown(*_):
            states['running'] = False
            return 'guest-agent'

        def failed(*_):
            raise ValueError('Sem espaço no destino.')

        manager = Fake(domain=lambda _: domain, pending_restore=lambda _: False, export_bundle=failed, action=action)
        with (patch.object(backups, 'guest_hook', side_effect=lambda _, kind, __: events.append(kind)),
              patch.object(backups, 'graceful_shutdown', side_effect=shutdown),
              patch.object(backups, 'resume_guest', side_effect=lambda *args: events.append('resume')),
              patch.object(backups, 'destination_identity', return_value='device:3')):
            with self.assertRaisesRegex(ValueError, 'Sem espaço'):
                backups.backup(manager, 'qa-vm', Path('/backup'), 'application', 'device:3')
        self.assertEqual(events, ['prepare', 'start', 'resume'])

    def test_maintenance_checks_daemon_active_and_auto_start_separately(self):
        rows = [{'name': 'Ativa', 'active': True, 'autostart': False},
                {'name': 'Autostart', 'active': False, 'autostart': True}]
        manager = Fake(domains=lambda: rows, connection=Fake(getCapabilities=lambda: host('id')))
        pending = maintenance_plan.check_free(manager)
        self.assertFalse(pending['free'])
        self.assertEqual(pending['active'], ['Ativa'])
        self.assertEqual(pending['autostart'], ['Autostart'])
        rows[0]['active'] = rows[1]['autostart'] = False
        self.assertTrue(maintenance_plan.check_free(manager)['free'])


class TemporaryGuest(unittest.TestCase):
    def test_expired_account_created_then_activated_with_one_secret(self):
        trace = []
        known = ('guest-get-osinfo', 'guest-exec', 'guest-exec-status', 'guest-set-user-password')
        domain = Fake(isActive=lambda: True, setUserPassword=lambda *params: trace.append(('password', params)))
        manager = Fake(domain=lambda _: domain)
        valid_until = (date.today() + timedelta(days=5)).isoformat()

        def qga(domain, action, arguments=None):
            if action == 'guest-info':
                return {'supported_commands': [{'name': name, 'enabled': True} for name in known]}
            if action == 'guest-get-osinfo':
                return {'kernel-release': '6.12.0', 'id': 'debian'}
            if action == 'guest-exec':
                trace.append((arguments['path'], arguments['arg']))
                return {'pid': 10}
            return {'exited': True, 'exitcode': 0}

        result = access.create(manager, 'lab', valid_until, qga)
        self.assertTrue(result['username'].startswith('laboratorio-'))
        self.assertIn('1970-01-02', trace[0][1])
        self.assertEqual(trace[1][1], (result['username'], result['password'], 0))
        self.assertIn(valid_until, trace[2][1])
        self.assertNotIn(result['password'], str(trace[0] + trace[2]))
        with self.assertRaisesRegex(ValueError, 'a partir|amanhã'):
            access.expiration(date.today().isoformat())

    def test_revoke_created_account_if_password_install_fails(self):
        known = ('guest-get-osinfo', 'guest-exec', 'guest-exec-status', 'guest-set-user-password')
        qga = lambda _, action: ({'supported_commands': [{'name': name, 'enabled': True} for name in known]}
                                 if action == 'guest-info' else {'kernel-release': '6.12.0'})
        with patch.object(access, 'guest_exec', return_value=True) as invoke:
            def unsupported(*_):
                raise RuntimeError('private backend data')
            manager = Fake(domain=lambda _: Fake(isActive=lambda: True, setUserPassword=unsupported))
            with self.assertRaisesRegex(RuntimeError, 'não confirmou'):
                access.create(manager, 'lab', (date.today() + timedelta(days=3)).isoformat(), qga)
            self.assertEqual([call.args[2] for call in invoke.call_args_list], ['create', 'remove'])


class DelegatedMedia(unittest.TestCase):
    @unittest.skipUnless(os.geteuid() == 0, 'a mídia sintética usa a propriedade administrativa')
    def test_one_operator_one_iso_one_vm_one_use(self):
        identifier = 'ba518afa-e628-4ee7-8a08-9a4595a97cae'
        device_xml = ("<domain><devices><disk type='file' device='cdrom'><driver name='qemu' type='raw'/>"
                      "<target dev='sdb' bus='sata'/><readonly/></disk></devices></domain>")
        changes = []
        domain = Fake(name=lambda: 'Lab', isPersistent=lambda: True, isActive=lambda: False,
                      hasManagedSaveImage=lambda _: False, XMLDesc=lambda _: device_xml,
                      updateDeviceFlags=lambda xml, flags: changes.append((ET.fromstring(xml), flags)))

        def only_domain(vm):
            self.assertEqual(vm, identifier)
            return domain

        connection = Fake(lookupByUUIDString=only_domain)
        with tempfile.TemporaryDirectory(dir='/root') as directory:
            root = Path(directory)
            images = root / 'media'
            images.mkdir(0o755)
            grants = root / 'grants'
            iso = images / 'approved.iso'
            iso.write_bytes(b'\0' * 32769 + b'CD001')
            digest = hashlib.sha256(iso.read_bytes()).hexdigest()
            with (patch.object(media, 'MEDIA', images), patch.object(media, 'GRANTS', grants),
                  patch.object(media, 'connect', return_value=nullcontext(connection)),
                  patch.object(media.pwd, 'getpwnam', return_value=Fake(pw_uid=1000, pw_name='tester')),
                  patch.object(media.pwd, 'getpwuid', return_value=Fake(pw_name='tester')),
                  patch.object(media.time, 'time', return_value=1_000_000),
                  patch.object(media, 'audit')):
                code = media.issue('tester', identifier, iso.name, digest, 1)['code']
                self.assertEqual(len(code), 32)
                self.assertNotIn(code, media.path_for(code).read_text())
                with self.assertRaisesRegex(ValueError, 'atribuído'):
                    media.redeem(code, 1002)
                with patch.object(media.time, 'time', return_value=1_003_600):
                    with self.assertRaisesRegex(ValueError, 'expirado'):
                        media.redeem(code, 1000)
                iso.write_bytes(iso.read_bytes() + b'altered')
                with self.assertRaisesRegex(ValueError, 'mudou'):
                    media.redeem(code, 1000)
                iso.write_bytes(b'\0' * 32769 + b'CD001')
                media.redeem(code, 1000)
                with self.assertRaisesRegex(ValueError, 'usado'):
                    media.redeem(code, 1000)
            self.assertEqual(len(changes), 1)
            disk, flags = changes[0]
            self.assertEqual(flags, 2)
            self.assertEqual(disk.find('source').get('file'), str(iso))
            self.assertEqual(disk.find('target').get('dev'), 'sdb')


if __name__ == '__main__':
    unittest.main(verbosity=2)
