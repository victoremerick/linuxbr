"""Fixed Windows-X style actions from the Start button context menu."""
import shutil
import sys
import re
from urllib.parse import unquote, urlsplit
from PyQt6.QtCore import QProcess
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QDialog, QGridLayout, QGroupBox, QVBoxLayout, QMessageBox, QPushButton


COMMANDS = {
    'apps':['linuxbr-store','--installed'],
    'power-settings':['linuxbr-system','--page','Energia e bateria'],
    'logs':['linuxbr-system','--page','events'],
    'system':['linuxbr-system','--page','Sistema'],
    'devices':['linuxbr-system','--page','Dispositivos'],
    'users':['linuxbr-system','--page','Usuários'],
    'network':['linuxbr-system','--page','Endereços IP e DNS'],
    'disks':['linuxbr-system','--page','Armazenamento'],
    'firewall':['linuxbr-system','--page','Firewall'],
    'audio':['linuxbr-system','--page','Áudio'],
    'tasks':['linuxbr-task-manager'],
    'settings':['linuxbr-system'],
    'terminal':['konsole'],
    'files':['dolphin','linuxbr:/'],
    'search':['krunner'],
    'logout':['ksmserver-logout-greeter'],
    'draft-notes':['/usr/bin/python3','/usr/lib/linuxbr-system/desktop_productivity.py','notes'],
    'taskbar-monitors':['/usr/bin/python3','/usr/lib/linuxbr-system/desktop_panels.py'],
    'local-agenda':['/usr/bin/python3','/usr/lib/linuxbr-system/desktop_agenda.py'],
    'presentation-mode':['/usr/bin/python3','/usr/lib/linuxbr-system/desktop_presentation.py'],
}


def action_from_url(raw):
    parsed=urlsplit(raw)
    if parsed.scheme!='linuxbr-action' or parsed.netloc or parsed.query or parsed.fragment:
        raise ValueError('Ação desconhecida.')
    action=parsed.path.strip('/')
    if re.fullmatch(r'app-audio/[1-9][0-9]{0,6}', action) and 1 < int(action.split('/')[1]) < 4194304:
        return action
    if re.fullmatch(r'quick-list/[A-Za-z0-9_.+-]{1,240}\.desktop(?:/[0-9a-f]{32})?', action):
        return action
    if re.fullmatch(r'agenda-reminder/[0-9]{1,11}/[A-Za-z0-9.!_~+*\'()%\-]{1,2200}', action):
        target=unquote(action.split('/',2)[2],errors='strict')
        if 0 < len(target) <= 160 and target.isprintable():return action
    if action not in COMMANDS and action!='run':raise ValueError('Ação desconhecida.')
    return action


def run_dialog():
    from run_dialog import run_dialog as show
    show()


def quick_access():
    dialog = QDialog()
    dialog.setWindowTitle('Acesso rápido — Linux BR')
    dialog.resize(580, 420)
    body = QGridLayout(dialog)
    groups = [
        ('Acesso diário', [('Configurações', 'settings', 'preferences-system'),
                          ('Explorador de arquivos', 'files', 'system-file-manager'),
                          ('Aplicativos instalados', 'apps', 'applications-all'),
                          ('Executar…', 'run', 'system-run')]),
        ('Sistema e diagnóstico', [('Sobre o sistema', 'system', 'help-about'),
                                  ('Dispositivos e drivers', 'devices', 'preferences-devices-tree'),
                                  ('Conexões de rede', 'network', 'network-workgroup'),
                                  ('Armazenamento e unidades', 'disks', 'drive-harddisk')]),
        ('Ferramentas', [('Gerenciador de Tarefas', 'tasks', 'utilities-system-monitor'),
                        ('Eventos do sistema', 'logs', 'view-list-text'),
                        ('Terminal', 'terminal', 'utilities-terminal')]),
        ('Energia e sessão', [('Opções de energia', 'power-settings', 'preferences-system-power-management'),
                             ('Sair, reiniciar ou desligar…', 'logout', 'system-log-out')]),
    ]
    def activate(action):
        if action=='run':
            dialog.accept();run_dialog();return
        from run_dialog import start
        try:start(COMMANDS[action])
        except ValueError as error:
            QMessageBox.warning(dialog,'Acesso rápido',str(error));return
        dialog.accept()
    for index, (title, choices) in enumerate(groups):
        group = QGroupBox(title)
        layout = QVBoxLayout(group)
        for caption, action, icon in choices:
            button = QPushButton(QIcon.fromTheme(icon), caption)
            button.setMinimumHeight(32)
            button.clicked.connect(lambda checked=False, key=action: activate(key))
            layout.addWidget(button)
        layout.addStretch()
        body.addWidget(group, index // 2, index % 2)
    dialog.exec()


def main(argv):
    app=QApplication(argv)
    if argv[1:]==['--quick-access']:
        app.setDesktopFileName('linuxbr-quick-access');quick_access();return 0
    app.setDesktopFileName('linuxbr-run')
    try:action=action_from_url(argv[1]) if len(argv)==2 else 'run' if len(argv)==1 else None
    except ValueError:action=None
    if action=='run':run_dialog();return 0
    if action is None:return 2
    if action.startswith('app-audio/'):
        from app_audio import AppAudio
        AppAudio(int(action.split('/')[1])).exec()
        return 0
    if action.startswith('quick-list/'):
        args=action.split('/')[1:]
        mode='quick-edit' if len(args)==1 else 'quick-open'
        command=['/usr/lib/linuxbr-system/desktop_productivity.py',mode,*args]
        return 0 if QProcess.startDetached('/usr/bin/python3',command)[0] else 1
    if action.startswith('agenda-reminder/'):
        _,moment,subject=action.split('/',2)
        command=['/usr/lib/linuxbr-system/desktop_agenda.py','--',moment,unquote(subject,errors='strict')]
        return 0 if QProcess.startDetached('/usr/bin/python3',command)[0] else 1
    command=COMMANDS[action]
    if not shutil.which(command[0]):return 1
    return 0 if QProcess.startDetached(command[0],command[1:])[0] else 1


if __name__=='__main__':sys.exit(main(sys.argv))
