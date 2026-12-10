#!/usr/bin/python3
"""Configure a system kiosk from the desktop."""

import json
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QLabel,
    QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QVBoxLayout,
)

from desktop_jobs import Command
from desktop_theme import initialize
from kiosk_policy import DEFAULT_USER, current, has_webengine, validate


class KioskSettings(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Modo quiosque')
        self.setWindowIcon(QIcon.fromTheme('preferences-desktop'))
        self.resize(630, 450)
        self.command = None
        layout = QVBoxLayout(self)
        self.state = QLabel(self)
        self.state.setWordWrap(True)
        self.state.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.state)
        form = QFormLayout()
        self.application = QComboBox(self)
        self.application.addItem('Painel de informações', 'notice')
        self.application.addItem('Portal HTTPS', 'portal')
        self.url = QLineEdit(self)
        self.url.setPlaceholderText('https://portal.exemplo.br')
        self.url.setMaxLength(1536)
        self.domains = QPlainTextEdit(self)
        self.domains.setPlaceholderText('Uma origem HTTPS por linha')
        self.domains.setFixedHeight(76)
        self.notice = QPlainTextEdit(self)
        self.notice.setPlaceholderText('Texto apresentado em tela cheia')
        self.disposable = QCheckBox('Descartar os dados do navegador ao sair', self)
        self.disposable.setChecked(True)
        form.addRow('Aplicativo', self.application)
        form.addRow('Página inicial', self.url)
        form.addRow('Origens adicionais permitidas', self.domains)
        form.addRow('Aviso', self.notice)
        form.addRow('', self.disposable)
        layout.addLayout(form, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close, parent=self)
        buttons.rejected.connect(self.reject)
        self.save = QPushButton('Ativar quiosque', self)
        self.disable = QPushButton('Desativar', self)
        buttons.addButton(self.save, QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(self.disable, QDialogButtonBox.ButtonRole.ActionRole)
        self.save.clicked.connect(self.enable_kiosk)
        self.disable.clicked.connect(self.disable_kiosk)
        layout.addWidget(buttons)
        self.application.currentIndexChanged.connect(self.update_widgets)
        self.refresh()

    def refresh(self):
        try:
            self.policy = current()
        except (OSError, ValueError) as error:
            self.policy = None
            self.state.setText(str(error))
            self.save.setEnabled(False)
            self.disable.setEnabled(True)
            return
        self.disable.setEnabled(self.policy is not None)
        if self.policy:
            self.application.setCurrentIndex(self.application.findData(self.policy['app']))
            self.url.setText(self.policy['home_url'])
            self.domains.setPlainText('\n'.join(self.policy['allowed']))
            self.notice.setPlainText(self.policy['notice'])
            self.disposable.setChecked(self.policy['disposable'])
            self.save.setText('Salvar alterações')
        else:
            self.save.setText('Ativar quiosque')
        self.update_widgets()

    def update_widgets(self, *_):
        portal = self.application.currentData() == 'portal'
        self.url.setEnabled(portal)
        self.domains.setEnabled(portal)
        self.disposable.setEnabled(portal)
        self.notice.setEnabled(not portal)
        available = Path('/usr/bin/cage').is_file() and (not portal or has_webengine())
        self.save.setEnabled(available)
        if not available:
            package = 'cage e python3-pyqt6.qtwebengine' if portal else 'cage'
            self.state.setText(f'Instale pela Loja o componente {package} para ativar o aplicativo escolhido.')
        elif self.policy:
            self.state.setText(f"O equipamento está configurado para iniciar no quiosque com a conta {self.policy['user']}.")
        else:
            self.state.setText('Ao iniciar o equipamento, o aplicativo escolhido abrirá em tela cheia em uma conta dedicada. '
                               'Um administrador local pode voltar à tela de login pela opção Sair para manutenção.')

    def enable_kiosk(self):
        portal = self.application.currentData() == 'portal'
        try:
            profile = validate({'schema': 1, 'user': self.policy['user'] if self.policy else DEFAULT_USER,
                                'app': self.application.currentData(), 'home_url': self.url.text().strip() if portal else '',
                                'allowed': [line.strip() for line in self.domains.toPlainText().splitlines() if line.strip()] if portal else [],
                                'notice': '' if portal else self.notice.toPlainText(), 'disposable': self.disposable.isChecked()})
        except ValueError as error:
            QMessageBox.warning(self, 'Configuração incompleta', str(error))
            return
        if self.policy or QMessageBox.question(
            self, 'Ativar quando o equipamento iniciar?',
            'A tela de login será substituída pelo aplicativo escolhido no próximo início do equipamento. '
            'Confirme que há uma conta de administrador disponível para manutenção.',
        ) == QMessageBox.StandardButton.Yes:
            self.apply({'action': 'enable', 'profile': profile})

    def disable_kiosk(self):
        if QMessageBox.question(self, 'Desativar o quiosque?',
                                'O equipamento voltará a exibir a tela de login quando iniciar.') == QMessageBox.StandardButton.Yes:
            self.apply({'action': 'disable'})

    def apply(self, request):
        self.command = Command('Configurar quiosque', ['/usr/bin/pkexec', str(Path(__file__).with_name('kiosk_policy.py')), 'apply'],
                               self, json.dumps(request, ensure_ascii=False).encode(),
                               success_message='Preferência salva para a próxima inicialização.')
        self.command.setModal(True)
        self.command.completed.connect(lambda code: self.refresh() if code == 0 else None)


if __name__ == '__main__':
    app = QApplication([])
    initialize()
    window = KioskSettings()
    window.show()
    raise SystemExit(app.exec())
