#!/usr/bin/python3
"""Review and install signed transitions in the Linux BR APT keyring."""

import argparse
import base64
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from update_waves import trusted_file


KEYRING = Path('/usr/share/keyrings/linuxbr-archive-keyring.gpg')
FINGERPRINT = re.compile(r'[a-fA-F0-9]{40}')
SIGNATURES = re.compile(rb'^\[GNUPG:\] VALIDSIG ([A-F0-9]{40}) [^\n]+ ([A-F0-9]{40})$', re.M)
ENV = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'}


def identities(data):
    if not data or len(data) > 512 * 1024 or data.startswith(b'-----BEGIN PGP'):
        raise ValueError('Use um chaveiro público binário dentro do tamanho suportado.')
    with tempfile.TemporaryDirectory(prefix='linuxbr-apt-key-') as work:
        path = Path(work) / 'key.gpg'
        path.write_bytes(data)
        result = subprocess.run(['/usr/bin/gpg', '--no-options', '--batch', '--homedir', work,
                                 '--with-colons', '--with-fingerprint', '--show-keys', str(path)],
                                capture_output=True, text=True, env=ENV, check=False, timeout=10)
    if result.returncode:
        raise ValueError('O chaveiro público não pôde ser lido.')
    keys = {}
    metadata = None
    for line in result.stdout.splitlines():
        fields = line.split(':')
        if fields[0] in ('sec', 'ssb'):
            raise ValueError('A transição precisa conter somente chaves públicas.')
        if fields[0] == 'pub':
            if len(fields) < 12 or fields[1] in ('r', 'd', 'i') or 'S' not in fields[11].upper():
                raise ValueError('A chave de arquivo precisa estar apta para assinar.')
            metadata = (int(fields[6]) if fields[6] else None,)
        elif fields[0] == 'fpr' and metadata is not None:
            if len(fields) < 10 or not FINGERPRINT.fullmatch(fields[9]):
                raise ValueError('Impressão digital da chave de arquivo inválida.')
            expiry = metadata[0]
            keys[fields[9].upper()] = datetime.fromtimestamp(expiry, timezone.utc).isoformat() if expiry else None
            metadata = None
    if not keys or len(keys) > 16:
        raise ValueError('Nenhuma chave de assinatura suportada foi encontrada.')
    return keys


def archive_fingerprints():
    try:
        return sorted(identities(trusted_file(KEYRING)))
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def read_artifact(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or not 1 <= info.st_size <= 1048576:
            raise ValueError('Selecione um arquivo de transição assinado de tamanho válido.')
        content = stream.read(1048577)
    if len(content) > 1048576:
        raise ValueError('O arquivo de transição excede o tamanho permitido.')
    return content


def confirmed_date(data):
    date = datetime.fromisoformat(data)
    if date.tzinfo is None:
        raise ValueError('As datas da transição precisam incluir fuso horário.')
    return date


def preview(artifact):
    current = trusted_file(KEYRING)
    current_keys = identities(current)
    signed = read_artifact(artifact)
    result = subprocess.run(['/usr/bin/gpgv', '--keyring', str(KEYRING), '--status-fd', '2', '--output', '-', '-'],
                            input=signed, capture_output=True, timeout=15, check=False, env=ENV)
    if result.returncode or len(result.stdout) > 1048576:
        raise ValueError('A transição não foi assinada por uma chave APT instalada e válida.')
    payload = json.loads(result.stdout)
    if (not isinstance(payload, dict) or type(payload.get('schema')) is not int or payload['schema'] != 1 or
            payload.get('kind') != 'linuxbr-apt-key-transition' or payload.get('action') not in ('prepare', 'retire')):
        raise ValueError('Formato de transição inválido.')
    old, new = payload.get('old'), payload.get('new')
    if not all(isinstance(value, str) and FINGERPRINT.fullmatch(value) for value in (old, new)) or old.upper() == new.upper():
        raise ValueError('Informe duas impressões digitais distintas.')
    old, new = old.upper(), new.upper()
    signer = old if payload['action'] == 'prepare' else new
    signatures = {item.decode('ascii') for pair in SIGNATURES.findall(result.stderr) for item in pair}
    if signer not in signatures or signer not in current_keys or not current_keys.keys() <= {old, new}:
        raise ValueError('A etapa não corresponde à chave de origem e ao chaveiro APT instalado.')
    now = datetime.now(timezone.utc)
    first, last = confirmed_date(payload['issued_at']), confirmed_date(payload['expires_at'])
    if not first <= now < last or (last - first) > timedelta(days=21):
        raise ValueError('A autorização de transição está vencida ou fora do prazo permitido.')
    public = base64.b64decode(payload['public_key'], validate=True)
    next_keys = identities(public)
    if next_keys.keys() != {new}:
        raise ValueError('A chave nova não tem a impressão digital revisada.')
    expiration = next_keys[new]
    if expiration and confirmed_date(expiration) <= now:
        raise ValueError('A chave nova já venceu.')
    if payload['action'] == 'prepare':
        wanted = current if new in current_keys else current + public
        if identities(wanted).keys() != {old, new}:
            raise ValueError('A etapa de distribuição precisa preservar ambas as chaves.')
    else:
        wanted = public
    digest = hashlib.sha256(hashlib.sha256(current).digest() + hashlib.sha256(signed).digest()).hexdigest()
    report = {'action': payload['action'], 'old': old, 'new': new, 'old_expires': current_keys.get(old),
              'new_expires': expiration, 'installed': sorted(current_keys), 'confirm': digest}
    return report, wanted


def apply(artifact, confirmation):
    directory = KEYRING.parent
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError('A pasta do chaveiro precisa estar protegida pela administração.')
    lock = os.open(directory / '.linuxbr-archive.lock', os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        report, data = preview(artifact)
        if report['confirm'] != confirmation:
            raise ValueError('O chaveiro ou a autorização mudou. Faça nova conferência antes de aplicar.')
        replace_keyring(directory, data)
    except BlockingIOError as error:
        raise ValueError('Uma transição de chave já está em andamento neste computador.') from error
    finally:
        os.close(lock)


def replace_keyring(directory, data):
    fd, name = tempfile.mkstemp(dir=directory, prefix='.linuxbr-archive-')
    temporary = Path(name)
    try:
        with os.fdopen(fd, 'wb') as output:
            os.fchmod(output.fileno(), 0o644)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        temporary.replace(KEYRING)
        descriptor = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
    finally:
        temporary.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description='Conferir transições assinadas da chave APT Linux BR')
    parser.add_argument('action', choices=('preview', 'apply'))
    parser.add_argument('artifact', type=Path)
    parser.add_argument('--confirm')
    args = parser.parse_args()
    try:
        if args.action == 'preview':
            report, _ = preview(args.artifact)
            print(json.dumps(report, ensure_ascii=False))
        else:
            if os.geteuid() != 0 or not args.confirm or not re.fullmatch(r'[a-f0-9]{64}', args.confirm):
                raise ValueError('Revise e autorize a atualização do chaveiro APT.')
            apply(args.artifact, args.confirm)
            print('Chaves públicas do repositório Linux BR atualizadas.')
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
