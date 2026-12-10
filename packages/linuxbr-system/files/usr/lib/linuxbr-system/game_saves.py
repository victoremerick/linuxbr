"""Back up only selected progress folders and review their restore destinations."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import tempfile

from game_performance import APP_ID
from migration_backend import prepare, save_report, transfer
from windows_runner import write_json


MANIFEST = 'progresso-linuxbr.json'


def simple_name(value):
    return isinstance(value, str) and 1 <= len(value) <= 180 and value not in ('.', '..') and not any(
        char in value for char in '/\\\0\r\n')


def local_name(value):
    return isinstance(value, str) and value not in ('', '.', '..') and '/' not in value and '\0' not in value


def safe_path(path):
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
        return False
    return path.is_dir()


def locations(game, home=None):
    game_id = game['id']
    if not APP_ID.fullmatch(game_id):
        raise ValueError('Selecione um jogo Steam da biblioteca.')
    home = Path(home or Path.home()).resolve()
    names = {name for key in ('name', 'install_dir') if simple_name(name := game.get(key))}
    roots = (home / '.local/share/Steam', home / '.steam/steam',
             home / '.var/app/com.valvesoftware.Steam/.local/share/Steam')
    paths = {}
    for client in roots:
        root = client.resolve()
        for account in (root / 'userdata').glob('*'):
            remote = account / game_id / 'remote'
            if account.name.isdecimal() and safe_path(remote):
                paths[remote] = 'Salvamentos do perfil Steam ' + account.name
    prefix = Path(game['prefix']) / 'pfx/drive_c/users'
    for user in sorted(prefix.glob('*')):
        for name in names:
            for candidate, source in (
                    (user / 'Documents/My Games' / name, 'Documentos do jogo no Proton'),
                    (user / 'Saved Games' / name, 'Jogos salvos no Proton'),
                    (user / 'AppData/Local' / name / 'Saved/SaveGames', 'Pasta SaveGames do jogo'),
                    (user / 'AppData/Roaming' / name / 'Saves', 'Pasta Saves do jogo')):
                if safe_path(candidate):
                    paths.setdefault(candidate, source)
    for name in names:
        for candidate in (home / '.local/share' / name / 'saves', home / '.config' / name / 'saves'):
            if safe_path(candidate):
                paths.setdefault(candidate, 'Salvamentos da versão Linux')
    return [(path, description) for path, description in sorted(paths.items())]


def backup(game, sources, target, cancel=None, notify=None):
    if not APP_ID.fullmatch(game['id']):
        raise ValueError('Identificador do jogo inválido.')
    destination = Path(target).resolve(strict=True)
    for path in sources:
        original = Path(path).resolve(strict=True)
        if destination.is_relative_to(original):
            raise ValueError('Escolha uma pasta de cópia fora dos salvamentos selecionados.')
    folder = Path(tempfile.mkdtemp(prefix=f"LinuxBR-Progresso-{game['id']}-", dir=destination))
    plan = prepare(sources, folder, cancel, notify)
    output = transfer(plan, 'keep', cancel, notify)
    save_report(output, folder)
    if not plan['files'] or output['status'] != 'completed' or len(output['copied']) != len(plan['files']):
        raise ValueError(f'A cópia ficou incompleta. Consulte o relatório em {folder}.')
    selected = []
    per_source = {index: [] for index in range(len(plan['sources']))}
    for entry in plan['files']:
        per_source[entry['source']].append({'relative': '/'.join(entry['parts']), 'bytes': entry['size'], 'sha256': entry['sha256']})
    for index, entry in enumerate(plan['sources']):
        if per_source[index]:
            selected.append(dict(label=entry['label'], path=entry['path'], files=per_source[index]))
    write_json(folder / MANIFEST, dict(schema=1, app=game['id'], created=datetime.now(timezone.utc).isoformat(), folders=selected))
    return folder


def read_backup(path, game_id):
    manifest = Path(path)
    if manifest.name != MANIFEST or manifest.is_symlink() or not manifest.is_file() or manifest.stat().st_size > 24 * 1024**2:
        raise ValueError('Selecione o manifesto de uma cópia de progresso do Linux BR.')
    data = json.loads(manifest.read_text(encoding='utf-8'))
    folders = data.get('folders') if isinstance(data, dict) else None
    if not folders or data.get('schema') != 1 or data.get('app') != game_id or not isinstance(folders, list):
        raise ValueError('Este manifesto corresponde a outro jogo ou a um formato desconhecido.')
    entries = []
    for item in folders:
        if not isinstance(item, dict) or not local_name(item.get('label')) or not isinstance(item.get('files'), list):
            raise ValueError('O manifesto contém uma pasta inválida.')
        for entry in item['files']:
            if (not isinstance(entry, dict) or not isinstance(entry.get('relative'), str)
                    or not all(local_name(part) for part in entry['relative'].split('/'))
                    or type(entry.get('bytes')) is not int or entry['bytes'] < 0
                    or not isinstance(entry.get('sha256'), str) or not re.fullmatch('[a-f0-9]{64}', entry['sha256'])):
                raise ValueError('O manifesto contém um registro de integridade inválido.')
        source = manifest.parent.resolve() / item['label']
        if not safe_path(source):
            raise ValueError('Uma pasta da cópia de progresso desapareceu ou é um link.')
        entries.append(dict(item, source=source))
    return entries


def restore_plan(entry, destination, cancel=None, notify=None):
    target = Path(destination).resolve(strict=True)
    source = entry['source']
    plan = prepare([source], target.parent, cancel, notify, policy='keep', destination_names={str(source): target.name})
    if plan['errors'] or plan['cloud_only']:
        raise ValueError('A cópia de progresso está incompleta ou ilegível.')
    files = {(entry['relative'], entry['bytes'], entry['sha256']) for entry in entry['files']}
    actual = {('/'.join(item['parts']), item['size'], item['sha256']) for item in plan['files']}
    if len(files) != len(entry['files']) or files != actual:
        raise ValueError('Os arquivos de progresso diferem dos valores registrados na cópia.')
    return plan
