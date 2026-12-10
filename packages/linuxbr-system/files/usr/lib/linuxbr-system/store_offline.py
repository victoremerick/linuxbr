"""Prepare and verify portable Debian main application collections."""
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import lzma
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import quote, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4


ARCHIVES = {
    'trixie': ('https://deb.debian.org/debian', 'Debian'),
    'trixie-updates': ('https://deb.debian.org/debian', 'Debian'),
    'trixie-security': ('https://deb.debian.org/debian-security', 'Debian'),
}
KEYRING = Path('/usr/share/keyrings/debian-archive-keyring.gpg')
PACKAGE = re.compile(r'[a-z0-9][a-z0-9+.-]+')
VERSION = re.compile(r'[A-Za-z0-9][A-Za-z0-9.:+~_-]{0,219}')
ARCH = re.compile(r'[a-z0-9][a-z0-9-]{0,19}')
SHA256 = re.compile(r'[a-f0-9]{64}')
POOL = re.compile(r'pool/(?:updates/)?main/(?:[A-Za-z0-9+_.~-]+/){2}[A-Za-z0-9+_.~-]+\.deb')
MAX_BYTES = 8 * 1024 ** 3
MAX_INDEX = 64 * 1024 ** 2
MAX_RELEASE = 2 * 1024 ** 2
MAX_PACKAGES = 1200


class ArchiveRedirect(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        if not archive_url(newurl):
            raise ValueError('A origem oficial redirecionou para fora do repositório Debian.')
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def archive_url(value):
    ref = urlsplit(value)
    return (ref.scheme == 'https' and ref.hostname == 'deb.debian.org' and (ref.port is None or ref.port == 443)
            and not ref.username and not ref.password and not ref.query and not ref.fragment
            and (ref.path.startswith('/debian/') or ref.path.startswith('/debian-security/')))


def download(url, path, limit, expected=None):
    if not archive_url(url):
        raise ValueError('Origem Debian inválida.')
    hashed = hashlib.sha256()
    size = 0
    request = Request(url, headers={'User-Agent': 'LinuxBR-Offline/1'})
    with build_opener(ArchiveRedirect()).open(request, timeout=30) as response, path.open('xb') as target:
        while block := response.read(1024 ** 2):
            size += len(block)
            if size > limit:
                raise ValueError('O arquivo da origem excedeu o tamanho permitido.')
            target.write(block)
            hashed.update(block)
    if expected and (size != limit or hashed.hexdigest() != expected):
        raise ValueError('O arquivo recebido diverge do índice assinado: ' + path.name)


def run(command, timeout=90):
    result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8', errors='replace',
                            timeout=timeout, env=dict(os.environ, LC_ALL='C'))
    if result.returncode:
        raise ValueError((result.stderr or result.stdout).strip()[-2200:] or 'O gerenciador de pacotes não concluiu.')
    return result.stdout


def architecture():
    value = run(['/usr/bin/dpkg', '--print-architecture']).strip()
    if not ARCH.fullmatch(value):
        raise ValueError('Não foi possível identificar a arquitetura do destino.')
    return value


def names(values):
    if not isinstance(values, (list, tuple)) or not 1 <= len(values) <= 30 or not all(
            isinstance(value, str) and PACKAGE.fullmatch(value) for value in values):
        raise ValueError('Selecione até 30 nomes válidos de pacotes DEB.')
    return sorted(set(values))


def resolve(selected, arch):
    with tempfile.TemporaryDirectory(prefix='linuxbr-apt-offline-') as directory:
        status = Path(directory) / 'status'
        status.touch()
        plan = run(['/usr/bin/apt-get', '-s', '-o', 'Debug::NoLocking=1', '-o', f'Dir::State::status={status}',
                    '--no-install-recommends', 'install', '--', *selected])
    versions = set()
    for line in plan.splitlines():
        if not line.startswith('Inst '):
            continue
        fields = re.match(r'Inst ([a-z0-9+.-]+)(?::([a-z0-9-]+))? \(([^ ]+) ', line)
        if fields is None or not VERSION.fullmatch(fields[3]):
            raise ValueError('O APT retornou um formato de dependência não suportado.')
        if fields[2] and fields[2] != arch:
            raise ValueError('O conjunto exige uma dependência de outra arquitetura: ' + fields[1] + ':' + fields[2])
        versions.add((fields[1], fields[3]))
    if not 1 <= len(versions) <= MAX_PACKAGES or not set(selected) <= {name for name, _ in versions}:
        raise ValueError('Não foi possível resolver esse conjunto usando o APT.')
    return versions


