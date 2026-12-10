"""Schedule private local reminders from events shown in the Plasma calendar."""
import argparse
from datetime import datetime
from html import escape
import subprocess
import sys
import time
from uuid import uuid4

from PyQt6.QtCore import QDateTime, Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import QApplication, QDateTimeEdit, QDialog, QFormLayout, QHBoxLayout, QLineEdit, QListWidget, QListWidgetItem, QVBoxLayout

from desktop_productivity import desktop_state, valid_token
from file_tools import message, plain_label
from file_workflows import button
from visual_style import BUTTONS


SERVICE = 'linuxbr-calendar-reminders.timer'


class Reminders:
    def __init__(self, state=None):
        self.state = state or desktop_state()

    def pending(self):
        entries = self.state.read().get('calendar_reminders', {})
        return sorted(entries.items(), key=lambda entry: entry[1]['when'])

    def schedule(self, title, when, now=None):
        title = ' '.join(title.split())[:160]
        now = int(time.time()) if now is None else now
        if not title or type(when) is not int or when <= now or when > now + 5 * 366 * 86400:
            raise ValueError('Informe o assunto e um horário futuro para o lembrete.')
        with self.state.update() as value:
            reminders = value.setdefault('calendar_reminders', {})
            if len(reminders) >= 1024:
                raise ValueError('Remova um lembrete antigo para adicionar outro.')
            identifier = uuid4().hex
            reminders[identifier] = {'title': title, 'when': when}
            return identifier

    def remove(self, identifier):
        with self.state.update() as value:
            value.setdefault('calendar_reminders', {}).pop(valid_token(identifier), None)

    def deliver(self, send, now=None):
        now = int(time.time()) if now is None else now
        delivered = 0
        with self.state.update() as value:
            reminders = value.setdefault('calendar_reminders', {})
            for key, item in list(reminders.items()):
                if item['when'] <= now and send(item):
                    del reminders[key]
                    delivered += 1
        return delivered


def notify(item):
    result = subprocess.run(['/usr/bin/notify-send', '--app-name=Agenda Linux BR', '--icon=view-calendar-agenda',
                             '--hint=string:category:x-linuxbr.alarm.reminder', '--', 'Lembrete da agenda', escape(item['title'])],
                            timeout=10, capture_output=True, check=False)
    return result.returncode == 0


def ensure_timer():
    result = subprocess.run(['/usr/bin/systemctl', '--user', 'enable', '--now', SERVICE], capture_output=True,
                            text=True, timeout=12, check=False)
    if result.returncode:
        raise ValueError('O relógio de lembretes da sessão não está disponível.')


class ReminderPanel(QDialog):
    def __init__(self, moment=None, title='', reminders=None):
        super().__init__()
        self.reminders = reminders or Reminders()
        self.setWindowTitle('Lembretes da agenda')
        self.setWindowIcon(QIcon.fromTheme('view-calendar-agenda'))
        self.resize(630, 420)
        layout = QVBoxLayout(self)
        layout.addWidget(plain_label('A agenda do relógio mostra os compromissos configurados. Agende aqui as notificações da sua sessão.'))
        form = QFormLayout()
        self.subject = QLineEdit(title)
        self.subject.setPlaceholderText('Assunto')
        self.subject.setMaxLength(160)
        form.addRow('Assunto', self.subject)
        now = QDateTime.currentDateTime()
        initial = QDateTime.fromSecsSinceEpoch(moment).addSecs(-600) if moment else now.addSecs(1800)
        self.date = QDateTimeEdit(max(initial, now.addSecs(60)))
        self.date.setMinimumDateTime(now)
        self.date.setDisplayFormat('dd/MM/yyyy HH:mm')
        self.date.setCalendarPopup(True)
        form.addRow('Avisar em', self.date)
        layout.addLayout(form)
        self.items = QListWidget()
        self.items.setAccessibleName('Lembretes programados')
        layout.addWidget(self.items, 1)
        row = QHBoxLayout()
        row.addWidget(button('Programar lembrete', 'appointment-new', self.add))
        row.addWidget(button('Remover selecionado', 'edit-delete', self.remove))
        row.addStretch(1)
        row.addWidget(button('Fechar', 'window-close', self.close))
        layout.addLayout(row)
        self.status = plain_label('')
        layout.addWidget(self.status)
        self.refresh()

    def refresh(self):
        self.items.clear()
        for key, reminder in self.reminders.pending():
            local = datetime.fromtimestamp(reminder['when']).strftime('%d/%m/%Y às %H:%M')
            item = QListWidgetItem(f"{local} · {reminder['title']}")
            item.setData(Qt.ItemDataRole.UserRole, key)
            self.items.addItem(item)

    def add(self):
        try:
            ensure_timer()
            self.reminders.schedule(self.subject.text(), self.date.dateTime().toSecsSinceEpoch())
            self.subject.clear()
            self.refresh()
            self.status.setText('Lembrete programado.')
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            message(self, 'Lembretes da agenda', str(error), warning=True)

    def remove(self):
        if item := self.items.currentItem():
            self.reminders.remove(item.data(Qt.ItemDataRole.UserRole))
            self.refresh()
            self.status.setText('Lembrete removido.')


def main():
    parser = argparse.ArgumentParser(description='Lembretes da agenda')
    parser.add_argument('--entregar', action='store_true')
    parser.add_argument('moment', nargs='?', type=int)
    parser.add_argument('title', nargs='?', default='')
    args = parser.parse_args()
    if args.entregar:
        Reminders().deliver(notify)
        return 0
    app = QApplication([sys.argv[0]])
    app.setDesktopFileName('linuxbr-calendar-reminders')
    app.setStyleSheet(BUTTONS)
    ReminderPanel(args.moment, args.title).exec()
    return 0


if __name__ == '__main__':
    sys.exit(main())
