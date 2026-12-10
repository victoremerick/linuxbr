"""Attach and verify a NoCloud profile on a libvirt guest."""

import base64
from datetime import datetime, timezone
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET

from virtualization_backend import child
from virtualization_guest_access import agent
from virtualization_transfer import upload


CLOUD = '{https://linuxbr.local/vm-cloud-init}profile'
HOSTNAME = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')
MAC = re.compile(r'(?:[a-f0-9]{2}:){5}[a-f0-9]{2}')


def public_key(value):
    from cryptography.exceptions import UnsupportedAlgorithm
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat, load_ssh_public_key

    fields = value.strip().split()
    if len(fields) < 2 or len(fields[1]) > 8192:
        raise ValueError('Informe uma chave pública SSH no formato OpenSSH.')
    try:
        packed = load_ssh_public_key((' '.join(fields[:2])).encode('ascii'))
        return packed.public_bytes(Encoding.OpenSSH, PublicFormat.OpenSSH).decode('ascii')
    except (ValueError, UnicodeError, UnsupportedAlgorithm) as error:
        raise ValueError('Informe uma chave pública SSH válida. Use o arquivo .pub da conta.') from error


def settings(value):
    hostname = value['hostname'].strip().lower()
    if not HOSTNAME.fullmatch(hostname):
        raise ValueError('Informe um nome simples com letras, números ou hífens.')
    mac = value['mac'].lower()
    if not MAC.fullmatch(mac) or int(mac[:2], 16) & 1:
        raise ValueError('Selecione um adaptador virtual com endereço MAC unicast.')
    key = public_key(value['key']) if value['key'].strip() else ''
    profile = {'hostname': hostname, 'mac': mac, 'dhcp': bool(value['dhcp']), 'key': key,
               'address': '', 'gateway': '', 'dns': []}
    if profile['dhcp']:
        return profile
    try:
        address = ipaddress.IPv4Interface(value['address'].strip())
        gateway = ipaddress.IPv4Address(value['gateway'].strip()) if value['gateway'].strip() else None
        dns = [ipaddress.ip_address(item.strip()) for item in value['dns'].split(',') if item.strip()]
    except (ipaddress.AddressValueError, ipaddress.NetmaskValueError, ValueError) as error:
        raise ValueError('Use um endereço IPv4 com prefixo, um gateway IPv4 e servidores DNS válidos.') from error
    if (address.ip.is_loopback or address.ip.is_multicast or address.ip.is_unspecified or
            address.network.prefixlen < 31 and address.ip in (address.network.network_address, address.network.broadcast_address)):
        raise ValueError('O endereço precisa identificar um convidado IPv4 na sub-rede informada.')
    if gateway and (gateway not in address.network or gateway == address.ip or gateway.is_multicast or
                    address.network.prefixlen < 31 and gateway in (address.network.network_address, address.network.broadcast_address)):
        raise ValueError('O gateway precisa ser outro endereço válido da mesma sub-rede IPv4.')
    if len(dns) > 6 or any(item.is_unspecified or item.is_multicast for item in dns):
        raise ValueError('Informe até seis endereços DNS unicast válidos.')
    return dict(profile, address=str(address), gateway=str(gateway or ''), dns=[str(item) for item in dns])


def seed_records(profile, instance):
    user = {'hostname': profile['hostname'], 'preserve_hostname': False}
    if profile['key']:
        user['ssh_authorized_keys'] = [profile['key']]
    meta = {'instance-id': instance, 'local-hostname': profile['hostname']}
    adapter = {'match': {'macaddress': profile['mac']}, 'dhcp4': profile['dhcp']}
    if not profile['dhcp']:
        adapter['addresses'] = [profile['address']]
        if profile['gateway']:
            adapter['routes'] = [{'to': '0.0.0.0/0', 'via': profile['gateway']}]
        if profile['dns']:
            adapter['nameservers'] = {'addresses': profile['dns']}
    net = {'version': 2, 'ethernets': {'linuxbr': adapter}}
    return {'user-data': '#cloud-config\n' + json.dumps(user), 'meta-data': json.dumps(meta),
            'network-config': json.dumps(net)}


def build_seed(folder, profile, instance):
    executable = shutil.which('xorriso')
    if not executable:
        raise ValueError('Ative o componente de virtualização com xorriso para preparar a mídia NoCloud.')
    root = folder / 'seed'
    root.mkdir(mode=0o700)
    for name, content in seed_records(profile, instance).items():
        (root / name).write_text(content + '\n', encoding='utf-8')
    path = folder / 'cidata.iso'
    result = subprocess.run([executable, '-as', 'mkisofs', '-quiet', '-V', 'CIDATA', '-R', '-J',
                             '-o', str(path), str(root)], capture_output=True, text=True, timeout=30, check=False)
    if result.returncode or not path.is_file() or path.stat().st_size > 4 * 1024 ** 2:
        raise ValueError('A ferramenta não conseguiu produzir a mídia NoCloud.')
    return path


