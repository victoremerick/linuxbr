#!/usr/bin/env python3
"""Build a source-checked discovery expansion without replacing the baseline."""
import argparse
from collections import Counter, defaultdict
import csv
from datetime import date
import gzip
from hashlib import file_digest
import ipaddress
import json
import lzma
from pathlib import Path
import re
import sqlite3
import subprocess
import tarfile
import tempfile
import unicodedata
from urllib.parse import quote, urlsplit
import zipfile


ROOT = Path(__file__).resolve().parents[1]
STORE = ROOT / 'packages/linuxbr-system/files/usr/share/linuxbr/store'
BASELINE = ROOT / 'reports/catalogo-loja/inventario.csv'
SOURCE_URLS = {
    'debian-release': 'https://deb.debian.org/debian/dists/trixie/InRelease',
    'debian-packages.xz': 'https://deb.debian.org/debian/dists/trixie/main/binary-amd64/Packages.xz',
    'debian-packages-all.xz': 'https://deb.debian.org/debian/dists/trixie/main/binary-all/Packages.xz',
    'debian-contents.gz': 'https://deb.debian.org/debian/dists/trixie/main/Contents-amd64.gz',
    'debian-contents-all.gz': 'https://deb.debian.org/debian/dists/trixie/main/Contents-all.gz',
    'nixpkgs-packages.br': 'https://channels.nixos.org/nixos-unstable/packages.json.br',
    'nixpkgs-revision': 'https://channels.nixos.org/nixos-unstable/git-revision',
    'scoop-main.tgz': 'https://codeload.github.com/ScoopInstaller/Main/tar.gz/refs/heads/master',
    'scoop-extras.tgz': 'https://codeload.github.com/ScoopInstaller/Extras/tar.gz/refs/heads/master',
    'winget-source.msix': 'https://cdn.winget.microsoft.com/cache/source.msix',
}
ASSEMBLE_FIELDS = ('platform', 'publisher_index', 'id', 'name', 'category', 'reference')
BOOKKEEPING = {
    'admin': 'System', 'database': 'Development', 'devel': 'Development',
    'editors': 'Office', 'education': 'Education', 'electronics': 'Development',
    'games': 'Game', 'gnome': 'Utilities', 'graphics': 'Graphics', 'hamradio': 'Network',
    'kde': 'Utilities', 'mail': 'Network', 'math': 'Science', 'net': 'Network',
    'science': 'Science', 'shells': 'System', 'sound': 'AudioVideo', 'text': 'Office',
    'utils': 'Utility', 'vcs': 'Development', 'video': 'AudioVideo', 'web': 'Network', 'x11': 'Utility',
}
EXCLUDED_SECTIONS = {
    'debug', 'doc', 'fonts', 'interpreters', 'kernel', 'libdevel', 'libs', 'localization',
    'metapackages', 'oldlibs', 'otherosfs', 'python', 'ruby', 'rust', 'tasks', 'translations',
}
ID = re.compile(r'[a-z0-9][a-z0-9+_.-]{1,170}', re.I)
DEB_AUX = re.compile(r'(^lib(?:32|64)?[a-z]|-(?:arch|common|data|dbgsym|debug|dev|doc|docs|examples?|'
                     r'headers|i18n|lang(?:pack)?|l10n|locale|manual|module|plugins?|samples?|symbols|tests?)$)', re.I)
VARIATION = re.compile(r'(?:[-_.](?:aarch64|amd64|arm64|beta|binary|bin|bundle|canary|daily|debug|devel|'
                       r'edge|git|latest|legacy|lts|nightly|portable|preview|rc\d*|stable|static|unwrapped|win32|'
                       r'win64|x86|x86[-_]64|x64|desktop|cli)|(?:[_.-]v?[0-9]+(?:[_.-][0-9]+){0,3}))$', re.I)
