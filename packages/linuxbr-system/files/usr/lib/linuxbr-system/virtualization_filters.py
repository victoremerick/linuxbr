"""Define and verify a libvirt firewall scoped to one virtual adapter."""

import ipaddress
import re
import time
import uuid
import xml.etree.ElementTree as ET


MAC = re.compile(r'(?:[0-9a-f]{2}:){5}[0-9a-f]{2}')


def peer_addresses(values, own):
    if not isinstance(values, list) or len(values) > 64:
        raise ValueError('Informe até 64 MACs de convidados por adaptador.')
    addresses = []
    for value in values:
        value = value.strip().lower() if isinstance(value, str) else ''
        if not MAC.fullmatch(value) or int(value[:2], 16) & 1 or value in (own, '00:00:00:00:00:00'):
            raise ValueError('Use endereços MAC unicast de outros convidados da rede.')
        if value not in addresses:
            addresses.append(value)
    return sorted(addresses)


def managed_filter(identifier, mac, name):
    prefix = 'linuxbr-fw-' + uuid.UUID(identifier).hex + '-' + mac.replace(':', '') + '-'
    return re.fullmatch(re.escape(prefix) + r'[a-f0-9]{16}', name) is not None


def filter_xml(name, addresses):
    root = ET.Element('filter', name=name, chain='root')
    guarded = ET.SubElement(root, 'rule', action='drop', direction='out', priority='-900')
    ET.SubElement(guarded, 'mac', match='no', srcmacaddr='$MAC')
    for mac in addresses:
        for direction, attribute in (('in', 'srcmacaddr'), ('out', 'dstmacaddr')):
            rule = ET.SubElement(root, 'rule', action='drop', direction=direction, priority='-890')
            ET.SubElement(rule, 'mac', **{attribute: mac})
    return ET.tostring(root, encoding='unicode')


def filter_rules(text, name):
    root = ET.fromstring(text)
    incoming = []
    for node in root.findall("rule[@action='drop'][@direction='in']/mac"):
        address = node.get('srcmacaddr')
        if address:
            incoming.append(address.lower())
    expected = ET.fromstring(filter_xml(name, sorted(incoming)))
    if (root.get('chain') != 'root' or root.get('name') != name or
            any(child.tag not in ('uuid', 'rule') for child in root)):
        raise ValueError('O filtro tem ajustes no editor avançado. Revise a definição para preservá-los.')

    def fields(rule):
        attrs = tuple(rule.get(key, '') for key in ('action', 'direction', 'priority'))
        matches = [(child.tag, sorted(child.attrib.items())) for child in rule]
        return attrs, matches

    if sorted(fields(rule) for rule in root.findall('rule')) != sorted(fields(rule) for rule in expected.findall('rule')):
        raise ValueError('A definição do filtro diverge das regras criadas por este painel.')
    return incoming


def find_adapter(root, mac):
    adapters = []
    for item in root.findall('devices/interface'):
        if item.find('mac') is not None and item.find('mac').get('address', '').lower() == mac:
            adapters.append(item)
    if len(adapters) != 1 or adapters[0].get('type') not in ('bridge', 'network'):
        raise ValueError('Selecione um adaptador dedicado a uma rede virtual ou ponte libvirt.')
    return adapters[0]


def network_identity(adapter):
    kind = adapter.get('type')
    source = adapter.find('source')
    return kind, source.get(kind, '') if source is not None else ''


def peers_for(manager, identifier, adapter):
    peers = []
    network = network_identity(adapter)
    if not network[1]:
        return peers
    for guest in manager.connection.listAllDomains(0):
        if guest.UUIDString() == identifier:
            continue
        for iface in ET.fromstring(guest.XMLDesc(0)).findall('devices/interface'):
            if network_identity(iface) != network or iface.find('mac') is None:
                continue
            value = iface.find('mac').get('address', '').lower()
            if MAC.fullmatch(value):
                peers.append({'id': guest.UUIDString(), 'name': guest.name(), 'mac': value})
    return sorted(peers, key=lambda row: (row['name'], row['mac']))


def review(manager, identifier, mac):
    adapter = find_adapter(ET.fromstring(manager.xml(identifier)), mac)
    ref = adapter.find('filterref')
    name = ref.get('filter', '') if ref is not None else ''
    advanced = bool(name and not managed_filter(identifier, mac, name))
    rules = []
    if name and not advanced:
        current = manager.connection.nwfilterLookupByName(name)
        rules = filter_rules(current.XMLDesc(0), name)
    return {'rules': rules, 'advanced': advanced, 'name': name,
            'active': bool(manager.domain(identifier).isActive()), 'peers': peers_for(manager, identifier, adapter),
            'adapter': ET.tostring(adapter, encoding='unicode')}


