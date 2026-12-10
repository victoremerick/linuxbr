from contextlib import contextmanager
from ipaddress import ip_address
import os
import shutil
import socket
import ssl
import struct
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired, run
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'packages/linuxbr-system/files/usr/lib/linuxbr-system'))
import network_details as backend
import network_advanced as advanced


class DetailsTests(unittest.TestCase):
    def test_multiple_devices_and_ipv6(self):
        rows = backend.parse_devices('GENERAL.DEVICE:enp1s0\nGENERAL.TYPE:ethernet\nGENERAL.STATE:100 (connected)\nGENERAL.HWADDR:AA:BB:CC:DD:EE:FF\nIP6.ADDRESS[1]:2001:db8::1/64\nIP6.ADDRESS[2]:fe80::1/64\nIP4.DNS[1]:1.1.1.1\nGENERAL.DEVICE:wlan0\nGENERAL.STATE:30 (disconnected)\nGENERAL.CONNECTION:--\n')
        self.assertEqual(len(rows), 2)
        details = dict(backend.fields(rows[0]))
        self.assertEqual(details['Endereço físico (MAC)'], 'AA:BB:CC:DD:EE:FF')
        self.assertEqual(details['Endereços IPv6'], '2001:db8::1/64\nfe80::1/64')
        self.assertEqual(details['Estado'], 'Conectado')
        self.assertEqual(dict(backend.fields(rows[1]))['Estado'], 'Desconectado')
        self.assertEqual(dict(backend.fields(rows[1]))['Conexão'], 'Não disponível')

    def test_names_and_unknown_data(self):
        rows = backend.parse_devices('GENERAL.DEVICE:tun0\nGENERAL.CONNECTION:VPN: escritório\\teste\nGENERAL.TYPE:tun\n')
        self.assertEqual(rows[0]['GENERAL.CONNECTION'], 'VPN: escritório\\teste')
        self.assertEqual(dict(backend.fields(rows[0]))['Estado'], 'Não disponível')
        self.assertEqual(backend.parse_devices(''), [])

    def test_dhcp_and_dns(self):
        data = {'DHCP4.OPTION[1]': 'dhcp_server_identifier = 192.168.1.1',
                'IP4.DNS[1]': '1.1.1.1', 'IP4.DNS[2]': '8.8.8.8'}
        fields = dict(backend.fields(data))
        self.assertEqual(fields['Servidor DHCP IPv4'], '192.168.1.1')
        self.assertEqual(fields['Servidores DNS IPv4'], '1.1.1.1\n8.8.8.8')

    def test_wifi_escaped_name_routes_and_mask(self):
        wifi=backend.wifi_details('*:Escritório\\: principal:5180 MHz:72:WPA2:AA\\:BB\\:CC\\:DD\\:EE\\:FF\n')
        self.assertEqual(wifi['WIFI.SSID'],'Escritório: principal')
        self.assertEqual(wifi['WIFI.BSSID'],'AA:BB:CC:DD:EE:FF')
        fields=dict(backend.fields(dict(wifi,**{'GENERAL.TYPE':'wifi','IP4.ADDRESS[1]':'192.0.2.4/24','IP4.ROUTE[1]':'dst = 0.0.0.0/0, nh = 192.0.2.1, mt = 100'})))
        self.assertEqual(fields['Máscaras IPv4'],'255.255.255.0')
        self.assertIn('Rota padrão → 192.0.2.1',fields['Rotas IPv4'])
        with self.assertRaises(ValueError):backend.reconnect_command({'GENERAL.DEVICE':'--bad'})

    def test_dns_failure_and_gateway_timeout_are_independent(self):
        adapter = {'GENERAL.DEVICE': 'wlan0', 'GENERAL.STATE': '100 (connected)',
                   'IP4.ADDRESS[1]': '192.0.2.20/24', 'IP4.GATEWAY': '192.0.2.1'}
        reply = [TimeoutExpired('ping', 4), CompletedProcess([], 0, 'limited\n'), CompletedProcess([], 2)]
        with (patch.object(backend, 'inventory', return_value=[adapter]),
              patch.object(backend.shutil, 'which', return_value='/usr/bin/ping'),
              patch.object(backend.subprocess, 'run', side_effect=reply) as run):
            rows, connectivity = backend.connectivity_check('wlan0')
        self.assertEqual(connectivity, 'limited')
        self.assertIn('pode bloquear', dict(rows)['Gateway IPv4'])
        self.assertIn('não encontrou', dict(rows)['DNS'])
        self.assertIn('wlan0', run.call_args_list[0].args[0])

    def test_captive_portal_skips_external_dns_check(self):
        adapter = {'GENERAL.DEVICE': 'wlan0', 'GENERAL.STATE': '100', 'IP4.ADDRESS[1]': '192.0.2.20/24'}
        with (patch.object(backend, 'inventory', return_value=[adapter]),
              patch.object(backend.subprocess, 'run', return_value=CompletedProcess([], 0, 'portal\n')) as run):
            rows, connectivity = backend.connectivity_check('wlan0')
        self.assertEqual(connectivity, 'portal')
        self.assertNotIn('DNS', dict(rows))
        run.assert_called_once()


