"""Per-volume Trash retention with a reviewed list and verified cleanup."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta
import os
from pathlib import Path
from urllib.parse import unquote

from explorer_integrity import checksum
from file_workflows_backend import State, opened_regular
import storage_cleanup


@dataclass(frozen=True)
class RecycleItem:
    name: str
    path: str
    deleted: datetime
    size: int
    reason: str = ''


class Retention:
    def __init__(self, state=None):
        self.state = state or State()

    def load(self, volume):
        return self.state.read().get('trash_retention', {}).get(str(volume), {'days': 0, 'limit_mib': 0})

    def save(self, volume, days, limit_mib):
        with self.state.update() as data:
            data.setdefault('trash_retention', {})[str(volume)] = {'days': days, 'limit_mib': limit_mib}


def metadata(path, expected):
    if checksum(path)[1] != expected:
        raise ValueError('As informações da Lixeira mudaram.')
    with opened_regular(path) as stream:
        data = stream.read(65_537)
    if len(data) > 65_536:
        raise ValueError('Informações da Lixeira inválidas.')
    lines = data.decode('utf-8', errors='replace').splitlines()
    if not lines or lines[0] != '[Trash Info]':
        raise ValueError('Informações da Lixeira inválidas.')
    values = {}
    for line in lines[1:]:
        key, sep, value = line.partition('=')
        if sep:
            values.setdefault(key, value)
    original = values.get('Path', '')
    if not original:
        raise ValueError('Informações da Lixeira incompletas.')
    deleted = values.get('DeletionDate', '')
    try:
        date = datetime.strptime(deleted, '%Y-%m-%dT%H:%M:%S')
    except ValueError:
        date = datetime.strptime(deleted, '%Y%m%dT%H:%M:%S')
    return (unquote(original), date)


def review_retention(volume, days, limit_mib, now=None):
    if type(days) is not int or type(limit_mib) is not int or min(days, limit_mib) < 0:
        raise ValueError('Informe limites de idade e espaço válidos.')
    root = Path(volume)
    plan = storage_cleanup.scan('trash', trash_root=root)
    groups = defaultdict(list)
    for item in plan['entries']:
        if len(item['parts']) < 2:
            continue
        category, name = item['parts'][:2]
        if category == 'info' and (len(item['parts']) != 2 or not name.endswith('.trashinfo')):
            continue
        key = name.removesuffix('.trashinfo') if category == 'info' else name
        groups[key].append(item)
    entries, skipped = [], plan['skipped']
    for name, contents in groups.items():
        data = next((item for item in contents if item['parts'] == ['files', name]), None)
        info = next((item for item in contents if item['parts'] == ['info', name + '.trashinfo']), None)
        if not data or not info or info['directory']:
            skipped += 1
            continue
        try:
            original, date = metadata(root / 'info' / (name + '.trashinfo'), info['sha256'])
            real_size = 0
            for item in contents:
                if item['parts'][0] == 'files':
                    real_size += root.joinpath(*item['parts']).lstat().st_blocks * 512
            entries.append(RecycleItem(name, original, date, real_size))
        except (OSError, ValueError, UnicodeError):
            skipped += 1
    current = sum(item.size for item in entries)
    now = now or datetime.now()
    reviewed = []
    for item in sorted(entries, key=lambda item: (item.deleted, item.name)):
        if days and item.deleted + timedelta(days=days) <= now:
            reason = 'Limite de idade'
        elif limit_mib and current > limit_mib * 1024 ** 2:
            reason = 'Limite de espaço'
        else:
            continue
        reviewed.append(RecycleItem(item.name, item.path, item.deleted, item.size, reason))
        current -= item.size
    return reviewed, skipped, plan


def clean_retention(volume, days, limit_mib, previous, selected, now=None):
    reviewed, _, plan = review_retention(volume, days, limit_mib, now)
    if previous['skipped'] or plan['skipped'] or previous['errors'] or plan['errors']:
        raise ValueError('A leitura da Lixeira ficou incompleta. Verifique os itens no Explorador.')
    wanted = {item.name for item in selected}
    if not wanted or not wanted <= {item.name for item in reviewed}:
        raise ValueError('O conteúdo da Lixeira ou os limites mudaram. Confira a lista novamente.')
    if previous['root_identity'] != plan['root_identity'] or previous['root_mount_id'] != plan['root_mount_id']:
        raise ValueError('O volume mudou. Revise a seleção novamente.')

    def included(item):
        parts = item['parts']
        if len(parts) < 2 or (parts[0] == 'info' and (len(parts) != 2 or not parts[1].endswith('.trashinfo'))):
            return False
        name = parts[1].removesuffix('.trashinfo') if parts[0] == 'info' else parts[1]
        return name in wanted

    retained = [item for item in plan['entries'] if included(item)]
    original = [item for item in previous['entries'] if included(item)]
    if sorted(retained, key=lambda item: item['parts']) != sorted(original, key=lambda item: item['parts']):
        raise ValueError('Pelo menos um item mudou depois da revisão. Confira a lista novamente.')
    return storage_cleanup.clean({**plan, 'entries': retained}, trash_root=volume)
