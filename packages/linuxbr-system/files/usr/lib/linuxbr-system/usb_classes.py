#!/usr/bin/python3
"""Review and trial a USBGuard policy by USB interface class."""

import argparse
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import stat
import subprocess
import sys

from organization_enrollment import write
from update_waves import trusted_file


USB = '/usr/bin/usbguard'
PARSER = '/usr/bin/usbguard-rule-parser'
DAEMON = '/usr/sbin/usbguard-daemon'
SYSTEMCTL = '/usr/bin/systemctl'
RUNTIME = Path('/run/linuxbr-usb-classes')
PERSISTENT = Path('/var/lib/linuxbr-usb-classes')
TRIAL = RUNTIME / 'trial.json'
SAVED = PERSISTENT / 'policy.json'
TRIAL_DROPIN = Path('/run/systemd/system/usbguard.service.d/90-linuxbr-trial.conf')
PERMANENT_DROPIN = Path('/etc/systemd/system/usbguard.service.d/80-linuxbr-classes.conf')
PERMANENT_CONFIG = Path('/etc/usbguard/linuxbr-classes.conf')
PERMANENT_RULES = Path('/etc/usbguard/linuxbr-classes.rules')
ALLOWED = {
    'storage': ('Armazenamento', ('08',)),
    'scanning': ('Câmeras e scanners', ('06', '0e')),
    'network': ('Adaptadores de rede', ('02', '0a', 'e0')),
    'sound': ('Dispositivos de áudio', ('01',)),
    'printing': ('Impressoras', ('07',)),
    'smart-card': ('Leitores de cartão inteligente', ('0b',)),
    'vendor': ('Interfaces específicas do fabricante', ('ff',)),
}
HASH = re.compile(r'[A-Za-z0-9+/]{43}=')
UID = re.compile(r'[0-9]{1,10}')
TOKEN = re.compile(r'[a-f0-9]{32}')
SHA256 = re.compile(r'[a-f0-9]{64}')
BUSPORT = re.compile(r'(?:usb)?[0-9]+(?:-[0-9]+(?:\.[0-9]+)*)?')
DEVICE_ID = re.compile(r'[a-fA-F0-9]{4}:[a-fA-F0-9]{4}')
INTERFACE = re.compile(r'[a-fA-F0-9]{2}:[a-fA-F0-9]{2}:[a-fA-F0-9]{2}')
ENV = {'LC_ALL': 'C', 'PATH': '/usr/sbin:/usr/bin:/sbin:/bin'}
TRIAL_SECONDS = 90


def run(*arguments, check=True, timeout=20):
    result = subprocess.run(arguments, capture_output=True, stdin=subprocess.DEVNULL, env=ENV,
                            text=True, errors='replace', check=False, timeout=timeout)
    if check and result.returncode:
        raise ValueError(result.stderr.strip() or result.stdout.strip() or 'O USBGuard recusou a operação.')
    return result


