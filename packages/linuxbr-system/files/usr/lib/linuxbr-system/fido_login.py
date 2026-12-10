#!/usr/bin/python3
"""Enable FIDO2 PIN sign-in for a local desktop account after a recovery test."""

import argparse
import configparser
from datetime import datetime, timezone
import fcntl
import grp
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import syslog

from organization_enrollment import write
from update_waves import trusted_file


DIRECTORY = Path('/etc/linuxbr/fido2')
KEYS = DIRECTORY / 'keys'
REVIEW = DIRECTORY / 'review.keys'
CONFIG = DIRECTORY / 'pam-u2f.conf'
REGISTRY = DIRECTORY / 'accounts.json'
PAM = Path('/etc/pam.d/sddm')
CHECK_SERVICE = 'linuxbr-fido2-check'
CHECK = PAM.with_name(CHECK_SERVICE)
GROUP = 'linuxbr-fido-login'
ACCOUNT = re.compile(r'[a-zA-Z_][a-zA-Z0-9_-]{0,31}')
MATERIAL = re.compile(r'[A-Za-z0-9+/_=-]{16,2048}')
MACHINE_ID = re.compile(r'[a-f0-9]{32}')
BASELINE = '@include common-auth'
BEGIN = '# BEGIN Linux BR FIDO2'
END = '# END Linux BR FIDO2'
MANAGED = re.compile(re.escape(BEGIN) + r'\n.*?\n' + re.escape(END), re.S)
ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C.UTF-8'}


def supported():
    return (all(Path(name).is_file() for name in ('/usr/bin/pamu2fcfg', '/usr/bin/pamtester', '/usr/bin/sddm')) and
            any(Path('/usr/lib').glob('*/security/pam_u2f.so')))


def secure_directory():
    DIRECTORY.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = DIRECTORY.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise ValueError('A pasta de credenciais FIDO2 precisa ficar sob controle administrativo.')


def account_for(selected):
    if selected:
        if not ACCOUNT.fullmatch(selected):
            raise ValueError('Selecione uma conta local válida.')
        return pwd.getpwnam(selected)
    uid = os.environ.get('PKEXEC_UID', '')
    if not re.fullmatch(r'[1-9][0-9]{0,9}', uid):
        raise ValueError('Abra esta opção dentro da sessão da conta local ou informe --account pelo console administrativo.')
    return pwd.getpwuid(int(uid))


def local_account(account):
    name = account.pw_name
    with open('/etc/passwd', encoding='utf-8') as rows:
        local = any(row.split(':', 1)[0] == name for row in rows)
    if (not local or not ACCOUNT.fullmatch(name) or account.pw_uid < 1000 or account.pw_uid == 65534 or
            account.pw_shell.endswith(('/nologin', '/false'))):
        raise ValueError('A chave de entrada requer uma conta local com acesso ao console de recuperação.')


def load_registry():
    try:
        result = json.loads(trusted_file(REGISTRY, private=True))
    except FileNotFoundError:
        return {}
    if not isinstance(result, dict) or len(result) > 100:
        raise ValueError('O cadastro de chaves físicas está inválido.')
    for name, row in result.items():
        if (not ACCOUNT.fullmatch(name) or not isinstance(row, dict) or
                type(row.get('uid')) is not int or not isinstance(row.get('keys'), list) or
                not 1 <= len(row['keys']) <= 3):
            raise ValueError('O cadastro de chaves físicas está inválido.')
        for key in row['keys']:
            checked_mapping(name, name + ':' + key)
    return result


def checked_mapping(name, value):
    if not isinstance(value, str) or len(value) > 5130:
        raise ValueError('A chave não retornou um identificador público válido.')
    source = value.strip().splitlines()
    if len(source) != 1 or not source[0].startswith(name + ':'):
        raise ValueError('O registro da chave refere-se a outra conta.')
    result = source[0][len(name) + 1:]
    fields = result.split(',')
    if (len(fields) != 4 or not all(MATERIAL.fullmatch(field) for field in fields[:2]) or
            fields[2] not in ('es256', 'eddsa', 'rs256') or fields[3] not in ('+presence+pin', '+pin+presence')):
        raise ValueError('Escolha uma chave FIDO2 que aceite PIN e presença física.')
    return result


def origin():
    identifier = trusted_file(Path('/etc/machine-id')).decode('ascii').strip()
    if not MACHINE_ID.fullmatch(identifier) or not int(identifier, 16):
        raise ValueError('Este computador ainda não tem um identificador de máquina válido.')
    return 'pam://linuxbr-' + identifier


def authentication(keyfile, service_origin):
    return (f'auth required pam_u2f.so conf={CONFIG} authfile={keyfile} origin={service_origin} appid={service_origin} '
            'pinverification=1 userpresence=1 userverification=0')


