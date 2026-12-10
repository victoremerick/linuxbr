"""Operations shared by the desktop and server virtualization managers."""

import argparse
from graphlib import CycleError, TopologicalSorter
import hashlib
import json
import os
from pathlib import Path
import re
import time
import uuid
import xml.etree.ElementTree as ET


DISK_LIMITS = {
    'read_iops_sec': 'Operações de leitura por segundo',
    'write_iops_sec': 'Operações de gravação por segundo',
    'read_bytes_sec': 'Bytes lidos por segundo',
    'write_bytes_sec': 'Bytes gravados por segundo',
}
IO_TUNE_MAX = 10 ** 15


def managed_disk(root, target):
    disks = [disk for disk in root.findall("devices/disk[@device='disk']")
             if disk.find('target') is not None and disk.find('target').get('dev') == target]
    if len(disks) != 1:
        raise ValueError('O disco selecionado já não consta desta configuração.')
    return disks[0]


def disk_limit_values(disk):
    tune = disk.find('iotune')
    configured = {key: tune.findtext(key, '0') if tune is not None else '0'
                  for key in DISK_LIMITS}
    advanced = tune is not None and any(node.tag not in DISK_LIMITS for node in tune)
    return configured, advanced


def disk_limits(manager, identifier, target):
    domain = manager.domain(identifier)
    disk = managed_disk(ET.fromstring(manager.xml(identifier)), target)
    configured, advanced = disk_limit_values(disk)
    active = bool(domain.isActive())
    effective = None
    rates = {}
    if active:
        import libvirt
        try:
            values = domain.blockIoTune(target, libvirt.VIR_DOMAIN_AFFECT_LIVE)
            effective = values if isinstance(values, dict) else None
        except libvirt.libvirtError:
            pass
        if effective:
            try:
                started = time.monotonic()
                first = domain.blockStats(target)
                time.sleep(1)
                second = domain.blockStats(target)
                rates = io_rates(first, second, time.monotonic() - started)
            except libvirt.libvirtError:
                pass
    return dict(configured=configured, advanced=advanced, active=active, effective=effective,
                rates=rates, source=ET.tostring(disk, encoding='unicode'))


def io_rates(first, second, elapsed):
    keys = ('read_iops_sec', 'read_bytes_sec', 'write_iops_sec', 'write_bytes_sec')
    if elapsed <= 0:
        return {}
    return {key: (after - before) / elapsed for key, before, after in zip(keys, first, second)
            if type(before) is int and type(after) is int and 0 <= before <= after}


def set_disk_limits(manager, identifier, target, source, values):
    if values.keys() != DISK_LIMITS.keys():
        raise ValueError('Informe os quatro limites deste disco.')
    limits = {}
    for key, value in values.items():
        if not isinstance(value, str) or not re.fullmatch(r'[0-9]{1,16}', value):
            raise ValueError(f'{DISK_LIMITS[key]} deve ser um número inteiro. Use 0 para retirar o limite.')
        limits[key] = int(value)
        if limits[key] > IO_TUNE_MAX:
            raise ValueError(f'{DISK_LIMITS[key]} excede o máximo deste painel.')
    manager.editable(identifier)
    root = ET.fromstring(manager.xml(identifier))
    disk = managed_disk(root, target)
    if ET.tostring(disk, encoding='unicode') != source:
        raise ValueError('O disco foi alterado. Abra o editor novamente para conferir a configuração atual.')
    if disk_limit_values(disk)[1]:
        raise ValueError('Este disco usa limites avançados ou em grupo. Use o editor avançado para preservá-los.')
    tune = disk.find('iotune')
    if tune is not None:
        disk.remove(tune)
    if any(limits.values()):
        tune = ET.SubElement(disk, 'iotune')
        for key, limit in limits.items():
            if limit:
                ET.SubElement(tune, key).text = str(limit)
    manager.replace_xml(identifier, ET.tostring(root, encoding='unicode'))


def order_sequence(steps):
    if not isinstance(steps, dict) or not 1 <= len(steps) <= 32:
        raise ValueError('Selecione de uma a 32 VMs na sequência de inicialização.')
    graph = {}
    for identifier, value in steps.items():
        try:
            if not isinstance(identifier, str) or str(uuid.UUID(identifier)) != identifier:
                raise ValueError
        except ValueError:
            raise ValueError('A sequência tem um identificador de VM inválido.') from None
        if (not isinstance(value, dict) or value.keys() != {'requires', 'probe', 'timeout'} or
                value['probe'] not in ('agent', 'running') or type(value['timeout']) is not int or
                not 5 <= value['timeout'] <= 900):
            raise ValueError('Escolha o sinal de prontidão e um prazo de 5 a 900 segundos por VM.')
        needs = value['requires']
        if (not isinstance(needs, list) or any(not isinstance(item, str) or item not in steps for item in needs) or
                len(set(needs)) != len(needs)):
            raise ValueError('As dependências precisam estar na mesma sequência, sem repetições.')
        graph[identifier] = needs
    try:
        return list(TopologicalSorter(graph).static_order())
    except CycleError:
        raise ValueError('Há um ciclo de dependências. Uma VM depende da própria inicialização.') from None


