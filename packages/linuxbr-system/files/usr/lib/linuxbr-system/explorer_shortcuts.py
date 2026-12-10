"""Review and repair broken local shortcut targets in a batch."""
from collections import defaultdict
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat
import tempfile
from urllib.parse import unquote, urlsplit

from batch_rename_backend import rename_noreplace
from explorer_integrity import MAX_RECORDS
from file_workflows_backend import checked_root, opened_regular, signature


MAX_SHORTCUT = 64 * 1024
LINK_GROUPS = {'.desktop': '[Desktop Entry]', '.url': '[InternetShortcut]'}


@dataclass(frozen=True)
class Shortcut:
    path: Path
    target: Path
    kind: str
    identity: tuple
    content: str = ''


@dataclass(frozen=True)
class Match:
    shortcut: Shortcut
    candidates: tuple


def file_links(root, include_directories=False):
    total = 0
    for folder, directories, filenames in os.walk(root, followlinks=False):
        directories.sort()
        for name in sorted(directories + filenames):
            path = Path(folder, name)
            metadata = path.lstat()
            if include_directories or not stat.S_ISDIR(metadata.st_mode):
                total += 1
                if total > MAX_RECORDS:
                    raise ValueError('A pasta contém muitos itens. Faça a busca em uma pasta mais específica.')
                yield path, metadata


def parse_link(path, info):
    if stat.S_ISLNK(info.st_mode):
        return Shortcut(path, Path(os.readlink(path)), 'symlink', signature(info))
    extension = path.suffix.lower()
    if extension not in LINK_GROUPS or not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SHORTCUT:
        return None
    with opened_regular(path) as stream:
        try:
            content = stream.read(MAX_SHORTCUT + 1).decode('utf-8')
        except UnicodeDecodeError:
            return None
        if signature(os.fstat(stream.fileno())) != signature(info):
            return None
    groups = list(re.finditer(r'^\[[^\]\r\n]+\]\r?$', content, re.MULTILINE))
    matches = [index for index, group in enumerate(groups) if group[0].rstrip('\r') == LINK_GROUPS[extension]]
    if len(matches) != 1:
        return None
    index = matches[0]
    start, end = groups[index].end(), groups[index + 1].start() if index + 1 < len(groups) else len(content)
    group = content[start:end]
    if extension == '.desktop' and re.findall(r'^Type=([^\r\n]*)', group, re.MULTILINE) != ['Link']:
        return None
    urls = re.findall(r'^URL=([^\r\n]*)', group, re.MULTILINE)
    if len(urls) != 1:
        return None
    try:
        url = urlsplit(urls[0])
    except ValueError:
        return None
    if url.scheme.lower() != 'file' or url.netloc.lower() not in ('', 'localhost') or url.query or url.fragment:
        return None
    location = unquote(url.path)
    if '\x00' in location or re.match(r'^/[A-Za-z]:', location):
        return None
    target = Path(location)
    if not target.is_absolute():
        return None
    return Shortcut(path, target, extension, signature(info), content)


def plan_shortcuts(start, new_directory):
    start, new_directory = checked_root(start), checked_root(new_directory)
    broken = []
    for path, info in file_links(start):
        shortcut = parse_link(path, info)
        if not shortcut:
            continue
        target = path.parent / shortcut.target
        try:
            target.stat()
        except FileNotFoundError:
            broken.append(shortcut)
    names = {shortcut.target.name.casefold() for shortcut in broken}
    candidates = defaultdict(list)
    if names:
        for path, info in file_links(new_directory, True):
            if path.name.casefold() in names and (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                candidates[path.name.casefold()].append(path)
    return [Match(shortcut, tuple(path for path in candidates[shortcut.target.name.casefold()]
                                 if path != shortcut.path)) for shortcut in broken]


def set_url(shortcut, target):
    group = ''
    lines = []
    for line in shortcut.content.splitlines(keepends=True):
        stripped = line.rstrip('\r\n')
        if stripped.startswith('[') and stripped.endswith(']'):
            group = stripped
        if group == LINK_GROUPS[shortcut.kind] and stripped.startswith('URL='):
            lines.append('URL=' + target.as_uri() + line[len(stripped):])
        else:
            lines.append(line)
    return ''.join(lines)


def repair_shortcut(match, target):
    if target not in match.candidates:
        raise ValueError('Escolha um dos destinos conferidos.')
    path = match.shortcut.path
    if path.parent.resolve(strict=True) != path.parent:
        raise ValueError('A pasta do atalho mudou desde a prévia.')
    info = path.lstat()
    shortcut = parse_link(match.shortcut.path, info)
    if shortcut != match.shortcut or (shortcut.path.parent / shortcut.target).exists():
        raise ValueError('O atalho mudou ou funciona agora. Confira a lista novamente.')
    if target.resolve(strict=True) != target or not (target.is_file() or target.is_dir()):
        raise ValueError('O novo destino mudou ou não está mais disponível.')
    directory = Path(tempfile.mkdtemp(prefix='.linuxbr-atalho-', dir=path.parent))
    committed = False
    try:
        staged = Path(directory, 'novo')
        original = Path(directory, 'original')
        if shortcut.kind == 'symlink':
            staged.symlink_to(os.path.relpath(target, path.parent) if not shortcut.target.is_absolute() else target)
        else:
            staged.write_text(set_url(shortcut, target), encoding='utf-8', newline='')
            staged.chmod(stat.S_IMODE(info.st_mode) & 0o777)
        rename_noreplace(path, original)
        try:
            if signature(original.lstat())[:4] != shortcut.identity[:4]:
                raise ValueError('O atalho foi modificado durante a troca.')
            rename_noreplace(staged, path)
            committed = True
        except (OSError, ValueError) as error:
            try:
                rename_noreplace(original, path)
            except OSError:
                # A concurrent writer reclaimed the path. Preserve its file and the original.
                raise ValueError(f'{error}. O atalho anterior está em {original}.') from error
            raise
    finally:
        staged.unlink(missing_ok=True)
        if committed:
            original.unlink()
        if not os.path.lexists(original):
            directory.rmdir()
    return path
