#!/usr/bin/python3
"""Inspect Pacemaker HA and move a VM only after a verified source stop."""

import argparse
from contextlib import contextmanager
from copy import deepcopy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import syslog
import tempfile
import time
import uuid
import xml.etree.ElementTree as ET


NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,100}')
RESOURCE = re.compile(r'[A-Za-z][A-Za-z0-9_.-]{0,70}')
HASH = re.compile(r'[a-f0-9]{64}')
ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C'}
PCS = '/usr/sbin/pcs'
VM_DIRECTORY = Path('/etc/pacemaker/linuxbr-vms')
DOMAIN_AGENT = Path('/usr/lib/ocf/resource.d/heartbeat/VirtualDomain')


def run(*arguments, timeout=20):
    if not Path(arguments[0]).is_file():
        raise ValueError('Instale os utilitários Pacemaker, pcs e o agente VirtualDomain neste nó do cluster.')
    result = subprocess.run(arguments, capture_output=True, check=False, timeout=timeout, env=ENV)
    if result.returncode:
        raise ValueError('O cluster recusou ' + ' '.join(arguments[1:4]) + '. Confira o serviço e os eventos do Pacemaker.')
    return result.stdout


def xml(data):
    if not data or len(data) > 8 * 1024 ** 2 or b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():
        raise ValueError('Estado XML inválido do Pacemaker.')
    return ET.fromstring(data)


def snapshot():
    cib = xml(run('/usr/sbin/cibadmin', '--query'))
    status = xml(run('/usr/sbin/crm_mon', '--one-shot', '--inactive', '--output-as=xml'))
    monitor = status if status.find('summary') is not None else status.find('crm_mon')
    if cib.tag != 'cib' or monitor is None:
        raise ValueError('O cluster não retornou um formato de estado reconhecido.')
    return cib, monitor


def basic_guard(cib, monitor):
    dc = monitor.find('summary/current_dc')
    if cib.get('have-quorum') != '1' or dc is None or dc.get('with_quorum') != 'true' or dc.get('present') != 'true':
        raise ValueError('O cluster não confirmou controlador ativo e quórum no CIB.')
    flags = {'stonith-enabled': 'true', 'fencing-enabled': 'true', 'startup-fencing': 'true',
             'no-quorum-policy': 'stop', 'maintenance-mode': 'false', 'stop-all-resources': 'false'}
    observed = {key: [] for key in flags}
    for entry in cib.findall('configuration/crm_config/cluster_property_set/nvpair'):
        name = entry.get('name')
        if name in observed:
            observed[name].append(entry.get('value'))
    for flag, expected in flags.items():
        if any(value != expected for value in observed[flag]):
            raise ValueError(f'O cluster precisa manter {flag}={expected} durante a transferência.')
    effective = monitor.find('summary/cluster_options')
    if effective is not None and any(effective.get(flag, expected) != expected for flag, expected in flags.items()):
        raise ValueError('O Pacemaker informou uma política efetiva incompatível com a transferência segura.')
    configured = {item.get('uname') for item in cib.findall('configuration/nodes/node')
                  if item.get('uname') and item.get('type', 'member') in ('normal', 'member')}
    if len(configured) < 3:
        raise ValueError('Este fluxo exige pelo menos três nós membros configurados no cluster.')
    fence_config = {item.get('id') for item in cib.findall("configuration/resources//primitive[@class='stonith']")}
    fencing = sorted({item.get('id') for item in monitor.findall('resources//resource')
                      if item.get('active') == 'true' and item.get('id') in fence_config
                      and item.get('failed', 'false') == 'false'})
    if not fencing:
        raise ValueError('O Pacemaker não informou nenhum dispositivo STONITH ativo.')
    eligible = []
    for node in monitor.findall('nodes/node'):
        name = node.get('name', '')
        if (name in configured and NAME.fullmatch(name) and node.get('online') == 'true'
                and node.get('type', 'member') in ('member', 'normal') and node.get('health', 'green') != 'red'
                and all(node.get(key, 'false') == 'false' for key in ('standby', 'maintenance', 'unclean', 'pending', 'shutdown'))):
            eligible.append(name)
    return {'nodes': sorted(set(eligible)), 'fencing': fencing, 'dc': dc.get('name')}


