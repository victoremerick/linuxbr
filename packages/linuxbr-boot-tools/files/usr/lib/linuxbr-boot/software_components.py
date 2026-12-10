#!/usr/bin/python3
"""Export the installed system package inventory as a CycloneDX SBOM."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile
import uuid


FIELDS = ('db:Status-Status', 'Package', 'Version', 'Architecture', 'source:Package',
          'source:Version', 'Section', 'Origin', 'Maintainer')
PACKAGE = re.compile(r'[a-z0-9][a-z0-9+.-]{1,199}')
VERSION = re.compile(r'[0-9][A-Za-z0-9.+~:-]{0,199}')
ARCH = re.compile(r'[a-z0-9][a-z0-9-]{0,29}')


def components(raw):
    items = {}
    for line in raw.splitlines():
        if not line.startswith('installed\t'):
            continue
        fields = line.split('\t')
        if len(fields) != len(FIELDS):
            raise ValueError('O banco de pacotes informou um componente incompleto.')
        _, package, version, arch, source, source_version, section, origin, maintainer = fields
        if (not PACKAGE.fullmatch(package) or not VERSION.fullmatch(version) or not ARCH.fullmatch(arch) or
                not PACKAGE.fullmatch(source) or not VERSION.fullmatch(source_version) or (package, arch) in items):
            raise ValueError('O banco de pacotes informou um componente inválido ou duplicado.')
        info = {'dpkg:architecture': arch, 'dpkg:source:package': source, 'dpkg:source:version': source_version,
                'dpkg:section': section, 'dpkg:origin': origin, 'dpkg:maintainer': maintainer}
        items[package, arch] = {'type': 'library' if section.rsplit('/', 1)[-1] in ('libs', 'oldlibs') else 'application',
                               'bom-ref': f'deb:{package}:{arch}', 'name': package, 'version': version,
                               'properties': [{'name': key, 'value': value} for key, value in info.items() if value]}
    if not items:
        raise ValueError('Nenhum pacote concluído consta do banco de pacotes.')
    return [items[key] for key in sorted(items)]


def inventory():
    fields = '\\t'.join('${' + field + '}' for field in FIELDS) + '\\n'
    raw = subprocess.check_output(['/usr/bin/dpkg-query', '--show', '--showformat=' + fields],
                                  env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C.UTF-8'}, text=True, timeout=20)
    items = components(raw)
    timestamp = datetime.now(timezone.utc).isoformat(timespec='seconds')
    release = next((item for item in items if item['name'] == 'linuxbr-release'), None)
    metadata = {'timestamp': timestamp,
                'properties': [{'name': 'linuxbr:inventory:scope', 'value': 'installed-dpkg-packages'}]}
    if release:
        metadata['component'] = {'type': 'operating-system', 'name': 'Linux BR', 'version': release['version']}
    return {'$schema': 'http://cyclonedx.org/schema/bom-1.6.schema.json', 'bomFormat': 'CycloneDX',
            'specVersion': '1.6', 'serialNumber': uuid.uuid4().urn, 'version': 1, 'metadata': metadata,
            'components': items}


def export(path, replace=False):
    data = inventory()
    with tempfile.NamedTemporaryFile(mode='w', encoding='utf-8', dir=path.parent, prefix='.sbom-', delete=False) as output:
        temporary = Path(output.name)
        try:
            json.dump(data, output, ensure_ascii=False, indent=2)
            output.write('\n')
            output.flush()
            os.fsync(output.fileno())
            if replace:
                os.replace(temporary, path)
            else:
                os.link(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
    return len(data['components'])


def main():
    parser = argparse.ArgumentParser(description='Exportar componentes instalados do Linux BR')
    parser.add_argument('destination', type=Path)
    parser.add_argument('--replace-confirmed', action='store_true')
    args = parser.parse_args()
    try:
        total = export(args.destination, args.replace_confirmed)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f'Inventário não exportado. {error}\n')
    print(f'{total} pacotes instalados exportados em CycloneDX 1.6.')


if __name__ == '__main__':
    main()
