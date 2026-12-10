"""Review UEFI boot entries and reversibly reorder the entries already present."""

import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

from boot_backend import STATE, atomic


EFIVARS = Path('/sys/firmware/efi/efivars')
LIVE_MEDIUM = Path('/run/live/medium')
EFI_TOOL = '/usr/bin/efibootmgr'
ENTRY = re.compile(r'^Boot([0-9A-Fa-f]{4})([* ]?)[ \t]+(.*)$')
DISK_PATH = re.compile(r'^(?:HD|File|PciRoot|VenHw|VenMedia|USB|BBS|FvFile|MAC|IPv4|IPv6|CDROM)\(')
BOOT_LINE = re.compile(r'^BootOrder:\s*([0-9A-Fa-f]{4}(?:,[0-9A-Fa-f]{4})*)\s*$')


def run(*arguments):
    try:
        result = subprocess.run(arguments, capture_output=True, text=True, timeout=8,
                                env=dict(os.environ, LC_ALL='C.UTF-8'))
    except subprocess.TimeoutExpired as error:
        raise RuntimeError('O firmware excedeu o tempo de resposta.') from error
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip()[-1800:] or 'A consulta ao firmware falhou.')
    return result.stdout


def parse(raw):
    rows = {}
    order = []
    current = next_boot = None
    for line in raw.splitlines():
        if match := BOOT_LINE.fullmatch(line):
            order = match[1].upper().split(',')
        elif match := re.fullmatch(r'Boot(Current|Next):\s*([A-Fa-f0-9]{4})\s*', line):
            if match[1] == 'Current':
                current = match[2].upper()
            else:
                next_boot = match[2].upper()
        elif match := ENTRY.fullmatch(line):
            identifier, active, detail = match.groups()
            parts = detail.split('\t', 1)
            if len(parts) == 2:
                label, path = parts
            else:
                divided = re.split(r'\s+(?=(?:HD|File|PciRoot|VenHw|VenMedia|USB|BBS|FvFile|MAC|IPv4|IPv6|CDROM)\()', detail, maxsplit=1)
                label, path = divided if len(divided) == 2 else (detail, '')
            label = ''.join(char for char in label if char.isprintable()).strip()[:160] or 'Entrada sem nome'
            loader = re.search(r'file\((\\efi\\[^()]+\.efi)\)', path, re.I)
            filename = loader[1].casefold() if loader else ''
            windows = filename == r'\efi\microsoft\boot\bootmgfw.efi'
            rows[identifier.upper()] = dict(id=identifier.upper(), name=label, active=active == '*', windows=windows,
                selectable=bool(active == '*' and DISK_PATH.match(path.strip()) and filename),
                device=hashlib.sha256(path.encode()).hexdigest())
    available = bool(order and len(order) == len(set(order)) and all(item in rows for item in order))
    inventory = [rows[item] for item in sorted(rows)]
    identities = hashlib.sha256(json.dumps(inventory, sort_keys=True).encode()).hexdigest()
    revision = hashlib.sha256(json.dumps([order, identities]).encode()).hexdigest()
    row_order = list(dict.fromkeys([*(item for item in order if item in rows), *sorted(rows)]))
    return dict(available=available, order=order, current=current, next=next_boot,
                entries=[rows[item] for item in row_order], identities=identities, revision=revision)


def firmware():
    if not EFIVARS.is_dir():
        raise ValueError('O computador precisa estar iniciado em modo UEFI para consultar estas opções.')
    return parse(run(EFI_TOOL, '--verbose'))


def backup_record(path):
    try:
        record = json.loads(path.read_bytes())
        if (not isinstance(record['order'], list) or not record['order']
                or any(not re.fullmatch(r'[A-F0-9]{4}', item) for item in record['order'])
                or not isinstance(record['set_order'], list) or len(set(record['order'])) != len(record['order'])
                or set(record['order']) != set(record['set_order'])
                or not re.fullmatch(r'[a-f0-9]{64}', record['identities'])):
            return None
        return record
    except (OSError, ValueError, KeyError, TypeError):
        return None


def can_restore(current, backup):
    return bool(backup and current['available'] and backup['identities'] == current['identities']
                and backup['set_order'] == current['order'])


def status():
    current = firmware()
    current['can_restore'] = can_restore(current, backup_record(STATE / 'uefi-previous.json'))
    current['live'] = LIVE_MEDIUM.is_dir()
    return current


def set_order(order):
    run(EFI_TOOL, '--bootorder', ','.join(order))
    observed = firmware()
    if observed['order'] != order:
        raise RuntimeError('O firmware não confirmou a ordem solicitada.')


def apply(request):
    if os.geteuid() != 0:
        raise PermissionError('Autenticação administrativa necessária.')
    if LIVE_MEDIUM.is_dir():
        raise ValueError('Altere a ordem de inicialização após concluir a instalação do sistema.')
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    previous = STATE / 'uefi-previous.json'
    fd = os.open(STATE / 'lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, 'r+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = firmware()
        if not current['available'] or request.get('revision') != current['revision']:
            raise ValueError('As entradas ou a ordem do firmware mudaram. Consulte novamente.')
        before = current['order']
        action = request.get('action')
        if action == 'restore':
            recorded = backup_record(previous)
            if not can_restore(current, recorded):
                raise ValueError('A ordem anterior não é compatível com as entradas que o firmware tem agora.')
            desired = recorded['order']
        elif action == 'set-default':
            item = request.get('id')
            if item not in before or not any(row['id'] == item and row['selectable'] for row in current['entries']):
                raise ValueError('Escolha uma entrada de sistema ativa que já esteja na ordem UEFI.')
            desired = [item, *(entry for entry in before if entry != item)]
        else:
            raise ValueError('Ação de firmware inválida.')
        if desired == before:
            return status()

        old_record = previous.read_bytes() if previous.exists() else None
        atomic(previous, json.dumps(dict(order=before, set_order=desired, identities=current['identities'])).encode())
        try:
            set_order(desired)
        except (RuntimeError, ValueError, OSError) as error:
            try:
                updated = firmware()
                if updated['identities'] != current['identities']:
                    raise RuntimeError('As entradas do firmware mudaram durante a gravação.')
                if updated['order'] != before:
                    set_order(before)
            except (RuntimeError, ValueError, OSError):
                raise RuntimeError('O firmware mudou e não foi possível restaurar a ordem automaticamente. Consulte a ordem atual.') from error
            if old_record is None:
                previous.unlink(missing_ok=True)
            else:
                atomic(previous, old_record)
            raise
        if action == 'restore':
            previous.unlink(missing_ok=True)
        return status()


if __name__ == '__main__':
    try:
        result = status() if sys.argv[1:] == ['--status'] else apply(json.loads(sys.stdin.buffer.read(8192)))
    except (OSError, RuntimeError, ValueError, TypeError, AttributeError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
    print(json.dumps(result, ensure_ascii=False))
