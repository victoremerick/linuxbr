"""Search filters and private activity for the storefront."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path

import store_backend as backend
import store_discovery
import store_products
from store_sources import atomic_write


FORMATS = ('DEB', 'Flatpak', 'Snap', 'Homebrew', 'Nix', 'AppImage', 'Windows', 'Web')
PAGE_SIZE = 24
LIMIT = 50


def formats(item):
    if item.get('package_format'):
        return {item['package_format']}
    if item['kind'] != 'linux':
        return {'Web' if item['kind'] == 'web' else 'Windows'}
    manager = (item.get('optional_target') or {}).get('manager')
    return {name for name, present in (
        ('DEB', item.get('repository_package') or item.get('package') or backend.NATIVE_PACKAGES.get(item['id'])),
        ('Flatpak', item.get('flatpak_id') or backend.FLATPAK_PACKAGES.get(item['id'])),
        ('Snap', manager == 'snap'),
        ('Homebrew', manager == 'brew'),
    ) if present}


def identity(item):
    return item.get('wish_key') or store_products.key(item) or item['id']


def entry_id(row):
    return f'discovery:{row[1]}:{row[2]}'


def result_set(entries, terms, discovery_only=False, use_discovery=False, wanted_ids=None):
    query, kind, package_format, category = terms
    local = [] if discovery_only else backend.search(entries, query, kind, category)
    local = [item for item in local
             if (not package_format or package_format in formats(item))
             and (wanted_ids is None or item['id'] in wanted_ids)]
    known = store_discovery.local_source_keys(local)
    external = ()
    if use_discovery:
        external = tuple(row for row in store_discovery.rows(query, kind, package_format, category)
                         if (row[1], row[2]) not in known
                         and (wanted_ids is None or entry_id(row) in wanted_ids))
    return local, external


def pages(total):
    return max(1, (total + PAGE_SIZE - 1) // PAGE_SIZE)


def page(local, external, number):
    start = number * PAGE_SIZE
    stop = start + PAGE_SIZE
    return local[start:stop] + [store_discovery.entry(row)
                                for row in external[max(0, start - len(local)):max(0, stop - len(local))]]


def result_ids(local, external):
    return [item['id'] for item in local] + [entry_id(row) for row in external]


class PrivateActivity:
    def __init__(self, path=None):
        if path is None:
            base = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state'))
            path = base / 'linuxbr/store/activity.json'
        self.path = Path(path)

    def read(self):
        try:
            if self.path.stat().st_size > 20 * 1024 * 1024:
                raise ValueError('O arquivo de atividade da Loja é muito grande.')
            contents = json.loads(self.path.read_text(encoding='utf-8'))
        except FileNotFoundError:
            contents = {}
        if not isinstance(contents, dict):
            raise ValueError('O arquivo de atividade da Loja é inválido.')
        for key in ('wishlist', 'searches', 'appimages'):
            contents.setdefault(key, {})
            if not isinstance(contents[key], dict):
                raise ValueError('O arquivo de atividade da Loja é inválido.')
        return contents

    @contextmanager
    def update(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(self.path.with_suffix('.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'rb') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            state = self.read()
            yield state
            atomic_write(self.path, json.dumps(state, ensure_ascii=False, separators=(',', ':')).encode(), 0o600)

    def wish(self, item, preferred, alert, available):
        with self.update() as state:
            wishes = state['wishlist']
            key = identity(item)
            if key not in wishes and len(wishes) >= LIMIT:
                raise ValueError(f'A lista de desejos aceita até {LIMIT} itens.')
            wishes[key] = {'id': item['id'], 'name': item['name'], 'kind': item.get('kind', 'linux'), 'preferred': preferred,
                           'alert': bool(alert), 'available': preferred in available}

    def alerts(self, available_for):
        fresh = []
        with self.update() as state:
            for key, item in state['wishlist'].items():
                if not item['alert'] or not item['preferred']:
                    continue
                available = item['preferred'] in available_for(key, item)
                if available and not item['available']:
                    fresh.append((item['name'], item['preferred']))
                item['available'] = available
        return fresh

    def save_search(self, name, filters, found):
        if not name.strip() or len(name) > 80 or len(found) > 5000 or len(found) < 1:
            raise ValueError('Dê um nome e refine a consulta para salvar entre 1 e 5.000 resultados.')
        with self.update() as state:
            searches = state['searches']
            if name not in searches and len(searches) >= LIMIT:
                raise ValueError(f'A Loja aceita até {LIMIT} pesquisas salvas.')
            searches[name] = {'filters': list(filters), 'seen': sorted(set(found)),
                              'saved_at': datetime.now(timezone.utc).isoformat(timespec='seconds')}

    def mark_seen(self, name, found):
        if len(found) > 5000:
            raise ValueError('Refine a pesquisa antes de marcar mais de 5.000 resultados como vistos.')
        with self.update() as state:
            if name in state['searches']:
                state['searches'][name]['seen'] = sorted(set(found))

    def delete(self, group, key):
        if group not in ('wishlist', 'searches'):
            raise ValueError('Lista desconhecida.')
        with self.update() as state:
            state[group].pop(key, None)
