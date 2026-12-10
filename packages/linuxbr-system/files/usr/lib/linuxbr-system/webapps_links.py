"""Route selected web addresses to installed profiles, with a browser fallback."""

import json
import os
from urllib.parse import unquote, urlsplit

from gi.repository import Gio

import webapps_backend as backend


HANDLER = 'linuxbr-web-links.desktop'


def path():
    return backend.config_home() / 'linuxbr/webapps-links.json'


def read():
    record = path()
    if record.is_symlink():
        raise ValueError('A configuração de links é um link simbólico.')
    try:
        if record.stat().st_size > 512 * 1024:
            raise ValueError('A configuração de links excede o tamanho esperado.')
        result = json.loads(record.read_text(encoding='utf-8'))
    except FileNotFoundError:
        return {'rules': {}, 'fallback': {}}
    if not isinstance(result, dict) or any(not isinstance(result.get(key), dict) for key in ('rules', 'fallback')):
        raise ValueError('A configuração de links está inválida.')
    return result


def save(settings):
    backend.atomic_write(path(), json.dumps(settings, ensure_ascii=False, indent=2) + '\n')


def safe_route_path(raw):
    value = unquote(raw or '/', errors='strict')
    if (len(value) > 2048 or not value.startswith('/') or '\\' in value or '%' in value or '//' in value
            or any(part in ('.', '..') for part in value.split('/')) or any(ord(c) <= 32 or ord(c) == 127 for c in value)):
        raise ValueError('Informe um caminho HTTPS simples do mesmo site.')
    return value.rstrip('/') or '/'


def incoming(raw):
    if not isinstance(raw, str) or len(raw) > 8192 or any(ord(c) < 33 or ord(c) == 127 for c in raw) or '\\' in raw:
        raise ValueError('Endereço de link inválido.')
    parts = urlsplit(raw)
    if parts.scheme not in ('http', 'https') or not parts.hostname or parts.username or parts.password:
        raise ValueError('Use um endereço HTTP ou HTTPS sem credenciais no link.')
    parts.port
    return parts


def same_origin_start(item, raw):
    parts = incoming(raw)
    canonical = backend.clean_url(raw.partition('?')[0].partition('#')[0])
    if urlsplit(item['url']).netloc != urlsplit(canonical).netloc:
        raise ValueError('Este endereço pertence a outro site.')
    safe_route_path(parts.path)
    return raw


def scope_for(identifier):
    item = backend.read_record(identifier)
    return read()['rules'].get(backend.app_id(item['url']), '')


def set_scope(identifier, value):
    item = backend.read_record(identifier)
    app = backend.app_id(item['url'])
    settings = read()
    rules = settings['rules']
    if not value.strip():
        rules.pop(app, None)
    else:
        value = same_origin_start(item, value.strip())
        parts = urlsplit(value)
        if parts.query or parts.fragment:
            raise ValueError('Informe o endereço base sem consulta ou fragmento.')
        scope = 'https://' + urlsplit(backend.clean_url(value)).netloc + safe_route_path(parts.path)
        if any(key != app and existing == scope for key, existing in rules.items()):
            raise ValueError('Esse endereço já é recebido por outro webapp instalado.')
        rules[app] = scope
    save(settings)


def matching_profiles(raw):
    parts = incoming(raw)
    if parts.scheme != 'https':
        return []
    try:
        site = urlsplit(backend.clean_url(raw.partition('?')[0].partition('#')[0])).netloc
        requested = safe_route_path(parts.path)
    except ValueError:
        return []
    rules = read()['rules']
    candidates = []
    for item in backend.installed():
        scope = rules.get(backend.app_id(item['url']))
        if not isinstance(scope, str):
            continue
        try:
            checked = same_origin_start(item, scope)
            parsed = urlsplit(backend.clean_url(checked))
            allowed = safe_route_path(parsed.path)
        except (ValueError, UnicodeError):
            continue
        if parsed.netloc == site and (allowed == '/' or requested == allowed or requested.startswith(allowed + '/')):
            candidates.append((len(allowed), item))
    if not candidates:
        return []
    longest = max(score for score, _ in candidates)
    return [item for score, item in candidates if score == longest]


def registered(scheme):
    app = Gio.AppInfo.get_default_for_type('x-scheme-handler/' + scheme, True)
    return app.get_id() if app is not None else None


def select_browser(identifier, scheme):
    app = Gio.DesktopAppInfo.new(identifier)
    if app is None or not app.set_as_default_for_type('x-scheme-handler/' + scheme):
        raise ValueError('Não foi possível registrar o tratamento de links ' + scheme.upper() + '.')
    if registered(scheme) != identifier:
        raise ValueError('O padrão adotado pela sessão não corresponde à configuração solicitada.')


def fallback(scheme):
    identifier = read()['fallback'].get(scheme)
    if not identifier or identifier == HANDLER:
        raise ValueError('Escolha um navegador padrão nas configurações de aplicativos.')
    return backend._browser_entry(identifier)


def handler_enabled():
    return any(registered(scheme) == HANDLER for scheme in ('http', 'https'))


def set_handler(enabled):
    if os.geteuid() == 0:
        raise ValueError('Configure os links na sua própria conta.')
    settings = read()
    schemes = ('http', 'https')
    before = {scheme: registered(scheme) for scheme in schemes}
    if enabled:
        browsers = {scheme: fallback(scheme) if before[scheme] == HANDLER else backend._browser_entry(before[scheme] or '')
                    for scheme in schemes}
        settings['fallback'] = browsers
        save(settings)
        desired = dict.fromkeys(schemes, HANDLER)
    else:
        desired = {scheme: fallback(scheme) if before[scheme] == HANDLER else before[scheme] for scheme in schemes}
    try:
        for scheme, identifier in desired.items():
            if identifier != before[scheme]:
                select_browser(identifier, scheme)
    except Exception:
        for scheme, identifier in before.items():
            if identifier and registered(scheme) != identifier:
                select_browser(identifier, scheme)
        raise


def open_browser(raw):
    parts = incoming(raw)
    assigned = registered(parts.scheme)
    identifier = fallback(parts.scheme) if assigned == HANDLER else backend._browser_entry(assigned or '')
    app = Gio.DesktopAppInfo.new(identifier)
    if app is None or not app.launch_uris([raw], None):
        raise ValueError('O navegador escolhido está indisponível na sessão.')
