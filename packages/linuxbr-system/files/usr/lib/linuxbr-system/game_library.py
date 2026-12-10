"""Verify a staged Steam library move before switching the active manifest."""

from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import shutil
import stat
import tempfile
import uuid

from game_performance import APP_ID
from game_saves import simple_name
from migration_backend import digest_fd, directory_fd, rename_noreplace
from windows_games import fields, libraries
from windows_runner import data_root, write_json


def ensure_client_closed(proc=Path('/proc')):
    if os.geteuid() == 0:
        raise ValueError('Use a sua conta para mover uma biblioteca Steam.')
    for item in proc.iterdir():
        if not item.name.isdigit():
            continue
        try:
            if item.stat().st_uid == os.getuid() and (item / 'comm').read_bytes().strip() in (
                    b'steam', b'steamwebhelper', b'steamservice', b'pressure-vessel', b'pv-bwrap'):
                raise ValueError('Feche a Steam e os jogos antes de alterar a biblioteca.')
        except OSError:
            continue


def available_library(folder, registered):
    path = Path(folder).resolve(strict=True)
    if path not in registered or not (path / 'steamapps').is_dir() or (path / 'steamapps').is_symlink():
        raise ValueError('Escolha uma biblioteca Steam registrada, acessível e montada.')
    return path


def checksum(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC), 'rb') as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError('O jogo contém um arquivo especial que precisa ser revisto.')
        digest = digest_fd(source.fileno())
        after = os.fstat(source.fileno())
        if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (before.st_size, before.st_mtime_ns, before.st_ctime_ns):
            raise ValueError('Um arquivo do jogo mudou durante a verificação.')
    return digest


def inventory(folder, original=None, *, hashes=False):
    if not folder.is_dir() or folder.is_symlink():
        raise ValueError('Uma pasta do jogo foi substituída ou está inacessível.')
    device = folder.stat().st_dev
    result = {}
    for base, directories, files in os.walk(folder, followlinks=False):
        for name in sorted(directories + files):
            path = Path(base) / name
            info = path.lstat()
            if info.st_dev != device:
                raise ValueError('Há outro volume montado dentro da pasta do jogo. Revise a biblioteca antes de mover.')
            relative = str(path.relative_to(folder))
            if stat.S_ISLNK(info.st_mode):
                target = os.readlink(path)
                if Path(target).is_absolute() and original and Path(target).is_relative_to(original):
                    raise ValueError('Um link absoluto aponta para o local antigo do jogo. Revise o caminho antes de mover.')
                result[relative] = ('link', target)
            elif stat.S_ISDIR(info.st_mode):
                result[relative] = ('directory', stat.S_IMODE(info.st_mode))
            elif stat.S_ISREG(info.st_mode):
                result[relative] = ('file', info.st_size, stat.S_IMODE(info.st_mode), checksum(path) if hashes else None)
            else:
                raise ValueError('A biblioteca contém um arquivo especial que não pode ser movido.')
            if len(result) > 400_000:
                raise ValueError('A pasta tem mais de 400.000 entradas. Use o gerenciamento de armazenamento da Steam.')
    return result


def plan(game, target):
    ensure_client_closed()
    app = game['id']
    if not isinstance(app, str) or not APP_ID.fullmatch(app):
        raise ValueError('Identificador Steam inválido.')
    known = libraries()
    source = available_library(game['library'], known)
    destination = available_library(target, known)
    if source == destination or source.is_relative_to(destination) or destination.is_relative_to(source):
        raise ValueError('Selecione bibliotecas em pastas diferentes e independentes.')
    source_apps, destination_apps = source / 'steamapps', destination / 'steamapps'
    manifest = source_apps / f'appmanifest_{app}.acf'
    if manifest.is_symlink():
        raise ValueError('O manifesto Steam deve ser um arquivo local.')
    data = fields(manifest)
    directory = data.get('installdir')
    if data.get('appid') != app or not simple_name(directory):
        raise ValueError('O manifesto do jogo está ausente ou não corresponde à biblioteca.')
    components = [Path('common') / directory]
    if (source_apps / 'compatdata' / app).is_dir():
        components.append(Path('compatdata') / app)
    entries = {}
    size = manifest.stat().st_size
    for folder in components:
        if (source_apps / folder.parent).is_symlink() or (destination_apps / folder.parent).is_symlink():
            raise ValueError('As pastas principais da Steam precisam ser diretórios locais.')
        items = inventory(source_apps / folder, source_apps)
        entries[str(folder)] = items
        size += sum(record[1] for record in items.values() if record[0] == 'file')
    if any(os.path.lexists(destination_apps / item) for item in (*components, manifest.name)):
        raise ValueError('O destino já contém arquivos registrados para este jogo.')
    free = shutil.disk_usage(destination_apps).free
    if free < size + 64 * 1024**2:
        raise ValueError('A biblioteca de destino não tem espaço para copiar e conferir o jogo.')
    return dict(app=app, title=data.get('name') or game['name'], source=source_apps, target=destination_apps,
                manifest=manifest.name, expected=checksum(manifest), files=entries, bytes=size, free=free,
                volumes=(directory_identity(source_apps), directory_identity(destination_apps)))


def directory_identity(path):
    info = path.stat()
    return info.st_dev, info.st_ino


def rename(source, target):
    old = directory_fd(source.parent)
    try:
        new = directory_fd(target.parent)
        try:
            rename_noreplace(old, source.name, new, target.name)
            os.fsync(old)
            os.fsync(new)
        finally:
            os.close(new)
    finally:
        os.close(old)


