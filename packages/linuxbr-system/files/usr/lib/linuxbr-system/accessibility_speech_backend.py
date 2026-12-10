"""Prepare a verified Portuguese speech package and recognize local PCM audio."""
from contextlib import contextmanager
import ctypes
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import platform
import shutil
import stat
import subprocess
import tempfile
from urllib.parse import urlsplit
from urllib.request import Request, urlopen
import zipfile

from batch_rename_backend import rename_noreplace
from explorer_integrity import relative_member


RATE = 16000
ENGINE_ARCHIVE = 'https://files.pythonhosted.org/packages/fc/ca/83398cfcd557360a3d7b2d732aee1c5f6999f68618d1645f38d53e14c9ff/vosk-0.3.45-py3-none-manylinux_2_12_x86_64.manylinux2010_x86_64.whl'
ENGINE_SHA256 = '25e025093c4399d7278f543568ed8cc5460ac3a4bf48c23673ace1e25d26619f'
LANGUAGE_ARCHIVE = 'https://alphacephei.com/vosk/models/vosk-model-small-pt-0.3.zip'
LANGUAGE_SHA256 = '6e1ce909032e1afa7a88e68a3d628ecafff302bdf195befab308826c395e93b7'
ENGINE_MEMBER = 'vosk/libvosk.so'


def location():
    base = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share'))
    return base / 'linuxbr/fala/portugues-v1'


def ready(directory=None):
    directory = directory or location()
    language = directory / 'portugues'
    expected = ('final.mdl', 'mfcc.conf', 'Gr.fst', 'HCLr.fst')
    return (directory / 'libfala.so').is_file() and all((language / name).is_file() for name in expected)


def download(address, expected, maximum, target):
    digest = sha256()
    total = 0
    origin = urlsplit(address)
    request = Request(address, headers={'User-Agent': 'LinuxBR/Fala'})
    with urlopen(request, timeout=25) as response, target.open('xb') as output:
        effective = urlsplit(response.geturl())
        if effective.scheme != 'https' or effective.hostname != origin.hostname:
            raise ValueError('A origem dos dados de português mudou.')
        while chunk := response.read(512 * 1024):
            total += len(chunk)
            if total > maximum:
                raise ValueError('O pacote de português excede o tamanho esperado.')
            output.write(chunk)
            digest.update(chunk)
    if digest.hexdigest() != expected:
        raise ValueError('O pacote baixado não passou na verificação SHA-256.')
    return target


def extract_language(source, target):
    target.mkdir()
    with zipfile.ZipFile(source) as archive:
        members = archive.infolist()
        if len(members) > 300 or sum(entry.file_size for entry in members) > 180 * 1024 ** 2:
            raise ValueError('O pacote de português excede o tamanho preparado.')
        for entry in members:
            clean = relative_member(entry.filename.rstrip('/'))
            if len(clean.parts) <= 1:
                continue
            if stat.S_ISLNK(entry.external_attr >> 16):
                raise ValueError('O pacote de português contém um link inválido.')
            output = target.joinpath(*clean.parts[1:])
            if entry.is_dir():
                output.mkdir(parents=True, exist_ok=True)
                continue
            output.parent.mkdir(parents=True, exist_ok=True)
            with archive.open(entry) as stream, output.open('xb') as file:
                shutil.copyfileobj(stream, file)


