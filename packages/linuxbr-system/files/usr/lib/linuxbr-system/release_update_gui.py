"""Progresso nativo da atualiza\u00e7\u00e3o completa do sistema."""
from pathlib import Path
from PyQt6.QtCore import QProcess, QTimer
from PyQt6.QtWidgets import QDialog, QVBoxLayout, QLabel, QPlainTextEdit, QProgressBar, QPushButton

class ReleaseUpdateDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Atualizar o Linux BR')
        self.resize(720, 280)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(12)
        self.message = QLabel('Verificando a vers\u00e3o completa do Linux BR...')
        self.message.setWordWrap(True)
        layout.addWidget(self.message)
        note = QLabel('O sistema verifica a assinatura, protege a recupera\u00e7\u00e3o e instala os componentes juntos. O computador n\u00e3o ser\u00e1 reiniciado automaticamente.')
        note.setWordWrap(True)
        layout.addWidget(note)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        layout.addWidget(self.progress)
        self.output = QPlainTextEdit()
        self.output.setReadOnly(True)
        self.output.setAccessibleName('Detalhes da atualiza\u00e7\u00e3o')
        self.details_button = QPushButton('Mostrar detalhes')
        self.details_button.setCheckable(True)
        self.details_button.toggled.connect(self.toggle_details)
        layout.addWidget(self.details_button)
        self.output.setVisible(False)
        layout.addWidget(self.output, 1)
        self.close_button = QPushButton('Fechar')
        self.close_button.setEnabled(False)
        self.close_button.clicked.connect(self.accept)
        layout.addWidget(self.close_button)
        self.process = QProcess(self)
        self.process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self.process.readyReadStandardOutput.connect(self.read_output)
        self.process.finished.connect(self.finished_update)
        self.process.errorOccurred.connect(self.process_error)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.read_log)
        log = Path("/var/lib/linuxbr/release-update/installation.log")
        self.log_offset = log.stat().st_size if log.is_file() else 0
        self.timer.start(1000)
        QTimer.singleShot(0, lambda: self.process.start('/usr/bin/pkexec', ['/usr/bin/linuxbr-release-update', 'apply']))

    def toggle_details(self, shown):
        self.output.setVisible(shown)
        self.details_button.setText('Ocultar detalhes' if shown else 'Mostrar detalhes')
        self.resize(self.width(), 480 if shown else 280)

    def read_output(self):
        self.output.appendPlainText(bytes(self.process.readAllStandardOutput()).decode('utf-8', errors='replace'))

    def read_log(self):
        path = Path('/var/lib/linuxbr/release-update/installation.log')
        try:
            with path.open() as stream:
                stream.seek(self.log_offset)
                text = stream.read()
                self.log_offset = stream.tell()
            if text:
                self.output.appendPlainText(text)
        except OSError:
            pass

    def process_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.finished_update(1)

    def finished_update(self, code, *_):
        self.timer.stop()
        self.read_log()
        self.progress.setRange(0, 1)
        self.progress.setValue(1 if code == 0 else 0)
        self.message.setText('Verifica\u00e7\u00e3o conclu\u00edda. A edi\u00e7\u00e3o completa est\u00e1 atualizada.' if code == 0 else 'A atualiza\u00e7\u00e3o nao foi conclu\u00edda. Consulte os detalhes abaixo e tente novamente.')
        if code != 0:
            self.details_button.setChecked(True)
        self.close_button.setEnabled(True)

    def reject(self):
        if self.process.state() == QProcess.ProcessState.NotRunning:
            super().reject()

    def closeEvent(self, event):
        if self.process.state() != QProcess.ProcessState.NotRunning:
            event.ignore()
        else:
            super().closeEvent(event)

from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QWidget, QCheckBox, QHBoxLayout, QMessageBox
import json

