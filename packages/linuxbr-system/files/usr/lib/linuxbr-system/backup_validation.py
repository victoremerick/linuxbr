"""Verify Restic indexes, sample repository data and recover one test file."""

import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time

from credentials import inspect_store, libraries
from network_backup import absolute_path, command, password_input, repository

TIMER = 'linuxbr-backup-validation.timer'
CONFIG = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config') / 'linuxbr' / 'backup-validation.json'
RESULT = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state') / 'linuxbr' / 'backup-validation.json'
GOALS = CONFIG.with_name('backup-objectives.json')
RECOVERY_FIELDS = ('recovered_at', 'snapshot_id', 'snapshot_time', 'restore_seconds')


def load(path):
    try:
        with path.open(encoding='utf-8') as stream:
            result = json.loads(stream.read(32768))
        if isinstance(result, dict):
            return result
    except (OSError, UnicodeError, ValueError):
        pass
    return {}


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            json.dump(data, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def secret(repo, value=None, clear=False):
    gio, provider = libraries()
    if inspect_store()['state'] != 'ready':
        raise RuntimeError('Desbloqueie o cofre de credenciais para verificar o backup.')
    schema = provider.Schema.new('org.linuxbr.BackupValidation', provider.SchemaFlags.NONE,
                                 {'repository': provider.SchemaAttributeType.STRING})
    attrs = {'repository': hashlib.sha256(repo.encode()).hexdigest()}
    cancel = gio.Cancellable()
    deadline = threading.Timer(5, cancel.cancel)
    deadline.daemon = True
    deadline.start()
    try:
        if clear:
            provider.password_clear_sync(schema, attrs, cancel)
            return None
        if value is None:
            result = provider.password_lookup_sync(schema, attrs, cancel)
            if not result:
                raise RuntimeError('A senha do backup precisa ser salva novamente no cofre.')
            return password_input(result)
        if not provider.password_store_sync(schema, attrs, provider.COLLECTION_DEFAULT,
                                            'Linux BR – verificação de backup', value.decode().strip(), cancel):
            raise RuntimeError('Não foi possível salvar a senha no cofre de credenciais.')
    finally:
        deadline.cancel()


def preserve_recovery(result, previous):
    if (previous.get('repository') == result['repository'] and
            previous.get('host', result['host']) == result['host'] and
            previous.get('source', result['source']) == result['source']):
        result.update({key: previous[key] for key in RECOVERY_FIELDS if key in previous})


def observed_date(value):
    if not isinstance(value, str) or len(value) > 50:
        raise ValueError('Data de backup inválida.')
    instant = datetime.fromisoformat(value)
    if instant.tzinfo is None:
        raise ValueError('Data de backup sem fuso horário.')
    return instant


def validate(repo, source, password, run=subprocess.run):
    source = absolute_path(source)
    host = socket.gethostname()
    result = {'repository': repo, 'host': host, 'source': source,
              'checked_at': datetime.now(timezone.utc).isoformat(),
              'index_and_sample': False, 'file': False}
    preserve_recovery(result, load(RESULT))
    options = dict(input=password, stderr=subprocess.DEVNULL, check=False)
    try:
        checked = run(command(repo, 'check', '--read-data-subset=50M'),
                      stdout=subprocess.DEVNULL, timeout=1200, **options)
        result['index_and_sample'] = checked.returncode == 0
        if not result['index_and_sample']:
            return result
        listed = run(command(repo, 'snapshots', '--json', '--host', host, '--latest', '1'),
                     stdout=subprocess.PIPE, timeout=120, **options)
        if listed.returncode or len(listed.stdout) > 65536:
            return result
        snapshots = json.loads(listed.stdout)
        if not isinstance(snapshots, list):
            return result
        path = PurePosixPath(source)
        candidates = []
        for snapshot in snapshots:
            if (not isinstance(snapshot, dict) or snapshot.get('hostname') != host or
                    not isinstance(snapshot.get('id'), str) or not re.fullmatch(r'[0-9a-f]{64}', snapshot['id']) or
                    not isinstance(snapshot.get('paths'), list)):
                continue
            if any(isinstance(root, str) and PurePosixPath(root).is_absolute() and path.is_relative_to(root)
                   for root in snapshot['paths']):
                candidates.append((observed_date(snapshot['time']), snapshot['id']))
        if not candidates:
            return result
        snapshot_time, snapshot_id = max(candidates)
        started = time.monotonic()
        recovered = run(command(repo, 'dump', snapshot_id, source),
                        stdout=subprocess.DEVNULL, timeout=300, **options)
        if recovered.returncode == 0:
            result.update(file=True, recovered_at=datetime.now(timezone.utc).isoformat(),
                          snapshot_id=snapshot_id, snapshot_time=snapshot_time.isoformat(),
                          restore_seconds=round(time.monotonic() - started, 3))
    except (KeyError, OSError, ValueError, subprocess.SubprocessError):
        pass
    return result


def goals(data):
    valid = {}
    for key, maximum in (('rpo_hours', 8760), ('rto_minutes', 10080)):
        value = data.get(key)
        if type(value) is int and 1 <= value <= maximum:
            valid[key] = value
    return valid


def progress_to_goals(result, expected, now):
    status = {}
    if result.get('host') != socket.gethostname():
        return status
    try:
        age = now - observed_date(result['snapshot_time'])
        if 'rpo_hours' in expected and age >= timedelta(0):
            status['rpo'] = age <= timedelta(hours=expected['rpo_hours'])
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    seconds = result.get('restore_seconds')
    if 'rto_minutes' in expected and type(seconds) in (float, int) and 0 <= seconds < float('inf'):
        status['rto'] = seconds <= expected['rto_minutes'] * 60
    return status


def timer(*options):
    subprocess.run(['/usr/bin/systemctl', '--user', *options, TIMER], check=True, timeout=12)


def check_locked(repo, source, password):
    RESULT.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = os.open(RESULT.with_suffix('.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Já existe uma verificação de backup em andamento.') from None
        result = validate(repo, source, password)
        write(RESULT, result)
        return result
    finally:
        os.close(lock)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('run', 'check', 'enable', 'disable'))
    parser.add_argument('--host')
    parser.add_argument('--user')
    parser.add_argument('--port', type=int)
    parser.add_argument('--directory')
    parser.add_argument('--source')
    args = parser.parse_args()
    try:
        old = load(CONFIG)
        if args.action == 'disable':
            timer('disable', '--now')
            CONFIG.unlink(missing_ok=True)
            if old.get('repository'):
                secret(old['repository'], clear=True)
            return 0
        if args.action == 'run':
            if not old:
                return 0
            repo, source = old['repository'], old['source']
            try:
                password = secret(repo)
            except Exception:
                result = {'repository': repo, 'host': socket.gethostname(), 'source': source,
                          'checked_at': datetime.now(timezone.utc).isoformat(), 'credential_unavailable': True}
                preserve_recovery(result, load(RESULT))
                write(RESULT, result)
                raise RuntimeError('A senha do backup está indisponível no cofre de credenciais.') from None
        else:
            repo = repository(args.host, args.user, args.port, args.directory)
            source = absolute_path(args.source)
            password = password_input(sys.stdin.buffer.readline(4096).decode().removesuffix('\n'))
        if args.action == 'enable':
            secret(repo, password)
            write(CONFIG, {'repository': repo, 'source': source})
            try:
                timer('enable', '--now')
            except (OSError, subprocess.SubprocessError):
                if old:
                    write(CONFIG, old)
                else:
                    CONFIG.unlink(missing_ok=True)
                if old.get('repository') != repo:
                    secret(repo, clear=True)
                raise
            if old.get('repository') and old['repository'] != repo:
                secret(old['repository'], clear=True)
            print('Verificação semanal ativada para esta conta.')
            return 0
        result = check_locked(repo, source, password)
        if not result['index_and_sample']:
            raise RuntimeError('A verificação dos índices e da amostra falhou. Confira a conexão e o repositório.')
        print('Índices e amostra do repositório verificados.')
        if not result['file']:
            raise RuntimeError('O arquivo de teste não pôde ser recuperado da cópia mais recente deste computador.')
        print('Arquivo de teste recuperado e conferido sem gravar sobre os originais.')
        return 0
    except (OSError, subprocess.SubprocessError, RuntimeError, TypeError, ValueError, KeyError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except Exception:
        print('Não foi possível usar o cofre de credenciais da sessão.', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
