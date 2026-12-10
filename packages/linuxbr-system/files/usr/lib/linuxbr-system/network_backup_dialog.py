"""Desktop entry point for versioned backups on another computer."""

from datetime import datetime, timezone
from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QInputDialog, QLabel,
    QLineEdit, QMessageBox, QPushButton, QSpinBox, QVBoxLayout,
)

from desktop_jobs import Command
from backup_validation import CONFIG, GOALS, RESULT, goals, load, observed_date, progress_to_goals, write
from network_backup import absolute_path, command, password_input, repository, restore_args


class NetworkBackupDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Backup em outro computador')
        self.setMinimumWidth(520)
        body = QVBoxLayout(self)
        help_text = QLabel(
            'Escolha um computador com SFTP e uma pasta dedicada a este backup. '
            'O acesso requer uma chave SSH autorizada e um servidor já reconhecido nesta conta. '
            'Guarde a senha do backup para recuperar seus arquivos.'
        )
        help_text.setWordWrap(True)
        body.addWidget(help_text)
        form = QFormLayout()
        body.addLayout(form)
        self.host = QLineEdit()
        self.user = QLineEdit()
        self.port = QSpinBox()
        self.port.setRange(1, 65535)
        self.port.setValue(22)
        self.directory = QLineEdit()
        self.directory.setPlaceholderText('/home/usuario/backup')
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow('Computador', self.host)
        form.addRow('Usuário SSH', self.user)
        form.addRow('Porta SSH', self.port)
        form.addRow('Pasta remota', self.directory)
        form.addRow('Senha do backup', self.password)
        for title, action in (
            ('Criar repositório nesta pasta…', self.initialize),
            ('Fazer backup de arquivos…', self.backup),
            ('Listar versões disponíveis', self.versions),
            ('Restaurar arquivo, pasta ou versão…', self.restore),
            ('Verificar integridade agora…', self.verify),
            ('Agendar verificação semanal…', self.schedule),
        ):
            button = QPushButton(title)
            button.setAutoDefault(False)
            button.clicked.connect(lambda _, callback=action: self.run(callback))
            body.addWidget(button, alignment=Qt.AlignmentFlag.AlignLeft)
        self.verification_status = QLabel()
        self.verification_status.setTextFormat(Qt.TextFormat.PlainText)
        self.verification_status.setWordWrap(True)
        body.addWidget(self.verification_status)
        edit_goals = QPushButton('Metas de recuperação deste computador…')
        edit_goals.setAutoDefault(False)
        edit_goals.clicked.connect(self.configure_goals)
        body.addWidget(edit_goals, alignment=Qt.AlignmentFlag.AlignLeft)
        cancel_schedule = QPushButton('Desativar verificação semanal')
        cancel_schedule.clicked.connect(self.cancel_schedule)
        body.addWidget(cancel_schedule, alignment=Qt.AlignmentFlag.AlignLeft)
        self.cancel_button = cancel_schedule
        self.refresh_verification()
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        body.addWidget(close)

    def run(self, action):
        try:
            repo = repository(self.host.text(), self.user.text(), self.port.value(), self.directory.text())
            secret = password_input(self.password.text())
            action(repo, secret)
        except (OSError, UnicodeError, ValueError) as error:
            box = QMessageBox(QMessageBox.Icon.Warning, self.windowTitle(), str(error),
                              QMessageBox.StandardButton.Ok, self)
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.exec()

    def start(self, title, repo, secret, *args, **kwargs):
        self.password.clear()
        job = Command(title, command(repo, *args), self, input_data=secret, **kwargs)
        job.setWindowModality(Qt.WindowModality.WindowModal)
        return job

    def refresh_verification(self):
        configuration = load(CONFIG)
        self.cancel_button.setEnabled(bool(configuration))
        result = load(RESULT)
        lines = ['Verificação semanal configurada para esta conta.' if configuration else
                 'Verificação semanal desativada.']
        try:
            checked = datetime.fromisoformat(result['checked_at']).astimezone().strftime('%d/%m/%Y %H:%M')
            state = ('senha indisponível no cofre' if result.get('credential_unavailable') else
                     'índices e amostra conferidos, arquivo recuperado' if result.get('file') else
                     'arquivo de teste indisponível' if result.get('index_and_sample') else
                     'falha nos índices ou na amostra')
            lines.append(f'Última verificação em {checked} · {state}')
            if result.get('recovered_at'):
                recovered = datetime.fromisoformat(result['recovered_at']).astimezone().strftime('%d/%m/%Y %H:%M')
                lines.append(f'Última recuperação de teste em {recovered}')
        except (KeyError, TypeError, ValueError):
            pass
        expected = goals(load(GOALS))
        progress = progress_to_goals(result, expected, datetime.now(timezone.utc))
        try:
            copy = observed_date(result.get('snapshot_time')).astimezone().strftime('%d/%m/%Y %H:%M')
            lines.append(f'Última cópia com recuperação de teste bem-sucedida em {copy}')
        except (TypeError, ValueError):
            pass
        seconds = result.get('restore_seconds')
        if type(seconds) in (int, float) and 0 <= seconds < float('inf'):
            lines.append(f'Duração da recuperação de um arquivo · {seconds:.1f} s')
        for name, key, unit, caption in (
                ('rpo', 'rpo_hours', 'h', 'Intervalo máximo desde a cópia válida (RPO)'),
                ('rto', 'rto_minutes', 'min', 'Tempo máximo para recuperar o arquivo de teste (RTO)')):
            if key in expected:
                evaluation = 'aguarda teste' if name not in progress else 'dentro da meta' if progress[name] else 'acima da meta'
                lines.append(f'{caption} · {expected[key]} {unit} · {evaluation}')
        self.verification_status.setText('\n'.join(lines))

    def configure_goals(self):
        current = goals(load(GOALS))
        dialog = QDialog(self)
        dialog.setWindowTitle('Metas de recuperação deste computador')
        body = QVBoxLayout(dialog)
        note = QLabel('As metas acompanham o último teste de backup desta conta neste computador. '
                      'O tempo de recuperação mede o arquivo de teste.')
        note.setWordWrap(True)
        body.addWidget(note)
        form = QFormLayout()
        body.addLayout(form)
        rpo = QSpinBox()
        rto = QSpinBox()
        for field, limit, key, unit in ((rpo, 8760, 'rpo_hours', ' h'),
                                         (rto, 10080, 'rto_minutes', ' min')):
            field.setRange(0, limit)
            field.setSpecialValueText('Sem meta')
            field.setSuffix(unit)
            field.setValue(current.get(key, 0))
        form.addRow('Intervalo máximo desde a cópia válida (RPO)', rpo)
        form.addRow('Tempo máximo para recuperar o arquivo (RTO)', rto)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        body.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            write(GOALS, goals({'rpo_hours': rpo.value(), 'rto_minutes': rto.value()}))
        except OSError as error:
            QMessageBox.warning(self, dialog.windowTitle(), str(error))
            return
        self.refresh_verification()

    def verification(self, secret, action, title):
        source, accepted = QInputDialog.getText(
            self, title, 'Caminho absoluto de um arquivo pequeno presente na cópia mais recente.'
        )
        if not accepted:
            return
        path = absolute_path(source)
        self.password.clear()
        job = Command(title, ['/usr/bin/python3', '/usr/lib/linuxbr-system/backup_validation.py',
                              action, '--host', self.host.text(), '--user', self.user.text(),
                              '--port', str(self.port.value()), '--directory', self.directory.text(),
                              '--source', path], self, input_data=secret)
        job.setWindowModality(Qt.WindowModality.WindowModal)
        job.completed.connect(lambda _: self.refresh_verification())

    def verify(self, repo, secret):
        self.verification(secret, 'check', 'Verificar integridade do backup')

    def schedule(self, repo, secret):
        if QMessageBox.question(
                self, 'Agendar verificação semanal',
                'A senha do backup será guardada no cofre desta conta. A verificação usa a sessão desta conta '
                'e precisa que o cofre e o acesso SSH estejam disponíveis.'
        ) == QMessageBox.StandardButton.Yes:
            self.verification(secret, 'enable', 'Agendar verificação semanal')

    def cancel_schedule(self):
        job = Command('Desativar verificação semanal',
                      ['/usr/bin/python3', '/usr/lib/linuxbr-system/backup_validation.py', 'disable'], self)
        job.setWindowModality(Qt.WindowModality.WindowModal)
        job.completed.connect(lambda _: self.refresh_verification())

    def initialize(self, repo, secret):
        repeated, accepted = QInputDialog.getText(
            self, 'Criar repositório', 'Repita a senha do novo backup', QLineEdit.EchoMode.Password
        )
        if accepted:
            if password_input(repeated) != secret:
                raise ValueError('As senhas digitadas são diferentes.')
            self.start('Criar repositório', repo, secret, 'init')

    def backup(self, repo, secret):
        options = ['Pasta', 'Arquivo']
        kind, accepted = QInputDialog.getItem(
            self, 'Fazer backup', 'O que deseja copiar?', options, editable=False
        )
        if not accepted:
            return
        if kind == options[0]:
            source = QFileDialog.getExistingDirectory(self, 'Escolher pasta', str(Path.home()))
        else:
            source, _ = QFileDialog.getOpenFileName(self, 'Escolher arquivo', str(Path.home()))
        if source:
            self.start('Fazer backup', repo, secret, 'backup', '--', absolute_path(source))

    def versions(self, repo, secret):
        self.start('Versões disponíveis', repo, secret, 'snapshots')

    def restore(self, repo, secret):
        snapshot, accepted = QInputDialog.getText(
            self, 'Restaurar backup', 'Identificador exibido em Versões disponíveis ou latest', text='latest'
        )
        if not accepted:
            return
        source, accepted = QInputDialog.getText(
            self, 'Restaurar backup',
            'Caminho original completo do arquivo ou da pasta. Deixe vazio para recuperar a versão inteira.'
        )
        if not accepted:
            return
        directory = QFileDialog.getExistingDirectory(self, 'Escolher onde criar a pasta restaurada', str(Path.home()))
        if not directory:
            return
        args, target = restore_args(snapshot.strip(), source, directory)
        job = self.start('Restaurar backup', repo, secret, *args)

        def report(code):
            if code:
                job.output.appendPlainText(f'Local da tentativa de restauração\n{target}')
                return
            if not any(Path(target).iterdir()):
                job.status.setText('Nenhum arquivo encontrado para a seleção informada.')
                return
            job.output.appendPlainText(f'Arquivos restaurados em\n{target}')

        job.completed.connect(report)
