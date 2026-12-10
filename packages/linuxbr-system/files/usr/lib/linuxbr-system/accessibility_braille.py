"""Detect a Braille display and run a temporary language and key test."""
import subprocess
import sys

from PyQt6.QtCore import QTimer, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QApplication, QComboBox, QDialog, QFormLayout, QHBoxLayout,
                             QLineEdit, QListWidget, QVBoxLayout)

from desktop_productivity import desktop_state
from file_tools import message, plain_label
from file_workflows import button
from visual_style import BUTTONS


LANGUAGES = {
    'Português': {
        'pt.tbl': 'Português literário',
        'pt-pt-g1.utb': 'Português sem contrações',
        'pt-pt-comp8.ctb': 'Português de computador · 8 pontos',
    },
    'Espanhol': {'es.tbl': 'Espanhol literário', 'es-g2.ctb': 'Espanhol com contrações'},
    'Inglês': {'en-us-g1.ctb': 'Inglês sem contrações', 'en-us-g2.ctb': 'Inglês com contrações'},
}


def apis():
    try:
        import brlapi
        import louis
    except ImportError as error:
        raise ValueError('Instale o suporte a Braille com os pacotes brltty, python3-brlapi e python3-louis.') from error
    return brlapi, louis


def translate(module, table, text):
    names = {key for tables in LANGUAGES.values() for key in tables}
    if table not in names or not text.strip() or len(text) > 500:
        raise ValueError('Escolha uma tabela e uma frase de até 500 caracteres.')
    output = module.translateString([table], text.strip(), mode=module.ucBrl | module.dotsIO)
    if not output or any(not 0x2800 <= ord(char) <= 0x28ff for char in output):
        raise ValueError('A tabela não pôde traduzir a frase em braille.')
    return output


def display_name(module, connection):
    try:
        name = connection.getParameter(module.PARAM_DEVICE_MODEL, 0, module.PARAMF_GLOBAL)
    except (AttributeError, module.OperationError):
        name = ''
    return name or connection.driverName or 'Terminal braille'


class BrailleTrial:
    def __init__(self, module, connection, translated):
        self.module, self.connection = module, connection
        self.width, self.height = self.connection.displaySize
        self.capacity = self.width * self.height
        self.offset, self.translated, self.owned = 0, translated, False
        if not 1 <= self.capacity <= 1280:
            raise ValueError('Nenhuma linha Braille com células disponíveis foi identificada.')

    def start(self):
        self.connection.enterTtyMode()
        self.owned = True
        self.show()

    def show(self):
        chars = self.translated[self.offset:self.offset + self.capacity]
        dots = bytes(ord(char) - 0x2800 for char in chars)
        self.connection.writeDots(dots.ljust(self.capacity, b'\0'))
        return chars

    def advance(self, direction):
        last_page = (len(self.translated) - 1) // self.capacity * self.capacity
        self.offset = min(last_page, max(0, self.offset + direction * self.capacity))
        return self.show()

    def key(self):
        code = self.connection.readKey(wait=False)
        if code is None:
            return None
        meaning = self.module.expandKeyCode(code)
        full_code = meaning.get('command', 0)
        if (code & self.module.KEY_CODE_MASK) == self.module.KEY_CMD_FWINLT or full_code == self.module.KEY_CMD_FWINLT:
            return 'Janela braille anterior', self.advance(-1)
        if (code & self.module.KEY_CODE_MASK) == self.module.KEY_CMD_FWINRT or full_code == self.module.KEY_CMD_FWINRT:
            return 'Próxima janela braille', self.advance(1)
        try:
            name = self.connection.getParameter(self.module.PARAM_COMMAND_KEYCODE_NAME, code, self.module.PARAMF_GLOBAL)
        except (AttributeError, self.module.OperationError):
            name = f'{code:#x}'
        return str(name), self.show()

    def close(self):
        try:
            if self.owned:
                self.connection.leaveTtyMode()
        finally:
            self.owned = False
            self.connection.closeConnection()