def state_path(app):
    if not APP_ID.fullmatch(app):
        raise ValueError('Identificador Steam inválido.')
    folder = data_root() / 'game-moves'
    if folder.is_symlink():
        raise ValueError('A pasta de operações Steam é um link simbólico.')
    return folder / (app + '.json')


@contextmanager
def move_lock(journal):
    journal.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(journal.with_suffix('.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600), 'r+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise ValueError('Já existe uma operação em andamento para este jogo.') from error
        yield


def migrate(planned):
    ensure_client_closed()
    source, target = planned['source'], planned['target']
    manifest = planned['manifest']
    expected = planned['expected']
    journal = state_path(planned['app'])
    with move_lock(journal):
        if journal.is_file():
            pending = json.loads(journal.read_text())
            if pending.get('status') == 'switching':
                raise ValueError('Há uma mudança pendente. Restaure a entrada anterior antes de repetir a cópia.')
        if checksum(source / manifest) != expected or os.path.lexists(target / manifest):
            raise ValueError('O manifesto mudou depois da conferência. Revise a biblioteca novamente.')
        if (directory_identity(source), directory_identity(target)) != planned['volumes']:
            raise ValueError('Uma das bibliotecas mudou de unidade ou de pasta após a conferência.')
        if shutil.disk_usage(target).free < planned['bytes'] + 64 * 1024**2:
            raise ValueError('O espaço disponível mudou depois da conferência.')
        stage = Path(tempfile.mkdtemp(prefix='.linuxbr-move-', dir=target))
        published = []
        original = source / manifest
        saved = source / ('.linuxbr-' + manifest + '-' + uuid.uuid4().hex[:12])
        record = dict(status='switching', source=str(source), target=str(target), manifest=manifest,
                      previous=saved.name, sha256=expected)
        try:
            for relative, inventory_before in planned['files'].items():
                if inventory(source / relative, source) != inventory_before:
                    raise ValueError('O conteúdo do jogo mudou depois da prévia.')
                copied = stage / relative
                copied.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(source / relative, copied, symlinks=True)
                if inventory(source / relative, source, hashes=True) != inventory(copied, hashes=True):
                    raise ValueError('A cópia do jogo não passou na verificação de integridade.')
            shutil.copy2(original, stage / manifest, follow_symlinks=False)
            if checksum(stage / manifest) != expected or checksum(original) != expected:
                raise ValueError('O manifesto mudou durante a cópia.')
            ensure_client_closed()
            if (directory_identity(source), directory_identity(target)) != planned['volumes']:
                raise ValueError('Uma biblioteca mudou de unidade durante a cópia.')
            for relative in planned['files']:
                (target / relative).parent.mkdir(exist_ok=True)
                rename(stage / relative, target / relative)
                published.append(relative)
            write_json(journal, record)
            rename(original, saved)
            try:
                rename(stage / manifest, target / manifest)
            except OSError:
                rename(saved, original)
                raise
        except (OSError, ValueError):
            if original.is_file() and not (target / manifest).exists():
                for relative in reversed(published):
                    rename(target / relative, stage / relative)
                shutil.rmtree(stage)
                if journal.is_file() and json.loads(journal.read_text()) == record:
                    journal.unlink()
            raise
        write_json(journal, dict(record, status='completed'))
        shutil.rmtree(stage)
        return dict(source=str(source.parent), target=str(target.parent), bytes=planned['bytes'])


def recover_pending(app):
    ensure_client_closed()
    path = state_path(app)
    with move_lock(path):
        return restore_manifest(path, app)


def restore_manifest(path, app):
    if not path.is_file() or path.is_symlink():
        raise ValueError('Não há uma troca pendente registrada para este jogo.')
    record = json.loads(path.read_text())
    known = libraries()
    source = available_library(Path(record['source']).parent, known) / 'steamapps'
    target = available_library(Path(record['target']).parent, known) / 'steamapps'
    manifest = f'appmanifest_{app}.acf'
    original = source / manifest
    previous = record.get('previous')
    if record.get('status') != 'switching' or record.get('manifest') != manifest or not isinstance(previous, str) or not (
            simple_name(previous) and previous.startswith('.linuxbr-' + manifest + '-')):
        raise ValueError('Não há uma troca pendente válida para este jogo.')
    if (target / manifest).exists():
        if original.exists() or checksum(target / manifest) != record['sha256']:
            raise ValueError('Há entradas divergentes. Confira as bibliotecas nas propriedades da Steam.')
        write_json(path, dict(record, status='completed'))
        return 'A biblioteca de destino já está ativa.'
    saved = source / previous
    if not original.exists():
        if checksum(saved) != record['sha256']:
            raise ValueError('O manifesto anterior não tem a integridade registrada.')
        rename(saved, original)
    elif checksum(original) != record['sha256']:
        raise ValueError('O manifesto de origem mudou desde a operação.')
    path.unlink()
    return 'A entrada original foi restaurada. As cópias já gravadas permanecem na biblioteca de destino.'


def pending_moves():
    directory = data_root() / 'game-moves'
    if not directory.is_dir() or directory.is_symlink():
        return []
    rows = []
    for path in directory.glob('*.json'):
        try:
            if (APP_ID.fullmatch(path.stem) and not path.is_symlink() and path.stat().st_size <= 16 * 1024
                    and json.loads(path.read_text())['status'] == 'switching'):
                rows.append(path.stem)
        except (OSError, ValueError, TypeError, KeyError):
            continue
    return sorted(rows)
