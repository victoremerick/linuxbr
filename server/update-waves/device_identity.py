"""Issue a managed device certificate and verify its fresh request proofs."""

import base64
import binascii
from datetime import timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat


SCHEMAS = (
    """CREATE TABLE IF NOT EXISTS device_certificates (
           device TEXT PRIMARY KEY REFERENCES devices(name),
           current_fingerprint TEXT, current_pem TEXT, current_expires TEXT,
           pending_fingerprint TEXT, pending_pem TEXT, pending_expires TEXT,
           changed TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS device_certificate_nonces (
           device TEXT NOT NULL REFERENCES devices(name), nonce TEXT NOT NULL, expires INTEGER NOT NULL,
           PRIMARY KEY(device,nonce))""",
    """CREATE INDEX IF NOT EXISTS device_nonce_expiry ON device_certificate_nonces(expires)""",
)
IDENTITY_PATH = '/v1/device-identity'
LIFETIME = timedelta(days=30)
RENEW_BEFORE = timedelta(days=10)
FRESH_SECONDS = 90
HEX = re.compile(r'[a-f0-9]{64}')
NONCE = re.compile(r'[a-f0-9]{32}')
PROOF = re.compile(r'[A-Za-z0-9_-]{86}')


def key_bytes(path, private=False):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.geteuid()) or
                info.st_mode & (0o077 if private else 0o022) or not 1 <= info.st_size <= 16384):
            raise ValueError('O emissor de certificados precisa de arquivos protegidos.')
        return stream.read(16385)


def fields(organization, device):
    return 'urn:linuxbr:device:' + organization + ':' + device


def payload_bytes(organization, device, method, path, body, timestamp, nonce):
    return json.dumps(['linuxbr-device-proof-v1', organization, device, method, path, body, timestamp, nonce],
                      sort_keys=True, separators=(',', ':'), ensure_ascii=True, allow_nan=False).encode('ascii')


def public_key(value):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{43}', value):
        raise ValueError('A chave do equipamento precisa usar Ed25519.')
    return Ed25519PublicKey.from_public_bytes(base64.b64decode(value + '=', altchars=b'-_', validate=True))


def fingerprint(certificate):
    from cryptography.hazmat.primitives import hashes

    return certificate.fingerprint(hashes.SHA256()).hex()


class Authority:
    def __init__(self, directory):
        self.directory = Path(directory)

    def material(self, instant, signing=False):
        from cryptography import x509
        from cryptography.hazmat.primitives.serialization import load_pem_private_key
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

        certificate = x509.load_pem_x509_certificate(key_bytes(self.directory / 'issuer.pem'))
        public = certificate.public_key()
        try:
            if (not isinstance(public, Ed25519PublicKey) or
                    not certificate.extensions.get_extension_for_class(x509.BasicConstraints).value.ca or
                    not certificate.extensions.get_extension_for_class(x509.KeyUsage).value.key_cert_sign or
                    not certificate.not_valid_before_utc <= instant <= certificate.not_valid_after_utc):
                raise ValueError('O emissor de identidade precisa ser uma CA Ed25519 válida.')
            certificate.verify_directly_issued_by(certificate)
        except x509.ExtensionNotFound as error:
            raise ValueError('O emissor de identidade precisa declarar as extensões de CA.') from error
        if not signing:
            return certificate, None
        private = load_pem_private_key(key_bytes(self.directory / 'issuer.key', True), password=None)
        if not isinstance(private, Ed25519PrivateKey) or private.public_key().public_bytes_raw() != public.public_bytes_raw():
            raise ValueError('A chave privada do emissor não corresponde à CA de identidade.')
        return certificate, private

    def issue(self, organization, device, key, instant):
        from cryptography import x509
        from cryptography.hazmat.primitives.serialization import Encoding
        from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

        ca, private = self.material(instant, signing=True)
        starts = instant - timedelta(seconds=FRESH_SECONDS)
        expires = instant + LIFETIME
        if ca.not_valid_after_utc <= expires:
            raise ValueError('Renove o certificado emissor antes de emitir outro certificado de equipamento.')
        name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, device[:64])])
        certificate = (x509.CertificateBuilder().subject_name(name).issuer_name(ca.subject)
                       .public_key(key).serial_number(x509.random_serial_number())
                       .not_valid_before(starts).not_valid_after(expires)
                       .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                       .add_extension(x509.KeyUsage(digital_signature=True, content_commitment=False,
                                      key_encipherment=False, data_encipherment=False, key_agreement=False,
                                      key_cert_sign=False, crl_sign=False, encipher_only=None, decipher_only=None), critical=True)
                       .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]), critical=True)
                       .add_extension(x509.SubjectAlternativeName([x509.UniformResourceIdentifier(fields(organization, device))]),
                                      critical=False).sign(private, algorithm=None))
        return certificate.public_bytes(Encoding.PEM).decode('ascii'), certificate, ca.public_bytes(Encoding.PEM).decode('ascii')


def row_for(db, device):
    return db.execute('SELECT * FROM device_certificates WHERE device=?', (device,)).fetchone()


def status(db, instant):
    return [dict(row) for row in db.execute("""SELECT device,current_fingerprint AS fingerprint,
           current_expires AS expires,pending_expires AS pending,changed,
           CASE WHEN current_expires<=? THEN 'expired' WHEN current_expires<=? THEN 'renew' ELSE 'valid' END AS state
           FROM device_certificates WHERE current_fingerprint IS NOT NULL ORDER BY device""",
                                          (instant.isoformat(), (instant + RENEW_BEFORE).isoformat()))]


