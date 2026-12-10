"""Check local recovery for device security and parse the native USBGuard rules."""

import ctypes
import ctypes.util
from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1] / 'packages'
sys.path[:0] = [str(ROOT / 'linuxbr-system/files/usr/lib/linuxbr-system'),
                str(ROOT / 'linuxbr-boot-tools/files/usr/lib/linuxbr-system')]
import fido_login as fido
import organization_quarantine as quarantine
import usb_classes as usb


ORIGIN = 'pam://fixture'
EXAMPLE = 'qa:' + ('Y' * 32) + '=' + ',' + ('A' * 86) + '==,es256,+presence+pin'


class HardwareLogin(unittest.TestCase):
    def test_mapping_requires_same_identity_touch_and_pin(self):
        self.assertEqual(fido.checked_mapping('qa', EXAMPLE), EXAMPLE.split(':', 1)[1])
        for variant in (EXAMPLE.replace('qa:', 'qd:'), EXAMPLE.replace('+pin', ''), EXAMPLE.replace('+presence', ''),
                        EXAMPLE + '\nother:hash'):
            with self.subTest(variant=variant), self.assertRaises(ValueError):
                fido.checked_mapping('qa', variant)

    def test_sddm_patch_reversible_and_aborts_on_foreign_edit(self):
        original = '#%PAM-1.0\nauth requisite pam_nologin.so\n@include common-auth\n@include common-account\n'
        changed = fido.patch_pam(original, ORIGIN, True)
        self.assertIn('pinverification=1 userpresence=1 userverification=0', changed)
        self.assertEqual(fido.patch_pam(changed, ORIGIN, True), changed)
        self.assertEqual(fido.patch_pam(changed, ORIGIN, False), original)
        with self.assertRaises(ValueError):
            fido.patch_pam(changed.replace('pinverification=1', 'pinverification=0'), ORIGIN, False)

    def test_native_pam_selected_and_password_routes_are_exclusive(self):
        location = ctypes.util.find_library('pam')
        if not location:
            self.skipTest('Linux-PAM é necessário')
        pam = ctypes.CDLL(location)
        if not hasattr(pam, 'pam_start_confdir'):
            self.skipTest('Linux-PAM com diretório de configuração de teste é necessário')
        callback = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p)
        conversation = callback(lambda *_: 19)

        class PamConversation(ctypes.Structure):
            _fields_ = [('conversation', callback), ('data', ctypes.c_void_p)]

        pam.pam_start_confdir.argtypes = [ctypes.c_char_p, ctypes.c_char_p, ctypes.POINTER(PamConversation),
                                         ctypes.c_char_p, ctypes.POINTER(ctypes.c_void_p)]
        pam.pam_authenticate.argtypes = [ctypes.c_void_p, ctypes.c_int]
        pam.pam_end.argtypes = [ctypes.c_void_p, ctypes.c_int]
        with tempfile.TemporaryDirectory() as directory, patch.object(fido, 'GROUP', 'root'):
            base = Path(directory)
            authentication = PamConversation(conversation, None)
            native = base / 'test-linuxbr-fido'
            module = fido.pam_block(ORIGIN).replace('auth substack common-auth', f'auth substack {base / "common-auth"}')
            fido_line = fido.authentication(fido.KEYS, ORIGIN)

            def check(user, fido_works, password_works):
                (base / 'common-auth').write_text('auth requisite pam_' + ('permit' if password_works else 'deny') + '.so\n')
                native.write_text(module.replace(fido_line, 'auth required pam_' + ('permit' if fido_works else 'deny') + '.so') + '\n')
                state = ctypes.c_void_p()
                self.assertEqual(pam.pam_start_confdir(native.name.encode(), user.encode(), ctypes.byref(authentication),
                                                        os.fsencode(base), ctypes.byref(state)), 0)
                result = pam.pam_authenticate(state, 0)
                pam.pam_end(state, result)
                return result == 0

            self.assertTrue(check('root', True, False))
            self.assertFalse(check('root', False, True))
            self.assertTrue(check('nobody', False, True))
            self.assertFalse(check('nobody', True, False))


