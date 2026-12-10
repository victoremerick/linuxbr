"""Prepare a verified Linux BR image and offline guide on an existing Ventoy drive."""

import argparse
from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import tempfile

IMAGE = re.compile(r'linuxbr[-a-zA-Z0-9_.~+]{0,140}\.iso', re.I)
SHA256 = re.compile(r'[a-fA-F0-9]{64}')
RELEASE_IMAGE = re.compile(r'linuxbr-(?:(vm-server)-)?(\d+\.\d+\.\d+(?:[~-](?:alpha|beta|rc)[1-9]\d*)?)\.iso', re.I)
RELEASE_KEY = Path('/usr/share/keyrings/linuxbr-release-keyring.gpg')
FINGERPRINT = re.compile(r'[a-fA-F0-9]{40}|[a-fA-F0-9]{64}')
ISO_DESCRIPTOR_SIZE = 2048


def open_regular(path):
    source = os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC), 'rb')
    if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
        source.close()
        raise ValueError('Selecione um arquivo regular.')
    return source


def read_bounded(path, limit):
    with open_regular(path) as source:
        data = source.read(limit + 1)
    if not data or len(data) > limit:
        raise ValueError('Um arquivo de verificação está vazio ou excede o tamanho esperado.')
    return data


def verify_signature(manifest, signature, key, fingerprint):
    direct_trust = key is None
    if direct_trust:
        if not RELEASE_KEY.is_file():
            raise ValueError('A chave oficial não está instalada. Selecione uma chave pública e confira sua impressão digital por um canal confiável.')
        key = RELEASE_KEY
    elif not isinstance(fingerprint, str) or not FINGERPRINT.fullmatch(fingerprint):
        raise ValueError('Informe a impressão digital completa da chave de publicação.')
    with tempfile.TemporaryDirectory(prefix='linuxbr-verificacao-') as home:
        folder = Path(home)
        signed = folder / 'SHA256SUMS'
        detached = folder / 'SHA256SUMS.sig'
        public = folder / 'release-key'
        signed.write_bytes(manifest)
        detached.write_bytes(read_bounded(signature, 64 * 1024))
        public.write_bytes(read_bounded(key, 2 * 1024 * 1024))
        gpg = ['/usr/bin/gpg', '--no-options', '--batch', '--homedir', home, '--no-auto-key-retrieve']
        imported = subprocess.run(gpg + ['--import', str(public)], capture_output=True, timeout=15)
        if imported.returncode:
            raise ValueError('Não foi possível carregar a chave pública de publicação.')
        verified = subprocess.run(gpg + ['--status-fd', '1', '--verify', str(detached), str(signed)],
                                  capture_output=True, timeout=15, text=True, encoding='utf-8', errors='replace')
    invalid = {'BADSIG', 'EXPSIG', 'EXPKEYSIG', 'REVKEYSIG', 'ERRSIG', 'NO_PUBKEY', 'NODATA', 'KEYEXPIRED', 'SIGEXPIRED'}
    approved = set()
    for line in verified.stdout.splitlines():
        tokens = line.split()
        if len(tokens) >= 2 and tokens[0] == '[GNUPG:]':
            if tokens[1] in invalid:
                raise ValueError('A assinatura é inválida, desconhecida, vencida ou revogada.')
            if tokens[1] == 'VALIDSIG' and len(tokens) >= 11:
                signer = tokens[-1] if len(tokens) == 12 else tokens[2]
                if FINGERPRINT.fullmatch(signer) and tokens[9] in ('8', '9', '10', '11', '12', '14'):
                    approved.add(signer.upper())
    if verified.returncode or len(approved) != 1:
        raise ValueError('O manifesto precisa ter uma assinatura válida feita por uma chave conhecida.')
    signer, = approved
    if not direct_trust and not hmac.compare_digest(signer, fingerprint.upper()):
        raise ValueError('A chave que assinou o manifesto tem uma impressão digital diferente da informada.')
    return signer


def release_metadata(source, name):
    named = RELEASE_IMAGE.fullmatch(name)
    if not named:
        raise ValueError('Selecione a ISO completa com o nome publicado para a versão.')
    edition, version = named.groups()
    label = 'LINUXBR_VM_SERVER' if edition else 'LINUXBR'
    expected_label = (label + '_' + version).upper().translate(str.maketrans('.~-', '___'))[:32]
    source.seek(16 * ISO_DESCRIPTOR_SIZE)
    for _ in range(64):
        descriptor = source.read(ISO_DESCRIPTOR_SIZE)
        if len(descriptor) != ISO_DESCRIPTOR_SIZE or descriptor[1:7] != b'CD001\x01' or descriptor[0] == 255:
            break
        if descriptor[0] == 1:
            volume = descriptor[40:72].rstrip(b' \0')
            application = descriptor[574:702].rstrip(b' \0')
            application_expected = b'Linux BR VM Server' if edition else b'Linux BR Live'
            if volume != expected_label.encode('ascii') or application != application_expected:
                raise ValueError('A identificação interna da ISO não corresponde à edição ou à versão do arquivo.')
            return ('VM Server' if edition else 'Desktop'), version.lower().replace('~', '-')
    raise ValueError('Não foi possível ler a identificação da imagem ISO 9660.')


