"""Review and verify network policies without parsing human-oriented command output."""

from contextlib import contextmanager
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import socket
import ssl
import struct
import subprocess
from time import monotonic, sleep
import uuid

from network_details import split_escaped


INTERFACE = re.compile(r'[A-Za-z0-9_.:-]{1,15}')
DNS_LABEL = re.compile(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?')
TYPES = {'802-3-ethernet', '802-11-wireless', 'ethernet', 'wifi', 'vpn', 'wireguard', 'tun', 'vlan'}
PHYSICAL = {'802-3-ethernet', '802-11-wireless', 'ethernet', 'wifi'}
DOT_PORT = 853


def command(*argv, timeout=12):
    try:
        result = subprocess.run(argv, capture_output=True, text=True, errors='replace',
                                env=dict(os.environ, LC_ALL='C.UTF-8'), timeout=timeout)
    except (OSError, subprocess.SubprocessError) as error:
        raise ValueError(f'Não foi possível consultar {Path(argv[0]).name}.') from error
    if result.returncode:
        raise ValueError(result.stderr.strip()[-1200:] or f'A operação de {Path(argv[0]).name} foi recusada.')
    return result.stdout.strip()


def nmcli(*argv, timeout=12):
    return command('/usr/bin/nmcli', *argv, timeout=timeout)


def profile_list():
    rows = []
    for line in nmcli('-t', '--escape', 'yes', '-f', 'UUID,TYPE,NAME,DEVICE', 'connection', 'show').splitlines():
        parts = split_escaped(line)
        if len(parts) == 4 and parts[1] in TYPES:
            identifier, kind, name, interface = parts
            rows.append(dict(id=str(uuid.UUID(identifier)), kind=kind, name=name,
                             interface=interface if interface != '--' else ''))
    return rows


def fields(profile, keys):
    uuid.UUID(profile)
    return {key: nmcli('--escape', 'no', '-g', key, 'connection', 'show', 'uuid', profile) for key in keys}


def change(profile, values, temporary=False):
    uuid.UUID(profile)
    arguments = ['connection', 'modify']
    if temporary:
        arguments.append('--temporary')
    arguments.extend(('uuid', profile))
    nmcli(*arguments, *(item for value in values.items() for item in value), timeout=20)


def interface_name(name):
    if not isinstance(name, str) or not INTERFACE.fullmatch(name) or name.startswith(('.', '-', ':')):
        raise ValueError('Selecione uma interface de rede válida.')
    return name


def domain(value):
    try:
        normalized = value.strip().rstrip('.').encode('idna').decode('ascii').lower()
    except (AttributeError, UnicodeError):
        raise ValueError('Informe um nome DNS válido.') from None
    if len(normalized) > 253 or not all(DNS_LABEL.fullmatch(part) for part in normalized.split('.')):
        raise ValueError('Informe um nome DNS válido.')
    return normalized


def dns_specs(text):
    rows = []
    for raw in re.split(r'[,;\n]+', text):
        if not raw.strip():
            continue
        address, separator, name = raw.strip().partition('#')
        if not separator or '%' in address or name.count('.') < 1:
            raise ValueError('Informe cada servidor no formato IP#nome-do-certificado.')
        ip = ipaddress.ip_address(address.strip())
        row = (ip, domain(name))
        if row not in rows:
            rows.append(row)
    if not rows or len(rows) > 6:
        raise ValueError('Selecione de um a seis servidores DNS.')
    return rows


def query_bytes(name, family, key):
    labels = [part.encode('ascii') for part in domain(name).split('.')]
    return struct.pack('!6H', key, 0x0100, 1, 0, 0, 0) + b''.join(
        bytes((len(part),)) + part for part in labels) + b'\0' + struct.pack('!HH', 28 if family == 6 else 1, 1)


def receive_exact(stream, length):
    data = bytearray()
    while len(data) < length:
        chunk = stream.recv(length - len(data))
        if not chunk:
            raise OSError('Resposta DNS incompleta.')
        data.extend(chunk)
    return data


def dns_answer(data, key):
    if len(data) < 12:
        raise OSError('Resposta DNS incompleta.')
    identifier, flags, _, answers, _, _ = struct.unpack_from('!6H', data)
    if identifier != key or flags & 0x820f != 0x8000 or not answers:
        raise OSError('A resposta DNS não confirmou o endereço pesquisado.')
    return answers


def probe_dns(server, hostname, test_name, mode):
    key = secrets.randbits(16)
    question = query_bytes(test_name, server.version, key)
    try:
        with socket.create_connection((str(server), DOT_PORT), timeout=4) as connection:
            with ssl.create_default_context().wrap_socket(connection, server_hostname=hostname) as encrypted:
                encrypted.sendall(struct.pack('!H', len(question)) + question)
                length, = struct.unpack('!H', receive_exact(encrypted, 2))
                answers = dns_answer(receive_exact(encrypted, length), key)
                return dict(server=str(server), mode='tls', answers=answers)
    except OSError:
        if mode != 'opportunistic':
            return dict(server=str(server), mode='failed', answers=0)
    family = socket.AF_INET if server.version == 4 else socket.AF_INET6
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as connection:
            connection.settimeout(4)
            connection.connect((str(server), 53))
            connection.send(question)
            answers = dns_answer(connection.recv(65535), key)
            return dict(server=str(server), mode='fallback', answers=answers)
    except OSError:
        return dict(server=str(server), mode='failed', answers=0)


def verify_dns(servers, mode, name):
    if mode not in ('yes', 'opportunistic'):
        raise ValueError('Escolha um modo de DNS criptografado para testar.')
    result = [probe_dns(server, hostname, name, mode) for server, hostname in dns_specs(servers)]
    return result


def dns_backend():
    import dbus

    try:
        bus = dbus.SystemBus()
        service = 'org.freedesktop.NetworkManager'
        properties = dbus.Interface(bus.get_object(service, '/org/freedesktop/NetworkManager/DnsManager'),
                                    'org.freedesktop.DBus.Properties')
        return str(properties.Get(service + '.DnsManager', 'Mode', timeout=4))
    except dbus.DBusException:
        return ''


def save_dns(profile, mode, servers):
    if mode not in ('default', 'yes', 'opportunistic'):
        raise ValueError('Escolha um modo de DNS reconhecido.')
    if mode == 'default':
        change(profile, {'connection.dns-over-tls': mode})
        return
    if dns_backend() != 'systemd-resolved':
        raise ValueError('Esta sessão precisa usar o resolved como mecanismo de DNS do NetworkManager.')
    parsed = dns_specs(servers)
    current = fields(profile, ['ipv4.method', 'ipv6.method'])
    values = {'connection.dns-over-tls': mode}
    for family in (4, 6):
        matching = [f'{address}#{name}' for address, name in parsed if address.version == family]
        if matching and current[f'ipv{family}.method'] in ('disabled', 'ignore'):
            raise ValueError(f'Ative IPv{family} no perfil antes de usar um servidor desse tipo.')
        if current[f'ipv{family}.method'] not in ('disabled', 'ignore'):
            values[f'ipv{family}.dns'] = ','.join(matching)
            values[f'ipv{family}.ignore-auto-dns'] = 'yes'
    change(profile, values)


def ip_json(*arguments):
    response = json.loads(command('/usr/sbin/ip', '-j', *arguments))
    if not isinstance(response, list):
        raise ValueError('Não foi possível interpretar o estado das rotas.')
    return response


def routes(family, interface=None):
    arguments = [f'-{family}', 'route', 'show', 'table', 'all']
    if interface:
        arguments.extend(('dev', interface_name(interface)))
    return ip_json(*arguments)


def address_lookup(target, family):
    try:
        numeric = ipaddress.ip_address(target)
    except ValueError:
        numeric = None
    if numeric is not None:
        return [str(numeric)] if numeric.version == family else []
    try:
        response = command('/usr/bin/getent', f'ahostsv{family}', domain(target), timeout=6)
    except ValueError:
        return []
    seen = set()
    for line in response.splitlines():
        if not line.strip():
            continue
        try:
            address = ipaddress.ip_address(line.split()[0])
        except ValueError:
            continue
        if address.version == family and not getattr(address, 'ipv4_mapped', None):
            seen.add(str(address))
    return sorted(seen)


def selected_route(destination):
    address = ipaddress.ip_address(destination)
    try:
        result = ip_json(f'-{address.version}', 'route', 'get', str(address))
    except ValueError:
        return {}
    return result[0] if result else {}


def ping_target(interface, target):
    ip = ipaddress.ip_address(target)
    try:
        command('/usr/bin/ping', f'-{ip.version}', '-n', '-c', '1', '-W', '2', '-I', interface_name(interface),
                str(ip), timeout=4)
    except ValueError:
        return False
    return True


def router_advertisement(interface, announced_routes):
    if any(row.get('protocol') == 'ra' for row in announced_routes):
        return 'Rota anunciada pelo roteador presente'
    tool = shutil.which('rdisc6')
    if tool:
        try:
            command(tool, '-1', '-r', '1', '-w', '1300', interface, timeout=3)
            return 'Anúncio do roteador recebido durante o teste'
        except ValueError:
            return 'Nenhum anúncio do roteador observado durante o teste'
    return 'Recepção de anúncios ainda não observada'


def compare_ip(interface, target):
    interface = interface_name(interface)
    rows = {}
    for family in (4, 6):
        local = ip_json(f'-{family}', 'address', 'show', 'dev', interface)
        local_routes = routes(family, interface)
        addresses = address_lookup(target, family)
        active = selected_route(addresses[0]) if addresses else {}
        rows[family] = dict(addresses=[record.get('local') for row in local for record in row.get('addr_info', [])
                                      if record.get('local')], dns=addresses, route=active.get('dev', ''),
                            gateway=active.get('gateway', ''), default=any(row.get('dst') == 'default' for row in local_routes),
                            reachable=ping_target(interface, addresses[0]) if addresses else False)
        if family == 6:
            rows[6]['advertisement'] = router_advertisement(interface, local_routes)
    return rows


def vpn_interface(profile):
    if not profile['interface'] or profile['kind'] != 'vpn':
        return profile['interface']
    addresses = set()
    for family in (4, 6):
        configured = nmcli('--escape', 'no', '-g', f'IP{family}.ADDRESS', 'connection', 'show', 'uuid', profile['id'])
        for value in re.split(r'[,\n]+', configured):
            try:
                addresses.add(str(ipaddress.ip_interface(value.strip()).ip))
            except ValueError:
                continue
    # For VPN plugins the reported device can be the physical base connection.
    interfaces = {row['ifname'] for row in ip_json('address', 'show')
                  if any(item.get('local') in addresses for item in row.get('addr_info', []))}
    return interface_name(interfaces.pop()) if len(interfaces) == 1 else ''


def active_vpn_profile(profile):
    current = next((row for row in profile_list() if row['id'] == profile and row['kind'] in ('vpn', 'wireguard', 'tun')), None)
    if current is None:
        raise ValueError('Selecione um perfil VPN.')
    return dict(current, interface=vpn_interface(current))


def vpn_state(profile):
    current = active_vpn_profile(profile)
    read = fields(profile, [f'ipv{family}.{name}' for family in (4, 6)
                            for name in ('dns', 'dns-search', 'never-default', 'routes')])
    ip_routes = {family: routes(family, current['interface']) if current['interface'] else [] for family in (4, 6)}
    return dict(profile=current, configured=read, active=ip_routes)


def vpn_test(profile, targets, deadline=None):
    interface = active_vpn_profile(profile)['interface']
    if not interface:
        raise ValueError('Conecte a VPN para testar a rota efetiva.')
    values = [raw for raw in re.split(r'[,;\s]+', targets.strip()) if raw]
    if not 1 <= len(values) <= 12:
        raise ValueError('Informe de um a doze domínios ou endereços a conferir.')
    result = []
    for target in values:
        check_vpn_time(deadline)
        addresses = sorted(set(address_lookup(target, 4) + address_lookup(target, 6)))
        for address in addresses:
            check_vpn_time(deadline)
            route = selected_route(address)
            result.append(dict(target=target, address=address, interface=route.get('dev', ''),
                               via_vpn=route.get('dev') == interface))
        if not addresses:
            result.append(dict(target=target, address='', interface='', via_vpn=False))
    return result


def check_vpn_time(deadline):
    if deadline is not None and monotonic() >= deadline:
        raise ValueError('O teste da VPN atingiu o prazo de reversão. Reduza o número de destinos ou domínios e tente novamente.')


def dns_labels(text):
    return list(dict.fromkeys(domain(part.strip().removeprefix('~')) for part in re.split(r'[,;\s]+', text)
                              if part.strip()))


def vpn_values(networks, search, methods=None):
    routes = [ipaddress.ip_network(value, strict=False) for value in re.split(r'[,;\s]+', networks.strip()) if value]
    domains = dns_labels(search)
    if len(routes) > 24 or len(domains) > 24 or any(row.prefixlen == 0 for row in routes):
        raise ValueError('Informe até 24 redes específicas e 24 domínios para o túnel dividido.')
    values = {}
    for version in (4, 6):
        requested = [str(row) for row in routes if row.version == version]
        if methods and methods[f'ipv{version}.method'] in ('disabled', 'ignore'):
            if requested:
                raise ValueError(f'Ative IPv{version} no perfil antes de configurar rotas desse tipo.')
            continue
        values[f'ipv{version}.routes'] = ','.join(requested)
        values[f'ipv{version}.dns-search'] = ','.join('~' + name for name in domains)
        values[f'ipv{version}.never-default'] = 'yes'
    if not values:
        raise ValueError('Ative IPv4 ou IPv6 no perfil para testar o túnel dividido.')
    return values


def network_manager():
    import dbus

    bus = dbus.SystemBus()
    service = 'org.freedesktop.NetworkManager'
    manager = dbus.Interface(bus.get_object(service, '/org/freedesktop/NetworkManager'), service)
    return dbus, bus, manager


def activated_profiles(interfaces):
    output = nmcli('-t', '--escape', 'yes', '-f', 'UUID,DEVICE,STATE', 'connection', 'show', '--active', timeout=5)
    profiles = set()
    for line in output.splitlines():
        fields = split_escaped(line)
        if len(fields) == 3:
            identifier, devices, state = fields
            if state == 'activated' and (not interfaces or interfaces.intersection(devices.split(','))):
                profiles.add(identifier)
    return profiles


@contextmanager
def checkpoint(interfaces=(), seconds=45):
    dbus, _, manager = network_manager()
    interfaces = {interface_name(name) for name in interfaces}
    devices = [manager.GetDeviceByIpIface(name, timeout=5) for name in sorted(interfaces)]
    original = activated_profiles(interfaces)
    record = manager.CheckpointCreate(dbus.Array(devices, signature='o'), dbus.UInt32(seconds), dbus.UInt32(0), timeout=7)
    try:
        yield
    finally:
        result = manager.CheckpointRollback(record, timeout=20)
        if any(status != 0 for status in result.values()):
            raise ValueError('A configuração de teste terminou, mas alguma conexão não foi restaurada pelo NetworkManager.')
        # The rollback reply can arrive while the original profiles are still activating.
        deadline = monotonic() + 25
        while original and not original.issubset(activated_profiles(interfaces)):
            if monotonic() >= deadline:
                raise ValueError('A reversão começou, mas a reativação dos perfis originais não foi confirmada.')
            sleep(.2)


def active_dns_route(interface, name):
    try:
        return bool(command('/usr/bin/resolvectl', 'query', '--cache=no', '--interface', interface_name(interface),
                            domain(name), timeout=6))
    except ValueError:
        return False


def vpn_trial(profile, networks, search, targets):
    current = active_vpn_profile(profile)
    methods = fields(profile, ('ipv4.method', 'ipv6.method'))
    values = vpn_values(networks, search, methods)
    baseline = methods | fields(profile, values)
    alias = 'LinuxBR-teste-' + uuid.uuid4().hex[:16]
    if not current['interface']:
        raise ValueError('Ative a VPN antes de iniciar o teste temporário.')
    clone = None
    try:
        with checkpoint(seconds=240):
            deadline = monotonic() + 205
            nmcli('connection', 'clone', '--temporary', 'uuid', profile, alias)
            clone = str(uuid.UUID(nmcli('-g', 'connection.uuid', 'connection', 'show', 'id', alias)))
            change(clone, values, temporary=True)
            nmcli('connection', 'down', 'uuid', profile)
            nmcli('--wait', '22', 'connection', 'up', 'uuid', clone, timeout=25)
            observed = vpn_test(clone, targets, deadline)
            domains = {}
            names = dns_labels(search)
            if names:
                check_vpn_time(deadline)
                interface = active_vpn_profile(clone)['interface']
                for name in names:
                    check_vpn_time(deadline)
                    domains[name] = active_dns_route(interface, name)
            valid = bool(observed and all(row['via_vpn'] for row in observed) and all(domains.values()))
    finally:
        if clone:
            try:
                nmcli('connection', 'delete', 'uuid', clone)
            except ValueError:
                # Rollback may already have removed the temporary profile.
                if any(row['id'] == clone for row in profile_list()):
                    raise
    return dict(profile=profile, before=baseline, values=values, routes=observed, dns=domains, ok=valid)


def vpn_save(tested):
    if not tested['ok'] or fields(tested['profile'], tested['before']) != tested['before']:
        raise ValueError('As propriedades da VPN mudaram. Repita o teste antes de salvar.')
    change(tested['profile'], tested['values'])


def fallback_pair(primary, reserve, allow_metered):
    choices = {row['id']: row for row in profile_list() if row['kind'] in PHYSICAL}
    if primary == reserve or primary not in choices or reserve not in choices:
        raise ValueError('Escolha duas conexões físicas diferentes para este local.')
    first, second = choices[primary], choices[reserve]
    if not first['interface'] or not second['interface'] or first['interface'] == second['interface']:
        raise ValueError('Conecte as duas redes por interfaces diferentes para o teste.')
    if not allow_metered:
        dbus, bus, manager = network_manager()
        service = 'org.freedesktop.NetworkManager'
        device = manager.GetDeviceByIpIface(interface_name(second['interface']), timeout=5)
        properties = dbus.Interface(bus.get_object(service, device), 'org.freedesktop.DBus.Properties')
        if int(properties.Get(service + '.Device', 'Metered', timeout=4)) not in (2, 4):
            raise ValueError('A conexão de reserva pode ser tarifada. Autorize seu uso para fazer o teste.')
    return first, second


def fallback_trial(primary, reserve, allow_metered, target):
    first, second = fallback_pair(primary, reserve, allow_metered)
    keys = ('ipv4.route-metric', 'ipv6.route-metric')
    restore = {item: fields(item, keys) for item in (primary, reserve)}
    initial = [(family, matches[0]) for family in (4, 6) if (matches := address_lookup(target, family))
               and selected_route(matches[0]).get('dev') == first['interface']]
    if not initial:
        raise ValueError('Escolha um destino que esteja passando pela conexão principal antes de testar a reserva.')
    observed = []
    with checkpoint((first['interface'], second['interface'])):
        nmcli('--wait', '10', 'device', 'disconnect', first['interface'])
        for family, address in initial:
            route = selected_route(address)
            ok = route.get('dev') == second['interface'] and ping_target(second['interface'], address)
            observed.append(dict(family=family, route=route.get('dev'), reachable=ok))
    return dict(primary=primary, reserve=reserve, before=restore, results=observed,
                ok=any(row['reachable'] for row in observed), metered=allow_metered,
                interface=second['interface'])


def fallback_save(tested):
    if not tested['ok']:
        raise ValueError('O teste precisa confirmar conectividade pela rede de reserva.')
    primary, reserve = tested['primary'], tested['reserve']
    fallback_pair(primary, reserve, tested['metered'])
    before = tested['before']
    if any(fields(item, values) != values for item, values in before.items()):
        raise ValueError('Os perfis mudaram desde o teste. Atualize a seleção e teste novamente.')
    changed = []
    try:
        for profile, metric in ((reserve, '600'), (primary, '100')):
            change(profile, {'ipv4.route-metric': metric, 'ipv6.route-metric': metric})
            changed.append(profile)
    except (ValueError, OSError):
        for profile in reversed(changed):
            change(profile, before[profile])
        raise


def vlan_values(parent, name, number, mtu):
    parent, name = interface_name(parent), interface_name(name)
    if name == parent or type(number) is not int or not 1 <= number <= 4094:
        raise ValueError('Use um nome diferente da interface física e um ID de VLAN entre 1 e 4094.')
    card = ip_json('link', 'show', 'dev', parent)
    if not card or card[0].get('link_type') != 'ether' or card[0].get('ifname') != parent:
        raise ValueError('Escolha uma interface Ethernet disponível.')
    if type(mtu) is not int or not 1280 <= mtu <= int(card[0]['mtu']):
        raise ValueError('O MTU precisa ficar entre 1280 e o valor da interface física.')
    return {'connection.interface-name': name, 'vlan.parent': parent, 'vlan.id': str(number),
            '802-3-ethernet.mtu': str(mtu)}


def vlan_trial(parent, name, number, mtu, target):
    values = vlan_values(parent, name, number, mtu)
    identifier = str(uuid.uuid4())
    alias = 'LinuxBR-vlan-' + identifier[:12]
    options = [item for entry in values.items() for item in entry]
    nmcli('connection', 'add', 'save', 'no', 'type', 'vlan', 'con-name', alias, 'connection.uuid', identifier,
          'connection.autoconnect', 'no', *options)
    try:
        nmcli('--wait', '20', 'connection', 'up', 'uuid', identifier, timeout=23)
        info = ip_json('-d', 'link', 'show', 'dev', name)
        metadata = info[0].get('linkinfo', {}).get('info_data', {}) if info else {}
        if metadata.get('id') != number or info[0].get('mtu') != mtu:
            raise ValueError('A interface criada não confirmou o ID ou o MTU solicitado.')
        usable = [address for family in (4, 6) for address in address_lookup(target, family)
                  if selected_route(address).get('dev') == name]
        success = any(ping_target(name, address) for address in usable)
    finally:
        nmcli('connection', 'delete', 'uuid', identifier, timeout=15)
    return dict(values=values, name=name, parent=parent, number=number, mtu=mtu, addresses=usable, ok=success)


def vlan_save(tested):
    if not tested['ok']:
        raise ValueError('O teste precisa confirmar um endereço alcançável pela VLAN escolhida.')
    args = vlan_values(tested['parent'], tested['name'], tested['number'], tested['mtu'])
    if args != tested['values']:
        raise ValueError('A configuração mudou desde o teste.')
    return nmcli('connection', 'add', 'type', 'vlan', 'con-name', tested['name'], 'connection.autoconnect', 'no',
                 *(item for entry in args.items() for item in entry))
