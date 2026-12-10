"""Export a reviewed portable OVF descriptor and independent VMDK disks."""

from contextlib import nullcontext
import json
import os
from pathlib import Path
import shutil
import tempfile
import xml.etree.ElementTree as ET

from virtualization_disks import qemu_img
from virtualization_state import State
from virtualization_transfer import download, file_hash, validate_disk


OVF = 'http://schemas.dmtf.org/ovf/envelope/1'
RASD = 'http://schemas.dmtf.org/wbem/wscim/1/cim-schema/2/CIM_ResourceAllocationSettingData'
VSSD = 'http://schemas.dmtf.org/wbem/wscim/1/cim-schema/2/CIM_VirtualSystemSettingData'
VMDK = 'http://www.vmware.com/interfaces/specifications/vmdk.html#streamOptimized'
ET.register_namespace('ovf', OVF)
ET.register_namespace('rasd', RASD)
ET.register_namespace('vssd', VSSD)


def element(parent, tag, text=None, **attributes):
    node = ET.SubElement(parent, f'{{{OVF}}}{tag}', {f'{{{OVF}}}{key}': str(value) for key, value in attributes.items()})
    if text is not None:
        node.text = str(text)
    return node


def resource(parent, fields, namespace):
    for key in sorted(fields):
        ET.SubElement(parent, f'{{{namespace}}}{key}').text = str(fields[key])


def item(parent, identifier, kind, name, **fields):
    resource(element(parent, 'Item'), {'InstanceID': identifier, 'ResourceType': kind, 'ElementName': name, **fields}, RASD)


def descriptor(guest, disks):
    root = ET.Element(f'{{{OVF}}}Envelope')
    refs = element(root, 'References')
    disk_section = element(root, 'DiskSection')
    element(disk_section, 'Info', 'Discos virtuais')
    for index, disk in enumerate(disks, 1):
        element(refs, 'File', href=disk['file'], id=f'file{index}', size=disk['size'])
        element(disk_section, 'Disk', diskId=f'disk{index}', fileRef=f'file{index}', capacity=disk['capacity'],
                capacityAllocationUnits='byte', format=VMDK)
    network = 'Rede a selecionar'
    if guest['nics']:
        networks = element(root, 'NetworkSection')
        element(networks, 'Info', 'Redes a associar no destino')
        element(element(networks, 'Network', name=network), 'Description', 'Selecione a rede no hipervisor de destino.')
    machine = element(root, 'VirtualSystem', id='linuxbr-vm')
    element(machine, 'Info', 'Máquina virtual exportada pelo Linux BR')
    element(machine, 'Name', guest['name'])
    element(element(machine, 'OperatingSystemSection', id=0), 'Info', 'Selecione o sistema operacional no destino.')
    hardware = element(machine, 'VirtualHardwareSection')
    element(hardware, 'Info', 'Configuração portável da máquina virtual')
    resource(element(hardware, 'System'), {'ElementName': 'Hardware virtual', 'InstanceID': 0,
                                           'VirtualSystemIdentifier': 'linuxbr-vm', 'VirtualSystemType': 'vmx-13'}, VSSD)
    item(hardware, 1, 3, 'Processadores virtuais', VirtualQuantity=guest['cpus'])
    item(hardware, 2, 4, 'Memória virtual', AllocationUnits='byte * 2^20', VirtualQuantity=guest['memory'])
    item(hardware, 3, 6, 'Controladora de discos', Address=0, ResourceSubType='lsilogic')
    for index in range(1, len(disks) + 1):
        item(hardware, index + 10, 17, f'Disco {index}', AddressOnParent=index - 1, Parent=3,
             HostResource=f'ovf:/disk/disk{index}')
    for index in range(guest['nics']):
        item(hardware, index + 30, 10, f'Adaptador {index + 1}', AutomaticAllocation='false', Connection=network,
             ResourceSubType='E1000')
    ET.indent(root)
    return ET.tostring(root, encoding='utf-8', xml_declaration=True)


def profile(root, name):
    operating = root.find('os')
    arch = operating.find('type') if operating is not None else None
    executor = root.get('type')
    if arch is None or arch.text != 'hvm' or arch.get('arch') != 'x86_64' or executor not in ('kvm', 'qemu'):
        raise ValueError('A exportação OVF aceita VMs QEMU/KVM x86_64.')
    if any(root.find(f'devices/{name}') is not None for name in ('tpm', 'hostdev', 'filesystem', 'shmem', 'redirdev')):
        raise ValueError('A VM usa TPM ou dispositivos vinculados ao hospedeiro. Use a cópia completa do Linux BR.')
    if any(node.tag.startswith('{') for node in root if node.tag != 'metadata'):
        raise ValueError('A VM usa extensões do hipervisor que exigem exportação nativa.')
    loader = operating.find('loader')
    secure = operating.find("firmware/feature[@name='secure-boot'][@enabled='yes']")
    if secure is not None or loader is not None and loader.get('secure') == 'yes':
        raise ValueError('A VM precisa das chaves de Secure Boot. Use a cópia completa para preservar firmware e chaves.')
    firmware = operating.get('firmware') == 'efi' or loader is not None or operating.find('nvram') is not None
    disks = root.findall("devices/disk[@device='disk']")
    if not 1 <= len(disks) <= 7 or any(disk.get('type') not in ('file', 'volume') or disk.find('readonly') is not None
                                      or disk.find('shareable') is not None for disk in disks):
        raise ValueError('Selecione uma VM com até sete discos graváveis em arquivos ou volumes exclusivos.')
    interfaces = root.findall('devices/interface')
    if len(interfaces) > 4 or any(nic.get('type') not in ('network', 'bridge', 'user') for nic in interfaces):
        raise ValueError('Os adaptadores da VM precisam aceitar o mapeamento para redes do destino.')
    units = {'b': 1, 'bytes': 1, 'kib': 1024, 'mib': 1024**2, 'gib': 1024**3,
             'kb': 1000, 'mb': 1000**2, 'gb': 1000**3}
    memory = root.find('memory')
    memory_mib = (int(memory.text) * units.get(memory.get('unit', 'KiB').lower(), 0) + 2**20 - 1) // 2**20
    cpus = int(root.findtext('vcpu') or 0)
    if not 256 <= memory_mib <= 262144 or not 1 <= cpus <= 128:
        raise ValueError('A CPU ou memória está fora do perfil portável.')
    return {'name': name, 'cpus': cpus, 'memory': memory_mib, 'nics': len(interfaces),
            'firmware': 'UEFI' if firmware else 'BIOS', 'disks': disks}