UNSUITABLE_IDS = re.compile(
    r'(?:^(?:adb$|fastboot$|busybox-lean$|bundletool$|apimtemplate$|aws-crt-|gstreamer-|gtk-engine-|qt-style-|wine-ge-|linux-firmware-|kodi-addon-|'
    r'gsettings-desktop-schemas|linux-kernel-|virtualbox-guest)|'
    r'(?:-daemon|-minhook|-redistributable|-runtime|-schemas|-vcredist|-wsl|wsl[0-9]*)$)', re.I)
AUXILIARY = re.compile(
    r'^(?:(?:an? |the )?(?:\w+[- ]?){0,2}(?:bindings|compatibility layer|development headers|'
    r'library|plugin|shim|runtime|redistributable|language pack|fonts?|icon pack|test data)\b|'
    r'(?:(?:addon|extensions?|plugins?|skins?|themes?) (?:for|of) |(?:dummy|transitional|metapackage)\b))'
    r'|\b(?:kernel module|google chrome extension|visual studio code extension|test suite only|'
    r'private use only|self-hosted beta|driver package|executable packer|loader helper|build wrapper|'
    r'library (?:tools|utilities|binaries))\b', re.I)
EXCLUDED_TOPIC = re.compile(
    r'\b(?:artificial intelligence|inteligência artificial|machine learning|large language models?|'
    r'neural network|chatgpt|openai|gpt(?:[- ]?[2345])?|llm[s]?|stable diffusion|ollama|copilot|'
    r'generative models?|ai|claude|gemini|deepseek|qwen|aider|hugging.?face|codex|anthropic|agentsview)\b|'
    r'[a-z0-9](?:ai|llm)(?:[. /_-]|$)', re.I)
PROJECT_HOSTS = {'github.com', 'gitlab.com', 'codeberg.org', 'sr.ht', 'git.sr.ht', 'bitbucket.org', 'gitee.com',
                 'sourceforge.net', 'launchpad.net', 'invent.kde.org', 'gitlab.gnome.org', 'gitlab.freedesktop.org'}


def norm(value):
    return ''.join(c for c in unicodedata.normalize('NFKD', value.casefold()) if c.isalnum())


def eligible_url(value, https=False):
    if not isinstance(value, str) or not value or len(value) > 1900 or any(
            ord(character) <= 32 or ord(character) == 127 or character == '\\' for character in value):
        return ''
    try:
        ref = urlsplit(value)
        if (ref.scheme not in (('https',) if https else ('http', 'https'))
            or not ref.hostname or '.' not in ref.hostname or ref.username or ref.password
            or ref.port not in (None, 80, 443)
            or ref.hostname.endswith(('.local', '.localhost', '.invalid', '.internal', '.test'))):
            return ''
        try:
            if not ipaddress.ip_address(ref.hostname).is_global:
                return ''
        except ValueError:
            pass
    except ValueError:
        return ''
    return value


def project(value):
    ref = urlsplit(value)
    host = (ref.hostname or '').removeprefix('www.').casefold()
    if not host or host in {'example.com', 'example.org', 'example.net'}:
        return ''
    parts = [part for part in ref.path.lower().split('/') if part]
    if host in PROJECT_HOSTS:
        required = 1 if host == 'launchpad.net' else 2
        if len(parts) < required:
            return ''
        return host + '/' + '/'.join(parts[:required]).removesuffix('.git')
    if host.endswith('.sourceforge.net'):
        return 'sourceforge.net/projects/' + host.split('.')[0]
    if host.endswith('.github.io') and parts:
        return 'github.com/' + host.split('.')[0] + '/' + parts[0]
    return host + ('/' + '/'.join(parts[:2]) if parts else '')


def aliases(name, identity, is_web=False):
    leaf = re.split(r'[:/]', identity)[-1]
    short_id = leaf.rsplit('.', 1)[-1] if re.fullmatch(r'(?:[A-Za-z0-9_-]+\.)+[A-Za-z0-9_-]+', leaf) else leaf
    roots = (name,) if is_web else (name, leaf, short_id)
    result = {norm(value) for value in roots}
    for value in roots:
        value = re.sub(r'\s*[\[(](?:Windows|Linux|64.?bit|32.?bit|portable|legacy)[\])]\s*$', '', value, flags=re.I)
        while VARIATION.search(value):
            value = VARIATION.sub('', value)
        result.add(norm(value))
    return {word for word in result if len(word) > 1}


