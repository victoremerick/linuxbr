"""Add and verify the chosen recovery key on the new LUKS volumes."""

from contextlib import ExitStack, contextmanager
import json
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import uuid


KEY_FORMAT = re.compile(r'(?:[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{4}-){7}[23456789ABCDEFGHJKLMNPQRSTUVWXYZ]{4}')


def cryptsetup(arguments, descriptors):
    return subprocess.run(['/usr/sbin/cryptsetup', '--batch-mode', *arguments], pass_fds=descriptors,
                          capture_output=True, timeout=90)


def descriptor_path(descriptor):
    return f'/proc/self/fd/{descriptor}'


@contextmanager
def secret(value):
    descriptor = os.memfd_create('linuxbr-luks', os.MFD_CLOEXEC)
    try:
        os.write(descriptor, value.encode('utf-8'))
        os.lseek(descriptor, 0, os.SEEK_SET)
        yield descriptor
    finally:
        os.close(descriptor)


def open_volume(path):
    target = Path(path).resolve(strict=True)
    if not target.is_relative_to('/dev'):
        raise ValueError('O caminho do volume é inválido.')
    descriptor = os.open(target, os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK)
    if not stat.S_ISBLK(os.fstat(descriptor).st_mode):
        os.close(descriptor)
        raise ValueError('O volume não é um dispositivo de bloco.')
    return descriptor


def provision(value):
    key = value['recovery_key']
    volumes = value['volumes']
    if not KEY_FORMAT.fullmatch(key) or not isinstance(volumes, list) or not 1 <= len(volumes) <= 16:
        raise ValueError('O plano de recuperação é inválido.')
    devices = set()
    with ExitStack() as stack:
        planned = []
        for volume in volumes:
            expected = str(uuid.UUID(volume['uuid']))
            password = volume['password']
            if expected in devices or not isinstance(password, str) or not 1 <= len(password.encode()) <= 512:
                raise ValueError('Os dados do volume criptografado são inválidos.')
            devices.add(expected)
            descriptor = open_volume(volume['device'])
            stack.callback(os.close, descriptor)
            target = descriptor_path(descriptor)
            found = cryptsetup(['luksUUID', target], (descriptor,))
            if found.returncode or found.stdout.strip().lower() != expected.encode('ascii'):
                raise ValueError('A identidade do volume criptografado mudou.')
            planned.append((descriptor, target, password))

        for descriptor, target, password in planned:
            with secret(key) as recovery, secret(password) as initial:
                key_path = descriptor_path(recovery)
                check = ['open', '--test-passphrase', '--type', 'luks', '--key-file', key_path, target]
                key_fds = (descriptor, recovery)
                if cryptsetup(check, key_fds).returncode == 0:
                    continue
                result = cryptsetup(['--key-file', descriptor_path(initial), 'luksAddKey', target, key_path],
                                    (descriptor, initial, recovery))
                if result.returncode or cryptsetup(check, key_fds).returncode:
                    raise ValueError('Não foi possível confirmar a chave de recuperação no volume.')


def main():
    try:
        raw = sys.stdin.buffer.read(64 * 1024 + 1)
        if len(raw) > 64 * 1024:
            return 1
        provision(json.loads(raw))
    except (KeyError, TypeError, ValueError, OSError, subprocess.SubprocessError):
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
