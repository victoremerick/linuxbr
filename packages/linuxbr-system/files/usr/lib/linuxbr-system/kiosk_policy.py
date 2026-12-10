#!/usr/bin/python3
"""Install and verify a dedicated Linux BR kiosk session."""

import argparse
import configparser
import fcntl
import grp
import ipaddress
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tempfile
from urllib.parse import urlsplit


CONFIG = Path('/etc/linuxbr/kiosk.json')
AUTOLOGIN = Path('/etc/sddm.conf.d/95-linuxbr-kiosk.conf')
HOME_BASE = Path('/var/lib/linuxbr-kiosk')
DEFAULT_USER = 'linuxbr-quiosque'
NAME = re.compile(r'[a-z][a-z0-9_-]{0,29}')
PRIVILEGED = {'adm', 'root', 'sudo', 'wheel', 'disk', 'kvm', 'libvirt', 'docker', 'lxd', 'shadow', 'input', 'staff'}


def web_origin(value, exact=False):
    if (not isinstance(value, str) or not value or len(value) > 1536 or '\\' in value or
            any(char.isspace() or ord(char) < 32 for char in value)):
        raise ValueError('Informe um endereço HTTPS válido.')
    parsed = urlsplit(value)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None or parsed.password is not None or
            parsed.port == 0 or exact and (parsed.path not in ('', '/') or parsed.query or parsed.fragment)):
        raise ValueError('Use HTTPS sem usuário e senha. Para liberar outra origem, informe apenas nome e porta.')
    hostname = parsed.hostname.lower()
    try:
        hostname = ipaddress.ip_address(hostname).compressed
    except ValueError:
        hostname = hostname.encode('idna').decode('ascii')
        label = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
        if len(hostname) > 253 or not all(re.fullmatch(label, part) for part in hostname.rstrip('.').split('.')):
            raise ValueError('Informe um nome de domínio válido para o portal.')
    return parsed.scheme, hostname, parsed.port or 443


def validate(data):
    if (not isinstance(data, dict) or data.keys() != {'schema', 'user', 'app', 'home_url', 'allowed', 'notice', 'disposable'} or
            type(data['schema']) is not int or data['schema'] != 1 or not isinstance(data['user'], str) or
            not NAME.fullmatch(data['user']) or data['app'] not in ('portal', 'notice') or type(data['disposable']) is not bool or
            not isinstance(data['home_url'], str) or len(data['home_url']) > 1536):
        raise ValueError('Perfil de quiosque inválido.')
    if not isinstance(data['notice'], str) or len(data['notice']) > 2400:
        raise ValueError('Use até 2400 caracteres para o aviso do quiosque.')
    if not isinstance(data['allowed'], list) or len(data['allowed']) > 12:
        raise ValueError('Use até doze origens HTTPS complementares.')
    if data['app'] == 'portal':
        web_origin(data['home_url'])
        for url in data['allowed']:
            web_origin(url, exact=True)
    elif not data['notice'].strip():
        raise ValueError('Preencha o texto do aviso para usar o painel de informações.')
    return data


def trusted(path, maximum=16384):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022 or info.st_size > maximum):
            raise ValueError('O arquivo de configuração precisa ter proteção administrativa.')
        value = stream.read(maximum + 1)
    if len(value) > maximum:
        raise ValueError('A configuração excede o tamanho permitido.')
    return value


def current():
    try:
        return validate(json.loads(trusted(CONFIG)))
    except FileNotFoundError:
        return None