def checksum(path):
    with path.open('rb') as stream:
        return file_digest(stream, 'sha256').hexdigest()


def signed_debian(base, gpg_ring):
    checks = {
        'debian-packages.xz': 'main/binary-amd64/Packages.xz',
        'debian-packages-all.xz': 'main/binary-all/Packages.xz',
        'debian-contents.gz': 'main/Contents-amd64.gz',
        'debian-contents-all.gz': 'main/Contents-all.gz',
    }
    clear = subprocess.run(['/usr/bin/gpgv', '--keyring', str(gpg_ring), '--output', '-', str(base / 'debian-release')],
                           check=True, capture_output=True, text=True).stdout
    if not re.search(r'^Codename: trixie$', clear, re.M) or not re.search(r'^Origin: Debian$', clear, re.M):
        raise ValueError('O índice não corresponde ao Debian trixie oficial.')
    signed = dict((path, (digest, size)) for digest, size, path in re.findall(
        r'^ ([a-f0-9]{64})\s+([0-9]+) ([^\s]+)$', clear, re.M))
    for raw, repository in checks.items():
        path = base / raw
        if (checksum(path), str(path.stat().st_size)) != signed.get(repository):
            raise ValueError('Checksum divergente no índice Debian: ' + raw)


def deb822(stream, fields):
    row = {}
    pending = ''
    for line in stream:
        if line == '\n':
            yield row
            row = {}
            pending = ''
        elif line.startswith(' '):
            if pending == 'Tag':
                row[pending] += ' ' + line.strip()
        else:
            key, _, value = line.rstrip('\n').partition(': ')
            pending = key
            if key in fields:
                row[key] = value
    if row:
        yield row


def debian_candidates(data, gpg_ring, stats):
    signed_debian(data, gpg_ring)
    paths = defaultdict(set)
    for name in ('debian-contents.gz', 'debian-contents-all.gz'):
        with gzip.open(data / name, 'rt', encoding='utf-8', errors='replace') as stream:
            for line in stream:
                path, _, packages = line.strip().rpartition(' ')
                path = path.rstrip()
                leaf = path.rsplit('/', 1)[-1]
                if ((path.startswith(('usr/bin/', 'usr/sbin/', 'usr/games/')) and path.count('/') == 2)
                        or (path.startswith('usr/share/applications/') and path.endswith('.desktop'))):
                    if ' ' in leaf or len(leaf) < 2:
                        continue
                    for packed in packages.split(','):
                        paths[packed.rsplit('/', 1)[-1]].add(path)
    selected = {}
    fields = {'Package', 'Source', 'Section', 'Description', 'Architecture', 'Homepage', 'Tag', 'SHA256', 'Filename'}
    for name in ('debian-packages.xz', 'debian-packages-all.xz'):
        with lzma.open(data / name, 'rt', encoding='utf-8', errors='replace') as stream:
            for row in deb822(stream, fields):
                identity = row.get('Package', '')
                if not identity:
                    continue
                stats['visto'] += 1
                section = row.get('Section', '')
                description = row.get('Description', '')
                homepage = eligible_url(row.get('Homepage'))
                package_paths = sorted(paths.get(identity, ()))
                tags = row.get('Tag', '')
                desktop = any(path.endswith('.desktop') for path in package_paths)
                source_id = row.get('Source', identity).split()[0]
                if (row.get('Architecture') not in ('amd64', 'all') or not ID.fullmatch(identity)
                        or section in EXCLUDED_SECTIONS or DEB_AUX.search(identity) or UNSUITABLE_IDS.search(identity)
                        or not row.get('Filename', '').startswith('pool/main/')
                        or not re.fullmatch(r'[a-f0-9]{64}', row.get('SHA256', ''))
                        or not package_paths or not homepage or not description or AUXILIARY.search(description)
                        or ('role::program' not in tags and not desktop)
                        or ('role::shared-lib' in tags and not desktop)):
                    stats['sem_programa_elegivel'] += 1
                    continue
                entry = candidate('linux', 'Debian', identity, identity, BOOKKEEPING.get(section, 'Utility'),
                                  'https://packages.debian.org/trixie/' + quote(identity), homepage,
                                  description, 'programa no Debian main · ' + package_paths[0],
                                  'Consultar pacote DEB', family=source_id)
                rank = (identity == source_id, desktop, -(len(identity)), identity)
                if source_id not in selected or rank > selected[source_id][0]:
                    selected[source_id] = (rank, entry)
    yield from (row for _, row in selected.values())


