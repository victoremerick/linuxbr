"""Local AppImage registration and integrity-checked launch."""
from contextlib import contextmanager
from ctypes.util import find_library
from datetime import datetime, timezone
from hashlib import file_digest
import os
from pathlib import Path
import re
import stat
import subprocess
import uuid

from store_browse import PrivateActivity
from store_sources import atomic_write


IDENTIFIER = re.compile(r'[a-f0-9]{32}')
MAX_SIZE = 8 * 1024 ** 3


@contextmanager
def opened(path):
    flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC
    with os.fdopen(os.open(path, flags), 'rb') as stream:
        before = os.fstat(stream.fileno())
        if not stat.S_ISREG(before.st_mode) or not 11 <= before.st_size <= MAX_SIZE:
            raise ValueError('Escolha um arquivo AppImage regular de até 8 GiB.')
        header = stream.read(11)
        if header[:4] != b'\x7fELF' or header[8:] not in (b'AI\x01', b'AI\x02'):
            raise ValueError('O arquivo selecionado não tem a assinatura de formato AppImage.')
        stream.seek(0)
        digest = file_digest(stream, 'sha256').hexdigest()
        after = os.fstat(stream.fileno())
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (
                after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ValueError('O AppImage mudou durante a conferência. Tente novamente.')
        yield stream, after, digest, header[-1]


def text(value, maximum):
    result = ' '.join(value.strip().split())
    if len(result) > maximum or any(ord(character) < 32 or ord(character) == 127 for character in result):
        raise ValueError('O texto informado é inválido ou excede o limite.')
    return result


class AppImages:
    def __init__(self, activity=None, shortcuts=None):
        self.activity = activity if activity is not None else PrivateActivity()
        if shortcuts is None:
            base = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share'))
            shortcuts = base / 'applications'
        self.shortcuts = Path(shortcuts)

    def shortcut(self, key):
        if not IDENTIFIER.fullmatch(key):
            raise ValueError('Atalho AppImage inválido.')
        return self.shortcuts / f'linuxbr-appimage-{key}.desktop'

    def write_shortcut(self, key, name):
        self.shortcuts.mkdir(parents=True, exist_ok=True)
        document = ('[Desktop Entry]\nType=Application\n'
                    f'Name={name.replace(chr(92), chr(92) * 2)}\n'
                    f'Exec=/usr/bin/linuxbr-store --abrir-appimage {key}\n'
                    'Icon=application-x-executable\nTerminal=false\nCategories=Utility;\n')
        atomic_write(self.shortcut(key), document.encode('utf-8'), 0o644)

    def register(self, filename, name, version='', source='', key=None):
        path = Path(filename).expanduser().resolve(strict=True)
        name = text(name, 120)
        version = text(version, 100)
        source = text(source, 400)
        if not name:
            raise ValueError('Informe o nome do aplicativo.')
        with opened(path) as (_, info, digest, _):
            record = dict(path=str(path), name=name, version=version, source=source, sha256=digest,
                          size=info.st_size, updated=datetime.now(timezone.utc).date().isoformat())
        creating = key is None
        key = key or uuid.uuid4().hex
        desktop = self.shortcut(key)
        previous = None
        try:
            with self.activity.update() as state:
                images = state['appimages']
                if not creating and key not in images:
                    raise ValueError('Esse AppImage saiu da biblioteca.')
                if creating and len(images) >= 250:
                    raise ValueError('A biblioteca aceita até 250 AppImages.')
                if any(other != key and (item['path'] == record['path'] or item['sha256'] == digest)
                       for other, item in images.items()):
                    raise ValueError('Essa cópia já está na biblioteca.')
                previous = desktop.read_bytes() if desktop.is_file() else None
                self.write_shortcut(key, name)
                images[key] = record
        except (OSError, ValueError):
            if previous is not None:
                atomic_write(desktop, previous)
            elif creating:
                desktop.unlink(missing_ok=True)
            raise
        return key

    def forget(self, key):
        desktop = self.shortcut(key)
        with self.activity.update() as state:
            names = state['appimages']
            if key not in names:
                raise ValueError('Esse AppImage saiu da biblioteca.')
            names.pop(key)
        desktop.unlink(missing_ok=True)

    def launch(self, key):
        self.shortcut(key)
        record = self.activity.read()['appimages'].get(key)
        if not record:
            raise ValueError('Esse AppImage saiu da biblioteca.')
        path = Path(record['path'])
        with opened(path) as (stream, info, digest, image_type):
            if digest != record['sha256']:
                raise ValueError('O arquivo mudou. Confira a origem e troque a cópia na Loja.')
            if not info.st_mode & stat.S_IXUSR:
                raise ValueError('Permita a execução do arquivo nas Propriedades do Explorador e tente novamente.')
            environment = dict(os.environ)
            if image_type == 2 and (not os.access('/dev/fuse', os.R_OK | os.W_OK) or not find_library('fuse')):
                environment.setdefault('APPIMAGE_EXTRACT_AND_RUN', '1')
            process = subprocess.Popen([str(path)], executable=f'/proc/self/fd/{stream.fileno()}',
                                       pass_fds=(stream.fileno(),), cwd=path.parent, start_new_session=True,
                                       env=environment, stdin=subprocess.DEVNULL,
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            code = process.wait(timeout=0.25)
        except subprocess.TimeoutExpired:
            return process
        if code:
            raise ValueError(f'O AppImage encerrou ao iniciar (código {code}). Confira os requisitos do fornecedor.')
        return process

    def entries(self):
        return [dict(id=f'appimage:{key}', appimage_id=key, name=item['name'], kind='linux',
                     category='Aplicativos instalados', package_format='AppImage',
                     source=item['source'] or 'Arquivo indicado na Biblioteca',
                     note=f"Cópia registrada em {item['updated']}.\n{item['path']}\nSHA-256: {item['sha256']}",
                     description='AppImage registrado neste computador.',
                     appimage_version=item['version'] or 'Não informada',
                     appimage_size=item['size'], icon='application-x-executable')
                for key, item in self.activity.read()['appimages'].items()]
