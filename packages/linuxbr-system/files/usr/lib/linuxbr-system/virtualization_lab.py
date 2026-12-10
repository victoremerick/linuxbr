"""Clone a VM onto disposable storage layers over a dedicated template copy."""

from pathlib import PurePosixPath
import re
import uuid
import xml.etree.ElementTree as ET

from virtualization_backend import child


LAB = '{https://linuxbr.local/vm-laboratory}lab'
DISK_TARGET = re.compile(r'[a-z][a-z0-9]{0,15}')


def drives(root):
    result = {}
    for disk in root.findall("devices/disk[@device='disk']"):
        source, target = disk.find('source'), disk.find('target')
        name = target.get('dev') if target is not None else None
        path = source.get('file') if source is not None else None
        if (not name or not DISK_TARGET.fullmatch(name) or not path or not PurePosixPath(path).is_absolute() or
                name in result or disk.get('type') != 'file' or disk.find('readonly') is not None or
                disk.find('shareable') is not None):
            raise ValueError('O laboratório exige discos independentes graváveis em arquivos exclusivos.')
        result[name] = (disk, path)
    if not 1 <= len(result) <= 16:
        raise ValueError('O laboratório exige de 1 a 16 discos identificáveis.')
    return result


def metadata(root):
    node = root.find('metadata')
    return node if node is not None else child(root, 'metadata')


def overlay_name(identifier, target):
    return f'linuxbr-lab-{uuid.UUID(identifier).hex}-{target}-{uuid.uuid4().hex}.qcow2'


def new_overlay(manager, pool, identifier, target, base):
    original = ET.fromstring(base.XMLDesc(0))
    driver = original.find('target/format')
    format = driver.get('type') if driver is not None else 'raw'
    if format not in ('raw', 'qcow2') or original.find('backingStore/path') is not None:
        raise ValueError('A imagem-base precisa ser independente e usar RAW ou QCOW2.')
    fixed = ET.Element('volume')
    child(fixed, 'name', overlay_name(identifier, target))
    child(fixed, 'capacity', base.info()[1], unit='bytes')
    child(fixed, 'allocation', 0, unit='bytes')
    layer = child(fixed, 'target')
    child(layer, 'format', type='qcow2')
    manager.volume_permissions(layer)
    backing = child(fixed, 'backingStore')
    child(backing, 'path', base.path())
    child(backing, 'format', type=format)
    return pool.createXML(ET.tostring(fixed, encoding='unicode'), 0)


def assign(disk, overlay):
    for tag in ('source', 'backingStore'):
        for item in disk.findall(tag):
            disk.remove(item)
    child(disk, 'source', file=overlay.path())
    driver = disk.find('driver')
    if driver is None:
        driver = child(disk, 'driver', name='qemu')
    driver.set('type', 'qcow2')


def cleanup(manager, volumes):
    if not volumes:
        return []
    for domain in manager.connection.listAllDomains(0):
        flags = (0, 2) if domain.isActive() and domain.isPersistent() else (0,)
        for flag in flags:
            root = ET.fromstring(domain.XMLDesc(flag))
            sources = {node.get('file') for node in root.findall('devices/disk/source')}
            if any(volume.path() in sources for volume in volumes):
                return [volume.name() for volume in volumes]
    leftover = []
    for volume in volumes:
        try:
            manager.no_backing_dependents(volume.path())
            volume.delete(0)
        except Exception:
            leftover.append(volume.name())
    return leftover


def require_idle(manager, identifier):
    manager.editable(identifier)
    if manager.domain(identifier).listAllSnapshots(0):
        raise ValueError('Os checkpoints existentes precisam ser resolvidos antes de trocar discos do laboratório.')


