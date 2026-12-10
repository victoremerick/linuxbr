"""Source-linked history of licensing and billing changes."""
from datetime import date
from functools import lru_cache
import json
from pathlib import Path
from urllib.parse import urlsplit


DATA = Path('/usr/share/linuxbr/store/conditions.json')


@lru_cache(maxsize=1)
def documents():
    try:
        data = json.loads(DATA.read_text(encoding='utf-8'))
        if data['schema'] == 1:
            return {identity.casefold(): product['changes']
                    for product in data['products'] for identity in product['identities']}
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return {}


def changes(item):
    if not item:
        return ()
    ids = (item.get('repository_package', ''), item.get('flatpak_id', ''), item.get('signed_app', ''),
           item.get('discovery_id', ''), item.get('id', ''), urlsplit(item.get('url') or '').hostname or '')
    known = documents()
    rows = next((known[identity.casefold()] for identity in ids if identity.casefold() in known), [])
    return tuple(dict(row, display_date=date.fromisoformat(row['date']).strftime('%d/%m/%Y'))
                 for row in sorted(rows, key=lambda row: row['date'], reverse=True))


def correctable(item):
    if not item or any(item.get(key) for key in ('profile_id', 'program_id', 'appimage_id', 'desktop_id', 'missing_wish')):
        return False
    source = urlsplit(item.get('url') or item.get('source', ''))
    return source.scheme == 'https' and bool(source.hostname) and not source.username and not source.password