class ReleaseUpdatePage(QWidget):
    def __init__(self, window):
        super().__init__()
        self.window = window
        layout = QVBoxLayout(self)
        layout.setContentsMargins(28, 24, 28, 24)
        layout.setSpacing(16)
        title = QLabel('Atualiza\u00e7\u00f5es do Linux BR')
        title.setStyleSheet('font-size:26px;font-weight:600')
        layout.addWidget(title)
        self.version = QLabel()
        self.version.setWordWrap(True)
        layout.addWidget(self.version)
        self.status = QLabel()
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.update_button = QPushButton(QIcon.fromTheme('system-software-update'), 'Verificar e atualizar')
        self.update_button.setMinimumHeight(40)
        self.update_button.clicked.connect(self.update_release)
        layout.addWidget(self.update_button)
        self.automatic = QCheckBox('Instalar novas vers\u00f5es automaticamente')
        layout.addWidget(self.automatic)
        cadence = QLabel('Verifica\u00e7\u00e3o a cada 6 horas, respeitando as condi\u00e7\u00f5es de energia, rede e espa\u00e7o. O computador n\u00e3o reinicia automaticamente.')
        cadence.setWordWrap(True)
        layout.addWidget(cadence)
        self.recovery = QLabel()
        self.recovery.setWordWrap(True)
        layout.addWidget(self.recovery)
        links = QHBoxLayout()
        apps = QPushButton(QIcon.fromTheme('applications-other'), 'Atualiza\u00e7\u00f5es dos aplicativos')
        apps.clicked.connect(lambda: QProcess.startDetached('/usr/bin/linuxbr-store', ['--updates']))
        links.addWidget(apps)
        protection = QPushButton(QIcon.fromTheme('document-revert'), 'Prote\u00e7\u00e3o e recupera\u00e7\u00e3o')
        protection.clicked.connect(lambda: window.navigate('update-recovery'))
        links.addWidget(protection)
        layout.addLayout(links)
        layout.addStretch()
        self.config_process = QProcess(self)
        self.config_process.finished.connect(self.configured)
        self.config_process.errorOccurred.connect(self.config_error)
        self.refresh()
        self.automatic.toggled.connect(self.change_automatic)

    @staticmethod
    def read(path):
        try:
            return json.loads(Path(path).read_text())
        except (OSError, ValueError):
            return {}

    def refresh(self):
        release = self.read('/usr/share/linuxbr/release-info.json')
        current = release.get('display_version', release.get('version', ''))
        self.version.setText('Vers\u00e3o instalada: ' + current)
        state = self.read('/var/lib/linuxbr/release-update/status.json')
        messages = {'updated':'O Linux BR est\u00e1 atualizado.', 'completed':'A atualiza\u00e7\u00e3o completa foi conclu\u00edda.', 'installing':'A atualiza\u00e7\u00e3o est\u00e1 em andamento.', 'available':'Nova vers\u00e3o dispon\u00edvel: ' + state.get('target',''), 'failed':'A \u00faltima verifica\u00e7\u00e3o n\u00e3o foi conclu\u00edda. Use Verificar e atualizar para consultar os detalhes.'}
        self.status.setText(messages.get(state.get('status'), 'Verifique se h\u00e1 uma nova vers\u00e3o dispon\u00edvel.'))
        policy = self.read('/etc/linuxbr/release-updates.json')
        if policy.get('automatic') is False and policy.get('paused_after_recovery'):
            self.status.setText('Atualiza\u00e7\u00f5es autom\u00e1ticas pausadas ap\u00f3s a recupera\u00e7\u00e3o. Revise a vers\u00e3o antes de retom\u00e1-las.')
        self.automatic.blockSignals(True)
        self.automatic.setChecked(self.read('/etc/linuxbr/release-updates.json').get('automatic') is True)
        self.automatic.blockSignals(False)
        saved = self.read('/var/lib/linuxbr/release-update/last-installation.json')
        self.recovery.setText('Ponto de recupera\u00e7\u00e3o preservado antes da \u00faltima atualiza\u00e7\u00e3o.' if saved.get('recovery') else 'Um ponto de recupera\u00e7\u00e3o ser\u00e1 preparado antes de atualizar.')

    def update_release(self):
        dialog = ReleaseUpdateDialog(self)
        dialog.exec()
        self.refresh()

    def change_automatic(self, enabled):
        self.automatic.setEnabled(False)
        self.update_button.setEnabled(False)
        action = 'enable-automatic' if enabled else 'disable-automatic'
        self.config_process.start('/usr/bin/pkexec', ['/usr/bin/linuxbr-release-update', action])

    def configured(self, code, *_):
        self.automatic.setEnabled(True)
        self.update_button.setEnabled(True)
        self.refresh()
        if code:
            QMessageBox.warning(self, 'Atualiza\u00e7\u00f5es autom\u00e1ticas', 'A altera\u00e7\u00e3o n\u00e3o foi aplicada. Confirme a autentica\u00e7\u00e3o administrativa e tente novamente.')

    def config_error(self, error):
        if error == QProcess.ProcessError.FailedToStart:
            self.configured(1)