def create(manager, identifier, pool_name, name, lifecycle):
    if lifecycle not in ('discard', 'keep'):
        raise ValueError('Escolha por quanto tempo as alterações do laboratório são preservadas.')
    require_idle(manager, identifier)
    template = ET.fromstring(manager.xml(identifier))
    if template.find('metadata/' + LAB) is not None:
        raise ValueError('Selecione uma máquina-modelo persistente para criar o laboratório.')
    if template.find('devices/tpm') is not None:
        raise ValueError('Este perfil de laboratório requer uma máquina sem TPM com estado persistente.')
    copy = manager.clone(identifier, pool_name, name)
    candidate = copy['id']
    root = ET.fromstring(manager.xml(candidate))
    manager.editable(candidate)
    pool = manager.connection.storagePoolLookupByName(pool_name)
    created = []
    try:
        record = child(metadata(root), LAB, pool=pool_name, lifecycle=lifecycle)
        for target, (disk, path) in drives(root).items():
            base = pool.storageVolLookupByName(PurePosixPath(path).name)
            if base.path() != path:
                raise ValueError('O disco da cópia não pertence ao local de armazenamento escolhido.')
            overlay = new_overlay(manager, pool, candidate, target, base)
            created.append(overlay)
            assign(disk, overlay)
            child(record, 'disk', target=target, base=base.name(), overlay=overlay.name())
        manager.replace_xml(candidate, ET.tostring(root, encoding='unicode'))
    except Exception as error:
        leftover = cleanup(manager, created)
        suffix = f" Verifique as camadas {', '.join(leftover)}." if leftover else ''
        raise RuntimeError(f'Confira a cópia {name}. O preparo das camadas não pôde ser concluído. {error}{suffix}') from error
    return {'id': candidate, 'name': name, 'lifecycle': lifecycle, 'layers': len(created)}


def summary(manager, identifier):
    root = ET.fromstring(manager.xml(identifier))
    record = root.find('metadata/' + LAB)
    if record is None or record.get('lifecycle') not in ('discard', 'keep'):
        raise ValueError('Selecione um laboratório criado com camadas por este gerenciador.')
    return {'lifecycle': record.get('lifecycle'), 'layers': len(record.findall('disk'))}


def finish(manager, identifier):
    require_idle(manager, identifier)
    root = ET.fromstring(manager.xml(identifier))
    record = root.find('metadata/' + LAB)
    info = summary(manager, identifier)
    if info['lifecycle'] == 'keep':
        return {'preserved': True, 'replaced': 0, 'leftover': []}
    if info['layers'] < 1:
        raise ValueError('O laboratório não tem discos registrados.')
    pool = manager.connection.storagePoolLookupByName(record.get('pool'))
    connections = drives(root)
    if {item.get('target') for item in record.findall('disk')} != set(connections):
        raise ValueError('Os discos configurados divergem das camadas registradas.')
    old, created = [], []
    try:
        for item in record.findall('disk'):
            target = item.get('target')
            disk, path = connections[target]
            prefix = f'linuxbr-lab-{uuid.UUID(identifier).hex}-{target}-'
            if not re.fullmatch(re.escape(prefix) + r'[a-f0-9]{32}\.qcow2', item.get('overlay', '')):
                raise ValueError('Uma camada tem identidade fora do laboratório.')
            base = pool.storageVolLookupByName(item.get('base'))
            layer = pool.storageVolLookupByName(item.get('overlay'))
            if layer.path() != path or ET.fromstring(layer.XMLDesc(0)).findtext('backingStore/path') != base.path():
                raise ValueError('Uma camada não corresponde ao disco e à imagem-base registrados.')
            overlay = new_overlay(manager, pool, identifier, target, base)
            old.append(layer)
            created.append(overlay)
            assign(disk, overlay)
            item.set('overlay', overlay.name())
        manager.replace_xml(identifier, ET.tostring(root, encoding='unicode'))
    except Exception:
        cleanup(manager, created)
        raise
    return {'preserved': False, 'replaced': len(created), 'leftover': cleanup(manager, old)}
