"""Service for staged Linux BR package authorizations and support requests."""
import argparse
import base64
import binascii
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import sqlite3
import stat
import subprocess
import sys

import device_identity
import quarantine_policy
import temporary_grants


NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}')
HASH = re.compile(r'[a-f0-9]{64}')
TOKEN = re.compile(r'[A-Za-z0-9_-]{43}')
REQUEST_ID = re.compile(r'[a-f0-9]{32}')
VERSION = re.compile(r'[0-9][A-Za-z0-9.+~:-]{0,79}')
RULE_ID = re.compile(r'[a-z][a-z0-9-]{0,60}')
DEB_FIELDS = {'Package': re.compile(r'[a-z0-9][a-z0-9+.-]{1,199}'),
              'Version': re.compile(r'[0-9][A-Za-z0-9.+~:-]{0,199}'),
              'Architecture': re.compile(r'[a-z0-9][a-z0-9-]{0,29}')}
EDITIONS = {'desktop', 'vm-server'}
TICKET_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.#/-]{0,119}')
KEY_ID = re.compile(r'[A-Fa-f0-9]{40}')
WINDOW_TIME = re.compile(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2})?'
                         r'(?:Z|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])')
MAX_BODY = 16384
WAVES = {'pilot', 'general'}
ROLES = {'admin', 'release', 'support', 'audit'}
FILES = Path(__file__).resolve().parent
SCHEMA = """
CREATE TABLE settings (id INTEGER PRIMARY KEY CHECK (id=1), organization TEXT NOT NULL,
                       revision TEXT, general INTEGER NOT NULL DEFAULT 0,
                       paused INTEGER NOT NULL DEFAULT 0);
CREATE TABLE revisions (name TEXT PRIMARY KEY, archives TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE policy_profiles (name TEXT PRIMARY KEY, rules TEXT NOT NULL, created TEXT NOT NULL);
CREATE TABLE operators (name TEXT PRIMARY KEY, token_hash TEXT UNIQUE NOT NULL, role TEXT NOT NULL);
CREATE TABLE devices (name TEXT PRIMARY KEY, wave TEXT NOT NULL, token_hash TEXT UNIQUE NOT NULL,
                      enabled INTEGER NOT NULL DEFAULT 1, last_contact TEXT, release TEXT,
                      free_bytes INTEGER, reboot_pending INTEGER);
CREATE TABLE results (device TEXT NOT NULL REFERENCES devices(name),
                      revision TEXT NOT NULL REFERENCES revisions(name),
                      state TEXT NOT NULL, checked TEXT NOT NULL,
                      PRIMARY KEY(device, revision));
CREATE TABLE policy_assignments (device TEXT PRIMARY KEY REFERENCES devices(name),
                                 profile TEXT NOT NULL REFERENCES policy_profiles(name));
CREATE TABLE diagnostics (id TEXT PRIMARY KEY, device TEXT NOT NULL REFERENCES devices(name),
                          created TEXT NOT NULL, expires TEXT NOT NULL,
                          state TEXT NOT NULL, report TEXT, completed TEXT);
CREATE UNIQUE INDEX pending_diagnostics ON diagnostics(device) WHERE state='pending';
CREATE TABLE audit (id INTEGER PRIMARY KEY, checked TEXT NOT NULL,
                    actor TEXT NOT NULL, action TEXT NOT NULL, target TEXT);
"""
WINDOW_SCHEMA = """CREATE TABLE IF NOT EXISTS maintenance_windows (
    revision TEXT PRIMARY KEY REFERENCES revisions(name),
    starts_at TEXT NOT NULL,
    ends_at TEXT NOT NULL
)"""
POLICY_SCHEMAS = (
    """CREATE TABLE IF NOT EXISTS revision_packages (
           revision TEXT PRIMARY KEY REFERENCES revisions(name), packages TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS policy_exceptions (
           device TEXT PRIMARY KEY REFERENCES devices(name), expires TEXT NOT NULL, reason TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS policy_reviews (
           device TEXT PRIMARY KEY REFERENCES devices(name), requested_by TEXT NOT NULL,
           profile TEXT NOT NULL REFERENCES policy_profiles(name), previous TEXT, expires TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS revision_health (
           revision TEXT PRIMARY KEY REFERENCES revisions(name), checks TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS device_retirements (
           device TEXT PRIMARY KEY REFERENCES devices(name), requested TEXT NOT NULL, completed TEXT)""",
    """CREATE TABLE IF NOT EXISTS diagnostic_consent (
           id TEXT PRIMARY KEY REFERENCES diagnostics(id) ON DELETE CASCADE,
           operator TEXT NOT NULL, access_until TEXT)""",
    """CREATE TABLE IF NOT EXISTS device_attributes (
           device TEXT PRIMARY KEY REFERENCES devices(name), edition TEXT,
           site TEXT, labels TEXT NOT NULL DEFAULT '[]')""",
    """CREATE TABLE IF NOT EXISTS fleet_groups (
           name TEXT PRIMARY KEY, criteria TEXT NOT NULL, modified TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS fleet_members (
           group_name TEXT NOT NULL REFERENCES fleet_groups(name) ON DELETE CASCADE,
           device TEXT NOT NULL REFERENCES devices(name), PRIMARY KEY(group_name,device))""",
    """CREATE INDEX IF NOT EXISTS fleet_members_device ON fleet_members(device,group_name)""",
    """CREATE TABLE IF NOT EXISTS incidents (
           id TEXT PRIMARY KEY, device TEXT NOT NULL REFERENCES devices(name),
           revision TEXT NOT NULL REFERENCES revisions(name), first_seen TEXT NOT NULL,
           last_seen TEXT NOT NULL, reports INTEGER NOT NULL, state TEXT NOT NULL, ticket TEXT,
           UNIQUE(device,revision))""",
    """CREATE TABLE IF NOT EXISTS enrollment_codes (
           id TEXT PRIMARY KEY, device TEXT NOT NULL, site TEXT NOT NULL, wave TEXT NOT NULL,
           code_hash TEXT UNIQUE NOT NULL, issued TEXT NOT NULL, expires TEXT NOT NULL,
           used TEXT, revoked TEXT)""",
    """CREATE INDEX IF NOT EXISTS enrollment_codes_device ON enrollment_codes(device,expires)""",
    """CREATE TABLE IF NOT EXISTS archive_keys (
           device TEXT PRIMARY KEY REFERENCES devices(name), fingerprints TEXT NOT NULL, observed TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS key_transition (
           id INTEGER PRIMARY KEY CHECK (id=1), old_key TEXT NOT NULL, new_key TEXT NOT NULL, old_expires TEXT,
           phase TEXT NOT NULL, modified TEXT NOT NULL)""",
    *temporary_grants.SCHEMAS,
    *device_identity.SCHEMAS,
    *quarantine_policy.SCHEMAS,
)
CRITICAL_POLICY = ('login', 'ssh', 'remote-access', 'directory-auth', 'authentication', 'pam')
HEALTH_NAMES = {'services': re.compile(r'[A-Za-z0-9][A-Za-z0-9_.@-]{0,119}\.service'),
                'packages': re.compile(r'[a-z0-9][a-z0-9+.-]{0,119}(?::[a-z0-9-]{1,20})?')}


class ServiceError(ValueError):
    def __init__(self, message, status='400 Bad Request'):
        super().__init__(message)
        self.status = status


def now():
    return datetime.now(timezone.utc)


def checked(value, pattern, message):
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise ServiceError(message)
    return value


def window_time(value):
    error = 'Informe data, horário e fuso da janela de manutenção.'
    checked(value, WINDOW_TIME, error)
    try:
        return datetime.fromisoformat(value.replace('Z', '+00:00')).astimezone(timezone.utc)
    except (ValueError, OverflowError) as exc:
        raise ServiceError(error) from exc


def normalized_window(value):
    if not isinstance(value, dict) or value.keys() != {'starts_at', 'ends_at'}:
        raise ServiceError('Informe o início e o fim da janela de manutenção.')
    start, end = window_time(value['starts_at']), window_time(value['ends_at'])
    if end <= start:
        raise ServiceError('O fim da janela precisa ser depois do início.')
    return {'starts_at': start.isoformat(), 'ends_at': end.isoformat()}


def window_state(window, instant):
    if window is None:
        return 'none'
    if instant < window_time(window['starts_at']):
        return 'scheduled'
    if instant >= window_time(window['ends_at']):
        return 'closed'
    return 'open'


def digest(data):
    return hashlib.sha256(data.encode('ascii')).hexdigest()


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8')


def package_metadata(path):
    if path.suffix != '.deb':
        raise ServiceError('Use os arquivos DEB exatos da transação.')
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(descriptor, 'rb') as archive:
        before = os.fstat(descriptor)
        if not stat.S_ISREG(before.st_mode):
            raise ServiceError('O pacote DEB precisa ser um arquivo regular.')
        try:
            raw = subprocess.check_output(['/usr/bin/dpkg-deb', '--field', f'/proc/self/fd/{descriptor}', *DEB_FIELDS],
                                          pass_fds=(descriptor,), timeout=20, stderr=subprocess.DEVNULL,
                                          env={'PATH': '/usr/bin:/bin', 'LC_ALL': 'C'})
            fields = dict(line.split(': ', 1) for line in raw.decode('ascii').splitlines())
        except (OSError, subprocess.SubprocessError, UnicodeError, ValueError) as error:
            raise ServiceError(f'Não foi possível ler os metadados de {path.name}.') from error
        if fields.keys() != DEB_FIELDS.keys() or any(not rule.fullmatch(fields[key]) for key, rule in DEB_FIELDS.items()):
            raise ServiceError(f'Metadados DEB inválidos em {path.name}.')
        archive.seek(0)
        sha256 = hashlib.file_digest(archive, 'sha256').hexdigest()
        after = os.fstat(descriptor)
        if (before.st_size, before.st_mtime_ns, before.st_ctime_ns) != (after.st_size, after.st_mtime_ns, after.st_ctime_ns):
            raise ServiceError(f'O pacote {path.name} mudou durante a leitura.')
    return {'name': fields['Package'], 'version': fields['Version'], 'architecture': fields['Architecture'],
            'sha256': sha256}


