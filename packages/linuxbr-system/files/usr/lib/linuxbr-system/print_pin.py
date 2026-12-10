#!/usr/bin/python3
"""Submit secure IPP jobs only when the printer advertises PIN release."""
from dataclasses import dataclass
import getpass
from hashlib import new as hash_value
import http.client
import os
from pathlib import Path
import re
import secrets
import ssl
import stat
import struct
import subprocess
import sys
import time
from urllib.parse import urlsplit

from PyQt6.QtCore import QMimeDatabase, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QLineEdit,
    QPushButton, QVBoxLayout,
)

from desktop_jobs import Query


GET_PRINTER_ATTRIBUTES = 0x000b
GET_JOB_ATTRIBUTES = 0x0009
PRINT_JOB = 0x0002
INTEGER, ENUM, BOOLEAN, OCTETS = 0x21, 0x23, 0x22, 0x30
NAME, KEYWORD, URI, CHARSET, LANGUAGE, MIMETYPE = 0x42, 0x44, 0x45, 0x47, 0x48, 0x49
CHARACTER_SET = ('attributes-charset', CHARSET, b'utf-8')
NATURAL_LANGUAGE = ('attributes-natural-language', LANGUAGE, b'pt-br')
PORTABLE_FORMATS = {'application/pdf', 'image/jpeg', 'image/png', 'text/plain', 'application/postscript'}
HASHES = {'sha2-512': 'sha512', 'sha2-384': 'sha384', 'sha2-256': 'sha256', 'sha': 'sha1', 'sha-1': 'sha1'}
REQUESTED = ('printer-name', 'printer-info', 'operations-supported', 'document-format-supported',
             'job-password-supported', 'job-password-encryption-supported', 'printer-uri-supported')
REPLY_LIMIT = 1024 * 1024


def url(value):
    value = value.strip()
    if len(value) > 800 or any(ord(char) < 33 or ord(char) == 127 or char == '\\' for char in value):
        raise ValueError('Informe um endereço IPP ou IPPS válido.')
    parsed = urlsplit(value)
    if (parsed.scheme not in ('ipp', 'ipps') or not parsed.hostname or parsed.username or parsed.password
        or not parsed.path.startswith('/') or parsed.path.startswith('//') or parsed.fragment
        or (parsed.port is not None and not 1 <= parsed.port <= 65535)):
        raise ValueError('Use o endereço IPP da impressora sem credenciais.')
    return parsed


def serialize(code, request_id, attributes, version=(2, 0)):
    packet = bytearray(struct.pack('>BBHI', *version, code, request_id))
    packet.append(0x01)
    last = None
    for attribute, dtype, data in attributes:
        encoded = b'' if last == attribute else attribute.encode('ascii')
        packet += struct.pack('>BH', dtype, len(encoded)) + encoded + struct.pack('>H', len(data)) + data
        last = attribute
    packet.append(0x03)
    return bytes(packet)


def parse(payload, request_id=None):
    if not 9 <= len(payload) <= REPLY_LIMIT or payload[0] not in (1, 2):
        raise ValueError('Resposta IPP inválida.')
    _, _, status_code, found_id = struct.unpack_from('>BBHI', payload)
    if request_id is not None and found_id != request_id:
        raise ValueError('A resposta não corresponde ao pedido IPP.')
    fields = {}
    index = 8
    previous = ''
    while index < len(payload):
        tag = payload[index]
        index += 1
        if tag == 0x03:
            return status_code, fields, index
        if tag < 0x10:
            previous = ''
            continue
        if index + 2 > len(payload):
            break
        length = struct.unpack_from('>H', payload, index)[0]
        index += 2
        if index + length + 2 > len(payload):
            break
        if length:
            previous = payload[index:index + length].decode('ascii', errors='strict')
        index += length
        length = struct.unpack_from('>H', payload, index)[0]
        index += 2
        if not previous or index + length > len(payload):
            break
        fields.setdefault(previous, []).append((tag, payload[index:index + length]))
        index += length
    raise ValueError('A impressora enviou uma lista de atributos incompleta.')


