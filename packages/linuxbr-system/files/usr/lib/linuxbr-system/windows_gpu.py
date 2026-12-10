"""Choose a current graphics device and report DRM activity for a Steam app."""

import hashlib
import os
from pathlib import Path
import re


BUS_NAME = 'net.hadess.SwitcherooControl'
BUS_PATH = '/net/hadess/SwitcherooControl'
GPU_VARIABLES = {'DRI_PRIME', '__NV_PRIME_RENDER_OFFLOAD', '__NV_PRIME_RENDER_OFFLOAD_PROVIDER',
                 '__GLX_VENDOR_LIBRARY_NAME', '__VK_LAYER_NV_optimus', 'VK_DRIVER_FILES', 'VK_LOADER_DRIVERS_SELECT'}
VALUE = re.compile(r'[A-Za-z0-9_!:.+-]{1,128}')
GPU_ID = re.compile(r'[a-f0-9]{16}')
PCI_ID = re.compile(r'[0-9a-fA-F]{4}:[0-9a-fA-F]{2}:[0-9a-fA-F]{2}\.[0-7]')


def choices(rows):
    if not isinstance(rows, (list, tuple)) or len(rows) <= 1:
        return []
    cards = {}
    for row in rows:
        entries = row.get('Environment', [])
        if not isinstance(entries, (tuple, list)) or len(entries) % 2:
            continue
        variables = {str(key): str(value) for key, value in zip(entries[::2], entries[1::2])}
        if any(key not in GPU_VARIABLES or not VALUE.fullmatch(value) for key, value in variables.items()):
            continue
        default = bool(row.get('Default'))
        if not variables:
            if not default:
                continue
            variables = {'DRI_PRIME': '0'}
        name = ''.join(char for char in str(row.get('Name', '')) if char.isprintable()).strip()[:120]
        if not name:
            continue
        identifier = hashlib.sha256(repr(sorted(variables.items())).encode()).hexdigest()[:16]
        cards.setdefault(identifier, dict(id=identifier, name=name, default=default, variables=variables))
    return sorted(cards.values(), key=lambda card: (not card['default'], card['name'].casefold()))


def available():
    try:
        import dbus
    except ImportError:
        return []
    try:
        bus = dbus.SystemBus()
        properties = dbus.Interface(bus.get_object(BUS_NAME, BUS_PATH), 'org.freedesktop.DBus.Properties')
        return choices(properties.Get(BUS_NAME, 'GPUs', timeout=2))
    except dbus.DBusException:
        return []


def selection(identifier):
    for card in available():
        if card['id'] == identifier:
            return card['variables']
    raise ValueError('A GPU selecionada está indisponível. Selecione outra GPU ou use a escolha do sistema.')


def short_read(path, limit=65536):
    with path.open('rb') as source:
        return source.read(limit)


def steam_observed(identifier, proc=Path('/proc'), sysfs=Path('/sys/bus/pci/devices')):
    if not isinstance(identifier, str) or not re.fullmatch('[1-9][0-9]{0,11}', identifier):
        raise ValueError('Selecione um jogo Steam na biblioteca local.')
    observed = {}
    markers = {f'{key}={identifier}'.encode() for key in ('SteamAppId', 'SteamGameId')}
    for process in proc.iterdir():
        if not process.name.isdigit():
            continue
        try:
            if process.stat().st_uid != os.getuid() or markers.isdisjoint(short_read(process / 'environ', 1024**2).split(b'\0')):
                continue
            for descriptor in (process / 'fdinfo').iterdir():
                try:
                    info = short_read(descriptor, 8192).decode('ascii', 'replace')
                except OSError:
                    continue
                match = re.search(r'^drm-pdev:\s*(\S+)', info, re.M)
                if match and PCI_ID.fullmatch(match[1]):
                    used = bool(re.search(r'^drm-engine-\S+:\s*[1-9]\d*\s+ns\b', info, re.M))
                    observed[match[1]] = observed.get(match[1], False) or used
        except OSError:
            continue
    result = []
    for address, activity in sorted(observed.items()):
        try:
            vendor = short_read(sysfs / address / 'vendor', 32).decode('ascii').strip()
            device = short_read(sysfs / address / 'device', 32).decode('ascii').strip()
        except (OSError, UnicodeError):
            vendor = device = ''
        result.append(dict(address=address, vendor=vendor, device=device, activity=activity))
    return result
