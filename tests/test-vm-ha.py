from contextlib import nullcontext
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import os
import subprocess
import sys
import time
import unittest
import xml.etree.ElementTree as ET


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'packages/linuxbr-boot-tools/files/usr/lib/linuxbr-boot'))
import vm_cluster as ha


def seed():
    cib = ET.fromstring(
        '<cib crm_feature_set="3.20.0" validate-with="pacemaker-4.0" epoch="1" '
        'num_updates="0" admin_epoch="0" have-quorum="1" dc-uuid="1"><configuration>'
        '<crm_config><cluster_property_set id="opts">'
        '<nvpair id="fencing" name="stonith-enabled" value="true"/>'
        '<nvpair id="quorum" name="no-quorum-policy" value="stop"/>'
        '</cluster_property_set></crm_config><nodes/><resources/><constraints/>'
        '</configuration><status/></cib>'
    )
    for number, name in enumerate(('host-a', 'host-b', 'host-c'), start=1):
        identifier = str(number)
        ET.SubElement(cib.find('configuration/nodes'), 'node', id=identifier, uname=name)
        state = ET.SubElement(cib.find('status'), 'node_state', id=identifier, uname=name, in_ccm='true',
                              crmd='online', join='member', expected='member')
        lrm = ET.SubElement(state, 'lrm', id=identifier)
        instances = ET.SubElement(lrm, 'lrm_resources')
        guest = ET.SubElement(instances, 'lrm_resource', id='guest', type='VirtualDomain', provider='heartbeat',
                              attrib={'class': 'ocf'})
        add_history(guest, 'monitor', 1, '7')
        if number == 1:
            fence = ET.SubElement(instances, 'lrm_resource', id='fence-lab', type='fence_dummy',
                                  attrib={'class': 'stonith'})
            add_history(fence, 'monitor', 1, '0')
    fence = ET.SubElement(cib.find('configuration/resources'), 'primitive', id='fence-lab',
                          attrib={'class': 'stonith', 'type': 'fence_dummy'})
    ha.add_values(fence, 'instance_attributes', 'fence-lab-params',
                  {'pcmk_host_list': 'host-a host-b host-c', 'pcmk_host_check': 'static-list'})
    return cib


def add_history(instance, operation, call, result):
    resource = instance.get('id')
    previous = instance.find(f"lrm_rsc_op[@id='{resource}_last_0']")
    if previous is not None:
        instance.remove(previous)
    tick = str(int(time.time()))
    expected = 7 if operation == 'monitor' and result == '7' else 0
    signature = f'1:1:{expected}:9bc05424-de9f-4080-aa3d-02840f3b2bb9'
    ET.SubElement(instance, 'lrm_rsc_op', id=resource + '_last_0', operation=operation, interval='0',
                  attrib={'operation_key': f'{resource}_{operation}_0', 'call-id': str(call),
                          'rc-code': result, 'op-status': '0', 'last-rc-change': tick, 'last-run': tick,
                          'transition-key': signature, 'transition-magic': f'0:{result};{signature}'})


def status(active=None):
    monitor = ET.fromstring(
        '<crm_mon><summary><current_dc present="true" with_quorum="true" name="host-a"/>'
        '</summary><nodes/><resources><resource id="fence-lab" active="true"/>'
        '<resource id="guest" active="false" managed="true"/></resources></crm_mon>'
    )
    for name in ('host-a', 'host-b', 'host-c'):
        ET.SubElement(monitor.find('nodes'), 'node', name=name, online='true', type='member')
    if active:
        guest = monitor.find(".//resource[@id='guest']")
        guest.set('active', 'true')
        ET.SubElement(guest, 'node', name=active)
    return monitor


def registered():
    return ha.add_registration(seed(), {'resource': 'guest', 'nodes': ['host-a', 'host-b'],
                                       'path': '/etc/pacemaker/linuxbr-vms/guest.xml'})


