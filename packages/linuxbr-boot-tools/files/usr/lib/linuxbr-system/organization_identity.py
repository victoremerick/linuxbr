#!/usr/bin/python3
"""Keep a short-lived organization certificate and renew it before it expires."""

import argparse
import base64
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess

from update_waves import decode_manifest, read_config, request, trusted_file


PATH = '/v1/device-identity'
STATE = Path('/var/lib/linuxbr-identity/identity.json')
LOCK = STATE.with_name('.lock')
RENEW_BEFORE = timedelta(days=10)
FRESH_SECONDS = 90
HEX = re.compile(r'[a-f0-9]{64}')


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode('ascii')


def saved(config):
    try:
        state = json.loads(trusted_file(STATE, private=True))
    except FileNotFoundError:
        return None
    if (not isinstance(state, dict) or state.get('schema') != 1 or
            any(state.get(field) != config[field] for field in ('organization', 'device', 'endpoint'))):
        raise ValueError('A identidade local pertence a outro cadastro da organização.')
    return state


def serialize(state):
    from organization_enrollment import write

    write(STATE, json.dumps(state, ensure_ascii=True).encode('ascii'), 0o600)


def identity_uri(config):
    return f'urn:linuxbr:device:{config["organization"]}:{config["device"]}'


def from_pem(private):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    if not isinstance(private, str):
        raise ValueError('A chave privada local está inválida.')
    key = load_pem_private_key(private.encode('ascii'), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError('A identidade local precisa de uma chave Ed25519.')
    return key


def proof_headers(config, method, path, payload, identity=None, instant=None):
    if identity is None:
        identity = (saved(config) or {}).get('active')
    if identity is None:
        return {}
    if not isinstance(identity, dict) or not isinstance(identity.get('fingerprint'), str) or not HEX.fullmatch(identity['fingerprint']):
        raise ValueError('A impressão digital da identidade local é inválida.')
    key = from_pem(identity['private'])
    stamp = int((instant or datetime.now(timezone.utc)).timestamp())
    nonce = secrets.token_hex(16)
    values = ['linuxbr-device-proof-v1', config['organization'], config['device'], method, path,
              payload if payload is not None else {}, stamp, nonce]
    message = json.dumps(values, sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('ascii')
    return {'X-LinuxBR-Certificate': identity['fingerprint'], 'X-LinuxBR-Time': str(stamp),
            'X-LinuxBR-Nonce': nonce, 'X-LinuxBR-Proof': b64(key.sign(message))}


def checked_certificate(config, reply, key, pinned, instant):
    from cryptography import x509
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.x509.oid import ExtendedKeyUsageOID

    certificate = x509.load_pem_x509_certificate(reply['certificate'].encode('ascii'))
    issuer = x509.load_pem_x509_certificate(reply['issuer'].encode('ascii'))
    issuer_key, public = issuer.public_key(), certificate.public_key()
    try:
        if (not isinstance(issuer_key, Ed25519PublicKey) or not isinstance(public, Ed25519PublicKey) or
                public.public_bytes_raw() != key.public_key().public_bytes_raw() or
                not issuer.extensions.get_extension_for_class(x509.BasicConstraints).value.ca or
                not issuer.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign or
                certificate.extensions.get_extension_for_class(x509.BasicConstraints).value.ca or
                not certificate.extensions.get_extension_for_class(x509.KeyUsage).value.digital_signature or
                ExtendedKeyUsageOID.CLIENT_AUTH not in certificate.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value or
                certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(
                    x509.UniformResourceIdentifier) != [identity_uri(config)]):
            raise ValueError('O certificado retornado não corresponde à chave e à identidade locais.')
        issuer.verify_directly_issued_by(issuer)
        certificate.verify_directly_issued_by(issuer)
    except (x509.ExtensionNotFound, InvalidSignature) as error:
        raise ValueError('A assinatura ou as extensões do certificado recebido são inválidas.') from error
    identifier = certificate.fingerprint(hashes.SHA256()).hex()
    issuer_key_hash = hashlib.sha256(issuer_key.public_bytes_raw()).hexdigest()
    expiry = certificate.not_valid_after_utc
    if (reply.get('fingerprint') != identifier or pinned not in (None, issuer_key_hash) or
            not issuer.not_valid_before_utc <= instant < expiry < issuer.not_valid_after_utc or
            not certificate.not_valid_before_utc <= instant or expiry > instant + timedelta(days=31)):
        raise ValueError('A validade ou o emissor do certificado recebido não corresponde ao cadastro.')
    return {'certificate': reply['certificate'], 'fingerprint': identifier, 'expires': expiry.isoformat()}, issuer_key_hash


def exchange(config, verb, payload, proof, instant):
    nonce = secrets.token_hex(16)
    request_body = {'verb': verb, 'nonce': nonce, **payload}
    headers = proof_headers(config, 'POST', PATH, request_body, proof, instant)
    answer = decode_manifest(request(config, 'POST', PATH, request_body, device_headers=headers))
    expected = {'schema': 1, 'kind': 'linuxbr-device-certificate', 'organization': config['organization'],
                'device': config['device'], 'verb': verb, 'nonce': nonce}
    if not isinstance(answer, dict) or any(answer.get(field) != value for field, value in expected.items()):
        raise ValueError('A resposta de identidade não corresponde à solicitação e ao equipamento.')
    date = datetime.fromisoformat(answer['issued'])
    if date.tzinfo is None or abs(date - instant) > timedelta(seconds=FRESH_SECONDS):
        raise ValueError('Confira o relógio do equipamento antes de renovar a identidade.')
    return answer


def status(config, instant=None):
    state = saved(config) or {}
    active = state.get('active')
    if not active:
        return {'state': 'pending' if state.get('pending') else 'off'}
    instant = instant or datetime.now(timezone.utc)
    expiry = datetime.fromisoformat(active['expires'])
    state_label = 'expired' if instant >= expiry else 'renew' if expiry <= instant + RENEW_BEFORE else 'valid'
    return {'state': state_label, 'fingerprint': active['fingerprint'], 'expires': active['expires'],
            'pending': bool(state.get('pending'))}


def renew(config, enable=False, instant=None):
    if Path('/run/live/medium').exists():
        raise ValueError('Configure a identidade pelo Linux BR instalado.')
    if not enable and not STATE.exists():
        return {'state': 'off'}
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat

    STATE.parent.mkdir(mode=0o700, exist_ok=True)
    info = STATE.parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o077:
        raise ValueError('A pasta de identidade precisa estar protegida pela administração.')
    descriptor = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        instant = instant or datetime.now(timezone.utc)
        state = saved(config) or {'schema': 1, **{field: config[field] for field in ('organization', 'device', 'endpoint')}}
        active = state.get('active')
        pending = state.get('pending')
        if pending and pending.get('expires') and instant >= datetime.fromisoformat(pending['expires']):
            state.pop('pending')
            pending = None
        if active and instant >= datetime.fromisoformat(active['expires']) and not (pending and pending.get('certificate')):
            raise ValueError('A identidade venceu. Peça à organização para cadastrar uma nova identidade de equipamento.')
        if pending is None and active and instant + RENEW_BEFORE < datetime.fromisoformat(active['expires']):
            return status(config, instant)
        if pending is None:
            key = Ed25519PrivateKey.generate()
            pending = {'private': key.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode('ascii')}
            state['pending'] = pending
            serialize(state)
        else:
            key = from_pem(pending['private'])
        if 'certificate' not in pending:
            issued = exchange(config, 'issue', {'public_key': b64(key.public_key().public_bytes_raw())}, None, instant)
            verified, issuer_hash = checked_certificate(config, issued, key, state.get('issuer_key'), instant)
            state['issuer_key'] = issuer_hash
            pending.update(verified)
            serialize(state)
        answer = exchange(config, 'activate', {}, pending, instant)
        if answer.get('fingerprint') != pending['fingerprint'] or answer.get('expires') != pending['expires']:
            raise ValueError('A organização não confirmou o vínculo do certificado novo.')
        state['active'] = state.pop('pending')
        serialize(state)
        return status(config, instant)
    except BlockingIOError as error:
        raise ValueError('Já existe uma renovação de identidade em andamento.') from error
    finally:
        os.close(descriptor)


def remove_local():
    if not STATE.exists() and not STATE.is_symlink():
        return
    descriptor = os.open(LOCK, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        STATE.unlink(missing_ok=True)
    finally:
        os.close(descriptor)


def main():
    parser = argparse.ArgumentParser(description='Identidade deste computador na organização')
    parser.add_argument('action', choices=('status', 'renew', 'reset-after-rekey'))
    args = parser.parse_args()
    try:
        if os.geteuid() != 0:
            raise ValueError('Abra a identidade de equipamento pelo Linux BR.')
        config = read_config()
        if config is None or 'endpoint' not in config:
            raise ValueError('Cadastre este computador na organização antes de solicitar um certificado.')
        if args.action == 'reset-after-rekey':
            if 'PKEXEC_UID' in os.environ:
                raise ValueError('Use o procedimento de recuperação administrativa da organização.')
            remove_local()
            report = {'state': 'off'}
        else:
            report = renew(config, enable=True) if args.action == 'renew' else status(config)
        print(json.dumps(report, ensure_ascii=False))
    except (OSError, ValueError, KeyError, TypeError, ImportError, subprocess.SubprocessError) as error:
        parser.exit(1, str(error) + '\n')


if __name__ == '__main__':
    main()
