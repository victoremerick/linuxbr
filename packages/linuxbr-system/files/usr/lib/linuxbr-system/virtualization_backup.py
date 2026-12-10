"""Schedule verified cold copies of libvirt guests with explicit consistency levels."""

import argparse
import base64
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import time
from uuid import UUID, uuid4

from administration_backend import create_task
from store_sources import atomic_write
from virtualization_backend import Manager, checked_uri
from virtualization_guest_access import agent


MODES = {'stopped', 'graceful', 'application'}
FOLDER_ID = re.compile(r'(?:uuid:[A-Fa-f0-9-]{4,80}|device:[0-9]{1,32})')
HOOKS = {'prepare': '/usr/local/lib/linuxbr/vm-backup-prepare', 'resume': '/usr/local/lib/linuxbr/vm-backup-resume'}


def destination_identity(path):
    if path.is_symlink() or not path.is_dir() or not path.is_absolute():
        raise ValueError('Selecione uma pasta de destino existente e sem links.')
    process = subprocess.run(['/usr/bin/findmnt', '--noheadings', '--output', 'UUID', '--target', str(path)],
                             text=True, capture_output=True, check=False, timeout=5)
    value = process.stdout.strip()
    if process.returncode == 0 and re.fullmatch(r'[A-Fa-f0-9-]{4,80}', value):
        return 'uuid:' + value.lower()
    return 'device:' + str(path.stat().st_dev)


def validated_request(uri, identifier, directory, identity, mode):
    uri = checked_uri(uri)
    if uri == 'test:///default' or mode not in MODES or not FOLDER_ID.fullmatch(identity):
        raise ValueError('Origem, modo ou destino de backup inválido.')
    identifier = str(UUID(identifier))
    path = Path(directory)
    if destination_identity(path) != identity:
        raise ValueError('O volume de destino mudou. Monte novamente o armazenamento selecionado para o backup.')
    return uri, identifier, path, mode


def schedule(uri, identifier, directory, mode, calendar):
    if os.geteuid() == 0:
        raise ValueError('Agende o backup na conta de uso autorizada a administrar o hospedeiro.')
    path = Path(directory).resolve(strict=True)
    identity = destination_identity(path)
    validated_request(uri, identifier, str(path), identity, mode)
    argv = ['/usr/bin/python3', str(Path(__file__).resolve()), uri, identifier, str(path), identity, mode]
    return create_task('user', 'Backup de VM · ' + identifier, argv, calendar)