def regular(path, limit):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise ValueError('Arquivo ausente ou inválido: ' + path.name)


def digested(path, size, digest):
    regular(path, size)
    if path.stat().st_size != size:
        raise ValueError('Tamanho divergente: ' + path.name)
    with path.open('rb') as stream:
        found = hashlib.file_digest(stream, 'sha256').hexdigest()
    if found != digest:
        raise ValueError('SHA-256 divergente: ' + path.name)


def release(path, suite, fresh=False):
    regular(path, MAX_RELEASE)
    clear = run(['/usr/bin/gpgv', '--keyring', str(KEYRING), '--output', '-', str(path)], timeout=25)
    expected_origin = ARCHIVES[suite][1]
    headers = dict(re.findall(r'^([A-Za-z-]+): (.*)$', clear, re.M))
    if headers.get('Origin') != expected_origin or headers.get('Codename') != suite:
        raise ValueError('O InRelease não corresponde ao repositório declarado.')
    if 'Valid-Until' in headers:
        expiration = parsedate_to_datetime(headers['Valid-Until'])
        expired = expiration < datetime.now(timezone.utc)
        if fresh and expired:
            raise ValueError('O índice Debian foi assinado, mas já expirou.')
    else:
        expired = False
    checks = {}
    for line in clear.partition('\nSHA256:\n')[2].splitlines():
        if not line.startswith(' '):
            break
        parts = line.split()
        if len(parts) == 3 and SHA256.fullmatch(parts[0]) and parts[1].isdigit():
            checks[parts[2]] = (int(parts[1]), parts[0])
    if not checks:
        raise ValueError('O InRelease não contém somas SHA-256 utilizáveis.')
    return checks, expired


def index_records(path, suite, accepted, arch):
    kept = {}
    fields = {}
    with lzma.open(path, mode='rt', encoding='utf-8', errors='replace') as stream:
        for line in stream:
            if line == '\n':
                name = (fields.get('Package'), fields.get('Version'))
                digest, relative = fields.get('SHA256', ''), fields.get('Filename', '')
                size = fields.get('Size', '')
                found_arch = fields.get('Architecture')
                if name in accepted and found_arch in (arch, 'all') and SHA256.fullmatch(digest) and POOL.fullmatch(relative) and size.isdigit():
                    kept[name] = dict(name=name[0], version=name[1], arch=found_arch, suite=suite,
                                      path=relative, sha256=digest, size=int(size))
                fields = {}
            elif line and not line[0].isspace():
                field, _, value = line.strip().partition(': ')
                if field in ('Package', 'Version', 'SHA256', 'Filename', 'Size', 'Architecture'):
                    fields[field] = value
    return kept


def index_paths(checks, arch):
    for value in dict.fromkeys((arch, 'all')):
        relative = f'main/binary-{value}/Packages.xz'
        if relative in checks:
            size, digest = checks[relative]
            if not 0 < size <= MAX_INDEX:
                raise ValueError('O índice Debian é maior que o limite do kit.')
            yield value, relative, size, digest


def scan(directory, suite, arch, wanted, fetch=False):
    if suite not in ARCHIVES:
        raise ValueError('Repositório opcional não autorizado para o kit.')
    base = ARCHIVES[suite][0] + '/dists/' + suite + '/'
    release_file = directory / 'InRelease'
    if fetch:
        directory.mkdir()
        download(base + 'InRelease', release_file, MAX_RELEASE)
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError('Diretório de índice inválido.')
    checks, expired = release(release_file, suite, fresh=fetch)
    available = {}
    for key, relative, size, digest in index_paths(checks, arch):
        index = directory / (key + '-Packages.xz')
        if fetch:
            parent = relative.rsplit('/', 1)[0]
            download(base + parent + '/by-hash/SHA256/' + digest, index, size, digest)
        else:
            digested(index, size, digest)
        available.update(index_records(index, suite, wanted, arch))
    return available, expired


def package_filename(record):
    return record['path'].rsplit('/', 1)[-1]


