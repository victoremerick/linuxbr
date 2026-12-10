"""Search the discovery snapshot bundled with the system package."""
from functools import lru_cache
from datetime import date
import gzip
from hashlib import sha256
import json
from pathlib import Path

from store_backend import FLATPAK_PACKAGES, NATIVE_PACKAGES, folded


CATALOG = Path('/usr/share/linuxbr/store/discovery.json.gz')
CATEGORY = 'Catálogo ampliado'
LIMIT_PER_KIND = 24
LINUX_ICONS = {
    'Debian': 'package-x-generic',
    'Flathub': 'system-software-install',
    'Snap': 'application-x-snap',
    'Homebrew': 'utilities-terminal',
    'Nixpkgs': 'package-x-generic',
}
FORMATS = {'Debian': 'DEB', 'Flathub': 'Flatpak', 'Snap': 'Snap', 'Homebrew': 'Homebrew',
           'Nixpkgs': 'Nix', 'WinGet': 'Windows', 'Scoop': 'Windows',
           'Site do serviço': 'Web'}

def snapshot_date():
    try:
        info = json.loads(CATALOG.with_name('discovery-info.json').read_text(encoding='utf-8'))
        reviewed = date.fromisoformat(info['reviewed'])
        return reviewed.strftime('%d/%m/%Y') if index() else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


@lru_cache(maxsize=1)
def index():
    try:
        with gzip.open(CATALOG, 'rt', encoding='utf-8') as source:
            base = json.load(source)
    except (OSError, ValueError):
        return []
    try:
        with gzip.open(CATALOG.with_name('discovery-expansion.json.gz'), 'rt', encoding='utf-8') as source:
            extra = json.load(source)
    except (OSError, ValueError):
        extra = []
    seen = set()
    result = []
    for row in (*base, *extra):
        if not isinstance(row, list) or len(row) != 6 or not all(isinstance(value, str) for value in row):
            continue
        kind, provider, identity, name, category, reference = row
        key = (kind, provider, identity.casefold())
        if kind not in ('linux', 'windows', 'web') or key in seen:
            continue
        seen.add(key)
        result.append((*row, folded(f'{name} {identity} {provider} {category}'), folded(name)))
    return result


@lru_cache(maxsize=16)
def rows(query='', kind='', package_format='', category=''):
    value = folded(query.strip())
    if value and (len(value) > 100 or not any(char.isalnum() for char in value)):
        return ()
    words = value.split()
    matches = (
        row for row in index()
        if (not kind or row[0] == kind)
        and (not package_format or FORMATS.get(row[1]) == package_format)
        and (not category or category == CATEGORY or display_category(row[4]) == category)
        and all(word in row[6] for word in words)
    )
    return tuple(sorted(matches, key=lambda row: (row[7] != value, not row[7].startswith(value),
                                                   row[7], row[0], row[1], row[2])))


CATEGORY_NAMES = {
    'Imagem e criação': {'graphics', 'photography', 'image', 'design', 'imagem', 'criação', 'gráficos'},
    'Internet e comunicação': {'network', 'web', 'web-browser', 'internet', 'chat', 'email', 'comunicação', 'conectividade', 'mapas'},
    'Jogos': {'games', 'game', 'jogos'},
    'Música e vídeo': {'audiovideo', 'audio', 'video', 'sound', 'multimedia', 'áudio', 'música', 'vídeo'},
    'Produtividade': {'office', 'texteditors', 'wordprocessors', 'officebusiness', 'produtividade', 'escritório'},
    'Utilitários': {'utility', 'utils', 'archiving', 'terminal', 'x11', 'utilitários', 'ferramentas de terminal'},
    'Desenvolvimento': {'development', 'devel', 'ide', 'database', 'vcs', 'desenvolvimento'},
    'Educação': {'education', 'science', 'math', 'astronomy', 'edu', 'educação', 'ciência'},
    'Sistema': {'system', 'admin', 'shells', 'settings', 'sistema'},
}


@lru_cache(maxsize=512)
def display_category(raw):
    tags = {part.strip().casefold() for part in raw.replace(';', ',').split(',')}
    return next((label for label, aliases in CATEGORY_NAMES.items()
                 if label.casefold() in tags or tags & aliases), CATEGORY)


@lru_cache(maxsize=48)
def search(query, kind=''):
    value = folded(query.strip())
    if not 2 <= len(value) <= 100 or not any(char.isalnum() for char in value):
        return ()
    groups = {}
    for row in rows(value, kind):
        matches = groups.setdefault(row[0], [])
        if len(matches) < LIMIT_PER_KIND:
            matches.append(row)

    results = []
    for matches in groups.values():
        results.extend(entry(row) for row in matches)
    return tuple(results)


def entry(row):
    platform, provider, identity, name, category, reference, _, _ = row
    description = {
        'linux': 'Consulte o pacote na fonte de origem.',
        'windows': f'Programa Windows encontrado no índice {provider}.',
        'web': 'Use o serviço em uma janela própria do Chromium.',
    }[platform]
    note = {
        'linux': ('Consulte os requisitos da fonte para usar este formato.' if provider == 'Nixpkgs'
                  else 'Pesquise também em Fontes configuradas para instalar com um gerenciador do sistema.'),
        'windows': 'Consulte o manifesto para identificar o fornecedor. A execução pelo Wine ainda não foi testada.',
        'web': 'O acesso exige internet. Login, assinatura e recursos variam por serviço.',
    }[platform]
    item = dict(id=f'discovery:{provider}:{identity}', name=name,
                kind=platform, category=display_category(category), discovery_provider=provider,
                discovery_id=identity, description=description, source=reference, note=note,
                package_format=FORMATS.get(provider, ''), keywords=f'{identity} {provider} {category}')
    if platform == 'web':
        item['url'] = reference
    elif platform == 'linux':
        item['icon'] = LINUX_ICONS.get(provider, 'package-x-generic')
    return item


def link_key(row):
    return sha256('\0'.join(row[:3]).encode()).hexdigest()


def linked_entry(identifier):
    return next((entry(row) for row in index() if link_key(row) == identifier), None)


def local_source_keys(entries):
    available = set()
    for item in entries:
        package = item.get('repository_package') or NATIVE_PACKAGES.get(item.get('id'))
        flatpak = item.get('flatpak_id') or FLATPAK_PACKAGES.get(item.get('id'))
        if package:
            available.add(('Debian', package))
        if flatpak:
            available.add(('Flathub', flatpak))
        target = item.get('optional_target')
        if target:
            provider = {'snap': 'Snap', 'brew': 'Homebrew'}.get(target['manager'])
            available.add((provider, target['target']))
    return available


def merge(entries, discovery_entries):
    available = local_source_keys(entries)
    return entries + [item for item in discovery_entries
                      if (item['discovery_provider'], item['discovery_id']) not in available]