def guest_profile(manager, identifier):
    manager.editable(identifier)
    domain = manager.domain(identifier)
    if not domain.isPersistent() or domain.listAllSnapshots(0):
        raise ValueError('Exporte uma VM persistente desligada e com discos sem checkpoints.')
    xml = manager.xml(identifier)
    return xml, profile(ET.fromstring(xml), domain.name())


def import_notes(guest):
    return ('Abra linuxbr-vm.ovf no importador OVF e mantenha os VMDK e o manifesto na mesma pasta.\n'
            f"Configure o firmware de destino como {guest['firmware']} e confira a ordem de inicialização.\n"
            'OVF descreve CPU, memória, discos SCSI e adaptadores E1000. Confira os drivers do sistema convidado.\n'
            'Associe os adaptadores às redes corretas antes de habilitá-los. Revise endereços IP e licenças.\n'
            'Para UEFI, recrie a entrada de boot ou selecione o carregador EFI no destino, se necessário.\n'
            'A cópia contém os dados dos discos da VM. Guarde esta pasta em armazenamento protegido.\n')


def import_profile(manager, identifier):
    _, specification = guest_profile(manager, identifier)
    return {'summary': f"{specification['cpus']} vCPUs · {specification['memory']} MiB · {len(specification['disks'])} disco(s)",
            'instructions': import_notes(specification)}


def copy_disk(manager, disk, work, index):
    source = disk.find('source')
    if source is None:
        raise ValueError('Um dos discos não tem uma origem configurada.')
    if disk.get('type') == 'file':
        path = source.get('file')
        if not path or not Path(path).is_absolute():
            raise ValueError('Um dos discos não tem caminho absoluto no hospedeiro.')
        volume = State(manager).file_volume(path)
    else:
        pool = manager.connection.storagePoolLookupByName(source.get('pool'))
        volume = nullcontext(pool.storageVolLookupByName(source.get('volume')))
    with volume as native:
        info = ET.fromstring(native.XMLDesc(0))
        format = info.find('target/format')
        format = format.get('type') if format is not None else ''
        if format not in ('raw', 'qcow2') or info.find('backingStore/path') is not None:
            raise ValueError('Consolide arquivos dependentes e use discos independentes QCOW2 ou RAW.')
        capacity = native.info()[1]
        size = int(info.findtext('physical', '0'))
        if size > shutil.disk_usage(work).free:
            raise ValueError('O local da exportação não tem espaço para copiar o disco.')
        original = work / 'source.tmp'
        download(manager, native, original)
    try:
        validate_disk(original, format, capacity)
        target = work / f'disk-{index}.vmdk'
        cancel = getattr(manager, 'cancelled', lambda: False)
        qemu_img('convert', '-f', format, '-O', 'vmdk', '-o', 'subformat=streamOptimized,adapter_type=lsilogic',
                 str(original), str(target), limit=14400, cancelled=cancel)
        converted = json.loads(qemu_img('info', '-f', 'vmdk', '--output=json', str(target), limit=30))
        if converted.get('virtual-size') != capacity or converted.get('backing-filename'):
            raise ValueError('O VMDK gerado não tem a capacidade e a independência esperadas.')
        target.chmod(0o600)
        return {'file': target.name, 'size': target.stat().st_size, 'capacity': capacity}
    finally:
        original.unlink(missing_ok=True)


def export(manager, identifier, directory):
    current, guest = guest_profile(manager, identifier)
    selected = Path(directory).absolute()
    if selected.exists() or selected.is_symlink():
        raise ValueError('Escolha um novo diretório para a exportação OVF.')
    with tempfile.TemporaryDirectory(prefix='.linuxbr-ovf-', dir=selected.parent) as temporary:
        stage = Path(temporary) / 'package'
        stage.mkdir(mode=0o700)
        disks = [copy_disk(manager, disk, stage, index) for index, disk in enumerate(guest['disks'], 1)]
        if manager.domain(identifier).isActive() or manager.xml(identifier) != current:
            raise ValueError('A VM foi iniciada ou sua definição mudou durante a exportação.')
        definition = stage / 'linuxbr-vm.ovf'
        definition.write_bytes(descriptor(guest, disks))
        files = [definition, *(stage / disk['file'] for disk in disks)]
        cancel = getattr(manager, 'cancelled', lambda: False)
        manifest = ''.join(f'SHA256({file.name})= {file_hash(file, cancel)}\n' for file in files)
        (stage / 'linuxbr-vm.mf').write_text(manifest, encoding='ascii')
        (stage / 'IMPORTAR.txt').write_text(import_notes(guest), encoding='utf-8')
        if selected.exists() or selected.is_symlink():
            raise ValueError('A pasta da exportação foi criada durante a cópia. Escolha outro local.')
        os.rename(stage, selected)
    return {'path': str(selected / definition.name), 'disks': len(disks)}
