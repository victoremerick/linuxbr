"""Read same-origin manifest shortcuts and expose explicitly approved actions."""

import hashlib
from html.parser import HTMLParser
import json
import re
from urllib.parse import urljoin, urlsplit

import webapps_backend as backend
from webapps_links import same_origin_start


ACTION_ID = re.compile('[a-f0-9]{16}')
MAX_ACTIONS = 12
MAX_RECORD = 128 * 1024


class ManifestLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == 'link' and 'manifest' in (values.get('rel') or '').lower().split() and values.get('href'):
            self.links.append(values['href'])


def checked_action(item, row, base):
    if not isinstance(row, dict) or not isinstance(row.get('url'), str):
        raise ValueError('Ação de manifesto inválida.')
    name = backend.clean_name(row.get('short_name') or row.get('name'))
    target = same_origin_start(item, urljoin(base, row['url']))
    identifier = hashlib.sha256((name + '\0' + target).encode()).hexdigest()[:16]
    return dict(id=identifier, name=name, url=target)


def discover(identifier):
    from webapp_icons import fetch

    item = backend.read_record(identifier)
    origin = urlsplit(item['url']).hostname
    html, final = fetch(item['url'], 512 * 1024, origin=origin, accept='text/html')
    parser = ManifestLinks()
    parser.feed(html.decode('utf-8', 'replace'))
    if not parser.links:
        return []
    uri = same_origin_start(item, urljoin(final, parser.links[0]))
    raw, manifest_url = fetch(uri, 512 * 1024, origin=origin, accept='application/manifest+json,application/json')
    manifest = json.loads(raw)
    shortcuts = manifest.get('shortcuts', []) if isinstance(manifest, dict) else []
    if not isinstance(shortcuts, list):
        return []
    approved = {}
    for row in shortcuts[:64]:
        try:
            matched = checked_action(item, row, manifest_url)
        except (TypeError, ValueError):
            continue
        approved.setdefault(matched['id'], matched)
        if len(approved) >= MAX_ACTIONS:
            break
    return list(approved.values())


def path(item):
    return backend.root() / 'actions' / (backend.app_id(item['url']) + '.json')


def saved(item):
    record = path(item)
    if record.is_symlink():
        return []
    try:
        if record.stat().st_size > MAX_RECORD:
            return []
        data = json.loads(record.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    validated = {}
    for row in data[:MAX_ACTIONS]:
        try:
            action = checked_action(item, row, item['url'])
        except (ValueError, TypeError):
            continue
        if row.get('id') == action['id']:
            validated.setdefault(action['id'], action)
    return list(validated.values())


def approve(identifier, items):
    item = backend.read_record(identifier)
    if len(items) > MAX_ACTIONS:
        raise ValueError('Selecione no máximo 12 ações.')
    validated = [checked_action(item, row, item['url']) for row in items]
    backend.atomic_write(path(item), json.dumps(validated, ensure_ascii=False, indent=2) + '\n')
    backend.save_record(identifier, item)


def desktop_actions(item):
    rows = saved(item)
    if not rows:
        return ''
    text = 'Actions=' + ';'.join('action-' + row['id'] for row in rows) + ';\n'
    for row in rows:
        text += (f"\n[Desktop Action action-{row['id']}]\nName={backend.desktop_escape(row['name'])}\n"
                 f"Exec=/usr/bin/linuxbr-webapps --menu-action {item['id']}:{row['id']}\n")
    return text


def resolve(action):
    identifier, _, command = action.partition(':')
    item = backend.read_record(identifier)
    if not ACTION_ID.fullmatch(command):
        raise ValueError('Ação do menu inválida.')
    match = next((row for row in saved(item) if row['id'] == command), None)
    if match is None:
        raise ValueError('Esta ação não está mais disponível no menu do aplicativo.')
    return item, match['url']
