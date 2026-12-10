"""Configuração inicial obrigatória em uma sessão gráfica dedicada."""
import base64
import json
import os
import socket
import stat
import subprocess
import sys
from pathlib import Path

from PyQt6.QtCore import Qt, QIODevice, QPointF, QProcess, QRectF, QSaveFile, QTimer
from PyQt6.QtGui import QColor, QIcon, QKeySequence, QLinearGradient, QPainter, QPainterPath, QPen, QRadialGradient, QShortcut
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QFileDialog, QFormLayout, QGraphicsDropShadowEffect,
    QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
    QProgressBar, QPushButton, QScrollArea, QSizePolicy, QStackedWidget, QVBoxLayout, QWidget,
)
from desktop_jobs import Query
from desktop_theme import initialize
from initial_setup_access import ScreenKeyboard


SOCKET_PATH = '/run/linuxbr-initial-setup/control.sock'
LIMIT = 256 * 1024
WIFI_CA_LIMIT = 24 * 1024
STEPS = ('keyboard', 'network', 'timezone', 'account', 'apps', 'finish')
KEYBOARDS = {
    'br': ('Português (Brasil) ABNT2', 'br', 'abnt2'),
    'pt': ('Português (Portugal)', 'pt', ''),
    'us': ('Inglês (Estados Unidos)', 'us', ''),
    'us-intl': ('Inglês (Estados Unidos, internacional)', 'us', 'intl'),
    'es': ('Espanhol (América Latina)', 'latam', ''),
}
TITLES = (
    'Qual é o layout do seu teclado?', 'Como você quer se conectar?', 'Qual é o seu fuso horário?',
    'Como você quer entrar?', 'Quais aplicativos você quer instalar?', 'Confira suas escolhas',
)
CHECK_LABELS = {'keyboard': 'Teclado', 'touchpad': 'Touchpad', 'audio': 'Áudio', 'video': 'Vídeo'}


def request(operation, **data):
    args = json.dumps(dict(operation=operation, **data), ensure_ascii=False).encode() + b'\n'
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(4 if operation == 'progress' else 930)
            connection.connect(SOCKET_PATH)
            connection.sendall(args)
            with connection.makefile('rb') as stream:
                response = json.loads(stream.readline(LIMIT))
        if not isinstance(response, dict) or type(response.get('ok')) is not bool:
            raise ValueError('Resposta inválida.')
    except (OSError, ValueError):
        raise ValueError('O serviço de configuração não respondeu. Tente novamente ou reinicie para retomar.') from None
    if not response.get('ok'):
        raise ValueError(response['error'])
    return response['value']


def heading(text):
    label = QLabel(text)
    label.setWordWrap(True)
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


def field(limit=128, secret=False):
    editor = QLineEdit()
    editor.setMaxLength(limit)
    if secret:
        editor.setEchoMode(QLineEdit.EchoMode.Password)
        editor.setInputMethodHints(Qt.InputMethodHint.ImhSensitiveData | Qt.InputMethodHint.ImhNoPredictiveText)
    return editor


def button(text, callback):
    control = QPushButton(text)
    control.setMinimumHeight(44)
    control.clicked.connect(callback)
    return control


def form_layout(parent=None):
    form = QFormLayout(parent)
    form.setContentsMargins(0, 0, 0, 0)
    form.setHorizontalSpacing(12)
    form.setVerticalSpacing(8)
    form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
    return form


class StepIllustration(QWidget):
    def __init__(self):
        super().__init__()
        self.step = 0
        self.setFixedWidth(286)
        self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Ignored)

    def set_step(self, step):
        self.step = step
        self.update()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        scale = min(self.width() / 260, self.height() / 304, 1.0)
        painter.translate(self.width() / 2, self.height() / 2)
        painter.scale(scale, scale)

        halo = QRadialGradient(QPointF(0, 0), 130)
        halo.setColorAt(0, QColor(84, 158, 254, 54))
        halo.setColorAt(1, QColor(84, 158, 254, 0))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(halo)
        painter.drawEllipse(QPointF(0, 0), 130, 130)

        painter.save()
        painter.rotate(-24)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor('#b4d6f8'), 1.2))
        painter.drawEllipse(QPointF(0, 0), 116, 57)
        painter.drawEllipse(QPointF(0, 0), 116, 76)
        painter.restore()

        sphere = QRadialGradient(QPointF(-38, -40), 140)
        sphere.setColorAt(0, QColor('#83d6fc'))
        sphere.setColorAt(0.36, QColor('#459ff3'))
        sphere.setColorAt(0.77, QColor('#325bcc'))
        sphere.setColorAt(1, QColor('#4d37a7'))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(sphere)
        painter.drawEllipse(QPointF(0, 0), 81, 81)

        painter.setBrush(QColor('#70c9f2'))
        painter.drawEllipse(QPointF(-100, 22), 5, 5)
        painter.setBrush(QColor('#6878dc'))
        painter.drawEllipse(QPointF(99, -45), 4, 4)
        painter.setBrush(QColor('#b4baff'))
        painter.drawEllipse(QPointF(69, 75), 3, 3)

        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor('#ffffff'), 3.4, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        draw = (self.keyboard, self.network, self.timezone, self.account, self.apps, self.review)
        draw[self.step](painter)

    @staticmethod
    def keyboard(painter):
        painter.drawRoundedRect(QRectF(-46, -28, 92, 56), 8, 8)
        for y in (-13, 0):
            for x in (-32, -16, 0, 16, 32):
                painter.drawLine(QPointF(x - 2, y), QPointF(x + 2, y))
        painter.drawLine(QPointF(-23, 14), QPointF(23, 14))

    @staticmethod
    def network(painter):
        for radius in (25, 43, 61):
            painter.drawArc(QRectF(-radius, 32 - radius, 2 * radius, 2 * radius), 43 * 16, 94 * 16)
        painter.setBrush(QColor('#ffffff'))
        painter.drawEllipse(QPointF(0, 24), 4, 4)

    @staticmethod
    def timezone(painter):
        painter.drawEllipse(QPointF(-8, -5), 35, 35)
        painter.drawEllipse(QPointF(-8, -5), 15, 35)
        painter.drawLine(QPointF(-43, -5), QPointF(27, -5))
        painter.setBrush(QColor('#455bd0'))
        painter.drawEllipse(QPointF(28, 26), 20, 20)
        painter.drawLine(QPointF(28, 16), QPointF(28, 26))
        painter.drawLine(QPointF(28, 26), QPointF(35, 30))

    @staticmethod
    def account(painter):
        painter.drawEllipse(QPointF(0, -19), 15, 15)
        outline = QPainterPath(QPointF(-35, 28))
        outline.cubicTo(-35, -5, 35, -5, 35, 28)
        painter.drawPath(outline)

    @staticmethod
    def apps(painter):
        for x, y in ((-34, -34), (6, -34), (-34, 6), (6, 6)):
            painter.drawRoundedRect(QRectF(x, y, 28, 28), 6, 6)

    @staticmethod
    def review(painter):
        painter.drawRoundedRect(QRectF(-31, -38, 62, 76), 8, 8)
        check = QPainterPath(QPointF(-14, 0))
        check.lineTo(-3, 11)
        check.lineTo(16, -11)
        painter.drawPath(check)