class UsbPolicy(unittest.TestCase):
    def devices(self):
        return usb.decode_inventory(
            '2: allow id 0123:5678 name "Braille USB" hash "' + ('X' * 43) + '=" via-port "1-1" with-interface { ff:00:01 }\n'
            '3: allow id 1221:9119 name "Teclado" hash "' + ('Y' * 43) + '=" via-port "1-2" with-interface { 03:01:01 03:01:02 }\n'
            '4: allow id 7654:fece name "Armazenamento" hash "' + ('Z' * 43) + '=" via-port "1-3" with-interface { 08:06:50 }\n'
        )

    def test_adds_requested_inventory_exception_and_preserves_keyboard(self):
        braille, keyboard, _ = self.devices()
        selection = {'classes': ['storage', 'vendor'], 'exceptions': [braille['token']], 'mixed': True}
        reviewed = usb.plan(selection, self.devices())
        self.assertEqual(set(reviewed['protected']), {braille['token'], keyboard['token']})
        self.assertEqual(reviewed['rules'].splitlines()[-2], 'block with-interface one-of { 08:*:* ff:*:* }')
        self.assertEqual(reviewed['rules'].splitlines()[-1], 'allow')
        with self.assertRaisesRegex(ValueError, 'Reconecte'):
            usb.plan(selection, [keyboard])
        self.assertNotEqual(usb.plan(dict(selection, mixed=False), self.devices())['token'], reviewed['token'])
        with self.assertRaises(ValueError):
            usb.plan(dict(selection, classes=['storage\nallow']), self.devices())

    @unittest.skipUnless(shutil.which('usbguard-rule-parser'), 'O parser nativo USBGuard é necessário')
    def test_native_parser_accepts_complete_policy(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(usb, 'RUNTIME', Path(directory)):
            proposal = usb.plan({'classes': list(usb.ALLOWED), 'exceptions': [], 'mixed': True}, self.devices())
            usb.valid_rules(proposal['rules'])
            self.assertFalse((Path(directory) / '.rules-check').exists())


class QuarantinePolicy(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.path = Path(workspace.name) / 'state.json'
        self.enterContext(patch.object(quarantine, 'STATE', self.path))
        self.config = {'device': 'sample', 'endpoint': 'https://management.local', 'organization': 'qa'}
        instant = datetime.now(timezone.utc)
        self.decision = {'state': 'apply', 'reason': 'Análise de segurança da estação', 'operator': 'qa',
                         'id': 'f' * 32, 'expires': (instant + timedelta(minutes=10)).isoformat()}

    @unittest.skipUnless(os.geteuid() == 0, 'O diário do teste precisa de propriedade administrativa')
    def test_requires_management_receipt_and_reverts_on_error(self):
        with (patch.object(quarantine, 'authorization', return_value=self.decision),
              patch.object(quarantine, 'set_rules') as apply,
              patch.object(quarantine, 'remove_rules') as revert,
              patch.object(quarantine, 'receipt', side_effect=[OSError('Sem canal'), None]) as contact):
            with self.assertRaisesRegex(OSError, 'Sem canal'):
                quarantine.synchronize(self.config, '198.18.0.2')
        apply.assert_called_once_with(self.config, '198.18.0.2')
        revert.assert_called_once()
        self.assertEqual([row.args[-1] for row in contact.call_args_list], ['active', 'failed'])
        self.assertEqual(quarantine.load(self.path)['phase'], 'failed')

    @unittest.skipUnless(os.geteuid() == 0, 'O diário do teste precisa de propriedade administrativa')
    def test_expired_lease_opens_network_even_if_management_is_unreachable(self):
        quarantine.save(self.path, {**self.decision, 'phase': 'active', 'expires': datetime.now(timezone.utc).isoformat()})
        with (patch.object(quarantine, 'authorization', side_effect=OSError('Sem canal')),
              patch.object(quarantine, 'remove_rules') as revert):
            with self.assertRaises(OSError):
                quarantine.synchronize(self.config, '198.18.0.2')
        revert.assert_called_once()
        self.assertEqual(quarantine.load(self.path)['phase'], 'released')

    @unittest.skipUnless(os.geteuid() == 0 and all(shutil.which(tool) for tool in ('unshare', 'nft', 'ip')),
                         'O ensaio de tráfego usa namespaces, nftables e iproute2')
    def test_native_firewall_retains_only_management_connection_and_reverts(self):
        baseline = os.stat('/proc/self/ns/net').st_ino
        command = ['/usr/bin/unshare', '--net', sys.executable, '-B', __file__, '--network-probe', str(baseline)]
        output = subprocess.run(command, check=False, text=True, capture_output=True, timeout=25)
        if output.returncode and 'unshare failed: Operation not permitted' in output.stderr and not output.stdout:
            self.skipTest('O laboratório não permite criar um namespace de rede')
        self.assertEqual(output.returncode, 0, output.stdout + output.stderr)
        self.assertIn('Network isolation and rollback verified', output.stdout)


ADMIN_PORT = 31443
OTHER_PORT = 31444
ADMIN_IP = '198.18.0.2'
LOCAL_IP = '198.18.0.1'


def net(*arguments):
    subprocess.run([shutil.which('ip'), *map(str, arguments)], check=True, capture_output=True, timeout=5)


def peer():
    # The caller moves the peer interface into this namespace after the readiness line.
    print('ready', flush=True)
    if not sys.stdin.buffer.readline():
        return 1
    net('link', 'set', 'qa-peer', 'up')
    net('addr', 'add', ADMIN_IP + '/24', 'dev', 'qa-peer')
    with socket.socket() as service, socket.socket() as other:
        for server, port in ((service, ADMIN_PORT), (other, OTHER_PORT)):
            server.bind((ADMIN_IP, port))
            server.listen(6)
        print('serving', flush=True)
        if not sys.stdin.buffer.readline():
            return 1
    return 0


def private_probe(initial_inode):
    if str(os.stat('/proc/self/ns/net').st_ino) == initial_inode:
        raise RuntimeError('O ensaio requer um namespace de rede separado.')
    with subprocess.Popen(['/usr/bin/unshare', '--net', sys.executable, '-B', __file__, '--network-peer'],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as remote:
        try:
            if remote.stdout.readline().strip() != 'ready':
                raise RuntimeError('O segundo namespace de rede não foi iniciado.')
            net('link', 'add', 'qa-local', 'type', 'veth', 'peer', 'name', 'qa-peer')
            net('link', 'set', 'qa-peer', 'netns', remote.pid)
            net('link', 'set', 'qa-local', 'up')
            net('addr', 'add', LOCAL_IP + '/24', 'dev', 'qa-local')
            remote.stdin.write('start\n')
            remote.stdin.flush()
            if remote.stdout.readline().strip() != 'serving':
                raise RuntimeError('O serviço de teste não foi iniciado.')

            def can_connect(port, ordinary=False):
                code = ('import socket,sys; '
                        f'socket.create_connection(("{ADMIN_IP}",int(sys.argv[1])),timeout=0.8).close()')
                result = subprocess.run([sys.executable, '-c', code, str(port)],
                                        user=65534 if ordinary else None, group=65534 if ordinary else None,
                                        check=False, capture_output=True, timeout=2)
                return result.returncode == 0

            assert can_connect(ADMIN_PORT) and can_connect(OTHER_PORT) and can_connect(ADMIN_PORT, ordinary=True)
            config = {'endpoint': f'https://management.example:{ADMIN_PORT}'}
            quarantine.set_rules(config, '2001:db8::2', check=True)
            quarantine.set_rules(config, ADMIN_IP)
            try:
                assert quarantine.isolated() and can_connect(ADMIN_PORT)
                assert not can_connect(OTHER_PORT) and not can_connect(ADMIN_PORT, ordinary=True)
            finally:
                quarantine.remove_rules()
            assert not quarantine.isolated() and can_connect(OTHER_PORT) and can_connect(ADMIN_PORT, ordinary=True)
            print('Network isolation and rollback verified', flush=True)
            remote.stdin.write('stop\n')
            remote.stdin.flush()
            return remote.wait(timeout=3)
        finally:
            if remote.poll() is None:
                remote.kill()


if __name__ == '__main__':
    if sys.argv[1:2] == ['--network-probe']:
        raise SystemExit(private_probe(sys.argv[2]))
    if sys.argv[1:2] == ['--network-peer']:
        raise SystemExit(peer())
    unittest.main(verbosity=2)
