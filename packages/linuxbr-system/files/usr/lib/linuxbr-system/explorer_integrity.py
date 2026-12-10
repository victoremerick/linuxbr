"""Local file integrity, duplicate review, and storage accounting for the Explorer."""
from collections import defaultdict
from contextlib import contextmanager
from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import tempfile

from batch_rename_backend import rename_noreplace
from file_workflows_backend import BLOCK_SIZE, checked_root, digest_file, opened_regular, regular_files, signature


HASH = re.compile(r'[0-9a-f]{64}\Z')
MAX_RECORDS = 100_000
MAX_MANIFEST = 20 * 1024 * 1024


def relative_member(value):
    if type(value) is not str or not value or len(value) > 4096 or any(char in value for char in ('\x00', '\\', ':')):
        raise ValueError('O manifesto contém um caminho inválido.')
    path = PurePosixPath(value)
    if path.is_absolute() or not path.parts or '..' in path.parts or path.as_posix() != value:
        raise ValueError('O manifesto contém um caminho fora da pasta escolhida.')
    return path


@contextmanager
def opened_member(root, relative):
    parent = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for component in relative.parts[:-1]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent)
            parent = child
        descriptor = os.open(relative.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(descriptor, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                raise ValueError('O item não é um arquivo comum.')
            yield stream
    finally:
        os.close(parent)


def snapshot_digest(stream):
    before = os.fstat(stream.fileno())
    value = digest_file(stream)
    if signature(before) != signature(os.fstat(stream.fileno())):
        raise ValueError('O arquivo mudou durante a leitura. Refaça a operação.')
    return before, value


def checksum(path):
    with opened_regular(path) as stream:
        before, value = snapshot_digest(stream)
        if signature(path.lstat()) != signature(before):
            raise ValueError('O arquivo mudou desde o início da leitura.')
        return before, value


@contextmanager
def publish_file(destination, suffix=''):
    folder = checked_root(destination.parent)
    destination = folder / destination.name
    if os.path.lexists(destination):
        raise FileExistsError(f'Já existe um item com o nome {destination.name}.')
    with tempfile.TemporaryDirectory(prefix='.linuxbr-', dir=folder) as location:
        temporary = Path(location) / ('resultado' + suffix)
        yield temporary
        with opened_regular(temporary) as stream:
            os.fsync(stream.fileno())
        rename_noreplace(temporary, destination)


def write_document(path, value):
    serialized = (json.dumps(value, indent=2, ensure_ascii=True) + '\n').encode('ascii')
    if len(serialized) > MAX_MANIFEST:
        raise ValueError('O manifesto excede o tamanho aceito. Use um conjunto menor de arquivos.')
    with path.open('xb') as stream:
        stream.write(serialized)
        stream.flush()
        os.fsync(stream.fileno())


def load_document(path, kind):
    with opened_regular(path) as stream:
        header = stream.read(MAX_MANIFEST + 1)
    if len(header) > MAX_MANIFEST:
        raise ValueError('O manifesto é grande demais.')
    try:
        value = json.loads(header)
    except (ValueError, RecursionError) as error:
        raise ValueError('Não foi possível ler o manifesto.') from error
    if not isinstance(value, dict) or type(value.get('version')) is not int or value['version'] != 1 or value.get('kind') != kind:
        raise ValueError('Este manifesto pertence a outro tipo ou versão.')
    return value


def selected_paths(root, values):
    seen = set()
    for value in values or [root]:
        item = Path(value)
        if not item.is_absolute() or not item.is_relative_to(root):
            raise ValueError('A seleção precisa estar dentro da pasta de referência.')
        if stat.S_ISDIR(item.lstat().st_mode):
            paths = (path for path, _ in regular_files(item))
        else:
            paths = (item,)
        for path in paths:
            relative = relative_member(path.relative_to(root).as_posix())
            if relative not in seen:
                seen.add(relative)
                if len(seen) > MAX_RECORDS:
                    raise ValueError('O conjunto contém arquivos demais. Selecione uma pasta menor.')
                yield relative


def create_manifest(root, selection, output):
    root = checked_root(root)
    entries = []
    output = output.parent.resolve(strict=True) / output.name
    for path in selected_paths(root, selection):
        if root / path == output:
            raise ValueError('Escolha outro nome para o manifesto.')
        with opened_member(root, path) as stream:
            info, digest = snapshot_digest(stream)
        entries.append(dict(path=path.as_posix(), size=info.st_size, sha256=digest))
    if not entries:
        raise ValueError('Não há arquivos comuns na seleção.')
    with publish_file(output) as temporary:
        write_document(temporary, dict(kind='linuxbr.integrity', version=1, files=entries))
    return len(entries)


def checked_entries(document):
    seen = set()
    if not isinstance(document, list) or not 0 < len(document) <= MAX_RECORDS:
        raise ValueError('O manifesto não contém uma lista de arquivos válida.')
    for row in document:
        if not isinstance(row, dict) or type(row.get('size')) is not int or row['size'] < 0 or not HASH.fullmatch(str(row.get('sha256'))):
            raise ValueError('O manifesto contém um tamanho ou SHA-256 inválido.')
        member = relative_member(row.get('path'))
        if member in seen:
            raise ValueError('O manifesto contém caminhos repetidos.')
        seen.add(member)
        yield member, row['size'], row['sha256']


def verify_manifest(root, manifest):
    root = checked_root(root)
    rows = list(checked_entries(load_document(manifest, 'linuxbr.integrity').get('files')))
    results = []
    for member, size, digest in rows:
        try:
            with opened_member(root, member) as stream:
                matches = os.fstat(stream.fileno()).st_size == size and snapshot_digest(stream)[1] == digest
            status = 'Íntegro' if matches else 'Alterado'
        except FileNotFoundError:
            status = 'Ausente'
        except (OSError, ValueError):
            status = 'Não foi possível conferir'
        results.append((member.as_posix(), status))
    return results


@dataclass(frozen=True)
class Copies:
    size: int
    hash: str
    paths: tuple[Path, ...]


def duplicates(root):
    sizes = defaultdict(list)
    inodes = set()
    for index, (path, info) in enumerate(regular_files(checked_root(root))):
        if index >= MAX_RECORDS:
            raise ValueError('A pasta contém arquivos demais. Escolha uma pasta menor para comparar.')
        identity = (info.st_dev, info.st_ino)
        if identity not in inodes:
            inodes.add(identity)
            sizes[info.st_size].append(path)
    groups = []
    for size, paths in sizes.items():
        if len(paths) < 2:
            continue
        matched = defaultdict(list)
        for path in paths:
            before, digest = checksum(path)
            if before.st_size == size:
                matched[digest].append(path)
        groups.extend(Copies(size, key, tuple(names)) for key, names in matched.items() if len(names) > 1)
    return sorted(groups, key=lambda group: (-group.size, str(group.paths[0])))


def trash_duplicates(groups, selected):
    selected = set(selected)
    reviewed = set()
    for group in groups:
        targets = selected.intersection(group.paths)
        if not targets:
            continue
        reviewed.update(targets)
        if targets == set(group.paths):
            raise ValueError('Conserve ao menos uma cópia de cada grupo.')
        for path in group.paths:
            info, digest = checksum(path)
            if info.st_size != group.size or digest != group.hash:
                raise ValueError(f'{path.name} mudou desde a comparação. Procure as cópias novamente.')
    if not selected or selected != reviewed:
        raise ValueError('Selecione apenas cópias encontradas nesta pesquisa.')
    removed = 0
    for path in sorted(selected):
        result = subprocess.run(['/usr/bin/gio', 'trash', '--', str(path)], capture_output=True, text=True, check=False)
        if result.returncode:
            raise OSError(f'{removed} item(ns) enviado(s) à Lixeira. Não foi possível mover {path.name}.')
        removed += 1
    return removed


def split_file(source, destination, part_bytes):
    if type(part_bytes) is not int or part_bytes < 1:
        raise ValueError('Informe um tamanho de parte válido.')
    relative_member(source.name)
    folder = checked_root(destination.parent)
    destination = folder / destination.name
    with opened_regular(source) as stream, tempfile.TemporaryDirectory(prefix='.linuxbr-partes-', dir=folder) as location:
        snapshot = os.fstat(stream.fileno())
        if snapshot.st_size <= 0 or (snapshot.st_size + part_bytes - 1) // part_bytes > 10_000:
            raise ValueError('A divisão precisa produzir entre uma e 10.000 partes de um arquivo não vazio.')
        temporary = Path(location) / 'partes'
        temporary.mkdir(mode=0o700)
        parts = []
        total = sha256()
        count = 0
        while block := stream.read(min(BLOCK_SIZE, part_bytes)):
            count += 1
            if count > 10_000:
                raise ValueError('O original cresceu durante a leitura. Refaça a operação.')
            name = f'parte-{count:05d}'
            part_digest = sha256()
            length = 0
            with (temporary / name).open('xb') as output:
                while block:
                    output.write(block)
                    part_digest.update(block)
                    total.update(block)
                    length += len(block)
                    block = stream.read(min(BLOCK_SIZE, part_bytes - length)) if length < part_bytes else b''
                output.flush()
                os.fsync(output.fileno())
            parts.append(dict(path=name, size=length, sha256=part_digest.hexdigest()))
        if signature(snapshot) != signature(source.lstat()):
            raise ValueError('O original mudou durante a leitura. Refaça a operação.')
        write_document(temporary / 'partes.linuxbr.json', dict(kind='linuxbr.parts', version=1,
            filename=source.name, size=snapshot.st_size, sha256=total.hexdigest(), files=parts))
        rename_noreplace(temporary, destination)
    return count


def part_manifest(manifest):
    document = load_document(manifest, 'linuxbr.parts')
    filename = relative_member(document.get('filename'))
    rows = list(checked_entries(document.get('files')))
    if len(filename.parts) != 1 or len(rows) > 10_000 or type(document.get('size')) is not int or not HASH.fullmatch(str(document.get('sha256'))):
        raise ValueError('O manifesto de partes está incompleto.')
    for index, (part, size, _) in enumerate(rows, 1):
        if part.as_posix() != f'parte-{index:05d}' or size <= 0:
            raise ValueError('A sequência de partes é inválida.')
    if sum(size for _, size, _ in rows) != document['size']:
        raise ValueError('O tamanho total diverge das partes.')
    return filename.name, document['sha256'], rows


def join_file(manifest, output):
    _, expected, parts = part_manifest(manifest)
    root = checked_root(manifest.parent)
    total = sha256()
    with publish_file(output) as temporary, temporary.open('xb') as stream:
        for path, size, digest in parts:
            with opened_member(root, path) as source:
                original = os.fstat(source.fileno())
                if original.st_size != size:
                    raise ValueError(f'O tamanho de {path.name} mudou.')
                actual = sha256()
                remaining = size
                while remaining and (block := source.read(min(BLOCK_SIZE, remaining))):
                    stream.write(block)
                    total.update(block)
                    actual.update(block)
                    remaining -= len(block)
                if remaining or actual.hexdigest() != digest or signature(original) != signature(os.fstat(source.fileno())):
                    raise ValueError(f'A parte {path.name} falhou na verificação de integridade.')
        if total.hexdigest() != expected:
            raise ValueError('O SHA-256 do arquivo reconstruído diverge do original.')
    return total.hexdigest()


def mount_folders():
    paths = set()
    try:
        for line in Path('/proc/self/mountinfo').read_bytes().splitlines():
            fields = line.split()
            if len(fields) > 5:
                encoded = re.sub(rb'\\([0-7]{3})', lambda match: bytes([int(match[1], 8)]), fields[4])
                paths.add(Path(os.fsdecode(encoded)))
    except FileNotFoundError:
        pass
    return paths


def folder_space(root, only_device=True):
    root = checked_root(root)
    device = root.stat().st_dev
    excluded = mount_folders() if only_device else set()
    totals, seen = defaultdict(lambda: [0, 0]), set()
    failed = 0
    def report_error(_):
        nonlocal failed
        failed += 1
    for current, dirs, files in os.walk(root, followlinks=False, onerror=report_error):
        folder = Path(current)
        dirs.sort()
        for name in tuple(dirs):
            child = folder / name
            try:
                info = child.lstat()
            except OSError:
                report_error(child)
                dirs.remove(name)
                continue
            if not stat.S_ISDIR(info.st_mode) or (only_device and (info.st_dev != device or child in excluded)):
                dirs.remove(name)
        relative = folder.relative_to(root)
        label = relative.parts[0] if relative.parts else None
        for name in sorted(files):
            path = folder / name
            try:
                info = path.lstat()
            except OSError:
                report_error(path)
                continue
            identity = (info.st_dev, info.st_ino)
            if not stat.S_ISREG(info.st_mode) or identity in seen or (only_device and (info.st_dev != device or path in excluded)):
                continue
            seen.add(identity)
            values = totals[label]
            values[0] += info.st_blocks * 512
            values[1] += 1
    rows = sorted(((label, *sizes) for label, sizes in totals.items()), key=lambda row: (-row[1], row[0] or ''))
    return rows, failed