def candidate(platform, provider, identity, name, category, reference, homepage, description, checked, action, **extra):
    return dict(platform=platform, publisher_index=provider, id=identity, name=' '.join(name.split()),
                category=category or 'Utility', reference=reference, homepage=homepage,
                description=description, checked=checked, action=action, **extra)


def nixpkgs_candidates(data, stats):
    packages = json.loads((data / 'nixpkgs-packages.json').read_bytes())['packages']
    revision = (data / 'nixpkgs-revision').read_text(encoding='utf-8').strip()
    if not re.fullmatch(r'[a-f0-9]{40}', revision):
        raise ValueError('Revisão Nixpkgs inválida.')
    main_folders = ('pkgs/by-name/', 'pkgs/applications/', 'pkgs/tools/', 'pkgs/games/', 'pkgs/servers/',
                    'pkgs/development/tools/', 'pkgs/development/compilers/', 'pkgs/shells/')
    entries = {}
    for identity, row in packages.items():
        stats['visto'] += 1
        meta = row.get('meta', {})
        name = row.get('pname', '')
        primary = meta.get('mainProgram')
        position = meta.get('position', '')
        homepage = meta.get('homepage', '')
        if isinstance(homepage, list):
            homepage = next((url for url in homepage if eligible_url(url)), '')
        homepage = eligible_url(homepage)
        description = meta.get('description')
        if (not ID.fullmatch(identity) or not isinstance(name, str) or not ID.fullmatch(name)
            or '.' in identity or DEB_AUX.search(identity) or UNSUITABLE_IDS.search(identity)
            or (VARIATION.search(identity) and not identity.endswith(('-cli', '-desktop')))
            or not meta.get('available') or any(meta.get(key) for key in ('broken', 'insecure', 'unsupported'))
            or row.get('system') != 'x86_64-linux' or not isinstance(primary, str) or not ID.fullmatch(primary)
            or row.get('outputName') != 'out' or not position.startswith(main_folders)
            or not homepage or not isinstance(description, str) or not description or AUXILIARY.search(description)):
            stats['sem_programa_elegivel'] += 1
            continue
        path = position.split(':', 1)[0]
        if not re.fullmatch(r'pkgs/[A-Za-z0-9_+./-]+\.nix', path) or '..' in path.split('/'):
            stats['caminho_inválido'] += 1
            continue
        category = 'Development' if '/development/' in path else 'Game' if '/games/' in path else 'Utility'
        entry = candidate('linux', 'Nixpkgs', identity, name, category,
                          'https://github.com/NixOS/nixpkgs/blob/' + revision + '/' + path, homepage, description,
                          'programa principal para x86_64-linux · ' + primary, 'Consultar receita Nix',
                          launch_name=primary)
        key = norm(name)
        rank = (norm(identity) == key, norm(primary) == key, -len(identity))
        if key not in entries or rank > entries[key][0]:
            entries[key] = (rank, entry)
    yield from (row for _, row in entries.values())


def string_urls(value):
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [part for part in value if isinstance(part, str)]
    return []