def export(selected, destination):
    picked = names(selected)
    arch = architecture()
    wanted = resolve(picked, arch)
    destination = Path(destination).resolve(strict=True)
    if not destination.is_dir():
        raise ValueError('Escolha uma pasta na mídia de destino.')
    stamp = datetime.now(timezone.utc).date().isoformat()
    result = destination / f'LinuxBR-apps-{stamp}-{uuid4().hex[:8]}'
    with tempfile.TemporaryDirectory(dir=destination, prefix='.linuxbr-kit-') as temporary:
        root = Path(temporary) / 'kit'
        index_root = root / 'indices'
        package_root = root / 'pacotes'
        index_root.mkdir(parents=True)
        package_root.mkdir()
        found = {}
        included = []
        for suite in ARCHIVES:
            available, _ = scan(index_root / suite, suite, arch, wanted - found.keys(), fetch=True)
            included.append(suite)
            found.update(available)
            if wanted == found.keys():
                break
        if wanted != found.keys():
            missing = sorted(f'{name}={version}' for name, version in wanted - found.keys())
            raise ValueError('Sem referência no Debian main para: ' + ', '.join(missing[:15]) +
                             '. Atualize os índices locais e confira as fontes selecionadas.')
        packages = [found[key] for key in sorted(found)]
        total = sum(record['size'] for record in packages)
        if total > MAX_BYTES or total > shutil.disk_usage(destination).free:
            raise ValueError('O conjunto excede o limite de 8 GiB ou o espaço livre na mídia.')
        for record in packages:
            url = ARCHIVES[record['suite']][0] + '/' + quote(record['path'], safe='/')
            download(url, package_root / package_filename(record), record['size'], record['sha256'])
        preview_installation([str(package_root / package_filename(record)) for record in packages], base_is_empty=True)
        doc = dict(schema=1, architecture=arch, requested=picked, suites=included, packages=packages)
        (root / 'manifesto.json').write_text(json.dumps(doc, indent=2) + '\n', encoding='utf-8')
        root.rename(result)
    return {'directory': str(result), 'packages': len(packages), 'bytes': total}


def verify(directory):
    root = Path(directory).resolve(strict=True)
    manifest = root / 'manifesto.json'
    regular(manifest, MAX_RELEASE)
    value = json.loads(manifest.read_text(encoding='utf-8'))
    if not isinstance(value, dict) or value.get('schema') != 1 or value.get('architecture') != architecture():
        raise ValueError('O kit tem uma versão ou arquitetura incompatível.')
    requested = names(value.get('requested', []))
    suites, rows = value.get('suites'), value.get('packages')
    if (not isinstance(suites, list) or not suites or any(not isinstance(suite, str) or suite not in ARCHIVES for suite in suites)
        or len(suites) != len(set(suites)) or not isinstance(rows, list) or not 1 <= len(rows) <= MAX_PACKAGES
        or not all(isinstance(row, dict) and isinstance(row.get('name'), str) and PACKAGE.fullmatch(row['name'])
                   and isinstance(row.get('version'), str) and VERSION.fullmatch(row['version']) for row in rows)):
        raise ValueError('O manifesto do kit é inválido.')
    wanted = {(row['name'], row['version']) for row in rows}
    if len(wanted) != len(rows) or not set(requested) <= {package for package, _ in wanted}:
        raise ValueError('O manifesto tem pacotes duplicados ou pedidos ausentes.')
    if (root / 'indices').is_symlink() or (root / 'pacotes').is_symlink():
        raise ValueError('O kit contém pastas vinculadas fora da mídia.')
    trusted = {}
    expired = []
    for suite in suites:
        available, stale = scan(root / 'indices' / suite, suite, value['architecture'], wanted - trusted.keys())
        trusted.update(available)
        if stale:
            expired.append(suite)
    paths = []
    total = 0
    for row in rows:
        if trusted.get((row['name'], row['version'])) != row:
            raise ValueError(f"{row['name']} não corresponde a um arquivo do Debian main assinado.")
        path = root / 'pacotes' / package_filename(row)
        total += row['size']
        if total > MAX_BYTES:
            raise ValueError('O conjunto excede o limite de 8 GiB.')
        digested(path, row['size'], row['sha256'])
        paths.append(str(path))
    preview_installation(paths, base_is_empty=True)
    return {'directory': str(root), 'requested': requested, 'packages': len(paths), 'paths': paths,
            'expired': expired, 'bytes': total}


def preview_installation(paths, base_is_empty=False):
    with tempfile.TemporaryDirectory(prefix='linuxbr-verificar-kit-') as temporary:
        root = Path(temporary)
        lists = root / 'lists'
        lists.mkdir()
        status = []
        if base_is_empty:
            path = root / 'status'
            path.touch()
            status = ['-o', f'Dir::State::status={path}']
        return run(['/usr/bin/apt-get', '-s', '--no-download', '--no-install-recommends',
                    '-o', 'Dir::Etc::sourcelist=/dev/null', '-o', 'Dir::Etc::sourceparts=-',
                    '-o', 'Dir::Cache::pkgcache=', '-o', 'Dir::Cache::srcpkgcache=',
                    '-o', f'Dir::State::lists={lists}', *status, 'install', '--', *paths])
