#!/usr/bin/python3
"""Run the one approved application in Linux BR's dedicated kiosk."""

import os
from pathlib import Path
import subprocess

from PyQt6.QtCore import QProcess, Qt, QUrl
from PyQt6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QScrollArea, QVBoxLayout, QWidget

from kiosk_policy import current, web_origin


def portal(parent, policy):
    from PyQt6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile, QWebEngineSettings, QWebEngineUrlRequestInterceptor
    from PyQt6.QtWebEngineWidgets import QWebEngineView

    approved = {web_origin(policy['home_url']), *(web_origin(url, exact=True) for url in policy['allowed'])}

    def allowed(url):
        try:
            return web_origin(url.toString(QUrl.ComponentFormattingOption.FullyEncoded)) in approved
        except ValueError:
            return False

    class Filter(QWebEngineUrlRequestInterceptor):
        def interceptRequest(self, info):
            info.block(not allowed(info.requestUrl()))

    class Page(QWebEnginePage):
        def acceptNavigationRequest(self, url, navigation, main_frame):
            return allowed(url)

        def createWindow(self, kind):
            return None

        def chooseFiles(self, mode, old_files, filters):
            return []

    view = QWebEngineView(parent)
    if policy['disposable']:
        profile = QWebEngineProfile(parent)
    else:
        profile = QWebEngineProfile('LinuxBR-Kiosk', parent)
        path = Path(os.environ.get('XDG_DATA_HOME', str(Path.home() / '.local/share'))) / 'linuxbr-kiosk'
        path.mkdir(mode=0o700, parents=True, exist_ok=True)
        profile.setPersistentStoragePath(str(path / 'portal'))
        profile.setCachePath(str(path / 'cache'))
    interceptor = Filter(profile)
    profile.setUrlRequestInterceptor(interceptor)
    profile.downloadRequested.connect(lambda download: download.cancel())
    page = Page(profile, view)
    page.certificateError.connect(lambda error: error.rejectCertificate())
    page.permissionRequested.connect(lambda permission: permission.deny())
    page.fullScreenRequested.connect(lambda request: request.reject())
    page.settings().setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, False)
    page.settings().setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessFileUrls, False)
    page.settings().setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, False)
    page.settings().setAttribute(QWebEngineSettings.WebAttribute.PluginsEnabled, False)
    view.setContextMenuPolicy(Qt.ContextMenuPolicy.NoContextMenu)
    view.setPage(page)
    view.setUrl(QUrl(policy['home_url']))
    return view


def notice(parent, policy):
    text = QLabel(policy['notice'], parent)
    text.setTextFormat(Qt.TextFormat.PlainText)
    text.setWordWrap(True)
    text.setAlignment(Qt.AlignmentFlag.AlignCenter)
    text.setMargin(32)
    text.setStyleSheet('font-size: 24pt')
    area = QScrollArea(parent)
    area.setWidgetResizable(True)
    area.setWidget(text)
    return area


class Kiosk(QWidget):
    def __init__(self, policy):
        super().__init__()
        self.setWindowTitle('Linux BR Quiosque')
        self.authorized = False
        layout = QVBoxLayout(self)
        layout.addWidget(portal(self, policy) if policy['app'] == 'portal' else notice(self, policy), 1)
        toolbar = QHBoxLayout()
        self.message = QLabel(self)
        self.message.setWordWrap(True)
        self.maintenance = QPushButton('Sair para manutenção', self)
        self.maintenance.clicked.connect(self.ask_maintenance)
        toolbar.addWidget(self.message, 1)
        toolbar.addWidget(self.maintenance)
        layout.addLayout(toolbar)
        self.authentication = QProcess(self)
        self.authentication.finished.connect(self.authentication_finished)
        self.authentication.errorOccurred.connect(lambda error: self.authentication_finished(1))

    def ask_maintenance(self):
        self.maintenance.setEnabled(False)
        self.message.setText('Aguardando autenticação de um administrador…')
        self.authentication.start('/usr/bin/pkexec', [str(Path(__file__).with_name('kiosk_policy.py')), 'maintenance'])

    def authentication_finished(self, code, *_):
        if code == 0:
            self.authorized = True
            self.close()
        else:
            self.message.setText('A saída para manutenção precisa da autorização de um administrador local.')
            self.maintenance.setEnabled(True)

    def closeEvent(self, event):
        if self.authorized:
            event.accept()
        else:
            event.ignore()


def main():
    app = QApplication(['linuxbr-kiosk'])
    policy = current()
    if policy is None:
        return 1
    agents = sorted(Path('/usr/lib').glob('*/libexec/polkit-kde-authentication-agent-1'))
    if not agents:
        return 1
    agent = subprocess.Popen([str(agents[0])], stdin=subprocess.DEVNULL)
    try:
        kiosk = Kiosk(policy)
        kiosk.showFullScreen()
        return app.exec()
    finally:
        agent.terminate()
        try:
            agent.wait(timeout=3)
        except subprocess.TimeoutExpired:
            agent.kill()
            agent.wait()


if __name__ == '__main__':
    raise SystemExit(main())
