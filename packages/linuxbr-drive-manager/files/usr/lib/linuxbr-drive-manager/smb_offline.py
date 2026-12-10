"""Read-only, per-account copies of selected SMB folders."""
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile
from urllib.parse import unquote, urlsplit
import uuid

from core import smb_url


ENTRY = re.compile(r'[a-f0-9]{32}')
REVISION = re.compile(r'copia-[a-f0-9]{32}')


def source_url(value):
    url = smb_url(value)
    parts = unquote(urlsplit(url).path).strip('/').split('/')
    if any(part in ('.', '..', '') or '\\' in part for part in parts):
        raise ValueError('Escolha uma pasta dentro do compartilhamento SMB.')
    return url


def identity(url):
    return sha256(url.encode('utf-8')).hexdigest()[:32]


def copy_via_kio(source, destination):
    command = next((program for name in ('kioclient6', 'kioclient') if (program := shutil.which(name))), None)
    if command is None:
        raise ValueError('O componente de pastas de rede do Explorador não está instalado.')
    try:
        subprocess.run([command, '--interactive', 'copy', source, destination.as_uri()], check=True,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=1800)
    except subprocess.TimeoutExpired as error:
        raise ValueError('A cópia levou mais de 30 minutos. A última cópia permanece disponível.') from error
    except subprocess.CalledProcessError as error:
        raise ValueError('A pasta não pôde ser copiada. Confira a conexão e as permissões do compartilhamento.') from error


def protected_tree(root):
    if not stat.S_ISDIR(root.lstat().st_mode):
        raise ValueError('O endereço SMB precisa apontar para uma pasta.')
    count = 0
    total = 0
    for directory, children, files in os.walk(root, topdown=False, followlinks=False):
        folder = Path(directory)
        for name in children:
            if not stat.S_ISDIR((folder / name).lstat().st_mode):
                raise ValueError('A pasta contém um vínculo que não pode ser guardado para consulta offline.')
        for name in files:
            path = folder / name
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError('A pasta contém um vínculo ou arquivo especial que não pode ser guardado offline.')
            path.chmod(0o400)
            count += 1
            total += info.st_size
        folder.chmod(0o500)
    return count, total


def remove_tree(root):
    if not root.exists() or root.is_symlink():
        return
    for directory, _, _ in os.walk(root, followlinks=False):
        Path(directory).chmod(0o700)
    shutil.rmtree(root)


class OfflineFolders:
    def __init__(self, root=None, copier=copy_via_kio):
        if root is None:
            data = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share'))
            root = data / 'linuxbr/smb-offline'
        self.root = Path(root)
        self.copier = copier

    @contextmanager
    def exclusive(self, entry):
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not ENTRY.fullmatch(entry) or self.root.is_symlink():
            raise ValueError('O armazenamento da cópia offline não está disponível.')
        folder = self.root / entry
        folder.mkdir(exist_ok=True, mode=0o700)
        if folder.is_symlink():
            raise ValueError('O armazenamento da cópia offline não está disponível.')
        fd = os.open(folder / '.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'rb') as file:
            try:
                fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise ValueError('Já há uma atualização em andamento para esta pasta.') from error
            yield folder

    def record(self, entry):
        if not ENTRY.fullmatch(entry):
            raise ValueError('Registro da pasta inválido.')
        folder = self.root / entry
        state = folder / 'estado.json'
        if folder.is_symlink() or state.is_symlink():
            raise ValueError('Registro da pasta inválido.')
        try:
            row = json.loads(state.read_text(encoding='utf-8'))
        except FileNotFoundError:
            return None
        if (not isinstance(row, dict) or row.get('schema') != 1
                or identity(source_url(row['url'])) != entry or not REVISION.fullmatch(row['revision'])):
            raise ValueError('Registro da pasta incompatível.')
        copy = folder / row['revision']
        if copy.is_symlink() or not copy.is_dir():
            raise ValueError('A cópia offline não está disponível.')
        return {**row, 'path': copy}

    def entries(self):
        if not self.root.is_dir():
            return []
        found = []
        for path in self.root.iterdir():
            if not ENTRY.fullmatch(path.name):
                continue
            try:
                row = self.record(path.name)
            except (OSError, ValueError, KeyError, TypeError):
                continue
            if row:
                found.append(row)
        return sorted(found, key=lambda row: row['url'])

    def refresh(self, raw):
        source = source_url(raw)
        entry = identity(source)
        with self.exclusive(entry) as folder:
            previous = self.record(entry)
            stage = Path(tempfile.mkdtemp(dir=folder, prefix='.preparar-'))
            payload = stage / 'dados'
            revision = 'copia-' + uuid.uuid4().hex
            version = folder / revision
            committed = False
            try:
                self.copier(source, payload)
                count, total = protected_tree(payload)
                row = dict(schema=1, url=source, revision=revision, files=count, bytes=total,
                           updated=datetime.now(timezone.utc).isoformat(timespec='seconds'))
                state = stage / 'estado.json'
                fd = os.open(state, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, 'w', encoding='utf-8') as out:
                    json.dump(row, out, ensure_ascii=False)
                    out.flush()
                    os.fsync(out.fileno())
                payload.rename(version)
                os.replace(state, folder / 'estado.json')
                committed = True
            finally:
                remove_tree(stage)
                if not committed:
                    remove_tree(version)
            retained = {revision, previous['revision'] if previous else revision}
            for directory in folder.iterdir():
                if REVISION.fullmatch(directory.name) and directory.name not in retained:
                    try:
                        remove_tree(directory)
                    except OSError:
                        pass
            return {**row, 'path': version}

    def forget(self, raw):
        entry = identity(source_url(raw))
        with self.exclusive(entry) as folder:
            (folder / 'estado.json').unlink(missing_ok=True)
            for directory in folder.iterdir():
                if REVISION.fullmatch(directory.name):
                    remove_tree(directory)