def configured_resource(cib, name):
    resources = {item.get('id'): item for item in cib.findall("configuration/resources/primitive[@type='VirtualDomain']")
                 if item.get('provider') == 'heartbeat' and item.get('class') == 'ocf'}
    if name not in resources:
        raise ValueError('Escolha um recurso VirtualDomain simples, sem agrupamento ou clonagem.')
    item = resources[name]
    settings = {}
    for entry in item.findall('meta_attributes/nvpair'):
        key, value = entry.get('name'), entry.get('value')
        if key in settings and settings[key] != value:
            raise ValueError('Há opções de alta disponibilidade conflitantes para o recurso.')
        settings[key] = value
    if settings.get('requires') != 'fencing' or settings.get('allow-migrate', 'false') != 'false':
        raise ValueError('Defina requires=fencing e allow-migrate=false no recurso VirtualDomain.')
    if settings.get('is-managed', 'true') != 'true' or settings.get('maintenance', 'false') != 'false':
        raise ValueError('Ative o gerenciamento normal do recurso pelo Pacemaker.')
    recurring = [op for op in item.findall('operations/op') if op.get('name') == 'monitor' and
                 op.get('enabled', 'true') == 'true' and op.get('interval', '0') not in ('0', '0s', '0ms')]
    if not recurring:
        raise ValueError('Configure monitoramento periódico para confirmar o estado da VM.')
    return item, settings


def digest(*values):
    return hashlib.sha256(json.dumps(values, sort_keys=True).encode()).hexdigest()


def config_identity(cib):
    return hashlib.sha256(ET.tostring(cib.find('configuration'))).hexdigest()


def fence_coverage(nodes, active):
    for node in nodes:
        output = xml(run('/usr/sbin/stonith_admin', '--list=' + node, '--timeout=8',
                         '--output-as=xml', timeout=12))
        identifiers = {(item.text or '').strip() for item in output.findall('.//list/item')}
        if not identifiers.intersection(active):
            raise ValueError(f'O Pacemaker não confirmou um dispositivo de isolamento ativo para {node}.')


def allowed_nodes(cib, resource):
    policy = cib.find(f"configuration/constraints/rsc_location[@id='{resource}-linuxbr-nodes']")
    if policy is None:
        return None
    rule = policy.find('rule')
    if (policy.get('rsc') != resource or rule is None or len(policy) != 1
            or rule.get('score') != '-INFINITY' or rule.get('boolean-op') != 'and'):
        raise ValueError('A política de destinos para esta máquina precisa ser revista no Pacemaker.')
    nodes = {entry.get('value') for entry in rule
             if entry.tag == 'expression' and entry.get('attribute') == '#uname'
             and entry.get('operation') == 'ne' and NAME.fullmatch(entry.get('value', ''))}
    if len(nodes) < 2 or len(nodes) != len(rule):
        raise ValueError('A política de destinos para esta máquina é inválida.')
    return nodes


def running_nodes(monitor, name):
    records = [item for item in monitor.findall('resources//resource') if item.get('id') == name]
    if len(records) != 1:
        raise ValueError('O Pacemaker não informou exatamente um estado para o recurso.')
    record = records[0]
    if (record.get('managed', 'true') != 'true' or record.get('orphaned', 'false') != 'false'
            or record.get('blocked', 'false') != 'false' or record.get('maintenance', 'false') != 'false'):
        raise ValueError('O estado atual do recurso impede a transferência.')
    nodes = [item.get('name') for item in record.findall('node') if item.get('name')]
    if record.get('active') != 'true':
        return []
    if len(nodes) != 1 or record.get('nodes_running_on', '1') != '1':
        raise ValueError('O cluster informou mais de uma execução ou localização desconhecida.')
    return nodes