def prepare(directory=None, fetch=download):
    if platform.machine() not in ('x86_64', 'AMD64'):
        raise ValueError('Este pacote de português está disponível para a edição de 64 bits x86.')
    directory = directory or location()
    if ready(directory):
        return directory
    directory.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix='.instalacao-', dir=directory.parent) as place:
        base = Path(place)
        engine = fetch(ENGINE_ARCHIVE, ENGINE_SHA256, 8 * 1024 ** 2, base / 'biblioteca.zip')
        language = fetch(LANGUAGE_ARCHIVE, LANGUAGE_SHA256, 40 * 1024 ** 2, base / 'idioma.zip')
        resource = base / 'disponivel'
        resource.mkdir(mode=0o700)
        with zipfile.ZipFile(engine) as archive:
            with archive.open(ENGINE_MEMBER) as stream, (resource / 'libfala.so').open('xb') as output:
                shutil.copyfileobj(stream, output)
            for member in archive.namelist():
                if PurePosixPath(member).name == 'LICENSE':
                    with archive.open(member) as stream, (resource / 'LICENCA-BIBLIOTECA').open('xb') as output:
                        shutil.copyfileobj(stream, output)
                    break
        extract_language(language, resource / 'portugues')
        if not ready(resource):
            raise ValueError('O pacote preparado não contém todos os dados de português.')
        try:
            rename_noreplace(resource, directory)
        except FileExistsError:
            if not ready(directory):
                raise ValueError('A pasta do pacote de português está incompleta. Corrija a instalação anterior.') from None
    return directory


class Speech:
    def __init__(self, directory=None):
        directory = directory or location()
        if not ready(directory):
            raise ValueError('Prepare o pacote de reconhecimento em português.')
        self.engine = ctypes.CDLL(str(directory / 'libfala.so'))
        pointer, size, string = ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p
        functions = {
            'vosk_set_log_level': (None, [size]),
            'vosk_model_new': (pointer, [string]),
            'vosk_model_free': (None, [pointer]),
            'vosk_recognizer_new': (pointer, [pointer, ctypes.c_float]),
            'vosk_recognizer_free': (None, [pointer]),
            'vosk_recognizer_accept_waveform': (size, [pointer, string, size]),
            'vosk_recognizer_result': (string, [pointer]),
            'vosk_recognizer_partial_result': (string, [pointer]),
            'vosk_recognizer_final_result': (string, [pointer]),
        }
        for name, (returns, arguments) in functions.items():
            entry = getattr(self.engine, name)
            entry.restype = returns
            entry.argtypes = arguments
        self.engine.vosk_set_log_level(-1)
        self.language = self.engine.vosk_model_new(os.fsencode(directory / 'portugues'))
        if not self.language:
            raise ValueError('Os dados de português não puderam ser carregados.')
        self.recognizer = self.engine.vosk_recognizer_new(self.language, RATE)
        if not self.recognizer:
            self.engine.vosk_model_free(self.language)
            raise ValueError('Não foi possível iniciar o reconhecimento de voz.')

    def feed(self, pcm):
        if len(pcm) % 2 or len(pcm) > 65536:
            raise ValueError('O formato de áudio para reconhecimento é inválido.')
        outcome = self.engine.vosk_recognizer_accept_waveform(self.recognizer, pcm, len(pcm))
        if outcome < 0:
            raise ValueError('Falha ao ler o áudio escolhido.')
        if outcome:
            return True, self.decode(self.engine.vosk_recognizer_result(self.recognizer), 'text')
        return False, self.decode(self.engine.vosk_recognizer_partial_result(self.recognizer), 'partial')

    @staticmethod
    def decode(raw, field):
        return ' '.join(json.loads(raw or b'{}').get(field, '').split())[:500]

    def finish(self):
        return self.decode(self.engine.vosk_recognizer_final_result(self.recognizer), 'text')

    def close(self):
        self.engine.vosk_recognizer_free(self.recognizer)
        self.engine.vosk_model_free(self.language)


@contextmanager
def microphone(device):
    if not isinstance(device, str) or not device or len(device) > 256 or not device.isprintable():
        raise ValueError('Escolha uma fonte de áudio disponível.')
    args = ['/usr/bin/parec', '--raw', '--format=s16le', f'--rate={RATE}', '--channels=1',
            '--latency-msec=100', '--client-name=Reconhecimento de fala do Linux BR', f'--device={device}']
    process = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    try:
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        process.stdout.close()
