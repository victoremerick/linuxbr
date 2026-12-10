#!/usr/bin/python3
"""Start an isolated QEMU rehearsal with an ephemeral writable layer."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from disk_image import complete_image, image_folder


def program(name):
    found = shutil.which(name)
    if not found:
        raise ValueError('Ative o componente de máquinas virtuais para iniciar o ensaio.')
    return found


def firmware_files(folder):
    for suffix in ('_4M', ''):
        base = Path('/usr/share/OVMF')
        code, variables = base / f'OVMF_CODE{suffix}.fd', base / f'OVMF_VARS{suffix}.fd'
        if code.is_file() and variables.is_file():
            writable = folder / 'uefi.fd'
            shutil.copyfile(variables, writable)
            return code, writable
    raise ValueError('O firmware UEFI OVMF não está instalado para o ensaio.')


def block_file(name, path, driver, readonly):
    return json.dumps({'node-name': name, 'driver': driver, 'read-only': readonly,
                       'file': {'driver': 'file', 'filename': str(path), 'read-only': readonly}})


def machine_args(image, firmware, interface, sector, acceleration, uefi_files=None):
    if firmware not in ('uefi', 'bios') or interface not in ('sata', 'virtio') or acceleration not in ('kvm', 'tcg'):
        raise ValueError('Configuração de ensaio inválida.')
    if sector not in (512, 1024, 2048, 4096):
        raise ValueError('Setor lógico de ensaio inválido.')
    args = ['-no-user-config', '-nodefaults', '-machine', 'q35', '-accel', acceleration,
            '-m', '3072', '-smp', '2', '-nic', 'none', '-monitor', 'none', '-serial', 'none',
            '-display', 'gtk', '-device', 'VGA', '-sandbox', 'on', '-name', 'Linux BR - Ensaio isolado',
            '-blockdev', block_file('recoverable', image, 'qcow2', False)]
    device = ('ide-hd,bus=ide.0' if interface == 'sata' else 'virtio-blk-pci')
    args += ['-device', f'{device},drive=recoverable,logical_block_size={sector},physical_block_size={sector}']
    if firmware == 'uefi':
        if uefi_files is None:
            raise ValueError('O firmware UEFI não está disponível.')
        for unit, path in enumerate(uefi_files):
            flag = ',readonly=on' if unit == 0 else ''
            args += ['-drive', f'if=pflash,unit={unit},format=raw,file={path}{flag}']
    return args


def rehearse(path, firmware, interface):
    if os.geteuid() == 0:
        raise ValueError('Abra o ensaio na sessão normal da pessoa que vai validar a VM.')
    qemu_img = program('qemu-img')
    qemu_system = program('qemu-system-x86_64')
    with image_folder(path) as folder:
        descriptor, manifest = complete_image(folder, True)
        try:
            with tempfile.TemporaryDirectory(prefix='linuxbr-disk-rehearsal-', dir='/var/tmp') as directory:
                work = Path(directory)
                overlay = work / 'rehearsal.qcow2'
                procfd = f'/proc/self/fd/{descriptor}'
                subprocess.run([qemu_img, 'create', '-q', '-f', 'qcow2', '-F', 'raw', '-b', procfd, str(overlay)],
                               pass_fds=(descriptor,), timeout=30, check=True)
                efi = firmware_files(work) if firmware == 'uefi' else None
                accelerator = 'kvm' if os.access('/dev/kvm', os.R_OK | os.W_OK) else 'tcg'
                arguments = machine_args(overlay, firmware, interface, manifest['source']['log-sec'], accelerator, efi)
                print('Imagem conferida. Aguarde a janela da VM e verifique o login e os serviços selecionados.', flush=True)
                subprocess.run([qemu_system, *arguments], pass_fds=(descriptor,), check=True)
        finally:
            os.close(descriptor)
    return manifest['sha256']


def main():
    parser = argparse.ArgumentParser(description='Ensaiar o boot da imagem em máquina virtual isolada')
    parser.add_argument('--folder', type=Path, required=True)
    parser.add_argument('--firmware', choices=('uefi', 'bios'), default='uefi')
    parser.add_argument('--interface', choices=('sata', 'virtio'), default='sata')
    args = parser.parse_args()
    try:
        stamp = rehearse(args.folder, args.firmware, args.interface)
        print('SHA-256 da imagem · ' + stamp)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f'O ensaio não pôde ser concluído. {error}\n')


if __name__ == '__main__':
    main()
