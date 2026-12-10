"""Manage time-bounded connected quarantine requests and their receipts."""

from datetime import timedelta
import re
import secrets


PATH = '/v1/quarantine'
ID = re.compile(r'[a-f0-9]{32}')
SCHEMAS = (
    """CREATE TABLE IF NOT EXISTS quarantine_clients (
          device TEXT PRIMARY KEY REFERENCES devices(name), enabled INTEGER NOT NULL,
          checked TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS device_quarantines (
          device TEXT PRIMARY KEY REFERENCES devices(name), id TEXT NOT NULL UNIQUE,
          reason TEXT NOT NULL, operator TEXT NOT NULL, issued TEXT NOT NULL, expires TEXT NOT NULL,
          released TEXT, client_state TEXT, client_checked TEXT)""",
)


def identifier(value):
    if not isinstance(value, str) or not ID.fullmatch(value):
        raise ValueError('Solicitação de isolamento inválida.')
    return value


def status(db, instant):
    return [dict(row) for row in db.execute("""SELECT c.device,c.enabled,c.checked,q.id,q.reason,q.operator,
           q.issued,q.expires,q.released,q.client_state,q.client_checked,
           CASE WHEN q.released IS NOT NULL THEN 'released' WHEN q.expires<=? THEN 'expired'
                WHEN q.id IS NULL THEN 'available' ELSE 'pending' END AS desired
           FROM quarantine_clients c LEFT JOIN device_quarantines q ON c.device=q.device ORDER BY c.device""",
                                          (instant.isoformat(),))]


def change(db, actor, payload, instant, audit, check_device):
    device = payload.get('target')
    check_device(db, device)
    moment = instant.isoformat()
    current = db.execute('SELECT * FROM device_quarantines WHERE device=?', (device,)).fetchone()
    if payload.get('expected_id') != (current['id'] if current else None):
        raise ValueError('A solicitação mudou. Atualize o painel.')
    if payload['action'] == 'release-quarantine':
        if not current or current['released'] or current['expires'] <= moment:
            raise ValueError('Já não há um isolamento vigente para retirar.')
        db.execute('UPDATE device_quarantines SET released=? WHERE device=?', (moment, device))
        audit(db, actor, 'release-quarantine', f'{device} · {current["id"]}')
        return {'ok': True}
    capability = db.execute('SELECT enabled,checked FROM quarantine_clients WHERE device=?', (device,)).fetchone()
    if not capability or not capability['enabled'] or capability['checked'] <= (instant - timedelta(hours=1)).isoformat():
        raise ValueError('O equipamento precisa estar preparado e em contato recente com o serviço de isolamento.')
    if current and not current['released'] and current['expires'] > moment:
        raise ValueError('Aguarde o término ou retire a solicitação de isolamento anterior.')
    reason, minutes = payload.get('reason'), payload.get('minutes')
    if (type(minutes) is not int or not 5 <= minutes <= 240 or not isinstance(reason, str) or
            not 5 <= len(reason.strip()) <= 240 or any(ord(char) < 32 or ord(char) == 127 for char in reason)):
        raise ValueError('Registre o motivo e escolha um prazo de 5 a 240 minutos.')
    task = secrets.token_hex(16)
    expires = (instant + timedelta(minutes=minutes)).isoformat()
    db.execute('INSERT OR REPLACE INTO device_quarantines VALUES(?,?,?,?,?,?,NULL,NULL,NULL)',
               (device, task, reason.strip(), actor, moment, expires))
    audit(db, actor, 'request-quarantine', f'{device} · {task} · {reason.strip()}')
    return {'ok': True}


def operate(db, device, payload, instant, audit):
    at = instant.isoformat()
    verb = payload.get('verb')
    current = db.execute('SELECT * FROM device_quarantines WHERE device=?', (device,)).fetchone()
    if verb in ('status', 'disable') and not (verb == 'status' and type(payload.get('enabled')) is not bool):
        enabled = verb == 'status' and payload['enabled']
        db.execute("""INSERT INTO quarantine_clients VALUES(?,?,?) ON CONFLICT(device) DO UPDATE SET
                      enabled=excluded.enabled,checked=excluded.checked""", (device, int(enabled), at))
        if verb == 'disable':
            return {'ok': True}
        if current:
            desired = 'release' if current['released'] or current['expires'] <= at else 'apply'
            return {'state': desired, 'id': current['id'], 'reason': current['reason'], 'operator': current['operator'],
                    'starts': current['issued'], 'expires': current['expires']}
        return {'state': 'none'}
    observed = payload.get('state')
    if verb != 'receipt' or not isinstance(observed, str) or observed not in ('active', 'failed', 'released', 'local-release'):
        raise ValueError('Escolha um estado de isolamento conhecido.')
    task = identifier(payload.get('id'))
    if current is None or current['id'] != task:
        raise ValueError('O recibo não corresponde à solicitação vigente.')
    if observed == 'active' and (current['released'] or current['expires'] <= at):
        raise ValueError('A solicitação já foi retirada ou expirada.')
    if current['client_state'] in ('released', 'local-release') and observed in ('active', 'failed'):
        raise ValueError('A solicitação já foi encerrada no equipamento.')
    if current['client_state'] != observed:
        audit(db, device, 'quarantine-' + observed, task)
    db.execute('UPDATE device_quarantines SET client_state=?,client_checked=? WHERE device=?',
               (observed, at, device))
    return {'ok': True}