def cleanup(manager, name):
    try:
        for domain in manager.connection.listAllDomains(0):
            flags = (0, 2) if domain.isActive() and domain.isPersistent() else (0,)
            for flag in flags:
                root = ET.fromstring(domain.XMLDesc(flag))
                if any(ref.get('filter') == name for ref in root.findall('devices/interface/filterref')):
                    return False
        manager.connection.nwfilterLookupByName(name).undefine()
    except Exception:
        return False
    return True


def apply(manager, identifier, mac, expected, addresses):
    manager.editable(identifier)
    addresses = peer_addresses(addresses, mac)
    current = review(manager, identifier, mac)
    if current['advanced'] or current['adapter'] != expected:
        raise ValueError('A configuração do adaptador mudou ou usa outro filtro. Reabra a revisão.')
    root = ET.fromstring(manager.xml(identifier))
    adapter = find_adapter(root, mac)
    if ET.tostring(adapter, encoding='unicode') != expected:
        raise ValueError('O adaptador foi alterado antes da aplicação.')
    previous = current['name']
    old = adapter.find('filterref')
    if old is not None:
        adapter.remove(old)
    name = 'linuxbr-fw-' + uuid.UUID(identifier).hex + '-' + mac.replace(':', '') + '-' + uuid.uuid4().hex[:16]
    if addresses:
        manager.connection.nwfilterDefineXML(filter_xml(name, addresses))
        ET.SubElement(adapter, 'filterref', filter=name)
    try:
        manager.replace_xml(identifier, ET.tostring(root, encoding='unicode'))
    except Exception:
        if addresses:
            cleanup(manager, name)
        raise
    if previous:
        cleanup(manager, previous)


def address_on_agent(domain, mac, call):
    values = call(domain, 'guest-network-get-interfaces')
    for interface in values:
        if interface.get('hardware-address', '').lower() != mac:
            continue
        for ip in interface.get('ip-addresses', []):
            if ip.get('ip-address-type') != 'ipv4':
                continue
            address = ipaddress.IPv4Interface((ip['ip-address'], ip['prefix']))
            if address.ip.is_private and not (address.ip.is_loopback or address.ip.is_link_local or address.ip.is_unspecified):
                return address
    raise ValueError('O agente do convidado não informou endereço IPv4 privado para este adaptador.')


def peer_test(manager, identifier, mac, peer_id, peer_mac):
    from virtualization_guest_access import agent

    source, destination = manager.domain(identifier), manager.domain(peer_id)
    if not source.isActive() or not destination.isActive() or identifier == peer_id:
        raise ValueError('Inicie os dois convidados antes de conferir a comunicação.')
    origin = find_adapter(ET.fromstring(source.XMLDesc(0)), mac)
    target = find_adapter(ET.fromstring(destination.XMLDesc(0)), peer_mac)
    if network_identity(origin) != network_identity(target) or not network_identity(origin)[1]:
        raise ValueError('Os adaptadores precisam compartilhar a mesma rede ou ponte.')
    own_address = address_on_agent(source, mac, agent)
    peer = address_on_agent(destination, peer_mac, agent)
    if own_address.ip == peer.ip or peer.ip not in own_address.network or own_address.ip not in peer.network:
        raise ValueError('Os convidados não informam endereços distintos na mesma sub-rede IPv4.')
    started = agent(source, 'guest-exec', {'path': '/usr/bin/ping', 'arg': ['-n', '-c', '2', '-W', '2',
                    '-I', str(own_address.ip), str(peer.ip)], 'capture-output': False})
    deadline = time.monotonic() + 12
    while time.monotonic() < deadline:
        result = agent(source, 'guest-exec-status', {'pid': started['pid']})
        if result.get('exited'):
            code = result.get('exitcode')
            if code not in (0, 1):
                raise ValueError('O convidado não executou a verificação ICMP com sucesso.')
            return {'source': str(own_address.ip), 'peer': str(peer.ip), 'replies': code == 0,
                    'filter_active': bool(origin.find('filterref') is not None)}
        time.sleep(0.2)
    raise ValueError('O agente do convidado não informou o resultado da verificação no prazo.')
