"""Run a temporary Chromium app profile and remove it when Chromium exits."""

import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

import webapps_backend as backend


def runtime_directory():
    candidate = os.environ.get('XDG_RUNTIME_DIR')
    if candidate:
        folder = Path(candidate)
        try:
            info = folder.lstat()
            if (folder.is_absolute() and stat.S_ISDIR(info.st_mode) and info.st_uid == os.getuid()
                    and stat.S_IMODE(info.st_mode) == 0o700):
                return folder
        except OSError:
            pass
    return None


def run(identifier, address=None):
    if os.geteuid() == 0:
        raise ValueError('Abra a sessão de convidado na sua conta.')
    item = backend.read_record(identifier)
    if address is not None:
        from webapps_links import same_origin_start
        address = same_origin_start(item, address)
    with tempfile.TemporaryDirectory(prefix='linuxbr-webapp-guest-', dir=runtime_directory()) as folder:
        return subprocess.run(['/usr/bin/chromium', '--user-data-dir=' + folder,
            '--app=' + (address or item['url']), '--class=linuxbr-webapp-guest-' + backend.app_id(item['url']),
            '--no-first-run', '--no-default-browser-check', '--disable-background-mode', '--disable-extensions',
            '--disable-sync'], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode


if __name__ == '__main__':
    sys.exit(run(*sys.argv[1:]))
