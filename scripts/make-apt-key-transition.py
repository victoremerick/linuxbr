#!/usr/bin/env python3
"""Create a signed Linux BR APT key distribution or retirement artifact."""

import argparse
import base64
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import subprocess
import sys


PACKAGES = Path(__file__).resolve().parents[1] / 'packages'
sys.path[:0] = [str(PACKAGES / 'linuxbr-boot-tools/files/usr/lib/linuxbr-system'),
                str(PACKAGES / 'linuxbr-system/files/usr/lib/linuxbr-system')]
from apt_key_rotation import FINGERPRINT, identities


def build(old, new, action, output, days):
    old, new = old.upper(), new.upper()
    if old == new or not FINGERPRINT.fullmatch(old) or not FINGERPRINT.fullmatch(new):
        raise ValueError('Informe impressões digitais completas de duas chaves diferentes.')
    if action not in ('prepare', 'retire') or not 1 <= days <= 21:
        raise ValueError('Informe uma etapa de transição e um prazo de até 21 dias.')
    public = subprocess.check_output(['/usr/bin/gpg', '--batch', '--export', new], timeout=15)
    keys = identities(public)
    if keys.keys() != {new}:
        raise ValueError('A chave nova não corresponde à identidade informada.')
    issued = datetime.now(timezone.utc).replace(microsecond=0)
    expires = issued + timedelta(days=days)
    if keys[new] and datetime.fromisoformat(keys[new]) <= expires:
        raise ValueError('O prazo excede a validade da chave nova.')
    data = {'schema': 1, 'kind': 'linuxbr-apt-key-transition', 'action': action, 'old': old, 'new': new,
            'issued_at': issued.isoformat(), 'expires_at': expires.isoformat(),
            'public_key': base64.b64encode(public).decode('ascii')}
    signer = old if action == 'prepare' else new
    signed = subprocess.check_output(['/usr/bin/gpg', '--batch', '--local-user', signer, '--sign', '--output', '-'],
                                     input=json.dumps(data, sort_keys=True).encode(), timeout=120)
    with output.open('xb') as artifact:
        artifact.write(signed)


def main():
    parser = argparse.ArgumentParser(description='Criar artefato assinado de transição de chave APT Linux BR')
    parser.add_argument('action', choices=('prepare', 'retire'))
    parser.add_argument('--old', required=True)
    parser.add_argument('--new', required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--days', type=int, default=7)
    args = parser.parse_args()
    try:
        build(args.old, args.new, args.action, args.output, args.days)
    except (ValueError, OSError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')
    print('Transição assinada · ' + str(args.output))


if __name__ == '__main__':
    main()
