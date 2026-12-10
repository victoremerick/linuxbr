#!/usr/bin/python3
"""Exercise the first-use 802.1X D-Bus path against an isolated virtual Wi-Fi lab."""

import argparse
import base64
import os
from pathlib import Path
import ssl
import stat
import subprocess
import sys
import time
from types import SimpleNamespace

sys.path.insert(0, '/usr/lib/linuxbr-system')
import initial_setup_service as first_use


SSID = 'Linux BR Empresa QA'
INTERFACE = 'staqa'
SERVER = 'radius.qa.example.org'
KEYFILES = Path('/etc/NetworkManager/system-connections')


def run(*args):
    return subprocess.check_output(args, encoding='utf-8', timeout=50).strip()


def wait_for(probe, seconds=45):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        result = probe()
        if result:
            return result
        time.sleep(.5)
    raise AssertionError('A etapa do ensaio excedeu o tempo esperado.')


def connections():
    return set(run('nmcli', '-g', 'UUID', 'connection', 'show').splitlines())


def keyfiles():
    return set(KEYFILES.glob('*.nmconnection'))


def linked():
    address = run('nmcli', '-g', 'IP4.ADDRESS', 'device', 'show', INTERFACE)
    return address.startswith('192.0.2.')


def reconnected(uuid):
    active = run('nmcli', '-t', '-f', 'UUID,DEVICE', 'connection', 'show', '--active')
    return f'{uuid}:{INTERFACE}' in active.splitlines() and linked()


def access_point(setup):
    def available():
        state = setup.call('networks', {})
        return next((row for row in state['wifi'] if row['name'] == SSID and row['key'] == 'wpa-eap'), None)
    run('nmcli', 'device', 'wifi', 'rescan', 'ifname', INTERFACE)
    return wait_for(available)


def setup_args(ap, password, method, name, ca):
    return {'device': ap['device'], 'access_point': ap['path'], 'password': password,
            'enterprise': {'identity': 'linuxbr-wifi-qa', 'method': method, 'server': name, 'ca': ca}}


def verify_profile(uuid, method, baseline, certificate):
    updated = keyfiles() - baseline
    assert len(updated) == 1, 'Esperava um perfil persistente.'
    file = updated.pop()
    metadata = file.stat()
    assert metadata.st_uid == 0 and stat.S_IMODE(metadata.st_mode) == 0o600, 'Permissões do perfil Wi-Fi.'
    assert run('nmcli', '-g', '802-1x.eap', 'connection', 'show', uuid) == method
    assert run('nmcli', '-g', '802-1x.domain-match', 'connection', 'show', uuid) == SERVER
    assert run('nmcli', '-g', '802-1x.phase2-auth', 'connection', 'show', uuid) == 'mschapv2'
    dbus, bus, _ = first_use.network_api()
    settings = dbus.Interface(bus.get_object(first_use.NETWORK, first_use.NETWORK_PATH + '/Settings'),
                              first_use.NETWORK + '.Settings')
    path = settings.GetConnectionByUuid(uuid, timeout=5)
    saved = dbus.Interface(bus.get_object(first_use.NETWORK, path), first_use.NETWORK + '.Settings.Connection')
    stored_ca = bytes(saved.GetSettings(timeout=5)['802-1x']['ca-cert'])
    if stored_ca.startswith(b'file://'):
        location = Path(os.fsdecode(stored_ca[7:].rstrip(b'\0'))).resolve()
        assert location.is_relative_to(KEYFILES.resolve()), f'CA fora do diretório persistente: {location}'
        stored_ca = location.read_bytes()
    assert stored_ca == certificate, 'A CA persistida precisa corresponder à autoridade fornecida.'
    assert 'wpa_state=COMPLETED' in run('wpa_cli', '-i', INTERFACE, 'status')
    assert linked(), 'O NetworkManager precisava completar também a configuração IPv4.'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace', type=Path)
    args = parser.parse_args()
    if os.getuid() != 0 or 'linuxbr.wifi.qa=1' not in Path('/proc/cmdline').read_text().split():
        parser.error('Execute apenas na máquina virtual dedicada ao laboratório.')
    workspace = args.workspace
    setup = first_use.Setup(SimpleNamespace(next=1))
    pem = (workspace/'ca.crt').read_bytes()
    ca = base64.b64encode(pem).decode('ascii')
    certificate = ssl.PEM_cert_to_DER_cert(pem.decode('ascii'))
    password = (workspace/'user-secret').read_text().strip()
    baseline, disk_baseline = connections(), keyfiles()
    material_baseline = set(KEYFILES.iterdir())
    ap = access_point(setup)
    print('SSID anunciado por hostapd e classificado como 802.1X pelo primeiro uso.', flush=True)

    for name, trust, reason in [(f'incorreto.{SERVER}', ca, 'nome diferente do certificado'),
                                (SERVER, '', 'autoridade ausente da confiança do sistema')]:
        profile = setup_args(ap, password, 'peap', name, trust)
        try:
            setup.call('wifi', profile)
        except ValueError as error:
            assert 'Não foi possível autenticar' in str(error), str(error)
        else:
            raise AssertionError('O perfil 802.1X incompatível conseguiu conectar.')
        assert connections() == baseline and set(KEYFILES.iterdir()) == material_baseline
        assert not linked()
        print(f'RECUSA PASS — {reason}. Nenhum perfil de conexão gravado.', flush=True)
        ap = access_point(setup)

    for method in ('peap', 'ttls'):
        status = setup.call('wifi', setup_args(ap, password, method, SERVER, ca))
        assert 'Wi-Fi conectada' in status['status'] and status['internet'] is False, status
        new = connections() - baseline
        assert len(new) == 1
        uuid = new.pop()
        verify_profile(uuid, method, disk_baseline, certificate)
        print(f'{method.upper()} PASS — RADIUS aceitou a autenticação, o DHCP entregou IPv4 e o perfil persistiu com modo 0600.',
              flush=True)
        run('systemctl', 'stop', 'NetworkManager.service')
        run('systemctl', 'restart', 'wpa_supplicant.service')
        run('systemctl', 'start', 'NetworkManager.service')
        wait_for(lambda: reconnected(uuid))
        verify_profile(uuid, method, disk_baseline, certificate)
        print(f'{method.upper()} PASS — Perfil e CA recarregados após reiniciar o NetworkManager e o supplicant. Reconectou automaticamente.',
              flush=True)
        if method == 'peap':
            run('nmcli', 'connection', 'delete', 'uuid', uuid)
            run('wpa_cli', '-i', INTERFACE, 'pmksa_flush')
            wait_for(lambda: not linked())
            ap = access_point(setup)


if __name__ == '__main__':
    main()
