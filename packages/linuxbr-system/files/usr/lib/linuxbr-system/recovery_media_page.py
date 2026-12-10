"""Verify a release before choosing a target for the recovery media."""

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                             QInputDialog, QLabel, QLineEdit, QMessageBox,
                             QPushButton, QVBoxLayout, QWidget)

from desktop_jobs import Command, Query
from recovery_media import RELEASE_KEY, destinations, verify_image


class RecoveryMedia(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Verificar ISO e preparar mídia de recuperação')
        self.setWindowIcon(QIcon.fromTheme('drive-removable-media-usb'))
        self.resize(760, 435)
        self.setModal(True)
        self.job = None
        self.verified = None
        layout = QVBoxLayout(self)
        self.fields = QWidget()
        form = QFormLayout(self.fields)
        form.setContentsMargins(0, 0, 0, 0)
        self.paths = {}
        for item, label, pattern in (
                ('image', '&Imagem completa', 'Imagem ISO (*.iso)'),
                ('manifest', '&Manifesto de SHA-256', 'Manifestos (SHA256SUMS ORIGINAL-SHA256SUMS *.txt);;Todos os arquivos (*)'),
                ('signature', '&Assinatura do manifesto', 'Assinaturas (*.sig *.asc *.gpg);;Todos os arquivos (*)'),
                ('key', '&Chave pública', 'Chaves OpenPGP (*.gpg *.asc *.pgp);;Todos os arquivos (*)')):
            control = QPushButton('Selecionar arquivo…')
            control.clicked.connect(lambda _, name=item, filters=pattern: self.choose(name, filters))
            self.paths[item] = (None, control)
            form.addRow(label, control)
        if RELEASE_KEY.is_file():
            self.paths['key'][1].setText('Chave oficial instalada')
        self.fingerprint = QLineEdit()
        self.fingerprint.setMaxLength(80)
        self.fingerprint.setClearButtonEnabled(True)
        self.fingerprint.setPlaceholderText('Exigida para uma chave selecionada manualmente')
        self.fingerprint.setEnabled(False)
        self.fingerprint.textChanged.connect(self.changed)
        form.addRow('&Impressão digital da chave', self.fingerprint)
        layout.addWidget(self.fields)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch()

        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.buttons.rejected.connect(self.reject)
        self.verify_button = self.buttons.addButton('Verificar ISO', QDialogButtonBox.ButtonRole.ActionRole)
        self.verify_button.clicked.connect(self.verify)
        self.prepare_button = self.buttons.addButton('Escolher pendrive…', QDialogButtonBox.ButtonRole.ActionRole)
        self.prepare_button.clicked.connect(self.prepare)
        layout.addWidget(self.buttons)
        self.changed()

    def choose(self, name, filters):
        filename, _ = QFileDialog.getOpenFileName(self, 'Selecionar arquivo', str(Path.home()), filters)
        if filename:
            path = Path(filename)
            button = self.paths[name][1]
            button.setText(path.name if len(path.name) <= 48 else path.name[:45] + '…')
            button.setToolTip(str(path))
            self.paths[name] = (path, button)
            if name == 'key':
                self.fingerprint.setEnabled(True)
            self.changed()

    def changed(self):
        self.verified = None
        self.prepare_button.setEnabled(False)
        self.verify_button.setEnabled(all(self.paths[name][0] for name in ('image', 'manifest', 'signature'))
                                      and (RELEASE_KEY.is_file() or self.paths['key'][0] is not None))
        self.status.setText('Use o manifesto da ISO completa e sua assinatura da mesma publicação. '
                            'Para uma chave selecionada manualmente, confira a impressão digital em um canal confiável.')

    def verify(self):
        if self.job is not None:
            return
        self.verified = None
        args = [self.paths[name][0] for name in ('image', 'manifest', 'signature', 'key')]
        fingerprint = ''.join(self.fingerprint.text().split())
        self.job = Query(lambda: verify_image(*args, fingerprint), self)
        self.job.result.connect(self.show_verified)
        self.job.failed.connect(self.status.setText)
        self.job.finished.connect(self.finished_verification)
        self.fields.setEnabled(False)
        self.buttons.setEnabled(False)
        self.status.setText('Verificando a assinatura e lendo a imagem. O tempo depende do tamanho do arquivo.')
        self.job.start()

    def show_verified(self, result):
        self.verified = result
        self.status.setText(f"ISO verificada · Linux BR {result['edition']} {result['version']}\n"
                            f"SHA-256 {result['sha256']}\nChave de publicação {result['signer']}")

    def finished_verification(self):
        self.job.deleteLater()
        self.job = None
        self.fields.setEnabled(True)
        self.buttons.setEnabled(True)
        self.verify_button.setEnabled(True)
        self.prepare_button.setEnabled(self.verified is not None)

    def prepare(self):
        if self.verified is None:
            return
        try:
            drives = {f'{mount} · {device}': mount for mount, device in destinations()}
        except (OSError, ValueError):
            drives = {}
        if not drives:
            QMessageBox.information(self, self.windowTitle(),
                                    'Conecte um pendrive com Ventoy instalado e abra a partição principal.')
            return
        drive, accepted = QInputDialog.getItem(self, self.windowTitle(), 'Pendrive de destino', list(drives), editable=False)
        if accepted:
            Command('Preparar mídia de recuperação', ['/usr/bin/python3', '/usr/lib/linuxbr-system/recovery_media.py',
                    self.verified['image'], self.verified['sha256'], drives[drive]], self)

    def reject(self):
        if self.job is None:
            super().reject()

    def closeEvent(self, event):
        if self.job is not None:
            event.ignore()
        else:
            super().closeEvent(event)
