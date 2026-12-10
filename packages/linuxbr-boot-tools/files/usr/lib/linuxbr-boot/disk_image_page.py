"""Disk imaging and verified restoration for the recovery environment."""

from datetime import datetime, timezone
import json
from pathlib import Path
import re
import sys

from PyQt6.QtCore import QProcess, QSaveFile, QIODevice, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QHBoxLayout,
                             QInputDialog, QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QTabWidget,
                             QVBoxLayout, QWidget)


BACKEND = '/usr/lib/linuxbr-boot/disk_image.py'
REHEARSAL = '/usr/lib/linuxbr-boot/disk_rehearsal.py'


def caption(disk):
    identity = disk['serial'] or disk['wwn'] or 'Identidade indisponível'
    model = disk['model'] or 'Disco'
    return f"{disk['path']} · {model} · {identity} · {disk['size'] / 1024**3:.1f} GiB"


class Images(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Imagens de disco · Linux BR')
        self.setWindowIcon(QIcon.fromTheme('drive-harddisk'))
        self.resize(930, 620)
        self.process = None
        self.plan = None
        self.image = None
        self.pause_job = False
        self.output = bytearray()
        body = QVBoxLayout(self)
        self.tabs = QTabWidget()
        body.addWidget(self.tabs)
        self.capture_tab()
        self.restore_tab()
        self.rehearsal_tab()
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        body.addWidget(self.status)
        self.details = QPlainTextEdit(readOnly=True)
        self.details.setAccessibleName('Prévia e resultado das operações de disco')
        self.details.setMaximumBlockCount(1000)
        body.addWidget(self.details, 1)
        actions = QHBoxLayout()
        refresh = QPushButton('Atualizar discos', clicked=self.load_devices)
        self.refresh = refresh
        self.pause = QPushButton('Pausar leitura', clicked=self.pause_capture)
        self.close_button = QPushButton('Fechar', clicked=self.reject)
        actions.addWidget(refresh)
        actions.addWidget(self.pause)
        actions.addStretch()
        actions.addWidget(self.close_button)
        body.addLayout(actions)
        self.load_devices()

    def capture_tab(self):
        panel = QWidget()
        body = QVBoxLayout(panel)
        description = QLabel('Copie a origem inteira em modo somente leitura para uma pasta de outro volume. '
                             'Guarde a imagem e o mapa para continuar depois de uma interrupção.')
        description.setWordWrap(True)
        body.addWidget(description)
        form = QFormLayout()
        self.source = QComboBox()
        self.source.currentIndexChanged.connect(self.controls)
        form.addRow('Disco de origem', self.source)
        body.addLayout(form)
        self.retry = QCheckBox('Tentar novamente os setores com erro ao retomar')
        body.addWidget(self.retry)
        actions = QHBoxLayout()
        self.start_capture = QPushButton('Criar imagem…', clicked=lambda: self.capture(False))
        self.resume_capture = QPushButton('Retomar imagem…', clicked=lambda: self.capture(True))
        actions.addWidget(self.start_capture)
        actions.addWidget(self.resume_capture)
        actions.addStretch()
        body.addLayout(actions)
        self.tabs.addTab(panel, 'Copiar disco')

    def restore_tab(self):
        panel = QWidget()
        body = QVBoxLayout(panel)
        header = QLabel('Selecione a imagem completa e um disco novo com a mesma capacidade e o mesmo setor lógico. '
                        'A aplicação substitui o conteúdo do disco selecionado.')
        header.setWordWrap(True)
        body.addWidget(header)
        form = QFormLayout()
        self.image_path = QLabel('Nenhuma imagem selecionada')
        self.image_path.setTextFormat(Qt.TextFormat.PlainText)
        self.image_path.setWordWrap(True)
        self.pick_image = QPushButton('Escolher pasta…', clicked=self.choose_image)
        form.addRow(self.pick_image, self.image_path)
        self.target = QComboBox()
        self.target.currentIndexChanged.connect(self.invalidate)
        form.addRow('Disco novo de destino', self.target)
        body.addLayout(form)
        actions = QHBoxLayout()
        self.review = QPushButton('Revisar partições e destino', clicked=self.inspect_restore)
        self.apply = QPushButton('Restaurar disco…', clicked=self.restore_disk)
        actions.addWidget(self.review)
        actions.addWidget(self.apply)
        actions.addStretch()
        body.addLayout(actions)
        self.tabs.addTab(panel, 'Restaurar disco')

    def rehearsal_tab(self):
        panel = QWidget()
        body = QVBoxLayout(panel)
        guide = QLabel('Abra a imagem em uma VM sem rede. Confira se o sistema chega ao login e verifique os '
                       'serviços pelo console do convidado. Ao fechar a VM, registre o que observou.')
        guide.setWordWrap(True)
        body.addWidget(guide)
        form = QFormLayout()
        self.firmware = QComboBox()
        self.firmware.addItem('UEFI', 'uefi')
        self.firmware.addItem('BIOS', 'bios')
        self.controller = QComboBox()
        self.controller.addItem('SATA', 'sata')
        self.controller.addItem('VirtIO', 'virtio')
        self.services = QLineEdit()
        self.services.setPlaceholderText('display-manager.service, ssh.service')
        self.services.setMaxLength(1600)
        form.addRow('Firmware do ensaio', self.firmware)
        form.addRow('Controlador de disco', self.controller)
        form.addRow('Serviços a conferir, separados por vírgula', self.services)
        body.addLayout(form)
        self.start_rehearsal = QPushButton('Escolher imagem e abrir VM…', clicked=self.start_vm)
        body.addWidget(self.start_rehearsal, alignment=Qt.AlignmentFlag.AlignLeft)
        self.tabs.addTab(panel, 'Ensaiar em VM')

    def invalidate(self):
        self.plan = None
        if hasattr(self, 'details'):
            self.details.clear()
            self.controls()

    def controls(self):
        pending = self.process is not None
        self.tabs.setEnabled(not pending)
        self.refresh.setEnabled(not pending)
        self.close_button.setEnabled(not pending)
        self.pause.setEnabled(pending and self.pause_job)
        self.start_capture.setEnabled(not pending and bool(self.source.currentData()))
        self.resume_capture.setEnabled(not pending and bool(self.source.currentData()))
        self.review.setEnabled(not pending and bool(self.image and self.target.currentData()))
        self.apply.setEnabled(not pending and self.plan is not None)

    def launch(self, action, arguments, admin, structured, success=None, pause=False, backend=BACKEND):
        if self.process is not None:
            return
        self.details.clear()
        self.output.clear()
        self.status.setText('Aguarde a conferência e a operação solicitada.')
        process = QProcess(self)
        self.process = process
        self.pause_job = pause
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)

        def read():
            data = bytes(process.readAllStandardOutput())
            if structured:
                if len(self.output) <= 262144:
                    self.output.extend(data[:262144])
            else:
                self.details.appendPlainText(data.decode('utf-8', 'replace').replace('\r', '\n').strip())

        def finish(code):
            if self.process is not process:
                return
            read()
            self.process = None
            self.pause_job = False
            self.status.setText('Operação concluída.' if code == 0 else 'Operação não concluída. Confira os detalhes.')
            try:
                if code == 0 and success is not None:
                    success(json.loads(self.output) if structured else self.details.toPlainText())
                elif structured:
                    self.details.setPlainText(self.output.decode('utf-8', 'replace')[-3500:])
            except (ValueError, KeyError, TypeError) as error:
                self.status.setText('O resultado da ferramenta não pôde ser lido.')
                self.details.setPlainText(str(error))
            self.controls()
            process.deleteLater()

        process.readyReadStandardOutput.connect(read)
        process.finished.connect(lambda code, *_: finish(code))
        process.errorOccurred.connect(lambda error: finish(127) if error == QProcess.ProcessError.FailedToStart else None)
        prefix = ['/usr/bin/pkexec'] if admin else ['/usr/bin/python3']
        argv = [*prefix, backend, *([action] if action else []), *arguments]
        self.controls()
        process.start(argv[0], argv[1:])

    def load_devices(self):
        self.plan = None
        self.launch('devices', [], False, True, self.show_devices)

    def show_devices(self, devices):
        for field, writable in ((self.source, False), (self.target, True)):
            previous = field.currentData()
            field.clear()
            field.addItem('Selecione um disco', None)
            for device in devices:
                if (device['hardware'] and not device['busy'] and (not writable or not device['ro']) and
                        type(device['size']) is int and device['size'] > 0):
                    field.addItem(caption(device), device['path'])
            if previous and field.findData(previous) >= 0:
                field.setCurrentIndex(field.findData(previous))

    def choose_image(self):
        path = QFileDialog.getExistingDirectory(self, 'Escolher a pasta da imagem completa', '/media')
        if path:
            self.image = path
            self.image_path.setText(path)
            self.invalidate()

    def inspect_restore(self):
        self.invalidate()
        self.launch('review', ['--device', self.target.currentData(), '--folder', self.image], True, True, self.render_plan)

    def render_plan(self, plan):
        self.plan = plan
        table = plan['layout']
        lines = ['Origem da imagem', caption(plan['source']), '', 'Destino que será substituído', caption(plan['target']),
                 '', f"Tabela de partições a gravar · {table['label'].upper()} · {table['id'] or 'Sem ID'}"]
        for index, part in enumerate(table['parts'], 1):
            lines.append(f"{index} · Setor {part['start']} · {part['size']} setores · " +
                         (part.get('name') or part.get('type') or 'Partição'))
        self.details.setPlainText('\n'.join(lines))

    def restore_disk(self):
        if self.plan is None:
            return
        word = 'RESTAURAR ' + self.plan['target']['path']
        value, accepted = QInputDialog.getText(self, 'Confirmar substituição do disco',
                                               'Confira o disco e suas partições na prévia. Digite ' + word)
        if not accepted or value.strip() != word:
            return
        plan, self.plan = self.plan, None
        self.launch('restore', ['--device', plan['target']['path'], '--folder', self.image,
                                '--confirm', plan['confirmation']], True, False)

    def capture(self, resume):
        source = self.source.currentData()
        if not source:
            return
        if resume:
            folder = QFileDialog.getExistingDirectory(self, 'Escolher a pasta da imagem parcial', '/media')
        else:
            parent = QFileDialog.getExistingDirectory(self, 'Escolher um volume para guardar a imagem', '/media')
            if not parent:
                return
            name, accepted = QInputDialog.getText(self, 'Nova pasta de imagem', 'Nome da pasta', text='Imagem Linux BR')
            if not accepted or not re.fullmatch(r'[\w][\w .-]{0,110}', name.strip()):
                return
            folder = str(Path(parent) / name.strip())
        if not folder:
            return
        text = f'{self.source.currentText()}\n\nPasta da imagem · {folder}\n\nIniciar leitura da origem?'
        box = QMessageBox(QMessageBox.Icon.Question, 'Conferir origem', text,
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setDefaultButton(QMessageBox.StandardButton.Cancel)
        if box.exec() != QMessageBox.StandardButton.Yes:
            return
        options = ['--device', source, '--folder', folder, '--pipe-control']
        if resume and self.retry.isChecked():
            options.append('--retry-read')
        self.launch('resume' if resume else 'capture', options, True, False, pause=True)

    def start_vm(self):
        services = list(dict.fromkeys(item.strip() for item in self.services.text().split(',') if item.strip()))
        if len(services) > 12 or any(not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.@-]{0,110}\.service', unit)
                                     for unit in services):
            QMessageBox.warning(self, 'Ensaiar em VM', 'Informe no máximo doze nomes de serviço terminados em .service.')
            return
        path = QFileDialog.getExistingDirectory(self, 'Escolher imagem completa para o ensaio', '/media')
        if not path:
            return
        firmware = self.firmware.currentData()
        controller = self.controller.currentData()
        opened = datetime.now(timezone.utc).isoformat()

        def finished(output):
            match = re.search(r'SHA-256 da imagem · ([a-f0-9]{64})$', output, flags=re.M)
            if not match:
                return
            record = {'schema': 1, 'sha256': match[1], 'firmware': firmware, 'controller': controller,
                      'isolation': 'no-network', 'started': opened, 'finished': datetime.now(timezone.utc).isoformat(),
                      'source': 'observação local do operador'}
            self.record_vm_results(record, services)

        self.launch('', ['--folder', path, '--firmware', firmware, '--interface', controller], False,
                    False, finished, backend=REHEARSAL)

    def record_vm_results(self, record, services):
        dialog = QDialog(self)
        dialog.setWindowTitle('Registrar resultado do ensaio')
        body = QVBoxLayout(dialog)
        form = QFormLayout()
        body.addLayout(form)

        def state(options):
            field = QComboBox()
            for title, code in options:
                field.addItem(title, code)
            return field

        login = state([('Não conferido', 'unchecked'), ('Tela de login acessível', 'reached'),
                       ('Login realizado', 'signed_in'), ('Falha antes do login', 'failed')])
        form.addRow('Inicialização e login', login)
        fields = {}
        for name in services:
            field = state([('Não conferido', 'unchecked'), ('Respondeu', 'ready'), ('Falhou', 'failed')])
            form.addRow(name, field)
            fields[name] = field
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        body.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        path, _ = QFileDialog.getSaveFileName(self, 'Salvar resultado do ensaio',
                                              str(Path.home() / 'linuxbr-ensaio.json'), 'JSON (*.json)')
        if not path:
            return
        report = dict(record, login=login.currentData(), services={name: box.currentData() for name, box in fields.items()})
        document = QSaveFile(path)
        data = json.dumps(report, ensure_ascii=False, indent=2).encode('utf-8') + b'\n'
        if not document.open(QIODevice.OpenModeFlag.WriteOnly) or document.write(data) != len(data) or not document.commit():
            QMessageBox.warning(self, 'Ensaio em VM', 'Não foi possível salvar o relatório no local escolhido.')
        else:
            self.status.setText('Relatório do ensaio salvo.')

    def pause_capture(self):
        if self.process is not None and self.pause_job:
            self.process.write(b'pause\n')
            self.pause_job = False
            self.pause.setEnabled(False)
            self.status.setText('Salvando a imagem parcial e o mapa de retomada…')

    def reject(self):
        if self.process is None:
            super().reject()

    def closeEvent(self, event):
        if self.process is not None:
            event.ignore()
            return
        super().closeEvent(event)


if __name__ == '__main__':
    app = QApplication(sys.argv)
    window = Images()
    window.show()
    sys.exit(app.exec())