class Wizard(QWidget):
    def __init__(self, service=request):
        super().__init__()
        self.service = service
        self.job = None
        self.progress_job = None
        self.state = {}
        self.live_checks = {}
        self.step = 0
        self.first_incomplete = 0
        self.zones = []
        self.checked = []
        self.programs = []
        self.app_selection = None
        self.return_to_apps = False
        self.online = False
        self.suggested_device_name = ''
        self.setWindowTitle('Configuração inicial do Linux BR')
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint)
        stylesheet = """
            QWidget#panel { background: #ffffff; border: 1px solid #dae6f4; border-radius: 20px; }
            QWidget#artworkArea { background: #f4f8ff; border-radius: 14px; }
            QScrollArea, QWidget#stepPage { background: #ffffff; }
            QLabel { color: #17263b; }
            QLabel#brand { color: #18232b; font-weight: 700; font-size: 17px; }
            QLabel#step { color: #425a78; font-weight: 600; }
            QLabel#title { font-size: 27px; font-weight: 700; }
            QLabel#error { color: #982720; }
            QLineEdit, QComboBox, QListWidget#keyboardLayouts {
                background: #ffffff; color: #17263b; border: 1px solid #899bb3;
                border-radius: 7px; padding: 0 10px;
            }
            QLineEdit, QComboBox { min-height: 36px; }
            QComboBox { padding-right: 24px; }
            QLineEdit:disabled, QComboBox:disabled { color: #53667e; background: #f1f4f9; }
            QComboBox QAbstractItemView { background: #ffffff; color: #17263b; selection-background-color: #155bb4; selection-color: white; }
            QListWidget#keyboardLayouts { padding: 3px; outline: 0; }
            QListWidget#keyboardLayouts::item { padding: 8px 10px; min-height: 20px; border-radius: 4px; }
            QListWidget#keyboardLayouts::item:hover:!selected { background: #eaf2ff; }
            QListWidget#keyboardLayouts::item:selected { background: #155bb4; color: white; }
            QPushButton {
                background: #f6f9ff; color: #20354e; padding: 0 12px;
                border: 1px solid #899bb3; border-radius: 8px;
            }
            QPushButton:hover { background: #e6effd; }
            QPushButton:pressed, QPushButton:checked { background: #d7e8ff; }
            QPushButton:disabled { background: #f4f6fa; color: #758399; border-color: #d4ddeb; }
            QPushButton#primary {
                background: #155bb4; color: white; border-color: #155bb4;
                padding: 0 24px; font-weight: 600;
            }
            QPushButton#primary:hover { background: #134d97; }
            QPushButton#primary:pressed { background: #143f7a; }
            QPushButton#primary:disabled { background: #dce6f4; color: #4d6280; border-color: #b8c8dc; }
            QPushButton:focus, QLineEdit:focus, QComboBox:focus, QListWidget#keyboardLayouts:focus {
                border-color: #155bb4; border-style: solid; border-width: 2px;
            }
            QPushButton#primary:focus { border-color: #142f5d; }
            QWidget#screenKeyboard { background: #ffffff; }
            QWidget#screenKeyboard QPushButton { min-height: 28px; padding: 0 4px; }
        """
        arrow = Path('/usr/share/icons/breeze/actions/16/go-down.svg')
        if arrow.is_file():
            stylesheet += """
                QComboBox::drop-down { border: 0; background: transparent; width: 26px; }
                QComboBox::down-arrow {
                    image: url(/usr/share/icons/breeze/actions/16/go-down.svg); width: 14px; height: 14px;
                }
            """
        self.setStyleSheet(stylesheet)
        outer = QGridLayout(self)
        outer.setContentsMargins(12, 10, 12, 10)
        outer.setSpacing(0)
        outer.setColumnStretch(0, 1)
        outer.setColumnStretch(1, 32)
        outer.setColumnStretch(2, 1)
        outer.setRowStretch(0, 1)
        outer.setRowStretch(1, 32)
        outer.setRowStretch(2, 1)
        frame = QWidget()
        frame.setMaximumSize(1000, 658)
        outer.addWidget(frame, 1, 1)
        frame_layout = QVBoxLayout(frame)
        frame_layout.setContentsMargins(20, 16, 20, 12)
        frame_layout.setSpacing(14)
        card = QWidget()
        card.setObjectName('panel')
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(38)
        shadow.setOffset(0, 7)
        shadow.setColor(QColor(25, 63, 115, 38))
        card.setGraphicsEffect(shadow)
        frame_layout.addWidget(card, 1)
        body = QVBoxLayout(card)
        body.setContentsMargins(24, 24, 24, 20)
        body.setSpacing(12)

        columns = QHBoxLayout()
        columns.setSpacing(40)
        body.addLayout(columns, 1)
        self.artwork_area = QWidget()
        self.artwork_area.setObjectName('artworkArea')
        self.artwork_area.hide()
        art = QVBoxLayout(self.artwork_area)
        art.setContentsMargins(20, 18, 20, 38)
        art.setSpacing(0)
        brand = QHBoxLayout()
        brand.setSpacing(8)
        symbol = Path('/usr/share/linuxbr/identity/symbol-color.svg')
        mark = QIcon(str(symbol)) if symbol.is_file() else QIcon.fromTheme('linuxbr')
        if not mark.isNull():
            logo = QLabel()
            logo.setPixmap(mark.pixmap(22, 26))
            brand.addWidget(logo)
        name = QLabel('Linux BR')
        name.setObjectName('brand')
        brand.addWidget(name)
        brand.addStretch()
        art.addLayout(brand)
        self.illustration = StepIllustration()
        art.addWidget(self.illustration, 1)
        columns.addWidget(self.artwork_area)
        form = QVBoxLayout()
        form.setSpacing(8)
        columns.addLayout(form, 1)

        self.progress = heading('Conectando ao serviço de configuração…')
        self.progress.setObjectName('step')
        form.addWidget(self.progress)
        self.title = heading('Configuração inicial')
        self.title.setObjectName('title')
        form.addWidget(self.title)
        self.pages = QStackedWidget()
        self.pages.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)
        self.pages.setMinimumHeight(72)
        form.addWidget(self.pages, 1)
        self.make_keyboard()
        self.make_network()
        self.make_timezone()
        self.make_account()
        self.make_apps()
        self.make_summary()
        self.error = heading('')
        self.error.setObjectName('error')
        self.error.setAccessibleName('Estado da configuração')
        body.addWidget(self.error)
        self.indicator = QProgressBar()
        self.indicator.setRange(0, 0)
        self.indicator.setAccessibleName('Operação em andamento')
        self.indicator.hide()
        body.addWidget(self.indicator)
        self.update_progress = QTimer(self)
        self.update_progress.setInterval(650)
        self.update_progress.timeout.connect(self.poll_apps)

        self.screen_keyboard = ScreenKeyboard(self.pages)
        self.screen_keyboard.setObjectName('screenKeyboard')
        self.keyboard_area = QScrollArea()
        self.keyboard_area.setFrameShape(QScrollArea.Shape.NoFrame)
        self.keyboard_area.setWidgetResizable(True)
        self.keyboard_area.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Ignored)
        self.keyboard_area.setMinimumHeight(60)
        self.keyboard_area.setMaximumHeight(306)
        self.keyboard_area.setWidget(self.screen_keyboard)
        self.keyboard_area.hide()
        body.addWidget(self.keyboard_area, 2)

        controls = QHBoxLayout()
        controls.setSpacing(8)
        self.restart = button('Reiniciar…', self.confirm_restart)
        controls.addWidget(self.restart)
        self.import_profile = button('Importar predefinições…', self.load_profile)
        self.export_profile = button('Exportar predefinições…', self.save_profile)
        controls.addWidget(self.import_profile)
        controls.addWidget(self.export_profile)
        self.import_profile.hide()
        self.export_profile.hide()
        controls.addStretch()
        self.back = button('Voltar', self.previous)
        self.back.setMinimumWidth(84)
        controls.addWidget(self.back)
        self.next = button('Avançar', self.advance)
        self.next.setObjectName('primary')
        controls.addWidget(self.next)
        body.addLayout(controls)

        accessibility = QHBoxLayout()
        accessibility.addStretch()
        self.reader = QPushButton(QIcon.fromTheme('preferences-desktop-accessibility'), 'Leitor de tela')
        self.reader.setMinimumHeight(44)
        self.reader.setCheckable(True)
        self.reader.toggled.connect(self.toggle_reader)
        accessibility.addWidget(self.reader)
        self.virtual_keyboard = QPushButton(QIcon.fromTheme('input-keyboard'), 'Teclado na tela')
        self.virtual_keyboard.setMinimumHeight(44)
        self.virtual_keyboard.setCheckable(True)
        self.virtual_keyboard.toggled.connect(self.toggle_keyboard)
        accessibility.addWidget(self.virtual_keyboard)
        frame_layout.addLayout(accessibility)
        self.speech = QProcess(self)
        self.speech.errorOccurred.connect(self.reader_failed)
        self.speech.finished.connect(self.reader_stopped)
        QApplication.instance().focusChanged.connect(self.reveal_focused_input)
        QShortcut(QKeySequence('Alt+Left'), self, activated=self.previous)
        self.load()

    def paintEvent(self, event):
        painter = QPainter(self)
        background = QLinearGradient(0, 0, self.width(), self.height())
        background.setColorAt(0, QColor('#e9f7fc'))
        background.setColorAt(0.55, QColor('#e4f0fb'))
        background.setColorAt(1, QColor('#e7eefa'))
        painter.fillRect(self.rect(), background)

        radius = max(self.width(), self.height()) * 0.58
        for x, y, color in ((0.53, 0.12, '#afdafa'), (0.23, 0.81, '#b5cbff'), (0.87, 0.80, '#afc4f7')):
            glow = QRadialGradient(QPointF(x * self.width(), y * self.height()), radius)
            glow.setColorAt(0, QColor(color))
            glow.setColorAt(1, QColor(180, 204, 251, 0))
            painter.fillRect(self.rect(), glow)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.artwork_area.setVisible(event.size().width() >= 880 and not self.keyboard_area.isVisible())
        # Keep room for the heading, one full input field, and the navigation buttons.
        self.keyboard_area.setMaximumHeight(max(60, min(306, event.size().height() - 380)))

    def toggle_keyboard(self, visible):
        self.keyboard_area.setVisible(visible)
        self.artwork_area.setVisible(self.width() >= 880 and not visible)
        if visible:
            active = self.pages.currentWidget()
            editor = self.screen_keyboard.editor
            if editor is None or not editor.isVisible() or not editor.isEnabled():
                editor = next((candidate for candidate in active.findChildren(QLineEdit)
                               if candidate.isVisible() and candidate.isEnabled()), None)
            if editor is not None:
                editor.setFocus()
                self.reveal_focused_input(editor, editor)

    def reveal_focused_input(self, previous, current):
        if self.keyboard_area.isVisible() and isinstance(current, QLineEdit):
            QTimer.singleShot(0, self.scroll_to_focused_input)

    def scroll_to_focused_input(self):
        focused = self.focusWidget()
        scroll = self.pages.currentWidget()
        if isinstance(focused, QLineEdit) and scroll.isAncestorOf(focused):
            height = scroll.viewport().height()
            margin = min(8, max(0, (height - focused.height()) // 2))
            top = focused.mapTo(scroll.widget(), focused.rect().topLeft()).y()
            bar = scroll.verticalScrollBar()
            if top - margin < bar.value():
                bar.setValue(top - margin)
            elif top + focused.height() + margin > bar.value() + height:
                bar.setValue(top + focused.height() + margin - height)

    def closeEvent(self, event):
        event.ignore()

    def toggle_reader(self, active):
        if active:
            self.speech.start('/usr/bin/orca', ['--replace'])
        elif self.speech.state() != QProcess.ProcessState.NotRunning:
            self.speech.terminate()

    def reader_failed(self, _):
        if self.reader.isChecked():
            self.reader.setChecked(False)
            self.error.setText('Não foi possível iniciar o leitor de tela.')

    def reader_stopped(self, *_):
        self.reader_failed(None)

    def load_profile(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Importar predefinições', '/media',
                                             'Predefinições do Linux BR (*.json)')
        if not path:
            return
        try:
            with Path(path).open('rb') as file:
                document = file.read(65537)
            if len(document) > 65536:
                raise ValueError()
            profile = json.loads(document.decode('utf-8-sig'))
        except (OSError, ValueError):
            self.error.setText('Não foi possível ler as predefinições. Selecione um arquivo JSON de até 64 KiB.')
            return
        self.run('profile', self.profile_loaded, value=profile)

    def profile_loaded(self, value):
        self.resume(value)
        self.error.setText('Predefinições carregadas. Confirme as escolhas durante o assistente.')

    def save_profile(self):
        path, _ = QFileDialog.getSaveFileName(self, 'Exportar predefinições',
                                             '/media/linuxbr-predefinicoes.json',
                                             'Predefinições do Linux BR (*.json)')
        if not path:
            return
        if not path.lower().endswith('.json'):
            path += '.json'
        value = dict(schema=1, language='pt_BR', edition='desktop', keyboard=self.state['keyboard'],
                     timezone=self.state['timezone'], apps=self.state['apps'])
        file = QSaveFile(path)
        payload = (json.dumps(value, ensure_ascii=False, indent=2) + '\n').encode()
        if not file.open(QIODevice.OpenModeFlag.WriteOnly) or file.write(payload) != len(payload) or not file.commit():
            file.cancelWriting()
            self.error.setText('Não foi possível salvar o arquivo. Escolha outro destino com permissão de gravação.')
            return
        self.error.setText('Predefinições salvas no destino escolhido.')

    def page(self):
        scroll = QScrollArea()
        scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        widget = QWidget()
        widget.setObjectName('stepPage')
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(2, 4, 10, 2)
        layout.setSpacing(12)
        scroll.setWidget(widget)
        self.pages.addWidget(scroll)
        return layout

    def make_keyboard(self):
        page = self.page()
        page.addWidget(heading('A escolha será usada agora e na tela de login. Digite no campo de teste para conferir.'))
        self.layout_choice = QListWidget()
        self.layout_choice.setObjectName('keyboardLayouts')
        self.layout_choice.setAccessibleName('Layout do teclado')
        self.layout_choice.setFixedHeight(204)
        self.layout_choice.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        for key, label in KEYBOARDS.items():
            choice = QListWidgetItem(label[0], self.layout_choice)
            choice.setData(Qt.ItemDataRole.UserRole, key)
        self.layout_choice.setCurrentRow(0)
        self.layout_choice.currentRowChanged.connect(self.preview_keyboard)
        page.addWidget(self.layout_choice)
        form = form_layout()
        self.keyboard_test = field()
        form.addRow('&Teste do teclado', self.keyboard_test)
        page.addLayout(form)
        page.addStretch()

    def make_network(self):
        page = self.page()
        page.addWidget(heading('Conecte um cabo Ethernet ou escolha uma rede Wi-Fi. A conta local e a configuração de fuso funcionam sem internet.'))
        device = form_layout()
        self.device_name = field(63)
        self.device_name.setToolTip('Identifica este computador e é usado no ingresso em uma organização.')
        device.addRow('&Nome do computador', self.device_name)
        page.addLayout(device)
        row = QHBoxLayout()
        self.networks = QComboBox()
        self.networks.setAccessibleName('Rede Wi-Fi')
        row.addWidget(self.networks, 1)
        self.scan = button('Atualizar redes', self.reload_network)
        row.addWidget(self.scan)
        page.addLayout(row)
        self.wifi_form = form_layout()
        self.wifi_method = QComboBox()
        self.wifi_method.addItem('Selecione o método', None)
        self.wifi_method.addItem('PEAP com MSCHAPv2', 'peap')
        self.wifi_method.addItem('TTLS com MSCHAPv2', 'ttls')
        self.wifi_identity = field(256)
        self.wifi_server = field(253)
        self.wifi_server.setPlaceholderText('radius.empresa.com.br')
        self.wifi_ca_button = button('Usar certificado da organização…', self.choose_wifi_ca)
        self.wifi_ca_default = button('Usar autoridades do sistema', self.reset_wifi_ca)
        self.wifi_ca_row = QWidget()
        ca_actions = QHBoxLayout(self.wifi_ca_row)
        ca_actions.setContentsMargins(0, 0, 0, 0)
        ca_actions.addWidget(self.wifi_ca_button, 1)
        ca_actions.addWidget(self.wifi_ca_default)
        self.wifi_ca_default.hide()
        self.wifi_ca = None
        self.wifi_form.addRow('&Método', self.wifi_method)
        self.wifi_form.addRow('&Usuário da rede', self.wifi_identity)
        self.wifi_form.addRow('Servidor de au&tenticação', self.wifi_server)
        self.wifi_form.addRow('Autoridade cert&ificadora', self.wifi_ca_row)
        self.wifi_password = field(secret=True)
        self.wifi_form.addRow('&Senha do Wi-Fi', self.wifi_password)
        page.addLayout(self.wifi_form)
        self.networks.currentIndexChanged.connect(self.update_wifi)
        self.connect_wifi = button('Conectar Wi-Fi', self.connect_selected)
        page.addWidget(self.connect_wifi)
        self.network_status = heading('')
        page.addWidget(self.network_status)
        page.addStretch()
        self.update_wifi()

    def make_timezone(self):
        page = self.page()
        self.time_status = heading('Você pode escolher o fuso por cidade ou região.')
        page.addWidget(self.time_status)
        form = form_layout()
        self.timezone = QComboBox()
        self.timezone.setEditable(True)
        self.timezone.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.timezone.setMaxVisibleItems(12)
        form.addRow('&Fuso horário', self.timezone)
        page.addLayout(form)
        page.addStretch()

    def make_account(self):
        page = self.page()
        self.account_type = QComboBox()
        self.account_type.addItem('Criar conta local', 'local')
        self.account_type.addItem('Entrar com Active Directory', 'ad')
        self.account_type.addItem('Entrar com LDAP protegido por TLS', 'ldap')
        selector = form_layout()
        selector.addRow('&Tipo de conta', self.account_type)
        page.addLayout(selector)
        self.account_forms = QStackedWidget()
        self.account_type.currentIndexChanged.connect(self.account_forms.setCurrentIndex)
        page.addWidget(self.account_forms)

        local = QWidget()
        local_form = form_layout(local)
        self.display_name = field()
        self.username = field(32)
        self.local_password = field(secret=True)
        self.local_confirmation = field(secret=True)
        local_form.addRow('Nome &completo', self.display_name)
        local_form.addRow('&Usuário', self.username)
        local_form.addRow('&Senha', self.local_password)
        local_form.addRow('C&onfirme a senha', self.local_confirmation)
        self.account_forms.addWidget(local)

        enterprise = QWidget()
        enterprise_form = form_layout(enterprise)
        self.domain = field(253)
        self.ad_admin = field(253)
        self.ad_admin_password = field(secret=True)
        self.ad_user = field(253)
        self.ad_user_password = field(secret=True)
        enterprise_form.addRow(heading('Active Directory. Use as credenciais autorizadas para ingressar no domínio e a conta que usará para entrar.'))
        enterprise_form.addRow('&Domínio DNS', self.domain)
        enterprise_form.addRow('Conta de &ingresso', self.ad_admin)
        enterprise_form.addRow('Senha de in&gresso', self.ad_admin_password)
        enterprise_form.addRow('Conta de &trabalho', self.ad_user)
        enterprise_form.addRow('Senha da conta de &trabalho', self.ad_user_password)
        self.account_forms.addWidget(enterprise)
        directory = QWidget()
        ldap = form_layout(directory)
        self.ldap_host = field(253)
        self.ldap_base = field(384)
        self.ldap_user = field(64)
        self.ldap_password = field(secret=True)
        ldap.addRow(heading('Informe o servidor LDAPS e a base de um diretório POSIX que permite consultar os usuários. O certificado deve ser confiável pelo sistema.'))
        ldap.addRow('&Servidor LDAPS', self.ldap_host)
        ldap.addRow('&Base da busca', self.ldap_base)
        ldap.addRow('&Conta de trabalho', self.ldap_user)
        ldap.addRow('&Senha da conta de trabalho', self.ldap_password)
        self.account_forms.addWidget(directory)
        self.account_status = heading('')
        page.addWidget(self.account_status)
        page.addStretch()

    def make_apps(self):
        page = self.page()
        self.apps_status = heading('')
        page.addWidget(self.apps_status)
        self.app_category = QComboBox()
        self.app_category.setAccessibleName('Categoria de aplicativos')
        self.app_category.currentIndexChanged.connect(self.filter_apps)
        page.addWidget(self.app_category)
        self.apps = QVBoxLayout()
        page.addLayout(self.apps)
        controls = QHBoxLayout()
        controls.addWidget(button('Atualizar catálogo', self.reload_catalog))
        controls.addWidget(button('Rever conexão', self.review_network))
        controls.addStretch()
        page.addLayout(controls)
        self.without_apps = button('Continuar sem instalar mais aplicativos', lambda: self.save_step(items=[]))
        page.addWidget(self.without_apps, alignment=Qt.AlignmentFlag.AlignLeft)
        page.addStretch()

    def make_summary(self):
        page = self.page()
        self.summary = heading('')
        self.summary.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        page.addWidget(self.summary)
        page.addStretch()

    def load(self):
        self.run('state', self.resume)

    def resume(self, value):
        self.state = value['state']
        self.live_checks = value.get('live_checks', {})
        self.suggested_device_name = value.get('suggested_device_name', '')
        self.first_incomplete = value['next']
        self.show_step(self.first_incomplete)

    def focus_step(self):
        widgets = (self.layout_choice, self.device_name, self.timezone, self.account_type, self.app_category, self.next)
        widgets[self.step].setFocus()

    def show_step(self, step):
        self.step = step
        self.pages.setCurrentIndex(step)
        self.error.clear()
        self.title.setText(TITLES[step])
        self.progress.setText(f'Etapa {step + 1} de {len(STEPS)}')
        self.illustration.set_step(step)
        self.next.setText('Concluir' if step == len(STEPS) - 1 else 'Avançar')
        self.import_profile.setVisible(step == 0 and self.first_incomplete == 0)
        self.export_profile.setVisible(step == 5)
        self.update_controls()
        self.focus_step()
        if step == 0:
            preferred = self.state.get('keyboard') or self.state.get('profile', {}).get('keyboard', 'br')
            row = list(KEYBOARDS).index(preferred) if preferred in KEYBOARDS else 0
            if self.layout_choice.currentRow() == row:
                self.preview_keyboard()
            else:
                self.layout_choice.setCurrentRow(row)
        elif step == 1:
            joined = self.state.get('ad_joined') or self.state.get('account', {}).get('mode') == 'ad'
            self.device_name.setReadOnly(bool(joined))
            if joined or not self.device_name.text():
                self.device_name.setText(self.state.get('device_name', self.suggested_device_name))
            self.reload_network()
        elif step == 2:
            self.run('timezones', self.load_timezones)
        elif step == 3:
            selected = self.state.get('account')
            draft = self.state.get('draft')
            ldap = self.state.get('ldap_draft')
            if selected:
                self.account_type.setCurrentIndex(self.account_type.findData(selected['mode']))
                self.account_status.setText(f"Conta verificada e pronta para entrar  {selected['login']}.")
            elif draft:
                self.username.setText(draft['username'])
                self.display_name.setText(draft['display'])
                self.account_status.setText('Informe novamente a senha para concluir a criação da conta iniciada.')
            elif ldap:
                self.account_type.setCurrentIndex(self.account_type.findData('ldap'))
                self.ldap_host.setText(ldap['host'])
                self.ldap_base.setText(ldap['base'])
                self.ldap_user.setText(ldap['username'])
                self.account_status.setText('Informe novamente a senha para concluir a configuração do diretório.')
            self.account_type.setEnabled(not (selected or draft or ldap))
            self.account_forms.setEnabled(not selected)
        elif step == 4:
            self.reload_catalog()
        elif step == 5:
            zone = self.state['timezone'].replace('_', ' ')
            layout = KEYBOARDS[self.state['keyboard']][0]
            labels = {row['id']: row['name'] for row in self.programs}
            apps = ', '.join(labels.get(item, item) for item in self.state['apps']) or 'Nenhuma seleção'
            checks = '  •  '.join(
                f'{CHECK_LABELS[key]} {("verificado" if result else "registrado com falha") if result is not None else "a conferir"}'
                for key, result in self.live_checks.items()
            )
            review = f'\n\nVerificações durante a instalação\n{checks}' if checks else ''
            device = f"\n\nComputador  {self.state['device_name']}" if 'device_name' in self.state else ''
            self.summary.setText(f"Teclado  {layout}\n\nFuso horário  {zone}\n\n"
                                 f"Conta  {self.state['account']['login']}{device}\n\nAplicativos  {apps}{review}\n\n"
                                 "Selecione Concluir e entre com a conta escolhida na tela de login.")

    def update_controls(self):
        idle = self.job is None
        self.back.setEnabled(idle and self.step > 0)
        self.next.setEnabled(idle and bool(self.state))
        self.restart.setEnabled(idle)
        self.import_profile.setEnabled(idle)
        self.export_profile.setEnabled(idle)
        self.pages.setEnabled(idle)
        self.indicator.setVisible(not idle)

    def run(self, operation, callback, **args):
        if self.job:
            return
        self.error.clear()
        job = Query(lambda: self.service(operation, **args), self)
        self.job = job
        self.update_controls()
        if operation == 'apps' and args.get('items'):
            self.update_progress.start()
        job.result.connect(lambda value: self.finished(job, callback, value))
        job.failed.connect(lambda error: self.failed(job, operation, error))
        job.finished.connect(job.deleteLater)
        job.start()

    def finished(self, job, callback, value):
        if self.job is job:
            self.job = None
            self.clear_progress()
            self.update_controls()
            callback(value)

    def failed(self, job, operation, error):
        if self.job is job:
            self.job = None
            self.clear_progress()
            self.update_controls()
            if operation == 'state':
                self.next.setEnabled(True)
                self.next.setText('Tentar novamente')
            elif operation == 'account':
                self.run('state', lambda value: self.account_retry(value, error))
                return
            self.error.setText(error or 'Não foi possível concluir a operação. Tente novamente.')

    def account_retry(self, value, error):
        self.state = value['state']
        self.first_incomplete = value['next']
        self.show_step(3)
        self.error.setText(error or 'Não foi possível criar a conta.')

    def clear_progress(self):
        self.update_progress.stop()
        self.indicator.setRange(0, 0)
        self.indicator.setFormat('%p%')

    def poll_apps(self):
        if self.progress_job:
            return
        job = Query(lambda: self.service('progress'), self)
        self.progress_job = job
        job.result.connect(self.app_progress)
        job.finished.connect(lambda: setattr(self, 'progress_job', None))
        job.finished.connect(job.deleteLater)
        job.start()

    def app_progress(self, status):
        if not status or not self.update_progress.isActive():
            return
        names = {row['id']: row['name'] for row in self.programs}
        name = names.get(status['app'], status['app'])
        self.indicator.setRange(0, status['total'])
        self.indicator.setValue(status['done'])
        self.indicator.setFormat(f"Instalando {name}  {status['done'] + 1} de {status['total']}")

    def preview_keyboard(self):
        selection = self.layout_choice.currentItem().data(Qt.ItemDataRole.UserRole)
        _, layout, variant = KEYBOARDS[selection]
        self.screen_keyboard.set_layout(selection)
        try:
            subprocess.run(['/usr/bin/setxkbmap', '-layout', layout, '-variant', variant],
                           capture_output=True, timeout=4, check=True)
        except (OSError, subprocess.SubprocessError):
            self.error.setText('Não foi possível aplicar o teclado nesta tela.')

    def reload_network(self):
        self.run('networks', self.load_networks)

    def load_networks(self, result):
        self.online = result['internet']
        self.networks.clear()
        self.networks.addItem('Selecione uma rede Wi-Fi', None)
        for network in result['wifi']:
            security = {'wpa-eap': 'Wi-Fi corporativo (802.1X)', '': 'Wi-Fi aberto'}.get(network['key'], 'Wi-Fi protegido')
            self.networks.addItem(f"{network['name']}  •  {security}  •  {network['strength']}%", network)
        self.network_status.setText(result['status'])
        self.update_wifi()

    def update_wifi(self):
        selection = self.networks.currentData()
        self.connect_wifi.setEnabled(bool(selection))
        self.wifi_form.setRowVisible(self.wifi_password, bool(selection and selection['key']))
        enterprise = bool(selection and selection['key'] == 'wpa-eap')
        for control in (self.wifi_method, self.wifi_identity, self.wifi_server, self.wifi_ca_row):
            self.wifi_form.setRowVisible(control, enterprise)
        self.wifi_password.clear()
        self.wifi_identity.clear()
        self.wifi_server.clear()
        self.wifi_method.setCurrentIndex(0)
        self.reset_wifi_ca()

    def reset_wifi_ca(self):
        self.wifi_ca = None
        self.wifi_ca_button.setText('Usar certificado da organização…')
        self.wifi_ca_button.setToolTip('A conexão usa as autoridades de certificação do sistema por padrão.')
        self.wifi_ca_default.hide()

    def choose_wifi_ca(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Certificado da organização', '',
                                             'Certificados (*.crt *.pem *.cer *.der);;Todos os arquivos (*)')
        if not path:
            return
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK), 'rb') as source:
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    raise ValueError
                certificate = source.read(WIFI_CA_LIMIT + 1)
                if not certificate or len(certificate) > WIFI_CA_LIMIT:
                    raise ValueError
        except (OSError, ValueError):
            self.error.setText('Selecione um certificado PEM ou DER de até 24 KiB.')
            return
        self.wifi_ca = base64.b64encode(certificate).decode('ascii')
        filename = Path(path).name
        self.wifi_ca_button.setText(filename if len(filename) <= 32 else filename[:29] + '…')
        self.wifi_ca_button.setToolTip(filename)
        self.wifi_ca_default.show()

    def connect_selected(self):
        selection = self.networks.currentData()
        if selection:
            password = self.wifi_password.text()
            self.wifi_password.clear()
            data = dict(device=selection['device'], access_point=selection['path'], password=password)
            if selection['key'] == 'wpa-eap':
                data['enterprise'] = dict(method=self.wifi_method.currentData(), identity=self.wifi_identity.text(),
                                          server=self.wifi_server.text(), ca=self.wifi_ca)
            self.run('wifi', self.load_networks, **data)

    def load_timezones(self, result):
        self.zones = result['zones']
        self.timezone.clear()
        self.timezone.addItems(self.zones)
        preferred = self.state.get('timezone') or self.state.get('profile', {}).get('timezone') or result['suggested']
        if preferred:
            self.timezone.setCurrentIndex(self.timezone.findText(preferred))
        else:
            self.timezone.setCurrentIndex(-1)
        self.time_status.setText(f"Fuso sugerido pela internet  {result['suggested']}. Confirme ou escolha outro."
                                 if result['suggested'] else 'Digite uma região ou cidade e selecione o fuso correspondente.')

    def load_apps(self, result):
        self.programs = result['apps']
        self.apps_status.setText('Escolha os aplicativos encontrados na Loja para instalar pela fonte APT.'
                                 if self.programs else 'O catálogo de instalação está indisponível nesta conexão. Você poderá usar a Loja depois.')
        self.app_category.clear()
        self.app_category.addItem('Todas as categorias', '')
        for category in sorted({row['category'] for row in self.programs}):
            self.app_category.addItem(category, category)
        if self.checked:
            self.app_selection = {row['id'] for control, row in self.checked if control.isChecked()}
        for control, _ in self.checked:
            self.apps.removeWidget(control)
            control.deleteLater()
        self.checked.clear()
        preselected = self.app_selection
        if preselected is None:
            preselected = self.state.get('requested_apps', self.state.get('profile', {}).get('apps', []))
        for row in self.programs:
            control = QCheckBox(f"{row['name']}  •  Debian / APT")
            control.setChecked(row['id'] in preselected)
            self.apps.addWidget(control)
            self.checked.append((control, row))
        self.app_category.setEnabled(bool(self.programs))

    def filter_apps(self):
        category = self.app_category.currentData()
        for control, row in self.checked:
            control.setVisible(not category or category == row['category'])

    def reload_catalog(self):
        self.run('catalog', self.load_apps)

    def review_network(self):
        self.return_to_apps = True
        self.show_step(1)

    def previous(self):
        if self.job is None and self.step:
            if self.step == 1:
                self.return_to_apps = False
            self.show_step(self.step - 1)

    def advance(self):
        if not self.state:
            self.load()
            return
        if self.step == 0:
            self.save_step(layout=self.layout_choice.currentItem().data(Qt.ItemDataRole.UserRole))
        elif self.step == 1:
            self.save_step(device_name=self.device_name.text())
        elif self.step == 2:
            self.save_step(zone=self.timezone.currentText())
        elif self.step == 3:
            if self.state.get('account'):
                self.show_step(4)
            elif self.account_type.currentData() == 'local':
                if self.local_password.text() != self.local_confirmation.text():
                    self.error.setText('As duas senhas precisam ser iguais.')
                    self.local_confirmation.setFocus()
                    return
                password = self.local_password.text()
                self.local_password.clear()
                self.local_confirmation.clear()
                self.save_step(mode='local', display=self.display_name.text(), username=self.username.text(), password=password)
            elif self.account_type.currentData() == 'ad':
                password = self.ad_admin_password.text()
                user_password = self.ad_user_password.text()
                self.ad_admin_password.clear()
                self.ad_user_password.clear()
                self.save_step(mode='ad', domain=self.domain.text(), admin=self.ad_admin.text(), password=password,
                               login=self.ad_user.text(), user_password=user_password)
            else:
                password = self.ldap_password.text()
                self.ldap_password.clear()
                self.save_step(mode='ldap', host=self.ldap_host.text(), base=self.ldap_base.text(),
                               login=self.ldap_user.text(), user_password=password)
        elif self.step == 4:
            self.save_step(items=[row['id'] for control, row in self.checked if control.isChecked()])
        else:
            self.run('finish', lambda _: self.title.setText('Abrindo a tela de login…'))

    def save_step(self, **data):
        def success(value):
            self.state = value['state']
            self.first_incomplete = value['next']
            next_step = 4 if self.step == 1 and self.return_to_apps else self.step + 1
            if self.step == 1:
                self.return_to_apps = False
            self.show_step(min(next_step, self.first_incomplete))
        self.run(STEPS[self.step], success, **data)

    def confirm_restart(self):
        if QMessageBox.question(self, 'Reiniciar o computador', 'O assistente retomará na primeira etapa incompleta. Reiniciar agora?') == QMessageBox.StandardButton.Yes:
            self.run('restart', lambda _: self.title.setText('Reiniciando…'))


def main():
    os.environ.setdefault('QT_LINUX_ACCESSIBILITY_ALWAYS_ON', '1')
    app = QApplication(sys.argv)
    app.setApplicationDisplayName('Configuração inicial do Linux BR')
    initialize()
    try:
        subprocess.run(['/usr/bin/xset', 's', 'off', '-dpms'], timeout=5, capture_output=True)
    except (OSError, subprocess.SubprocessError):
        pass
    window = Wizard()
    window.setGeometry(app.primaryScreen().geometry())
    window.showFullScreen()
    return app.exec()


if __name__ == '__main__':
    raise SystemExit(main())