def review(cib, monitor, resource):
    if not NAME.fullmatch(resource):
        raise ValueError('Identificador de recurso inválido.')
    state = basic_guard(cib, monitor)
    _, settings = configured_resource(cib, resource)
    locations = running_nodes(monitor, resource)
    allowed = allowed_nodes(cib, resource)
    if allowed is not None:
        state['nodes'] = sorted(allowed.intersection(state['nodes']))
    body = {'resource': resource, **state, 'active': locations, 'quorum': True,
            'registered_here': allowed is not None, 'disabled': settings.get('target-role') == 'Stopped'}
    body['token'] = digest(body, config_identity(cib))
    return body


def report(resource):
    return review(*snapshot(), resource)


def overview():
    cib, monitor = snapshot()
    state = basic_guard(cib, monitor)
    names = []
    for item in cib.findall("configuration/resources/primitive[@type='VirtualDomain']"):
        name = item.get('id', '')
        if NAME.fullmatch(name) and item.get('provider') == 'heartbeat' and item.get('class') == 'ocf':
            names.append(name)
    return dict(**state, resources=sorted(names))


def local_vm_config(resource):
    root = VM_DIRECTORY
    if root.resolve() != root or not root.is_dir():
        raise ValueError('Prepare /etc/pacemaker/linuxbr-vms como um diretório administrativo.')
    folder = root.stat()
    if folder.st_uid != 0 or folder.st_mode & 0o022:
        raise ValueError('Somente o administrador deve poder escrever no diretório de definições das VMs.')
    path = root / (resource + '.xml')
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK), 'rb') as source:
        info = os.fstat(source.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError('A definição da VM precisa ser um arquivo XML protegido do administrador.')
        raw = source.read(1024 * 1024 + 1)
    domain = xml(raw)
    if domain.tag != 'domain' or domain.get('type') not in ('kvm', 'qemu') or not domain.findtext('name'):
        raise ValueError('Informe uma definição de VM do libvirt para QEMU ou KVM.')
    instance = str(uuid.UUID(domain.findtext('uuid', '')))
    if domain.findall('devices/hostdev'):
        raise ValueError('Em alta disponibilidade, retire os dispositivos físicos exclusivos de um host.')
    return path, instance, hashlib.sha256(raw).hexdigest()


def registration(cib, monitor, resource, nodes):
    if not RESOURCE.fullmatch(resource):
        raise ValueError('Use um identificador de recurso que comece por letra.')
    if not DOMAIN_AGENT.is_file():
        raise ValueError('Instale o agente de recurso VirtualDomain neste nó.')
    state = basic_guard(cib, monitor)
    if any(not NAME.fullmatch(node) for node in nodes) or not 2 <= len(set(nodes)) == len(nodes) <= 16:
        raise ValueError('Escolha de dois a dezesseis nós distintos para hospedar a VM.')
    nodes = sorted(nodes)
    if not set(nodes).issubset(state['nodes']):
        raise ValueError('Escolha nós disponíveis que o cluster reconheça como membros.')
    if any(entry.get('id') == resource for entry in cib.find('configuration').iter()):
        raise ValueError('Já existe um objeto do Pacemaker com esse identificador.')
    path, instance, checksum = local_vm_config(resource)
    if any(item.get('value') == str(path) for item in cib.findall("configuration/resources//nvpair[@name='config']")):
        raise ValueError('Essa definição já pertence a outro recurso.')
    fence_coverage(nodes, state['fencing'])
    preview = dict(resource=resource, nodes=nodes, path=str(path), vm=instance, checksum=checksum,
                   quorum=True, disabled=True)
    return dict(preview, token=digest(preview, config_identity(cib)))


def add_values(element, kind, identity, values):
    section = ET.SubElement(element, kind, id=identity)
    for name, value in values.items():
        ET.SubElement(section, 'nvpair', id=f'{identity}-{name}', name=name, value=value)


def add_registration(cib, preview):
    resource = preview['resource']
    new = deepcopy(cib)
    resources = new.find('configuration/resources')
    constraints = new.find('configuration/constraints')
    if resources is None or constraints is None:
        raise ValueError('O CIB precisa incluir as seções de recursos e restrições.')
    item = ET.SubElement(resources, 'primitive', id=resource,
                         attrib={'class': 'ocf', 'provider': 'heartbeat', 'type': 'VirtualDomain'})
    add_values(item, 'instance_attributes', resource + '-linuxbr-params',
               {'config': preview['path'], 'hypervisor': 'qemu:///system'})
    add_values(item, 'meta_attributes', resource + '-linuxbr-meta',
               {'requires': 'fencing', 'allow-migrate': 'false', 'multiple-active': 'stop_only',
                'migration-threshold': '1', 'target-role': 'Stopped', 'is-managed': 'true'})
    operations = ET.SubElement(item, 'operations')
    for operation, interval, timeout, failure in [('start', '0', '120s', 'restart'),
                                                  ('monitor', '20s', '30s', 'restart'),
                                                  ('stop', '0', '120s', 'fence')]:
        ET.SubElement(operations, 'op', id=f'{resource}-linuxbr-{operation}', name=operation, interval=interval,
                      timeout=timeout, attrib={'on-fail': failure})
    location = ET.SubElement(constraints, 'rsc_location', id=resource + '-linuxbr-nodes', rsc=resource)
    rule = ET.SubElement(location, 'rule', id=resource + '-linuxbr-rule',
                         score='-INFINITY', attrib={'boolean-op': 'and'})
    for index, node in enumerate(preview['nodes'], start=1):
        ET.SubElement(rule, 'expression', id=f'{resource}-linuxbr-node-{index}',
                      attribute='#uname', operation='ne', value=node)
    return new


def commit(before, after, seconds=45):
    candidate_state = deepcopy(after)
    try:
        epoch = int(before.get('epoch', ''))
        if epoch < 0:
            raise ValueError
    except ValueError:
        raise ValueError('O CIB não informou uma versão válida para aplicar a alteração.') from None
    candidate_state.set('epoch', str(epoch + 1))
    candidate_state.set('num_updates', '0')
    with tempfile.TemporaryDirectory(prefix='linuxbr-cib-') as scratch:
        root = Path(scratch)
        original, candidate = root / 'original.xml', root / 'candidate.xml'
        for file, state in ((original, before), (candidate, candidate_state)):
            ET.ElementTree(state).write(file, encoding='utf-8')
        run('/usr/sbin/crm_verify', '--xml-file', str(candidate), timeout=30)
        run(PCS, 'cluster', 'cib-push', str(candidate), 'diff-against=' + str(original),
            f'--wait={seconds}', timeout=seconds + 20)


def register(resource, nodes, expected=None):
    if expected is None:
        return registration(*snapshot(), resource, nodes)
    if not RESOURCE.fullmatch(resource) or not HASH.fullmatch(expected):
        raise ValueError('Revise a configuração antes de cadastrar a VM.')
    with node_lock(resource):
        before, monitor = snapshot()
        preview = registration(before, monitor, resource, nodes)
        if preview['token'] != expected:
            raise ValueError('A configuração mudou. Gere uma nova prévia.')
        commit(before, add_registration(before, preview))
    audit(syslog.LOG_NOTICE, f'{resource} cadastrado com partida desabilitada; nós={",".join(preview["nodes"])}')
    return report(resource)


def audit(level, message):
    syslog.openlog('linuxbr-vm-ha')
    syslog.syslog(level, message)


def enable(resource, expected):
    if not NAME.fullmatch(resource) or not HASH.fullmatch(expected):
        raise ValueError('Revise o estado antes de habilitar a partida.')
    with node_lock(resource):
        before, monitor = snapshot()
        reviewed = review(before, monitor, resource)
        if (reviewed['token'] != expected or not reviewed['registered_here'] or not reviewed['disabled']
                or reviewed['active'] or len(reviewed['nodes']) < 2):
            raise ValueError('A configuração de partida mudou ou há menos de dois destinos prontos.')
        fence_coverage(reviewed['nodes'], reviewed['fencing'])
        checked, monitor = snapshot()
        if review(checked, monitor, resource)['token'] != expected:
            raise ValueError('O cluster mudou desde a preparação.')
        audit(syslog.LOG_NOTICE, f'partida administrada de {resource} autorizada com quórum')
        commit(checked, release_start(checked, resource), seconds=180)
        result = report(resource)
        if len(result['active']) != 1 or result['active'][0] not in result['nodes']:
            raise ValueError('O Pacemaker não confirmou a partida em um nó permitido. Consulte os eventos.')
        audit(syslog.LOG_NOTICE, f'{resource} ativo em {result["active"][0]}')
        return result


def stop_history(cib, resource, origin):
    stops = []
    for node in cib.findall('status/node_state'):
        if node.get('uname') != origin:
            continue
        for entry in node.findall('lrm/lrm_resources/lrm_resource'):
            if entry.get('id') != resource:
                continue
            for operation in entry.findall("lrm_rsc_op[@operation='stop']"):
                try:
                    instant = max(int(operation.get('last-rc-change', '0')), int(operation.get('last-run', '0')))
                except ValueError:
                    continue
                if operation.get('rc-code') == '0' and operation.get('op-status') == '0' and operation.get('call-id'):
                    stops.append((instant, operation.get('call-id'), operation.get('transition-key', '')))
    return sorted(stops)


def verify_stop(before, after, monitor, resource, origin, target, started):
    state = review(after, monitor, resource)
    if not state['disabled'] or state['active']:
        raise ValueError('O recurso precisa permanecer parado no cluster antes de liberar outro nó.')
    if origin not in state['nodes'] or target not in state['nodes']:
        raise ValueError('A origem ou o destino perdeu disponibilidade. Revise a parada e o fencing no Pacemaker.')
    current = stop_history(after, resource, origin)
    fresh = [entry for entry in current if entry[0] >= started - 5 and entry not in before]
    if not fresh:
        raise ValueError('O Pacemaker não documentou a parada bem-sucedida da instância anterior.')
    return fresh[-1]


def release_start(cib, resource):
    updated = deepcopy(cib)
    item, _ = configured_resource(updated, resource)
    roles = item.findall("meta_attributes/nvpair[@name='target-role']")
    if len(roles) != 1 or roles[0].get('value') != 'Stopped':
        raise ValueError('O Pacemaker não informou uma configuração única de parada.')
    roles[0].set('value', 'Started')
    return updated


def scheduled_transfer(cib, resource, target):
    updated = release_start(cib, resource)
    constraint_id = 'linuxbr-ha-' + hashlib.sha256(resource.encode()).hexdigest()[:20]
    constraints = updated.find('configuration/constraints')
    existing = constraints.find(f"rsc_location[@id='{constraint_id}']")
    if existing is not None:
        if existing.get('rsc') != resource:
            raise ValueError('A identificação da preferência de destino já existe no cluster.')
        constraints.remove(existing)
    ET.SubElement(constraints, 'rsc_location', id=constraint_id, rsc=resource, node=target, score='INFINITY')
    return updated, constraint_id


def verify_schedule(cib, resource, target):
    with tempfile.TemporaryDirectory(prefix='linuxbr-agendamento-ha-') as scratch:
        config, graph = Path(scratch) / 'cib.xml', Path(scratch) / 'graph.xml'
        ET.ElementTree(cib).write(config, encoding='utf-8')
        run('/usr/sbin/crm_simulate', '--xml-file', str(config), '--run', '--save-graph', str(graph), timeout=30)
        transition = xml(graph.read_bytes())
    starts = [
        action.get('on_node') for action in transition.findall('./synapse/action_set/rsc_op')
        if action.get('operation') == 'start' and any(row.get('id') == resource for row in action.findall('primitive'))
    ]
    if starts != [target]:
        raise ValueError('As regras do cluster não agendaram a partida no destino escolhido. Confira as restrições.')


@contextmanager
def node_lock(resource):
    directory = Path('/run/linuxbr-ha')
    directory.mkdir(mode=0o700, exist_ok=True)
    if directory.is_symlink() or directory.stat().st_uid != 0 or directory.stat().st_mode & 0o022:
        raise ValueError('Diretório de execução do Pacemaker com proteção inválida.')
    fd = os.open(directory / (resource + '.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    except BlockingIOError as error:
        raise ValueError('Já existe uma operação local neste recurso.') from error
    finally:
        os.close(fd)


def transfer(resource, target, expected):
    if not NAME.fullmatch(resource) or not NAME.fullmatch(target) or not HASH.fullmatch(expected):
        raise ValueError('Revise o recurso e o nó de destino antes de continuar.')
    with node_lock(resource):
        reviewed = report(resource)
        if reviewed['token'] != expected or len(reviewed['active']) != 1 or target not in reviewed['nodes']:
            raise ValueError('O estado do cluster mudou. Gere nova conferência.')
        origin = reviewed['active'][0]
        if origin not in reviewed['nodes'] or origin == target:
            raise ValueError('Escolha outro nó ativo e confirme a origem antes da transferência.')
        fence_coverage((origin, target), reviewed['fencing'])
        before, monitor = snapshot()
        if review(before, monitor, resource)['token'] != expected:
            raise ValueError('O estado mudou durante a conferência. Abra uma nova prévia.')
        prior = stop_history(before, resource, origin)
        started = time.time()
        audit(syslog.LOG_NOTICE, f'preparando {resource} de {origin} para {target} com quórum')
        try:
            run(PCS, 'resource', 'disable', resource, '--safe', '--wait=180', timeout=195)
            after, monitor = snapshot()
            proof = verify_stop(prior, after, monitor, resource, origin, target, started)
            audit(syslog.LOG_NOTICE, f'parada confirmada {resource} em {origin} epoch={proof[0]} call={proof[1]}')
            candidate, constraint = scheduled_transfer(after, resource, target)
            verify_schedule(candidate, resource, target)
            checked, live = snapshot()
            verify_stop(prior, checked, live, resource, origin, target, started)
            if config_identity(after) != config_identity(checked):
                raise ValueError('A configuração do cluster mudou após a parada. Revise o recurso.')
            fence_coverage((origin, target), basic_guard(checked, live)['fencing'])
            candidate, constraint = scheduled_transfer(checked, resource, target)
            commit(checked, candidate, seconds=180)
            final = report(resource)
            if final['active'] != [target]:
                raise ValueError('O recurso iniciou em um nó diferente do destino solicitado. Confira o cluster.')
        except Exception:
            audit(syslog.LOG_ERR, f'transferência {resource} de {origin} para {target} interrompida. Confira o estado atual.')
            raise
        audit(syslog.LOG_NOTICE, f'destino confirmado {resource} em {target}, preferência {constraint}')
    return {'resource': resource, 'source': origin, 'destination': target, 'stop_proof': proof[0],
            'constraint': constraint, 'quorum': True}


def main():
    parser = argparse.ArgumentParser(description='Cadastrar, verificar e transferir VMs de alta disponibilidade no Pacemaker')
    parser.add_argument('action', choices=('list', 'preview-register', 'register', 'review', 'enable', 'transfer'))
    parser.add_argument('resource', nargs='?', default='')
    parser.add_argument('--target')
    parser.add_argument('--nodes', default='')
    parser.add_argument('--confirm')
    args = parser.parse_args()
    if os.geteuid() != 0:
        parser.exit(1, 'Use a conta administrativa do cluster para esta operação.\n')
    try:
        if args.action == 'list':
            result = overview()
        elif args.action in ('preview-register', 'register'):
            nodes = [name.strip() for name in args.nodes.split(',') if name.strip()]
            result = register(args.resource, nodes, (args.confirm or '') if args.action == 'register' else None)
        elif args.action == 'review':
            result = report(args.resource)
        elif args.action == 'enable':
            result = enable(args.resource, args.confirm or '')
        else:
            result = transfer(args.resource, args.target or '', args.confirm or '')
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, ValueError, subprocess.SubprocessError, ET.ParseError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