def verify_image(image, manifest, signature, key=None, fingerprint=None):
    sums = read_bounded(manifest, 1024 * 1024)
    signer = verify_signature(sums, signature, key, fingerprint)
    try:
        rows = [match[1].lower() for line in sums.decode('utf-8').splitlines()
                if (match := re.fullmatch(r'([a-fA-F0-9]{64}) [ *](.+)', line)) and match[2] == image.name]
    except UnicodeError:
        raise ValueError('O manifesto assinado tem um formato inválido.') from None
    if len(rows) != 1:
        raise ValueError('O manifesto não identifica unicamente a ISO completa. Em lançamentos divididos, use ORIGINAL-SHA256SUMS.')
    expected, = rows
    with open_regular(image) as source:
        edition, version = release_metadata(source, image.name)
        source.seek(0)
        observed = hashlib.file_digest(source, 'sha256').hexdigest()
    if not hmac.compare_digest(expected, observed):
        raise ValueError('O SHA-256 da imagem não corresponde ao manifesto assinado.')
    return dict(image=str(image), edition=edition, version=version, sha256=observed, signer=signer)


def ventoy_volumes(disks):
    result = []
    for disk in disks:
        if disk['type'] != 'disk' or disk.get('ro') or not (disk.get('rm') or disk.get('tran') == 'usb'):
            continue
        partitions = disk.get('children', [])
        ready = any(item.get('partn') == 2 and item.get('label') == 'VTOYEFI'
                    and item.get('fstype') == 'vfat' for item in partitions)
        if not ready:
            continue
        for volume in partitions:
            if volume.get('partn') != 1 or volume.get('ro'):
                continue
            for mount in volume.get('mountpoints') or []:
                if mount and Path(mount).is_absolute() and mount != '/' and not mount.startswith(('/boot', '/home')):
                    result.append((mount, volume['path']))
    return result


def destinations():
    try:
        lines = subprocess.check_output(['/usr/bin/lsblk', '--json', '--paths', '--output',
                                         'PATH,TYPE,FSTYPE,LABEL,MOUNTPOINTS,TRAN,RM,PARTN,RO'],
                                        timeout=6, text=True, errors='replace', stderr=subprocess.DEVNULL)
        return ventoy_volumes(json.loads(lines)['blockdevices'])
    except (OSError, subprocess.SubprocessError):
        return []


def edition_release():
    lines = Path('/etc/os-release').read_text(encoding='utf-8').splitlines()
    versions = [line.split('=', 1)[1].strip('"') for line in lines if line.startswith('PRETTY_NAME=')]
    return versions[0][:120] if versions else 'Linux BR'


def prepare(image, expected, drive):
    if not IMAGE.fullmatch(image.name) or not SHA256.fullmatch(expected):
        raise ValueError('Selecione uma ISO do Linux BR e informe o SHA-256 publicado na versão.')
    mount = drive.resolve(strict=True)
    if str(mount) not in dict(destinations()) or not os.path.ismount(mount) or (mount / '.ventoyignore').exists():
        raise ValueError('Escolha a partição principal montada de um pendrive Ventoy disponível para boot.')
    expected = expected.lower()
    release = edition_release()
    with open_regular(image) as source:
        source.seek(16 * 2048 + 1)
        if source.read(5) != b'CD001':
            raise ValueError('O arquivo selecionado não é uma imagem ISO 9660.')
        size = os.fstat(source.fileno()).st_size
        if shutil.disk_usage(mount).free < size + 2 * 1024 ** 2:
            raise ValueError('O pendrive não tem espaço livre para esta imagem.')
        source.seek(0)
        destination = Path(tempfile.mkdtemp(prefix='LinuxBR-Recuperacao-', dir=mount))
        temporary = destination / (image.name + '.parcial')
        guide = destination / 'LEIA-ME.txt'
        checksum = destination / 'SHA256SUMS'
        try:
            with temporary.open('xb') as target:
                shutil.copyfileobj(source, target, length=1024 ** 2)
                target.flush()
                os.fsync(target.fileno())
            with temporary.open('rb') as target:
                if hashlib.file_digest(target, 'sha256').hexdigest() != expected:
                    raise ValueError('O SHA-256 da cópia não corresponde ao publicado para a imagem.')
            guide.write_text(
                f'Linux BR · mídia de recuperação\nPreparada em {datetime.now():%d/%m/%Y %H:%M}\n'
                f'Sistema de origem: {release}\nImagem de recuperação: {image.name}\n\n'
                '1. Ejete o pendrive ao terminar e conecte-o ao equipamento desligado.\n'
                '2. No menu de boot do equipamento, escolha o pendrive no mesmo modo BIOS ou UEFI da instalação.\n'
                '3. No menu Ventoy, escolha a imagem da pasta LinuxBR-Recuperacao.\n'
                '4. Inicie em modo Live. Abra Recuperação para acessar o terminal, os discos, as cópias '
                'e os pontos de restauração.\n'
                '5. Para reinstalar, primeiro copie e confira os arquivos em outro disco.\n',
                encoding='utf-8')
            checksum.write_text(f'{expected}  {image.name}\n', encoding='ascii')
            temporary.rename(destination / image.name)
            return destination
        except (OSError, ValueError):
            for path in (temporary, guide, checksum):
                path.unlink(missing_ok=True)
            destination.rmdir()
            raise


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('image', type=Path)
    parser.add_argument('sha256')
    parser.add_argument('drive', type=Path)
    args = parser.parse_args()
    try:
        folder = prepare(args.image, args.sha256, args.drive)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f'{error}\n')
    print(f'Mídia preparada em {folder}\nEjete o pendrive depois de conferir os arquivos.')


if __name__ == '__main__':
    main()