def exclusive_media_target(root):
    used = {node.get('dev') for node in root.findall('devices/disk/target')}
    target = next(('sd' + character for character in 'cdefghijklmnopqrstuvwxyz' if 'sd' + character not in used), None)
    if not target:
        raise ValueError('A VM precisa de uma posição SATA livre para a mídia NoCloud.')
    return target


def populate(manager, identifier, pooled, data):
    profile = settings(data)
    manager.editable(identifier)
    root = ET.fromstring(manager.xml(identifier))
    if root.find('metadata/' + CLOUD) is not None:
        raise ValueError('Retire a mídia NoCloud anterior antes de preparar outro perfil.')
    nic = [node for node in root.findall('devices/interface/mac') if node.get('address', '').lower() == profile['mac']]
    if len(nic) != 1:
        raise ValueError('O endereço MAC selecionado não corresponde à configuração atual da VM.')
    if pooled == 'linuxbr-vm-state':
        raise ValueError('Selecione um local de discos e mídias da VM.')
    target = exclusive_media_target(root)
    pool = manager.connection.storagePoolLookupByName(pooled)
    token = uuid.uuid4().hex
    instance = 'linuxbr-' + token
    volume_name = f'linuxbr-ci-{uuid.UUID(identifier).hex}-{token}.iso'
    with tempfile.TemporaryDirectory(prefix='linuxbr-nocloud-', dir='/dev/shm') as directory:
        path = build_seed(Path(directory), profile, instance)
        volume_spec = ET.Element('volume')
        child(volume_spec, 'name', volume_name)
        child(volume_spec, 'capacity', path.stat().st_size, unit='bytes')
        destination = child(volume_spec, 'target')
        child(destination, 'format', type='raw')
        manager.volume_permissions(destination)
        volume = pool.createXML(ET.tostring(volume_spec, encoding='unicode'), 0)
        try:
            upload(manager, volume, path)
            devices = root.find('devices')
            disk = child(devices, 'disk', type='file', device='cdrom')
            child(disk, 'driver', name='qemu', type='raw')
            child(disk, 'source', file=volume.path())
            child(disk, 'target', dev=target, bus='sata')
            child(disk, 'readonly')
            metadata = root.find('metadata')
            if metadata is None:
                metadata = child(root, 'metadata')
            key_digest = hashlib.sha256(profile['key'].encode()).hexdigest() if profile['key'] else ''
            child(metadata, CLOUD, instance=instance, hostname=profile['hostname'], mac=profile['mac'],
                  address=profile['address'], gateway=profile['gateway'], key_sha256=key_digest,
                  dns=','.join(profile['dns']), target=target, pool=pooled, volume=volume_name)
            manager.replace_xml(identifier, ET.tostring(root, encoding='unicode'))
        except Exception:
            from virtualization_lab import cleanup
            cleanup(manager, [volume])
            raise
    return instance


def remove(manager, identifier):
    manager.editable(identifier)
    root = ET.fromstring(manager.xml(identifier))
    record = root.find('metadata/' + CLOUD)
    if record is None:
        raise ValueError('A VM não tem um perfil NoCloud registrado.')
    name = record.get('volume', '')
    if not re.fullmatch(f'linuxbr-ci-{uuid.UUID(identifier).hex}-[0-9a-f]{{32}}\\.iso', name):
        raise ValueError('A identidade da mídia foi modificada no editor avançado.')
    pool = manager.connection.storagePoolLookupByName(record.get('pool'))
    volume = pool.storageVolLookupByName(name)
    devices = root.find('devices')
    matches = []
    for disk in devices.findall("disk[@device='cdrom']"):
        source, target = disk.find('source'), disk.find('target')
        if source is not None and target is not None and source.get('file') == volume.path() and target.get('dev') == record.get('target'):
            matches.append(disk)
    if len(matches) != 1:
        raise ValueError('A configuração da mídia foi alterada. Confira o dispositivo no editor avançado.')
    devices.remove(matches[0])
    root.find('metadata').remove(record)
    manager.replace_xml(identifier, ET.tostring(root, encoding='unicode'))
    from virtualization_lab import cleanup
    return cleanup(manager, [volume])


def status_file(manager, identifier):
    root = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
    key = hashlib.sha256(f'{manager.uri}|{identifier}'.encode()).hexdigest()
    return root / 'linuxbr/virtualization-cloud-init' / (key + '.json')