def start_on(cib, host):
    candidate, _ = ha.scheduled_transfer(cib, 'guest', host)
    op = candidate.find(f".//node_state[@uname='{host}']/lrm/lrm_resources/lrm_resource[@id='guest']")
    add_history(op, 'start', 2, '0')
    return candidate


class ClusterSafety(unittest.TestCase):
    def test_registration_uses_an_explicit_eligible_list_and_fencing(self):
        original = seed()
        options = {'resource': 'guest', 'nodes': ['host-a', 'host-b'], 'path': '/etc/pacemaker/linuxbr-vms/guest.xml'}
        new = ha.add_registration(original, options)
        _, metadata = ha.configured_resource(new, 'guest')
        self.assertEqual(metadata['requires'], 'fencing')
        self.assertEqual(metadata['target-role'], 'Stopped')
        self.assertEqual(ha.review(new, status(), 'guest')['nodes'], options['nodes'])
        self.assertIsNone(original.find(".//primitive[@id='guest']"))
        new.set('have-quorum', '0')
        with self.assertRaisesRegex(ValueError, 'quórum'):
            ha.review(new, status(), 'guest')

    def test_transfer_requires_new_successful_stop_and_keeps_resource_stopped_on_failure(self):
        before = start_on(registered(), 'host-a')
        after = registered()
        origin = after.find(".//node_state[@uname='host-a']/lrm/lrm_resources/lrm_resource[@id='guest']")
        operation = ha.review(before, status('host-a'), 'guest')
        for rc in ('1', '0'):
            add_history(origin, 'stop', 9, rc)
            states = [(before, status('host-a')), (after, status()), (after, status())]
            with (patch.object(ha, 'report', side_effect=[operation, {'active': ['host-b']}]),
                  patch.object(ha, 'snapshot', side_effect=states), patch.object(ha, 'node_lock', return_value=nullcontext()),
                  patch.object(ha, 'run') as native, patch.object(ha, 'verify_schedule'),
                  patch.object(ha, 'fence_coverage'), patch.object(ha, 'audit') as event, patch.object(ha, 'commit') as commit):
                if rc != '0':
                    with self.assertRaisesRegex(ValueError, 'não documentou a parada'):
                        ha.transfer('guest', 'host-b', operation['token'])
                    commit.assert_not_called()
                    self.assertIn('interrompida', event.call_args.args[1])
                else:
                    self.assertEqual(ha.transfer('guest', 'host-b', operation['token'])['destination'], 'host-b')
                    new = commit.call_args.args[1]
                    _, metadata = ha.configured_resource(new, 'guest')
                    self.assertEqual(metadata['target-role'], 'Started')
                    self.assertEqual(new.find(".//rsc_location[@node='host-b']").get('score'), 'INFINITY')
                self.assertEqual(native.call_args.args[1:4], ('resource', 'disable', 'guest'))

    def test_retired_destination_or_disabled_fencing_blocks_mutations(self):
        before = registered()
        monitor = status()
        monitor.find(".//node[@name='host-b']").set('standby', 'true')
        self.assertEqual(ha.review(before, monitor, 'guest')['nodes'], ['host-a'])
        before.find(".//nvpair[@name='stonith-enabled']").set('value', 'false')
        with self.assertRaisesRegex(ValueError, 'stonith-enabled'):
            ha.basic_guard(before, monitor)


