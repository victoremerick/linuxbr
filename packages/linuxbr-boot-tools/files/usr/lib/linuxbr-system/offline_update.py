#!/usr/bin/python3
"""Review and apply a Linux BR signed DEB batch using only local archives."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import tempfile

from snapshot_service import archive_targets, require_update_conditions
from update_waves import installed_edition, read_config, trusted_file
from wave_review import installed_count


KEYRING = Path('/usr/share/keyrings/linuxbr-archive-keyring.gpg')
MANIFEST = 'linuxbr-atualizacao.gpg'
MAX_MANIFEST = 1024 ** 2
MAX_PACKAGE = 4 * 1024 ** 3
MAX_BATCH = 16 * 1024 ** 3
MAX_COUNT = 512
RELEASE_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9._+-]{0,79}')
PACKAGE = re.compile(r'[a-z0-9][a-z0-9+.-]{1,127}')
VERSION = re.compile(r'[0-9][A-Za-z0-9.+~:-]{0,127}')
ARCH = re.compile(r'[a-z0-9][a-z0-9-]{0,31}')
HASH = re.compile(r'[a-f0-9]{64}')
ENCODING = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C.UTF-8'}


def identity(value, pattern):
    return isinstance(value, str) and pattern.fullmatch(value)


def verify_manifest(value, edition, architecture, now):
    if (not isinstance(value, dict) or type(value.get('schema')) is not int or value['schema'] != 1 or
            value.get('kind') != 'linuxbr-offline-update' or not identity(value.get('revision'), RELEASE_ID)):
        raise ValueError('Formato do lote offline inválido.')
    if edition not in ('desktop', 'vm-server') or value.get('edition') != edition:
        raise ValueError('A edição do lote offline não corresponde ao computador.')
    if not identity(architecture, ARCH) or value.get('architecture') != architecture:
        raise ValueError('A arquitetura do lote offline não corresponde ao computador.')
    try:
        issued = datetime.fromisoformat(value['issued_at'])
        expires = datetime.fromisoformat(value['expires_at'])
        if issued.tzinfo is None or expires.tzinfo is None:
            raise ValueError('Fuso horário obrigatório.')
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise ValueError('Validade do lote offline inválida.') from error
    if not issued <= now < expires or expires - issued > timedelta(days=14):
        raise ValueError('O lote offline está vencido ou tem validade fora da faixa aceita.')
    packages = value.get('packages')
    if not isinstance(packages, list) or not 1 <= len(packages) <= MAX_COUNT:
        raise ValueError('O lote precisa listar os pacotes exatos da transação.')
    seen_names, seen_hashes = set(), set()
    size = 0
    for item in packages:
        if (not isinstance(item, dict) or item.keys() != {'package', 'version', 'architecture', 'sha256', 'size'} or
                not identity(item['package'], PACKAGE) or not identity(item['version'], VERSION) or
                item['architecture'] not in (architecture, 'all') or not identity(item['sha256'], HASH) or
                type(item['size']) is not int or not 1 <= item['size'] <= MAX_PACKAGE):
            raise ValueError('O manifesto contém dados de pacote inválidos.')
        incompatible = 'linuxbr-server' if edition == 'desktop' else 'linuxbr-desktop-edition'
        if item['package'] == incompatible:
            raise ValueError('O manifesto inclui o pacote de instalação de outra edição.')
        key = item['package'], item['architecture']
        if key in seen_names or item['sha256'] in seen_hashes:
            raise ValueError('O manifesto repete um pacote ou arquivo.')
        seen_names.add(key)
        seen_hashes.add(item['sha256'])
        size += item['size']
        if size > MAX_BATCH:
            raise ValueError('O lote excede o tamanho máximo suportado.')
    return value


@contextmanager
def regular_file(name, directory, maximum):
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise ValueError('O lote contém um arquivo inválido ou grande demais.')
        yield stream, info


def signed_manifest(directory):
    trusted_file(KEYRING)
    with regular_file(MANIFEST, directory, MAX_MANIFEST) as (stream, _):
        signature = stream.read(MAX_MANIFEST + 1)
    if len(signature) > MAX_MANIFEST:
        raise ValueError('O manifesto offline excede o tamanho aceito.')
    result = subprocess.run(['/usr/bin/gpgv', '--keyring', str(KEYRING), '--output', '-', '-'],
                            input=signature, capture_output=True, check=False, timeout=10, env=ENCODING)
    if result.returncode or len(result.stdout) > MAX_MANIFEST:
        raise ValueError('A assinatura do lote offline não corresponde à chave APT instalada do Linux BR.')
    return json.loads(result.stdout)


def stage_packages(directory, packages, stage):
    result = []
    for package in packages:
        filename = package['sha256'] + '.deb'
        target = stage / filename
        checksum = hashlib.sha256()
        total = 0
        with regular_file(filename, directory, package['size']) as (origin, info), target.open('xb') as output:
            if info.st_size != package['size']:
                raise ValueError('O tamanho de um dos pacotes não corresponde ao manifesto.')
            for chunk in iter(lambda: origin.read(1024 ** 2), b''):
                total += len(chunk)
                if total > package['size']:
                    raise ValueError('O pacote mudou enquanto era copiado.')
                checksum.update(chunk)
                output.write(chunk)
        if total != package['size'] or checksum.hexdigest() != package['sha256']:
            raise ValueError(f"SHA-256 diferente para {package['package']}.")
        metadata = archive_targets([str(target)])[0]
        if any(package[key] != metadata[key] for key in metadata):
            raise ValueError('Os metadados do pacote não correspondem aos que foram assinados.')
        result.append(target)
    return result


def apt_arguments(stage, files, simulate):
    archives = stage / 'archives'
    lists = stage / 'lists'
    sources = stage / 'sources.list.d'
    methods = stage / 'methods'
    source_list = stage / 'sources.list'
    for path in (archives, lists, sources, methods):
        path.mkdir(exist_ok=True)
    # APT acquires even explicitly named local files before handing them to dpkg.
    # Give it only the local methods so no other transport is available.
    for name in ('file', 'copy', 'store'):
        original = Path('/usr/lib/apt/methods') / name
        if not original.is_file():
            raise ValueError(f'O APT instalado não oferece o método local {name}.')
        link = methods / name
        if not link.is_symlink():
            link.symlink_to(original)
    source_list.touch(exist_ok=True)
    return ['/usr/bin/apt-get', '--simulate' if simulate else '--assume-yes', '--no-remove',
            '-o', f'Dir::Etc::sourcelist={source_list}', '-o', f'Dir::Etc::sourceparts={sources}',
            '-o', f'Dir::Bin::Methods={methods}',
            '-o', f'Dir::Cache::archives={archives}', '-o', f'Dir::State::lists={lists}',
            '-o', 'APT::Install-Recommends=false', '-o', 'APT::Install-Suggests=false',
            '-o', 'Dpkg::Options::=--force-confold', 'install', *map(str, files)]


def plan_packages(transcript, packages):
    approved = {(item['package'], item['architecture'], item['version']) for item in packages}
    planned = set()
    for line in transcript.splitlines():
        if line.startswith(('Remv ', 'Purg ')):
            raise ValueError('O lote exige remover um pacote instalado.')
        if not line.startswith(('Inst ', 'Conf ')):
            continue
        match = re.fullmatch(r'(Inst|Conf) ([a-z0-9][a-z0-9+.-]+)(?::[a-z0-9-]+)?(?: \[[^]]+\])?'
                             r' \((\S+) .*\[([a-z0-9-]+)\]\)(?: \[[^]]*\])?', line)
        if not match:
            raise ValueError('O APT retornou uma ação de pacote que não pôde ser conferida.')
        action, package, version, architecture = match.groups()
        if (package, architecture, version) not in approved:
            raise ValueError(f'O plano APT exige uma versão fora do lote para {package}.')
        if action == 'Inst':
            planned.add((package, architecture, version))
    return sorted(planned)


def release_plan(media, confirmed=None):
    if Path('/run/live/medium').exists():
        raise ValueError('Abra o atualizador offline pelo sistema instalado.')
    config = read_config()
    if config and 'endpoint' in config:
        raise ValueError('Este computador exige autorização online da organização para lotes APT.')
    architecture = subprocess.check_output(['/usr/bin/dpkg', '--print-architecture'], text=True,
                                           timeout=5, env=ENCODING).strip()
    edition = installed_edition()
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    directory = os.open(media, flags)
    try:
        value = verify_manifest(signed_manifest(directory), edition, architecture, datetime.now(timezone.utc))
        payload = os.open('packages', flags, dir_fd=directory)
        try:
            with tempfile.TemporaryDirectory(prefix='linuxbr-offline-', dir='/var/tmp') as folder:
                stage = Path(folder)
                files = stage_packages(payload, value['packages'], stage)
                simulation = subprocess.run(apt_arguments(stage, files, True), text=True, env=ENCODING,
                                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120, check=False)
                if simulation.returncode:
                    raise ValueError('O APT não conseguiu resolver todas as dependências com o lote e os pacotes instalados.\n' +
                                     simulation.stdout[-4500:])
                plan = plan_packages(simulation.stdout, value['packages'])
                token = hashlib.sha256(json.dumps({'manifest': value, 'plan': plan}, sort_keys=True).encode()).hexdigest()
                if confirmed:
                    if token != confirmed:
                        raise ValueError('O lote ou o plano mudou. Confira a prévia novamente.')
                    if plan:
                        require_update_conditions()
                        result = subprocess.run(apt_arguments(stage, files, False), check=False,
                                                env={**ENCODING, 'DEBIAN_FRONTEND': 'noninteractive'})
                        if result.returncode:
                            raise ValueError('A atualização offline não foi concluída pelo APT.')
                        targets = [{'package': name, 'architecture': arch, 'version': version}
                                   for name, arch, version in plan]
                        if installed_count(targets) != len(plan):
                            raise ValueError('O APT terminou, mas a conferência das versões instaladas ficou incompleta.')
                return {'revision': value['revision'], 'edition': edition, 'architecture': architecture,
                        'packages': plan, 'confirmation': token}
        finally:
            os.close(payload)
    finally:
        os.close(directory)


def main():
    parser = argparse.ArgumentParser(description='Atualizar Linux BR usando um lote assinado em mídia removível')
    parser.add_argument('action', choices=('preview', 'apply'))
    parser.add_argument('media', type=Path)
    parser.add_argument('--confirm')
    args = parser.parse_args()
    if args.action == 'apply' and (os.geteuid() != 0 or not identity(args.confirm, HASH)):
        parser.exit(1, 'A aplicação requer revisão do plano e autorização administrativa.\n')
    try:
        plan = release_plan(args.media, args.confirm if args.action == 'apply' else None)
        if args.action == 'preview':
            print(json.dumps(plan, ensure_ascii=False))
        else:
            print(f"Revisão {plan['revision']} · {len(plan['packages'])} pacote(s) na aplicação offline.")
    except (OSError, UnicodeError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, 'Atualização offline indisponível. ' + str(error) + '\n')


if __name__ == '__main__':
    main()