def overview(manager, identifier):
    record = ET.fromstring(manager.xml(identifier)).find('metadata/' + CLOUD)
    saved = status_file(manager, identifier)
    last = {}
    try:
        if not saved.is_symlink() and saved.stat().st_size <= 8192:
            last = json.loads(saved.read_text(encoding='utf-8'))
            if not isinstance(last, dict) or record is None or last.get('instance') != record.get('instance'):
                last = {}
    except (OSError, ValueError):
        pass
    return {'profile': dict(record.attrib) if record is not None else None, 'last': last,
            'active': bool(manager.domain(identifier).isActive())}


def guest_status(domain):
    started = agent(domain, 'guest-exec', {'path': '/usr/bin/cloud-init', 'arg': ['status', '--format', 'json'],
                                          'capture-output': True})
    end = time.monotonic() + 15
    while time.monotonic() < end:
        response = agent(domain, 'guest-exec-status', {'pid': started['pid']})
        if response.get('exited'):
            raw = response.get('out-data', '')
            if not isinstance(raw, str) or len(raw) > 32768:
                raise ValueError('O estado de cloud-init retornou um registro inesperado.')
            data = json.loads(base64.b64decode(raw, validate=True))
            state = data.get('status') if isinstance(data, dict) else None
            return state if state in ('done', 'running', 'error', 'degraded', 'disabled', 'not run') else 'unknown'
        time.sleep(0.2)
    raise ValueError('A consulta ao cloud-init excedeu o prazo.')


def read_guest_file(domain, path, maximum):
    handle = agent(domain, 'guest-file-open', {'path': path, 'mode': 'r'})
    try:
        content = agent(domain, 'guest-file-read', {'handle': handle, 'count': maximum + 1})
        data = base64.b64decode(content['buf-b64'], validate=True)
        if len(data) > maximum:
            raise ValueError('O perfil de cloud-init no convidado excede o tamanho esperado.')
        return data.decode('utf-8')
    finally:
        agent(domain, 'guest-file-close', {'handle': handle})


def verify_delivery(manager, identifier):
    from store_sources import atomic_write

    state = overview(manager, identifier)
    profile = state['profile']
    if not state['active'] or not profile:
        raise ValueError('Inicie a VM com a mídia NoCloud antes de verificar a entrega.')
    domain = manager.domain(identifier)
    status = guest_status(domain)
    instance = read_guest_file(domain, '/var/lib/cloud/data/instance-id', 160).strip()
    delivery = instance == profile['instance']
    key = hostname = network = network_settings = None
    if delivery:
        actual = agent(domain, 'guest-get-host-name').get('host-name', '').rstrip('.').lower()
        hostname = actual == profile['hostname'] or actual.startswith(profile['hostname'] + '.')
        if profile['key_sha256']:
            raw = read_guest_file(domain, '/var/lib/cloud/instance/user-data.txt', 16384)
            data = json.loads(raw.split('\n', 1)[1]) if raw.startswith('#cloud-config\n') else {}
            keys = data.get('ssh_authorized_keys', []) if isinstance(data, dict) else []
            key = any(isinstance(value, str) and hashlib.sha256(value.encode()).hexdigest() == profile['key_sha256']
                      for value in keys)
        addresses = agent(domain, 'guest-network-get-interfaces')
        actual_ips = {(value.get('ip-address'), value.get('prefix')) for item in addresses
                      if item.get('hardware-address', '').lower() == profile['mac']
                      for value in item.get('ip-addresses', []) if value.get('ip-address-type') == 'ipv4'}
        if profile['address']:
            address = ipaddress.IPv4Interface(profile['address'])
            network = (str(address.ip), address.network.prefixlen) in actual_ips
        else:
            network = any(value and not ipaddress.IPv4Address(value).is_link_local for value, _ in actual_ips)
        try:
            config = json.loads(read_guest_file(domain, '/var/lib/cloud/instance/network-config.json', 32768))
            interfaces = config.get('network', config).get('ethernets', {}).values()
            adapter = next((item for item in interfaces if item.get('match', {}).get('macaddress') == profile['mac']), {})
            mode = bool(adapter.get('dhcp4')) == (not profile['address'])
            address = not profile['address'] or profile['address'] in adapter.get('addresses', [])
            route = not profile['gateway'] or any(
                item.get('via') == profile['gateway'] and item.get('to') in ('default', '0.0.0.0/0')
                for item in adapter.get('routes', []))
            servers = not profile['dns'] or set(profile['dns'].split(',')) <= set(adapter.get('nameservers', {}).get('addresses', []))
            network_settings = bool(adapter) and mode and address and route and servers
        except Exception:
            pass
    result = {'instance': profile['instance'], 'checked_at': datetime.now(timezone.utc).isoformat(), 'status': status,
              'received': delivery, 'hostname': hostname, 'key': key, 'ipv4': network, 'network_settings': network_settings}
    path = status_file(manager, identifier)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    atomic_write(path, json.dumps(result).encode(), 0o600)
    return result