def inventory_fields(value):
    required = {'release', 'free_bytes', 'reboot_pending'}
    if not isinstance(value, dict) or not required <= value.keys() <= required | {'edition', 'archive_keys'}:
        raise ServiceError('Inventário inválido.')
    release = value['release']
    free_bytes = value['free_bytes']
    if release is not None:
        checked(release, VERSION, 'Versão inválida no inventário.')
    if type(free_bytes) is not int or not 0 <= free_bytes <= 2**63 - 1:
        raise ServiceError('Espaço inválido no inventário.')
    if type(value['reboot_pending']) is not bool:
        raise ServiceError('Estado de reinício inválido.')
    return release, free_bytes, value['reboot_pending']


def checked_edition(value):
    if not isinstance(value, str) or value not in EDITIONS:
        raise ServiceError('Edição do Linux BR inválida.')
    return value


def checked_labels(value):
    if not isinstance(value, list) or len(value) > 24:
        raise ServiceError('Informe até 24 etiquetas.')
    return sorted({checked(label, NAME, 'Etiqueta inválida.') for label in value})


def group_criteria(value):
    fields = {'edition', 'release', 'site', 'labels'}
    if not isinstance(value, dict) or not value or not value.keys() <= fields:
        raise ServiceError('Informe ao menos um critério válido para o grupo.')
    criteria = {}
    if 'edition' in value:
        criteria['edition'] = checked_edition(value['edition'])
    if 'release' in value:
        criteria['release'] = checked(value['release'], VERSION, 'Versão inválida.')
    if 'site' in value:
        criteria['site'] = checked(value['site'], NAME, 'Unidade inválida.')
    if 'labels' in value:
        labels = checked_labels(value['labels'])
        if labels:
            criteria['labels'] = labels
    if not criteria:
        raise ServiceError('Informe ao menos um critério válido para o grupo.')
    return criteria


def diagnostic_report(value):
    if (not isinstance(value, dict) or value.keys() != {'schema', 'diagnóstico'}
            or type(value['schema']) is not int or value['schema'] != 1):
        raise ServiceError('Relatório de diagnóstico inválido.')
    categories = value['diagnóstico']
    status = {'active', 'inactive', 'failed', 'activating', 'deactivating', 'indisponível'}
    checks = {
        'Sistema e espaço': {
            'versão': lambda v: v == 'indisponível' or isinstance(v, str) and VERSION.fullmatch(v),
            'kernel': lambda v: isinstance(v, str) and re.fullmatch(r'[A-Za-z0-9._+-]{1,128}', v),
            'espaço livre no sistema (bytes)': lambda v: type(v) is int and 0 <= v <= 2**63 - 1,
        },
        'Rede': {'conectividade': lambda v: isinstance(v, str) and
                 v in {'none', 'portal', 'limited', 'full', 'unknown', 'indisponível'}},
        'Atualização e recuperação': {
            'reinício solicitado pelo sistema': lambda v: type(v) is bool,
            'destino de recuperação configurado': lambda v: type(v) is bool,
            'última proteção': lambda v: isinstance(v, str) and
            v in {'created', 'failed', 'disabled', 'not-configured', 'indisponível'},
            'revisão associada à proteção': lambda v: isinstance(v, str) and NAME.fullmatch(v),
            'revisão preparada nesta conta': lambda v: isinstance(v, str) and NAME.fullmatch(v),
            'código da última proteção': lambda v: type(v) is int and -255 <= v <= 255,
        },
        'Sessão gráfica e captura': {
            'sessão': lambda v: isinstance(v, str) and v in {'wayland', 'x11', 'indisponível'},
            **{name: lambda v: isinstance(v, str) and v in status for name in (
                'xdg-desktop-portal', 'plasma-xdg-desktop-portal-kde',
                'plasma-kwin_wayland', 'pipewire', 'wireplumber')},
            **{name: lambda v: v == 'indisponível' or type(v) is int and 0 <= v <= 30 for name in (
                'avisos do portal KDE nas últimas 24 h', 'avisos do KWin nas últimas 24 h')},
        },
    }
    if not isinstance(categories, dict) or not categories:
        raise ServiceError('Escolha pelo menos uma categoria para o diagnóstico.')
    for category, fields in categories.items():
        if category not in checks or not isinstance(fields, dict) or not fields:
            raise ServiceError('Categoria de diagnóstico inválida.')
        for key, item in fields.items():
            if key not in checks[category] or not checks[category][key](item):
                raise ServiceError('Campo de diagnóstico inválido.')
    return value