def scoop_candidates(data, stats):
    for bucket in ('Main', 'Extras'):
        with tarfile.open(data / f'scoop-{bucket.lower()}.tgz') as archive:
            license_member = next((member for member in archive.getmembers()
                                   if member.name.endswith('/LICENSE') and member.name.count('/') == 1), None)
            if (license_member is None or not license_member.isfile() or
                    b'public domain' not in archive.extractfile(license_member).read()):
                raise ValueError('Permissão de reutilização não confirmada para o bucket ' + bucket)
            for member in archive:
                if not re.fullmatch(r'[^/]+/bucket/[a-z0-9][a-z0-9+_.-]+\.json', member.name, re.I) or not member.isfile():
                    continue
                stats['visto'] += 1
                record = json.load(archive.extractfile(member))
                identity = Path(member.name).stem
                homepage = eligible_url(record.get('homepage'))
                description = record.get('description')
                editions = record.get('architecture', {})
                modern = [record, *(editions[key] for key in ('64bit', 'arm64', '32bit') if key in editions)]
                direct = [(link.split('#', 1)[0], digest)
                          for part in modern for link, digest in zip(string_urls(part.get('url')),
                                                                    string_urls(part.get('hash')))]
                bundles = [(link, digest) for link, digest in direct if eligible_url(link, https=True) and
                           re.fullmatch(r'(?:sha256:)?[a-f0-9]{64}|(?:sha512:)?[a-f0-9]{128}', digest, re.I)
                           and not re.search(r'\.(?:html?|txt|log|md|css)(?:\?|$)', link, re.I)]
                shortcuts = record.get('shortcuts') or []
                name = shortcuts[0][1] if isinstance(shortcuts, list) and shortcuts and isinstance(
                    shortcuts[0], list) and len(shortcuts[0]) > 1 else identity
                if (not homepage or not isinstance(description, str) or not description or not bundles
                    or not record.get('version') or not record.get('license')
                    or not (record.get('bin') or shortcuts)
                    or (VARIATION.search(identity) and not identity.endswith(('-cli', '-desktop')))
                    or UNSUITABLE_IDS.search(identity) or AUXILIARY.search(description) or not isinstance(name, str)):
                    stats['sem_programa_elegivel'] += 1
                    continue
                yield candidate('windows', 'Scoop', bucket.lower() + '.' + identity, name,
                                'Utility',
                                'https://github.com/ScoopInstaller/' + bucket + '/blob/master/bucket/' + quote(identity) + '.json',
                                homepage, description, 'manifesto do bucket com executável e hash de origem',
                                'Consultar manifesto Scoop', alternate=identity)


def winget_candidates(data, stats):
    with tempfile.TemporaryDirectory(prefix='linuxbr-winget-db-') as directory, zipfile.ZipFile(data / 'winget-source.msix') as archive:
        with archive.open('Public/index.db') as source, (Path(directory) / 'index.db').open('wb') as dest:
            while block := source.read(1024 ** 2):
                dest.write(block)
        with sqlite3.connect(Path(directory) / 'index.db') as connection:
            previous = None
            for identity, name in connection.execute("""
                SELECT ids.id, names.name FROM manifest
                JOIN ids ON ids.rowid=manifest.id JOIN names ON names.rowid=manifest.name
                GROUP BY ids.id,names.name ORDER BY ids.id,count(*) DESC,names.name
            """):
                if identity == previous:
                    continue
                previous = identity
                stats['visto'] += 1
                if (not ID.fullmatch(identity) or '.' not in identity or AUXILIARY.search(name)
                        or re.search(r'\b(redistributables?|runtimes?|drivers?|hotfix|language pack|sdk|firmware|update assistant)\b', name, re.I)):
                    stats['sem_programa_elegivel'] += 1
                    continue
                url = ('https://github.com/microsoft/winget-pkgs/tree/master/manifests/' + identity[0].lower()
                       + '/' + '/'.join(quote(part) for part in identity.split('.')))
                yield candidate('windows', 'WinGet', identity, name, 'Utility', url, '', '',
                                'identidade e nome presentes no índice Microsoft', 'Consultar manifesto WinGet')


