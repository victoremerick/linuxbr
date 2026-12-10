"""Review and evacuate a libvirt host using existing migration workflows."""

from datetime import datetime, timezone
import xml.etree.ElementTree as ET

from virtualization_backend import checked_uri
from virtualization_migration_check import evaluate


def host_id(connection):
    return ET.fromstring(connection.getCapabilities()).findtext('host/uuid') or ''


def check_free(manager):
    hosts = manager.domains()
    active = [row['name'] for row in hosts if row['active']]
    autostart = [row['name'] for row in hosts if row['autostart']]
    return {'free': not active and not autostart, 'active': active, 'autostart': autostart,
            'host': host_id(manager.connection), 'checked_at': datetime.now(timezone.utc).isoformat()}


def pool_source(connection, path):
    volume = connection.storageVolLookupByPath(path)
    if ET.fromstring(volume.XMLDesc(0)).find('backingStore/path') is not None:
        raise ValueError('A cadeia de arquivos-base exige conferência individual.')
    pool = volume.storagePoolLookupByVolume()
    root = ET.fromstring(pool.XMLDesc(0))
    if not pool.isActive() or root.get('type') != 'netfs':
        raise ValueError('Use um volume NFS ativo nos dois hospedeiros.')
    source = root.find('source')
    if source is None or source.find('host') is None or source.find('dir') is None:
        raise ValueError('A origem NFS do volume não pôde ser identificada.')
    return (source.find('host').get('name'), source.find('dir').get('path'),
            volume.name(), volume.info()[1])


def has_shared_disks(source, target, root):
    disks = root.findall("devices/disk[@device='disk']")
    if not disks:
        return False
    for disk in disks:
        if disk.get('type') != 'file' or disk.find('source') is None:
            return False
        path = disk.find('source').get('file', '')
        try:
            first, second = pool_source(source, path), pool_source(target, path)
        except Exception:
            return False
        if first != second or not first[0] or not first[1]:
            return False
    return True


def suggest(manager, domain, destination, target):
    active = domain.isActive()
    root = ET.fromstring(domain.XMLDesc(0 if active else 2))
    common = {'destination': destination, 'ready': False, 'mode': 'shared' if active else 'offline-copy',
              'pool': '', 'network': '', 'notes': []}
    if domain.hasManagedSaveImage(0) or manager.pending_restore(domain.UUIDString()):
        return dict(common, notes=['Estado salvo ou restauração pendente.'])
    sensitive = any(root.find(f'devices/{name}') is not None for name in ('hostdev', 'filesystem', 'tpm', 'shmem'))
    if active and (sensitive or root.find('os/nvram') is not None):
        return dict(common, notes=['Revise a migração individual para dispositivos, estado de TPM ou caminhos locais.'])
    if any(root.find(f'devices/{name}') is not None for name in ('hostdev', 'filesystem', 'shmem')):
        return dict(common, notes=['A origem usa um dispositivo ou volume vinculado ao hospedeiro.'])
    params = {}
    if active:
        if not has_shared_disks(manager.connection, target, root):
            return dict(common, notes=['Armazenamento NFS compartilhado ainda não confirmado. '
                                       'A migração individual pode usar cópia ao vivo por TLS.'])
    else:
        if not domain.isPersistent() or domain.listAllSnapshots(0):
            return dict(common, notes=['A cópia exige uma VM persistente e sem checkpoints.'])
        if any(disk.get('type') not in ('file', 'volume') for disk in root.findall("devices/disk[@device='disk']")):
            return dict(common, notes=['O tipo de disco exige migração individual.'])
        networks = {network.get('network') for network in root.findall('devices/interface/source') if network.get('network')}
        interfaces = root.findall('devices/interface')
        if len(networks) > 1 or (interfaces and (not networks or any(item.get('type') != 'network' for item in interfaces))):
            return dict(common, notes=['Confira o mapeamento individual dos adaptadores de rede.'])
        common['network'] = next(iter(networks), '')
        disks = root.findall("devices/disk[@device='disk']/target")
        try:
            capacity = sum(domain.blockInfo(disk.get('dev'), 0)[0] for disk in disks)
        except Exception:
            return dict(common, notes=['O hospedeiro não informou a capacidade dos discos.'])
        pools = []
        for pool in target.listAllStoragePools(0):
            if pool.name() != 'linuxbr-vm-state' and pool.isActive() and pool.info()[3] >= capacity + 512 * 1024 ** 2:
                kind = ET.fromstring(pool.XMLDesc(0)).get('type')
                if kind in ('dir', 'fs', 'netfs'):
                    pools.append(pool.name())
        if not capacity or not pools:
            return dict(common, notes=['Local ativo com espaço suficiente para copiar os discos não encontrado.'])
        common['pool'] = sorted(pools)[0]
        params = {'pool': common['pool'], 'network': common['network']}
    probes = evaluate(manager, domain, destination, target, common['mode'], **params)
    notes = [item['detail'] for item in probes if item['status'] == 'blocked' or
             item['status'] == 'review' and item['area'] not in ('Armazenamento',)]
    return dict(common, ready=not notes, notes=notes or ['CPU, memória, rede e armazenamento conferidos.'])


def plan(manager, addresses):
    import libvirt

    destinations = []
    for value in addresses:
        addr = checked_uri(value)
        if addr != manager.uri and addr.startswith('qemu+ssh://') and addr not in destinations:
            destinations.append(addr)
    if len(destinations) > 10:
        raise ValueError('Consulte até dez hospedeiros por vez.')
    report = check_free(manager)
    own = report['host']
    rows = [{**row, 'targets': []} for row in manager.domains()]
    for destination in destinations:
        connection = None
        try:
            connection = libvirt.openReadOnly(destination)
            if connection is None or not own or not host_id(connection) or host_id(connection) == own:
                raise ValueError('O endereço não confirmou um hospedeiro de destino distinto.')
        except Exception:
            for row in rows:
                row['targets'].append({'destination': destination, 'ready': False, 'mode': '', 'notes': [
                    'A conexão autenticada com outro hospedeiro não foi confirmada.']})
        else:
            for row in rows:
                try:
                    candidate = suggest(manager, manager.domain(row['id']), destination, connection)
                except Exception as error:
                    candidate = {'destination': destination, 'ready': False, 'mode': '', 'notes': [str(error)]}
                row['targets'].append(candidate)
        finally:
            if connection is not None:
                connection.close()
    return dict(report, guests=rows)


def migrate_shared(manager, identifier, destination):
    import libvirt

    address = checked_uri(destination)
    if address == manager.uri or not address.startswith('qemu+ssh://'):
        raise ValueError('Escolha outro hospedeiro libvirt por SSH.')
    remote = libvirt.openReadOnly(address)
    if remote is None:
        raise ValueError('O destino não respondeu à conferência.')
    try:
        domain = manager.domain(identifier)
        if not domain.isActive():
            raise ValueError('A VM foi desligada. Faça um novo plano de manutenção.')
        result = suggest(manager, domain, address, remote)
        if not result['ready']:
            raise ValueError('O destino precisa de nova conferência. ' + ' '.join(result['notes']))
    finally:
        remote.close()
    manager.migrate(identifier, address, live=True)
