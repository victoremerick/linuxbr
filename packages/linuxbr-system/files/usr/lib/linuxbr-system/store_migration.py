"""Preview and migrate the documented VLC preferences across formats."""
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import re
import stat
import subprocess
import uuid

from store_sources import atomic_write


COMMANDS = {
    'DEB': ('/usr/bin/vlc',),
    'Flatpak': ('/usr/bin/flatpak', 'run', 'org.videolan.VLC'),
    'Snap': ('/usr/bin/snap', 'run', 'vlc'),
}
BOOLEAN = re.compile(r'[01]')
SUPPORTED = {
    'fullscreen': ('Tela cheia', BOOLEAN),
    'video-on-top': ('Vídeo sempre visível', BOOLEAN),
    'sub-autodetect-file': ('Encontrar arquivos de legenda', BOOLEAN),
    'repeat': ('Repetir o item atual', BOOLEAN),
    'loop': ('Repetir a lista', BOOLEAN),
    'random': ('Ordem aleatória', BOOLEAN),
    'audio-language': ('Prioridade de idiomas do áudio', re.compile(r'[A-Za-z0-9_, -]{0,80}')),
    'sub-language': ('Prioridade de idiomas das legendas', re.compile(r'[A-Za-z0-9_, -]{0,80}')),
}
SETTING = re.compile(r'([a-z][a-z-]+)=(.*)')
MAX_SIZE = 2 * 1024 * 1024
HEADER = '# Preferências compatíveis copiadas pela Loja Linux BR'


def installed():
    sources = {
        'DEB': ('/usr/bin/dpkg-query', '-W', '-f=${db:Status-Status}', 'vlc'),
        'Flatpak': ('/usr/bin/flatpak', 'info', '--show-ref', 'org.videolan.VLC'),
        'Snap': ('/usr/bin/snap', 'list', 'vlc'),
    }
    for manager, command in sources.items():
        if not Path(COMMANDS[manager][0]).is_file():
            continue
        try:
            result = subprocess.run(command, capture_output=True, text=True, check=True, timeout=6)
        except (OSError, subprocess.SubprocessError):
            continue
        if manager != 'DEB' or result.stdout == 'installed':
            yield manager


def configuration(manager, home=None):
    home = Path.home() if home is None else Path(home)
    if manager == 'DEB':
        settings = Path(os.environ.get('XDG_CONFIG_HOME', home / '.config'))
    elif manager == 'Flatpak':
        settings = home / '.var/app/org.videolan.VLC/config'
    elif manager == 'Snap':
        package = (home / 'snap/vlc').resolve()
        revision = (package / 'current').resolve(strict=True)
        if revision.parent != package or not re.fullmatch(r'(?:x)?[0-9]+', revision.name):
            raise ValueError('O perfil do VLC no Snap não foi encontrado.')
        settings = revision / '.config'
    else:
        raise ValueError('Formato do VLC desconhecido.')
    path = settings / 'vlc/vlcrc'
    if not path.parent.resolve().is_relative_to(home.resolve()) or path.is_symlink():
        raise ValueError('A configuração precisa estar numa pasta local da conta.')
    return path


def contents(path, missing=False):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if missing:
            return b''
        raise ValueError('Abra o VLC nesse formato e salve suas preferências primeiro.') from None
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SIZE:
            raise ValueError('O arquivo de configuração do VLC é inválido.')
        value = stream.read(MAX_SIZE + 1)
        if len(value) > MAX_SIZE:
            raise ValueError('O arquivo de configuração do VLC é muito grande.')
        return value


def preferences(value):
    result = {}
    for line in value.decode('utf-8').splitlines():
        field = SETTING.fullmatch(line)
        if field and field[1] in SUPPORTED and SUPPORTED[field[1]][1].fullmatch(field[2]):
            result[field[1]] = field[2]
    return result


@dataclass(frozen=True)
class Preview:
    source: Path
    destination: Path
    source_hash: str
    destination_hash: str
    changes: dict

    def labels(self):
        return [(SUPPORTED[key][0], old, new) for key, (old, new) in self.changes.items()]


def preview(source, destination):
    if source == destination:
        raise ValueError('Escolha dois formatos diferentes.')
    before = contents(source)
    after = contents(destination, missing=True)
    current = preferences(after)
    changes = {key: (current.get(key), new) for key, new in preferences(before).items()
               if current.get(key) != new}
    return Preview(source, destination, sha256(before).hexdigest(), sha256(after).hexdigest(), changes)


def apply(plan):
    current = preview(plan.source, plan.destination)
    if current != plan:
        raise ValueError('As preferências mudaram. Confira a prévia novamente.')
    if not plan.changes:
        return None
    original = contents(plan.destination, missing=True)
    if sha256(original).hexdigest() != plan.destination_hash:
        raise ValueError('As preferências de destino mudaram depois da prévia.')
    pending = {key: new for key, (_, new) in plan.changes.items()}
    lines = original.decode('utf-8').splitlines()
    for i, line in enumerate(lines):
        match = SETTING.fullmatch(line)
        if match and match[1] in plan.changes:
            lines[i] = f'{match[1]}={plan.changes[match[1]][1]}'
            pending.pop(match[1], None)
    if pending:
        lines.extend(('', HEADER, *(f'{key}={value}' for key, value in pending.items())))
    plan.destination.parent.mkdir(parents=True, exist_ok=True)
    backup = None
    if original:
        backup = plan.destination.with_name(f'vlcrc.linuxbr-anterior-{uuid.uuid4().hex}')
        atomic_write(backup, original, 0o600)
    atomic_write(plan.destination, ('\n'.join(lines) + '\n').encode(), 0o600)
    return backup