class AdvancedNetworkTests(unittest.TestCase):
    PROFILE = 'f765bf41-94c8-48a7-af73-c19f6f5fa730'
    CLONE = '209f2fb3-ce03-44f7-b104-789dc9ad0b4a'

    def test_dot_fallback_needs_permission_and_certified_hostname(self):
        server = ip_address('192.0.2.53')
        connected = Mock()
        connected.__enter__ = Mock(return_value=connected)
        connected.__exit__ = Mock(return_value=False)
        packet = struct.pack('!6H', 42, 0x8180, 1, 1, 0, 0)
        protect = Mock()
        protect.__enter__ = Mock(return_value=protect)
        protect.__exit__ = Mock(return_value=False)
        protect.recv.side_effect = [b'\0\x0c', packet]
        context = Mock()
        context.wrap_socket.return_value = protect
        with (patch.object(advanced.socket, 'create_connection', return_value=connected),
              patch.object(advanced.ssl, 'create_default_context', return_value=context),
              patch.object(advanced.secrets, 'randbits', return_value=42)):
            result = advanced.probe_dns(server, 'dns.example.org', 'example.org', 'yes')
        self.assertEqual(result['mode'], 'tls')
        context.wrap_socket.assert_called_once_with(connected, server_hostname='dns.example.org')
        fallback_socket = Mock()
        fallback_socket.__enter__ = Mock(return_value=fallback_socket)
        fallback_socket.__exit__ = Mock(return_value=False)
        fallback_socket.recv.return_value = packet
        with (patch.object(advanced.socket, 'create_connection', side_effect=OSError),
              patch.object(advanced.socket, 'socket', return_value=fallback_socket) as plain,
              patch.object(advanced.secrets, 'randbits', return_value=42)):
            self.assertEqual(advanced.probe_dns(server, 'dns.example.org', 'example.org', 'yes')['mode'], 'failed')
            plain.assert_not_called()
            self.assertEqual(advanced.probe_dns(server, 'dns.example.org', 'example.org', 'opportunistic')['mode'], 'fallback')
            fallback_socket.connect.assert_called_once_with(('192.0.2.53', 53))

    @unittest.skipUnless(shutil.which('openssl'), 'OpenSSL precisa estar disponível')
    def test_dot_accepts_a_matching_certificate_and_rejects_a_mismatched_name(self):
        with tempfile.TemporaryDirectory() as directory, socket.socket() as listener:
            cert, key = Path(directory) / 'cert.pem', Path(directory) / 'key.pem'
            config = Path(directory) / 'openssl.cnf'
            config.write_text('[req]\ndistinguished_name=dn\n[dn]\n', encoding='utf-8')
            run(['openssl', 'req', '-config', config, '-x509', '-newkey', 'rsa:2048', '-nodes', '-days', '1',
                 '-subj', '/CN=dns.lab.example', '-addext', 'subjectAltName=DNS:dns.lab.example',
                 '-keyout', key, '-out', cert], check=True, capture_output=True, timeout=12)
            service = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            service.load_cert_chain(cert, key)
            trust = ssl.create_default_context(cafile=cert)
            listener.bind(('127.0.0.1', 0))
            listener.settimeout(4)
            listener.listen(2)
            errors = []

            def respond():
                for _ in range(2):
                    try:
                        connection, _ = listener.accept()
                        with connection:
                            connection.settimeout(4)
                            with service.wrap_socket(connection, server_side=True) as stream:
                                size, = struct.unpack('!H', advanced.receive_exact(stream, 2))
                                query = advanced.receive_exact(stream, size)
                                result = (query[:2] + struct.pack('!5H', 0x8180, 1, 1, 0, 0) + query[12:]
                                          + bytes.fromhex('c00c00010001000000050004c0000207'))
                                stream.sendall(struct.pack('!H', len(result)) + result)
                    except OSError as error:
                        errors.append(error)

            worker = threading.Thread(target=respond, daemon=True)
            worker.start()
            with (patch.object(advanced, 'DOT_PORT', listener.getsockname()[1]),
                  patch.object(advanced.ssl, 'create_default_context', return_value=trust)):
                good = advanced.probe_dns(ip_address('127.0.0.1'), 'dns.lab.example', 'lab.example', 'yes')
                bad = advanced.probe_dns(ip_address('127.0.0.1'), 'other.lab.example', 'lab.example', 'yes')
            worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertEqual(good['mode'], 'tls')
            self.assertEqual(bad['mode'], 'failed')
            self.assertEqual(len(errors), 1)
            self.assertIsInstance(errors[0], ssl.SSLError)

    def test_ipv6_results_keep_router_advertisements_separate(self):
        def query(*args):
            family = 4 if args[0] == '-4' else 6
            address = '192.0.2.7' if family == 4 else '2001:db8::1'
            if args[1] == 'address':
                return [{'addr_info': [{'local': address}]}]
            return [{'dst': 'default', 'dev': 'eth0', 'protocol': 'ra' if family == 6 else 'dhcp'}]
        with (patch.object(advanced, 'ip_json', side_effect=query),
              patch.object(advanced, 'address_lookup', side_effect=[['192.0.2.10'], ['2001:db8::2']]),
              patch.object(advanced, 'ping_target', side_effect=[True, False])):
            rows = advanced.compare_ip('eth0', 'example.org')
        self.assertTrue(rows[4]['reachable'])
        self.assertFalse(rows[6]['reachable'])
        self.assertEqual(rows[6]['advertisement'], 'Rota anunciada pelo roteador presente')
        self.assertEqual(rows[6]['dns'], ['2001:db8::2'])

    def test_vpn_trial_applies_only_to_temporary_clone_then_rechecks_saved_profile(self):
        event = []
        @contextmanager
        def checkpoint(**_):
            event.append('begin')
            yield
            event.append('rollback')
        def nmcli(*args, **_):
            event.append(args)
            return self.CLONE if args[0] == '-g' else ''
        values = advanced.vpn_values('10.1.40.17/24,fd00::/64', 'corp.example.org')
        baseline = {field: '' for field in values}
        baseline.update({'ipv4.method': 'manual', 'ipv6.method': 'manual'})
        with (patch.object(advanced, 'checkpoint', checkpoint), patch.object(advanced, 'nmcli', side_effect=nmcli),
              patch.object(advanced, 'active_vpn_profile', return_value={'interface': 'vpn0'}),
              patch.object(advanced, 'vpn_test', return_value=[{'via_vpn': True}]),
              patch.object(advanced, 'active_dns_route', return_value=True),
              patch.object(advanced, 'fields', side_effect=lambda _, fields: {key: baseline[key] for key in fields}),
              patch.object(advanced, 'change') as change):
            tested = advanced.vpn_trial(self.PROFILE, '10.1.40.17/24,fd00::/64', 'corp.example.org', '10.1.40.1')
            change.assert_called_once_with(self.CLONE, values, temporary=True)
            self.assertTrue(tested['ok'])
            self.assertIn('rollback', event)
            advanced.vpn_save(tested)
            self.assertEqual(change.call_args.args, (self.PROFILE, values))
            baseline['ipv6.method'] = 'disabled'
            with self.assertRaisesRegex(ValueError, 'propriedades da VPN mudaram'):
                advanced.vpn_save(tested)
        self.assertEqual(values['ipv4.routes'], '10.1.40.0/24')
        self.assertEqual(values['ipv6.dns-search'], '~corp.example.org')

    def test_ipv4_only_vpn_sets_the_domain_on_the_enabled_family(self):
        methods = {'ipv4.method': 'manual', 'ipv6.method': 'disabled'}
        self.assertEqual(advanced.vpn_values('10.1.40.17/24', 'corp.example.org', methods), {
            'ipv4.routes': '10.1.40.0/24',
            'ipv4.dns-search': '~corp.example.org',
            'ipv4.never-default': 'yes',
        })
        with self.assertRaisesRegex(ValueError, 'Ative IPv6'):
            advanced.vpn_values('fd00::/64', 'corp.example.org', methods)

    def test_plugin_vpn_uses_the_tunnel_address_instead_of_the_base_device(self):
        profile = dict(id=self.PROFILE, kind='vpn', interface='eth0')
        interfaces = [
            {'ifname': 'eth0', 'addr_info': [{'local': '192.0.2.51'}]},
            {'ifname': 'vpn0', 'addr_info': [{'local': '2001:db8:1::3'}]},
        ]
        with (patch.object(advanced, 'nmcli', side_effect=['', '2001:db8:1::3/64']),
              patch.object(advanced, 'ip_json', return_value=interfaces)):
            self.assertEqual(advanced.vpn_interface(profile), 'vpn0')

    def test_checkpoint_waits_for_the_original_profile_to_finish_activating(self):
        dbus, manager = Mock(), Mock()
        manager.CheckpointCreate.return_value = '/checkpoint'
        manager.CheckpointRollback.return_value = {'/device': 0}
        original = f'{self.PROFILE}:eth0'
        reserve = f'{self.CLONE}:wlan0:activated'
        responses = [f'{original}:activated\n{reserve}', f'{original}:activating\n{reserve}', f'{original}:activated']
        with (patch.object(advanced, 'network_manager', return_value=(dbus, None, manager)),
              patch.object(advanced, 'nmcli', side_effect=responses) as nmcli,
              patch.object(advanced, 'sleep') as pause):
            with advanced.checkpoint(('eth0',)):
                manager.CheckpointRollback.assert_not_called()
            manager.CheckpointRollback.assert_called_once_with('/checkpoint', timeout=20)
            self.assertEqual(nmcli.call_count, 3)
            self.assertEqual(nmcli.call_args.args[-2:], ('show', '--active'))
            pause.assert_called_once_with(.2)

    def test_checkpoint_reports_if_reactivation_is_not_confirmed(self):
        dbus, manager = Mock(), Mock()
        manager.CheckpointRollback.return_value = {'/device': 0}
        with (patch.object(advanced, 'network_manager', return_value=(dbus, None, manager)),
              patch.object(advanced, 'activated_profiles', side_effect=[{self.PROFILE}, set()]),
              patch.object(advanced, 'monotonic', side_effect=[0, 25])):
            with self.assertRaisesRegex(ValueError, 'reativação dos perfis originais'):
                with advanced.checkpoint():
                    pass

    def test_vlan_needs_reachable_destination_and_always_deletes_test_profile(self):
        outputs = [[{'ifname': 'eth0', 'mtu': 1500, 'link_type': 'ether'}],
                   [{'ifname': 'vlan-42', 'mtu': 1400, 'linkinfo': {'info_data': {'id': 42}}}]]
        with (patch.object(advanced, 'ip_json', side_effect=outputs), patch.object(advanced, 'nmcli') as execute,
              patch.object(advanced, 'address_lookup', side_effect=[['192.0.2.3'], []]),
              patch.object(advanced, 'selected_route', return_value={'dev': 'vlan-42'}),
              patch.object(advanced, 'ping_target', return_value=True)):
            tested = advanced.vlan_trial('eth0', 'vlan-42', 42, 1400, 'example.org')
            self.assertTrue(tested['ok'])
            self.assertEqual(execute.call_args_list[0].args[:4], ('connection', 'add', 'save', 'no'))
            self.assertEqual(execute.call_args_list[-1].args[:3], ('connection', 'delete', 'uuid'))
        with self.assertRaisesRegex(ValueError, 'alcançável'):
            advanced.vlan_save(dict(tested, ok=False))

    def test_fallback_checks_traffic_on_the_reserve_and_reverts_preference_on_failure(self):
        pairs = ({'interface': 'eth0'}, {'interface': 'wlan0'})
        known = {'ipv4.route-metric': '300', 'ipv6.route-metric': '400'}
        event = []
        @contextmanager
        def checkpoint(devices):
            event.append(devices)
            yield
            event.append('restaurado')
        with (patch.object(advanced, 'fallback_pair', return_value=pairs) as authorize,
              patch.object(advanced, 'checkpoint', checkpoint), patch.object(advanced, 'fields', return_value=known),
              patch.object(advanced, 'address_lookup', side_effect=[['192.0.2.8'], []]),
              patch.object(advanced, 'selected_route', side_effect=[{'dev': 'eth0'}, {'dev': 'wlan0'}]),
              patch.object(advanced, 'ping_target', return_value=True), patch.object(advanced, 'nmcli') as run,
              patch.object(advanced, 'change', side_effect=[None, ValueError('falha ao salvar'), None]) as change):
            tested = advanced.fallback_trial(self.PROFILE, self.CLONE, False, 'example.org')
            self.assertTrue(tested['ok'])
            self.assertEqual(event, [('eth0', 'wlan0'), 'restaurado'])
            self.assertEqual(run.call_args.args[-2:], ('disconnect', 'eth0'))
            authorize.assert_called_once_with(self.PROFILE, self.CLONE, False)
            with self.assertRaisesRegex(ValueError, 'falha ao salvar'):
                advanced.fallback_save(tested)
            self.assertEqual(change.call_args.args, (self.CLONE, known))

    def test_window_shows_five_sections_and_comparison_without_command_output(self):
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QApplication
        from network_advanced_page import AdvancedNetwork

        os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
        app = QApplication.instance() or QApplication([])
        profile = {'id': self.PROFILE, 'kind': 'ethernet', 'name': 'Rede de ensaio', 'interface': 'enp1s0'}
        device = {'GENERAL.DEVICE': 'enp1s0', 'GENERAL.TYPE': 'ethernet', 'GENERAL.CONNECTION': 'Rede de ensaio'}
        snapshot = {4: dict(addresses=['192.0.2.8'], dns=['192.0.2.53'], route='enp1s0', gateway='192.0.2.1', default=True, reachable=True),
                    6: dict(addresses=['2001:db8::1'], dns=['2001:db8::2'], route='enp1s0', gateway='fe80::1', default=True,
                            reachable=False, advertisement='Rota anunciada pelo roteador presente')}
        with (patch.object(advanced, 'profile_list', return_value=[profile]),
              patch.object(backend, 'inventory', return_value=[device]),
              patch.object(advanced, 'compare_ip', return_value=snapshot) as probe):
            window = AdvancedNetwork('enp1s0')
            window.show()
            for _ in range(100):
                if window.job is None:
                    break
                QTest.qWait(10)
            self.assertEqual(window.pages.count(), 5)
            window.diagnostics.actions[0].click()
            for _ in range(100):
                if window.diagnostics.job is None:
                    break
                QTest.qWait(10)
            output = window.diagnostics.output.toPlainText()
            self.assertIn('Rota anunciada', output)
            self.assertIn('IPv4', output)
            self.assertIn('IPv6', output)
            self.assertEqual(window.dns.profile.currentData(), self.PROFILE)
            probe.assert_called_once_with('enp1s0', 'example.org')
            folder = os.environ.get('LINUXBR_NETWORK_EVIDENCE')
            if folder:
                self.assertTrue(window.grab().save(str(Path(folder) / 'diagnostico-ipv4-ipv6.png')))
                window.pages.setCurrentWidget(window.dns)
                window.dns.mode.setCurrentIndex(1)
                app.processEvents()
                self.assertTrue(window.grab().save(str(Path(folder) / 'dns-por-perfil.png')))
            window.close()


if __name__ == '__main__':
    unittest.main()