def secure(directory, mode=0o700):
    directory.mkdir(mode=mode, exist_ok=True, parents=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
        raise ValueError('Os arquivos USB precisam estar protegidos pela administração.')


def state(path):
    try:
        return json.loads(trusted_file(path, private=True))
    except FileNotFoundError:
        return None


def store(path, value):
    write(path, json.dumps(value, ensure_ascii=False).encode(), 0o600)


def decode_inventory(output):
    devices = []
    for line in output.splitlines():
        source = re.match(r'^([1-9][0-9]*):\s+', line)
        uid = int(source[1]) if source else None
        fields = shlex.split(line[source.end():] if source else line)
        if len(fields) < 3 or fields[0] not in ('allow', 'block', 'reject') or fields[1] != 'id':
            continue
        identity = fields[2].lower()
        if not DEVICE_ID.fullmatch(identity):
            continue
        # USBGuard emits each scalar attribute as a complete token pair.
        attributes, index = {}, 3
        while index < len(fields):
            label = fields[index]
            index += 1
            if index == len(fields):
                break
            if label == 'with-interface':
                if fields[index] == '{':
                    end = fields.index('}', index + 1)
                    interfaces = fields[index + 1:end]
                    index = end + 1
                else:
                    interfaces = [fields[index]]
                    index += 1
                attributes[label] = sorted({item.lower() for item in interfaces if INTERFACE.fullmatch(item)})
            else:
                attributes[label] = fields[index]
                index += 1
        digest = attributes.get('hash', '')
        if not HASH.fullmatch(digest):
            continue
        types = attributes.get('with-interface', [])
        access = any(item.startswith(('03:', '09:')) for item in types)
        port = attributes.get('via-port', '')
        authorized = fields[0] == 'allow'
        if uid is None and BUSPORT.fullmatch(port):
            try:
                authorized = (Path('/sys/bus/usb/devices') / port / 'authorized').read_text().strip() == '1'
            except OSError:
                pass
        token = hashlib.sha256(f'{identity} {digest}'.encode('ascii')).hexdigest()
        devices.append({'token': token, 'vendor_product': identity, 'hash': digest, 'number': uid,
                        'name': attributes.get('name', '')[:120], 'port': port, 'interfaces': types,
                        'access': access, 'authorized': authorized})
    if len(devices) > 200:
        raise ValueError('Há mais de 200 dispositivos USB presentes. Revise o inventário antes de configurar.')
    return devices


def inventory(active):
    show = [USB, 'list-devices'] if active else [USB, 'generate-policy', '--with-ports']
    return decode_inventory(run(*show).stdout)


def active_service():
    return run(SYSTEMCTL, 'is-active', '--quiet', 'usbguard.service', check=False).returncode == 0


def enabled_service():
    return run(SYSTEMCTL, 'is-enabled', '--quiet', 'usbguard.service', check=False).returncode == 0


def controller_defaults():
    defaults = {}
    for controller in Path('/sys/bus/usb/devices').glob('usb[0-9]*'):
        if not re.fullmatch(r'usb[0-9]+', controller.name):
            continue
        try:
            current = (controller / 'authorized_default').read_text().strip()
        except OSError:
            continue
        if current in ('0', '1', '2'):
            defaults[controller.name] = current
    return defaults


def restore_controllers(defaults):
    for name, setting in defaults.items():
        if not re.fullmatch(r'usb[0-9]+', name) or setting not in ('0', '1', '2'):
            raise ValueError('O estado anterior do controlador USB é inválido.')
        path = (Path('/sys/bus/usb/devices') / name / 'authorized_default').resolve()
        if not path.is_relative_to('/sys/devices') or path.name != 'authorized_default':
            continue
        try:
            descriptor = os.open(path, os.O_WRONLY | os.O_NOFOLLOW)
        except FileNotFoundError:
            continue
        with os.fdopen(descriptor, 'w', encoding='ascii') as output:
            output.write(setting + '\n')


def plan(data, devices):
    if not isinstance(data, dict):
        raise ValueError('Selecione as classes USB para revisar.')
    classes, extras, composite = data.get('classes'), data.get('exceptions'), data.get('mixed')
    if (not isinstance(classes, list) or len(classes) > len(ALLOWED) or
            any(not isinstance(item, str) or item not in ALLOWED for item in classes) or
            not isinstance(extras, list) or len(extras) > 100 or
            any(not isinstance(item, str) or not SHA256.fullmatch(item) for item in extras) or type(composite) is not bool):
        raise ValueError('Política de classes ou exceções inválida.')
    available = {device['token']: device for device in devices}
    if not set(extras) <= available.keys():
        raise ValueError('Reconecte os dispositivos das exceções e atualize o inventário.')
    identifiers = sorted(set(extras) | {device['token'] for device in devices if device['access'] and device['authorized']})
    exceptions = [available[item] for item in identifiers]
    for device in exceptions:
        if not DEVICE_ID.fullmatch(device['vendor_product']) or not HASH.fullmatch(device['hash']):
            raise ValueError('Identificação de periférico fora do formato seguro.')
    lines = [f'allow id {item["vendor_product"]} hash "{item["hash"]}"' for item in exceptions]
    if composite:
        lines += ['block with-interface all-of { 08:*:* 03:*:* }',
                  'block with-interface all-of { 08:*:* 02:*:* }',
                  'block with-interface all-of { 08:*:* e0:*:* }']
    selected = sorted({value for label in classes for value in ALLOWED[label][1]})
    if selected:
        lines.append('block with-interface one-of { ' + ' '.join(value + ':*:*' for value in selected) + ' }')
    lines.append('allow')
    rules = '\n'.join(lines) + '\n'
    policy = {'classes': sorted(set(classes)), 'exceptions': sorted(set(extras)), 'mixed': composite}
    snapshot = sorted((item['token'], item['port'], item['authorized']) for item in devices)
    digest = hashlib.sha256(json.dumps([policy, rules, snapshot], sort_keys=True).encode()).hexdigest()
    return {'token': digest, 'policy': policy, 'rules': rules, 'protected': identifiers,
            'previous_devices': {item['token']: item['authorized'] for item in devices}}


def valid_rules(lines):
    path = RUNTIME / '.rules-check'
    try:
        write(path, lines.encode('ascii'), 0o600)
        run(PARSER, '-f', str(path))
    finally:
        path.unlink(missing_ok=True)


def daemon_config(rulefile, acl, rollback):
    return f"""RuleFile={rulefile}
ImplicitPolicyTarget=allow
PresentDevicePolicy=apply-policy
PresentControllerPolicy=keep
InsertedDevicePolicy=apply-policy
AuthorizedDefault=none
RestoreControllerDeviceState={'true' if rollback else 'false'}
DeviceManagerBackend=uevent
IPCAllowedUsers=root
IPCAllowedGroups=root
IPCAccessControlFiles={acl}
AuditBackend=FileAudit
AuditFilePath=/var/log/usbguard/usbguard-audit.log
HidePII=true
""".encode('ascii')


def unit_content(native_config):
    return f'[Service]\nExecStart=\nExecStart={DAEMON} -f -s -c {native_config}\n'.encode('ascii')


def system_unit(path, native_config):
    secure(path.parent, 0o755)
    write(path, unit_content(native_config), 0o644)
    run(SYSTEMCTL, 'daemon-reload')
    check = run(SYSTEMCTL, 'show', '--property=ExecStart', '--value', 'usbguard.service').stdout
    if f'-c {native_config} ' not in check:
        raise ValueError('Há outra configuração de inicialização do serviço USBGuard com prioridade maior.')
    run(SYSTEMCTL, 'restart', 'usbguard.service', timeout=20)
    if not active_service():
        raise ValueError('O USBGuard não confirmou a política em execução.')


def restore_devices(before):
    for device in inventory(True):
        old = before.get(device['token'])
        if old is None or old == device['authorized'] or device['number'] is None:
            continue
        run(USB, 'allow-device' if old else 'block-device', str(device['number']), check=False)


def revert(record):
    TRIAL_DROPIN.unlink(missing_ok=True)
    run(SYSTEMCTL, 'daemon-reload')
    if record['active']:
        run(SYSTEMCTL, 'restart', 'usbguard.service')
        restore_devices(record['previous_devices'])
    else:
        if active_service():
            restore_devices(record['previous_devices'])
        run(SYSTEMCTL, 'stop', 'usbguard.service')
        restore_controllers(record.get('controller_defaults', {}))
    TRIAL.unlink(missing_ok=True)


def trial(data):
    if state(TRIAL):
        raise ValueError('Confirme ou reverta o teste USB que já está em andamento.')
    active = active_service()
    proposal = plan(data, inventory(active))
    if data.get('confirm') != proposal['token']:
        raise ValueError('O inventário ou as regras mudaram. Atualize a prévia.')
    valid_rules(proposal['rules'])
    acl, rulefile, configuration = (RUNTIME / name for name in ('ipc', 'trial.rules', 'trial.conf'))
    secure(acl)
    write(rulefile, proposal['rules'].encode('ascii'), 0o600)
    write(configuration, daemon_config(rulefile, acl, rollback=True), 0o600)
    marker = secrets.token_hex(16)
    now = datetime.now(timezone.utc)
    journal = {**proposal, 'id': marker, 'active': active,
               'controller_defaults': controller_defaults(),
               'operator_uid': os.environ.get('PKEXEC_UID', '0'),
               'until': (now + timedelta(seconds=TRIAL_SECONDS)).isoformat()}
    store(TRIAL, journal)
    try:
        run('/usr/bin/systemd-run', '--quiet', '--unit=linuxbr-usb-revert-' + marker,
            f'--on-active={TRIAL_SECONDS}s', '--timer-property=AccuracySec=1s',
            str(Path(__file__)), 'expire', marker)
        system_unit(TRIAL_DROPIN, configuration)
    except (OSError, ValueError, subprocess.SubprocessError):
        revert(journal)
        raise
    return {'until': journal['until'], 'id': marker}


def restore_files(previous):
    for path, old in previous.items():
        if old is None:
            path.unlink(missing_ok=True)
        else:
            write(path, old, 0o644 if path == PERMANENT_DROPIN else 0o600)


def commit(marker):
    record = state(TRIAL)
    if (not record or record['id'] != marker or record['operator_uid'] != os.environ.get('PKEXEC_UID', '0') or
            datetime.now(timezone.utc) >= datetime.fromisoformat(record['until'])):
        raise ValueError('O prazo ou a identidade da confirmação do teste USB não corresponde.')
    backup = {}
    for path in (PERMANENT_DROPIN, PERMANENT_CONFIG, PERMANENT_RULES, SAVED):
        try:
            backup[path] = trusted_file(path, private=path != PERMANENT_DROPIN)
        except FileNotFoundError:
            backup[path] = None
    prior_enabled = enabled_service()
    initial = state(SAVED) or {'enabled_before': prior_enabled, 'active_before': record['active'],
                              'previous_devices': record['previous_devices'],
                              'controller_defaults': record['controller_defaults']}
    acl = PERSISTENT / 'ipc'
    secure(acl)
    try:
        write(PERMANENT_RULES, record['rules'].encode('ascii'), 0o600)
        write(PERMANENT_CONFIG, daemon_config(PERMANENT_RULES, acl, rollback=False), 0o600)
        TRIAL_DROPIN.unlink(missing_ok=True)
        system_unit(PERMANENT_DROPIN, PERMANENT_CONFIG)
        run(SYSTEMCTL, 'enable', 'usbguard.service')
        store(SAVED, {**initial, 'policy': record['policy'], 'rules': record['rules']})
    except (OSError, ValueError, subprocess.SubprocessError):
        restore_files(backup)
        if not prior_enabled:
            run(SYSTEMCTL, 'disable', 'usbguard.service', check=False)
        revert(record)
        raise
    TRIAL.unlink(missing_ok=True)


def disable():
    pending = state(TRIAL)
    if pending:
        revert(pending)
    saved = state(SAVED)
    if not saved:
        return
    installed = active_service()
    try:
        PERMANENT_DROPIN.unlink(missing_ok=True)
        run(SYSTEMCTL, 'daemon-reload')
        if saved['active_before']:
            run(SYSTEMCTL, 'restart', 'usbguard.service')
            if saved['previous_devices']:
                restore_devices(saved['previous_devices'])
        else:
            # Restore the prior USB authorization before returning to an inactive service.
            allowed_rulefile = RUNTIME / 'disabled.rules'
            allowed_config = RUNTIME / 'disabled.conf'
            acl = RUNTIME / 'ipc'
            secure(acl)
            write(allowed_rulefile, b'allow\n', 0o600)
            fallback = daemon_config(allowed_rulefile, acl, rollback=False).replace(b'AuthorizedDefault=none', b'AuthorizedDefault=all')
            write(allowed_config, fallback, 0o600)
            try:
                system_unit(TRIAL_DROPIN, allowed_config)
                restore_devices(saved['previous_devices'])
            finally:
                TRIAL_DROPIN.unlink(missing_ok=True)
                run(SYSTEMCTL, 'daemon-reload')
            run(SYSTEMCTL, 'stop', 'usbguard.service')
            restore_controllers(saved.get('controller_defaults', {}))
        if not saved['enabled_before']:
            run(SYSTEMCTL, 'disable', 'usbguard.service')
    except (OSError, ValueError, subprocess.SubprocessError):
        if installed:
            system_unit(PERMANENT_DROPIN, PERMANENT_CONFIG)
        else:
            secure(PERMANENT_DROPIN.parent, 0o755)
            write(PERMANENT_DROPIN, unit_content(PERMANENT_CONFIG), 0o644)
            run(SYSTEMCTL, 'daemon-reload')
        raise
    SAVED.unlink(missing_ok=True)
    PERMANENT_RULES.unlink(missing_ok=True)
    PERMANENT_CONFIG.unlink(missing_ok=True)


def operate(action, data, marker):
    if not all(Path(path).is_file() for path in (USB, DAEMON, PARSER)):
        raise ValueError('Instale o pacote opcional usbguard pela Loja para controlar os periféricos.')
    for location in (RUNTIME, PERSISTENT):
        secure(location)
    descriptor = os.open(RUNTIME / '.lock', os.O_RDWR | os.O_NOFOLLOW | os.O_CREAT | os.O_CLOEXEC, 0o600)
    try:
        # An expiration must run after a simultaneous confirmation or rollback completes.
        fcntl.flock(descriptor, fcntl.LOCK_EX if action == 'expire' else fcntl.LOCK_EX | fcntl.LOCK_NB)
        if action == 'status':
            pending = state(TRIAL)
            visible = {'until': pending['until']} if pending else None
            if pending and pending['operator_uid'] == os.environ.get('PKEXEC_UID', '0'):
                visible['id'] = pending['id']
            active = active_service()
            return {'devices': inventory(active), 'policy': (state(SAVED) or {}).get('policy'),
                    'enforced': active, 'trial': visible}
        if action == 'preview':
            proposal = plan(data, inventory(active_service()))
            valid_rules(proposal['rules'])
            return {key: proposal[key] for key in ('token', 'rules', 'protected')}
        if action == 'trial':
            return trial(data)
        if action == 'confirm':
            commit(marker)
        elif action == 'disable':
            disable()
        else:
            pending = state(TRIAL)
            if pending and (action == 'revert' or pending['id'] == marker):
                revert(pending)
        return {'ok': True}
    except BlockingIOError as error:
        raise ValueError('Já existe uma alteração nas regras USB em andamento.') from error
    finally:
        os.close(descriptor)


def main():
    parser = argparse.ArgumentParser(description='Controlar classes de periféricos USB')
    parser.add_argument('action', choices=('status', 'preview', 'trial', 'confirm', 'expire', 'revert', 'disable'))
    parser.add_argument('marker', nargs='?')
    args = parser.parse_args()
    try:
        if os.geteuid() != 0 or Path('/run/live/medium').exists():
            raise ValueError('Use o Linux BR instalado para preparar uma política administrativa USB.')
        if args.action in ('confirm', 'expire') and not (args.marker and TOKEN.fullmatch(args.marker)):
            raise ValueError('Informe o identificador do teste USB.')
        if args.action == 'expire' and 'PKEXEC_UID' in os.environ:
            raise ValueError('A expiração é controlada pelo serviço local.')
        data = None
        if args.action in ('preview', 'trial'):
            raw = sys.stdin.buffer.read(16385)
            if len(raw) > 16384:
                raise ValueError('A prévia de regras USB excede o tamanho permitido.')
            data = json.loads(raw)
        print(json.dumps(operate(args.action, data, args.marker), ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
