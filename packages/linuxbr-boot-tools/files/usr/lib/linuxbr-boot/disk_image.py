#!/usr/bin/python3
"""Capture whole disks read-only and restore a verified image to a reviewed new disk."""

import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import select
import signal
import stat
import struct
import subprocess
import sys
import uuid


RAW = 'disk.raw'
MAP = 'disk.map'
MANIFEST = 'image.json'
ENV = {'PATH': '/usr/sbin:/usr/bin:/sbin:/bin', 'LC_ALL': 'C.UTF-8'}
DEVICE = re.compile(r'/dev/[A-Za-z0-9][A-Za-z0-9_.+-]{0,90}')
HEX = re.compile(r'[a-f0-9]{64}')
DIRECTION = os.O_CLOEXEC | os.O_NOFOLLOW
CHUNK = 4 * 1024 ** 2
BLKGETSIZE64 = 0x80081272
BLKSSZGET = 0x1268
BLKRRPART = 0x125f


def tools(program):
    options = {'sfdisk': '/usr/sbin/sfdisk', 'ddrescue': '/usr/bin/ddrescue', 'setfacl': '/usr/bin/setfacl'}
    path = options[program]
    if not Path(path).is_file():
        raise ValueError('Instale a ferramenta ' + program + ' para usar esta operação.')
    return path


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def identifier(disk):
    serial, wwn = disk.get('serial'), disk.get('wwn')
    if not any(isinstance(value, str) and len(value.strip()) >= 4 for value in (serial, wwn)):
        return None
    identity = {key: disk.get(key) for key in ('serial', 'wwn', 'model', 'size', 'log-sec')}
    return digest(identity)


def mounted(node):
    return bool(any(node.get('mountpoints') or []))


def inventory():
    raw = subprocess.check_output(['/usr/bin/lsblk', '--json', '--bytes', '--paths', '--tree', '--output',
        'PATH,NAME,TYPE,SIZE,RO,LOG-SEC,MODEL,SERIAL,WWN,MAJ:MIN,PTTYPE,PARTUUID,FSTYPE,MOUNTPOINTS'],
        text=True, timeout=15, env=ENV)
    disks = []
    for value in json.loads(raw)['blockdevices']:
        path = value.get('path')
        if value.get('type') != 'disk' or not isinstance(path, str) or not DEVICE.fullmatch(path):
            continue
        children = value.get('children', [])
        busy = mounted(value) or any(child['type'] != 'part' or mounted(child) or child.get('children')
                                     for child in children)
        properties = {key: value.get(key) for key in ('path', 'size', 'ro', 'log-sec', 'model', 'serial', 'wwn', 'maj:min', 'pttype')}
        properties['parts'] = [{key: child.get(key) for key in ('path', 'size', 'partuuid', 'fstype', 'maj:min')}
                               for child in children]
        properties['hardware'] = identifier(properties)
        properties['busy'] = busy
        disks.append(properties)
    return disks


def disk_for(path, writable):
    if not DEVICE.fullmatch(path):
        raise ValueError('Selecione um disco inteiro da lista.')
    items = inventory()
    device = next((item for item in items if item['path'] == path), None)
    if not device or device['busy'] or writable and device['ro']:
        raise ValueError('Use um disco inteiro disponível com todas as partições desmontadas.')
    if (not device['hardware'] or sum(item['hardware'] == device['hardware'] for item in items) != 1 or
            type(device['size']) is not int or device['size'] <= 0 or device['log-sec'] not in (512, 1024, 2048, 4096)):
        raise ValueError('O disco precisa ter uma identidade física única e uma geometria reconhecida.')
    return device


@contextmanager
def held_disk(device, writable):
    flags = os.O_RDWR if writable else os.O_RDONLY
    descriptor = os.open(device['path'], flags | DIRECTION | os.O_EXCL | os.O_NONBLOCK)
    try:
        opened = os.fstat(descriptor)
        number = f'{os.major(opened.st_rdev)}:{os.minor(opened.st_rdev)}'
        if not stat.S_ISBLK(opened.st_mode) or number != device['maj:min'] or disk_for(device['path'], writable) != device:
            raise ValueError('A identidade, o uso ou o particionamento do disco mudou. Confira a seleção.')
        size = struct.unpack('=Q', fcntl.ioctl(descriptor, BLKGETSIZE64, bytes(8)))[0]
        sector = struct.unpack('=I', fcntl.ioctl(descriptor, BLKSSZGET, bytes(4)))[0]
        if (size, sector) != (device['size'], device['log-sec']):
            raise ValueError('A capacidade ou o tamanho do setor mudou na abertura do disco.')
        yield descriptor
    finally:
        os.close(descriptor)