@contextmanager
def copy_lock(uri, identifier):
    state = Path(os.environ.get('XDG_STATE_HOME') or Path.home() / '.local/state')
    folder = state / 'linuxbr/virtualization-backup'
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    identity = hashlib.sha256(f'{uri}|{identifier}'.encode()).hexdigest()
    descriptor = os.open(folder / (identity + '.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('Já existe um backup desta VM em andamento nesta conta.') from None
        yield
    finally:
        os.close(descriptor)


def guest_hook(domain, operation, identifier):
    started = agent(domain, 'guest-exec', {'path': HOOKS[operation], 'arg': [identifier], 'capture-output': True})
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        result = agent(domain, 'guest-exec-status', {'pid': started['pid']})
        if result.get('exited'):
            value = result.get('out-data', '')
            if not isinstance(value, str) or len(value) > 2048 or result.get('exitcode'):
                raise ValueError('O programa de consistência do convidado não confirmou a operação.')
            output = base64.b64decode(value, validate=True).strip()
            expected = f'LINUXBR-BACKUP-{operation.upper()} {identifier}'.encode('ascii')
            if output != expected:
                raise ValueError('O recibo de consistência do convidado não corresponde a esta execução.')
            return
        time.sleep(0.5)
    raise ValueError('O programa de consistência do convidado não respondeu a tempo.')


def graceful_shutdown(domain, require_agent):
    try:
        agent(domain, 'guest-ping')
        available = True
    except Exception:
        available = False
    if require_agent and not available:
        raise ValueError('A consistência de aplicação exige o agente QEMU em execução no convidado.')
    if available:
        import libvirt
        domain.shutdownFlags(libvirt.VIR_DOMAIN_SHUTDOWN_GUEST_AGENT)
        return 'guest-agent'
    domain.shutdown()
    return 'acpi'


def wait_off(domain):
    deadline = time.monotonic() + 300
    while domain.isActive() and time.monotonic() < deadline:
        time.sleep(1)
    if domain.isActive():
        raise ValueError('O convidado não concluiu o desligamento solicitado no prazo.')


def resume_guest(domain, identifier):
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        try:
            agent(domain, 'guest-ping')
        except Exception:
            time.sleep(1)
        else:
            guest_hook(domain, 'resume', identifier)
            return
    raise ValueError('O agente não respondeu após iniciar a VM. Confira o serviço da aplicação.')


def backup(manager, identifier, path, mode, identity):
    if mode not in MODES:
        raise ValueError('Modo de consistência inválido.')
    domain = manager.domain(identifier)
    if domain.hasManagedSaveImage(0) or manager.pending_restore(identifier):
        raise ValueError('A VM tem estado salvo ou restauração pendente. Resolva o estado antes da cópia.')
    instance = uuid4().hex
    active = bool(domain.isActive())
    if active and mode == 'stopped':
        raise ValueError('Backup adiado porque a VM ainda está em execução.')
    if not active and mode == 'application':
        raise ValueError('Backup adiado porque a aplicação precisa confirmar a preparação no convidado em execução.')
    requested = False
    prepared = False
    receipt = None
    copy = None
    primary_error = None
    try:
        if active and mode == 'application':
            prepared = True
            guest_hook(domain, 'prepare', instance)
        method = graceful_shutdown(domain, mode == 'application') if active else 'already-stopped'
        if active:
            requested = True
            wait_off(domain)
        if destination_identity(path) != identity:
            raise ValueError('O volume de destino mudou durante a preparação do backup.')
        stamp = datetime.now(timezone.utc)
        copy = path / (f'{identifier}-{stamp:%Y%m%dT%H%M%SZ}-{instance[:8]}')
        manager.export_bundle(identifier, str(copy))
        receipt = {'vm': identifier, 'name': domain.name(), 'time': stamp.isoformat(), 'id': instance,
                   'consistency': 'application-hook' if mode == 'application' else 'cold-disk', 'shutdown': method,
                   'restored_running_state': None}
    except BaseException as error:
        primary_error = error

    resumed = None
    if requested or prepared:
        try:
            if requested and not domain.isActive():
                manager.action(identifier, 'start')
            if prepared and domain.isActive():
                resume_guest(domain, instance)
            resumed = bool(domain.isActive()) if requested else None
        except Exception as error:
            resumed = False
            detail = 'Confira o retorno da VM e a liberação pelo programa da aplicação. ' + str(error)
            primary_error = RuntimeError(f'{primary_error} {detail}' if primary_error else detail)

    if receipt is not None:
        receipt['restored_running_state'] = resumed
        if primary_error:
            receipt['resume_error'] = str(primary_error)
        atomic_write(copy / 'consistency.json', json.dumps(receipt, ensure_ascii=False, indent=2).encode(), 0o600)
    if primary_error:
        raise primary_error
    return {'path': str(copy), 'receipt': receipt}


def execute(uri, identifier, directory, identity, mode):
    uri, identifier, path, mode = validated_request(uri, identifier, directory, identity, mode)
    with copy_lock(uri, identifier):
        manager = Manager(uri)
        try:
            return backup(manager, identifier, path, mode, identity)
        finally:
            manager.close()


def main():
    parser = argparse.ArgumentParser(description='Executar uma tarefa de backup de máquina virtual')
    for name in ('uri', 'identifier', 'directory', 'identity', 'mode'):
        parser.add_argument(name)
    args = parser.parse_args()
    try:
        result = execute(args.uri, args.identifier, args.directory, args.identity, args.mode)
    except Exception as error:
        parser.exit(1, f'Backup não concluído. {error}\n')
    consistency = ('Aplicação confirmada pelo programa do convidado' if result['receipt']['consistency'] == 'application-hook'
                   else 'Discos com convidado desligado')
    print(f"Cópia concluída e conferida · {consistency}\n{result['path']}")


if __name__ == '__main__':
    main()