def text(fields, name):
    return [value.decode('utf-8', errors='replace') for kind, value in fields.get(name, ())
            if kind in (KEYWORD, NAME, URI, MIMETYPE, 0x41)]


def numbers(fields, name):
    return [struct.unpack('>I', value)[0] for kind, value in fields.get(name, ())
            if kind in (INTEGER, ENUM) and len(value) == 4]


def ipp(address, code, options, stream=None, size=0, version=(2, 0)):
    ref = url(address)
    seed = secrets.randbelow(2 ** 31 - 1) + 1
    attributes = [CHARACTER_SET, NATURAL_LANGUAGE, ('printer-uri', URI, address.encode('utf-8')),
                  ('requesting-user-name', NAME, getpass.getuser().encode('utf-8')[:128]), *options]
    packet = serialize(code, seed, attributes, version)
    host, port = ref.hostname, ref.port or 631
    connection = (http.client.HTTPSConnection(host, port, context=ssl.create_default_context(), timeout=24)
                  if ref.scheme == 'ipps' else http.client.HTTPConnection(host, port, timeout=24))
    target = ref.path + ('?' + ref.query if ref.query else '')
    try:
        connection.putrequest('POST', target)
        connection.putheader('Content-Type', 'application/ipp')
        connection.putheader('Content-Length', str(len(packet) + size))
        connection.endheaders(packet)
        if stream is not None:
            pending = size
            while pending:
                data = stream.read(min(512 * 1024, pending))
                if not data:
                    raise ValueError('O arquivo mudou enquanto era enviado.')
                connection.send(data)
                pending -= len(data)
        response = connection.getresponse()
        if response.status != 200 or response.headers.get_content_type() != 'application/ipp':
            raise ValueError('A impressora não aceitou a comunicação IPP.')
        status, fields, _ = parse(response.read(REPLY_LIMIT + 1), seed)
        return status, fields
    finally:
        connection.close()


@dataclass(frozen=True)
class Printer:
    title: str
    address: str
    pin_limit: int
    encryption: str
    formats: tuple
    version: tuple = (2, 0)


def capability(address):
    ref = url(address)
    request = [('requested-attributes', KEYWORD, name.encode()) for name in REQUESTED]
    version = (2, 0)
    status, fields = ipp(address, GET_PRINTER_ATTRIBUTES, request, version=version)
    if status == 0x0503:
        version = (1, 1)
        status, fields = ipp(address, GET_PRINTER_ATTRIBUTES, request, version=version)
    if not 0 <= status <= 0x00ff:
        raise ValueError('A impressora recusou a consulta de capacidades.')
    maximum = next(iter(numbers(fields, 'job-password-supported')), 0)
    encryptions = text(fields, 'job-password-encryption-supported')
    method = next((algorithm for algorithm in HASHES if algorithm in encryptions), '')
    if not method and 'none' in encryptions and ref.scheme == 'ipps':
        method = 'none'
    if maximum and not method and ref.scheme == 'ipp':
        for alternate in text(fields, 'printer-uri-supported'):
            try:
                secure = url(alternate)
            except ValueError:
                continue
            if secure.scheme == 'ipps' and secure.hostname == ref.hostname:
                return capability(alternate)
    operations = numbers(fields, 'operations-supported')
    formats = tuple(sorted(PORTABLE_FORMATS.intersection(text(fields, 'document-format-supported'))))
    if not maximum or not method or PRINT_JOB not in operations or not formats:
        raise ValueError('A impressora não anunciou os recursos necessários para receber um arquivo e liberar com PIN.')
    names = text(fields, 'printer-info') + text(fields, 'printer-name')
    return Printer(next(iter(names), ref.hostname), address, min(255, maximum), method, formats, version)


