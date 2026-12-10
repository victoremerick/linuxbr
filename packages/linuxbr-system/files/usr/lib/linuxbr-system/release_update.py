"""Atualizacao completa e assinada da edicao instalada do Linux BR."""
import argparse
import datetime
import fcntl
import json
import os
from pathlib import Path
import re
import shutil
import subprocess

STATE = Path('/var/lib/linuxbr/release-update/status.json')
CONFIG = Path('/etc/linuxbr/release-updates.json')
SOURCE = '/etc/apt/sources.list.d/linuxbr-preview.sources'
ENV = {**os.environ, 'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C.UTF-8', 'DEBIAN_FRONTEND': 'noninteractive'}

def run(argv, timeout=3600):
    result = subprocess.run(argv, env=ENV, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=timeout)
    if result.returncode:
        raise RuntimeError(result.stdout[-6000:])
    return result.stdout

def trusted(version):
    return version is not None and any(o.trusted and o.origin == 'LinuxBR' and o.label == 'Linux BR' for o in version.origins)

def plan(cache):
    import apt_pkg
    editions = [n for n in ('linuxbr-desktop-edition', 'linuxbr-server') if n in cache and cache[n].is_installed]
    if len(editions) != 1:
        raise ValueError('Nao foi possivel identificar uma unica edicao instalada.')
    name = editions[0]
    package = cache[name]
    candidate = package.candidate
    current = package.installed.version
    if candidate is None or apt_pkg.version_compare(candidate.version, current) <= 0:
        return {'edition': name, 'installed': current, 'status': 'updated', 'packages': []}
    if not trusted(candidate):
        raise ValueError('A nova versao nao vem do repositorio assinado do Linux BR.')
    target = candidate.version
    release = cache['linuxbr-release'].candidate
    if not trusted(release) or release.version != target:
        raise ValueError('A publicacao esta incompleta: a versao e a edicao precisam corresponder.')
    specs = {name + '=' + target, 'linuxbr-release=' + target}
    for item in cache:
        if item.name.startswith('linuxbr-') and item.is_installed and item.candidate and item.candidate.version == target and trusted(item.candidate):
            specs.add(item.name + '=' + target)
    return {'edition': name, 'installed': current, 'target': target, 'status': 'available', 'packages': sorted(specs)}

def save(value):
    STATE.parent.mkdir(parents=True, exist_ok=True, mode=0o755)
    temporary = STATE.with_suffix('.tmp')
    temporary.write_text(json.dumps({**value, 'checked_at': datetime.datetime.now(datetime.timezone.utc).isoformat()}, ensure_ascii=False, indent=2) + '\n')
    temporary.chmod(0o644)
    temporary.replace(STATE)
    if value.get("recovery"):
        history = STATE.parent / "last-installation.json"
        history.write_text(STATE.read_text())
        history.chmod(0o644)

def pause_recovered_updates(snapshot_root, target):
    config = snapshot_root / 'etc/linuxbr/release-updates.json'
    if config.is_symlink() or not config.parent.resolve().is_relative_to(snapshot_root.resolve()):
        raise ValueError('Destino de politica de recuperacao invalido.')
    value = json.loads(config.read_text()) if config.is_file() else {'schema': 1}
    value['automatic'] = False
    value['paused_after_recovery'] = target
    config.parent.mkdir(parents=True, exist_ok=True)
    with config.open('w') as stream:
        stream.write(json.dumps(value, indent=2) + '\n')
        stream.flush()
        os.fsync(stream.fileno())
    config.chmod(0o644)

def snapshot(target):
    fs = run(['/usr/bin/findmnt', '-n', '-o', 'FSTYPE', '/']).strip()
    if fs != 'btrfs':
        config = json.loads(Path('/etc/timeshift/timeshift.json').read_text())
        if not config.get('backup_device_uuid') or not Path('/etc/apt/apt.conf.d/80linuxbr-recovery').is_file():
            raise ValueError('Configure um destino de Pontos de restauracao antes da atualizacao automatica.')
        return {'type': 'timeshift', 'protection': 'apt-hook'}
    device = run(['/usr/bin/findmnt', '-n', '-o', 'SOURCE', '/']).strip().split('[')[0]
    fsroot = run(['/usr/bin/findmnt', '-n', '-o', 'FSROOT', '/']).strip()
    if not device.startswith('/dev/') or not fsroot.startswith('/') or '..' in fsroot.split('/'):
        raise ValueError('Origem Btrfs invalida.')
    top = Path('/run/linuxbr-release-top')
    top.mkdir(mode=0o700, exist_ok=True)
    if run(['/usr/bin/findmnt', '-n', '-o', 'TARGET', '--target', str(top)]).strip() == str(top):
        raise ValueError('O destino temporario de recuperacao ja esta montado.')
    run(['/usr/bin/mount', '-t', 'btrfs', '-o', 'subvolid=5', device, str(top)])
    try:
        folder = top / 'linuxbr-recovery'
        if folder.is_symlink():
            raise ValueError('Destino de recuperacao invalido.')
        folder.mkdir(mode=0o700, exist_ok=True)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime('%Y%m%dT%H%M%S')
        label = 'before-' + re.sub(r'[^a-zA-Z0-9._-]', '_', target) + '-' + stamp
        destination = folder / label
        run(['/usr/bin/btrfs', 'subvolume', 'snapshot', str(top / fsroot.lstrip('/')), str(destination)])
        pause_recovered_updates(destination, target)
        run(['/usr/bin/btrfs', 'property', 'set', '-ts', str(destination), 'ro', 'true'])
        return {'type': 'btrfs', 'device': device, 'subvolume': 'linuxbr-recovery/' + label, 'root_subvolume': fsroot, 'automatic_updates_paused_after_restore': True}
    finally:
        run(['/usr/bin/umount', str(top)])

