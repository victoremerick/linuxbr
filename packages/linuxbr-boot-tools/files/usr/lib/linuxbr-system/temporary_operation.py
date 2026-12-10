#!/usr/bin/python3
"""Execute a single fixed administrative operation approved for this login."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import os
import pwd
import re
import secrets
import subprocess
import sys
import syslog

from update_waves import decode_manifest, read_config, request, request_json, send_inventory


OPERATIONS = {'refresh-apt': 'Atualizar os índices APT',
              'refresh-inventory': 'Enviar inventário do equipamento à organização'}
IDENTIFIER = re.compile(r'[a-f0-9]{32}')
PATH = '/v1/temporary-operation'


def local_identity():
    value = os.environ.get('PKEXEC_UID', '')
    if not re.fullmatch(r'[1-9][0-9]{0,9}', value) or not 1000 <= int(value) <= 2147483646 or int(value) == 65534:
        raise ValueError('Abra a autorização dentro de uma sessão local de usuário.')
    account = pwd.getpwuid(int(value))
    return {'username': account.pw_name, 'uid': account.pw_uid}


def fetch_grants(config, identity, verb, nonce, grant_id=None):
    query = {**identity, 'verb': verb, 'nonce': nonce}
    if grant_id is not None:
        query['id'] = grant_id
    signed = request(config, 'POST', PATH, query)
    payload = decode_manifest(signed)
    expected = {'organization': config['organization'], 'device': config['device'],
                'schema': 1, 'kind': 'linuxbr-temporary-operation', **identity, 'verb': verb, 'nonce': nonce}
    if not isinstance(payload, dict) or any(payload.get(field) != value for field, value in expected.items()):
        raise ValueError('A assinatura recebida pertence a outra operação, equipamento ou identidade.')
    now = datetime.now(timezone.utc)
    issued = datetime.fromisoformat(payload['issued'])
    if issued.tzinfo is None or abs(now - issued) > timedelta(minutes=2):
        raise ValueError('O horário da autorização está incompatível com o equipamento.')
    grants = payload['grants'] if verb == 'list' else [payload['grant']]
    if not isinstance(grants, list) or len(grants) > 8:
        raise ValueError('Resposta de autorizações inválida.')
    output = []
    for grant in grants:
        if (not isinstance(grant, dict) or not isinstance(grant.get('id'), str) or not IDENTIFIER.fullmatch(grant['id']) or
                not isinstance(grant.get('operation'), str) or grant['operation'] not in OPERATIONS or
                any(not isinstance(grant.get(field), str) for field in ('reason', 'operator', 'expires'))):
            raise ValueError('A operação assinada precisa estar disponível no catálogo local.')
        expiry = datetime.fromisoformat(grant['expires'])
        if expiry.tzinfo is None or not now < expiry <= now + timedelta(minutes=62):
            continue
        output.append({**grant, 'label': OPERATIONS[grant['operation']]})
    if verb == 'claim' and (len(output) != 1 or output[0]['id'] != grant_id):
        raise ValueError('A autorização selecionada expirou ou mudou.')
    return output


def execute(config, identity, grant_id, nonce, grant):
    operation = grant['operation']
    successful = False
    syslog.openlog('linuxbr-temporary-operation')
    syslog.syslog(syslog.LOG_NOTICE, f'{grant_id} · {identity["username"]}/{identity["uid"]} · {operation} iniciada')
    try:
        if operation == 'refresh-apt':
            subprocess.run(['/usr/bin/apt-get', '-o', 'APT::Update::Error-Mode=any', 'update'],
                           check=True, stdin=subprocess.DEVNULL, timeout=180,
                           env={'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C.UTF-8', 'DEBIAN_FRONTEND': 'noninteractive'})
        else:
            send_inventory(config)
        successful = True
    finally:
        state = 'completed' if successful else 'failed'
        syslog.syslog(syslog.LOG_NOTICE, f'{grant_id} · {operation} · {state}')
        try:
            request_json(config, 'POST', PATH, {**identity, 'verb': 'result', 'id': grant_id, 'nonce': nonce, 'result': state})
        except (OSError, ValueError, KeyError):
            print('O resultado ficou no registro local porque o serviço da organização está indisponível.', file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description='Usar uma autorização temporária da organização')
    parser.add_argument('action', choices=('list', 'run'))
    parser.add_argument('grant', nargs='?')
    args = parser.parse_args()
    try:
        if os.geteuid() != 0:
            raise ValueError('Abra a autorização temporária pelo Linux BR.')
        identity = local_identity()
        config = read_config()
        if not config or not config.get('endpoint'):
            raise ValueError('Este computador ainda precisa ser cadastrado na organização.')
        nonce = secrets.token_hex(16)
        if args.action == 'list' and args.grant is None:
            grants = fetch_grants(config, identity, 'list', nonce)
            print(json.dumps({'device': config['device'], **identity, 'grants': grants}, ensure_ascii=False))
        elif args.action == 'run' and args.grant and IDENTIFIER.fullmatch(args.grant):
            grants = fetch_grants(config, identity, 'claim', nonce, args.grant)
            execute(config, identity, args.grant, nonce, grants[0])
            print('Operação autorizada concluída.')
        else:
            raise ValueError('Selecione uma autorização disponível para a conta.')
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