def checked_pin(pin, maximum):
    if not re.fullmatch(r'[0-9]{1,255}', pin) or len(pin) > maximum:
        raise ValueError(f'Informe um PIN numérico de até {maximum} dígitos.')
    return pin.encode('ascii')


def held_job(fields):
    return 4 in numbers(fields, 'job-state') or 'job-password-wait' in text(fields, 'job-state-reasons')


def print_with_pin(address, filename, pin):
    printer = capability(address)
    value = checked_pin(pin, printer.pin_limit)
    secret = value if printer.encryption == 'none' else hash_value(HASHES[printer.encryption], value).digest()
    path = Path(filename).resolve(strict=True)
    mime = QMimeDatabase().mimeTypeForFile(str(path)).name()
    if mime not in printer.formats:
        raise ValueError('O formato do arquivo não consta entre os formatos aceitos pela impressora.')
    title = path.name.encode('utf-8')[:200].decode('utf-8', errors='ignore').encode('utf-8')
    attributes = [('ipp-attribute-fidelity', BOOLEAN, b'\x01'), ('job-name', NAME, title),
                  ('document-format', MIMETYPE, mime.encode('ascii')),
                  ('job-password', OCTETS, secret), ('job-password-encryption', KEYWORD, printer.encryption.encode())]
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as document:
        data = os.fstat(fd)
        if not stat.S_ISREG(data.st_mode) or not data.st_size:
            raise ValueError('Escolha um documento regular e não vazio.')
        status, fields = ipp(printer.address, PRINT_JOB, attributes, document, data.st_size, version=printer.version)
    if status:
        raise ValueError(f'A impressora não confirmou o trabalho protegido (código IPP {status:04x}).')
    task = next(iter(numbers(fields, 'job-id')), 0)
    waiting = held_job(fields)
    if task and not waiting:
        request = [('job-id', INTEGER, struct.pack('>I', task)),
                   ('requested-attributes', KEYWORD, b'job-state'),
                   ('requested-attributes', KEYWORD, b'job-state-reasons')]
        for _ in range(3):
            time.sleep(0.25)
            try:
                confirm, current = ipp(printer.address, GET_JOB_ATTRIBUTES, request, version=printer.version)
            except (OSError, ValueError, http.client.HTTPException):
                break
            if confirm == 0 and held_job(current):
                waiting = True
                break
    return task, waiting


def installed_printers():
    try:
        result = subprocess.run(['/usr/bin/lpstat', '-v'], check=True, capture_output=True, text=True,
                                timeout=8, env=dict(os.environ, LC_ALL='C'))
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for row in result.stdout.splitlines():
        match = re.fullmatch(r'device for (.+?): (ipps?://\S+)', row)
        if match:
            try:
                url(match[2])
            except ValueError:
                continue
            found.append((match[1], match[2]))
    return found