def pam_block(service_origin):
    return '\n'.join((
        BEGIN,
        f'auth [success=1 default=ignore] pam_succeed_if.so quiet user ingroup {GROUP}',
        'auth substack common-auth',
        f'auth [success=1 default=ignore] pam_succeed_if.so quiet user notingroup {GROUP}',
        authentication(KEYS, service_origin),
        END,
    ))


def patch_pam(text, service_origin, enabled):
    matching = list(MANAGED.finditer(text))
    if matching:
        if len(matching) != 1 or matching[0].group() != pam_block(service_origin):
            raise ValueError('A integração FIDO2 do SDDM foi alterada. Revise a configuração PAM antes de continuar.')
        return text if enabled else MANAGED.sub(BASELINE, text)
    if BEGIN in text or END in text or not re.search(r'(?m)^\s*@include\s+common-auth\s*$', text):
        raise ValueError('O SDDM usa uma configuração PAM personalizada que precisa ser revisada pelo administrador.')
    lines = text.splitlines(keepends=True)
    indexes = [index for index, line in enumerate(lines) if line.strip() == BASELINE]
    if len(indexes) != 1:
        raise ValueError('Não foi possível identificar a etapa de senha existente do SDDM.')
    if enabled:
        index = indexes[0]
        lines[index] = pam_block(service_origin) + '\n'
    return ''.join(lines)


def from_registry(rows):
    values = ''.join(f'{name}:{":".join(row["keys"])}\n' for name, row in sorted(rows.items()))
    return values.encode('ascii')


def store(rows):
    write(KEYS, from_registry(rows), 0o600)
    write(REGISTRY, json.dumps(rows, ensure_ascii=True).encode('ascii'), 0o600)


def terminal(*command, capture=False, timeout=120):
    result = subprocess.run(command, stdout=subprocess.PIPE if capture else None,
                            check=False, env=ENV, timeout=timeout)
    if result.returncode:
        raise ValueError('A autenticação não foi concluída. Confira o terminal e tente novamente.')
    return result.stdout.decode('ascii') if capture else None


def group_members(rows):
    try:
        group = grp.getgrnam(GROUP)
    except KeyError:
        terminal('/usr/sbin/groupadd', '--system', GROUP, timeout=15)
        group = grp.getgrnam(GROUP)
    if set(group.gr_mem) - rows.keys():
        raise ValueError('O grupo de autenticação contém contas sem cadastro FIDO2. Peça uma revisão local.')
    with open('/etc/passwd', encoding='utf-8') as source:
        if any(line.split(':', 4)[3] == str(group.gr_gid) for line in source):
            raise ValueError('O grupo de autenticação precisa ser suplementar e exclusivo desta função.')
    return group.gr_mem


def autologin_account(name):
    config = configparser.RawConfigParser(strict=False)
    for path in [*sorted(Path('/usr/lib/sddm/sddm.conf.d').glob('*.conf')),
                 *sorted(Path('/etc/sddm.conf.d').glob('*.conf')), Path('/etc/sddm.conf')]:
        if path.exists():
            config.read_string(trusted_file(path).decode('utf-8'))
    return config.get('Autologin', 'User', fallback='').strip() == name


def recovery(account):
    print('Confirme a senha da conta local pelo mesmo serviço PAM usado no console de recuperação.', flush=True)
    unit = subprocess.run(['/usr/bin/systemctl', 'start', 'getty@tty3.service'], stdin=subprocess.DEVNULL,
                          env=ENV, timeout=15, check=False, capture_output=True)
    if unit.returncode:
        raise ValueError('A sessão de recuperação local em Ctrl+Alt+F3 não está disponível.')
    terminal('/usr/bin/pamtester', '-I', 'tty=tty3', 'login', account.pw_name, 'authenticate', 'acct_mgmt')


def verified_key(account, service_origin):
    print('Conecte uma chave FIDO2, digite o PIN quando solicitado e toque na chave para cadastrar.', flush=True)
    row = terminal('/usr/bin/pamu2fcfg', '--username', account.pw_name, '--origin', service_origin,
                   '--appid', service_origin, '--pin-verification', capture=True, timeout=120)
    value = checked_mapping(account.pw_name, row)
    write(REVIEW, row.encode('ascii'), 0o600)
    try:
        stage = authentication(REVIEW, service_origin) + ' cue\n@include common-account\n'
        write(CHECK, stage.encode('ascii'), 0o644)
        print('Confira a chave recém-cadastrada. Digite o PIN e toque nela novamente.', flush=True)
        terminal('/usr/bin/pamtester', CHECK_SERVICE, account.pw_name, 'authenticate', 'acct_mgmt')
    finally:
        REVIEW.unlink(missing_ok=True)
        CHECK.unlink(missing_ok=True)
    return value