def policy_rules(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 30:
        raise ServiceError('O perfil precisa de 1 a 30 regras.')
    seen = set()
    for rule in value:
        if (not isinstance(rule, dict) or rule.keys() != {'id', 'required', 'value'}
                or type(rule['required']) is not bool):
            raise ServiceError('Regra de política inválida.')
        identifier = checked(rule['id'], RULE_ID, 'Identificador de regra inválido.')
        if identifier in seen or len(json_bytes(rule['value'])) > 2048:
            raise ServiceError('Regra duplicada ou fora do limite.')
        seen.add(identifier)
        data = rule['value']
        if identifier in ('store-snap', 'store-brew') and type(data) is not bool:
            raise ServiceError('A permissão da fonte da Loja precisa ser true ou false.')
        if identifier == 'work-folder' and (not isinstance(data, str) or not 1 <= len(data) <= 80
                or data.strip() != data or not any(c.isalnum() for c in data)
                or not all(c.isalnum() or c in ' _-' for c in data)):
            raise ServiceError('Nome da pasta de trabalho inválido.')
        if identifier == 'store-search' and (not isinstance(data, list) or not 1 <= len(data) <= 12
                or any(not isinstance(term, str) or not 1 <= len(term) <= 80 or not term.strip()
                       or not all(c.isprintable() for c in term) for term in data)):
            raise ServiceError('Termos de pesquisa da Loja inválidos.')
    if len(json_bytes(value)) > MAX_BODY:
        raise ServiceError('Perfil de política grande demais.')
    return value


def critical_rules(rules):
    return [rule['id'] for rule in rules if any(
        rule['id'] == name or rule['id'].startswith(name + '-') for name in CRITICAL_POLICY)]


def health_checks(value):
    if not isinstance(value, dict) or set(value) != set(HEALTH_NAMES):
        raise ServiceError('Informe listas de serviços e pacotes para verificar após o boot.')
    for field, pattern in HEALTH_NAMES.items():
        items = value[field]
        if (not isinstance(items, list) or len(items) > 12
                or any(not isinstance(item, str) or not pattern.fullmatch(item) for item in items)
                or len(items) != len(set(items))):
            raise ServiceError('Use até 12 nomes distintos de serviços e pacotes.')
    return value


class Service:
    def __init__(self, database, signer=None, public_origin=None, identity_authority=None):
        self.database = Path(database)
        self.signer = signer
        self.public_origin = public_origin
        self.identity_authority = identity_authority

    def connect(self):
        connection = sqlite3.connect(self.database, timeout=5)
        connection.row_factory = sqlite3.Row
        connection.execute('PRAGMA foreign_keys=ON')
        return connection

    def initialize(self, organization):
        checked(organization, NAME, 'Organização inválida.')
        descriptor = os.open(self.database, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        os.close(descriptor)
        with closing(self.connect()) as db, db:
            db.executescript(SCHEMA)
            db.execute(WINDOW_SCHEMA)
            for schema in POLICY_SCHEMAS:
                db.execute(schema)
            db.execute('INSERT INTO settings(id,organization) VALUES(1,?)', (organization,))

    @staticmethod
    def audit(db, actor, action, target=None):
        db.execute('INSERT INTO audit(checked,actor,action,target) VALUES(?,?,?,?)',
                   (now().isoformat(), actor, action, target))

    def register(self, name, wave=None, role='admin'):
        checked(name, NAME, 'Nome de cadastro inválido.')
        token = secrets.token_urlsafe(32)
        with closing(self.connect()) as db, db:
            if wave is None:
                if role not in ROLES:
                    raise ServiceError('Papel do operador inválido.')
                db.execute('INSERT INTO operators VALUES(?,?,?)', (name, digest(token), role))
                self.audit(db, 'console', 'cadastro de operador', name)
            else:
                if wave not in WAVES:
                    raise ServiceError('Onda inválida.')
                db.execute('INSERT INTO devices(name,wave,token_hash) VALUES(?,?,?)',
                           (name, wave, digest(token)))
                self.audit(db, 'console', 'cadastro de dispositivo', name)
        return token

    def reset_device_credential(self, device):
        token = secrets.token_urlsafe(32)
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            for schema in POLICY_SCHEMAS:
                db.execute(schema)
            self.enabled_device(db, device)
            db.execute('UPDATE devices SET token_hash=? WHERE name=?', (digest(token), device))
            db.execute('DELETE FROM device_certificates WHERE device=?', (device,))
            db.execute('DELETE FROM device_certificate_nonces WHERE device=?', (device,))
            db.execute("""UPDATE temporary_grants SET state='revoked',changed=? WHERE device=? AND state='pending'""",
                       (now().isoformat(), device))
            self.audit(db, 'console', 'reset-device-certificate', device)
        return token

    def stage(self, revision, paths):
        checked(revision, NAME, 'Revisão inválida.')
        if not 1 <= len(paths) <= 512:
            raise ServiceError('Informe de 1 a 512 arquivos DEB.')
        packages = sorted((package_metadata(path) for path in paths),
                          key=lambda item: (item['name'], item['architecture']))
        archives = sorted(item['sha256'] for item in packages)
        if len({(item['name'], item['architecture']) for item in packages}) != len(packages):
            raise ServiceError('Inclua exatamente uma versão para cada combinação de pacote e arquitetura.')
        with closing(self.connect()) as db, db:
            for schema in POLICY_SCHEMAS:
                db.execute(schema)
            db.execute('INSERT INTO revisions VALUES(?,?,?)',
                       (revision, json.dumps(archives), now().isoformat()))
            db.execute('INSERT INTO revision_packages VALUES(?,?)', (revision, json.dumps(packages)))
            self.audit(db, 'console', 'revisão cadastrada', revision)

    @staticmethod
    def revision_packages(db, revision):
        row = db.execute('SELECT packages FROM revision_packages WHERE revision=?', (revision,)).fetchone()
        return json.loads(row['packages']) if row else None

    def stage_policy(self, name, rules):
        checked(name, NAME, 'Identificador de política inválido.')
        with closing(self.connect()) as db, db:
            db.execute('INSERT INTO policy_profiles VALUES(?,?,?)',
                       (name, json_bytes(policy_rules(rules)).decode('utf-8'), now().isoformat()))
            self.audit(db, 'console', 'política cadastrada', name)

    def stage_health(self, revision, checks):
        checked(revision, NAME, 'Revisão inválida.')
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            for schema in POLICY_SCHEMAS:
                db.execute(schema)
            if db.execute("SELECT 1 FROM audit WHERE action='pilot' AND target=?", (revision,)).fetchone():
                raise ServiceError('Cadastre os testes antes de liberar a revisão para o piloto.')
            db.execute('INSERT INTO revision_health VALUES(?,?)',
                       (revision, json_bytes(health_checks(checks)).decode('utf-8')))
            self.audit(db, 'console', 'saúde da revisão cadastrada', revision)

    @staticmethod
    def health_for(db, revision):
        row = db.execute('SELECT checks FROM revision_health WHERE revision=?', (revision,)).fetchone()
        return json.loads(row['checks']) if row else None

    @staticmethod
    def prune(db):
        instant = now()
        db.execute("UPDATE diagnostics SET state='expired' WHERE state='pending' AND expires<=?",
                   (instant.isoformat(),))
        db.execute('DELETE FROM diagnostics WHERE created<=?', ((instant - timedelta(days=7)).isoformat(),))

    @staticmethod
    def active(db):
        return db.execute('SELECT * FROM settings WHERE id=1').fetchone()

    @staticmethod
    def maintenance_window(db, revision):
        row = db.execute('SELECT starts_at,ends_at FROM maintenance_windows WHERE revision=?',
                         (revision,)).fetchone()
        return dict(row) if row else None

    def change_window(self, db, actor, payload):
        revision = checked(payload.get('target'), NAME, 'Revisão inválida.')
        if not db.execute('SELECT 1 FROM revisions WHERE name=?', (revision,)).fetchone():
            raise ServiceError('A revisão não está cadastrada.', '409 Conflict')
        current = self.maintenance_window(db, revision)
        if 'expected_window' not in payload or payload['expected_window'] != current:
            raise ServiceError('A janela mudou. Atualize o painel antes de confirmar.', '409 Conflict')
        if payload['action'] == 'clear-window':
            if current is None:
                raise ServiceError('Esta revisão já está sem janela de manutenção.', '409 Conflict')
            db.execute('DELETE FROM maintenance_windows WHERE revision=?', (revision,))
            action, window = 'clear-window', current
        else:
            window = normalized_window(payload.get('window'))
            db.execute("""INSERT INTO maintenance_windows(revision,starts_at,ends_at) VALUES(?,?,?)
                       ON CONFLICT(revision) DO UPDATE SET starts_at=excluded.starts_at,ends_at=excluded.ends_at""",
                       (revision, window['starts_at'], window['ends_at']))
            action = 'reschedule-window' if current else 'set-window'
        self.audit(db, actor, action, f"{revision} · {window['starts_at']} → {window['ends_at']}")
        return {'ok': True}

    @staticmethod
    def policy_for(db, device):
        row = db.execute('SELECT profile FROM policy_assignments WHERE device=?', (device,)).fetchone()
        return row['profile'] if row else None

    @staticmethod
    def policy_by_name(db, profile):
        profile = checked(profile, NAME, 'Perfil inválido.')
        row = db.execute('SELECT rules FROM policy_profiles WHERE name=?', (profile,)).fetchone()
        if not row:
            raise ServiceError('Perfil não cadastrado.')
        return json.loads(row['rules'])

    @staticmethod
    def enabled_device(db, name):
        checked(name, NAME, 'Dispositivo inválido.')
        row = db.execute('SELECT name,wave FROM devices WHERE name=? AND enabled=1', (name,)).fetchone()
        if row is None:
            raise ServiceError('Dispositivo não cadastrado ou desabilitado.')
        return row

    def simulate_policy(self, db, target, profile):
        device = self.enabled_device(db, target)
        rules = self.policy_by_name(db, profile)
        current = self.policy_for(db, target)
        exception = db.execute('SELECT expires,reason FROM policy_exceptions WHERE device=? AND expires>?',
                               (target, now().isoformat())).fetchone()
        return dict(device=target, wave=device['wave'], proposed=profile, current=current,
                    exception=dict(exception) if exception else None, critical=critical_rules(rules),
                    previous_rules=self.policy_by_name(db, current) if current else [],
                    proposed_rules=rules, precedence=[
                        'Exceção temporária ativa suspende a entrega da política.',
                        'A atribuição explícita por dispositivo seleciona um perfil inteiro.',
                        'Políticas obrigatórias são conferidas pelo sistema do dispositivo.',
                    ])

    def assign_policy(self, db, actor, target, profile):
        db.execute("""INSERT INTO policy_assignments(device,profile) VALUES(?,?)
                      ON CONFLICT(device) DO UPDATE SET profile=excluded.profile""", (target, profile))
        db.execute('DELETE FROM policy_reviews WHERE device=?', (target,))
        self.audit(db, actor, 'assign-policy', target + ' · ' + profile)

    def change_policy(self, db, actor, payload):
        action, target = payload['action'], payload.get('target')
        self.enabled_device(db, target)
        if action == 'assign-policy':
            profile = payload.get('profile')
            rules = self.policy_by_name(db, profile)
            previous = self.policy_for(db, target)
            affected = critical_rules(rules) or previous and critical_rules(self.policy_by_name(db, previous))
            if affected:
                expires = (now() + timedelta(hours=24)).isoformat()
                db.execute("""INSERT INTO policy_reviews(device,requested_by,profile,previous,expires)
                              VALUES(?,?,?,?,?) ON CONFLICT(device) DO UPDATE SET
                              requested_by=excluded.requested_by,profile=excluded.profile,
                              previous=excluded.previous,expires=excluded.expires""",
                           (target, actor, profile, previous, expires))
                self.audit(db, actor, 'request-policy-review', target + ' · ' + profile)
                return {'ok': True, 'pending_review': True}
            self.assign_policy(db, actor, target, profile)
        elif action == 'approve-policy':
            review = db.execute('SELECT * FROM policy_reviews WHERE device=? AND expires>?',
                                (target, now().isoformat())).fetchone()
            if not review or review['requested_by'] == actor or review['profile'] != payload.get('profile'):
                raise ServiceError('A revisão expirou ou precisa de outro operador de aprovação.', '409 Conflict')
            if self.policy_for(db, target) != review['previous']:
                raise ServiceError('A política atual mudou. Solicite uma nova revisão.', '409 Conflict')
            self.assign_policy(db, actor, target, review['profile'])
            self.audit(db, actor, action, target + ' · ' + review['profile'])
        elif action == 'clear-policy':
            existing = self.policy_for(db, target)
            if existing and critical_rules(self.policy_by_name(db, existing)):
                raise ServiceError('Atribua uma política substituta para revisar a retirada das regras críticas.')
            db.execute('DELETE FROM policy_assignments WHERE device=?', (target,))
            db.execute('DELETE FROM policy_reviews WHERE device=?', (target,))
            self.audit(db, actor, action, target)
        elif action == 'pause-policy':
            expires = window_time(payload.get('expires'))
            instant = now()
            reason = payload.get('reason')
            if not instant < expires <= instant + timedelta(days=30):
                raise ServiceError('Escolha um prazo futuro de até 30 dias.')
            if not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 160 or not reason.isprintable():
                raise ServiceError('Informe um motivo de até 160 caracteres.')
            if not self.policy_for(db, target):
                raise ServiceError('Atribua um perfil ao dispositivo antes de suspender a entrega.')
            db.execute("""INSERT INTO policy_exceptions(device,expires,reason) VALUES(?,?,?)
                          ON CONFLICT(device) DO UPDATE SET expires=excluded.expires,reason=excluded.reason""",
                       (target, expires.isoformat(), reason.strip()))
            self.audit(db, actor, action, target + ' · ' + expires.isoformat() + ' · ' + reason.strip())
        else:
            db.execute('DELETE FROM policy_exceptions WHERE device=?', (target,))
            self.audit(db, actor, action, target)
        return {'ok': True}

    def export_audit(self, db, actor, payload):
        interval = normalized_window(payload)
        start, end = interval['starts_at'], interval['ends_at']
        rows = db.execute('SELECT * FROM audit WHERE checked>=? AND checked<? ORDER BY id LIMIT 10001',
                          (start, end)).fetchall()
        if len(rows) > 10000:
            raise ServiceError('Reduza o intervalo para exportar até 10.000 eventos.')
        self.audit(db, actor, 'export-audit', start + ' → ' + end)
        return self.signer(json_bytes(dict(schema=1, kind='linuxbr-organization-audit',
                                           organization=self.active(db)['organization'],
                                           exported_at=now().isoformat(), interval=interval,
                                           events=[dict(row) for row in rows])))

    def sync_fleet_member(self, db, device, group, criteria):
        labels = set(json.loads(device['labels'] or '[]'))
        matches = bool(device['enabled']) and not device['retiring'] and all(
            set(value) <= labels if key == 'labels' else device[key] == value
            for key, value in criteria.items())
        args = group, device['name']
        if matches:
            changed = db.execute('INSERT OR IGNORE INTO fleet_members VALUES(?,?)', args).rowcount
        else:
            changed = db.execute('DELETE FROM fleet_members WHERE group_name=? AND device=?', args).rowcount
        if changed:
            self.audit(db, 'sistema', 'fleet-enter' if matches else 'fleet-exit', f"{group} · {device['name']}")

    @staticmethod
    def fleet_devices(db, name=None):
        statement = """SELECT d.name,d.enabled,d.release,a.edition,a.site,a.labels,t.requested AS retiring
                       FROM devices d LEFT JOIN device_attributes a ON a.device=d.name
                       LEFT JOIN device_retirements t ON t.device=d.name"""
        if name is not None:
            return db.execute(statement + ' WHERE d.name=?', (name,)).fetchall()
        return db.execute(statement + ' ORDER BY d.name').fetchall()

    def sync_fleet_device(self, db, name):
        device = self.fleet_devices(db, name)[0]
        for group in db.execute('SELECT name,criteria FROM fleet_groups'):
            self.sync_fleet_member(db, device, group['name'], json.loads(group['criteria']))

    def update_inventory(self, db, name, payload):
        release, free_bytes, reboot = inventory_fields(payload)
        db.execute('UPDATE devices SET release=?,free_bytes=?,reboot_pending=? WHERE name=?',
                   (release, free_bytes, reboot, name))
        if 'edition' in payload:
            edition = payload['edition']
            if edition is not None:
                edition = checked_edition(edition)
            db.execute('''INSERT INTO device_attributes(device,edition) VALUES(?,?)
                          ON CONFLICT(device) DO UPDATE SET edition=excluded.edition''', (name, edition))
        if 'archive_keys' in payload:
            received = payload['archive_keys']
            if received is None:
                db.execute('DELETE FROM archive_keys WHERE device=?', (name,))
            else:
                if not isinstance(received, list) or len(received) > 16:
                    raise ServiceError('Inventário de chaves APT inválido.')
                keys = sorted({checked(key, KEY_ID, 'Identidade de chave APT inválida.').upper() for key in received})
                db.execute('''INSERT INTO archive_keys VALUES(?,?,?) ON CONFLICT(device) DO UPDATE
                              SET fingerprints=excluded.fingerprints, observed=excluded.observed''',
                           (name, json.dumps(keys), now().isoformat()))
        self.sync_fleet_device(db, name)

    @staticmethod
    def transition_status(db):
        transition = db.execute('SELECT * FROM key_transition WHERE id=1').fetchone()
        if not transition:
            return None
        groups = {wave: {'total': 0, 'new': 0, 'without_old': 0, 'missing': []} for wave in sorted(WAVES)}
        instant = now()
        fresh = (instant - timedelta(days=1)).isoformat()
        for item in db.execute('''SELECT d.name,d.wave,k.fingerprints,k.observed FROM devices d
                LEFT JOIN archive_keys k ON k.device=d.name LEFT JOIN device_retirements t ON t.device=d.name
                WHERE d.enabled=1 AND t.requested IS NULL ORDER BY d.name'''):
            wave = groups[item['wave']]
            wave['total'] += 1
            fingerprints = json.loads(item['fingerprints']) if item['observed'] and item['observed'] >= fresh else []
            if transition['new_key'] in fingerprints:
                wave['new'] += 1
                wave['without_old'] += int(transition['old_key'] not in fingerprints)
            else:
                wave['missing'].append(item['name'])
        expires = (window_time(transition['old_expires']) - instant).total_seconds() if transition['old_expires'] else None
        return {**dict(transition), 'groups': groups,
                'old_days_remaining': int(expires // 86400) if expires is not None else None}

    def change_transition(self, db, actor, payload):
        action = payload['action']
        state = self.transition_status(db)
        if action == 'open-key-transition':
            if state and state['phase'] != 'retired':
                raise ServiceError('Conclua a transição em andamento antes de iniciar outra.', '409 Conflict')
            old, new = [checked(payload.get(key), KEY_ID, 'Impressão digital inválida.').upper() for key in ('old', 'new')]
            expiry = payload.get('old_expires')
            if expiry is not None:
                expiry = window_time(expiry).isoformat(timespec='seconds')
            if old == new:
                raise ServiceError('Selecione duas chaves diferentes.')
            db.execute('INSERT OR REPLACE INTO key_transition VALUES(1,?,?,?,?,?)',
                       (old, new, expiry, 'pilot', now().isoformat()))
            self.audit(db, actor, action, f'{old} → {new}')
            return {'ok': True}
        if not state or payload.get('expected_modified') != state['modified']:
            raise ServiceError('A transição mudou. Atualize o painel.', '409 Conflict')
        phase = state['phase']
        pilot = state['groups']['pilot']
        general = state['groups']['general']
        if not (pilot['total'] or general['total']):
            raise ServiceError('Nenhum dispositivo ativo está disponível para conferir a transição.', '409 Conflict')
        if phase == 'pilot' and pilot['total'] and pilot['new'] == pilot['total']:
            updated = 'general'
        elif phase == 'general' and all(group['total'] == group['new'] for group in (pilot, general)):
            if payload.get('signed_publication_confirmed') is not True:
                raise ServiceError('Confirme a assinatura da publicação com a nova chave antes de avançar.')
            updated = 'published'
        elif phase == 'published' and all(group['total'] == group['without_old'] for group in (pilot, general)):
            updated = 'retired'
        else:
            raise ServiceError('Aguarde o inventário atualizado de todos os equipamentos da etapa.', '409 Conflict')
        db.execute('UPDATE key_transition SET phase=?,modified=? WHERE id=1', (updated, now().isoformat()))
        self.audit(db, actor, action, f"{state['new_key']} · {updated}")
        return {'ok': True}

    def change_fleet(self, db, actor, payload):
        action = payload['action']
        target = checked(payload.get('target'), NAME, 'Identificador inválido.')
        if action == 'set-device-attributes':
            if not self.fleet_devices(db, target):
                raise ServiceError('Dispositivo não encontrado.', '404 Not Found')
            site = payload.get('site')
            if site is not None:
                site = checked(site, NAME, 'Unidade inválida.')
            labels = checked_labels(payload.get('labels'))
            db.execute('''INSERT INTO device_attributes(device,site,labels) VALUES(?,?,?)
                          ON CONFLICT(device) DO UPDATE SET site=excluded.site,labels=excluded.labels''',
                       (target, site, json.dumps(labels)))
            self.audit(db, actor, action, target)
            self.sync_fleet_device(db, target)
            return {'ok': True}

        previous = db.execute('SELECT modified FROM fleet_groups WHERE name=?', (target,)).fetchone()
        if payload.get('expected_modified') != (previous['modified'] if previous else None):
            raise ServiceError('O grupo foi alterado. Atualize o painel.', '409 Conflict')
        if action == 'delete-fleet-group':
            if not previous:
                raise ServiceError('Grupo não encontrado.', '404 Not Found')
            for row in db.execute('SELECT device FROM fleet_members WHERE group_name=?', (target,)):
                self.audit(db, 'sistema', 'fleet-exit', f"{target} · {row['device']}")
            db.execute('DELETE FROM fleet_groups WHERE name=?', (target,))
        else:
            criteria = group_criteria(payload.get('criteria'))
            if not previous and db.execute('SELECT COUNT(*) FROM fleet_groups').fetchone()[0] >= 128:
                raise ServiceError('Limite de 128 grupos dinâmicos atingido.')
            db.execute('''INSERT INTO fleet_groups VALUES(?,?,?) ON CONFLICT(name)
                          DO UPDATE SET criteria=excluded.criteria,modified=excluded.modified''',
                       (target, json.dumps(criteria), now().isoformat()))
            for device in self.fleet_devices(db):
                self.sync_fleet_member(db, device, target, criteria)
        self.audit(db, actor, action, target)
        return {'ok': True}

    def link_incident(self, db, actor, payload):
        identifier = checked(payload.get('target'), REQUEST_ID, 'Identificador de ocorrência inválido.')
        ticket = checked(payload.get('ticket'), TICKET_ID, 'Identificador de chamado inválido.')
        incident = db.execute('SELECT ticket FROM incidents WHERE id=?', (identifier,)).fetchone()
        if not incident:
            raise ServiceError('Ocorrência não encontrada.', '404 Not Found')
        if incident['ticket'] != payload.get('expected_ticket'):
            raise ServiceError('O chamado mudou. Atualize o painel.', '409 Conflict')
        db.execute('UPDATE incidents SET ticket=? WHERE id=?', (ticket, identifier))
        self.audit(db, actor, 'link-incident', f'{identifier} · {ticket}')
        return {'ok': True}

    def issue_enrollment(self, db, actor, payload):
        site = checked(payload.get('site'), NAME, 'Unidade inválida.')
        wave = payload.get('wave')
        if not isinstance(wave, str) or wave not in WAVES:
            raise ServiceError('Onda inválida.')
        hours = payload.get('hours')
        if type(hours) is not int or not 1 <= hours <= 168:
            raise ServiceError('O prazo do código deve ficar entre 1 e 168 horas.')
        devices = payload.get('devices')
        if not isinstance(devices, list) or not 1 <= len(devices) <= 50:
            raise ServiceError('Informe de 1 a 50 dispositivos por lote.')
        names = [checked(name, NAME, 'Identificador de dispositivo inválido.') for name in devices]
        if len(names) != len(set(names)):
            raise ServiceError('Cada nome de dispositivo deve aparecer uma única vez.')
        instant = now()
        issued = instant.isoformat()
        expires = (instant + timedelta(hours=hours)).isoformat()
        codes = []
        for name in names:
            exists = db.execute('SELECT 1 FROM devices WHERE name=?', (name,)).fetchone()
            pending = db.execute('''SELECT 1 FROM enrollment_codes WHERE device=? AND used IS NULL
                                    AND revoked IS NULL AND expires>?''', (name, issued)).fetchone()
            if exists or pending:
                raise ServiceError(f'O dispositivo {name} já foi cadastrado ou tem código em aberto.', '409 Conflict')
            identifier = secrets.token_hex(16)
            code = secrets.token_urlsafe(32)
            db.execute('INSERT INTO enrollment_codes VALUES(?,?,?,?,?,?,?,NULL,NULL)',
                       (identifier, name, site, wave, digest(code), issued, expires))
            codes.append({'id': identifier, 'device': name, 'code': code})
            self.audit(db, actor, 'issue-enrollment', name)
        return {'codes': codes, 'expires': expires}

    def revoke_enrollment(self, db, actor, payload):
        identifier = checked(payload.get('target'), REQUEST_ID, 'Identificador de cadastro inválido.')
        instant = now().isoformat()
        row = db.execute('SELECT * FROM enrollment_codes WHERE id=?', (identifier,)).fetchone()
        if not row or row['used'] or row['revoked'] or row['expires'] <= instant:
            raise ServiceError('O código já não está aguardando cadastro.', '409 Conflict')
        db.execute('UPDATE enrollment_codes SET revoked=? WHERE id=?', (instant, identifier))
        self.audit(db, actor, 'revoke-enrollment', row['device'])
        return {'ok': True}

    def enroll(self, db, payload):
        code = checked(payload.get('code'), TOKEN, 'Código de cadastro inválido.')
        token = checked(payload.get('device_secret'), TOKEN, 'Credencial de dispositivo inválida.')
        expected = self.active(db)['organization']
        if payload.get('organization') != expected:
            raise ServiceError('O endereço confere, mas a organização informada é diferente.', '409 Conflict')
        if secrets.compare_digest(code, token):
            raise ServiceError('A credencial permanente precisa ser independente do código de cadastro.')
        instant = now().isoformat()
        row = db.execute('SELECT * FROM enrollment_codes WHERE code_hash=?', (digest(code),)).fetchone()
        if not row or row['revoked'] or row['expires'] <= instant:
            raise ServiceError('Código indisponível para uso.', '403 Forbidden')
        token_hash = digest(token)
        name = row['device']
        if row['used']:
            device = db.execute('SELECT enabled,token_hash FROM devices WHERE name=?', (name,)).fetchone()
            if not device or not device['enabled'] or not secrets.compare_digest(device['token_hash'], token_hash):
                raise ServiceError('Código indisponível para uso.', '403 Forbidden')
        else:
            if db.execute('SELECT 1 FROM devices WHERE name=? OR token_hash=?', (name, token_hash)).fetchone():
                raise ServiceError('Identidade de dispositivo já cadastrada.', '409 Conflict')
            db.execute('INSERT INTO devices(name,wave,token_hash,last_contact) VALUES(?,?,?,?)',
                       (name, row['wave'], token_hash, instant))
            db.execute('INSERT INTO device_attributes(device,site) VALUES(?,?)', (name, row['site']))
            db.execute('UPDATE enrollment_codes SET used=? WHERE id=?', (instant, row['id']))
            self.sync_fleet_device(db, name)
            self.audit(db, name, 'redeem-enrollment', row['site'])
        return {'organization': expected, 'device': name, 'wave': row['wave'], 'site': row['site']}

    def change(self, db, actor, payload):
        action, target = payload.get('action'), payload.get('target')
        if action in ('request-quarantine', 'release-quarantine'):
            if not self.signer:
                raise ServiceError('Ative a assinatura da organização antes de alterar o isolamento.', '503 Service Unavailable')
            try:
                return quarantine_policy.change(db, actor, payload, now(), self.audit, self.enabled_device)
            except ServiceError:
                raise
            except ValueError as error:
                raise ServiceError(str(error), '409 Conflict') from error
        if action in ('issue-temporary-grant', 'revoke-temporary-grant'):
            if not self.signer:
                raise ServiceError('Ative a assinatura da organização antes de emitir autorizações.', '503 Service Unavailable')
            try:
                return temporary_grants.change(db, actor, payload, now(), self.audit, self.enabled_device)
            except ServiceError:
                raise
            except ValueError as error:
                raise ServiceError(str(error)) from error
        if action in ('open-key-transition', 'advance-key-transition'):
            return self.change_transition(db, actor, payload)
        if action == 'issue-enrollment':
            return self.issue_enrollment(db, actor, payload)
        if action == 'revoke-enrollment':
            return self.revoke_enrollment(db, actor, payload)
        if action in ('set-device-attributes', 'set-fleet-group', 'delete-fleet-group'):
            return self.change_fleet(db, actor, payload)
        if action == 'link-incident':
            return self.link_incident(db, actor, payload)
        if action in ('set-window', 'clear-window'):
            return self.change_window(db, actor, payload)
        if action in ('assign-policy', 'approve-policy', 'clear-policy', 'pause-policy', 'resume-policy'):
            return self.change_policy(db, actor, payload)
        if action == 'schedule-retirement':
            self.enabled_device(db, target)
            db.execute('INSERT INTO device_retirements(device,requested) VALUES(?,?)',
                       (target, now().isoformat()))
            self.sync_fleet_device(db, target)
            self.audit(db, actor, action, target)
            return {'ok': True}
        active = self.active(db)
        if action == 'pilot':
            checked(target, NAME, 'Revisão inválida.')
            if active['revision'] == target or not db.execute(
                    'SELECT 1 FROM revisions WHERE name=?', (target,)).fetchone():
                raise ServiceError('Selecione outra revisão cadastrada.')
            if db.execute('SELECT 1 FROM audit WHERE action=? AND target=?',
                          ('pilot', target)).fetchone():
                raise ServiceError('Cadastre uma revisão nova para repetir o piloto.')
            db.execute('UPDATE settings SET revision=?,general=0,paused=0 WHERE id=1', (target,))
        elif action in ('promote', 'pause', 'resume', 'retire'):
            if not active['revision'] or target != active['revision']:
                raise ServiceError('A revisão ativa mudou. Atualize o painel.', '409 Conflict')
            if action == 'promote':
                rows = db.execute("""
                    SELECT r.state FROM devices d LEFT JOIN results r ON r.device=d.name AND r.revision=?
                    WHERE d.wave='pilot' AND d.enabled=1
                """, (target,)).fetchall()
                if active['paused'] or not rows or any(row['state'] != 'completed' for row in rows):
                    raise ServiceError('A promoção exige conclusão de todos os pilotos habilitados.')
                db.execute('UPDATE settings SET general=1 WHERE id=1')
            elif action == 'retire':
                db.execute('UPDATE settings SET revision=NULL,general=0,paused=0 WHERE id=1')
            else:
                db.execute('UPDATE settings SET paused=? WHERE id=1', (action == 'pause',))
        elif action == 'diagnostic':
            checked(target, NAME, 'Dispositivo inválido.')
            if not db.execute('SELECT 1 FROM devices WHERE name=? AND enabled=1', (target,)).fetchone():
                raise ServiceError('Dispositivo não cadastrado ou desabilitado.')
            instant = now()
            identifier = secrets.token_hex(16)
            db.execute("""INSERT INTO diagnostics(id,device,created,expires,state)
                          VALUES(?,?,?,?,'pending')""",
                       (identifier, target, instant.isoformat(),
                        (instant + timedelta(hours=24)).isoformat()))
            db.execute('INSERT INTO diagnostic_consent(id,operator) VALUES(?,?)', (identifier, actor))
        elif action == 'delete-diagnostic':
            checked(target, REQUEST_ID, 'Identificador de diagnóstico inválido.')
            if not db.execute('DELETE FROM diagnostics WHERE id=?', (target,)).rowcount:
                raise ServiceError('Solicitação de diagnóstico não encontrada.')
        elif action in ('disable-device', 'enable-device'):
            checked(target, NAME, 'Dispositivo inválido.')
            if db.execute('SELECT 1 FROM device_retirements WHERE device=?', (target,)).fetchone():
                raise ServiceError('O dispositivo está em processo de retirada ou já foi retirado.')
            if not db.execute('UPDATE devices SET enabled=? WHERE name=?',
                              (action == 'enable-device', target)).rowcount:
                raise ServiceError('Dispositivo não encontrado.')
            self.sync_fleet_device(db, target)
        else:
            raise ServiceError('Ação de administração inválida.')
        self.audit(db, actor, action, target)
        return {'ok': True}

    def manifest(self, db, device, payload):
        nonce = checked(payload.get('nonce'), HASH, 'Solicitação de manifesto inválida.')
        self.update_inventory(db, device['name'], payload.get('inventory'))
        active = self.active(db)
        revision = active['revision']
        if not revision:
            raise ServiceError('Nenhuma revisão está liberada.', '409 Conflict')
        row = db.execute('SELECT archives FROM revisions WHERE name=?', (revision,)).fetchone()
        result = db.execute('SELECT state FROM results WHERE device=? AND revision=?',
                            (device['name'], revision)).fetchone()
        if result and result['state'] in ('failed', 'restored'):
            raise ServiceError('A revisão está bloqueada neste dispositivo.', '409 Conflict')
        instant = now()
        window = self.maintenance_window(db, revision)
        state = window_state(window, instant)
        waves = {wave: ('approved' if not active['paused'] and state in ('none', 'open')
                        and (wave == 'pilot' or active['general']) else 'paused') for wave in WAVES}
        expires = instant + timedelta(minutes=2)
        if state == 'open':
            expires = min(expires, window_time(window['ends_at']))
        manifest = {'schema': 1, 'organization': active['organization'], 'revision': revision,
                    'issued_at': instant.isoformat(), 'expires_at': expires.isoformat(),
                    'waves': waves, 'archives': json.loads(row['archives']), 'nonce': nonce,
                    'device': device['name'], 'wave': device['wave']}
        packages = self.revision_packages(db, revision)
        if packages is not None:
            manifest['packages'] = packages
        if window:
            manifest['maintenance_window'] = window
        signed = self.signer(json_bytes(manifest))
        if waves[device['wave']] == 'approved':
            db.execute("INSERT OR IGNORE INTO results VALUES(?,?,'authorized',?)",
                       (device['name'], revision, instant.isoformat()))
        return signed

    def client(self, db, device, method, path, payload):
        name = device['name']
        retirement = db.execute('SELECT requested,completed FROM device_retirements WHERE device=?', (name,)).fetchone()
        if path == '/v1/retirement' and method in ('GET', 'POST'):
            if not retirement:
                raise ServiceError('Peça à TI para iniciar a retirada deste dispositivo.', '409 Conflict')
            if method == 'POST':
                if payload != {'confirmed': True}:
                    raise ServiceError('Confirme a remoção dos controles locais.')
                if not retirement['completed']:
                    db.execute('UPDATE device_retirements SET completed=? WHERE device=?',
                               (now().isoformat(), name))
                    db.execute('UPDATE devices SET enabled=0 WHERE name=?', (name,))
                    for table in ('policy_assignments', 'policy_exceptions', 'policy_reviews'):
                        db.execute(f'DELETE FROM {table} WHERE device=?', (name,))
                    db.execute("UPDATE diagnostics SET state='expired' WHERE device=? AND state='pending'", (name,))
                    self.audit(db, name, 'confirm-retirement', name)
            state = 'retired' if method == 'POST' or retirement['completed'] else 'pending'
            return {'state': state, 'device': name, 'organization': self.active(db)['organization']}
        if retirement:
            raise ServiceError('O dispositivo foi encaminhado para retirada.', '403 Forbidden')
        db.execute('UPDATE devices SET last_contact=? WHERE name=?', (now().isoformat(), name))
        if path == quarantine_policy.PATH and method == 'POST':
            if not self.signer:
                raise ServiceError('Assinatura do isolamento indisponível.', '503 Service Unavailable')
            instant = now()
            try:
                data = quarantine_policy.operate(db, name, payload, instant, self.audit)
            except ValueError as error:
                raise ServiceError(str(error), '409 Conflict') from error
            if payload['verb'] != 'status':
                return data
            nonce = checked(payload.get('nonce'), REQUEST_ID, 'Solicitação de isolamento inválida.')
            authorization = {'schema': 1, 'kind': 'linuxbr-quarantine', 'issued': instant.isoformat(),
                             'organization': self.active(db)['organization'], 'device': name, 'nonce': nonce, **data}
            return self.signer(json_bytes(authorization))
        if path == '/v1/temporary-operation' and method == 'POST':
            if not self.signer:
                raise ServiceError('Assinatura da organização indisponível.', '503 Service Unavailable')
            instant = now()
            try:
                data = temporary_grants.operate(db, name, payload, instant, self.audit)
            except ValueError as error:
                raise ServiceError(str(error), '409 Conflict') from error
            if payload['verb'] == 'result':
                return data
            signed = {'schema': 1, 'kind': 'linuxbr-temporary-operation', 'issued': instant.isoformat(),
                      'organization': self.active(db)['organization'], 'device': name,
                      **{field: payload[field] for field in ('nonce', 'username', 'uid', 'verb')}, **data}
            return self.signer(json_bytes(signed))
        if path == '/v1/manifest' and method == 'POST':
            return self.manifest(db, device, payload)
        if path == '/v1/inventory' and method == 'POST':
            self.update_inventory(db, name, payload)
            return {'ok': True}
        if path == '/v1/health-checks' and method == 'POST':
            revision = checked(payload.get('revision'), NAME, 'Revisão inválida.')
            nonce = checked(payload.get('nonce'), HASH, 'Solicitação de saúde inválida.')
            if not db.execute('SELECT 1 FROM results WHERE device=? AND revision=?', (name, revision)).fetchone():
                raise ServiceError('Nenhuma autorização para consultar os testes desta revisão.', '409 Conflict')
            return self.signer(json_bytes(dict(schema=1, kind='linuxbr-wave-health', device=name,
                                               organization=self.active(db)['organization'], revision=revision,
                                               nonce=nonce, checks=self.health_for(db, revision))))
        if path == '/v1/policy' and method == 'POST':
            nonce = checked(payload.get('nonce'), HASH, 'Solicitação de política inválida.')
            if db.execute('SELECT 1 FROM policy_exceptions WHERE device=? AND expires>?',
                          (name, now().isoformat())).fetchone():
                raise ServiceError('A entrega da política foi suspensa temporariamente.', '409 Conflict')
            profile = db.execute("""SELECT p.name,p.rules FROM policy_profiles p
                                 JOIN policy_assignments a ON a.profile=p.name WHERE a.device=?""",
                                 (name,)).fetchone()
            if not profile:
                raise ServiceError('Nenhuma política foi atribuída a este dispositivo.', '409 Conflict')
            instant = now()
            return self.signer(json_bytes({
                'schema': 1, 'kind': 'organization-policy', 'organization': self.active(db)['organization'],
                'device': name, 'revision': profile['name'], 'nonce': nonce,
                'issued_at': instant.isoformat(), 'expires_at': (instant + timedelta(minutes=2)).isoformat(),
                'rules': json.loads(profile['rules']),
            }))
        if path == '/v1/result' and method == 'POST':
            revision = checked(payload.get('revision'), NAME, 'Revisão inválida.')
            state = payload.get('state')
            if state not in ('completed', 'failed', 'restored'):
                raise ServiceError('Resultado inválido.')
            result = db.execute('SELECT state FROM results WHERE device=? AND revision=?',
                                (name, revision)).fetchone()
            if not result or (result['state'] == 'restored' and state != 'restored') or (
                    result['state'] == 'failed' and state == 'completed'):
                raise ServiceError('Nenhuma autorização válida para registrar este resultado.', '409 Conflict')
            checks = self.health_for(db, revision)
            if checks and state == 'completed':
                expected = {f'{field}:{item}' for field, items in checks.items() for item in items}
                observed = payload.get('checks', {})
                if not isinstance(observed, dict) or observed.keys() != expected or any(
                        value is not True for value in observed.values()):
                    raise ServiceError('A conclusão exige todos os testes de saúde desta revisão.', '409 Conflict')
            if result['state'] != state:
                db.execute('UPDATE results SET state=?,checked=? WHERE device=? AND revision=?',
                           (state, now().isoformat(), name, revision))
                self.audit(db, name, state, revision)
            if state in ('failed', 'restored'):
                timestamp = now().isoformat()
                db.execute('''INSERT INTO incidents VALUES(?,?,?,?,?,1,?,NULL) ON CONFLICT(device,revision)
                              DO UPDATE SET last_seen=excluded.last_seen,reports=incidents.reports+1,
                                            state=excluded.state''',
                           (secrets.token_hex(16), name, revision, timestamp, timestamp, state))
            return {'ok': True}
        if path == '/v1/diagnostic' and method == 'GET':
            row = db.execute("""SELECT d.id,d.expires,c.operator FROM diagnostics d
                              LEFT JOIN diagnostic_consent c ON c.id=d.id WHERE d.device=? AND d.state='pending'""",
                             (name,)).fetchone()
            active = db.execute("""SELECT d.id,c.operator,c.access_until FROM diagnostics d
                                 JOIN diagnostic_consent c ON c.id=d.id
                                 WHERE d.device=? AND d.state='received' AND c.access_until>?
                                 ORDER BY d.completed DESC LIMIT 10""", (name, now().isoformat())).fetchall()
            return {'request_id': row['id'] if row else None,
                    'expires_at': row['expires'] if row else None,
                    'requested_by': row['operator'] if row else None,
                    'active': [dict(entry) for entry in active]}
        if path == '/v1/diagnostic' and method == 'POST':
            identifier = checked(payload.get('request_id'), REQUEST_ID, 'Solicitação inválida.')
            if payload == {'request_id': identifier, 'revoke': True}:
                if not db.execute("""UPDATE diagnostics SET state='revoked',report=NULL
                                     WHERE id=? AND device=? AND state='received'""",
                                  (identifier, name)).rowcount:
                    raise ServiceError('O acesso ao diagnóstico já foi encerrado.', '409 Conflict')
                self.audit(db, name, 'diagnostic-revoked', identifier)
                return {'ok': True}
            if payload.keys() == {'request_id', 'decline'} and payload['decline'] is True:
                state, report = 'declined', None
            elif payload.keys() == {'request_id', 'report'}:
                state, report = 'received', json.dumps(diagnostic_report(payload['report']), ensure_ascii=False)
            else:
                raise ServiceError('Resposta de diagnóstico inválida.')
            if not db.execute("""UPDATE diagnostics SET state=?,report=?,completed=?
                                 WHERE id=? AND device=? AND state='pending'""",
                              (state, report, now().isoformat(), identifier, name)).rowcount:
                raise ServiceError('A solicitação não está pendente neste dispositivo.', '409 Conflict')
            if state == 'received':
                db.execute('UPDATE diagnostic_consent SET access_until=? WHERE id=?',
                           ((now() + timedelta(minutes=30)).isoformat(), identifier))
            self.audit(db, name, state, identifier)
            return {'ok': True}
        raise ServiceError('Operação desconhecida.', '404 Not Found')

    def dashboard(self, db):
        active = self.active(db)
        window = self.maintenance_window(db, active['revision'])
        groups = {row['name']: dict(name=row['name'], criteria=json.loads(row['criteria']),
                                    modified=row['modified'], members=[])
                  for row in db.execute('SELECT * FROM fleet_groups ORDER BY name')}
        for row in db.execute('SELECT group_name,device FROM fleet_members ORDER BY device'):
            groups[row['group_name']]['members'].append(row['device'])
        metadata = {row['name']: {'edition': row['edition'], 'site': row['site'],
                                  'labels': json.loads(row['labels'] or '[]')}
                    for row in self.fleet_devices(db)}
        return {'active': {**dict(active), 'window_state': window_state(window, now())},
                'revisions': [{'name': row['name'], 'created': row['created'],
                               'window': {'starts_at': row['starts_at'], 'ends_at': row['ends_at']}
                               if row['starts_at'] is not None else None} for row in db.execute("""
                    SELECT r.name,r.created,m.starts_at,m.ends_at FROM revisions r
                    LEFT JOIN maintenance_windows m ON m.revision=r.name
                    ORDER BY r.created DESC LIMIT 200""")],
                'policies': [dict(row) for row in db.execute(
                    'SELECT name,created FROM policy_profiles ORDER BY created DESC LIMIT 200')],
                'devices': [{**dict(row), **metadata[row['name']]} for row in db.execute("""
                    SELECT d.name,d.wave,d.enabled,d.last_contact,d.release,d.free_bytes,
                           d.reboot_pending,r.state,r.checked,a.profile,
                           e.expires AS policy_paused_until, p.profile AS policy_pending,
                           t.requested AS retirement_requested, t.completed AS retirement_completed,
                           (SELECT revision FROM results WHERE device=d.name AND state='completed'
                            ORDER BY checked DESC LIMIT 1) AS confirmed_revision
                    FROM devices d LEFT JOIN results r ON r.device=d.name AND r.revision=?
                    LEFT JOIN policy_assignments a ON a.device=d.name
                    LEFT JOIN policy_exceptions e ON e.device=d.name AND e.expires>?
                    LEFT JOIN policy_reviews p ON p.device=d.name AND p.expires>?
                    LEFT JOIN device_retirements t ON t.device=d.name
                    ORDER BY d.name
                """, (active['revision'], now().isoformat(), now().isoformat()))],
                'diagnostics': [dict(row) for row in db.execute("""SELECT id,device,created,expires,state,
                    completed FROM diagnostics ORDER BY created DESC LIMIT 200""")],
                'fleet_groups': list(groups.values()),
                'fleet_events': [dict(row) for row in db.execute("""SELECT checked,action,target FROM audit
                    WHERE action IN ('fleet-enter','fleet-exit') ORDER BY id DESC LIMIT 100""")],
                'incidents': [dict(row) for row in db.execute('SELECT * FROM incidents ORDER BY last_seen DESC LIMIT 200')],
                'enrollment': [dict(row) for row in db.execute('''SELECT id,device,site,wave,issued,expires,used,revoked,
                    CASE WHEN used IS NOT NULL THEN 'used' WHEN revoked IS NOT NULL THEN 'revoked'
                         WHEN expires<=? THEN 'expired' ELSE 'pending' END AS state
                    FROM enrollment_codes ORDER BY issued DESC LIMIT 200''', (now().isoformat(),))],
                'key_transition': self.transition_status(db),
                'temporary_grants': temporary_grants.list_grants(db, now()),
                'device_certificates': device_identity.status(db, now()),
                'device_quarantine': quarantine_policy.status(db, now()),
                'audit': [dict(row) for row in db.execute('SELECT * FROM audit ORDER BY id DESC LIMIT 100')]}

    def device_proof(self, db, actor, method, path, payload, environ):
        name = actor['name']
        row = device_identity.row_for(db, name)
        activate = method == 'POST' and path == device_identity.IDENTITY_PATH and payload.get('verb') == 'activate'
        if not activate and (not row or not row['current_fingerprint']):
            return None
        if not self.identity_authority or row is None:
            raise ServiceError('Identidade de equipamento não está disponível.', '401 Unauthorized')
        try:
            return device_identity.validate_request(db, self.identity_authority, row, self.active(db)['organization'],
                                                    name, method, path, payload, environ, now())
        except ValueError as error:
            raise ServiceError(str(error), '401 Unauthorized') from error

    def device_certificate(self, db, actor, method, payload, proved):
        enabled = self.enabled_device(db, actor['name'])
        if method != 'POST' or not self.identity_authority or not self.signer:
            raise ServiceError('A emissão de identidade do equipamento não está disponível.', '503 Service Unavailable')
        name = enabled['name']
        organization = self.active(db)['organization']
        instant = now()
        nonce = checked(payload.get('nonce'), REQUEST_ID, 'Solicitação de identidade inválida.')
        verb = payload.get('verb')
        try:
            if verb == 'issue':
                answer = device_identity.prepared(db, self.identity_authority, organization, name, payload, instant, self.audit)
            elif verb == 'activate' and proved:
                answer = device_identity.activate(db, name, proved, instant, self.audit)
            else:
                raise ValueError('Operação de identidade inválida.')
        except ValueError as error:
            raise ServiceError(str(error), '409 Conflict') from error
        signed = {'schema': 1, 'kind': 'linuxbr-device-certificate', 'organization': organization, 'device': name,
                  'issued': instant.isoformat(), 'verb': verb, 'nonce': nonce, **answer}
        return self.signer(json_bytes(signed))

    def credential(self, db, header, admin, retirement=False):
        kind, _, value = header.partition(' ')
        user = None
        if admin and kind.lower() == 'basic' and len(value) <= 256:
            try:
                user, separator, value = base64.b64decode(value, validate=True).decode('ascii').partition(':')
                if not separator or not NAME.fullmatch(user):
                    return None
            except (UnicodeError, binascii.Error):
                return None
        elif kind.lower() != 'bearer':
            return None
        if not TOKEN.fullmatch(value):
            return None
        if admin:
            row = db.execute('SELECT name,role FROM operators WHERE token_hash=?', (digest(value),)).fetchone()
            return row if row and (user is None or row['name'] == user) else None
        if retirement:
            return db.execute('SELECT name,wave FROM devices WHERE token_hash=?', (digest(value),)).fetchone()
        return db.execute('SELECT name,wave FROM devices WHERE token_hash=? AND enabled=1',
                          (digest(value),)).fetchone()

    @staticmethod
    def body(environ):
        if environ.get('CONTENT_TYPE', '').split(';')[0].strip().lower() != 'application/json':
            raise ServiceError('Envie um corpo JSON.', '415 Unsupported Media Type')
        size = environ.get('CONTENT_LENGTH', '')
        if not re.fullmatch(r'[0-9]{1,5}', size) or not 0 < int(size) <= MAX_BODY:
            raise ServiceError('Corpo da solicitação fora do limite.', '413 Content Too Large')
        value = json.loads(environ['wsgi.input'].read(int(size)))
        if not isinstance(value, dict):
            raise ServiceError('Corpo da solicitação inválido.')
        return value

    def dispatch(self, environ):
        path, method = environ['PATH_INFO'], environ['REQUEST_METHOD']
        enrollment = method == 'POST' and path == '/v1/enrollment'
        admin = path in ('/', '/panel.js', '/panel.css', '/v1/admin/status', '/v1/admin/policy-simulation',
                         '/v1/admin/action', '/v1/admin/report', '/v1/admin/audit-export',
                         '/v1/admin/revision-packages')
        with closing(self.connect()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            actor = None if enrollment else self.credential(db, environ.get('HTTP_AUTHORIZATION', ''), admin,
                                                            path == '/v1/retirement')
            if not actor and not enrollment:
                extra = [('WWW-Authenticate', 'Basic realm="Linux BR"')] if admin else []
                return '401 Unauthorized', 'application/json', json_bytes({'error': 'Acesso recusado.'}), extra
            if method == 'POST':
                origin = environ.get('HTTP_ORIGIN')
                if origin and origin != self.public_origin:
                    raise ServiceError('Origem da solicitação recusada.', '403 Forbidden')
                payload = self.body(environ)
            else:
                payload = {}
            # Older deployments get the additional table in the existing write transaction.
            db.execute(WINDOW_SCHEMA)
            for schema in POLICY_SCHEMAS:
                db.execute(schema)
            self.prune(db)
            if enrollment:
                result = self.enroll(db, payload)
            elif admin:
                assets = {'/': ('panel.html', 'text/html; charset=utf-8'),
                          '/panel.js': ('panel.js', 'application/javascript; charset=utf-8'),
                          '/panel.css': ('panel.css', 'text/css; charset=utf-8')}
                if method == 'GET' and path in assets:
                    filename, media = assets[path]
                    return '200 OK', media, (FILES / filename).read_bytes(), []
                if method == 'GET' and path == '/v1/admin/status':
                    result = self.dashboard(db)
                    result['operator_role'] = actor['role']
                elif method == 'POST' and path == '/v1/admin/revision-packages':
                    revision = checked(payload.get('revision'), NAME, 'Revisão inválida.')
                    if not db.execute('SELECT 1 FROM revisions WHERE name=?', (revision,)).fetchone():
                        raise ServiceError('Revisão não encontrada.', '404 Not Found')
                    result = {'revision': revision, 'packages': self.revision_packages(db, revision)}
                elif method == 'POST' and path == '/v1/admin/policy-simulation':
                    if actor['role'] not in ('admin', 'audit'):
                        raise ServiceError('O papel deste operador não permite simular a política.', '403 Forbidden')
                    result = self.simulate_policy(db, payload.get('device'), payload.get('profile'))
                elif method == 'POST' and path == '/v1/admin/audit-export':
                    if actor['role'] not in ('admin', 'audit'):
                        raise ServiceError('O papel deste operador não permite exportar auditoria.', '403 Forbidden')
                    result = self.export_audit(db, actor['name'], payload)
                elif method == 'POST' and path == '/v1/admin/action':
                    action = payload.get('action')
                    if not isinstance(action, str):
                        raise ServiceError('Operação desconhecida.')
                    allowed = {
                        'release': {'pilot', 'promote', 'pause', 'resume', 'retire',
                                    'set-window', 'clear-window', 'open-key-transition', 'advance-key-transition'},
                        'support': {'diagnostic', 'delete-diagnostic', 'link-incident'},
                        'audit': set(),
                    }
                    if action == 'approve-policy' and actor['role'] != 'audit':
                        raise ServiceError('A aprovação de políticas críticas exige o papel de auditoria.', '403 Forbidden')
                    if actor['role'] != 'admin' and action != 'approve-policy' and action not in allowed.get(actor['role'], set()):
                        raise ServiceError('O papel deste operador não permite a ação.', '403 Forbidden')
                    result = self.change(db, actor['name'], payload)
                elif method == 'POST' and path == '/v1/admin/report':
                    if actor['role'] not in ('admin', 'support'):
                        raise ServiceError('O papel deste operador não permite consultar relatórios.', '403 Forbidden')
                    identifier = checked(payload.get('request_id'), REQUEST_ID, 'Solicitação inválida.')
                    report = db.execute("""SELECT d.report FROM diagnostics d
                                           LEFT JOIN diagnostic_consent c ON c.id=d.id
                                           WHERE d.id=? AND d.state='received'
                                           AND (c.id IS NULL OR (c.operator=? AND c.access_until>?))""",
                                        (identifier, actor['name'], now().isoformat())).fetchone()
                    if not report:
                        raise ServiceError('Relatório não encontrado.', '404 Not Found')
                    self.audit(db, actor['name'], 'diagnóstico consultado', identifier)
                    result = json.loads(report['report'])
                else:
                    raise ServiceError('Operação desconhecida.', '404 Not Found')
            else:
                proved = self.device_proof(db, actor, method, path, payload, environ)
                db.execute('SAVEPOINT device_request')
                try:
                    if path == device_identity.IDENTITY_PATH:
                        result = self.device_certificate(db, actor, method, payload, proved)
                    else:
                        result = self.client(db, actor, method, path, payload)
                except ServiceError as error:
                    # A valid authenticated request confirms contact, even if a wave is paused.
                    if path in ('/v1/manifest', '/v1/policy') and error.status == '409 Conflict':
                        db.execute('RELEASE device_request')
                        return error.status, 'application/json', json_bytes({'error': str(error)}), []
                    db.execute('ROLLBACK TO device_request')
                    db.execute('RELEASE device_request')
                    if proved:
                        db.commit()
                    raise
                except (OSError, ValueError, sqlite3.Error, subprocess.SubprocessError):
                    db.execute('ROLLBACK TO device_request')
                    db.execute('RELEASE device_request')
                    if proved:
                        db.commit()
                    raise
                db.execute('RELEASE device_request')
            if isinstance(result, bytes):
                return '200 OK', 'application/octet-stream', result, []
            return '200 OK', 'application/json', json_bytes(result), []

    def __call__(self, environ, start_response):
        try:
            status, content_type, body, extra = self.dispatch(environ)
        except ServiceError as error:
            status, content_type, body, extra = error.status, 'application/json', json_bytes({'error': str(error)}), []
        except sqlite3.IntegrityError:
            status, content_type, body, extra = ('409 Conflict', 'application/json',
                json_bytes({'error': 'Já existe uma operação pendente para este item.'}), [])
        except (ValueError, UnicodeError, RecursionError):
            status, content_type, body, extra = ('400 Bad Request', 'application/json',
                json_bytes({'error': 'Dados inválidos.'}), [])
        except (OSError, sqlite3.Error, subprocess.SubprocessError):
            status, content_type, body, extra = ('503 Service Unavailable', 'application/json',
                json_bytes({'error': 'Serviço indisponível.'}), [])
        start_response(status, [
            ('Content-Type', content_type), ('Content-Length', str(len(body))), ('Cache-Control', 'no-store'),
            ('X-Content-Type-Options', 'nosniff'), ('Referrer-Policy', 'no-referrer'),
            ('Content-Security-Policy', "default-src 'none'; script-src 'self'; style-src 'self'; "
             "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"),
            *extra,
        ])
        return [body]


def gpg_signer(home, key):
    if not re.fullmatch(r'[A-Fa-f0-9]{40}', key):
        raise ValueError('Informe a impressão digital da chave de assinatura.')

    def sign(payload):
        return subprocess.run(['/usr/bin/gpg', '--homedir', home, '--batch', '--no-tty',
                               '--local-user', key, '--compress-algo', 'none',
                               '--output', '-', '--sign'],
                              input=payload, capture_output=True, check=True, timeout=8).stdout
    return sign


def application(environ, start_response):
    identity = os.environ.get('LINUXBR_DEVICE_CA')
    service = Service(os.environ['LINUXBR_WAVE_DB'],
                      gpg_signer(os.environ['LINUXBR_WAVE_GNUPG'], os.environ['LINUXBR_WAVE_KEY']),
                      os.environ['LINUXBR_WAVE_ORIGIN'], device_identity.Authority(identity) if identity else None)
    return service(environ, start_response)


def main(argv=None):
    parser = argparse.ArgumentParser(description='Administrar o serviço de ondas do Linux BR')
    parser.add_argument('--database', type=Path, required=True)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('init').add_argument('organization')
    operator = commands.add_parser('operator')
    operator.add_argument('name')
    operator.add_argument('--role', choices=sorted(ROLES), default='admin')
    device = commands.add_parser('device')
    device.add_argument('name')
    device.add_argument('wave', choices=sorted(WAVES))
    recover = commands.add_parser('reset-device-identity')
    recover.add_argument('name')
    stage = commands.add_parser('stage')
    stage.add_argument('revision')
    stage.add_argument('archives', nargs='+', type=Path)
    policy = commands.add_parser('stage-policy')
    policy.add_argument('name')
    policy.add_argument('file', type=Path)
    health = commands.add_parser('stage-health')
    health.add_argument('revision')
    health.add_argument('file', type=Path)
    commands.add_parser('purge')
    args = parser.parse_args(argv)
    service = Service(args.database)
    try:
        if args.command == 'init':
            service.initialize(args.organization)
        elif args.command in ('operator', 'device'):
            print(service.register(args.name, getattr(args, 'wave', None), getattr(args, 'role', 'admin')))
        elif args.command == 'reset-device-identity':
            print(service.reset_device_credential(args.name))
        elif args.command == 'stage':
            service.stage(args.revision, args.archives)
        elif args.command in ('stage-policy', 'stage-health'):
            with args.file.open('rb') as stream:
                raw = stream.read(MAX_BODY + 1)
            if len(raw) > MAX_BODY:
                raise ServiceError('Perfil de política grande demais.')
            if args.command == 'stage-policy':
                service.stage_policy(args.name, json.loads(raw))
            else:
                service.stage_health(args.revision, json.loads(raw))
        else:
            with closing(service.connect()) as db, db:
                service.prune(db)
    except (OSError, ValueError, sqlite3.Error, RecursionError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