def web_candidates(data, stats):
    verified = data / 'web-verified.json'
    if not verified.exists():
        return
    for row in json.loads(verified.read_bytes()):
        stats['visto'] += 1
        url = eligible_url(row['url'], https=True)
        final = eligible_url(row['final'], https=True)
        if not url or not final or row.get('status') != 200 or not row.get('title') or 'text/html' not in row.get('content_type', ''):
            stats['sem_programa_elegivel'] += 1
            continue
        ref = urlsplit(url)
        if ref.query or ref.fragment:
            stats['sem_programa_elegivel'] += 1
            continue
        identity = ref.hostname + ref.path.rstrip('/')
        yield candidate('web', 'Site do serviço', identity, row['name'], row['category'], url, url, '',
                        f"HTTP 200 · HTML · {row['title']}", 'Abrir em janela Chromium', final=final,
                        page_title=row['title'])


def baseline_keys():
    alias_set, projects, used = set(), set(), set()

    def register(kind, provider, identity, name, homepage=''):
        alias_set.update(aliases(name, identity, kind == 'web'))
        if eligible_url(homepage):
            projects.add(project(homepage))
        used.add((kind, provider.casefold(), identity.casefold()))

    with BASELINE.open(encoding='utf-8-sig', newline='') as stream:
        for row in csv.DictReader(stream, delimiter=';'):
            register(row['plataforma'], row['fonte'], row['id_origem'], row['nome'],
                     row.get('pagina_projeto') or (row['referencia'] if row['plataforma'] == 'web' else ''))
    files = ((STORE / 'catalog.json', 'apps'), (STORE.parent / 'webapps/catalog.json', 'services'),
             (ROOT / 'server/webapps/public/applications.json', 'apps'))
    for raw, key in files:
        for entry in json.loads(raw.read_bytes())[key]:
            homepage = entry.get('url') or entry.get('source', '')
            register(entry.get('kind', 'web'), '', entry.get('id') or homepage or entry['name'], entry['name'], homepage)
    return alias_set, projects, used


def select(data, gpg_ring):
    counts = defaultdict(Counter)
    alias_set, projects, used = baseline_keys()
    seeds = (
        ('Debian', debian_candidates(data, gpg_ring, counts['Debian'])),
        ('WinGet', winget_candidates(data, counts['WinGet'])),
        ('Scoop', scoop_candidates(data, counts['Scoop'])),
        ('Site do serviço', web_candidates(data, counts['Site do serviço'])),
        ('Nixpkgs', nixpkgs_candidates(data, counts['Nixpkgs'])),
    )
    accepted = []
    for provider, records in seeds:
        stats = counts[provider]
        for row in sorted(records, key=lambda record: (norm(record['name']), record['id'].casefold())):
            if (EXCLUDED_TOPIC.search(row['name'] + ' ' + row['id'] + ' ' + row['description'] + ' ' + row.get('page_title', ''))
                or (urlsplit(row['homepage']).hostname or '').endswith('.ai')
                or row['name'] in {'Taskade', 'Wordtune Editor', 'Chrome Experiments Quick Draw'}):
                stats['fora_do_escopo'] += 1
                continue
            key = (row['platform'], row['publisher_index'].casefold(), row['id'].casefold())
            if key in used:
                stats['id_presente'] += 1
                continue
            descriptors = aliases(row['name'], row.get('alternate', row['id']), row['platform'] == 'web')
            if row.get('launch_name'):
                descriptors.update(aliases(row['launch_name'], row['launch_name']))
            declared = project(row['homepage'])
            final = project(row.get('final', ''))
            if not descriptors or descriptors & alias_set or (declared and declared in projects) or (final and final in projects):
                stats['identidade_ja_coberta_ou_incerta'] += 1
                continue
            if not eligible_url(row['reference'], https=True) or not row['name'] or len(row['name']) > 180:
                stats['referencia_invalida'] += 1
                continue
            used.add(key)
            alias_set.update(descriptors)
            projects.update(x for x in (declared, final) if x)
            accepted.append(row)
            stats['incluido'] += 1
    return accepted, counts