def perform(value):
    from snapshot_service import require_update_conditions
    require_update_conditions()
    if shutil.disk_usage('/').free < 4 * 1024 ** 3:
        raise ValueError('Libere pelo menos 4 GiB para atualizar o sistema.')
    command = ['/usr/bin/apt-get', '--no-remove', '-y', '-o', 'Dpkg::Options::=--force-confdef', '-o', 'Dpkg::Options::=--force-confold', 'install', *value['packages']]
    simulation = run([command[0], '--simulate', *command[1:]])
    if any(line.startswith('Remv ') for line in simulation.splitlines()):
        raise ValueError('A atualizacao tentou remover aplicativos; revise a publicacao.')
    value['recovery'] = snapshot(value['target'])
    value['status'] = 'installing'
    save(value)
    log = STATE.parent / 'installation.log'
    with log.open('a') as stream:
        result = subprocess.run(command, env=ENV, stdout=stream, stderr=subprocess.STDOUT, timeout=7200)
    if result.returncode:
        raise RuntimeError('A instalacao nao terminou. Consulte ' + str(log) + '. O ponto de recuperacao foi preservado.')
    for spec in value['packages']:
        name, version = spec.split('=', 1)
        actual = run(['/usr/bin/dpkg-query', '-W', '-f=${Version}', name]).strip()
        if actual != version:
            raise RuntimeError('A verificacao final encontrou uma versao diferente em ' + name)
    run(['/usr/bin/getent', 'ahosts', 'linuxbr.homedeveloper.com.br'], timeout=15)
    value['network_validation'] = 'passed'
    value['installed'] = value['target']
    value['status'] = 'completed'
    value['reboot_required'] = Path('/run/reboot-required').exists()
    save(value)
    return value

def main():
    parser = argparse.ArgumentParser(description='Atualizar a edicao completa do Linux BR.')
    parser.add_argument('action', choices=('status', 'check', 'apply', 'enable-automatic', 'disable-automatic'), default='status', nargs='?')
    parser.add_argument('--automatic', action='store_true')
    args = parser.parse_args()
    if args.action == 'status':
        print(STATE.read_text() if STATE.is_file() else json.dumps({'status': 'not-checked'}))
        return 0
    if os.geteuid() != 0:
        raise PermissionError('Use a autenticacao administrativa para atualizar o sistema.')
    if args.action in ('enable-automatic', 'disable-automatic'):
        config = json.loads(CONFIG.read_text()) if CONFIG.is_file() else {'schema': 1}
        config['automatic'] = args.action == 'enable-automatic'
        if config['automatic']:
            config.pop('paused_after_recovery', None)
        CONFIG.parent.mkdir(parents=True, exist_ok=True)
        temporary = CONFIG.with_suffix('.tmp')
        temporary.write_text(json.dumps(config, indent=2) + '\n')
        temporary.chmod(0o644)
        temporary.replace(CONFIG)
        print(json.dumps(config))
        return 0
    with open('/run/lock/linuxbr-release-update.lock', 'w') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Ja existe uma verificacao ou atualizacao em andamento.')
        value = {}
        try:
            run(['/usr/bin/apt-get', 'update', '-o', 'Dir::Etc::sourcelist=' + SOURCE, '-o', 'Dir::Etc::sourceparts=-', '-o', 'APT::Get::List-Cleanup=0', '-o', 'APT::Update::Error-Mode=any'], timeout=600)
            import apt
            value = plan(apt.Cache())
            save(value)
            automatic = False
            if CONFIG.is_file():
                config = json.loads(CONFIG.read_text())
                automatic = config.get('automatic') is True
            if value['status'] == 'available' and (args.action == 'apply' or (args.automatic and automatic)):
                value = perform(value)
            print(json.dumps(value, ensure_ascii=False, indent=2))
            return 0
        except Exception as error:
            save({**value, 'status': 'failed', 'error': str(error)})
            raise

if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError) as error:
        print(str(error))
        raise SystemExit(1)
