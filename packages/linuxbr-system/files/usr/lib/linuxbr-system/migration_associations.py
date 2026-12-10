"""Review document associations from the Windows DISM export."""

from pathlib import Path
import re
import unicodedata
from xml.etree import ElementTree

from gi.repository import Gio, GLib


DOCUMENTS = frozenset('pdf xps epub mobi odt ods odp odg doc docx dotx xls xlsx xlsm ppt pptx ppsx '
                      'txt log rtf md csv tsv html htm jpg jpeg png gif webp bmp tiff tif ico heic svg avif '
                      'mp3 flac wav m4a ogg opus mp4 mov mkv avi webm ics vcf zip 7z rar tar gz'.split())
COMMON_TYPES = {'pdf': 'application/pdf', 'jpg': 'image/jpeg', 'jpeg': 'image/jpeg', 'png': 'image/png',
                'txt': 'text/plain', 'html': 'text/html', 'htm': 'text/html', 'csv': 'text/csv',
                'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
                'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                'pptx': 'application/vnd.openxmlformats-officedocument.presentationml.presentation'}
IO_LIMIT = 4 * 1024 * 1024


def dism_rows(path):
    with Path(path).open('rb') as source:
        data = source.read(IO_LIMIT + 1)
    if not data or len(data) > IO_LIMIT:
        raise ValueError('O arquivo de associações está vazio ou excede 4 MiB.')
    encoding = 'utf-16' if data.startswith((b'\xff\xfe', b'\xfe\xff')) else 'utf-8-sig'
    try:
        text = data.decode(encoding)
        if re.search(r'<!\s*(?:DOCTYPE|ENTITY)', text, re.I) or '\0' in text:
            raise ValueError('Declarações adicionais no XML de associações não são aceitas.')
        xml = ElementTree.fromstring(text)
    except (UnicodeError, ElementTree.ParseError):
        raise ValueError('O arquivo não contém um XML de associações compatível com o DISM.') from None
    if xml.tag != 'DefaultAssociations':
        raise ValueError('Selecione um arquivo DefaultAssociations exportado pelo DISM no Windows.')
    groups = {}
    for node in xml.findall('Association'):
        extension = node.get('Identifier', '').casefold().removeprefix('.')
        if not node.get('Identifier', '').startswith('.') or extension not in DOCUMENTS:
            continue
        mime, uncertain = Gio.content_type_guess('documento.' + extension, None)
        if uncertain or mime in ('application/octet-stream', 'application/x-executable'):
            mime = COMMON_TYPES.get(extension)
        if mime is None:
            continue
        group = groups.setdefault(mime, dict(extensions=set(), windows=set()))
        group['extensions'].add('.' + extension)
        label = (node.get('ApplicationName') or node.get('ProgId') or 'Programa não especificado').strip()
        group['windows'].add(''.join(c for c in label if c.isprintable())[:100])
    return {mime: dict(extensions=sorted(row['extensions']), windows=sorted(row['windows'])) for mime, row in groups.items()}


def normalized(name):
    return re.sub('[^a-z0-9]+', '', unicodedata.normalize('NFKD', name).casefold())


def handlers(mime):
    result = {}
    for app in Gio.AppInfo.get_all_for_type(mime):
        if app.get_id() and app.should_show():
            result.setdefault(app.get_id(), app)
    return result


def current_default(mime):
    app = Gio.AppInfo.get_default_for_type(mime, False)
    return (app.get_id(), app.get_display_name()) if app is not None else (None, 'Sem padrão')


def review(path):
    result = []
    for mime, row in sorted(dism_rows(path).items(), key=lambda item: item[1]['extensions']):
        app_id, app_name = current_default(mime)
        available = handlers(mime)
        matches = set(map(normalized, row['windows']))
        best = [identifier for identifier, app in available.items() if normalized(app.get_display_name()) in matches]
        preferred = best[0] if len(best) == 1 else app_id if app_id in available else None
        options = sorted([(identifier, app.get_display_name()) for identifier, app in available.items()],
                         key=lambda option: option[1].casefold())
        result.append(dict(mime=mime, **row, current=app_id, current_name=app_name, preferred=preferred, options=options))
    return result


def apply_choices(choices):
    accepted = []
    failures = []
    for mime, identifier, previous in choices:
        try:
            if current_default(mime)[0] != previous:
                raise ValueError('O programa padrão mudou desde a consulta.')
            app = handlers(mime).get(identifier)
            if app is None:
                raise ValueError('O programa escolhido não está mais disponível para este tipo de arquivo.')
            if not app.set_as_default_for_type(mime) or current_default(mime)[0] != identifier:
                raise ValueError('O novo padrão não pôde ser confirmado.')
        except (ValueError, GLib.Error) as error:
            failures.append((mime, str(error)))
        else:
            accepted.append(mime)
    return accepted, failures