def protected_directory(path):
    path.mkdir(mode=0o755, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError('A pasta de configuração do quiosque precisa ser protegida pela administração.')


def atomic(path, data):
    fd, staged = tempfile.mkstemp(prefix='.linuxbr-kiosk-', dir=path.parent)
    try:
        with os.fdopen(fd, 'wb') as output:
            os.fchmod(output.fileno(), 0o644)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(staged, path)
    finally:
        Path(staged).unlink(missing_ok=True)


def account_ready(name, create=False):
    protected_directory(HOME_BASE)
    home = HOME_BASE / name
    try:
        user = pwd.getpwnam(name)
    except KeyError as error:
        if not create or home.exists() or home.is_symlink():
            raise ValueError('A conta dedicada do quiosque não está disponível.') from error
        protected_directory(home)
        completed = subprocess.run(['/usr/sbin/useradd', '--no-create-home', '--user-group', '--home-dir',
                                    str(home), '--shell', '/usr/sbin/nologin', name],
                                   capture_output=True, text=True, check=False, timeout=30)
        if completed.returncode:
            home.rmdir()
            raise ValueError(completed.stderr.strip() or 'Falha ao criar a conta do quiosque.')
        user = pwd.getpwnam(name)
    groups = {grp.getgrgid(gid).gr_name for gid in os.getgrouplist(name, user.pw_gid)}
    if user.pw_uid < 1000 or user.pw_uid == 65534 or groups & PRIVILEGED or user.pw_dir != str(home) or user.pw_shell != '/usr/sbin/nologin':
        raise ValueError('A conta do quiosque precisa ser dedicada e sem privilégios administrativos.')
    # Check the shadow entry to restrict autologin to a local account with a locked password.
    with open('/etc/shadow', encoding='utf-8') as source:
        password = next((line.split(':', 2)[1] for line in source if line.startswith(name + ':')), '')
    if not password.startswith(('!', '*')):
        raise ValueError('Bloqueie a senha da conta dedicada antes de habilitar a sessão automática.')
    protected_directory(home)
    for directory in (home / '.local', home / '.cache'):
        try:
            directory.mkdir(mode=0o700)
        except FileExistsError:
            item = directory.lstat()
            if not stat.S_ISDIR(item.st_mode) or item.st_uid != user.pw_uid or item.st_mode & 0o077:
                raise ValueError('Os dados locais do quiosque precisam de proteção.')
        else:
            os.chown(directory, user.pw_uid, user.pw_gid, follow_symlinks=False)
    return user


def other_autologin():
    paths = [Path('/etc/sddm.conf'), *Path('/etc/sddm.conf.d').glob('*.conf'),
             *Path('/usr/lib/sddm/sddm.conf.d').glob('*.conf')]
    for path in paths:
        if path == AUTOLOGIN or not path.is_file():
            continue
        config = configparser.RawConfigParser(strict=False)
        config.read_string(trusted(path, maximum=65536).decode('utf-8'))
        if config.get('Autologin', 'User', fallback='').strip():
            return True
    return False


def change(request):
    if Path('/run/live/medium').exists():
        raise ValueError('Configure o quiosque pelo Linux BR instalado.')
    action = request.get('action') if isinstance(request, dict) else None
    if action not in ('enable', 'disable'):
        raise ValueError('Selecione uma operação de quiosque válida.')
    protected_directory(CONFIG.parent)
    protected_directory(AUTOLOGIN.parent)
    lock = os.open(CONFIG.parent / '.kiosk.lock', os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == 'disable':
            AUTOLOGIN.unlink(missing_ok=True)
            CONFIG.unlink(missing_ok=True)
            return
        data = validate(request.get('profile'))
        if not Path('/usr/bin/cage').is_file() or data['app'] == 'portal' and not has_webengine():
            raise ValueError('Instale o componente de quiosque com Cage e, para portal, Qt WebEngine.')
        if other_autologin():
            raise ValueError('Já há um início de sessão automático configurado no SDDM.')
        account_ready(data['user'], create=True)
        previous = current()
        atomic(CONFIG, json.dumps(data, ensure_ascii=False, indent=2).encode())
        try:
            entry = f"[Autologin]\nUser={data['user']}\nSession=linuxbr-kiosk.desktop\nRelogin=false\n"
            atomic(AUTOLOGIN, entry.encode('ascii'))
        except OSError:
            if previous is not None:
                atomic(CONFIG, json.dumps(previous, ensure_ascii=False).encode())
            else:
                CONFIG.unlink(missing_ok=True)
            raise
    except BlockingIOError as error:
        raise ValueError('Já existe uma alteração do quiosque em andamento.') from error
    finally:
        os.close(lock)


def has_webengine():
    from importlib.util import find_spec
    return find_spec('PyQt6') is not None and find_spec('PyQt6.QtWebEngineWidgets') is not None


def maintenance():
    profile = current()
    if profile is None:
        raise ValueError('O quiosque não está configurado.')
    user = pwd.getpwnam(profile['user'])
    if os.environ.get('PKEXEC_UID') != str(user.pw_uid):
        raise ValueError('Entre na sessão dedicada do quiosque para solicitar manutenção.')
    import syslog
    syslog.openlog('linuxbr-kiosk')
    syslog.syslog(syslog.LOG_NOTICE, f'Saída autenticada para manutenção no quiosque {profile["user"]}')


def launch_session():
    profile = current()
    if profile is None or pwd.getpwuid(os.getuid()).pw_name != profile['user'] or os.getuid() == 0:
        raise ValueError('Selecione a conta dedicada configurada para o quiosque.')
    environment = {key: value for key, value in os.environ.items()
                   if key not in ('QTWEBENGINE_DISABLE_SANDBOX', 'QTWEBENGINE_CHROMIUM_FLAGS',
                                  'QT_QPA_PLATFORM_PLUGIN_PATH', 'XDG_DATA_HOME', 'XDG_CACHE_HOME', 'XDG_CONFIG_HOME',
                                  'DISPLAY', 'WAYLAND_DISPLAY', 'WLR_BACKENDS', 'WLR_RENDERER')}
    environment.update(QT_QPA_PLATFORM='wayland')
    command = ['/usr/bin/cage', '--', '/usr/bin/python3', str(Path(__file__).with_name('kiosk_session.py'))]
    os.execve(command[0], command, environment)


def main():
    parser = argparse.ArgumentParser(description='Administrar a sessão dedicada Linux BR Quiosque')
    parser.add_argument('action', choices=('apply', 'maintenance', 'session'))
    args = parser.parse_args()
    try:
        if args.action == 'session':
            launch_session()
        elif os.geteuid() != 0:
            raise ValueError('Autenticação administrativa necessária.')
        elif args.action == 'maintenance':
            maintenance()
        else:
            incoming = sys.stdin.buffer.read(16385)
            if len(incoming) > 16384:
                raise ValueError('Configuração extensa demais.')
            change(json.loads(incoming))
            print('Configuração do quiosque salva para a próxima inicialização do SDDM.')
    except (OSError, ValueError, KeyError, TypeError, configparser.Error, subprocess.TimeoutExpired) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
