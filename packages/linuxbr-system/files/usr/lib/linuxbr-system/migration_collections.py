"""Prepare a reviewed vCard or iCalendar collection for import."""

from copy import deepcopy
import hashlib
import os
from pathlib import Path
import stat
import uuid

from migration_backend import directory_fd, rename_noreplace


LIMIT = 24 * 1024 * 1024
COLLECTION_TYPES = {'.vcf', '.ics'}


def bounded_content(path):
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC), 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError('Selecione um arquivo regular de contatos ou calendário.')
        data = stream.read(LIMIT + 1)
    if not data or len(data) > LIMIT:
        raise ValueError('O arquivo está vazio ou excede 24 MiB.')
    return data.removeprefix(b'\xef\xbb\xbf')


def clean(value, limit=200):
    return ''.join(character for character in str(value or '') if character.isprintable()).strip()[:limit]


def collection(path, kind):
    if Path(path).suffix.lower() != kind:
        raise ValueError('Os dois arquivos devem ter o mesmo formato de coleção.')
    data = bounded_content(path)
    try:
        if kind == '.vcf':
            import vobject

            cards = list(vobject.readComponents(data.decode('utf-8')))
            if any(item.name != 'VCARD' for item in cards):
                raise ValueError('O arquivo de contatos deve conter somente fichas vCard.')
            return dict(rows=cards, header=None, unused=[])
        from icalendar import Calendar

        header = Calendar.from_ical(data)
        items = [item for item in header.subcomponents if item.name in ('VEVENT', 'VTODO', 'VJOURNAL')]
        extras = [item for item in header.subcomponents if item not in items]
        return dict(rows=items, header=header, unused=extras)
    except ImportError:
        raise ValueError('Instale o suporte a vCard e iCalendar pela Loja Linux BR.') from None
    except Exception as error:
        raise ValueError(f'O arquivo de coleção não pôde ser lido ({type(error).__name__}).') from None


def identity(item, kind):
    if kind == '.vcf':
        uid = clean(item.uid.value, 512).casefold() if hasattr(item, 'uid') else ''
        emails = {clean(row.value, 512).casefold() for row in item.contents.get('email', [])}
        keys = {('email', email) for email in emails if '@' in email}
        if uid:
            keys.add(('uid', uid))
        if keys:
            return keys
        payload = item.serialize(validate=False).encode('utf-8')
    else:
        uid = clean(item.get('UID'), 512)
        recurrence = item.get('RECURRENCE-ID')
        occurrence = recurrence.to_ical() if recurrence is not None else b''
        if uid:
            return {(item.name, uid, occurrence)}
        payload = item.to_ical()
    return {('checksum', hashlib.sha256(payload).hexdigest())}


def description(item, kind):
    if kind == '.vcf':
        title = clean(item.fn.value if hasattr(item, 'fn') else '', 200) or 'Contato sem nome'
        detail = clean(item.email.value if hasattr(item, 'email') else '', 200)
        return title, detail
    title = clean(item.get('SUMMARY')) or 'Compromisso sem título'
    day = item.get('DTSTART') or item.get('DUE')
    when = clean(day.dt.isoformat() if day is not None and hasattr(day.dt, 'isoformat') else '')
    return title, when


def review(source, target=None):
    kind = Path(source).suffix.lower()
    if kind not in COLLECTION_TYPES:
        raise ValueError('Escolha um arquivo VCF de contatos ou um calendário ICS.')
    incoming = collection(source, kind)
    existing = collection(target, kind) if target else dict(rows=[], header=None, unused=[])
    known = set().union(*(identity(item, kind) for item in existing['rows']))
    encountered = set()
    rows = []
    for item in incoming['rows']:
        keys = identity(item, kind)
        match_target = bool(known.intersection(keys))
        match_source = bool(encountered.intersection(keys))
        encountered.update(keys)
        title, detail = description(item, kind)
        rows.append(dict(title=title, detail=detail, duplicate=match_target or match_source,
                         existing=match_target, keys=keys, item=item))
    if not rows:
        raise ValueError('A origem não contém contatos ou compromissos compatíveis.')
    return dict(kind=kind, incoming=incoming, existing=existing, rows=rows, known=known)


def calendar_content(target, source, selected):
    from icalendar import Calendar

    result = deepcopy(target['header']) if target['header'] is not None else Calendar()
    if target['header'] is None:
        result.add('prodid', '-//Linux BR//Calendário importado//PT-BR')
        result.add('version', '2.0')
    zones = {str(item.get('TZID')): item.to_ical() for item in result.subcomponents if item.name == 'VTIMEZONE'}
    used = {str(value.params['TZID']) for item in selected for component in item.walk()
            for _, value in component.property_items() if hasattr(value, 'params') and 'TZID' in value.params}
    for item in source['unused']:
        if item.name != 'VTIMEZONE':
            continue
        name = str(item.get('TZID'))
        if name not in used:
            continue
        payload = item.to_ical()
        if name in zones and zones[name] != payload:
            raise ValueError('Os calendários têm regras diferentes para o fuso ' + clean(name) + '.')
        if name not in zones:
            result.add_component(deepcopy(item))
            zones[name] = payload
    for item in selected:
        result.add_component(deepcopy(item))
    return result.to_ical()


def merge(plan, checked):
    kind = plan['kind']
    selected = []
    seen = set(plan['known'])
    for index in checked:
        row = plan['rows'][index]
        if seen.intersection(row['keys']):
            raise ValueError('Há contatos ou compromissos duplicados entre os itens selecionados.')
        seen.update(row['keys'])
        selected.append(row['item'])
    if not selected:
        raise ValueError('Selecione itens para importar.')
    target, source = plan['existing'], plan['incoming']
    if kind == '.vcf':
        content = b''.join(item.serialize(validate=False).encode('utf-8') for item in target['rows'] + selected)
    else:
        content = calendar_content(target, source, selected)
    if not content or len(content) > LIMIT * 2:
        raise ValueError('A coleção resultante excede o limite de importação.')
    return content


def save_new(path, plan, checked):
    target = Path(path).expanduser()
    if target.suffix.lower() != plan['kind']:
        raise ValueError('Use a mesma extensão da coleção selecionada.')
    collected = merge(plan, checked)
    with_directory = directory_fd(target.parent)
    temporary = '.linuxbr-colecao-' + uuid.uuid4().hex
    try:
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_CLOEXEC, 0o600, dir_fd=with_directory)
        with os.fdopen(fd, 'wb') as stream:
            stream.write(collected)
            stream.flush()
            os.fsync(stream.fileno())
        rename_noreplace(with_directory, temporary, with_directory, target.name)
    finally:
        try:
            os.unlink(temporary, dir_fd=with_directory)
        except FileNotFoundError:
            pass
        os.close(with_directory)
    return target
