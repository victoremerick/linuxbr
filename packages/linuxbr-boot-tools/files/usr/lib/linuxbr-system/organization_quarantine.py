#!/usr/bin/python3
"""Apply a reversible Linux BR quarantine while keeping the management channel."""

import argparse
from datetime import datetime, timedelta, timezone
import fcntl
from ipaddress import ip_address
import json
import os
from pathlib import Path
import re
import secrets
import socket
import stat
import subprocess

from organization_enrollment import write
from update_waves import decode_manifest, endpoint, read_config, request, trusted_file


DIRECTORY = Path('/var/lib/linuxbr-quarantine')
PIN = DIRECTORY / 'endpoint.json'
STATE = DIRECTORY / 'state.json'
PATH = '/v1/quarantine'
NFT = '/usr/sbin/nft'
TABLE = 'linuxbr_quarantine'
ID = re.compile(r'[a-f0-9]{32}')
ENV = {'LC_ALL': 'C', 'PATH': '/usr/sbin:/usr/bin:/sbin:/bin'}


def load(path):
    try:
        value = json.loads(trusted_file(path, private=True))
    except FileNotFoundError:
        return None
    if not isinstance(value, dict) or value.get('schema') != 1:
        raise ValueError('Estado de isolamento inválido.')
    return value


def save(path, value):
    write(path, json.dumps({'schema': 1, **value}, ensure_ascii=False).encode(), 0o600)


def match(config):
    configured = load(PIN)
    if configured is None:
        return None
    if any(configured.get(field) != config.get(field) for field in ('organization', 'device', 'endpoint')):
        raise ValueError('A conexão de isolamento pertence a outro cadastro da organização.')
    address = ip_address(configured['ip'])
    if address.is_multicast or address.is_unspecified or address.is_link_local:
        raise ValueError('O IP reservado para a gestão não é roteável.')
    return str(address)


def management_pin(config):
    if not PIN.exists():
        return None
    state = load(STATE)
    if not state or state.get('phase') not in ('applying', 'active'):
        return None
    return match(config)


def run_nft(args, *, data=None, check=True):
    output = subprocess.run([NFT, *args], input=data, capture_output=True, text=True,
                            check=False, timeout=10, env=ENV)
    if check and output.returncode:
        raise ValueError(output.stderr.strip() or 'O firewall recusou as regras de isolamento.')
    return output


def isolated():
    found = run_nft(['list', 'table', 'inet', TABLE], check=False)
    if found.returncode and 'No such file or directory' not in found.stderr:
        raise ValueError(found.stderr.strip() or 'Não foi possível consultar o estado do firewall de isolamento.')
    return found.returncode == 0


def rules(address, port):
    address = ip_address(address)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError('A porta de gestão está fora do intervalo.')
    family = 'ip' if address.version == 4 else 'ip6'
    return f"""add table inet {TABLE}
add chain inet {TABLE} input {{ type filter hook input priority 40; policy drop; }}
add chain inet {TABLE} output {{ type filter hook output priority 40; policy drop; }}
add chain inet {TABLE} forward {{ type filter hook forward priority 40; policy drop; }}
add rule inet {TABLE} input iifname "lo" accept
add rule inet {TABLE} output oifname "lo" accept
add rule inet {TABLE} input {family} saddr {address} tcp sport {port} ct state established accept
add rule inet {TABLE} output meta skuid 0 {family} daddr {address} tcp dport {port} accept
add rule inet {TABLE} input meta nfproto ipv4 udp sport 67 udp dport 68 accept
add rule inet {TABLE} output meta nfproto ipv4 udp sport 68 udp dport 67 accept
add rule inet {TABLE} input meta nfproto ipv6 udp sport 547 udp dport 546 accept
add rule inet {TABLE} output meta nfproto ipv6 udp sport 546 udp dport 547 accept
add rule inet {TABLE} input ip protocol icmp icmp type {{ destination-unreachable, time-exceeded, parameter-problem }} accept
add rule inet {TABLE} input meta l4proto ipv6-icmp icmpv6 type {{ destination-unreachable, packet-too-big, time-exceeded, parameter-problem, nd-router-advert, nd-neighbor-solicit, nd-neighbor-advert }} accept
add rule inet {TABLE} output meta l4proto ipv6-icmp icmpv6 type {{ nd-router-solicit, nd-neighbor-solicit, nd-neighbor-advert }} accept
"""


def remove_rules():
    if isolated():
        run_nft(['delete', 'table', 'inet', TABLE])