@contextmanager
def image_folder(path, control=False):
    fd = os.open(path, os.O_RDONLY | DIRECTION | os.O_DIRECTORY)
    try:
        info = os.fstat(fd)
        if info.st_uid != 0 or info.st_mode & 0o022:
            raise ValueError('Use a pasta de imagem protegida criada por esta ferramenta.')
        if control:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        else:
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        yield fd
    except BlockingIOError as error:
        raise ValueError('A imagem está sendo criada, usada ou restaurada por outra sessão.') from error
    finally:
        os.close(fd)


def image_file(folder, name, flags=os.O_RDONLY):
    fd = os.open(name, flags | DIRECTION | os.O_NONBLOCK, 0o600, dir_fd=folder)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_uid != 0 or info.st_mode & 0o022:
        os.close(fd)
        raise ValueError('A imagem contém um arquivo sem proteção administrativa ou um link.')
    return fd


def save_manifest(folder, data):
    name = '.image-' + uuid.uuid4().hex
    try:
        fd = os.open(name, os.O_CREAT | os.O_EXCL | os.O_WRONLY | DIRECTION, 0o600, dir_fd=folder)
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(data, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, MANIFEST, src_dir_fd=folder, dst_dir_fd=folder)
        os.fsync(folder)
    finally:
        try:
            os.unlink(name, dir_fd=folder)
        except FileNotFoundError:
            pass


def load_manifest(folder):
    with os.fdopen(image_file(folder, MANIFEST), 'rb') as stream:
        raw = stream.read(262145)
    if len(raw) > 262144:
        raise ValueError('O manifesto da imagem excede o limite suportado.')
    data = json.loads(raw)
    source = data.get('source') if isinstance(data, dict) else None
    if (not isinstance(source, dict) or type(data.get('schema')) is not int or data['schema'] != 1 or
            type(data.get('complete')) is not bool or type(source.get('size')) is not int or source['size'] <= 0 or
            source.get('log-sec') not in (512, 1024, 2048, 4096) or identifier(source) != source.get('hardware') or
            not isinstance(source.get('hardware'), str) or not HEX.fullmatch(source['hardware'])):
        raise ValueError('O manifesto da imagem está inválido.')
    return data


def disk_numbers(device):
    return {device['maj:min'], *(item['maj:min'] for item in device['parts'])}


def mounts_on_disk(folder, device):
    number = os.fstat(folder).st_dev
    return f'{os.major(number)}:{os.minor(number)}' in disk_numbers(device)


def layout(descriptor, sector, total):
    command = [tools('sfdisk'), '--json', '--sector-size', str(sector), f'/proc/self/fd/{descriptor}']
    checked = subprocess.run(command, pass_fds=(descriptor,), capture_output=True,
                             check=False, timeout=15, env=ENV)
    if checked.returncode:
        return None
    table = json.loads(checked.stdout).get('partitiontable', {})
    parts = table.get('partitions', [])
    if table.get('label') not in ('gpt', 'dos') or table.get('sectorsize', sector) != sector or len(parts) > 256:
        return None
    choices = []
    for item in parts:
        start, size = item.get('start'), item.get('size')
        if type(start) is not int or type(size) is not int or not 0 < start < start + size <= total // sector:
            return None
        choices.append({key: item[key] for key in ('start', 'size', 'name', 'type', 'uuid') if key in item})
    return {'label': table['label'], 'id': table.get('id'), 'parts': choices}


def map_status(folder, limit):
    counts = {'+': 0, '-': 0, '?': 0, '*': 0, '/': 0}
    with os.fdopen(image_file(folder, MAP), 'r', encoding='ascii') as stream:
        if os.fstat(stream.fileno()).st_size > 128 * 1024 ** 2:
            raise ValueError('O mapa atingiu o tamanho máximo desta ferramenta.')
        position = 0
        header = False
        for row in stream:
            row = row.split('#', 1)[0].split()
            if not row:
                continue
            if not header:
                if len(row) < 2 or row[1] not in '?*/-+FG':
                    raise ValueError('Estado inicial do mapa ddrescue inválido.')
                header = True
                continue
            if len(row) != 3 or row[2] not in counts:
                raise ValueError('Intervalo do mapa ddrescue inválido.')
            start, size = int(row[0], 0), int(row[1], 0)
            if start != position or size < 0 or position + size > limit:
                raise ValueError('O mapa não corresponde à capacidade ou à sequência do disco.')
            position += size
            counts[row[2]] += size
    if not header or position != limit:
        raise ValueError('O mapa recuperado não cobre a imagem inteira.')
    return {'rescued': counts['+'], 'bad': counts['-'], 'pending': counts['?'] + counts['*'] + counts['/']}