class Window(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Impressão com PIN')
        self.setWindowIcon(QIcon.fromTheme('printer'))
        self.resize(690, 365)
        self.current = None
        self.job = None
        self.document = ''
        layout = QVBoxLayout(self)
        guide = QLabel('Envie um arquivo para uma impressora com liberação por PIN. Você libera o trabalho no próprio equipamento.')
        guide.setWordWrap(True)
        layout.addWidget(guide)
        form = QFormLayout()
        self.printers = QComboBox()
        self.printers.setAccessibleName('Impressoras configuradas')
        self.printers.addItem('Informar endereço da impressora')
        for name, location in installed_printers():
            self.printers.addItem(name, location)
        self.printers.currentIndexChanged.connect(self.select_printer)
        form.addRow('Impressora', self.printers)
        address_field = QHBoxLayout()
        self.address = QLineEdit()
        self.address.setPlaceholderText('ipps://impressora.local/ipp/print')
        self.address.textChanged.connect(self.changed_address)
        address_field.addWidget(self.address, 1)
        self.check_button = QPushButton(QIcon.fromTheme('scanner'), 'Conferir suporte')
        self.check_button.clicked.connect(self.check)
        address_field.addWidget(self.check_button)
        form.addRow('Endereço IPP', address_field)
        self.file = QPushButton(QIcon.fromTheme('document-open'), 'Escolher arquivo…')
        self.file.clicked.connect(self.choose_file)
        form.addRow('Arquivo', self.file)
        self.secret = QLineEdit()
        self.secret.setEchoMode(QLineEdit.EchoMode.Password)
        self.secret.setMaxLength(255)
        self.secret.textChanged.connect(self.selection)
        form.addRow('PIN para liberar', self.secret)
        layout.addLayout(form)
        self.status = QLabel('Consulte a impressora antes de enviar.')
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.send_button = QPushButton(QIcon.fromTheme('document-print'), 'Enviar trabalho protegido')
        self.send_button.clicked.connect(self.send)
        layout.addWidget(self.send_button, 0, Qt.AlignmentFlag.AlignRight)
        layout.addStretch()
        self.selection()

    def select_printer(self):
        self.address.setText(self.printers.currentData() or '')

    def changed_address(self):
        self.current = None
        self.secret.clear()
        self.status.setText('Consulte a impressora antes de enviar.')
        self.selection()

    def selection(self):
        ready = self.job is None
        self.printers.setEnabled(ready)
        self.address.setEnabled(ready)
        self.check_button.setEnabled(ready and bool(self.address.text().strip()))
        self.file.setEnabled(ready)
        self.secret.setEnabled(ready and self.current is not None)
        self.send_button.setEnabled(bool(ready and self.current and self.document and self.secret.text()))

    def work(self, text_status, callback, completed):
        if self.job is not None:
            return
        job = self.job = Query(callback, self)
        job.result.connect(completed)
        job.failed.connect(self.status.setText)
        job.finished.connect(self.finish)
        job.finished.connect(job.deleteLater)
        self.status.setText(text_status)
        self.selection()
        job.start()

    def finish(self):
        self.job = None
        self.selection()

    def check(self):
        address = self.address.text().strip()
        self.current = None
        self.work('Consultando opções de impressão segura…', lambda: capability(address), self.found)

    def found(self, printer):
        self.current = printer
        self.secret.setMaxLength(printer.pin_limit)
        self.status.setText(f'{printer.title} aceita PIN de até {printer.pin_limit} dígitos. Formatos disponíveis: '
                            + ', '.join(printer.formats))

    def choose_file(self):
        value, _ = QFileDialog.getOpenFileName(self, 'Escolher arquivo para imprimir', '',
                                              'Documentos (*.pdf *.png *.jpg *.jpeg *.txt *.ps);;Todos os arquivos (*)')
        if value:
            self.document = value
            self.file.setText(Path(value).name)
            self.selection()

    def send(self):
        if not self.current:
            return
        pin = self.secret.text()
        try:
            checked_pin(pin, self.current.pin_limit)
        except ValueError as error:
            self.status.setText(str(error))
            return
        address, filename = self.current.address, self.document
        self.secret.clear()
        self.work('Enviando o trabalho à impressora…', lambda: print_with_pin(address, filename, pin), self.sent)

    def sent(self, value):
        task, waiting = value
        label = f'Trabalho {task}' if task else 'Trabalho'
        if waiting:
            self.status.setText(label + ' retido. Abra Impressão segura ou Trabalhos retidos no equipamento, escolha o arquivo e digite o PIN.')
        else:
            self.status.setText(label + ' aceito. A impressora ainda não confirmou o estado de retenção.')

    def reject(self):
        if self.job is None:
            super().reject()

    def closeEvent(self, event):
        if self.job is None:
            super().closeEvent(event)
        else:
            event.ignore()


def main():
    app = QApplication(sys.argv)
    app.setDesktopFileName('linuxbr-print-pin')
    window = Window()
    window.show()
    sys.exit(app.exec())


if __name__ == '__main__':
    main()