def write_results(accepted, counts, data, reviewed, destination, report, write_index):
    report.mkdir(parents=True, exist_ok=True)
    accepted.sort(key=lambda row: (row['platform'], norm(row['name']), row['publisher_index'], row['id']))
    authority_inputs = [{ 'arquivo': name, 'fonte': url, 'sha256': checksum(data / name),
                          'bytes': (data / name).stat().st_size}
                        for name, url in SOURCE_URLS.items() if (data / name).is_file()]
    samples_path = report / 'amostras.json'
    samples = {}
    if samples_path.is_file():
        samples = {(row['platform'], row['publisher_index'], row['id']): row
                   for row in json.loads(samples_path.read_bytes())['checks']}
    evidence_fields = (*ASSEMBLE_FIELDS, 'homepage', 'checked', 'action', 'reviewed', 'execution',
                       'tested_version', 'tested_format', 'test_environment', 'evidence')
    def safe(value):
        return "'" + value if value.startswith(('=', '+', '-', '@', '\t', '\r')) else value
    with gzip.GzipFile(filename='', mode='wb', fileobj=(report / 'inclusoes.csv.gz').open('wb'), mtime=0) as zipped:
        import io
        with io.TextIOWrapper(zipped, encoding='utf-8-sig', newline='') as stream:
            writer = csv.DictWriter(stream, evidence_fields, delimiter=';')
            writer.writeheader()
            for row in accepted:
                values = {key: safe(str(row.get(key, ''))) for key in evidence_fields}
                proof = samples.get(tuple(row[key] for key in ASSEMBLE_FIELDS[:3]), {})
                values.update(reviewed=reviewed.isoformat(), execution=proof.get('result', 'não testado'),
                              tested_version=proof.get('version', ''), tested_format=proof.get('format', ''),
                              test_environment=proof.get('environment', ''), evidence=proof.get('evidence', ''))
                writer.writerow(values)
    if write_index:
        payload = [[row[field] for field in ASSEMBLE_FIELDS] for row in accepted]
        with destination.open('wb') as stream, gzip.GzipFile(filename='', mode='wb', fileobj=stream, mtime=0) as compressed:
            compressed.write(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode())
    summary = {'revisado': reviewed.isoformat(), 'base_sha256': checksum(STORE / 'discovery.json.gz'),
               'entradas_base': len(json.loads(gzip.decompress((STORE / 'discovery.json.gz').read_bytes()))),
               'inclusoes_liquidas': len(accepted), 'retiradas': 0,
               'por_plataforma': dict(Counter(row['platform'] for row in accepted)),
               'triagem_por_fonte': {source: dict(values) for source, values in counts.items()},
               'entradas_coletadas': authority_inputs}
    if write_index:
        summary['lote_sha256'] = checksum(destination)
    (report / 'contagem.json').write_text(json.dumps(summary, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({key: value for key, value in summary.items() if key != 'entradas_coletadas'}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--origens', required=True, type=Path)
    parser.add_argument('--relatorio', required=True, type=Path)
    parser.add_argument('--data', required=True, type=date.fromisoformat)
    parser.add_argument('--gerar-indice', action='store_true')
    parser.add_argument('--chave-debian', type=Path, default=Path('/usr/share/keyrings/debian-archive-keyring.gpg'))
    args = parser.parse_args()
    accepted, metrics = select(args.origens, args.chave_debian)
    write_results(accepted, metrics, args.origens, args.data, STORE / 'discovery-expansion.json.gz',
                  args.relatorio, args.gerar_indice)


if __name__ == '__main__':
    main()