def rescue_args(origin, folder, size, sector, retry):
    command = [tools('ddrescue'), '--sparse', '--sector-size=' + str(sector), '--size=' + str(size),
               '--timeout=90', '--retry-passes=1' if retry else '--no-scrape']
    return [*command, f'/proc/self/fd/{origin}', f'/proc/self/fd/{folder}/{RAW}', f'/proc/self/fd/{folder}/{MAP}']


def access_for_operator(folder):
    uid = os.environ.get('PKEXEC_UID') or os.environ.get('SUDO_UID') or ''
    if not re.fullmatch(r'[1-9][0-9]{0,9}', uid) or not Path('/usr/bin/setfacl').is_file():
        return
    names = [name for name in (RAW, MAP, MANIFEST) if (Path(f'/proc/self/fd/{folder}') / name).is_file()]
    command = [tools('setfacl'), '-m', 'u:' + uid + ':rX', '--', f'/proc/self/fd/{folder}',
               *(f'/proc/self/fd/{folder}/{name}' for name in names)]
    executed = subprocess.run(command, pass_fds=(folder,), timeout=15, check=False, env=ENV)
    if executed.returncode:
        print('A cópia ficou protegida para uso administrativo neste volume.', file=sys.stderr)


def sha256_file(descriptor, length):
    os.lseek(descriptor, 0, os.SEEK_SET)
    checksum = hashlib.sha256()
    remaining = length
    while remaining:
        data = os.read(descriptor, min(CHUNK, remaining))
        if not data:
            raise ValueError('Leitura incompleta durante a conferência SHA-256.')
        checksum.update(data)
        remaining -= len(data)
    return checksum.hexdigest()


def rescue_process(origin, destination, size, sector, retry, piped):
    with subprocess.Popen(rescue_args(origin, destination, size, sector, retry),
                          stdin=subprocess.DEVNULL, pass_fds=(origin, destination), env=ENV, umask=0o077) as process:
        if not piped:
            return process.wait()
        control = sys.stdin.fileno()
        while process.poll() is None:
            if not select.select([control], [], [], 0.4)[0]:
                continue
            data = os.read(control, 64)
            if b'pause' in data:
                process.send_signal(signal.SIGINT)
                return process.wait()
            if not data:
                return process.wait()
        return process.returncode


def capture(device, folder, resume=False, retry=False, piped=False):
    selected = disk_for(device, False)
    tools('ddrescue')
    tools('sfdisk')
    if not resume:
        parent = os.open(folder.parent, os.O_RDONLY | DIRECTION | os.O_DIRECTORY)
        try:
            if mounts_on_disk(parent, selected):
                raise ValueError('Escolha outro disco para guardar a imagem e o mapa.')
            os.mkdir(folder.name, mode=0o700, dir_fd=parent)
        finally:
            os.close(parent)
    with image_folder(folder, control=True) as destination, held_disk(selected, False) as origin:
        if mounts_on_disk(destination, selected):
            raise ValueError('A imagem precisa ficar em outro disco.')
        size = selected['size']
        sector = selected['log-sec']
        if resume:
            data = load_manifest(destination)
            if data['source']['hardware'] != selected['hardware'] or data['complete']:
                raise ValueError('A origem mudou ou a imagem já está completa.')
            image = image_file(destination, RAW, os.O_RDWR)
            if os.fstat(image).st_size != size:
                os.close(image)
                raise ValueError('O tamanho da imagem existente deixou de corresponder ao original.')
            try:
                map_status(destination, size)
            except Exception:
                os.close(image)
                raise
        else:
            data = {'schema': 1, 'source': selected, 'complete': False,
                    'created': datetime.now(timezone.utc).isoformat()}
            image = image_file(destination, RAW, os.O_RDWR | os.O_CREAT | os.O_EXCL)
            os.ftruncate(image, size)
            save_manifest(destination, data)
        try:
            os.fchmod(image, 0o600)
            result = rescue_process(origin, destination, size, sector, retry, piped)
            os.fsync(image)
            data['map'] = map_status(destination, size)
            data['complete'] = result == 0 and data['map']['rescued'] == size
            data['layout'] = layout(image, sector, size) if data['complete'] else None
            if data['complete']:
                data['sha256'] = sha256_file(image, size)
            save_manifest(destination, data)
            return data
        finally:
            os.close(image)
            access_for_operator(destination)


