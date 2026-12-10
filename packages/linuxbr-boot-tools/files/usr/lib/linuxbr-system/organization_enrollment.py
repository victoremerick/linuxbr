#!/usr/bin/python3
"""Enroll this computer in the management service using a one-time code."""

import argparse
import fcntl
import getpass
import json
import os
from pathlib import Path
import secrets
import stat
import subprocess
import sys
import tempfile

from update_waves import (CONFIG, DIRECTORY, IDENTIFIER, KEYRING, TOKEN, endpoint, read_config,
                          send_inventory, service_request, trusted_file)


CA = DIRECTORY / 'update-wave-ca.pem'
CREDENTIAL = DIRECTORY / 'update-wave-token'
PENDING = DIRECTORY / 'enrollment-pending.json'
LOCK = DIRECTORY / '.enrollment.lock'


def write(path, value, mode):
    descriptor, name = tempfile.mkstemp(prefix='.enrollment-', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            os.fchmod(stream.fileno(), mode)
            stream.write(value)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.replace(path)
        descriptor = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


def before_request(config):
    identity = {key: config[key] for key in ('organization', 'endpoint', 'ca_file') if key in config}
    try:
        pending = json.loads(trusted_file(PENDING, private=True))
    except FileNotFoundError:
        pending = {'profile': identity, 'token': secrets.token_urlsafe(32)}
        write(PENDING, json.dumps(pending).encode(), 0o600)
    if not isinstance(pending, dict) or pending.get('profile') != identity:
        raise ValueError('Retome o cadastro anterior com o mesmo endereço e organização.')
    token = pending.get('token')
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise ValueError('A credencial local da tentativa não pôde ser conferida.')
    try:
        present = trusted_file(CREDENTIAL, private=True).decode('ascii').strip()
    except FileNotFoundError:
        present = None
    if present is not None and not secrets.compare_digest(present, token):
        raise ValueError('Já existe uma credencial local. Peça à TI para revisar o cadastro.')
    return token


def enroll(organization, address, code, local_ca=False):
    if not IDENTIFIER.fullmatch(organization) or not TOKEN.fullmatch(code):
        raise ValueError('Confira o identificador da organização e o código recebido.')
    if Path('/run/live/medium').exists():
        raise ValueError('Cadastre a instalação pelo sistema instalado.')
    config = {'schema': 1, 'organization': organization, 'endpoint': address.rstrip('/'),
              'token_file': str(CREDENTIAL)}
    endpoint(config)
    info = DIRECTORY.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError('A pasta do cadastro precisa estar protegida pela administração.')
    try:
        trusted_file(KEYRING)
    except FileNotFoundError as error:
        raise ValueError('Instale primeiro a chave pública de gestão fornecida pela organização.') from error
    if local_ca:
        trusted_file(CA)
        config['ca_file'] = str(CA)
    descriptor = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Já existe um cadastro em andamento.') from None
        if read_config() is not None:
            raise ValueError('Este computador já tem um cadastro da organização.')
        token = before_request(config)
        answer = service_request(config, 'POST', '/v1/enrollment',
                                 {'organization': organization, 'code': code, 'device_secret': token})
        value = json.loads(answer)
        if (not isinstance(value, dict) or value.get('organization') != organization or
                not all(isinstance(value.get(key), str) and IDENTIFIER.fullmatch(value[key]) for key in ('device', 'site')) or
                value.get('wave') not in ('pilot', 'general')):
            raise ValueError('O serviço retornou uma identidade de equipamento inválida.')
        write(CREDENTIAL, (token + '\n').encode('ascii'), 0o600)
        write(CONFIG, json.dumps({**config, 'device': value['device'], 'wave': value['wave']}).encode(), 0o644)
        PENDING.unlink(missing_ok=True)
        return value
    finally:
        os.close(descriptor)


def main():
    parser = argparse.ArgumentParser(description='Cadastrar o Linux BR na organização')
    parser.add_argument('organization')
    parser.add_argument('endpoint')
    parser.add_argument('--local-ca', action='store_true')
    parser.add_argument('--read-code-stdin', action='store_true')
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.exit(1, 'O cadastro exige autorização administrativa.\n')
    try:
        entered = sys.stdin.readline(128) if args.read_code_stdin else getpass.getpass('Código de uso único recebido da TI ')
        device = enroll(args.organization, args.endpoint, entered.strip(), args.local_ca)
    except (OSError, UnicodeError, ValueError, EOFError) as error:
        parser.exit(1, f'Cadastro não concluído. {error}\n')
    print(f"Equipamento {device['device']} cadastrado na unidade {device['site']}.")
    try:
        send_inventory(read_config())
        result = subprocess.run(['/usr/bin/systemctl', 'enable', '--now', 'linuxbr-update-inventory.timer'],
                                timeout=25, check=False)
        if result.returncode:
            print('Use a administração de serviços para habilitar linuxbr-update-inventory.timer.')
    except (OSError, ValueError, subprocess.SubprocessError):
        print('Cadastro salvo. Confira o primeiro inventário da máquina pelo serviço linuxbr-update-inventory.timer.')


if __name__ == '__main__':
    main()