class BraillePanel(QDialog):
    def __init__(self, store=None):
        super().__init__()
        self.store = store or desktop_state()
        self.active = None
        self.setWindowTitle('Linha Braille')
        self.setWindowIcon(QIcon.fromTheme('preferences-desktop-accessibility'))
        self.resize(670, 490)
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label('Conecte uma linha Braille e confira a tradução e os comandos antes de usar o dispositivo no leitor de tela.'))
        form = QFormLayout()
        self.language = QComboBox()
        self.language.addItems(LANGUAGES.keys())
        self.language.currentTextChanged.connect(self.load_tables)
        form.addRow('Idioma', self.language)
        self.table = QComboBox()
        form.addRow('Tabela Braille', self.table)
        self.phrase = QLineEdit('Leitura em português')
        self.phrase.setMaxLength(500)
        form.addRow('Frase de teste', self.phrase)
        layout.addLayout(form)
        self.device = plain_label('Dispositivo ainda não conferido.')
        layout.addWidget(self.device)
        self.dots = plain_label('')
        self.dots.setAccessibleName('Prévia das células Braille')
        self.dots.setStyleSheet('font-size: 26px')
        layout.addWidget(self.dots)
        self.commands = QListWidget()
        self.commands.setAccessibleName('Comandos recebidos durante o teste')
        layout.addWidget(self.commands, 1)
        row = QHBoxLayout()
        row.addWidget(button('Detectar linha', 'view-refresh', self.detect))
        self.start_button = button('Iniciar teste', 'media-playback-start', self.start)
        self.stop_button = button('Encerrar teste', 'media-playback-stop', self.stop)
        row.addWidget(self.start_button)
        row.addWidget(self.stop_button)
        row.addStretch(1)
        row.addWidget(button('Próximo trecho', 'go-next', self.advance))
        layout.addLayout(row)
        tools = QHBoxLayout()
        tools.addWidget(button('Salvar idioma e tabela', 'document-save', self.save))
        tools.addWidget(button('Preferências do leitor de tela…', 'preferences-desktop-accessibility', self.orca))
        tools.addStretch(1)
        tools.addWidget(button('Fechar', 'window-close', self.close))
        layout.addLayout(tools)
        self.ticker = QTimer(self)
        self.ticker.setInterval(100)
        self.ticker.timeout.connect(self.read)
        preference = self.store.read().get('braille', {})
        choice = self.language.findText(preference.get('language', 'Português'))
        self.language.setCurrentIndex(max(0, choice))
        self.load_tables(self.language.currentText())
        table = self.table.findData(preference.get('table', 'pt.tbl'))
        self.table.setCurrentIndex(max(0, table))
        self.stop_button.setEnabled(False)

    def load_tables(self, language):
        self.table.clear()
        for key, name in LANGUAGES[language].items():
            self.table.addItem(name, key)

    def detect(self):
        if self.active:
            return
        try:
            module, _ = apis()
            connection = module.Connection()
            try:
                width, height = connection.displaySize
                if min(width, height) == 0:
                    raise ValueError('O serviço Braille respondeu, mas não encontrou uma linha conectada.')
                self.device.setText(f'{display_name(module, connection)} · {width} × {height} células')
            finally:
                connection.closeConnection()
        except Exception as error:
            self.show_error(error)

    def show_error(self, error):
        self.device.setText('A linha Braille não está disponível. ' + str(error))

    def start(self):
        connection = None
        try:
            module, translate_module = apis()
            text = translate(translate_module, self.table.currentData(), self.phrase.text())
            self.dots.setText(text)
            connection = module.Connection()
            self.active = BrailleTrial(module, connection, text)
            self.active.start()
            self.commands.clear()
            self.device.setText(f'{display_name(module, connection)} · teste ativo')
            self.start_button.setEnabled(False)
            self.stop_button.setEnabled(True)
            self.ticker.start()
        except Exception as error:
            if connection and not self.active:
                connection.closeConnection()
            self.stop()
            self.show_error(error)

    def read(self):
        try:
            if self.active and (result := self.active.key()):
                command, preview = result
                self.dots.setText(preview)
                self.commands.addItem(command)
                while self.commands.count() > 40:
                    self.commands.takeItem(0)
                self.commands.scrollToBottom()
        except Exception as error:
            self.stop()
            self.show_error(error)

    def advance(self):
        if self.active:
            try:
                self.dots.setText(self.active.advance(1))
            except Exception as error:
                self.stop()
                self.show_error(error)

    def stop(self):
        self.ticker.stop()
        if self.active is not None:
            try:
                self.active.close()
            except Exception:
                pass
            self.active = None
            self.device.setText('Teste encerrado. A linha está disponível para o leitor de tela.')
        self.start_button.setEnabled(True)
        self.stop_button.setEnabled(False)

    def save(self):
        with self.store.update() as data:
            data['braille'] = {'language': self.language.currentText(), 'table': self.table.currentData()}
        self.device.setText('Idioma e tabela de teste guardados.')

    def orca(self):
        self.stop()
        try:
            subprocess.Popen(['/usr/bin/orca', '--setup'], start_new_session=True)
        except OSError as error:
            message(self, 'Leitor de tela', str(error), warning=True)

    def done(self, result):
        self.stop()
        super().done(result)


def main():
    app = QApplication([sys.argv[0]])
    app.setDesktopFileName('linuxbr-braille-settings')
    app.setStyleSheet(BUTTONS)
    try:
        BraillePanel().exec()
    except (OSError, ValueError) as error:
        message(None, 'Linha Braille', str(error), warning=True)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