def complete_image(folder, verify):
    data = load_manifest(folder)
    size = data['source']['size']
    sector = data['source']['log-sec']
    if (not data['complete'] or not isinstance(data.get('sha256'), str) or not HEX.fullmatch(data['sha256']) or
            map_status(folder, size)['rescued'] != size):
        raise ValueError('A restauração exige uma imagem completa, com todos os setores recuperados.')
    descriptor = image_file(folder, RAW)
    try:
        if os.fstat(descriptor).st_size != size:
            raise ValueError('A capacidade do arquivo de imagem mudou.')
        if verify and sha256_file(descriptor, size) != data['sha256']:
            raise ValueError('O SHA-256 da imagem não corresponde ao manifesto.')
        parsed = layout(descriptor, sector, size)
        if parsed is None or not parsed['parts'] or parsed != data.get('layout'):
            raise ValueError('A tabela de partições da imagem mudou ou exige inspeção manual.')
        return descriptor, data
    except Exception:
        os.close(descriptor)
        raise


def choose_target(data, device):
    source = data['source']
    if (source['size'], source['log-sec']) != (device['size'], device['log-sec']):
        raise ValueError('Escolha um disco novo com a mesma capacidade e o mesmo setor lógico da imagem.')
    if source['hardware'] == device['hardware']:
        raise ValueError('Selecione um disco novo diferente do disco de origem da imagem.')
    return digest({'image': data['sha256'], 'target': device, 'layout': data['layout']})


def copy_image(source, target, size):
    os.lseek(source, 0, os.SEEK_SET)
    os.lseek(target, 0, os.SEEK_SET)
    left = size
    last = -1
    while left:
        content = os.read(source, min(left, CHUNK))
        if not content:
            raise ValueError('A imagem terminou antes da capacidade revisada.')
        view = memoryview(content)
        while view:
            written = os.write(target, view)
            if not written:
                raise ValueError('O disco deixou de aceitar dados durante a restauração.')
            view = view[written:]
        left -= len(content)
        percent = 100 - int(100 * left / size)
        if percent // 5 != last:
            print(f'Restauração · {percent}% gravado', flush=True)
            last = percent // 5
    os.fsync(target)


def restore(folder, device, expected=None):
    selected = disk_for(device, True)
    with image_folder(folder) as image:
        if mounts_on_disk(image, selected):
            raise ValueError('O local da imagem está no disco escolhido para restauração.')
        source, data = complete_image(image, bool(expected))
        try:
            receipt = choose_target(data, selected)
            report = {'source': data['source'], 'target': selected, 'layout': data['layout'], 'confirmation': receipt}
            if expected:
                if receipt != expected:
                    raise ValueError('O disco ou a imagem mudou desde a prévia. Revise novamente.')
                with held_disk(selected, True) as target:
                    copy_image(source, target, selected['size'])
                    print('Conferindo o conteúdo gravado…', flush=True)
                    if sha256_file(target, selected['size']) != data['sha256']:
                        raise ValueError('O destino foi gravado, mas a leitura de verificação encontrou divergências.')
                    try:
                        fcntl.ioctl(target, BLKRRPART)
                    except OSError:
                        print('Reabra a sessão de recuperação ou reconecte o destino para atualizar a tabela de partições.')
                report['verified'] = True
            return report
        finally:
            os.close(source)


def main():
    parser = argparse.ArgumentParser(description='Imagens de discos e recuperação do sistema Linux BR')
    parser.add_argument('action', choices=('devices', 'capture', 'resume', 'review', 'restore'))
    parser.add_argument('--device')
    parser.add_argument('--folder', type=Path)
    parser.add_argument('--confirm')
    parser.add_argument('--retry-read', action='store_true')
    parser.add_argument('--pipe-control', action='store_true')
    args = parser.parse_args()
    try:
        if args.action == 'devices':
            print(json.dumps(inventory(), ensure_ascii=False))
            return
        if args.device is None or args.folder is None or not args.folder.is_absolute():
            raise ValueError('Selecione um disco e uma pasta de imagem absoluta.')
        if args.action != 'review' and os.geteuid() != 0:
            raise ValueError('A operação requer autenticação administrativa.')
        if args.action in ('capture', 'resume'):
            result = capture(args.device, args.folder, args.action == 'resume', args.retry_read, args.pipe_control)
            mapping = result['map']
            print(f"Resgatados {mapping['rescued']} bytes · erros {mapping['bad']} · pendentes {mapping['pending']}.")
            print('Imagem completa conferida.' if result['complete'] else 'Imagem parcial e mapa salvos para retomar.')
        elif args.action == 'review':
            print(json.dumps(restore(args.folder, args.device), ensure_ascii=False))
        elif args.confirm and HEX.fullmatch(args.confirm):
            restore(args.folder, args.device, args.confirm)
            print('Disco novo restaurado e conferido por SHA-256.')
        else:
            raise ValueError('Revise a identidade do novo disco antes de confirmar a escrita.')
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