def set_rules(config, ip, check=False):
    action = ('delete table inet ' + TABLE + '\n' if isolated() else '') + rules(ip, endpoint(config)[1])
    run_nft((['--check'] if check else []) + ['-f', '-'], data=action)


def look_up(config):
    hostname, port = endpoint(config)
    return sorted({str(ip_address(row[4][0])) for row in socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)},
                  key=lambda value: (ip_address(value).version, value))


def remote(config, ip, verb, **fields):
    return request(config, 'POST', PATH, {'verb': verb, **fields}, connect_ip=ip)


def authorization(config, ip):
    nonce = secrets.token_hex(16)
    data = decode_manifest(remote(config, ip, 'status', nonce=nonce, enabled=True))
    expected = {'schema': 1, 'kind': 'linuxbr-quarantine', 'device': config['device'],
                'organization': config['organization'], 'nonce': nonce}
    if not isinstance(data, dict) or any(data.get(field) != value for field, value in expected.items()):
        raise ValueError('O pedido assinado de isolamento pertence a outro equipamento.')
    try:
        instant = datetime.now(timezone.utc)
        fresh = datetime.fromisoformat(data['issued'])
        if fresh.tzinfo is None or abs(instant - fresh) > timedelta(seconds=90):
            raise ValueError('Confira o horário do equipamento para validar o pedido de isolamento.')
        if data.get('state') == 'none':
            return None
        if (data.get('state') not in ('apply', 'release') or not ID.fullmatch(data['id']) or
                not isinstance(data['reason'], str) or not isinstance(data['operator'], str)):
            raise ValueError('A solicitação de isolamento está incompleta.')
        starts, expires = (datetime.fromisoformat(data[field]) for field in ('starts', 'expires'))
        if starts.tzinfo is None or expires.tzinfo is None or not starts < expires <= starts + timedelta(hours=4):
            raise ValueError('O pedido de isolamento está além do prazo máximo.')
        if data['state'] == 'apply' and not starts - timedelta(seconds=90) <= instant < expires:
            raise ValueError('O pedido de isolamento venceu ou está fora do prazo.')
        return data
    except (KeyError, TypeError) as error:
        raise ValueError('A solicitação de isolamento está incompleta.') from error


def receipt(config, ip, task, phase):
    data = json.loads(remote(config, ip, 'receipt', id=task, state=phase))
    if data != {'ok': True}:
        raise ValueError('O serviço não reconheceu o recibo de isolamento.')


def remaining(state, instant):
    expiry = datetime.fromisoformat(state['expires'])
    if expiry.tzinfo is None:
        raise ValueError('O isolamento precisa de um horário de expiração válido.')
    return instant < expiry


def release(state, local=False):
    remove_rules()
    state = {**state, 'phase': 'local-release' if local else 'released', 'reported': False}
    save(STATE, state)
    return state


def synchronize(config, ip):
    state = load(STATE)
    if state and state['phase'] in ('applying', 'active') and not remaining(state, datetime.now(timezone.utc)):
        state = release(state)
    try:
        desired = authorization(config, ip)
    except (OSError, ValueError, subprocess.SubprocessError):
        if state and state['phase'] == 'applying':
            remove_rules()
            save(STATE, {**state, 'phase': 'failed', 'reported': False})
        raise
    if desired is None:
        if state and state['phase'] in ('applying', 'active'):
            release(state)
        return
    identifier = desired['id']
    same = bool(state and state['id'] == identifier)
    if desired['state'] == 'release' or same and state['phase'] in ('released', 'local-release'):
        if not same:
            remove_rules()
            state = {'id': identifier, 'expires': desired['expires'], 'phase': 'released', 'reported': False}
            save(STATE, state)
        elif state['phase'] not in ('released', 'local-release'):
            state = release(state)
        if not state.get('reported'):
            receipt(config, ip, identifier, state['phase'])
            save(STATE, {**state, 'reported': True})
        return
    if same and state['phase'] == 'active' and isolated():
        return
    state = {'id': identifier, 'expires': desired['expires'], 'reason': desired['reason'],
             'operator': desired['operator'], 'phase': 'applying', 'reported': False}
    save(STATE, state)
    try:
        set_rules(config, ip)
        receipt(config, ip, identifier, 'active')
    except (OSError, ValueError, subprocess.SubprocessError):
        remove_rules()
        save(STATE, {**state, 'phase': 'failed'})
        try:
            receipt(config, ip, identifier, 'failed')
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        raise
    save(STATE, {**state, 'phase': 'active', 'reported': True})