def sequence_file(uri):
    from virtualization_backend import checked_uri

    identity = hashlib.sha256(checked_uri(uri).encode()).hexdigest()
    home = Path(os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config')
    return home / 'linuxbr/virtualization-startup' / (identity + '.json')


def read_sequence(uri):
    path = sequence_file(uri)
    if path.is_symlink():
        raise ValueError('A sequência salva não pode ser um link.')
    try:
        with path.open('rb') as stream:
            raw = stream.read(65537)
    except FileNotFoundError:
        return {}
    if len(raw) > 65536:
        raise ValueError('A sequência salva excede o tamanho aceito.')
    result = json.loads(raw)
    order_sequence(result)
    return result


def save_sequence(uri, steps):
    from store_sources import atomic_write

    path = sequence_file(uri)
    if steps:
        order_sequence(steps)
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        atomic_write(path, json.dumps(steps, indent=2).encode(), 0o600)
    else:
        path.unlink(missing_ok=True)


def wait_ready(domain, probe, seconds, cancelled):
    from virtualization_guest_access import agent

    end = time.monotonic() + seconds
    while not cancelled() and time.monotonic() < end:
        state, _ = domain.state(0)
        if state == 5:
            return 'A VM desligou antes de responder.'
        if state == 1:
            if probe == 'running':
                return None
            try:
                agent(domain, 'guest-ping')
                return None
            except Exception:
                pass
        time.sleep(0.6)
    return ('Sequência interrompida durante a espera.' if cancelled() else
            'O agente QEMU não respondeu no prazo.' if probe == 'agent' else 'A VM não ficou em execução no prazo.')


def startup_sequence(manager, steps):
    order = order_sequence(steps)
    inventory = {row['id']: row for row in manager.domains()}
    if any(identifier not in inventory for identifier in order):
        raise ValueError('Uma VM da sequência não existe neste hospedeiro. Revise a configuração.')
    for identifier in order:
        if inventory[identifier]['autostart'] and steps[identifier]['requires']:
            raise ValueError(f"Desative o início automático de {inventory[identifier]['name']} para respeitar as dependências.")
    outcomes = {}
    progress = getattr(manager, 'progress', lambda _: None)
    cancelled = getattr(manager, 'cancelled', lambda: False)
    for index, identifier in enumerate(order):
        name = inventory[identifier]['name']
        rule = steps[identifier]
        blocked = [inventory[required]['name'] for required in rule['requires'] if not outcomes[required]['ready']]
        if cancelled():
            detail = 'Etapa cancelada antes de iniciar.'
        elif blocked:
            detail = 'Aguardando prontidão de ' + ', '.join(blocked) + '.'
        else:
            try:
                domain = manager.domain(identifier)
                if not domain.isActive():
                    manager.action(identifier, 'start')
                detail = wait_ready(domain, rule['probe'], rule['timeout'], cancelled)
            except Exception as error:
                detail = str(error) or 'Não foi possível iniciar o convidado.'
        outcomes[identifier] = {'name': name, 'ready': detail is None, 'detail': detail or 'Pronta.'}
        progress(round(100 * (index + 1) / len(order)))
    return list(outcomes.values())


def main():
    from virtualization_backend import Manager

    parser = argparse.ArgumentParser(description='Executar a sequência de partida de VMs deste usuário')
    parser.add_argument('--host', default='qemu:///system')
    args = parser.parse_args()
    try:
        steps = read_sequence(args.host)
        if not steps:
            raise ValueError('Salve a sequência no gerenciador de máquinas virtuais primeiro.')
        manager = Manager(args.host)
        try:
            result = startup_sequence(manager, steps)
        finally:
            manager.close()
    except (OSError, ValueError, RuntimeError) as error:
        parser.exit(1, str(error) + '\n')
    for item in result:
        print(f"{item['name']} · {item['detail']}")
    return 0 if all(item['ready'] for item in result) else 1


if __name__ == '__main__':
    raise SystemExit(main())
