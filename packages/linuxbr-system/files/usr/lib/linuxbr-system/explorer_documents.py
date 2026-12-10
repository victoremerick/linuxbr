"""Camera imports, copy-only metadata editing and local document recognition."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tempfile

from explorer_integrity import MAX_RECORDS, checksum, publish_file
from file_workflows_backend import checked_root, opened_regular, regular_files, signature, verified_copy


CAMERA_FORMATS = frozenset('avif bmp dng gif heic heif jpeg jpg nef orf png raf rw2 tiff tif webp mp4 mov mts m4v'.split())
IMAGE_FORMATS = frozenset('jpeg jpg png tiff tif webp'.split())
SCAN_FORMATS = IMAGE_FORMATS | {'bmp', 'gif', 'jp2'}


@dataclass(frozen=True)
class CameraFile:
    source: Path
    date: str
    origin: str
    destination: Path
    identity: tuple
    sha256: str
    status: str


def capture_date(path, info):
    from PIL import Image, UnidentifiedImageError

    try:
        with opened_regular(path) as stream, Image.open(stream) as image:
            exif = image.getexif()
            sub = exif.get_ifd(34665)
            for key, origin in ((36867, 'Captura'), (36868, 'Digitalização'), (306, 'Data da câmera')):
                value = sub.get(key) or exif.get(key)
                if isinstance(value, str):
                    try:
                        return datetime.strptime(value, '%Y:%m:%d %H:%M:%S'), origin
                    except ValueError:
                        continue
    except (OSError, ValueError, TypeError, Image.DecompressionBombError, UnidentifiedImageError):
        pass
    exiftool = Path('/usr/bin/exiftool')
    if path.suffix.lower() not in {'.jpeg', '.jpg'} and exiftool.is_file():
        try:
            data = json.loads(invoke([str(exiftool), '-json', '-d', '%Y-%m-%d %H:%M:%S',
                                     '-DateTimeOriginal', '-CreationDate', '-QuickTime:CreateDate', str(path)], timeout=15))[0]
            for key in ('DateTimeOriginal', 'CreationDate', 'CreateDate'):
                value = data.get(key)
                if isinstance(value, str):
                    try:
                        return datetime.strptime(value, '%Y-%m-%d %H:%M:%S'), 'Captura'
                    except ValueError:
                        continue
        except (OSError, ValueError, subprocess.TimeoutExpired):
            pass
    return datetime.fromtimestamp(info.st_mtime), 'Data do arquivo'


def date_folder(root, date, create=False):
    path = root
    for component in date.split('/'):
        path /= component
        if create:
            path.mkdir(exist_ok=True)
        if os.path.lexists(path) and not stat.S_ISDIR(path.lstat().st_mode):
            raise ValueError(f'{path} não é uma pasta comum.')
    return path


def camera_plan(source, destination):
    try:
        import PIL  # Import before starting so an unavailable dependency is visible.
    except ImportError as error:
        raise ValueError('O pacote python3-pil é necessário para ler as datas da câmera.') from error
    source, destination = checked_root(source), checked_root(destination)
    if source == destination or destination.is_relative_to(source) or source.is_relative_to(destination):
        raise ValueError('Escolha duas pastas distintas, sem sobreposição.')
    reviewed, indexed, seen, hashed = [], {}, {}, {}
    for path, info in regular_files(source):
        if path.suffix.lower().lstrip('.') not in CAMERA_FORMATS:
            continue
        if len(reviewed) >= MAX_RECORDS:
            raise ValueError('Selecione uma pasta do cartão com menos arquivos.')
        captured, origin = capture_date(path, info)
        day = captured.strftime('%Y/%m/%d')
        folder = date_folder(destination, day)
        if day not in indexed:
            existing = defaultdict(list)
            if folder.is_dir():
                for previous in folder.iterdir():
                    previous_info = previous.lstat()
                    if stat.S_ISREG(previous_info.st_mode):
                        existing[previous_info.st_size].append(previous)
            indexed[day] = existing, set()
        existing, reserved = indexed[day]
        before, digest = checksum(path)
        if signature(before) != signature(info):
            raise ValueError(f'{path.name} mudou durante a leitura.')
        found = None
        for candidate in existing[info.st_size]:
            if candidate not in hashed:
                hashed[candidate] = checksum(candidate)[1]
            if hashed[candidate] == digest:
                found = candidate
                break
        if found:
            reviewed.append(CameraFile(path, day, origin, found, signature(before), digest, 'Já importado'))
            continue
        if digest in seen:
            reviewed.append(CameraFile(path, day, origin, seen[digest], signature(before), digest, 'Cópia na seleção'))
            continue
        target = folder / path.name
        number = 1
        while target in reserved or os.path.lexists(target):
            number += 1
            target = folder / f'{path.stem} ({number}){path.suffix}'
        reserved.add(target)
        seen[digest] = target
        reviewed.append(CameraFile(path, day, origin, target, signature(before), digest, 'Copiar'))
    return reviewed


def import_camera(source, destination, reviewed):
    source, destination = checked_root(source), checked_root(destination)
    success, issues = 0, []
    for item in reviewed:
        try:
            if item.status != 'Copiar':
                continue
            if item.source.is_symlink() or not item.source.resolve(strict=True).is_relative_to(source):
                raise ValueError('O arquivo de origem mudou de local.')
            if (signature(item.source.lstat()), checksum(item.source)[1]) != (item.identity, item.sha256):
                raise ValueError('O arquivo de origem mudou desde a prévia.')
            folder = date_folder(destination, item.date, create=True)
            if item.destination.parent != folder:
                raise ValueError('A pasta de destino mudou desde a prévia.')
            verified_copy(item.source, item.destination)
            success += 1
        except (OSError, ValueError) as error:
            issues.append(f'{item.source.name}: {error}')
    return success, issues


IMAGE_FIELDS = {
    'local': ('GPS:all', 'XMP-exif:GPS*', 'XMP-iptcCore:Location', 'XMP-iptcExt:Location*', 'IPTC:Sub-location',
              'IPTC:City', 'IPTC:Province-State', 'IPTC:Country-PrimaryLocation*', 'XMP-photoshop:City',
              'XMP-photoshop:State', 'XMP-photoshop:Country', 'XMP-iptcCore:CountryCode'),
    'author': ('EXIF:Artist', 'EXIF:Copyright', 'EXIF:XPAuthor', 'XMP-dc:Creator', 'XMP-dc:Rights',
               'XMP-iptcCore:CreatorContactInfo', 'XMP-photoshop:AuthorsPosition', 'XMP-photoshop:Credit',
               'IPTC:By-line*', 'IPTC:Credit', 'IPTC:CopyrightNotice'),
    'history': ('XMP-xmpMM:History*', 'XMP-xmpMM:DerivedFrom*', 'XMP-xmpMM:Ingredients*',
                'XMP-xmpMM:DocumentID', 'XMP-xmpMM:InstanceID', 'XMP-xmpMM:OriginalDocumentID',
                'EXIF:Software', 'XMP-xmp:CreatorTool', 'XMP-xmp:ModifyDate', 'XMP-xmp:MetadataDate'),
}
PDF_XMP = {
    'local': ('exif:GPS', 'iptcCore:Location', 'iptcCore:CountryCode', 'iptcExt:Location', 'photoshop:City',
              'photoshop:State', 'photoshop:Country'),
    'author': ('dc:creator', 'dc:rights', 'iptcCore:CreatorContactInfo', 'photoshop:AuthorsPosition',
               'photoshop:Credit'),
    'history': ('xmpMM:History', 'xmpMM:DerivedFrom', 'xmpMM:Ingredients', 'xmpMM:DocumentID',
                'xmpMM:InstanceID', 'xmpMM:OriginalDocumentID', 'xmp:CreatorTool', 'xmp:ModifyDate',
                'xmp:MetadataDate', 'pdf:Producer'),
}
PDF_DOCINFO = {'local': (), 'author': ('/Author',), 'history': ('/Creator', '/Producer', '/ModDate')}
PDF_NAMESPACES = {
    'exif': 'http://ns.adobe.com/exif/1.0/',
    'iptcCore': 'http://iptc.org/std/Iptc4xmpCore/1.0/xmlns/',
    'iptcExt': 'http://iptc.org/std/Iptc4xmpExt/2008-02-29/',
    'photoshop': 'http://ns.adobe.com/photoshop/1.0/',
    'dc': 'http://purl.org/dc/elements/1.1/',
    'xmpMM': 'http://ns.adobe.com/xap/1.0/mm/',
    'xmp': 'http://ns.adobe.com/xap/1.0/',
    'pdf': 'http://ns.adobe.com/pdf/1.3/',
}


def executable(program, package=None):
    path = Path('/usr/bin', program)
    if not path.is_file():
        raise ValueError(f'Instale o pacote {package or program} para usar esta ferramenta.')
    return str(path)


def invoke(arguments, timeout=1800, environment=None):
    result = subprocess.run(arguments, check=False, timeout=timeout, capture_output=True,
                            text=True, encoding='utf-8', errors='replace', env=environment)
    if result.returncode:
        explanation = (result.stderr or result.stdout).strip().splitlines()
        raise ValueError('\n'.join(explanation[-5:])[:1800] or 'O programa não conseguiu concluir a operação.')
    return result.stdout


def metadata_type(source):
    extension = source.suffix.lower().lstrip('.')
    if extension not in IMAGE_FORMATS | {'pdf'}:
        raise ValueError('Escolha uma imagem JPEG, PNG, TIFF ou WebP ou um documento PDF.')
    if extension == 'pdf':
        try:
            import pikepdf
        except ImportError as error:
            raise ValueError('Instale o pacote python3-pikepdf para revisar ou editar um PDF.') from error
        return pikepdf
    return None


def pdf_group(name):
    for group, fields in PDF_XMP.items():
        for field in fields:
            prefix, property_name = field.split(':', 1)
            starts = (field, '{' + PDF_NAMESPACES[prefix] + '}' + property_name)
            if name.startswith(starts):
                return group
    return None


def pdf_fields(document):
    metadata = document.open_metadata(update_docinfo=False, set_pikepdf_as_editor=False)
    fields = {name: {} for name in PDF_XMP}
    for name in metadata:
        group = pdf_group(name)
        if group:
            fields[group][name.rsplit('}', 1)[-1]] = str(metadata[name])
    for group, names in PDF_DOCINFO.items():
        for name in names:
            if name in document.docinfo:
                fields[group][name] = str(document.docinfo[name])
    return fields


def image_metadata(source):
    exiftool = executable('exiftool', 'libimage-exiftool-perl')
    fields = {}
    for category, names in IMAGE_FIELDS.items():
        data = json.loads(invoke([exiftool, '-json', '-G1', *('-' + tag for tag in names), str(source)], timeout=60))[0]
        if 'ExifTool:Error' in data:
            raise ValueError(str(data['ExifTool:Error']))
        fields[category] = {name: str(value) for name, value in data.items()
                            if name != 'SourceFile' and not name.startswith('ExifTool:')}
    return fields


def inspect_metadata(source):
    source = Path(source).absolute()
    pdf = metadata_type(source)
    with opened_regular(source) as stream:
        if pdf:
            with pdf.open(stream) as document:
                fields = pdf_fields(document)
        else:
            fields = image_metadata(source)
    return fields


def write_metadata_copy(source, output, categories):
    source = Path(source).absolute()
    if not categories or not set(categories) <= IMAGE_FIELDS.keys():
        raise ValueError('Escolha as informações a remover.')
    if output.suffix.lower() != source.suffix.lower():
        raise ValueError('Use a mesma extensão no arquivo de saída.')
    pdf = metadata_type(source)
    with opened_regular(source) as stream, publish_file(output, source.suffix) as result:
        initial = signature(os.fstat(stream.fileno()))
        if pdf:
            with pdf.open(stream) as document:
                with document.open_metadata(update_docinfo=False, set_pikepdf_as_editor=False) as metadata:
                    for name in list(metadata):
                        if pdf_group(name) in categories:
                            del metadata[name]
                    for category in categories:
                        for name in PDF_DOCINFO[category]:
                            if name in document.docinfo:
                                del document.docinfo[name]
                document.save(result)
        else:
            with result.open('xb') as target:
                shutil.copyfileobj(stream, target)
            invoke([executable('exiftool', 'libimage-exiftool-perl'), '-overwrite_original',
                    *('-' + tag + '=' for category in categories for tag in IMAGE_FIELDS[category]), str(result)])
        if initial != signature(os.fstat(stream.fileno())) or initial != signature(source.lstat()):
            raise ValueError('O original mudou durante a exportação. Revise novamente.')
        remaining = inspect_metadata(result)
        if any(remaining[category] for category in categories):
            raise ValueError('Parte dos metadados escolhidos está no arquivo. A cópia não foi publicada.')
    return output


def searchable_pdf(sources, output):
    sources = [Path(path).absolute() for path in sources]
    if not sources or len(sources) > 500 or output.suffix.lower() != '.pdf':
        raise ValueError('Escolha de 1 a 500 páginas e um arquivo de saída PDF.')
    is_pdf = len(sources) == 1 and sources[0].suffix.lower() == '.pdf'
    if not is_pdf and any(source.suffix.lower().lstrip('.') not in SCAN_FORMATS for source in sources):
        raise ValueError('Escolha um PDF ou imagens compatíveis para as páginas.')
    ocr = executable('ocrmypdf')
    tesseract = executable('tesseract', 'tesseract-ocr-por')
    if 'por' not in invoke([tesseract, '--list-langs'], timeout=15).splitlines():
        raise ValueError('Instale o pacote tesseract-ocr-por para reconhecer português localmente.')
    image_pdf = None if is_pdf else executable('img2pdf')
    environment = dict(os.environ)
    environment['LC_ALL'] = 'C.UTF-8'
    with tempfile.TemporaryDirectory(prefix='linuxbr-ocr-') as directory, publish_file(output, '.pdf') as result:
        staging = Path(directory)
        pages = []
        for index, source in enumerate(sources):
            target = staging / f'origem-{index}{source.suffix.lower()}'
            with opened_regular(source) as stream, target.open('xb') as copy:
                initial = signature(os.fstat(stream.fileno()))
                shutil.copyfileobj(stream, copy)
                if initial != signature(os.fstat(stream.fileno())) or initial != signature(source.lstat()):
                    raise ValueError('Uma página mudou durante a cópia. Confira as fontes.')
            pages.append(str(target))
        input_pdf = str(staging / 'paginas.pdf') if image_pdf else pages[0]
        if image_pdf:
            invoke([image_pdf, '--output', input_pdf, '--', *pages], environment=environment)
        invoke([ocr, '--skip-text', '--output-type', 'pdf', '--optimize', '0', '--jobs', '2',
                '--language', 'por', '--', input_pdf, str(result)], environment=environment)
    return output
