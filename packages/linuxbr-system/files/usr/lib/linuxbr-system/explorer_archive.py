"""Inspection and extraction without overwriting existing files."""
from contextlib import contextmanager
from dataclasses import dataclass
import os
from pathlib import Path
import shutil
import stat
import tarfile
import tempfile
import zipfile

from batch_rename_backend import rename_noreplace
from explorer_integrity import MAX_RECORDS, relative_member
from file_workflows_backend import BLOCK_SIZE, checked_root, opened_regular, signature


@dataclass(frozen=True)
class Member:
    name: str
    directory: bool
    size: int
    problem: str = ''


@dataclass(frozen=True)
class ArchivePlan:
    identity: tuple
    destination: Path
    members: tuple
    destination_exists: bool

    @property
    def size(self):
        return sum(item.size for item in self.members)

    @property
    def ready(self):
        return bool(self.members) and not self.destination_exists and not any(item.problem for item in self.members)


@contextmanager
def opened_archive(path):
    with opened_regular(path) as stream:
        identity = signature(os.fstat(stream.fileno()))
        if zipfile.is_zipfile(stream):
            stream.seek(0)
            with zipfile.ZipFile(stream) as archive:
                yield stream, identity, archive, True
        else:
            stream.seek(0)
            try:
                archive = tarfile.open(fileobj=stream, mode='r:*')
            except tarfile.TarError as error:
                raise ValueError('Escolha um arquivo ZIP ou TAR. O conteúdo não pôde ser lido.') from error
            with archive:
                yield stream, identity, archive, False


def member_name(name, directory):
    while name.startswith('./'):
        name = name[2:]
    if directory:
        name = name.rstrip('/')
    return relative_member(name).as_posix()


def make_plan(archive, is_zip, destination, identity):
    entries, files, names = [], set(), {}
    iterator = archive.infolist() if is_zip else archive
    for item in iterator:
        if len(entries) >= MAX_RECORDS:
            raise ValueError('O arquivo compactado contém itens demais para esta operação.')
        if is_zip:
            original = item.orig_filename
            directory = item.is_dir()
            size = item.file_size
            mode = stat.S_IFMT(item.external_attr >> 16)
            supported = mode in (0, stat.S_IFDIR if directory else stat.S_IFREG)
            if item.flag_bits & 0x1:
                supported = False
        else:
            original, directory, size = item.name, item.isdir(), item.size
            supported = item.isfile() or directory
        if directory and original in ('.', './'):
            continue
        try:
            name = member_name(original, directory)
        except ValueError:
            entries.append(Member(original, directory, size, 'Caminho inválido ou fora da pasta de destino'))
            continue
        problem = ''
        if not supported:
            problem = 'Atalho, item especial ou protegido por senha'
        elif name in names:
            problem = 'Dois itens têm o mesmo caminho'
        names[name] = item
        if not directory:
            files.add(name)
        entries.append(Member(name, directory, size, problem))

    entries = tuple(Member(item.name, item.directory, item.size,
                           'Um arquivo ocupa o caminho da pasta pai')
                    if not item.problem and any(parent.as_posix() in files for parent in Path(item.name).parents)
                    else item for item in entries)
    return ArchivePlan(identity, destination, entries, os.path.lexists(destination)), names


def inspect_archive(path, destination):
    destination = checked_root(destination.parent) / destination.name
    with opened_archive(path) as (stream, identity, archive, is_zip):
        plan, _ = make_plan(archive, is_zip, destination, identity)
        if identity != signature(os.fstat(stream.fileno())):
            raise ValueError('O arquivo compactado mudou durante a leitura.')
        return plan


def copy_member(source, target, size):
    left = size
    with source, target.open('xb') as output:
        while left:
            data = source.read(min(left, BLOCK_SIZE))
            if not data:
                raise ValueError('Arquivo compactado incompleto.')
            output.write(data)
            left -= len(data)
        if source.read(1):
            raise ValueError('O tamanho de um item não corresponde ao declarado.')


def extract_archive(path, reviewed):
    if not reviewed.ready:
        raise ValueError('Escolha um destino novo e resolva os avisos antes de extrair.')
    directory = checked_root(reviewed.destination.parent)
    destination = directory / reviewed.destination.name
    with opened_archive(path) as (stream, identity, archive, is_zip):
        current, names = make_plan(archive, is_zip, destination, identity)
        if current != reviewed:
            raise ValueError('O arquivo compactado ou o destino mudou. Revise a prévia.')
        if current.size > shutil.disk_usage(directory).free:
            raise ValueError('O volume não tem espaço livre suficiente para o conteúdo expandido.')
        with tempfile.TemporaryDirectory(prefix='.linuxbr-arquivo-', dir=directory) as temporary:
            staging = Path(temporary) / 'conteudo'
            staging.mkdir()
            for item in current.members:
                target = staging / item.name
                if item.directory:
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                # ZIP permits a harmless leading "./". Lookup uses the original ZipInfo.
                if is_zip:
                    source = archive.open(names[item.name])
                else:
                    source = archive.extractfile(names[item.name])
                copy_member(source, target, item.size)
            if identity != signature(os.fstat(stream.fileno())) or identity != signature(path.lstat()):
                raise ValueError('O arquivo compactado mudou durante a extração.')
            rename_noreplace(staging, destination)
    return destination