@unittest.skipUnless(Path('/usr/sbin/crm_simulate').is_file(), 'Pacemaker CLI indisponível')
class NativeScheduler(unittest.TestCase):
    def run_native(self, *args):
        return subprocess.run(args, check=True, capture_output=True, text=True, timeout=30)

    def check_graph(self, cib, *args):
        with TemporaryDirectory() as directory:
            source, graph = Path(directory) / 'cib.xml', Path(directory) / 'evidence.xml'
            ET.ElementTree(cib).write(source, encoding='utf-8')
            self.run_native('/usr/sbin/crm_verify', '--xml-file', str(source))
            self.run_native('/usr/sbin/crm_simulate', '--xml-file', str(source), '--run',
                            '--save-graph', str(graph), *args)
            return ET.parse(graph).getroot()

    def test_fresh_resource_stays_off_then_schedules_only_the_requested_host(self):
        graph = self.check_graph(registered())
        self.assertFalse(any(node.get('operation') == 'start' and
                             node.find("./primitive[@id='guest']") is not None for node in graph.iter('rsc_op')))
        candidate, _ = ha.scheduled_transfer(registered(), 'guest', 'host-b')
        ha.verify_schedule(candidate, 'guest', 'host-b')
        with self.assertRaisesRegex(ValueError, 'não agendaram'):
            ha.verify_schedule(candidate, 'guest', 'host-c')

    def test_loss_of_quorum_refuses_to_schedule_a_new_guest_start(self):
        candidate, _ = ha.scheduled_transfer(registered(), 'guest', 'host-b')
        candidate.set('have-quorum', '0')
        with self.assertRaisesRegex(ValueError, 'não agendaram'):
            ha.verify_schedule(candidate, 'guest', 'host-b')

    def test_failed_host_is_fenced_before_virtual_domain_starts_elsewhere(self):
        before = start_on(registered(), 'host-a')
        graph = self.check_graph(before, '--node-fail=host-a')
        new_start, = [action for action in graph.findall('synapse')
                      if action.find("./action_set/rsc_op[@operation_key='guest_start_0']") is not None]
        operation = new_start.find('./action_set/rsc_op')
        self.assertEqual(operation.get('on_node'), 'host-b')
        fence = new_start.find("./inputs/trigger/crm_event[@operation='stonith']")
        self.assertIsNotNone(fence)
        self.assertEqual(fence.get('on_node'), 'host-a')

    def test_native_monitor_xml_is_accepted(self):
        with TemporaryDirectory() as directory:
            source = Path(directory) / 'cib.xml'
            ET.ElementTree(start_on(registered(), 'host-a')).write(source, encoding='utf-8')

            def run(*arguments):
                return subprocess.run(arguments, check=True, capture_output=True, timeout=10,
                                      env=dict(os.environ, CIB_file=str(source))).stdout

            with patch.object(ha, 'run', side_effect=run):
                record = ha.report('guest')
            self.assertEqual(record['active'], ['host-a'])
            self.assertEqual(record['nodes'], ['host-a', 'host-b'])

    def test_native_cib_accepts_current_delta_and_rejects_repeat(self):
        with TemporaryDirectory() as directory:
            current, delta = Path(directory) / 'cib.xml', Path(directory) / 'delta.xml'
            before = seed()
            ET.ElementTree(before).write(current, encoding='utf-8')
            environment = dict(os.environ, CIB_file=str(current))
            apply = ['/usr/sbin/cibadmin', '--patch', '--xml-file', str(delta)]

            def convert(*arguments, timeout):
                if arguments[0] != ha.PCS:
                    return self.run_native(*arguments).stdout
                self.assertEqual(list(arguments[1:3]), ['cluster', 'cib-push'])
                original = arguments[4].removeprefix('diff-against=')
                result = subprocess.run(['/usr/sbin/crm_diff', '--cib', '--original', original, '--new', arguments[3]],
                                        capture_output=True, timeout=timeout)
                self.assertIn(result.returncode, (0, 1))
                self.assertEqual(ET.fromstring(result.stdout).tag, 'diff')
                delta.write_bytes(result.stdout)
                subprocess.run(apply, capture_output=True, check=True, env=environment, timeout=timeout)

            with patch.object(ha, 'run', side_effect=convert):
                ha.commit(before, registered())
            observed = ET.parse(current).getroot()
            self.assertGreater(int(observed.get('epoch')), int(before.get('epoch')))
            _, settings = ha.configured_resource(observed, 'guest')
            self.assertEqual(settings['target-role'], 'Stopped')
            self.assertEqual(ha.allowed_nodes(observed, 'guest'), {'host-a', 'host-b'})
            stale = subprocess.run(apply, capture_output=True, env=environment, timeout=10)
            self.assertNotEqual(stale.returncode, 0)


if __name__ == '__main__':
    unittest.main()
