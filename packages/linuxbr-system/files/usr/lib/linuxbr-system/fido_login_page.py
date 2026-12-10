#!/usr/bin/python3
"""Set up hardware-key sign-in using the system's native PAM prompts."""

from datetime import datetime
import json

from PyQt6.QtCore import QProcess, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QDialog, QDialogButtonBox, QLabel, QMessageBox, QPushButton, QVBoxLayout

from desktop_jobs import Command
from desktop_theme import initialize


PKEXEC = '/usr/bin/pkexec'
BACKEND = '/usr/lib/linuxbr-system/fido_login.py'


class FidoLogin(QDialog):
    def __init__(self):
        super().__init__()
        self.resize(620, 365)
        self.setWindowTitle('Chave física de entrada')
        self.setWindowIcon(QIcon.fromTheme('system-lock-screen'))
        layout = QVBoxLayout(self)
        self.status = QLabel(self)
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.detail = QLabel('Na tela de entrada, use o PIN no campo Senha e toque na chave quando ela piscar. '
                             'Para recuperar o acesso, pressione Ctrl+Alt+F3 e use a senha da conta no terminal.', self)
        self.detail.setWordWrap(True)
        layout.addWidget(self.detail)
        layout.addStretch()
        controls = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        controls.rejected.connect(self.reject)
        self.add = QPushButton('Cadastrar chave', self)
        self.remove = QPushButton('Voltar à senha', self)
        self.refresh_button = QPushButton('Atualizar', self)
        for button in (self.add, self.remove, self.refresh_button):
            controls.addButton(button, QDialogButtonBox.ButtonRole.ActionRole)
        layout.addWidget(controls)
        self.add.clicked.connect(self.enroll)
        self.remove.clicked.connect(self.recover)
        self.refresh_button.clicked.connect(self.refresh)
        self.process = QProcess(self)
        self.process.finished.connect(self.updated)
        self.process.errorOccurred.connect(lambda _: self.failure(self.process.errorString()))
        self.registration = QProcess(self)
        self.registration.finished.connect(lambda *_: self.refresh())
        self.registration.errorOccurred.connect(lambda _: self.failure(self.registration.errorString()))
        self.refresh()

    def refresh(self):
        self.status.setText('Consultando a opção de entrada da conta…')
        self.add.setEnabled(False)
        self.remove.setEnabled(False)
        self.refresh_button.setEnabled(False)
        self.process.start(PKEXEC, [BACKEND, 'status'])

    def failure(self, message):
        self.status.setText(message or 'Não foi possível consultar a entrada por chave física.')
        self.refresh_button.setEnabled(True)

    def updated(self, code, *_):
        if code:
            self.failure(bytes(self.process.readAllStandardError()).decode('utf-8', 'replace').strip())
            return
        try:
            status = json.loads(bytes(self.process.readAllStandardOutput()))
            if not status['supported']:
                message = 'Instale pela Loja os componentes libpam-u2f e pamu2fcfg para cadastrar a chave física.'
            elif status['active']:
                message = f"{status['account']} usa PIN e chave física na tela de entrada. Chaves cadastradas · {status['keys']} de 3."
                if status.get('recovery_checked'):
                    tested = datetime.fromisoformat(status['recovery_checked']).astimezone().strftime('%d/%m/%Y às %H:%M')
                    message += f'\nSenha de recuperação confirmada em {tested}.'
            else:
                message = 'A conta local usa senha na tela de entrada. Você pode cadastrar uma chave FIDO2 com PIN.'
            self.status.setText(message)
            self.add.setEnabled(status['supported'] and status['keys'] < 3)
            self.add.setText('Cadastrar chave de reserva' if status['active'] else 'Cadastrar chave')
            self.remove.setEnabled(status['active'])
            self.refresh_button.setEnabled(True)
        except (KeyError, TypeError, ValueError):
            self.failure('Resposta de autenticação inválida.')

    def enroll(self):
        prompt = ('O cadastro abre um terminal seguro para testar a senha de recuperação, registrar a chave e conferir o PIN. '
                  'Tenha a chave física conectada e a senha da conta à mão.')
        if QMessageBox.question(self, 'Preparar chave física?', prompt,
                                defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.add.setEnabled(False)
        self.remove.setEnabled(False)
        self.status.setText('Conclua o teste de recuperação e o cadastro na janela de terminal.')
        self.registration.start('/usr/bin/konsole', ['--separate', '--hold', '-e', PKEXEC, BACKEND, 'enroll'])

    def recover(self):
        if QMessageBox.question(self, 'Voltar à senha na tela de entrada?',
                                'As chaves cadastradas para o login da conta serão removidas.',
                                defaultButton=QMessageBox.StandardButton.No) != QMessageBox.StandardButton.Yes:
            return
        self.command = Command('Voltar à senha', [PKEXEC, BACKEND, 'remove'], self,
                               success_message='A conta voltará a usar a senha na tela de entrada.')
        self.command.setModal(True)
        self.command.completed.connect(lambda *_: self.refresh())


if __name__ == '__main__':
    app = QApplication([])
    initialize()
    page = FidoLogin()
    page.show()
    raise SystemExit(app.exec())