def restore_at_boot(config, ip):
    state = load(STATE)
    if not state or state['phase'] not in ('applying', 'active'):
        return
    if state['phase'] == 'applying' or not remaining(state, datetime.now(timezone.utc)):
        release(state)
    else:
        set_rules(config, ip)


def units(action):
    if action == 'enable':
        arguments = ['enable', '--now', 'linuxbr-quarantine.timer', 'linuxbr-quarantine-restore.service']
    else:
        arguments = ['disable', '--now', 'linuxbr-quarantine.timer', 'linuxbr-quarantine-restore.service']
    subprocess.run(['/usr/bin/systemctl', *arguments], stdin=subprocess.DEVNULL, timeout=25, check=True)


def arm(config, ip):
    possible = look_up(config)
    ip = str(ip_address(ip))
    if ip not in possible or ip_address(ip).is_link_local or ip_address(ip).is_multicast or ip_address(ip).is_unspecified:
        raise ValueError('Escolha um IP roteável associado ao endereço HTTPS cadastrado.')
    previous = match(config)
    if previous:
        raise ValueError('Desative o isolamento local antes de preparar outro endereço de gestão.')
    set_rules(config, ip, check=True)
    authorization(config, ip)
    save(PIN, {**{field: config[field] for field in ('device', 'organization', 'endpoint')}, 'ip': ip})
    return {'enabled': True, 'ip': ip}


def operate(action, address):
    if action in ('poll', 'boot') and not PIN.exists():
        return {}
    config = read_config()
    if not config or not config.get('endpoint'):
        if action not in ('poll', 'boot', 'disarm', 'local-release'):
            raise ValueError('O isolamento usa o endereço HTTPS de um cadastro ativo da organização.')
    if action == 'list-addresses':
        return {'addresses': look_up(config)}
    DIRECTORY.mkdir(mode=0o700, exist_ok=True)
    info = DIRECTORY.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise ValueError('A pasta do isolamento precisa ficar sob controle administrativo.')
    lock = os.open(DIRECTORY / '.lock', os.O_NOFOLLOW | os.O_CREAT | os.O_RDWR | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if not config or not config.get('endpoint'):
            if PIN.exists():
                remove_rules()
                PIN.unlink(missing_ok=True)
                STATE.unlink(missing_ok=True)
            return {}
        ip = match(config)
        if action == 'arm':
            return arm(config, address)
        if action == 'status':
            return {'enabled': ip is not None, 'ip': ip, 'current': load(STATE)}
        if not ip:
            return {}
        if action == 'poll':
            synchronize(config, ip)
        elif action == 'boot':
            restore_at_boot(config, ip)
        elif action == 'local-release':
            current = load(STATE)
            if not current or current['phase'] not in ('active', 'applying', 'failed'):
                raise ValueError('O equipamento não tem um pedido de isolamento em andamento.')
            release(current, local=True)
        else:
            remove_rules()
            try:
                remote(config, ip, 'disable')
            except (OSError, ValueError):
                pass
            PIN.unlink(missing_ok=True)
            STATE.unlink(missing_ok=True)
        return {}
    except BlockingIOError as error:
        raise ValueError('O isolamento já está sendo verificado. Tente novamente em alguns segundos.') from error
    finally:
        os.close(lock)


def main():
    parser = argparse.ArgumentParser(description='Isolamento de rede administrado pela organização')
    parser.add_argument('action', choices=('list-addresses', 'status', 'arm', 'disarm', 'local-release', 'poll', 'boot'))
    parser.add_argument('ip', nargs='?')
    args = parser.parse_args()
    try:
        if os.geteuid() != 0 or Path('/run/live/medium').exists():
            raise ValueError('Configure o isolamento com autorização administrativa no sistema instalado.')
        if (args.action == 'arm') != bool(args.ip):
            raise ValueError('Informe um IP para preparar a conexão de gestão.')
        if 'PKEXEC_UID' in os.environ and args.action in ('poll', 'boot'):
            raise ValueError('A verificação periódica é executada pelo serviço do sistema.')
        report = operate(args.action, args.ip)
        if args.action == 'arm':
            try:
                units('enable')
            except (OSError, subprocess.SubprocessError):
                operate('disarm', None)
                raise
        elif args.action == 'disarm':
            units('disable')
        if args.action not in ('poll', 'boot'):
            print(json.dumps(report, ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
