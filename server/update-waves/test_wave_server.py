"""Exercise the local deployment contract without installing package fixtures."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from wsgiref.simple_server import make_server

from waves_server import Service, gpg_signer
from device_identity import Authority


CLIENT = Path(__file__).resolve().parents[2] / 'packages/linuxbr-system/files/usr/lib/linuxbr-system'
BOOT = Path(__file__).resolve().parents[2] / 'packages/linuxbr-boot-tools/files/usr/lib/linuxbr-system'
sys.path[:0] = [str(CLIENT), str(BOOT)]
import update_waves
import organization_enrollment
import organization_policy
import organization_machine_policy
import organization_identity
import temporary_operation


class WaveServerTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.service = Service(self.directory / 'waves.sqlite', lambda value: value,
                               'https://waves.example.test')
        self.service.initialize('lab')
        self.admin = self.service.register('ti')
        self.pilot = self.service.register('lab-pilot', 'pilot')
        self.general = self.service.register('lab-general', 'general')
        self.archive = self.directory / 'sample.deb'
        self.build_archive(self.archive, '3:1.2.4-1~linuxbr2')
        self.service.stage('revision-1', [self.archive])
        self.inventory = {'release': '1.1.0', 'free_bytes': 5 * 1024**3, 'reboot_pending': False}

    def build_archive(self, destination, version, arch='amd64'):
        source = self.directory / 'sample/DEBIAN'
        source.mkdir(parents=True, exist_ok=True)
        (source / 'control').write_text(f'Package: linuxbr-qa-sample\nArchitecture: {arch}\nVersion: {version}\n'
                                        'Maintainer: Linux BR QA <qa@example.invalid>\nDescription: Fixture de QA\n')
        subprocess.run(['/usr/bin/dpkg-deb', '--build', source.parent, destination], check=True,
                       stdout=subprocess.DEVNULL)

    def call(self, token, method, path, payload=None, **headers):
        raw = json.dumps(payload).encode() if payload is not None else b''
        environ = {'PATH_INFO': path, 'REQUEST_METHOD': method,
                   'HTTP_AUTHORIZATION': 'Bearer ' + token, 'CONTENT_LENGTH': str(len(raw)),
                   'CONTENT_TYPE': 'application/json', 'wsgi.input': BytesIO(raw), **headers}
        status = []
        answer = b''.join(self.service(environ, lambda code, _: status.append(int(code[:3]))))
        return status[0], json.loads(answer)

    def action(self, action, target, **headers):
        return self.call(self.admin, 'POST', '/v1/admin/action',
                         {'action': action, 'target': target}, **headers)

    def manifest(self, token):
        return self.call(token, 'POST', '/v1/manifest',
                         {'nonce': 'f' * 64, 'inventory': self.inventory})

    def result(self, token, state):
        return self.call(token, 'POST', '/v1/result', {'revision': 'revision-1', 'state': state})

    def test_pilot_result_promotion_pause_and_retirement(self):
        self.assertEqual(self.action('pilot', 'revision-1')[0], 200)
        self.assertEqual(self.manifest(self.general)[1]['waves']['general'], 'paused')
        self.assertEqual(self.result(self.general, 'completed')[0], 409)
        self.assertEqual(self.action('promote', 'revision-1')[0], 400)
        code, pilot = self.manifest(self.pilot)
        self.assertEqual(code, 200)
        self.assertEqual(pilot['nonce'], 'f' * 64)
        self.assertEqual(self.result(self.pilot, 'completed')[0], 200)
        self.assertEqual(self.action('promote', 'revision-1')[0], 200)
        general = self.manifest(self.general)[1]
        self.assertEqual(general['archives'], pilot['archives'])
        self.assertEqual(general['packages'], pilot['packages'])
        self.assertEqual(general['packages'], [{'name': 'linuxbr-qa-sample', 'version': '3:1.2.4-1~linuxbr2',
                                               'architecture': 'amd64', 'sha256': pilot['archives'][0]}])
        self.assertEqual(general['waves']['general'], 'approved')
        self.assertEqual(self.action('pause', 'revision-1')[0], 200)
        self.assertEqual(self.manifest(self.general)[1]['waves']['general'], 'paused')
        self.assertEqual(self.action('resume', 'revision-1')[0], 200)
        self.assertEqual(self.manifest(self.general)[1]['waves']['general'], 'approved')
        self.assertEqual(self.action('retire', 'revision-1')[0], 200)
        self.assertEqual(self.manifest(self.general)[0], 409)

    def test_failed_pilot_is_never_promoted_or_retried(self):
        self.assertEqual(self.action('pilot', 'revision-1')[0], 200)
        self.assertEqual(self.manifest(self.pilot)[0], 200)
        self.assertEqual(self.result(self.pilot, 'failed')[0], 200)
        self.assertEqual(self.result(self.pilot, 'completed')[0], 409)
        self.assertEqual(self.manifest(self.pilot)[0], 409)
        self.assertEqual(self.action('promote', 'revision-1')[0], 400)

    def test_revision_disallows_multiple_versions_and_exposes_package_details(self):
        alternate = self.directory / 'alternate.deb'
        self.build_archive(alternate, '3:1.2.5-1')
        with self.assertRaisesRegex(ValueError, 'uma versão'):
            self.service.stage('invalid', [self.archive, alternate])
        code, payload = self.call(self.admin, 'POST', '/v1/admin/revision-packages', {'revision': 'revision-1'})
        self.assertEqual(code, 200)
        self.assertEqual(payload['packages'][0]['version'], '3:1.2.4-1~linuxbr2')
        self.assertEqual(self.call(self.pilot, 'POST', '/v1/admin/revision-packages', {'revision': 'revision-1'})[0], 401)

    def test_fleet_group_enters_and_leaves_on_inventory_and_metadata(self):
        group = {'action': 'set-fleet-group', 'target': 'atendimento',
                 'criteria': {'edition': 'desktop', 'release': '1.1.0', 'site': 'SP', 'labels': ['financeiro']},
                 'expected_modified': None}
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/action', group)[0], 200)
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/action', group)[0], 409)
        metadata = {'action': 'set-device-attributes', 'target': 'lab-pilot', 'site': 'SP', 'labels': ['financeiro']}
        support = self.service.register('atendente', role='support')
        self.assertEqual(self.call(support, 'POST', '/v1/admin/action', metadata)[0], 403)
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/action', metadata)[0], 200)
        report = {**self.inventory, 'edition': 'desktop'}
        self.assertEqual(self.call(self.pilot, 'POST', '/v1/inventory', {**report, 'labels': ['adulterada']})[0], 400)
        for _ in range(2):
            self.assertEqual(self.call(self.pilot, 'POST', '/v1/inventory', report)[0], 200)
        snapshot = self.call(self.admin, 'GET', '/v1/admin/status')[1]
        self.assertEqual(snapshot['fleet_groups'][0]['members'], ['lab-pilot'])
        self.assertEqual([event['action'] for event in snapshot['fleet_events']], ['fleet-enter'])
        self.assertEqual(self.call(self.pilot, 'POST', '/v1/inventory', {**report, 'release': '1.2.0'})[0], 200)
        snapshot = self.call(self.admin, 'GET', '/v1/admin/status')[1]
        self.assertEqual(snapshot['fleet_groups'][0]['members'], [])
        self.assertEqual([event['action'] for event in snapshot['fleet_events']], ['fleet-exit', 'fleet-enter'])

    def test_critical_reports_deduplicate_and_preserve_linked_ticket(self):
        self.assertEqual(self.action('pilot', 'revision-1')[0], 200)
        self.assertEqual(self.manifest(self.pilot)[0], 200)
        self.assertEqual(self.result(self.pilot, 'failed')[0], 200)
        incident = self.call(self.admin, 'GET', '/v1/admin/status')[1]['incidents'][0]
        support = self.service.register('suporte', role='support')
        release = self.service.register('releases', role='release')
        bind = {'action': 'link-incident', 'target': incident['id'], 'expected_ticket': None, 'ticket': 'TI-512'}
        self.assertEqual(self.call(release, 'POST', '/v1/admin/action', bind)[0], 403)
        self.assertEqual(self.call(support, 'POST', '/v1/admin/action', bind)[0], 200)
        self.assertEqual(self.call(support, 'POST', '/v1/admin/action', bind)[0], 409)
        self.assertEqual(self.result(self.pilot, 'failed')[0], 200)
        self.assertEqual(self.result(self.pilot, 'restored')[0], 200)
        events = self.call(self.admin, 'GET', '/v1/admin/status')[1]['incidents']
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['id'], incident['id'])
        self.assertEqual(events[0]['first_seen'], incident['first_seen'])
        self.assertEqual((events[0]['reports'], events[0]['state'], events[0]['ticket']), (3, 'restored', 'TI-512'))

    def test_temporary_grant_is_bound_to_one_identity_and_one_use(self):
        fields = {'action': 'issue-temporary-grant', 'target': 'lab-pilot', 'username': 'qa', 'uid': 2001,
                  'operation': 'refresh-inventory', 'minutes': 10, 'reason': 'Conferência após atualização'}
        support = self.service.register('auxilio', role='support')
        self.assertEqual(self.call(support, 'POST', '/v1/admin/action', fields)[0], 403)
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/action', dict(fields, operation='shell'))[0], 400)
        status, granted = self.call(self.admin, 'POST', '/v1/admin/action', fields)
        self.assertEqual(status, 200)
        path = '/v1/temporary-operation'
        data = {'uid': 2001, 'username': 'qa', 'verb': 'claim', 'nonce': 'a' * 32, 'id': granted['id']}
        self.assertEqual(self.call(self.general, 'POST', path, data)[0], 409)
        self.assertEqual(self.call(self.pilot, 'POST', path, dict(data, uid=2002))[0], 409)
        self.assertEqual(self.call(self.pilot, 'POST', path, dict(data, username='outra'))[0], 409)
        code, claimed = self.call(self.pilot, 'POST', path, data)
        self.assertEqual((code, claimed['grant']['operation'], claimed['uid']), (200, 'refresh-inventory', 2001))
        self.assertEqual(self.call(self.pilot, 'POST', path, data)[0], 409)
        result = dict(data, verb='result', result='completed')
        self.assertEqual(self.call(self.pilot, 'POST', path, dict(result, nonce='b' * 32))[0], 409)
        self.assertEqual(self.call(self.pilot, 'POST', path, result)[0], 200)
        self.assertEqual(self.call(self.pilot, 'POST', path, result)[0], 409)
        self.assertEqual(self.call(self.admin, 'GET', '/v1/admin/status')[1]['temporary_grants'][0]['state'], 'completed')
        code, second = self.call(self.admin, 'POST', '/v1/admin/action', fields)
        self.assertEqual(code, 200)
        self.assertEqual(self.action('revoke-temporary-grant', second['id'])[0], 200)
        self.assertEqual(self.call(self.pilot, 'POST', path, dict(data, id=second['id']))[0], 409)

    def test_key_transition_tracks_pilot_distribution_and_general_retirement(self):
        old, new = 'A' * 40, 'B' * 40
        start = {'action': 'open-key-transition', 'old': old, 'new': new, 'old_expires': None}
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/action', start)[0], 200)

        def transition():
            return self.call(self.admin, 'GET', '/v1/admin/status')[1]['key_transition']

        def advance():
            data = {'action': 'advance-key-transition', 'expected_modified': transition()['modified'],
                    'signed_publication_confirmed': True}
            return self.call(self.admin, 'POST', '/v1/admin/action', data)[0]

        self.assertEqual(advance(), 409)
        pilot = {**self.inventory, 'archive_keys': [old, new]}
        self.assertEqual(self.call(self.pilot, 'POST', '/v1/inventory', pilot)[0], 200)
        self.assertEqual(advance(), 200)
        self.assertEqual(advance(), 409)
        self.assertEqual(self.call(self.general, 'POST', '/v1/inventory', pilot)[0], 200)
        self.assertEqual(advance(), 200)
        self.assertEqual(advance(), 409)
        for token in (self.pilot, self.general):
            self.assertEqual(self.call(token, 'POST', '/v1/inventory', {**pilot, 'archive_keys': [new]})[0], 200)
        self.assertEqual(advance(), 200)
        self.assertEqual(transition()['phase'], 'retired')

    def test_quarantine_requires_ready_device_and_records_release(self):
        command = {'action': 'request-quarantine', 'target': 'lab-pilot',
                   'expected_id': None, 'reason': 'Revisão de evento de segurança', 'minutes': 15}
        path = '/v1/quarantine'
        want = {'verb': 'status', 'nonce': 'a' * 32, 'enabled': True}
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/action', command)[0], 409)
        self.assertEqual(self.call(self.pilot, 'POST', path, want)[1]['state'], 'none')
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/action', command)[0], 200)
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/action', command)[0], 409)
        self.assertEqual(self.call(self.general, 'POST', path, want)[1]['state'], 'none')
        code, decision = self.call(self.pilot, 'POST', path, want)
        self.assertEqual((code, decision['device'], decision['state'], decision['reason']),
                         (200, 'lab-pilot', 'apply', command['reason']))
        receipt = {'verb': 'receipt', 'id': decision['id'], 'state': 'active'}
        self.assertEqual(self.call(self.general, 'POST', path, receipt)[0], 409)
        self.assertEqual(self.call(self.pilot, 'POST', path, receipt)[0], 200)
        release = {'action': 'release-quarantine', 'target': 'lab-pilot', 'expected_id': decision['id']}
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/action', release)[0], 200)
        self.assertEqual(self.call(self.pilot, 'POST', path, receipt)[0], 409)
        self.assertEqual(self.call(self.pilot, 'POST', path, want)[1]['state'], 'release')
        self.assertEqual(self.call(self.pilot, 'POST', path, dict(receipt, state='released'))[0], 200)
        self.assertTrue(any(row['device'] == 'lab-pilot' and row['client_state'] == 'released'
                            for row in self.call(self.admin, 'GET', '/v1/admin/status')[1]['device_quarantine']))

    def test_enrollment_batch_single_use_retry_and_revocation(self):
        fields = {'action': 'issue-enrollment', 'site': 'Curitiba', 'wave': 'general', 'hours': 1,
                  'devices': ['novo-1', 'novo-2', 'novo-3']}
        issued_at = datetime(2026, 11, 18, 1, tzinfo=timezone.utc)
        with patch('waves_server.now', return_value=issued_at):
            self.assertEqual(self.call(self.pilot, 'POST', '/v1/admin/action', fields)[0], 401)
            code, issued = self.call(self.admin, 'POST', '/v1/admin/action', fields)
            self.assertEqual(code, 200)
            self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/action', fields)[0], 409)
            first, second, third = issued['codes']
            redeem = {'organization': 'lab', 'code': first['code'], 'device_secret': 't' * 43}
            self.assertEqual(self.call('', 'POST', '/v1/enrollment', {**redeem, 'organization': 'other'})[0], 409)
            success = self.call('', 'POST', '/v1/enrollment', redeem)
            self.assertEqual(success, (200, {'organization': 'lab', 'device': 'novo-1', 'wave': 'general', 'site': 'Curitiba'}))
            self.assertEqual(self.call('', 'POST', '/v1/enrollment', redeem), success)
            self.assertEqual(self.call('', 'POST', '/v1/enrollment', {**redeem, 'device_secret': 'x' * 43})[0], 403)
            self.assertEqual(self.action('revoke-enrollment', second['id'])[0], 200)
            self.assertEqual(self.call('', 'POST', '/v1/enrollment', {**redeem, 'code': second['code']})[0], 403)
        with patch('waves_server.now', return_value=issued_at + timedelta(hours=1)):
            self.assertEqual(self.call('', 'POST', '/v1/enrollment', {**redeem, 'code': third['code']})[0], 403)
            status = self.call(self.admin, 'GET', '/v1/admin/status')[1]
            self.assertEqual({row['device']: row['state'] for row in status['enrollment']},
                             {'novo-1': 'used', 'novo-2': 'revoked', 'novo-3': 'expired'})
            self.assertTrue(all('code' not in row and 'code_hash' not in row for row in status['enrollment']))

    def test_window_restricts_authorization_without_blocking_results_or_manual_pause(self):
        operator = self.service.register('release-operator', role='release')
        starts = datetime(2026, 11, 11, 1, tzinfo=timezone.utc)
        ends = starts + timedelta(hours=1)
        local = {'starts_at': '2026-11-10T22:00-03:00', 'ends_at': '2026-11-10T23:00-03:00'}
        expected = {'starts_at': starts.isoformat(), 'ends_at': ends.isoformat()}
        action = {'action': 'set-window', 'target': 'revision-1', 'window': local, 'expected_window': None}
        self.assertEqual(self.call(operator, 'POST', '/v1/admin/action', action)[0], 200)
        self.assertEqual(self.action('pilot', 'revision-1')[0], 200)
        with patch('waves_server.now', return_value=starts - timedelta(seconds=1)):
            self.assertEqual(self.manifest(self.pilot)[1]['waves']['pilot'], 'paused')
            self.assertEqual(self.result(self.pilot, 'completed')[0], 409)
            dashboard = self.call(operator, 'GET', '/v1/admin/status')[1]
            self.assertEqual(dashboard['active']['window_state'], 'scheduled')
            self.assertEqual(dashboard['revisions'][0]['window'], expected)
        with patch('waves_server.now', return_value=starts):
            self.assertEqual(self.manifest(self.pilot)[1]['waves']['pilot'], 'approved')
            self.assertEqual(self.manifest(self.general)[1]['waves']['general'], 'paused')
            self.assertEqual(self.action('pause', 'revision-1')[0], 200)
            self.assertEqual(self.manifest(self.pilot)[1]['waves']['pilot'], 'paused')
            self.assertEqual(self.action('resume', 'revision-1')[0], 200)
        with patch('waves_server.now', return_value=ends - timedelta(seconds=5)):
            _, approved = self.manifest(self.pilot)
            self.assertEqual(approved['waves']['pilot'], 'approved')
            self.assertEqual(approved['maintenance_window'], expected)
            self.assertEqual(approved['expires_at'], ends.isoformat())
            self.assertEqual(update_waves.verify_manifest(approved, 'lab', 'pilot', approved['archives'],
                                                          ends - timedelta(seconds=1)), 'revision-1')
            with self.assertRaisesRegex(ValueError, 'vencida'):
                update_waves.verify_manifest(approved, 'lab', 'pilot', approved['archives'], ends)
        with patch('waves_server.now', return_value=ends):
            self.assertEqual(self.manifest(self.pilot)[1]['waves']['pilot'], 'paused')
            self.assertEqual(self.result(self.pilot, 'completed')[0], 200)
            self.assertEqual(self.action('promote', 'revision-1')[0], 200)
            self.assertEqual(self.manifest(self.general)[1]['waves']['general'], 'paused')
            self.assertEqual(self.action('retire', 'revision-1')[0], 200)
            self.assertEqual(self.manifest(self.pilot)[0], 409)

    def test_window_edit_roles_validation_conflicts_and_legacy_database(self):
        with closing(self.service.connect()) as db, db:
            db.execute('DROP TABLE maintenance_windows')
        self.assertIsNone(self.call(self.admin, 'GET', '/v1/admin/status')[1]['revisions'][0]['window'])
        support = self.service.register('support-operator', role='support')
        operator = self.service.register('release-operator', role='release')
        action = {'action': 'set-window', 'target': 'revision-1', 'expected_window': None}
        local = {'starts_at': '2026-11-10T22:00-03:00', 'ends_at': '2026-11-11T02:00Z'}
        self.assertEqual(self.call(support, 'POST', '/v1/admin/action', dict(action, window=local))[0], 403)
        for bad in (dict(local, starts_at='2026-11-10T22:00'),
                    dict(local, ends_at=local['starts_at']),
                    dict(local, starts_at='2026-02-30T22:00-03:00')):
            self.assertEqual(self.call(operator, 'POST', '/v1/admin/action', dict(action, window=bad))[0], 400)
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/action', dict(action, window=local))[0], 200)
        self.assertEqual(self.call(operator, 'POST', '/v1/admin/action', dict(action, window=local))[0], 409)
        dashboard = self.call(self.admin, 'GET', '/v1/admin/status')[1]
        expected = dashboard['revisions'][0]['window']
        changed = dict(local, ends_at='2026-11-11T03:00Z')
        self.assertEqual(self.call(operator, 'POST', '/v1/admin/action',
                                   dict(action, expected_window=expected, window=changed))[0], 200)
        clear = {'action': 'clear-window', 'target': 'revision-1', 'expected_window': expected}
        self.assertEqual(self.call(operator, 'POST', '/v1/admin/action', clear)[0], 409)
        self.assertEqual(self.call(support, 'POST', '/v1/admin/action', clear)[0], 403)
        dashboard = self.call(self.admin, 'GET', '/v1/admin/status')[1]
        self.assertEqual(self.call(operator, 'POST', '/v1/admin/action',
                                   dict(clear, expected_window=dashboard['revisions'][0]['window']))[0], 200)
        dashboard = self.call(self.admin, 'GET', '/v1/admin/status')[1]
        self.assertIsNone(dashboard['revisions'][0]['window'])
        self.assertEqual([row['action'] for row in dashboard['audit'][:3]],
                         ['clear-window', 'reschedule-window', 'set-window'])
        self.assertTrue(all('revision-1' in row['target'] for row in dashboard['audit'][:3]))
        self.assertEqual(self.action('pilot', 'revision-1')[0], 200)
        self.assertEqual(self.manifest(self.pilot)[1]['waves']['pilot'], 'approved')

    def test_roles_origin_and_inventory(self):
        self.assertEqual(self.call(self.pilot, 'GET', '/v1/admin/status')[0], 401)
        self.assertEqual(self.manifest(self.admin)[0], 401)
        self.assertEqual(self.action('pilot', 'revision-1', HTTP_ORIGIN='https://other.test')[0], 403)
        self.assertEqual(self.call(self.pilot, 'POST', '/v1/inventory', self.inventory)[0], 200)
        code, dashboard = self.call(self.admin, 'GET', '/v1/admin/status')
        self.assertEqual(code, 200)
        device = next(item for item in dashboard['devices'] if item['name'] == 'lab-pilot')
        self.assertEqual(device['free_bytes'], self.inventory['free_bytes'])
        self.assertIsNotNone(device['last_contact'])
        self.assertNotIn('token_hash', device)
        self.assertEqual(self.action('disable-device', 'lab-pilot')[0], 200)
        self.assertEqual(self.manifest(self.pilot)[0], 401)
        auditor = self.service.register('auditor', role='audit')
        self.assertEqual(self.call(auditor, 'GET', '/v1/admin/status')[0], 200)
        self.assertEqual(self.call(auditor, 'POST', '/v1/admin/action',
                                   {'action': 'pilot', 'target': 'revision-1'})[0], 403)
        self.assertEqual(self.call(auditor, 'POST', '/v1/admin/report',
                                   {'request_id': 'a' * 32})[0], 403)

    def test_diagnostics_bound_to_device_and_approved_fields(self):
        self.assertEqual(self.action('diagnostic', 'lab-pilot')[0], 200)
        self.assertEqual(self.action('diagnostic', 'lab-pilot')[0], 409)
        _, pending = self.call(self.pilot, 'GET', '/v1/diagnostic')
        request_id = pending['request_id']
        self.assertIsNone(self.call(self.general, 'GET', '/v1/diagnostic')[1]['request_id'])
        report = {'schema': 1, 'diagnóstico': {'Rede': {'conectividade': 'full'}}}
        packet = {'request_id': request_id, 'report': report}
        self.assertEqual(self.call(self.general, 'POST', '/v1/diagnostic', packet)[0], 409)
        invalid = {'schema': 1, 'diagnóstico': {'Rede': {'senha': 'privada'}}}
        self.assertEqual(self.call(self.pilot, 'POST', '/v1/diagnostic',
                                   dict(packet, report=invalid))[0], 400)
        self.assertEqual(self.call(self.pilot, 'POST', '/v1/diagnostic', packet)[0], 200)
        self.assertEqual(self.call(self.pilot, 'POST', '/v1/diagnostic', packet)[0], 409)
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/report',
                                   {'request_id': request_id}), (200, report))
        self.assertEqual(self.action('delete-diagnostic', request_id)[0], 200)
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/report',
                                   {'request_id': request_id})[0], 404)

    def test_policy_assignment_is_scoped_and_preserves_unknown_required_rule(self):
        rules = [{'id': 'work-folder', 'required': False, 'value': 'Trabalho'},
                 {'id': 'future-rule', 'required': True, 'value': {'setting': 1}}]
        self.service.stage_policy('work-1', rules)
        self.assertEqual(self.call(self.pilot, 'POST', '/v1/policy', {'nonce': 'f' * 64})[0], 409)
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/action',
                                   {'action': 'assign-policy', 'target': 'lab-pilot', 'profile': 'work-1'})[0], 200)
        code, policy = self.call(self.pilot, 'POST', '/v1/policy', {'nonce': 'f' * 64})
        self.assertEqual(code, 200)
        self.assertEqual(policy['kind'], 'organization-policy')
        self.assertEqual(policy['rules'], rules)
        self.assertEqual(policy['device'], 'lab-pilot')
        self.assertEqual(self.call(self.general, 'POST', '/v1/policy', {'nonce': 'f' * 64})[0], 409)
        self.assertEqual(self.action('clear-policy', 'lab-pilot')[0], 200)
        self.assertEqual(self.call(self.pilot, 'POST', '/v1/policy', {'nonce': 'f' * 64})[0], 409)

    def test_policy_validates_known_values_before_staging(self):
        for rules in (
            [{'id': 'work-folder', 'required': False, 'value': '../pessoal'}],
            [{'id': 'store-search', 'required': False, 'value': ['editor\ncomando']}],
            [{'id': 'store-search', 'required': 'yes', 'value': ['editor']}],
            [{'id': 'store-snap', 'required': True, 'value': 'false'}],
        ):
            with self.assertRaises(ValueError):
                self.service.stage_policy('bad', rules)

    def test_simulation_critical_review_and_temporary_delivery_pause(self):
        from datetime import datetime, timedelta, timezone
        self.service.stage_policy('acesso-1', [{'id': 'ssh-access', 'required': True, 'value': False}])
        auditor = self.service.register('auditoria', role='audit')
        code, preview = self.call(auditor, 'POST', '/v1/admin/policy-simulation',
                                  {'device': 'lab-pilot', 'profile': 'acesso-1'})
        self.assertEqual((code, preview['current'], preview['critical']), (200, None, ['ssh-access']))
        fields = {'target': 'lab-pilot', 'profile': 'acesso-1'}
        code, result = self.call(self.admin, 'POST', '/v1/admin/action', dict(fields, action='assign-policy'))
        self.assertEqual((code, result['pending_review']), (200, True))
        self.assertEqual(self.call(self.pilot, 'POST', '/v1/policy', {'nonce': 'a' * 64})[0], 409)
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/action', dict(fields, action='approve-policy'))[0], 403)
        self.assertEqual(self.call(auditor, 'POST', '/v1/admin/action', dict(fields, action='approve-policy'))[0], 200)
        self.assertEqual(self.call(self.pilot, 'POST', '/v1/policy', {'nonce': 'a' * 64})[0], 200)
        instant = datetime.now(timezone.utc)
        expires = instant + timedelta(minutes=30)
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/action', {
            'target': 'lab-pilot', 'action': 'pause-policy', 'reason': 'Manutenção',
            'expires': expires.isoformat(timespec='seconds'),
        })[0], 200)
        self.assertEqual(self.call(self.pilot, 'POST', '/v1/policy', {'nonce': 'a' * 64})[0], 409)
        with patch('waves_server.now', return_value=expires + timedelta(seconds=1)):
            self.assertEqual(self.call(self.pilot, 'POST', '/v1/policy', {'nonce': 'a' * 64})[0], 200)
        interval = {'starts_at': (instant - timedelta(days=1)).isoformat(timespec='seconds'),
                    'ends_at': (instant + timedelta(days=1)).isoformat(timespec='seconds')}
        code, exported = self.call(auditor, 'POST', '/v1/admin/audit-export', interval)
        self.assertEqual((code, exported['kind']), (200, 'linuxbr-organization-audit'))
        self.assertIn('approve-policy', [event['action'] for event in exported['events']])

    def test_custom_health_must_pass_before_promotion(self):
        self.service.stage_health('revision-1', {'services': ['display-manager.service'], 'packages': ['firewalld']})
        self.assertEqual(self.action('pilot', 'revision-1')[0], 200)
        self.assertEqual(self.manifest(self.pilot)[0], 200)
        code, health = self.call(self.pilot, 'POST', '/v1/health-checks',
                                 {'revision': 'revision-1', 'nonce': 'd' * 64})
        self.assertEqual((code, health['checks']['packages']), (200, ['firewalld']))
        self.assertEqual(self.result(self.pilot, 'completed')[0], 409)
        observed = {'services:display-manager.service': True, 'packages:firewalld': True}
        self.assertEqual(self.call(self.pilot, 'POST', '/v1/result', {
            'state': 'completed', 'revision': 'revision-1', 'checks': observed})[0], 200)
        self.assertEqual(self.action('promote', 'revision-1')[0], 200)

    def test_retirement_revokes_managed_access_and_receipt_is_repeatable(self):
        self.assertEqual(self.call(self.pilot, 'GET', '/v1/retirement')[0], 409)
        self.assertEqual(self.action('schedule-retirement', 'lab-pilot')[0], 200)
        self.assertEqual(self.call(self.pilot, 'GET', '/v1/retirement')[1]['state'], 'pending')
        self.assertEqual(self.manifest(self.pilot)[0], 403)
        for _ in range(2):
            status, response = self.call(self.pilot, 'POST', '/v1/retirement', {'confirmed': True})
            self.assertEqual((status, response['state']), (200, 'retired'))
        self.assertEqual(self.manifest(self.pilot)[0], 401)

    def test_diagnostic_access_belongs_to_requester_and_is_revocable(self):
        support = self.service.register('suporte-2', role='support')
        self.assertEqual(self.action('diagnostic', 'lab-pilot')[0], 200)
        pending = self.call(self.pilot, 'GET', '/v1/diagnostic')[1]
        self.assertEqual(pending['requested_by'], 'ti')
        identifier = pending['request_id']
        report = {'schema': 1, 'diagnóstico': {'Rede': {'conectividade': 'full'}}}
        self.assertEqual(self.call(self.pilot, 'POST', '/v1/diagnostic', {
            'request_id': identifier, 'report': report})[0], 200)
        self.assertEqual(self.call(support, 'POST', '/v1/admin/report', {'request_id': identifier})[0], 404)
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/report', {'request_id': identifier})[0], 200)
        self.assertEqual(self.call(self.pilot, 'POST', '/v1/diagnostic', {
            'request_id': identifier, 'revoke': True})[0], 200)
        self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/report', {'request_id': identifier})[0], 404)

    @unittest.skipUnless(os.geteuid() == 0 and all(shutil.which(tool) for tool in ('gpg', 'gpgv', 'openssl')),
                         'A emissão exige GnuPG, OpenSSL e arquivos privados administrativos de teste')
    def test_certificate_rotation_and_temporary_authorization_use_verified_https(self):
        try:
            from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
            Ed25519PrivateKey.generate().public_key().public_bytes_raw()
        except (ImportError, AttributeError):
            self.skipTest('O teste de identidade exige python3-cryptography do Debian 13.')
        ca = self.directory / 'issuer'
        ca.mkdir(mode=0o700)
        openssl = ['openssl', 'req', '-new', '-x509', '-nodes']
        subprocess.run(openssl + ['-newkey', 'ed25519', '-days', '365', '-subj', '/CN=Linux BR QA Device CA',
                       '-addext', 'basicConstraints=critical,CA:TRUE,pathlen:0',
                       '-addext', 'keyUsage=critical,keyCertSign,cRLSign',
                       '-keyout', ca / 'issuer.key', '-out', ca / 'issuer.pem'], check=True, capture_output=True)
        (ca / 'issuer.key').chmod(0o600)
        self.service.identity_authority = Authority(ca)
        tls = self.directory / 'tls.pem'
        tls_key = self.directory / 'tls.key'
        subprocess.run(openssl + ['-newkey', 'rsa:2048', '-days', '2', '-subj', '/CN=localhost',
                       '-addext', 'subjectAltName=IP:127.0.0.1',
                       '-keyout', tls_key, '-out', tls], check=True, capture_output=True)
        home = self.directory / 'organization'
        home.mkdir(mode=0o700)
        self.addCleanup(subprocess.run, ['gpgconf', '--homedir', str(home), '--kill', 'gpg-agent'], capture_output=True)
        gpg = ['gpg', '--homedir', str(home), '--batch', '--pinentry-mode', 'loopback', '--passphrase', '']
        subprocess.run(gpg + ['--quick-generate-key', 'Identidade QA <qa@example.invalid>', 'ed25519', 'sign', '2d'],
                       check=True, capture_output=True)
        listing = subprocess.check_output(gpg + ['--with-colons', '--fingerprint'], text=True)
        fingerprint = next(line.split(':')[9] for line in listing.splitlines() if line.startswith('fpr:'))
        keyring = self.directory / 'organization.gpg'
        keyring.write_bytes(subprocess.check_output(gpg + ['--export', fingerprint]))
        self.service.signer = gpg_signer(str(home), fingerprint)
        token_path = self.directory / 'device-token'
        token_path.write_text(self.pilot, encoding='ascii')
        token_path.chmod(0o600)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(tls, tls_key)
        server = make_server('127.0.0.1', 0, self.service)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        config = {'schema': 1, 'organization': 'lab', 'device': 'lab-pilot', 'wave': 'pilot',
                  'endpoint': f'https://127.0.0.1:{server.server_port}', 'ca_file': str(tls), 'token_file': str(token_path)}
        local = self.directory / 'identity.json'
        try:
            with (patch.multiple(update_waves, DIRECTORY=self.directory, KEYRING=keyring),
                  patch.multiple(organization_identity, STATE=local, LOCK=self.directory / '.identity-test.lock')):
                first = datetime.now(timezone.utc)
                enrolled = organization_identity.renew(config, enable=True)
                self.assertEqual(enrolled['state'], 'valid')
                self.assertEqual(local.stat().st_mode & 0o777, 0o600)
                identity = organization_identity.saved(config)['active']
                self.assertEqual(organization_identity.status(config)['fingerprint'], enrolled['fingerprint'])
                self.assertEqual(self.call(self.pilot, 'POST', '/v1/inventory', self.inventory)[0], 401)
                headers = organization_identity.proof_headers(config, 'POST', '/v1/inventory', self.inventory, identity)
                self.assertEqual(json.loads(update_waves.request(config, 'POST', '/v1/inventory', self.inventory,
                                                                 device_headers=headers)), {'ok': True})
                with self.assertRaises(update_waves.HttpStatusError) as replayed:
                    update_waves.request(config, 'POST', '/v1/inventory', self.inventory, device_headers=headers)
                self.assertEqual(replayed.exception.status, 401)
                fields = {'action': 'issue-temporary-grant', 'target': 'lab-pilot', 'username': 'qa', 'uid': 2777,
                          'operation': 'refresh-inventory', 'minutes': 5, 'reason': 'Teste após cadastro'}
                code, issued = self.call(self.admin, 'POST', '/v1/admin/action', fields)
                self.assertEqual(code, 200)
                account = {'username': 'qa', 'uid': 2777}
                preview = temporary_operation.fetch_grants(config, account, 'list', 'a' * 32)
                self.assertEqual(preview[0]['id'], issued['id'])
                claim = temporary_operation.fetch_grants(config, account, 'claim', 'b' * 32, issued['id'])[0]
                temporary_operation.execute(config, account, issued['id'], 'b' * 32, claim)
                status = self.call(self.admin, 'GET', '/v1/admin/status')[1]
                self.assertEqual(status['temporary_grants'][0]['state'], 'completed')
                future = first + timedelta(days=22)
                with patch('waves_server.now', return_value=future):
                    self.assertEqual(self.call(self.admin, 'GET', '/v1/admin/status')[1]['device_certificates'][0]['state'], 'renew')
                    successor = organization_identity.renew(config, instant=future)
                    self.assertNotEqual(successor['fingerprint'], enrolled['fingerprint'])
                    obsolete = organization_identity.proof_headers(config, 'POST', '/v1/inventory', self.inventory, identity, future)
                    with self.assertRaises(update_waves.HttpStatusError) as retired:
                        update_waves.request(config, 'POST', '/v1/inventory', self.inventory, device_headers=obsolete)
                    self.assertEqual(retired.exception.status, 401)
                    fresh = organization_identity.proof_headers(config, 'POST', '/v1/inventory', self.inventory, instant=future)
                    self.assertEqual(json.loads(update_waves.request(config, 'POST', '/v1/inventory', self.inventory,
                                                                   device_headers=fresh)), {'ok': True})
                    replacement = self.service.reset_device_credential('lab-pilot')
                    self.assertEqual(self.call(self.pilot, 'POST', '/v1/inventory', self.inventory)[0], 401)
                    self.assertEqual(self.call(replacement, 'POST', '/v1/inventory', self.inventory)[0], 200)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)

    @unittest.skipUnless(all(shutil.which(tool) for tool in ('gpg', 'gpgv', 'openssl')),
                         'GnuPG e OpenSSL são necessários')
    def test_client_authorizes_over_https_and_refuses_offline_pause(self):
        home = self.directory / 'gnupg'
        home.mkdir(mode=0o700)
        gpg = ['gpg', '--homedir', str(home), '--batch', '--pinentry-mode', 'loopback', '--passphrase', '']
        self.addCleanup(subprocess.run, ['gpgconf', '--homedir', str(home), '--kill', 'gpg-agent'],
                        capture_output=True)
        subprocess.run(gpg + ['--quick-generate-key', 'Wave Lab <wave@example.test>', 'ed25519', 'sign', '1d'],
                       check=True, capture_output=True)
        lines = subprocess.check_output(gpg + ['--with-colons', '--fingerprint'], text=True).splitlines()
        fingerprint = next(line.split(':')[9] for line in lines if line.startswith('fpr:'))
        self.service.signer = gpg_signer(str(home), fingerprint)
        certificate, tls_key, keyring, config, token_file = [self.directory / name for name in
            ('ca.pem', 'tls.key', 'trusted.gpg', 'config.json', 'device-token')]
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                        '-subj', '/CN=localhost', '-addext', 'subjectAltName=IP:127.0.0.1',
                        '-keyout', str(tls_key), '-out', str(certificate)],
                       check=True, capture_output=True)
        keyring.write_bytes(subprocess.check_output(gpg + ['--export']))
        token_file.write_text(self.pilot, encoding='ascii')
        token_file.chmod(0o600)
        self.action('pilot', 'revision-1')
        server = make_server('127.0.0.1', 0, self.service)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, tls_key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        config.write_text(json.dumps({'schema': 1, 'organization': 'lab', 'device': 'lab-pilot',
                                     'wave': 'pilot', 'endpoint': f'https://127.0.0.1:{server.server_port}',
                                     'ca_file': str(certificate), 'token_file': str(token_file)}),
                          encoding='utf-8')
        try:
            with (patch.multiple(update_waves, DIRECTORY=self.directory, CONFIG=config, KEYRING=keyring),
                  patch.object(update_waves, 'trusted_file', side_effect=lambda path, **_: path.read_bytes())):
                instant = datetime.now(timezone.utc)
                self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/action',
                    {'action': 'set-window', 'target': 'revision-1', 'expected_window': None, 'window': {
                        'starts_at': (instant - timedelta(minutes=1)).isoformat(timespec='seconds'),
                        'ends_at': (instant + timedelta(minutes=1)).isoformat(timespec='seconds'),
                    }})[0], 200)
                self.assertEqual(update_waves.authorize([str(self.archive)]), 'revision-1')
                if os.geteuid() == 0:
                    fields = {'action': 'issue-enrollment', 'site': 'laboratorio', 'wave': 'pilot', 'hours': 1,
                              'devices': ['enrolled-qa']}
                    enrollment_code = self.call(self.admin, 'POST', '/v1/admin/action', fields)[1]['codes'][0]['code']
                    installed = self.directory / 'new-device.json'
                    pending = self.directory / 'pending.json'
                    secret = self.directory / 'new-device-token'
                    with patch.multiple(organization_enrollment, DIRECTORY=self.directory, CONFIG=installed,
                                        KEYRING=keyring, CA=certificate, CREDENTIAL=secret, PENDING=pending,
                                        LOCK=self.directory / 'enrollment.lock', read_config=lambda: None):
                        device = organization_enrollment.enroll('lab', f'https://127.0.0.1:{server.server_port}',
                                                                enrollment_code, True)
                    self.assertEqual(device['device'], 'enrolled-qa')
                    self.assertEqual(secret.stat().st_mode & 0o777, 0o600)
                    self.assertFalse(pending.exists())
                    self.assertEqual(json.loads(installed.read_bytes())['device'], 'enrolled-qa')
                    self.assertEqual(self.call(secret.read_text().strip(), 'POST', '/v1/inventory', self.inventory)[0], 200)
                rules = [{'id': 'work-folder', 'required': False, 'value': 'Trabalho'},
                         {'id': 'store-snap', 'required': True, 'value': False}]
                self.service.stage_policy('profile-1', rules)
                self.assertEqual(self.call(self.admin, 'POST', '/v1/admin/action',
                    {'action': 'assign-policy', 'target': 'lab-pilot', 'profile': 'profile-1'})[0], 200)
                client_config = update_waves.read_config()
                profile = update_waves.decode_manifest(update_waves.request(
                    client_config, 'POST', '/v1/policy', {'nonce': 'e' * 64}))
                self.assertEqual(organization_policy.validate(
                    profile, client_config, 'e' * 64, update_waves.datetime.now(update_waves.timezone.utc))['rules'], rules)
                machine_policy = self.directory / 'store-optional-sources.json'
                machine_state = self.directory / 'organization-machine'
                with (patch.multiple(organization_machine_policy, POLICY=machine_policy, STATE=machine_state,
                                     OWNER=os.geteuid()),
                      patch.object(organization_machine_policy.os, 'geteuid', return_value=0)):
                    reviewed = organization_machine_policy.command(['preview'])
                    self.assertTrue(reviewed['can_apply'])
                    self.assertEqual(reviewed['rules_sha256'], organization_machine_policy.fingerprint(profile))
                    applied = organization_machine_policy.command(
                        ['apply', reviewed['revision'], reviewed['rules_sha256']])
                    self.assertEqual(applied['managed'], {'store-snap': False})
                    self.assertEqual(json.loads(machine_policy.read_bytes()), {'snap': False})
                    self.assertEqual(organization_machine_policy.command(['restore'])['managed'], {})
                    self.assertFalse(machine_policy.exists())
                self.action('pause', 'revision-1')
                with self.assertRaisesRegex(ValueError, 'pausada'):
                    update_waves.authorize([str(self.archive)])
                server.shutdown()
                server.server_close()
                with self.assertRaisesRegex(ValueError, 'contactar'):
                    update_waves.authorize([str(self.archive)])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


if __name__ == '__main__':
    unittest.main()
