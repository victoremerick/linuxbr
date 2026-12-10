"""Review PCI assignment in complete IOMMU groups without detaching host drivers."""

import hashlib
import json
import re
import xml.etree.ElementTree as ET


ADDRESS = re.compile(r'([0-9a-f]{4}):([0-9a-f]{2}):([0-9a-f]{2})\.([0-7])')
FIELDS = ('domain', 'bus', 'slot', 'function')
ASSIGNED = '{https://linuxbr.local/vm-hardware}pci-group'


def format_bdf(values, base):
    try:
        domain, bus, slot, function = (int(value, base) for value in values)
    except (TypeError, ValueError):
        return None
    if not (0 <= domain <= 65535 and 0 <= bus <= 255 and 0 <= slot <= 31 and 0 <= function <= 7):
        return None
    return f'{domain:04x}:{bus:02x}:{slot:02x}.{function:x}'


def address(node):
    return format_bdf([node.get(field) for field in FIELDS], 0)


def node_device(text):
    root = ET.fromstring(text)
    device = root.find("capability[@type='pci']")
    if device is None:
        return None
    bdf = format_bdf([device.findtext(field) for field in FIELDS], 10)
    if not bdf:
        raise ValueError('O libvirt informou um endereço PCI inválido.')
    iommu = device.find('iommuGroup')
    group = iommu.get('number') if iommu is not None else None
    members = [address(node) for node in iommu.findall('address')] if iommu is not None else []
    product = device.findtext('product') or bdf
    vendor = device.findtext('vendor') or ''
    return {'bdf': bdf, 'group': group if group and group.isdecimal() else None,
            'members': sorted(set(item for item in members if item)), 'driver': root.findtext('driver/name') or '',
            'model': (vendor + ' ' + product).strip(), 'class': device.findtext('class') or '',
            'node': root.findtext('name') or ''}


def assigned_devices(connection):
    devices = {}
    for domain in connection.listAllDomains(0):
        snapshots = [domain.XMLDesc(0)]
        if domain.isActive() and domain.isPersistent():
            snapshots.append(domain.XMLDesc(2))
        for xml in snapshots:
            root = ET.fromstring(xml)
            for path in ("devices/hostdev[@type='pci']/source/address",
                         "devices/interface[@type='hostdev']/source/address",
                         "devices/disk[@type='nvme']/source/address"):
                for node in root.findall(path):
                    bdf = address(node)
                    if bdf:
                        devices.setdefault(bdf, set()).add(domain.name())
    return {key: sorted(names) for key, names in devices.items()}


def groups_from_inventory(devices, assigned):
    grouped = {}
    for node in devices:
        key = node['group'] or '— ' + node['bdf']
        grouped.setdefault(key, []).append({**node, 'guests': assigned.get(node['bdf'], [])})
    result = []
    for key, items in sorted(grouped.items(), key=lambda item: item[0]):
        items.sort(key=lambda item: item['bdf'])
        complete = all(item['group'] and set(item['members']) == {entry['bdf'] for entry in items} for item in items)
        if not complete:
            detail = 'O grupo IOMMU não foi informado por completo.'
        elif any(item['guests'] for item in items):
            detail = 'Pelo menos uma função PCI já está atribuída a uma VM.'
        elif any(item['driver'] != 'vfio-pci' for item in items):
            detail = 'Todas as funções precisam estar reservadas ao VFIO para aplicar por este painel.'
        else:
            detail = ''
        mark = hashlib.sha256(json.dumps(items, sort_keys=True).encode()).hexdigest()
        result.append({'id': key, 'devices': items, 'eligible': not detail, 'detail': detail, 'mark': mark})
    return result


def inventory(manager, identifier):
    import libvirt

    pci = libvirt.VIR_CONNECT_LIST_NODE_DEVICES_CAP_PCI_DEV
    nodes = [node_device(device.XMLDesc(0)) for device in manager.connection.listAllDevices(pci)]
    assigned = assigned_devices(manager.connection)
    domain = manager.domain(identifier)
    xml = ET.fromstring(manager.xml(identifier))
    managed = {group.get('number'): group for group in xml.findall('metadata/' + ASSIGNED)}
    return {'groups': groups_from_inventory([node for node in nodes if node], assigned),
            'attached': sorted(managed), 'active': bool(domain.isActive())}


def pci_xml(bdf, container):
    match = ADDRESS.fullmatch(bdf)
    if not match:
        raise ValueError('Endereço PCI inválido.')
    item = ET.SubElement(container, 'hostdev', mode='subsystem', type='pci', managed='yes')
    ET.SubElement(ET.SubElement(item, 'source'), 'address', **{
        name: '0x' + value for name, value in zip(FIELDS, match.groups())})


def attach(manager, identifier, group_key, mark):
    manager.editable(identifier)
    state = inventory(manager, identifier)
    group = next((item for item in state['groups'] if item['id'] == group_key), None)
    if not group or group['mark'] != mark or not group['eligible']:
        raise ValueError('A composição, o uso ou a disponibilidade do grupo PCI mudou. Faça nova conferência.')
    root = ET.fromstring(manager.xml(identifier))
    devices = root.find('devices')
    metadata = root.find('metadata')
    if metadata is None:
        metadata = ET.SubElement(root, 'metadata')
    if any(item.get('number') == group_key for item in metadata.findall(ASSIGNED)):
        raise ValueError('Este grupo já está configurado para a VM.')
    reservation = ET.SubElement(metadata, ASSIGNED, number=group_key)
    for device in group['devices']:
        pci_xml(device['bdf'], devices)
        ET.SubElement(reservation, 'function', bdf=device['bdf'])
    manager.replace_xml(identifier, ET.tostring(root, encoding='unicode'))


def detach(manager, identifier, group_key):
    manager.editable(identifier)
    root = ET.fromstring(manager.xml(identifier))
    metadata = root.find('metadata')
    group = next((item for item in metadata.findall(ASSIGNED) if item.get('number') == group_key), None) if metadata is not None else None
    if group is None:
        raise ValueError('O grupo PCI foi alterado. Reabra a configuração da VM.')
    keys = {child.get('bdf') for child in group.findall('function')}
    nodes = []
    devices = root.find('devices')
    for node in devices.findall("hostdev[@type='pci'][@managed='yes']"):
        source = node.find('source/address')
        if source is not None and address(source) in keys:
            nodes.append(node)
    if not keys or len(nodes) != len(keys):
        raise ValueError('As funções PCI foram modificadas no editor avançado. Confira todos os endereços.')
    for node in nodes:
        devices.remove(node)
    metadata.remove(group)
    manager.replace_xml(identifier, ET.tostring(root, encoding='unicode'))
