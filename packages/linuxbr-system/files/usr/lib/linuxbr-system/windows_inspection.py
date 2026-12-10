"""Read installer metadata without starting Wine or the installer."""

import hashlib
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import tempfile

from windows_runner import bounded_tool_output


MACHINE = {0x014C: 'x86 (32 bits)', 0x8664: 'x64 (64 bits)', 0xAA64: 'ARM64',
           0x01C4: 'ARM (32 bits)', 0x0200: 'Itanium'}
MSI_PLATFORM = {'intel': 'x86 (32 bits)', 'x64': 'x64 (64 bits)', 'amd64': 'x64 (64 bits)',
                'intel64': 'Itanium', 'arm': 'ARM (32 bits)', 'arm64': 'ARM64'}
MSI_MAGIC = bytes.fromhex('d0cf11e0a1b11ae1')


def label(value):
    if isinstance(value, bytes):
        value = value.decode('utf-8', 'replace')
    return ''.join(char for char in str(value or '') if char.isprintable()).strip()[:240]


def command(program, arguments, descriptor=None, max_bytes=512 * 1024):
    executable = shutil.which(program)
    if not executable:
        return None
    return bounded_tool_output([executable, *arguments], max_bytes, 10,
                               pass_fds=(descriptor,) if descriptor is not None else (),
                               env=dict(os.environ, LC_ALL='C.UTF-8'))


def exe_metadata(source, size):
    header = source.read(64)
    if len(header) != 64 or header[:2] != b'MZ':
        raise ValueError('O arquivo não contém um executável Windows PE.')
    offset, = struct.unpack_from('<I', header, 60)
    if offset < 64 or offset > size - 24:
        raise ValueError('O cabeçalho PE está incompleto.')
    source.seek(offset)
    coff = source.read(24)
    if coff[:4] != b'PE\0\0':
        raise ValueError('O arquivo não contém um executável Windows PE.')
    machine, = struct.unpack_from('<H', coff, 4)
    optional_length, = struct.unpack_from('<H', coff, 20)
    optional = source.read(optional_length)
    optional_magic = optional[:2]
    directory = {b'\x0b\x01': 96, b'\x0b\x02': 112}.get(optional_magic)
    signature = 'indisponível'
    if directory is not None and len(optional) >= directory:
        count, = struct.unpack_from('<I', optional, directory - 4)
        if count <= 4:
            signature = 'ausente'
        elif len(optional) >= directory + 40:
            start, length = struct.unpack_from('<II', optional, directory + 32)
            if not length and not start:
                signature = 'ausente'
            elif start and length >= 8 and start <= size - length:
                source.seek(start)
                certificate = source.read(8)
                entry_size, revision, kind = struct.unpack('<IHH', certificate)
                if 8 < entry_size <= length and revision in (0x100, 0x200) and kind == 2:
                    signature = 'encontrada'
    data = dict(architecture=MACHINE.get(machine, f'Desconhecida (0x{machine:04x})'), signature=signature)
    try:
        import pefile
    except ImportError:
        return data
    filename = f'/proc/self/fd/{source.fileno()}'
    try:
        with pefile.PE(name=filename, fast_load=True) as binary:
            binary.parse_data_directories(directories=[pefile.DIRECTORY_ENTRY['IMAGE_DIRECTORY_ENTRY_RESOURCE']])
            fixed = getattr(binary, 'VS_FIXEDFILEINFO', [])
            if fixed and fixed[0].Signature == 0xFEEF04BD:
                version_ms, version_ls = fixed[0].FileVersionMS, fixed[0].FileVersionLS
                data['version'] = '.'.join(str(value) for value in (version_ms >> 16, version_ms & 0xffff,
                                                                    version_ls >> 16, version_ls & 0xffff))
            for block in getattr(binary, 'FileInfo', []):
                for item in block:
                    for strings in getattr(item, 'StringTable', []):
                        for key, field in ((b'ProductName', 'name'), (b'CompanyName', 'publisher'), (b'FileVersion', 'version')):
                            value = label(strings.entries.get(key))
                            if value:
                                data.setdefault(field, value)
    except (OSError, ValueError, IndexError, struct.error, pefile.PEFormatError):
        pass
    return data


def msi_metadata(source):
    if source.read(8) != MSI_MAGIC:
        raise ValueError('O arquivo não contém um instalador MSI.')
    fd = source.fileno()
    path = f'/proc/self/fd/{fd}'
    template = command('msiinfo', ['suminfo', path], fd)
    table = command('msiinfo', ['export', path, 'Property'], fd)
    streams = command('msiinfo', ['streams', path], fd)
    if template is None and table is None and streams is None and shutil.which('msiinfo'):
        raise ValueError('A estrutura do banco de dados do instalador MSI não pôde ser lida.')
    data = {'signature': ('encontrada' if re.search(rb'(?m)^\x05?DigitalSignature\r?$', streams) else 'ausente')
            if streams is not None else 'indisponível'}
    for line in (template or b'').splitlines():
        if line.lower().startswith(b'template:'):
            platform = line.partition(b':')[2].partition(b';')[0].decode('ascii', 'ignore').strip().lower() or 'intel'
            data['architecture'] = MSI_PLATFORM.get(platform, 'Desconhecida')
            break
    properties = {b'ProductName': 'name', b'ProductVersion': 'version', b'Manufacturer': 'publisher'}
    for line in (table or b'').splitlines():
        key, _, value = line.partition(b'\t')
        if key in properties and value:
            data[properties[key]] = label(value)
    return data


def certificate_metadata(source, state):
    if state == 'ausente' or not shutil.which('osslsigncode'):
        return state, []
    fd = source.fileno()
    with tempfile.TemporaryDirectory(prefix='linuxbr-authenticode-') as name:
        signature = Path(name) / 'signature.p7b'
        command('osslsigncode', ['extract-signature', '-in', f'/proc/self/fd/{fd}', '-out', str(signature)], fd)
        if not signature.is_file() or signature.stat().st_size > 4 * 1024**2:
            return state, []
        metadata = command('openssl', ['pkcs7', '-inform', 'DER', '-in', str(signature), '-print_certs', '-noout'])
    if not metadata:
        return 'encontrada', []
    return 'encontrada', [label(line) for line in metadata.splitlines()
                          if line.startswith((b'subject=', b'issuer='))][:16]


def identify(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def inspect_installer(filename):
    path = Path(filename).expanduser().resolve(strict=True)
    kind = path.suffix.lower()
    if kind not in ('.exe', '.msi'):
        raise ValueError('Selecione um instalador EXE ou MSI.')
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC), 'rb') as source:
        before = os.fstat(source.fileno())
        if not stat.S_ISREG(before.st_mode):
            raise ValueError('Selecione um arquivo de instalador regular.')
        record = exe_metadata(source, before.st_size) if kind == '.exe' else msi_metadata(source)
        record['signature'], record['certificates'] = certificate_metadata(source, record['signature'])
        source.seek(0)
        record['sha256'] = hashlib.file_digest(source, 'sha256').hexdigest()
        if identify(os.fstat(source.fileno())) != identify(before) or identify(path.stat()) != identify(before):
            raise ValueError('O arquivo mudou durante a inspeção. Selecione-o novamente.')
    record.update(path=str(path), format=kind[1:].upper(), size=before.st_size)
    return record
