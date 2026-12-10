"""Inspect signed Linux BR mirror indexes without changing APT state."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import hashlib
from http.client import HTTPSConnection, HTTPException
from pathlib import Path
import re
import ssl
import stat
import subprocess
from urllib.parse import urlsplit


SOURCES = Path('/etc/apt/sources.list.d')
LOCAL_CA = Path('/etc/apt/certs/linuxbr-local-ca.crt')
KEYRING_DIRECTORIES = (Path('/usr/share/keyrings'), Path('/etc/apt/keyrings'))
NAME = re.compile(r'[a-z0-9][a-z0-9+.-]{0,79}')
HASH_LINE = re.compile(r' +([a-fA-F0-9]{64}) +([0-9]{1,12}) +(\S+)')
MAX_RELEASE = 2 * 1024 ** 2
MAX_INDEX = 32 * 1024 ** 2


def deb822(text):
    for stanza in re.split(r'\n[ \t]*\n', text):
        fields = {}
        current = None
        for line in stanza.splitlines():
            if line.startswith('#'):
                continue
            if line.startswith((' ', '\t')) and current:
                fields[current] += ' ' + line.strip()
            elif ':' in line:
                current, value = line.split(':', 1)
                current = current.lower()
                fields[current] = value.strip()
        if fields.get('enabled', 'yes').lower() == 'yes' and 'deb' in fields.get('types', '').split():
            yield (fields.get('uris', '').split(), fields.get('suites', '').split(),
                   fields.get('components', '').split(), fields.get('signed-by', '').split())


def legacy_sources(text):
    for line in text.splitlines():
        row = re.fullmatch(r'deb\s+(?:\[([^]]*)\]\s+)?(\S+)\s+(\S+)\s+(.+)', line.split('#', 1)[0].strip())
        if row:
            options = dict(option.split('=', 1) for option in (row[1] or '').split() if '=' in option)
            yield [row[2]], [row[3]], row[4].split(), options.get('signed-by', '').split(',')


def configured_mirrors(directory=SOURCES):
    mirrors = []
    for path in sorted(directory.iterdir()):
        if 'linuxbr' not in path.name.lower() or path.suffix not in ('.sources', '.list'):
            continue
        if path.stat().st_size > 65536:
            raise ValueError(f'Fonte muito extensa em {path.name}.')
        parser = deb822 if path.suffix == '.sources' else legacy_sources
        for addresses, suites, components, signed_by in parser(path.read_text(encoding='utf-8')):
            for address in addresses:
                url = urlsplit(address)
                if (url.scheme != 'https' or not url.hostname or url.username is not None or url.password is not None
                        or url.query or url.fragment):
                    continue
                for suite in suites:
                    if NAME.fullmatch(suite) and components and all(NAME.fullmatch(name) for name in components):
                        spec = {'url': address.rstrip('/'), 'suite': suite, 'components': sorted(set(components)),
                                'signed_by': signed_by}
                        if spec not in mirrors:
                            mirrors.append(spec)
    if len(mirrors) > 12:
        raise ValueError('Há mais de doze fontes HTTPS Linux BR para esta consulta.')
    return mirrors


def fetch(url, maximum, expected=None):
    address = urlsplit(url)
    context = ssl.create_default_context()
    if LOCAL_CA.is_file():
        context.load_verify_locations(cafile=str(LOCAL_CA))
    connection = HTTPSConnection(address.hostname, address.port or 443, context=context, timeout=6)
    try:
        connection.request('GET', address.path or '/', headers={'Accept-Encoding': 'identity'})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f'HTTP {response.status} em {address.path}.')
        limit = maximum if expected is None else min(maximum, expected)
        data = response.read(limit + 1)
        if len(data) > limit or expected is not None and len(data) != expected:
            raise ValueError('O tamanho recebido não confere com o índice assinado.')
        return data
    finally:
        connection.close()


def verify_signature(signed, signed_by):
    keyrings = []
    fingerprints = []
    for item in signed_by:
        if re.fullmatch(r'[A-Fa-f0-9]{40}!?', item):
            fingerprints.append(item.upper())
            continue
        path = Path(item)
        if path.parent not in KEYRING_DIRECTORIES or path.suffix != '.gpg':
            raise ValueError('Configure uma chave binária Signed-By dedicada para este espelho.')
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError('A chave do espelho precisa ser um arquivo protegido pela administração.')
        keyrings.extend(('--keyring', str(path)))
    if not keyrings:
        raise ValueError('O espelho não tem chave Signed-By dedicada.')
    result = subprocess.run(['/usr/bin/gpgv', *keyrings, '--status-fd', '2', '--output', '-', '-'],
                            input=signed, capture_output=True, timeout=8, check=False,
                            env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})
    signatures = re.findall(rb'^\[GNUPG:\] VALIDSIG ([A-F0-9]{40}) [^\n]+ ([A-F0-9]{40})$', result.stderr, re.M)
    accepted = [sign.decode('ascii') for sign, primary in signatures if not fingerprints or
                sign.decode('ascii') + '!' in fingerprints or any(
                    candidate.decode('ascii') in fingerprints for candidate in (sign, primary))]
    if result.returncode or not accepted:
        raise ValueError('Assinatura do InRelease recusada para a chave configurada.')
    return result.stdout, accepted


def signed_indexes(data, suite, components, architecture):
    header = {}
    entries = {}
    sha256 = False
    for line in data.decode('utf-8').splitlines():
        if line and line[0].isspace() and sha256:
            entry = HASH_LINE.fullmatch(line)
            if entry:
                checksum, length, filename = entry.groups()
                if filename in entries:
                    raise ValueError('O InRelease repete um índice.')
                entries[filename] = checksum.lower(), int(length)
        elif line and not line[0].isspace() and ':' in line:
            key, value = line.split(':', 1)
            if key in header:
                raise ValueError('O InRelease repete metadados de publicação.')
            header[key] = value.strip()
            sha256 = key == 'SHA256'
    if header.get('Origin') != 'LinuxBR' or suite not in (header.get('Codename'), header.get('Suite')):
        raise ValueError('Origem ou distribuição diverge da fonte APT Linux BR.')
    if architecture not in header.get('Architectures', '').split():
        raise ValueError('O espelho não publica índices para esta arquitetura.')
    if not all(name in header.get('Components', '').split() for name in components):
        raise ValueError('Um componente configurado não consta da publicação assinada.')
    created = parsedate_to_datetime(header.get('Date', ''))
    expires = parsedate_to_datetime(header.get('Valid-Until', ''))
    if created.tzinfo is None or expires.tzinfo is None or expires <= created:
        raise ValueError('Validade do InRelease inválida.')
    indexes = {}
    for component in components:
        stem = f'{component}/binary-{architecture}/Packages'
        for extension in ('.xz', '.gz', ''):
            filename = stem + extension
            if filename in entries:
                indexes[filename] = entries[filename]
                break
        else:
            raise ValueError(f'O InRelease não cobre o índice de {component}.')
    return created, expires, indexes


def inspect_mirror(spec, architecture, now=None):
    now = now or datetime.now(timezone.utc)
    base = f"{spec['url']}/dists/{spec['suite']}/"
    item = {**spec, 'available': False, 'signers': [], 'verified': False}
    try:
        signed = fetch(base + 'InRelease', MAX_RELEASE)
        item['available'] = True
        content, item['signers'] = verify_signature(signed, spec['signed_by'])
        published, expires, indexes = signed_indexes(content, spec['suite'], spec['components'], architecture)
        item['published_at'] = published.isoformat()
        item['expires_at'] = expires.isoformat()
        if published > now + timedelta(seconds=10) or expires <= now:
            raise ValueError('O InRelease está vencido ou foi datado no futuro.')
        for filename, (checksum, length) in indexes.items():
            if length > MAX_INDEX:
                raise ValueError('O índice excede o tamanho suportado pela consulta.')
            index = fetch(base + filename, MAX_INDEX, expected=length)
            if hashlib.sha256(index).hexdigest() != checksum:
                raise ValueError(f'SHA-256 de {filename} não confere com o InRelease.')
        item['indexes'] = indexes
        item['verified'] = True
    except (OSError, HTTPException, ValueError, TypeError, OverflowError, subprocess.SubprocessError) as error:
        item['error'] = str(error)
    return item


def mirror_health():
    mirrors = configured_mirrors()
    if not mirrors:
        return []
    architecture = subprocess.check_output(['/usr/bin/dpkg', '--print-architecture'], text=True, timeout=4).strip()
    if not NAME.fullmatch(architecture):
        raise ValueError('Arquitetura de pacotes indisponível.')
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda spec: inspect_mirror(spec, architecture), mirrors))
    references = {}
    for item in results:
        suite = item['suite']
        references.setdefault(suite, item)
        reference = references[suite]
        item['reference'] = reference['url']
        if reference['verified'] and item['verified']:
            item['same_indexes'] = item['indexes'] == reference['indexes']
            item['seconds_behind'] = int((datetime.fromisoformat(reference['published_at']) -
                                          datetime.fromisoformat(item['published_at'])).total_seconds())
    return results