def activate(account, rows, current_pam):
    if not supported():
        raise ValueError('Instale pela Loja libpam-u2f e pamu2fcfg para usar uma chave FIDO2.')
    if autologin_account(account.pw_name):
        raise ValueError('Desative o início de sessão automático desta conta antes de usar o PIN.')
    if not (os.isatty(sys.stdin.fileno()) and os.isatty(sys.stdout.fileno())):
        raise ValueError('Abra o cadastro em uma janela de terminal interativa para digitar os dados da chave.')
    name = account.pw_name
    previous = rows.get(name)
    if previous and previous['uid'] != account.pw_uid:
        raise ValueError('O cadastro anterior pertence a outro identificador local. Retire-o antes de continuar.')
    if previous and len(previous['keys']) >= 3:
        raise ValueError('A conta já tem três chaves. Retire o cadastro antes de começar uma nova lista.')
    service_origin = origin()
    revised = patch_pam(current_pam, service_origin, True)
    group_members(rows)
    write(CONFIG, b'# Linux BR FIDO2\n', 0o600)
    recovery(account)
    value = verified_key(account, service_origin)
    if trusted_file(PAM).decode('utf-8') != current_pam:
        raise ValueError('A configuração de entrada mudou durante o cadastro. Abra a revisão novamente.')
    keys = list(previous['keys']) if previous else []
    if value in keys:
        raise ValueError('Esta credencial já está cadastrada.')
    now = datetime.now(timezone.utc).isoformat()
    current = {**rows, name: {'uid': account.pw_uid, 'keys': [*keys, value], 'recovery_checked': now}}
    try:
        store(current)
        write(PAM, revised.encode(), 0o644)
        members = group_members(current)
        if name not in members:
            terminal('/usr/bin/gpasswd', '--add', name, GROUP, timeout=15)
    except (OSError, ValueError, subprocess.SubprocessError):
        if not previous:
            members = group_members(current)
            if name in members:
                terminal('/usr/bin/gpasswd', '--delete', name, GROUP, timeout=15)
        store(rows)
        write(PAM, current_pam.encode(), 0o644)
        raise
    syslog.openlog('linuxbr-fido-login')
    syslog.syslog(syslog.LOG_NOTICE, f'Chave física adicionada à conta {name} após teste de recuperação local')
    print('Chave confirmada. Na próxima tela de login, selecione a conta e digite o PIN no campo Senha. '
          'Toque na chave quando ela piscar. Se precisar, use Ctrl+Alt+F3 com a senha da conta para recuperar o acesso.',
          flush=True)


def deactivate(account, entries, current_pam):
    name = account.pw_name
    if name not in entries:
        return
    if name in group_members(entries):
        terminal('/usr/bin/gpasswd', '--delete', name, GROUP, timeout=15)
    remaining = {name: row for name, row in entries.items() if name != account.pw_name}
    store(remaining)
    if not remaining:
        write(PAM, patch_pam(current_pam, origin(), False).encode(), 0o644)
    syslog.openlog('linuxbr-fido-login')
    syslog.syslog(syslog.LOG_NOTICE, f'Entrada por chave física removida da conta {name}')


def operate(action, account):
    local_account(account)
    if action == 'status':
        entry = load_registry().get(account.pw_name)
        try:
            group = grp.getgrnam(GROUP)
            pam = trusted_file(PAM).decode('utf-8')
            switched = account.pw_name in group.gr_mem and BEGIN in pam and END in pam
        except (KeyError, FileNotFoundError):
            switched = False
        switched = switched and bool(entry and entry['uid'] == account.pw_uid)
        return {'account': account.pw_name, 'supported': supported(), 'active': switched,
                'keys': len(entry['keys']) if switched and entry else 0,
                'recovery_checked': entry.get('recovery_checked') if switched and entry else None}
    secure_directory()
    descriptor = os.open(DIRECTORY / '.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        rows = load_registry()
        content = trusted_file(PAM).decode('utf-8')
        if action == 'enroll':
            activate(account, rows, content)
        else:
            deactivate(account, rows, content)
        return {'ok': True}
    except BlockingIOError as error:
        raise ValueError('Já existe um cadastro de chave física em andamento.') from error
    finally:
        os.close(descriptor)


def main():
    parser = argparse.ArgumentParser(description='Entrada com chave física e PIN no Linux BR')
    parser.add_argument('action', choices=('status', 'enroll', 'remove'))
    parser.add_argument('--account')
    args = parser.parse_args()
    try:
        if os.geteuid() != 0 or Path('/run/live/medium').exists():
            raise ValueError('A configuração da chave exige acesso administrativo no Linux BR instalado.')
        if args.account and 'PKEXEC_UID' in os.environ:
            raise ValueError('Use a conta da sessão atual pelo assistente de configuração.')
        result = operate(args.action, account_for(args.account))
        if args.action != 'enroll':
            print(json.dumps(result, ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError, configparser.Error, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
