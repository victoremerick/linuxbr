"""Backup, updates and recovery entry points using native desktop services."""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

from PyQt6.QtCore import QProcess, QTimer, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QApplication, QCheckBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QInputDialog, QLabel, QLineEdit, QMainWindow, QMessageBox, QPlainTextEdit,
    QPushButton, QScrollArea, QSpinBox, QTabWidget, QVBoxLayout, QWidget)
from visual_style import BUTTONS


def plain(text):
    label = QLabel(text); label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def launch(parent, argv):
    if shutil.which(argv[0]) and QProcess.startDetached(argv[0], argv[1:])[0]:
        return
    box = QMessageBox(parent); box.setWindowTitle('Ferramenta indisponível')
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setText('Não foi possível abrir esta ferramenta. Confira a instalação pela Loja Linux BR.')
    box.setIcon(QMessageBox.Icon.Warning); box.exec()


class RecoveryPage(QWidget):
    def __init__(self, section='backup'):
        super().__init__()
        body = QVBoxLayout(self); body.setContentsMargins(28,24,28,24); body.setSpacing(16)
        title = plain('Backup e recuperação'); title.setStyleSheet('font-size:26px;font-weight:600')
        body.addWidget(title)
        body.addWidget(plain('Proteja seus arquivos, mantenha o computador atualizado e encontre ajuda.'))
        advanced=QPushButton(QIcon.fromTheme('tools-wizard'),'Abrir opções avançadas de recuperação…')
        advanced.clicked.connect(lambda:launch(self,['linuxbr-recovery-options']));body.addWidget(advanced)
        self.tabs = QTabWidget(); body.addWidget(self.tabs,1)
        self.update_process = None
        self.backup_page(); self.updates_page(); self.help_page(); self.system_page()
        self.tabs.setCurrentIndex({'backup':0,'updates':1,'help':2,'system':3}.get(section,0))

    def page(self, title):
        scroll=QScrollArea();scroll.setWidgetResizable(True);scroll.setFrameShape(QFrame.Shape.NoFrame)
        page = QWidget(); layout = QVBoxLayout(page); layout.setContentsMargins(20,20,20,20)
        scroll.setWidget(page);layout.setSpacing(14);self.tabs.addTab(scroll,title)
        return layout

    def button(self, body, title, argv=None, callback=None):
        button = QPushButton(title)
        icons = {'Configurar cópias de segurança…':'preferences-system-backup',
                 'Backup em outro computador…':'folder-remote',
                 'Conferir último backup, destino e espaço':'security-high',
                 'Conferir condições antes de atualizar':'system-software-update',
                 'Política de energia, rede e espaço…':'preferences-system-power-management',
                 'Atualizar com um lote assinado em mídia removível…':'drive-removable-media-usb',
                 'Cadastrar este computador na organização…':'network-workgroup',
                 'Atualizar chave pública do repositório…':'dialog-password',
                 'Explorar e restaurar uma cópia com versões…':'document-revert',
                 'Abrir arquivos de uma cópia simples…':'document-open-folder',
                 'Ver discos e espaço disponível':'drive-harddisk',
                 'Ver atualizações do sistema e dos aplicativos':'system-software-update',
                 'Gerenciar programas instalados':'view-list-details',
                 'Abrir Loja Linux BR':'system-software-install',
                 'Conferir rede e conexão':'network-wireless',
                 'Abrir Este computador':'computer',
                 'Consultar discos e partições':'partitionmanager',
                 'Imagens de disco e ensaio em VM…':'drive-harddisk',
                 'Abrir guia de recuperação':'help-browser',
                 'Salvar informações para suporte…':'document-save',
                 'Abrir instalador do Linux BR':'system-software-install',
                 'Configurar e gerenciar pontos de restauração…':'preferences-system-backup',
                 'Recuperar atualização…':'edit-undo',
                 'Revisar resultado da atualização gerenciada…':'document-preview',
                 'Gerar diagnóstico…':'document-export',
                 'Exportar componentes instalados (SBOM)…':'view-list-details',
                 'Consultar linha do tempo…':'view-calendar-timeline',
                 'Reparar preferências da área de trabalho…':'preferences-desktop',
                 'Preparar mídia de recuperação…':'drive-removable-media-usb',
                 'Histórico de compartilhamento…':'document-open-recent',
                 'Consultar pedido de diagnóstico da TI…':'network-server',
                 'Atualizar informações':'view-refresh',
                 'Pontos de restauração do sistema':'preferences-system-backup',
                 'Ler novidades desta versão':'help-about'}
        button.setIcon(QIcon.fromTheme(icons.get(title,'help-hint')))
        button.clicked.connect(callback if callback else lambda:launch(self,argv))
        body.addWidget(button,0,Qt.AlignmentFlag.AlignLeft)
        return button

    def backup_page(self):
        body = self.page('Meus arquivos')
        body.addWidget(plain('1. Conecte um disco externo com espaço suficiente.\n'
                            '2. Escolha as pastas e o destino em Configurar cópias de segurança.\n'
                            '3. Prefira cópia com versões para recuperar arquivos alterados ou apagados.'))
        self.button(body,'Configurar cópias de segurança…',['kcmshell6','kcm_kup'])
        body.addWidget(plain('O plano de backup permite escolher o intervalo e acompanhar a execução. '
                            'A sincronização simples acompanha as exclusões da origem e não guarda versões antigas.'))
        self.button(body,'Explorar e restaurar uma cópia com versões…',callback=self.restore_versions)
        self.button(body,'Abrir arquivos de uma cópia simples…',callback=self.browse_copy)
        self.button(body,'Backup em outro computador…',callback=self.network_backup)
        body.addWidget(plain('Ao restaurar, escolha primeiro outra pasta para conferir os arquivos. '
                            'Cópias dos dados pessoais podem incluir contas salvas, perfis web e programas Wine. '
                            'Feche esses aplicativos antes de copiar seus perfis e guarde o disco em local protegido.'))
        self.backup_status = plain(''); body.addWidget(self.backup_status)
        self.button(body,'Conferir último backup, destino e espaço',['linuxbr-maintenance','--section','protection'])
        self.button(body,'Ver discos e espaço disponível',['linuxbr-system','--page','Armazenamento'])
        body.addStretch()

    def network_backup(self):
        if not Path('/usr/bin/restic').is_file():
            if QMessageBox.question(
                self, 'Backup em outro computador',
                'Ative Backup em outro computador em Recursos Opcionais. Abrir Recursos Opcionais?'
            ) == QMessageBox.StandardButton.Yes:
                launch(self, ['linuxbr-system', '--page', 'optional-features'])
            return
        from network_backup_dialog import NetworkBackupDialog
        NetworkBackupDialog(self).exec()

    def updates_page(self):
        body = self.page('Atualizações')
        self.update_status = plain('Consultando a versão e as fontes locais de atualização…')
        body.addWidget(self.update_status)
        self.button(body,'Verificar e atualizar o Linux BR',callback=self.update_complete_release)
        self.button(body,'Atualizar informações',callback=self.refresh_update_status)
        self.button(body,'Conferir condições antes de atualizar',['linuxbr-maintenance','--section','protection'])
        self.conditions_button = self.button(body, 'Política de energia, rede e espaço…', callback=self.load_conditions)
        self.offline_update_button = self.button(body, 'Atualizar com um lote assinado em mídia removível…',
                                                  callback=self.open_offline_update)
        self.apt_key_button = self.button(body, 'Atualizar chave pública do repositório…', callback=self.apt_key_transition)
        if Path('/etc/linuxbr/update-waves.json').is_file():
            self.wave_button = self.button(body, 'Revisar resultado da atualização gerenciada…',
                                           callback=self.review_wave)
        else:
            self.enrollment_button = self.button(body, 'Cadastrar este computador na organização…',
                                                 callback=self.enroll_device)
        self.button(body,'Ler novidades desta versão',['xdg-open','/usr/share/doc/linuxbr-system/README.md'])
        self.button(body,'Pontos de restauração do sistema',callback=lambda:self.tabs.setCurrentIndex(3))
        body.addWidget(plain('O Linux BR verifica novas vers\u00f5es periodicamente e atualiza a edi\u00e7\u00e3o completa. Mantenha uma c\u00f3pia recente dos seus documentos.'))
        self.button(body,'Ver atualizações do sistema e dos aplicativos',['linuxbr-store','--updates'])
        self.button(body,'Gerenciar programas instalados',['linuxbr-store','--installed'])
        self.button(body,'Abrir Loja Linux BR',['linuxbr-store'])
        body.addWidget(plain('Atualizações de firmware aparecem no Discover quando o equipamento é compatível. '
                            'Siga as instruções do fabricante e mantenha a alimentação conectada.'))
        body.addWidget(plain('As atualizações vêm das fontes configuradas no computador. '
                            'Esta tela não troca a versão principal do sistema nem adiciona repositórios automaticamente.'))
        self.button(body,'Conferir rede e conexão',['linuxbr-system','--page','Rede'])
        body.addStretch()
        QTimer.singleShot(0,self.refresh_update_status)

    def update_complete_release(self):
        from release_update_gui import ReleaseUpdateDialog
        dialog = ReleaseUpdateDialog(self)
        dialog.exec()
        self.refresh_update_status()

    def load_conditions(self):
        from desktop_jobs import Query
        from snapshot_service import condition_status

        self.conditions_button.setEnabled(False)
        task = self.conditions_query = Query(condition_status, self)
        task.result.connect(self.edit_conditions)
        task.failed.connect(lambda error: QMessageBox.warning(self, 'Condições para atualizar', error))
        task.finished.connect(lambda: self.conditions_button.setEnabled(True))
        task.finished.connect(task.deleteLater)
        task.start()

    def enroll_device(self):
        from desktop_jobs import Command

        dialogue = QDialog(self)
        dialogue.setWindowTitle('Cadastrar este computador na organização')
        dialogue.setMinimumWidth(490)
        layout = QVBoxLayout(dialogue)
        layout.addWidget(plain('Confirme com a TI o endereço do serviço e a chave pública de gestão instalada. '
                               'Use o código destinado a este equipamento.'))
        form = QFormLayout()
        layout.addLayout(form)
        organization = QLineEdit()
        endpoint = QLineEdit()
        endpoint.setPlaceholderText('https://ondas.exemplo.interno')
        code = QLineEdit()
        code.setEchoMode(QLineEdit.EchoMode.Password)
        local_ca = QCheckBox('Usar o certificado de autoridade instalado pela TI')
        form.addRow('Organização', organization)
        form.addRow('Endereço HTTPS', endpoint)
        form.addRow('Código de uso único', code)
        form.addRow(local_ca)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        apply = buttons.button(QDialogButtonBox.StandardButton.Ok)
        apply.setText('Cadastrar…')
        apply.setEnabled(False)

        def validate():
            apply.setEnabled(all(widget.text().strip() for widget in (organization, endpoint, code)))

        for widget in (organization, endpoint, code):
            widget.textChanged.connect(validate)
        buttons.accepted.connect(dialogue.accept)
        buttons.rejected.connect(dialogue.reject)
        layout.addWidget(buttons)
        if dialogue.exec() != QDialog.DialogCode.Accepted:
            return
        arguments = ['/usr/bin/pkexec', '/usr/lib/linuxbr-system/organization_enrollment.py',
                     organization.text().strip(), endpoint.text().strip(), '--read-code-stdin']
        if local_ca.isChecked():
            arguments.append('--local-ca')
        secret = (code.text().strip() + '\n').encode('utf-8')
        code.clear()
        job = Command('Cadastrar computador na organização', arguments, self, input_data=secret)
        job.completed.connect(lambda status: self.enrollment_button.setEnabled(status != 0))
        self.enrollment_button.setEnabled(False)

    def apt_key_transition(self):
        from desktop_jobs import Command, Query

        artifact, _ = QFileDialog.getOpenFileName(self, 'Escolher transição assinada da chave APT', '',
                                                  'Transição OpenPGP (*.gpg);;Todos os arquivos (*)')
        if not artifact:
            return
        helper = '/usr/lib/linuxbr-system/apt_key_rotation.py'

        def check():
            result = subprocess.run(['/usr/bin/python3', helper, 'preview', artifact], text=True,
                                    timeout=75, capture_output=True, check=False)
            if result.returncode:
                raise ValueError(result.stderr.strip() or 'A transição de chave não pôde ser conferida.')
            return json.loads(result.stdout)

        def show(report):
            action = ('Instalar a chave nova junto da atual' if report['action'] == 'prepare' else
                      'Retirar a chave anterior e manter a nova')
            lines = [action, 'Chave anterior · ' + report['old'], 'Chave nova · ' + report['new'],
                     'Validade da anterior · ' + (report['old_expires'] or 'Não informada'),
                     'Validade da nova · ' + (report['new_expires'] or 'Sem data de expiração')]
            box = QMessageBox(QMessageBox.Icon.Question, 'Conferir transição de chave APT', '\n'.join(lines),
                              QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel, self)
            box.setTextFormat(Qt.TextFormat.PlainText)
            box.setDefaultButton(QMessageBox.StandardButton.Cancel)
            if box.exec() == QMessageBox.StandardButton.Yes:
                Command('Atualizar chave pública APT', ['/usr/bin/pkexec', helper, 'apply', artifact,
                        '--confirm', report['confirm']], self)

        self.apt_key_button.setEnabled(False)
        task = self.apt_key_query = Query(check, self)
        task.result.connect(show)
        task.failed.connect(lambda error: QMessageBox.warning(self, 'Transição de chave APT', error))
        task.finished.connect(lambda: self.apt_key_button.setEnabled(True))
        task.finished.connect(task.deleteLater)
        task.start()

    def open_offline_update(self):
        from desktop_jobs import Command, Query

        helper = '/usr/lib/linuxbr-system/offline_update.py'
        media = QFileDialog.getExistingDirectory(self, 'Escolher pasta do lote assinado', '/media')
        if not media:
            return

        def review():
            checked = subprocess.run(['/usr/bin/python3', helper, 'preview', media], text=True,
                                     timeout=900, capture_output=True, check=False)
            if checked.returncode:
                raise ValueError(checked.stderr.strip() or 'O lote assinado não pôde ser conferido.')
            return json.loads(checked.stdout)

        def display(plan):
            revision = plan['revision']
            if not plan['packages']:
                QMessageBox.information(self, 'Atualização por mídia removível',
                                        'Os pacotes da revisão já estão presentes.')
                return
            dialog = QDialog(self)
            dialog.setWindowTitle('Revisar atualização por mídia removível')
            dialog.resize(610, 410)
            body = QVBoxLayout(dialog)
            body.addWidget(plain(f"Revisão {revision} · {plan['edition']} · {plan['architecture']}"))
            body.addWidget(plain('Assinatura, edição, arquitetura e dependências conferidas. '
                                 'Mantenha a mídia conectada até a conclusão.'))
            packages = QPlainTextEdit('\n'.join(f'{name} · {version} · {arch}'
                                               for name, arch, version in plan['packages']))
            packages.setReadOnly(True)
            packages.setAccessibleName('Pacotes que o APT irá instalar pela mídia')
            body.addWidget(packages, 1)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
            apply = buttons.addButton('Aplicar revisão…', QDialogButtonBox.ButtonRole.AcceptRole)
            apply.setAutoDefault(False)
            buttons.accepted.connect(dialog.accept)
            buttons.rejected.connect(dialog.reject)
            body.addWidget(buttons)
            if dialog.exec() == QDialog.DialogCode.Accepted:
                Command('Aplicar atualização por mídia removível', ['/usr/bin/pkexec', helper, 'apply',
                        media, '--confirm', plan['confirmation']], self)

        self.offline_update_button.setEnabled(False)
        task = self.offline_update_query = Query(review, self)
        task.result.connect(display)
        task.failed.connect(lambda error: QMessageBox.warning(self, 'Atualização por mídia removível', error))
        task.finished.connect(lambda: self.offline_update_button.setEnabled(True))
        task.finished.connect(task.deleteLater)
        task.start()

    def edit_conditions(self, data):
        from desktop_jobs import Command

        dialog = QDialog(self)
        dialog.setWindowTitle('Condições para atualizar')
        dialog.setMinimumWidth(480)
        body = QVBoxLayout(dialog)
        reasons = data['reasons']
        body.addWidget(plain('Atualização adiada nas condições atuais.\n' + '\n'.join(reasons) if reasons else
                             'As condições configuradas permitem atualizar neste momento.'))
        policy = data['policy']
        form = QFormLayout()
        body.addLayout(form)
        ac = QCheckBox('Exigir alimentação externa quando há bateria')
        ac.setChecked(policy['ac_required'])
        form.addRow(ac)
        metered = QCheckBox('Adiar em conexão tarifada ou com custo desconhecido')
        metered.setChecked(policy['avoid_metered'])
        form.addRow(metered)
        battery = QSpinBox()
        space = QSpinBox()
        for field, limit, key, unit in ((battery, 100, 'minimum_battery', '%'),
                                         (space, 2048, 'minimum_free_gib', ' GiB')):
            field.setRange(0, limit)
            field.setSpecialValueText('Sem mínimo')
            field.setSuffix(unit)
            field.setValue(policy[key])
        form.addRow('Carga mínima da bateria', battery)
        form.addRow('Espaço livre mínimo no sistema e no cache APT', space)
        body.addWidget(plain('A Loja confere antes de baixar uma atualização do sistema. O APT também confere '
                             'antes de substituir os pacotes instalados.'))
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        body.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        argv = ['/usr/bin/pkexec', '/usr/lib/linuxbr-system/snapshot_service.py', 'set-conditions',
                '--minimum-battery', str(battery.value()), '--minimum-free-gib', str(space.value())]
        if ac.isChecked():
            argv.append('--require-ac')
        if metered.isChecked():
            argv.append('--avoid-metered')
        Command('Salvar condições para atualizar', argv, self, success_message='Condições salvas para este computador.')

    def review_wave(self):
        from desktop_jobs import Command

        helper = '/usr/lib/linuxbr-system/wave_review.py'
        process = QProcess(self)
        self.wave_button.setEnabled(False)
        self.wave_button.setText('Conferindo revisão gerenciada…')

        def complete(code, *_):
            self.wave_button.setEnabled(True)
            self.wave_button.setText('Revisar resultado da atualização gerenciada…')
            try:
                if code:
                    error = bytes(process.readAllStandardError()).decode('utf-8', 'replace').strip()
                    raise ValueError(error or 'Não foi possível consultar o resultado.')
                data = json.loads(bytes(process.readAllStandardOutput()))
                names = {'completed': 'Concluída', 'failed': 'Falhou', 'restored': 'Restaurada'}
                choices = {f"{item['revision']} · {names[item['state']]}": item for item in data['outcomes']}
                if not choices:
                    QMessageBox.information(self, 'Revisar atualização gerenciada', data['summary'])
                    return
                selected, accepted = QInputDialog.getItem(self, 'Informar resultado à TI',
                    data['summary'] + '\nConfirme somente após verificar o funcionamento do computador.',
                    list(choices), editable=False)
                if accepted:
                    result = choices[selected]
                    Command('Informar resultado à organização', ['/usr/bin/pkexec', helper, 'submit',
                            result['revision'], result['state']], self,
                            success_message='Resultado registrado no painel da organização.')
            except (ValueError, KeyError, TypeError) as error:
                box = QMessageBox(self)
                box.setWindowTitle('Revisar atualização gerenciada')
                box.setTextFormat(Qt.TextFormat.PlainText)
                box.setText(str(error)[:600])
                box.exec()
            finally:
                process.deleteLater()

        process.finished.connect(complete)
        process.errorOccurred.connect(lambda error: complete(1)
                                      if error == QProcess.ProcessError.FailedToStart else None)
        process.start('/usr/bin/pkexec', [helper, 'preview'])

    def refresh_update_status(self):
        if self.update_process is not None:
            return
        process=QProcess(self);self.update_process=process
        def done(*_):
            if self.update_process is not process:
                return
            self.update_process=None
            try:
                data=json.loads(bytes(process.readAllStandardOutput()).decode())
                source='Fonte Linux BR configurada' if data['sources'] else 'Fonte Linux BR ainda não configurada'
                text='Versão instalada: '+(data['installed'] or 'indisponível')+'\n'
                text+='Versão candidata nos índices locais: '+(data['candidate'] or 'indisponível')+'\n'+source
                if data['reboot_recommended']:text+='\nReinicialização recomendada para concluir atualizações.'
                text+='\nUse o Discover para buscar atualizações e conferir a origem antes de instalar.'
                self.update_status.setText(text)
            except (ValueError,KeyError,UnicodeError):
                self.update_status.setText('Não foi possível consultar as informações locais. Abra o Discover para conferir as atualizações.')
            except RuntimeError:
                return
            process.deleteLater()
        process.finished.connect(done);process.errorOccurred.connect(done)
        process.start('/usr/bin/python3',['/usr/lib/linuxbr-system/update_status.py'])

    def stop_update_query(self):
        process=self.update_process
        self.update_process=None
        if process is not None:
            try:
                process.kill();process.waitForFinished(1000);process.deleteLater()
            except RuntimeError:
                pass

    def closeEvent(self,event):
        self.stop_update_query()
        super().closeEvent(event)

    def system_page(self):
        from snapshot_service import status
        body=self.page('Pontos do sistema')
        body.addWidget(plain('Pontos de restauração recuperam arquivos e configurações do sistema. '
                            'O backup de documentos continua separado na aba Meus arquivos.'))
        body.addWidget(plain('Abra o Timeshift, escolha o modo RSYNC e um destino com espaço suficiente, '
                            'preferencialmente em outro disco. Mantenha as pastas pessoais excluídas. '
                            'A criação do primeiro ponto pode demorar.'))
        info=status()
        text='Destino configurado no Timeshift.' if info['configured'] else 'Primeira configuração pendente; nenhum ponto automático será criado até escolher o destino.'
        if info['live']:text+=' Sessão Live: selecione o disco e o ponto do sistema instalado para restaurar.'
        elif info['configured']:
            text+=' A proteção automática está '+('ativada.' if info['automatic'] else 'desativada pela administração.')
        last=info['last'].get('status')
        text+='\n'+{'created':'Última proteção automática: ponto criado.',
                      'failed':'A última criação falhou; a atualização foi interrompida.',
                      'not-configured':'A última atualização não tinha destino de restauração configurado.',
                      'disabled':'A proteção automática estava desativada na última atualização.'}.get(last,'')
        body.addWidget(plain(text))
        point = info['last_success']
        comment = point.get('point_comment')
        if isinstance(comment, str) and comment:
            body.addWidget(plain('Último ponto de atualização gerenciada. Confira este comentário '
                                 'no Timeshift: ' + comment))
        holds = info['held_revisions']
        if holds is None:
            body.addWidget(plain('A lista de revisões suspensas precisa de revisão administrativa.'))
        elif holds:
            body.addWidget(plain('Revisões suspensas neste computador\n' + ', '.join(holds)))
        self.button(body,'Configurar e gerenciar pontos de restauração…',['timeshift-launcher'])
        self.button(body,'Recuperar atualização…',['linuxbr-recover-update'])
        body.addWidget(plain('Para usar o assistente, escolha outra partição ext4 como destino '
                            'dos pontos RSYNC no Timeshift.'))
        body.addWidget(plain('Depois da configuração, atualizações APT importantes criam um ponto antes de alterar '
                            'os pacotes. Se a criação falhar, a atualização é interrompida. '
                            'Para restaurar um sistema que não inicia, use o Live no mesmo modo UEFI ou BIOS '
                            'da instalação e abra esta ferramenta. Confira o disco de destino antes de confirmar.'))
        body.addWidget(plain('Sem configuração, as atualizações continuam disponíveis e a falta de proteção é informada. '
                            'Pontos não são criados antes de instalações manuais com dpkg, atualizações Flatpak ou firmware.'))
        body.addStretch()

    def help_page(self):
        body = self.page('Ajuda e recuperação')
        body.addWidget(plain('Se o sistema não iniciar, use o pendrive Live do Linux BR. '
                            'Abra Este computador para localizar os documentos e copiá-los para outro disco '
                            'antes de reinstalar. Uma cópia de arquivos não é uma imagem completa do sistema.'))
        self.button(body,'Abrir Este computador',['dolphin','linuxbr:/'])
        self.button(body,'Consultar discos e partições',['partitionmanager'])
        self.button(body, 'Imagens de disco e ensaio em VM…', ['linuxbr-disk-images'])
        self.button(body,'Abrir guia de recuperação',['linuxbr-welcome','--topic','Recuperação e ajuda'])
        self.diagnostic_button = self.button(body,'Gerar diagnóstico…',callback=self.export_report)
        self.button(body, 'Exportar componentes instalados (SBOM)…', callback=self.export_components)
        self.restart_button = self.button(body, 'Analisar reinício anterior…', callback=self.analyze_restart)
        self.timeline_button = self.button(body, 'Consultar linha do tempo…', callback=self.show_timeline)
        self.button(body, 'Reparar preferências da área de trabalho…', callback=self.show_profile_repair)
        self.button(body, 'Preparar mídia de recuperação…', callback=self.prepare_recovery_media)
        self.button(body,'Histórico de compartilhamento…',callback=self.diagnostic_share_history)
        self.remote_diagnostic_button = self.button(body, 'Consultar pedido de diagnóstico da TI…',
                                                    callback=self.check_remote_diagnostic)
        body.addWidget(plain('Revise as informações do sistema, da rede, das atualizações e da sessão '
                            'gráfica antes de salvar. Um pedido da TI só é enviado depois da sua revisão e confirmação.'))
        if Path('/run/live/medium').is_dir():
            body.addWidget(plain('Você está em uma sessão Live. Alterações podem ser perdidas ao desligar.'))
            self.button(body,'Abrir instalador do Linux BR',['calamares-install-linuxbr'])
        body.addStretch()

    def prepare_recovery_media(self):
        from recovery_media_page import RecoveryMedia

        RecoveryMedia(self).exec()

    def show_profile_repair(self):
        from desktop_jobs import Command
        from profile_repair import STATE, queue, saved

        dialog = QDialog(self)
        dialog.setWindowTitle('Reparar preferências da área de trabalho')
        layout = QVBoxLayout(dialog)
        layout.addWidget(plain('Teste o Plasma em uma janela separada. No reparo, as preferências '
                               'selecionadas serão aplicadas no próximo login.'))
        preview = QPushButton(QIcon.fromTheme('window-new'), 'Abrir sessão de teste')
        preview.clicked.connect(lambda: Command('Sessão de teste', ['/usr/bin/python3',
                                 '/usr/lib/linuxbr-system/profile_repair.py', 'preview'], dialog))
        layout.addWidget(preview)
        choices = {'panel': QCheckBox('Painel e widgets'), 'windows': QCheckBox('Janelas')}
        for box in choices.values():
            layout.addWidget(box)
        note = plain('Escolha pelo menos um grupo.')
        if (STATE / 'pending.json').is_file():
            note.setText('Já há um reparo agendado para o próximo login.')
        layout.addWidget(note)
        submit = QPushButton(QIcon.fromTheme('document-revert'), 'Agendar reparo…')

        def schedule():
            groups = [key for key, box in choices.items() if box.isChecked()]
            if not groups:
                note.setText('Escolha pelo menos um grupo.')
                return
            actions = {'Usar preferências padrão': 'defaults', **{f'Restaurar cópia {item}': item for item in saved()}}
            action, accepted = QInputDialog.getItem(dialog, 'Agendar reparo', 'Ação no próximo login',
                                                    list(actions), editable=False)
            if accepted:
                try:
                    queue(groups, actions[action])
                    note.setText('Reparo agendado. Uma cópia das preferências atuais será guardada.')
                except (OSError, ValueError) as error:
                    note.setText(str(error))

        submit.clicked.connect(schedule)
        layout.addWidget(submit)
        cancel_repair = QPushButton('Cancelar reparo agendado')
        def cancel():
            try:
                (STATE / 'pending.json').unlink(missing_ok=True)
                note.setText('Nenhum reparo agendado.')
            except OSError as error:
                note.setText(str(error))
        cancel_repair.clicked.connect(cancel)
        layout.addWidget(cancel_repair)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def show_timeline(self):
        from desktop_jobs import Query
        from recovery_timeline import EVENTS, render

        choices = {'Todos os eventos': 'all', **{label: key for key, label in EVENTS.items()}}
        label, ok = QInputDialog.getItem(self, 'Linha do tempo do computador', 'Filtrar por',
                                         list(choices), editable=False)
        if not ok:
            return
        self.timeline_button.setEnabled(False)
        job = self.timeline_job = Query(lambda: render(choices[label]), self)

        def show(result):
            dialog = QDialog(self)
            dialog.setWindowTitle('Linha do tempo do computador')
            dialog.resize(850, 570)
            layout = QVBoxLayout(dialog)
            layout.addWidget(plain('Eventos mais recentes nos registros locais disponíveis.'))
            output = QPlainTextEdit(readOnly=True)
            output.setPlainText(result)
            layout.addWidget(output)
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
            buttons.rejected.connect(dialog.reject)
            layout.addWidget(buttons)
            dialog.exec()

        job.result.connect(show)
        job.failed.connect(lambda _: QMessageBox.warning(self, 'Linha do tempo',
                          'Não foi possível consultar os registros do computador.'))
        job.finished.connect(lambda: self.timeline_button.setEnabled(True))
        job.finished.connect(job.deleteLater)
        job.start()

    def analyze_restart(self):
        from desktop_jobs import Query
        from restart_diagnosis import inspect

        if not self.restart_button.isEnabled():
            return
        self.restart_button.setEnabled(False)
        task = self.restart_query = Query(inspect, self)
        task.result.connect(lambda evidence: QMessageBox.information(self, *evidence))
        task.failed.connect(lambda _error: QMessageBox.warning(
            self, 'Diagnóstico indisponível', 'Não foi possível consultar o diário do sistema.'))
        task.finished.connect(lambda: self.restart_button.setEnabled(True))
        task.finished.connect(task.deleteLater)
        task.start()

    def restore_versions(self):
        folder = QFileDialog.getExistingDirectory(self,'Escolher pasta da cópia com versões',str(Path.home()))
        if folder: launch(self,['kup-filedigger',folder])

    def browse_copy(self):
        folder = QFileDialog.getExistingDirectory(self,'Escolher pasta da cópia simples',str(Path.home()))
        if folder: launch(self,['dolphin',folder])

    def export_components(self):
        from desktop_jobs import Command

        path, _ = QFileDialog.getSaveFileName(self, 'Exportar componentes instalados',
                                              str(Path.home() / 'linuxbr-componentes.cdx.json'), 'Arquivos JSON (*.json)')
        if path:
            Command('Exportar componentes instalados', ['/usr/bin/python3',
                    '/usr/lib/linuxbr-boot/software_components.py', path, '--replace-confirmed'], self)

    def export_report(self, request_id=None, request_details=None):
        process = QProcess(self)
        self.diagnostic_button.setEnabled(False)
        self.remote_diagnostic_button.setEnabled(False)
        process.finished.connect(lambda *_: self.preview_report(process, request_id, request_details))
        process.errorOccurred.connect(lambda error: self.preview_report(process, request_id, request_details)
            if error == QProcess.ProcessError.FailedToStart else None)
        process.start('/usr/bin/python3', [str(Path(__file__).with_name('support_diagnostics.py'))])

    def remote_diagnostic(self, action, callback, payload=None):
        process = QProcess(self)
        self.remote_diagnostic_button.setEnabled(False)
        self.diagnostic_button.setEnabled(False)
        if payload is not None:
            def submit():
                process.write(json.dumps(payload, ensure_ascii=False).encode('utf-8'))
                process.closeWriteChannel()
            process.started.connect(submit)

        def done(code, *_):
            self.remote_diagnostic_button.setEnabled(True)
            self.diagnostic_button.setEnabled(True)
            try:
                data = json.loads(bytes(process.readAllStandardOutput())) if code == 0 else None
            except (ValueError, UnicodeError):
                data = None
            process.deleteLater()
            if not isinstance(data, dict):
                QMessageBox.warning(self, 'Diagnóstico da organização',
                                    'A operação não foi concluída. Confira o cadastro e a conexão ou tente novamente.')
                return
            callback(data)

        process.finished.connect(done)
        process.errorOccurred.connect(lambda error: done(1)
            if error == QProcess.ProcessError.FailedToStart else None)
        process.start('/usr/bin/pkexec', ['/usr/lib/linuxbr-system/support_remote.py', action])

    def check_remote_diagnostic(self):
        def reviewed(data):
            identifier = data.get('request_id')
            if not identifier:
                self.revoke_diagnostic(data.get('active', []))
                return
            self.export_report(identifier, data)
        self.remote_diagnostic('pending', reviewed)

    def revoke_diagnostic(self, active):
        from datetime import datetime
        from PyQt6.QtWidgets import QInputDialog

        title = 'Diagnóstico da organização'
        if not active:
            QMessageBox.information(self, title, 'Nenhum pedido pendente ou acesso ativo.')
            return
        choices = {}
        for item in active:
            try:
                end = datetime.fromisoformat(item['access_until']).astimezone().strftime('%d/%m às %H:%M')
            except ValueError:
                continue
            choices[f'{item["operator"]} · até {end} · {item["id"][:8]}'] = item['id']
        if not choices:
            return
        text, ok = QInputDialog.getItem(self, title, 'Selecione o acesso de diagnóstico que deseja encerrar.',
                                       list(choices), editable=False)
        if ok:
            self.remote_diagnostic('revoke', lambda _: QMessageBox.information(self, title, 'Acesso ao diagnóstico encerrado.'),
                                   {'request_id': choices[text]})

    def preview_report(self, process, request_id=None, request_details=None):
        from support_diagnostics import CATEGORIES, render, summary
        if self.diagnostic_button.isEnabled():
            return
        self.diagnostic_button.setEnabled(True)
        self.remote_diagnostic_button.setEnabled(True)
        try:
            sections = json.loads(bytes(process.readAllStandardOutput()))
            if not isinstance(sections, dict) or sections.keys() != CATEGORIES.keys():
                raise ValueError('Diagnóstico incompleto.')
        except (ValueError, UnicodeError):
            QMessageBox.warning(self, 'Diagnóstico', 'Não foi possível coletar o diagnóstico.')
            return
        finally:
            process.deleteLater()

        dialog = QDialog(self)
        dialog.setWindowTitle('Revisar diagnóstico solicitado pela TI' if request_id
                              else 'Revisar diagnóstico para suporte')
        dialog.resize(650, 500)
        layout = QVBoxLayout(dialog)
        preview = QPlainTextEdit(readOnly=True)
        choices = {}
        for key, label in CATEGORIES.items():
            box = QCheckBox(label)
            box.setChecked(True)
            choices[key] = box
            layout.addWidget(box)
        layout.addWidget(preview)
        technical = QCheckBox('Mostrar os dados em JSON')
        layout.addWidget(technical)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save |
                                   QDialogButtonBox.StandardButton.Cancel)
        share = None
        if not request_id and Path('/usr/bin/kdeconnect-cli').is_file():
            share = buttons.addButton('Salvar e compartilhar…', QDialogButtonBox.ButtonRole.ActionRole)
            share.clicked.connect(lambda: dialog.done(3))
        if request_id:
            from datetime import datetime
            details = request_details or {}
            requester = details.get('requested_by', 'Operador da organização')
            try:
                expires = datetime.fromisoformat(details.get('expires_at', '')).astimezone().strftime('%d/%m às %H:%M')
            except ValueError:
                expires = 'Confira com a TI'
            send = buttons.button(QDialogButtonBox.StandardButton.Save)
            send.setText('Enviar à organização')
            send.setAutoDefault(False)
            later = buttons.button(QDialogButtonBox.StandardButton.Cancel)
            later.setText('Decidir depois')
            later.setDefault(True)
            decline = buttons.addButton('Recusar pedido', QDialogButtonBox.ButtonRole.ActionRole)
            decline.setAutoDefault(False)
            decline.clicked.connect(lambda: dialog.done(2))
            layout.insertWidget(0, plain(f'Solicitante · {requester}\nPrazo para decidir · {expires}\n'
                                         'O acesso às categorias marcadas dura 30 minutos. Você pode encerrá-lo '
                                         'pela tela Diagnóstico da organização.'))
        layout.addWidget(buttons)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)

        def selected():
            return [key for key, box in choices.items() if box.isChecked()]

        def refresh():
            categories = selected()
            display = render if technical.isChecked() else summary
            preview.setPlainText(display(sections, categories))
            buttons.button(QDialogButtonBox.StandardButton.Save).setEnabled(bool(categories))
            if share is not None:
                share.setEnabled(bool(categories))

        for box in choices.values():
            box.toggled.connect(refresh)
        technical.toggled.connect(refresh)
        refresh()
        outcome = dialog.exec()
        if request_id and outcome == 2:
            self.remote_diagnostic('decline', lambda _: QMessageBox.information(
                self, 'Diagnóstico da organização', 'Pedido recusado. As categorias do diagnóstico ficaram neste computador.'),
                {'request_id': request_id})
            return
        if outcome not in (QDialog.DialogCode.Accepted, 3):
            return
        report = render(sections, selected())
        if request_id:
            def sent(data):
                if data.get('sent') is True:
                    QMessageBox.information(self, 'Diagnóstico da organização',
                                            'Diagnóstico enviado. Consulte esta tela novamente para encerrar o acesso.')
            self.remote_diagnostic('send', sent, {
                'request_id': request_id, 'report': json.loads(report)})
            return
        filename, _ = QFileDialog.getSaveFileName(self, 'Salvar diagnóstico',
            str(Path.home() / 'linuxbr-suporte.json'), 'JSON (*.json)')
        if not filename:
            return
        try:
            from store_sources import atomic_write
            atomic_write(Path(filename), report.encode('utf-8'), 0o600)
            if outcome == 3:
                self.share_diagnostic(filename, [CATEGORIES[key] for key in selected()])
        except OSError as error:
            box=QMessageBox(self);box.setTextFormat(Qt.TextFormat.PlainText)
            box.setWindowTitle('Não foi possível salvar');box.setText(str(error));box.exec()

    def share_diagnostic(self, filename, categories):
        import sqlite3
        from subprocess import SubprocessError
        from send_content import choose_device, share_file
        from support_share import record_share

        title = 'Compartilhar diagnóstico'
        try:
            target = choose_device(self)
            if target is None:
                return
            device_id, name = target
            share_file(device_id, filename)
        except (OSError, SubprocessError):
            QMessageBox.warning(self, title, 'O diagnóstico foi salvo. Confira o pareamento e a conexão antes de tentar enviar novamente.')
            return
        try:
            record_share(name, categories)
        except (OSError, sqlite3.Error):
            QMessageBox.warning(self, title, 'A solicitação foi entregue ao KDE Connect, mas falhou ao gravar o histórico local.')
            return
        QMessageBox.information(self, title, 'Solicitação de envio entregue ao KDE Connect e registrada no histórico local.')

    def diagnostic_share_history(self):
        import sqlite3
        from support_share import recent_shares

        title = 'Histórico de compartilhamento'
        try:
            rows = recent_shares()
        except (OSError, ValueError, sqlite3.Error):
            QMessageBox.warning(self, title, 'Não foi possível ler o histórico local.')
            return
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(620, 420)
        layout = QVBoxLayout(dialog)
        layout.addWidget(plain('Solicitações entregues ao KDE Connect. A confirmação de recebimento é feita pelo outro dispositivo.'))
        history = QPlainTextEdit(readOnly=True)
        history.setPlainText('\n\n'.join(f'{stamp}  ·  {name}\n{", ".join(categories)}'
                                         for stamp, name, categories in rows) or 'Nenhuma solicitação registrada.')
        layout.addWidget(history)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        dialog.exec()

    def showEvent(self,event):
        super().showEvent(event)
        config = Path(os.environ.get('XDG_CONFIG_HOME',str(Path.home()/'.config')))/'kuprc'
        self.backup_status.setText('Há uma configuração de backup nesta conta. Abra o plano para verificar o último resultado.'
            if config.is_file() else 'Configure um plano para começar. Nenhuma cópia é iniciada sem sua escolha.')


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--section',choices=['backup','updates','help','system'],default='backup')
    args=parser.parse_args()
    app=QApplication(sys.argv);app.setDesktopFileName('linuxbr-recovery')
    window=QMainWindow();window.setWindowTitle('Backup e recuperação — Linux BR')
    window.setWindowIcon(QIcon.fromTheme('preferences-system-backup'));window.setStyleSheet(BUTTONS)
    window.resize(920,680);window.setCentralWidget(RecoveryPage(args.section));window.show()
    return app.exec()


if __name__=='__main__':sys.exit(main())
