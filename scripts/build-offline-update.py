#!/usr/bin/env python3
"""Create a signed disk-independent Linux BR update batch."""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parents[1] / 'packages'
sys.path[:0] = [str(ROOT / 'linuxbr-boot-tools/files/usr/lib/linuxbr-system'),
                str(ROOT / 'linuxbr-system/files/usr/lib/linuxbr-system')]
from offline_update import MANIFEST, MAX_COUNT, MAX_BATCH, MAX_PACKAGE, regular_file, verify_manifest
from snapshot_service import archive_targets


def build(source, output, revision, edition, architecture, key, validity_hours):
    if not re.fullmatch(r'[a-fA-F0-9]{40,64}', key):
        raise ValueError('Informe a impressão digital completa da chave APT do Linux BR.')
    names = sorted(path.name for path in source.glob('*.deb'))
    if not 1 <= len(names) <= MAX_COUNT:
        raise ValueError('Selecione de 1 a 512 arquivos DEB para o lote.')
    if output.exists() or output.is_symlink():
        raise ValueError('A pasta de saída já existe. Escolha outro nome.')
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.linuxbr-lote-', dir=output.parent) as temporary:
        stage = Path(temporary) / 'batch'
        payload = stage / 'packages'
        payload.mkdir(parents=True)
        descriptor = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            packages = []
            size = 0
            for filename in names:
                temporary_archive = payload / 'validating.deb'
                checksum = hashlib.sha256()
                length = 0
                with (regular_file(filename, descriptor, MAX_PACKAGE) as (archive, info),
                      temporary_archive.open('xb') as target):
                    for chunk in iter(lambda: archive.read(1024 ** 2), b''):
                        length += len(chunk)
                        if length > info.st_size or size + length > MAX_BATCH:
                            raise ValueError('O tamanho do pacote mudou ou o lote excede o máximo suportado.')
                        target.write(chunk)
                        checksum.update(chunk)
                if length != info.st_size:
                    raise ValueError('O tamanho do pacote mudou durante a leitura.')
                size += length
                values = archive_targets([str(temporary_archive)])[0]
                digest = checksum.hexdigest()
                packages.append({**values, 'sha256': digest, 'size': length})
                temporary_archive.replace(payload / (digest + '.deb'))
        finally:
            os.close(descriptor)
        issue = datetime.now(timezone.utc).replace(microsecond=0)
        manifest = {'schema': 1, 'kind': 'linuxbr-offline-update', 'revision': revision, 'edition': edition,
                    'architecture': architecture, 'issued_at': issue.isoformat(),
                    'expires_at': (issue + timedelta(hours=validity_hours)).isoformat(), 'packages': packages}
        verify_manifest(manifest, edition, architecture, issue)
        subprocess.run(['/usr/bin/gpg', '--batch', '--local-user', key, '--output', str(stage / MANIFEST), '--sign'],
                       input=json.dumps(manifest, sort_keys=True).encode(), timeout=120, check=True)
        if output.exists() or output.is_symlink():
            raise ValueError('A pasta de saída foi criada durante a preparação. Escolha outro nome.')
        stage.rename(output)
    return len(packages)


def main():
    parser = argparse.ArgumentParser(description='Preparar um lote Linux BR assinado para mídia removível')
    parser.add_argument('--packages', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--revision', required=True)
    parser.add_argument('--edition', choices=('desktop', 'vm-server'), required=True)
    parser.add_argument('--architecture', default='amd64')
    parser.add_argument('--fingerprint', required=True)
    parser.add_argument('--hours', type=int, choices=range(1, 337), default=168, metavar='1–336')
    args = parser.parse_args()
    try:
        count = build(args.packages, args.output, args.revision, args.edition, args.architecture,
                      args.fingerprint, args.hours)
        print(f'{count} pacotes assinados para a revisão {args.revision}.')
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
