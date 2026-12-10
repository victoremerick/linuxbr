"""Prepare one local MangoHud session and summarize its frame-time measurements."""

import argparse
import csv
from itertools import islice
import math
import os
from pathlib import Path
import re
import shlex
import shutil
from statistics import mean, median
import uuid

from windows_runner import data_root


APP_ID = re.compile(r'[1-9][0-9]{0,11}')
BUCKETS = (8.3, 16.7, 25.0, 33.3, 50.0, 100.0)
DURATION_MIN, DURATION_MAX = 10, 600
LOG_LIMIT = 32 * 1024**2
HEADER_LIMIT = 16 * 1024
ENTRYPOINT = '/usr/lib/linuxbr-system/game_performance.py'


def session_path(app, token=None):
    if not isinstance(app, str) or not APP_ID.fullmatch(app):
        raise ValueError('Identificador do jogo Steam inválido.')
    root = data_root().absolute() / 'game-sessions'
    folder = root / app
    if token is not None:
        if not isinstance(token, str) or str(uuid.UUID(token)) != token:
            raise ValueError('Sessão de medição inválida.')
        folder /= token
    for path in (root, root / app, folder):
        if path.is_symlink():
            raise ValueError('A sessão de medição não pode usar um link simbólico.')
    return folder


def prepare(app, seconds):
    if type(seconds) is not int or not DURATION_MIN <= seconds <= DURATION_MAX:
        raise ValueError('Use uma duração entre 10 e 600 segundos.')
    token = str(uuid.uuid4())
    folder = session_path(app, token)
    if any(char in str(folder) for char in '\x00\r\n#'):
        raise ValueError('O caminho dos dados contém caracteres incompatíveis com a configuração local.')
    folder.mkdir(mode=0o700, parents=True)
    config = folder / 'MangoHud.conf'
    config.write_text(f'output_folder={folder}\nautostart_log=1\nlog_duration={seconds}\nlog_interval=0\n'
                      'position=top-right\npermit_upload=0\n', encoding='utf-8')
    (folder / 'ready').touch(mode=0o600, exist_ok=False)
    return dict(path=folder, token=token, seconds=seconds)


def launch_option(app, token, graphics=''):
    session_path(app, token)
    base = graphics.removesuffix('%command%').strip() if graphics.endswith('%command%') else ''
    runner = shlex.join(['/usr/bin/python3', ENTRYPOINT, '--launch', app, token, '--'])
    return ' '.join(part for part in (base, runner, '%command%') if part)


def start(app, token, arguments):
    if not arguments:
        raise ValueError('O comando do jogo está ausente.')
    folder = session_path(app, token)
    config = folder / 'MangoHud.conf'
    tool = shutil.which('mangohud')
    if os.geteuid() != 0 and tool and config.is_file() and not config.is_symlink():
        try:
            (folder / 'ready').unlink()
        except FileNotFoundError:
            pass
        else:
            os.execvpe(tool, [tool, *arguments], dict(os.environ, MANGOHUD_CONFIGFILE=str(config)))
    os.execvp(arguments[0], arguments)


def logs(app):
    root = session_path(app)
    if not root.is_dir():
        return []
    rows = []
    for folder in root.iterdir():
        try:
            if folder.is_symlink() or not folder.is_dir() or str(uuid.UUID(folder.name)) != folder.name:
                continue
            for log in folder.glob('*.csv'):
                if log.is_symlink() or not log.is_file() or log.stat().st_size > LOG_LIMIT:
                    continue
                with log.open(encoding='utf-8-sig', errors='replace') as source:
                    columns, _ = read_header(csv.reader(source.read(HEADER_LIMIT).splitlines()))
                if columns is not None:
                    rows.append((log.stat().st_mtime_ns, log))
        except (OSError, ValueError, csv.Error):
            continue
    return [path for _, path in sorted(rows, reverse=True)]


def number(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def percentile(samples, percent):
    position = (len(samples) - 1) * percent / 100
    low, high = math.floor(position), math.ceil(position)
    return samples[low] + (samples[high] - samples[low]) * (position - low)


def read_header(reader):
    system = {}
    preamble = None
    for row in islice(reader, 32):
        names = [item.strip().lower().replace(' ', '_') for item in row]
        if 'frametime' in names or 'frame_time' in names:
            return names, system
        if 'cpu' in names and 'gpu' in names:
            preamble = names
        elif preamble and len(preamble) == len(row):
            system = {key: value.strip()[:220] for key, value in zip(preamble, row) if key in ('cpu', 'gpu', 'driver')}
            preamble = None
    return None, system


def report(path):
    path = Path(path)
    if path.is_symlink() or not path.is_file() or path.stat().st_size > LOG_LIMIT:
        raise ValueError('Selecione um CSV de medição regular com até 32 MiB.')
    values = []
    resources = {name: [] for name in ('cpu_load', 'gpu_load', 'cpu_temp', 'gpu_temp')}
    with path.open(newline='', encoding='utf-8-sig', errors='replace') as source:
        reader = csv.reader(source)
        columns, system = read_header(reader)
        if columns is None:
            raise ValueError('O registro ainda não contém tempos de quadro reconhecidos.')
        time_key = 'frametime' if 'frametime' in columns else 'frame_time'
        for row in reader:
            data = dict(zip(columns, row))
            elapsed = number(data.get(time_key))
            if elapsed is None or not 0 < elapsed <= 60_000:
                continue
            values.append(elapsed)
            for name, samples in resources.items():
                sample = number(data.get(name))
                if sample is not None and 0 <= sample <= (100 if name.endswith('_load') else 180):
                    samples.append(sample)
    if not values:
        raise ValueError('O registro ainda não contém tempos de quadro reconhecidos.')
    values.sort()
    bounds = (0.0, *BUCKETS, math.inf)
    distribution = [(lower, upper, sum(lower < value <= upper for value in values))
                    for lower, upper in zip(bounds, bounds[1:])]
    return dict(frames=len(values), mean=mean(values), median=median(values), p95=percentile(values, 95),
                p99=percentile(values, 99), dropped=sum(value > 33.3 for value in values),
                distribution=distribution, system=system,
                resources={name: (mean(samples), max(samples)) for name, samples in resources.items() if samples})


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--launch', nargs=2, metavar=('APP', 'SESSION'), required=True)
    parser.add_argument('command', nargs=argparse.REMAINDER)
    args = parser.parse_args()
    command = args.command[1:] if args.command[:1] == ['--'] else args.command
    start(*args.launch, command)


if __name__ == '__main__':
    main()