def prepared(db, authority, organization, device, payload, instant, audit):
    from cryptography import x509
    from cryptography.hazmat.primitives.serialization import Encoding

    key = public_key(payload.get('public_key'))
    row = row_for(db, device)
    if row and row['current_expires'] and row['current_expires'] > (instant + RENEW_BEFORE).isoformat():
        raise ValueError('Renove o certificado nos dez dias anteriores ao vencimento.')
    if row and row['pending_pem'] and row['pending_expires'] > (instant + RENEW_BEFORE).isoformat():
        existing = x509.load_pem_x509_certificate(row['pending_pem'].encode('ascii'))
        if existing.public_key().public_bytes_raw() == key.public_bytes_raw():
            ca, _ = authority.material(instant)
            return {'certificate': row['pending_pem'], 'issuer': ca.public_bytes(Encoding.PEM).decode('ascii'),
                    'fingerprint': row['pending_fingerprint']}
    pem, certificate, issuer = authority.issue(organization, device, key, instant)
    identifier = fingerprint(certificate)
    expires = certificate.not_valid_after_utc.isoformat()
    db.execute("""INSERT INTO device_certificates(device,pending_fingerprint,pending_pem,pending_expires,changed)
         VALUES(?,?,?,?,?) ON CONFLICT(device) DO UPDATE SET pending_fingerprint=excluded.pending_fingerprint,
         pending_pem=excluded.pending_pem,pending_expires=excluded.pending_expires,changed=excluded.changed""",
               (device, identifier, pem, expires, instant.isoformat()))
    audit(db, device, 'prepare-device-certificate', identifier)
    return {'certificate': pem, 'issuer': issuer, 'fingerprint': identifier}


def validate_request(db, authority, row, organization, device, method, path, body, environ, instant):
    from cryptography import x509
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.x509.oid import ExtendedKeyUsageOID

    supplied = environ.get('HTTP_X_LINUXBR_CERTIFICATE', '')
    stamp = environ.get('HTTP_X_LINUXBR_TIME', '')
    nonce = environ.get('HTTP_X_LINUXBR_NONCE', '')
    proof = environ.get('HTTP_X_LINUXBR_PROOF', '')
    if (not HEX.fullmatch(supplied) or not re.fullmatch(r'[0-9]{10,11}', stamp) or
            not NONCE.fullmatch(nonce) or not PROOF.fullmatch(proof) or abs(int(stamp) - int(instant.timestamp())) > FRESH_SECONDS):
        raise ValueError('Apresente uma prova recente da identidade do equipamento.')
    pending = path == IDENTITY_PATH and method == 'POST' and body.get('verb') == 'activate' and supplied == row['pending_fingerprint']
    selected = 'pending' if pending else 'current'
    if supplied != row[selected + '_fingerprint']:
        raise ValueError('O certificado não está vinculado ao equipamento.')
    certificate = x509.load_pem_x509_certificate(row[selected + '_pem'].encode('ascii'))
    ca, _ = authority.material(instant)
    public = certificate.public_key()
    if (fingerprint(certificate) != supplied or not isinstance(public, Ed25519PublicKey) or
            not certificate.not_valid_before_utc <= instant < certificate.not_valid_after_utc or
            certificate.extensions.get_extension_for_class(x509.BasicConstraints).value.ca or
            not certificate.extensions.get_extension_for_class(x509.KeyUsage).value.digital_signature or
            ExtendedKeyUsageOID.CLIENT_AUTH not in certificate.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value or
            certificate.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(
                x509.UniformResourceIdentifier) != [fields(organization, device)]):
        raise ValueError('O certificado de identidade venceu ou não corresponde ao equipamento.')
    try:
        certificate.verify_directly_issued_by(ca)
        public.verify(base64.b64decode(proof + '==', altchars=b'-_', validate=True),
                      payload_bytes(organization, device, method, path, body, int(stamp), nonce))
    except (InvalidSignature, binascii.Error) as error:
        raise ValueError('A prova da chave privada do equipamento é inválida.') from error
    try:
        db.execute('DELETE FROM device_certificate_nonces WHERE expires<?', (int(instant.timestamp()),))
        db.execute('INSERT INTO device_certificate_nonces VALUES(?,?,?)',
                   (device, nonce, int(stamp) + FRESH_SECONDS))
    except sqlite3.IntegrityError as error:
        raise ValueError('A prova de identidade já foi usada.') from error
    return supplied


def activate(db, device, identifier, instant, audit):
    row = row_for(db, device)
    if row and identifier == row['current_fingerprint']:
        return {'fingerprint': identifier, 'expires': row['current_expires']}
    if not row or identifier != row['pending_fingerprint'] or row['pending_expires'] <= instant.isoformat():
        raise ValueError('Solicite antes a emissão de um certificado de identidade válido.')
    db.execute("""UPDATE device_certificates SET current_fingerprint=pending_fingerprint,current_pem=pending_pem,
                 current_expires=pending_expires,pending_fingerprint=NULL,pending_pem=NULL,pending_expires=NULL,changed=?
                 WHERE device=?""", (instant.isoformat(), device))
    audit(db, device, 'activate-device-certificate', identifier)
    return {'fingerprint': identifier, 'expires': row['pending_expires']}
