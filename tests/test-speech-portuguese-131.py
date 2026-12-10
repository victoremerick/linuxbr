#!/usr/bin/python3
"""Verify the installed Portuguese data with local, reproducible audio."""
from pathlib import Path
import subprocess
import sys
import tempfile
import wave

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE / 'packages/linuxbr-system/files/usr/lib/linuxbr-system'))

from accessibility_speech_backend import RATE, Speech, prepare, ready


def main(target):
    if not ready(target):
        prepare(target)
    with tempfile.TemporaryDirectory() as folder:
        samples = Path(folder)
        source, pcm = samples / 'amostra.wav', samples / 'pcm.wav'
        subprocess.run(['espeak-ng', '-v', 'pt-br', '-s', '135', '-w', str(source),
                        'Olá mundo. Boa tarde. Bom dia. Muito obrigado.'], check=True)
        subprocess.run(['sox', str(source), '-r', str(RATE), '-c', '1', '-b', '16', str(pcm)], check=True)
        recognized = []
        speech = Speech(target)
        try:
            with wave.open(str(pcm), 'rb') as stream:
                while audio := stream.readframes(2000):
                    final, text = speech.feed(audio)
                    if final and text:
                        recognized.append(text)
            if tail := speech.finish():
                recognized.append(tail)
        finally:
            speech.close()
        result = ' '.join(recognized)
        assert 'boa tarde' in result and 'obrigado' in result, result
        print('Dados de português carregados e PCM reconhecido localmente.')
        print('Trechos reconhecidos · ' + ' / '.join(recognized))


if __name__ == '__main__':
    main(Path(sys.argv[1]))
