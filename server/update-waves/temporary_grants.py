"""Issue short-lived, device- and user-bound entitlements for fixed operations."""

from datetime import timedelta
import re
import secrets


SCHEMAS = (
    """CREATE TABLE IF NOT EXISTS temporary_grants (
           id TEXT PRIMARY KEY, device TEXT NOT NULL REFERENCES devices(name),
           username TEXT NOT NULL, uid INTEGER NOT NULL, operation TEXT NOT NULL,
           reason TEXT NOT NULL, operator TEXT NOT NULL, issued TEXT NOT NULL, expires TEXT NOT NULL,
           state TEXT NOT NULL CHECK(state IN ('pending','revoked','claimed','completed','failed')),
           claim TEXT, changed TEXT NOT NULL)""",
    """CREATE INDEX IF NOT EXISTS temporary_grants_account ON temporary_grants(device,username,uid,state)""",
)
OPERATIONS = {'refresh-apt', 'refresh-inventory'}
ACCOUNT = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.@-]{0,79}')
IDENTIFIER = re.compile(r'[a-f0-9]{32}')


def identity(payload):
    username, uid = payload.get('username'), payload.get('uid')
    if (not isinstance(username, str) or not ACCOUNT.fullmatch(username) or
            type(uid) is not int or not 1000 <= uid <= 2147483646 or uid == 65534):
        raise ValueError('Informe o nome da conta e o identificador da sessão local.')
    return username, uid


def identifier(value):
    if not isinstance(value, str) or not IDENTIFIER.fullmatch(value):
        raise ValueError('Identificador de autorização inválido.')
    return value


def list_grants(db, instant):
    return [dict(row) for row in db.execute("""SELECT id,device,username,uid,operation,reason,operator,issued,expires,changed,
           CASE WHEN state='pending' AND expires<=? THEN 'expired' ELSE state END AS state
           FROM temporary_grants ORDER BY issued DESC LIMIT 200""", (instant.isoformat(),))]


def change(db, actor, payload, instant, audit, check_device):
    if payload['action'] == 'revoke-temporary-grant':
        grant = identifier(payload.get('target'))
        row = db.execute("SELECT device FROM temporary_grants WHERE id=? AND state='pending' AND expires>?",
                         (grant, instant.isoformat())).fetchone()
        if row is None:
            raise ValueError('A autorização não está mais aguardando uso.')
        db.execute("UPDATE temporary_grants SET state='revoked',changed=? WHERE id=?", (instant.isoformat(), grant))
        audit(db, actor, 'revoke-temporary-grant', f'{row["device"]} · {grant}')
        return {'ok': True}
    device = payload.get('target')
    check_device(db, device)
    username, uid = identity(payload)
    operation, minutes, reason = payload.get('operation'), payload.get('minutes'), payload.get('reason')
    if not isinstance(operation, str) or operation not in OPERATIONS or type(minutes) is not int or not 1 <= minutes <= 60:
        raise ValueError('Escolha uma operação e um prazo de 1 a 60 minutos.')
    if (not isinstance(reason, str) or not 5 <= len(reason.strip()) <= 240 or
            any(ord(character) < 32 or ord(character) == 127 for character in reason)):
        raise ValueError('Registre o motivo da autorização em uma linha.')
    at = instant.isoformat()
    expires = (instant + timedelta(minutes=minutes)).isoformat()
    pending = db.execute("""SELECT COUNT(*) FROM temporary_grants
            WHERE device=? AND username=? AND uid=? AND state='pending' AND expires>?""", (device, username, uid, at)).fetchone()[0]
    if pending >= 8:
        raise ValueError('Esta conta já tem oito autorizações disponíveis.')
    grant = secrets.token_hex(16)
    db.execute("INSERT INTO temporary_grants VALUES (?,?,?,?,?,?,?,?,?,'pending',NULL,?)",
               (grant, device, username, uid, operation, reason.strip(), actor, at, expires, at))
    audit(db, actor, 'issue-temporary-grant', f'{device} · {username}/{uid} · {operation} · {grant}')
    return {'id': grant, 'expires': expires}


def operate(db, actor, payload, instant, audit):
    username, uid = identity(payload)
    nonce = identifier(payload.get('nonce'))
    verb = payload.get('verb')
    at = instant.isoformat()
    selection = (actor, username, uid)
    if verb == 'list':
        rows = db.execute("""SELECT id,operation,reason,operator,expires FROM temporary_grants
                WHERE device=? AND username=? AND uid=? AND state='pending' AND expires>?
                ORDER BY expires LIMIT 8""", (*selection, at))
        return {'grants': [dict(item) for item in rows]}
    grant = identifier(payload.get('id'))
    if verb == 'claim':
        row = db.execute("""SELECT id,operation,reason,operator,expires FROM temporary_grants
                WHERE id=? AND device=? AND username=? AND uid=? AND state='pending' AND expires>?""",
                         (grant, *selection, at)).fetchone()
        if row is None:
            raise ValueError('A autorização expirou, foi revogada ou pertence a outra identidade.')
        db.execute("UPDATE temporary_grants SET state='claimed',claim=?,changed=? WHERE id=?", (nonce, at, grant))
        audit(db, actor, 'claim-temporary-grant', f'{username}/{uid} · {row["operation"]} · {grant}')
        return {'grant': dict(row)}
    state = payload.get('result')
    if verb != 'result' or not isinstance(state, str) or state not in ('completed', 'failed'):
        raise ValueError('Resultado de autorização inválido.')
    done = db.execute("""UPDATE temporary_grants SET state=?,changed=? WHERE id=?
                       AND device=? AND username=? AND uid=? AND state='claimed' AND claim=?""",
                      (state, at, grant, *selection, nonce))
    if done.rowcount != 1:
        raise ValueError('Resultado não corresponde à autorização em andamento.')
    audit(db, actor, 'finish-temporary-grant', f'{username}/{uid} · {state} · {grant}')
    return {'ok': True}
