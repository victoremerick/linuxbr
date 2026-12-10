"""Collect a local performance session and display the measured distribution."""

from datetime import datetime
import math
from pathlib import Path
import shutil

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QApplication, QComboBox, QDialog, QDialogButtonBox, QFileDialog, QFormLayout,
                             QHeaderView, QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QSpinBox,
                             QTabWidget, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from desktop_jobs import Query
from game_performance import DURATION_MIN, DURATION_MAX, launch_option, logs, prepare, report


class GamePerformance(QDialog):
    def __init__(self, game, graphics='', parent=None):
        super().__init__(parent)
        self.game = game['id']
        self.graphics = graphics
        self.pending = None
        self.job = None
        self.setWindowTitle('Desempenho do jogo')
        self.setWindowIcon(QIcon.fromTheme('utilities-system-monitor'))
        self.resize(750, 530)
        outer = QVBoxLayout(self)
        game_name = QLabel(game['name'])
        game_name.setTextFormat(Qt.TextFormat.PlainText)
        outer.addWidget(game_name)
        self.tabs = QTabWidget()
        outer.addWidget(self.tabs, 1)
        collect, analysis = QWidget(), QWidget()
        self.tabs.addTab(collect, 'Preparar medição')
        self.tabs.addTab(analysis, 'Resultados')
        setup = QVBoxLayout(collect)
        self.instructions = QLabel('Na Steam nativa, abra as propriedades do jogo, cole a opção de inicialização e inicie o jogo. '
                                   'A opção mede uma única execução e mantém os registros neste computador.')
        self.instructions.setWordWrap(True)
        setup.addWidget(self.instructions)
        form = QFormLayout()
        self.seconds = QSpinBox()
        self.seconds.setRange(DURATION_MIN, DURATION_MAX)
        self.seconds.setValue(120)
        self.seconds.setSuffix(' segundos')
        form.addRow('&Duração da medição', self.seconds)
        setup.addLayout(form)
        start = QPushButton(QIcon.fromTheme('media-record'), 'Preparar próxima execução')
        start.setEnabled(shutil.which('mangohud') is not None)
        start.clicked.connect(self.prepare_recording)
        setup.addWidget(start)
        if not start.isEnabled():
            self.instructions.setText('Instale o MangoHud para medir uma sessão. Você já pode analisar um registro CSV existente.')
        self.option = QPlainTextEdit()
        self.option.setReadOnly(True)
        self.option.setAccessibleName('Opção de inicialização da Steam')
        self.option.setMaximumHeight(120)
        setup.addWidget(self.option)
        row = QHBoxLayout()
        self.copy = QPushButton(QIcon.fromTheme('edit-copy'), 'Copiar opção')
        self.copy.setEnabled(False)
        self.copy.clicked.connect(lambda: QApplication.clipboard().setText(self.option.toPlainText()))
        row.addWidget(self.copy)
        self.cancel = QPushButton('Cancelar medição preparada')
        self.cancel.setEnabled(False)
        self.cancel.clicked.connect(self.clear_pending)
        row.addWidget(self.cancel)
        row.addStretch()
        setup.addLayout(row)
        setup.addStretch()

        content = QVBoxLayout(analysis)
        controls = QHBoxLayout()
        self.results = QComboBox()
        self.results.setAccessibleName('Medição salva')
        controls.addWidget(self.results, 1)
        refresh = QPushButton(QIcon.fromTheme('view-refresh'), 'Atualizar lista')
        refresh.clicked.connect(self.refresh)
        controls.addWidget(refresh)
        open_file = QPushButton(QIcon.fromTheme('document-open'), 'Abrir CSV…')
        open_file.clicked.connect(self.open_log)
        controls.addWidget(open_file)
        content.addLayout(controls)
        self.summary = QLabel()
        self.summary.setTextFormat(Qt.TextFormat.PlainText)
        self.summary.setWordWrap(True)
        content.addWidget(self.summary)
        self.chart = QTableWidget(0, 3)
        self.chart.setAccessibleName('Distribuição dos tempos de quadro')
        self.chart.setHorizontalHeaderLabels(['Tempo de quadro', 'Amostras', 'Distribuição'])
        self.chart.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.chart.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.chart.verticalHeader().hide()
        content.addWidget(self.chart)
        self.resources = QLabel()
        self.resources.setTextFormat(Qt.TextFormat.PlainText)
        self.resources.setWordWrap(True)
        content.addWidget(self.resources)
        self.results.currentIndexChanged.connect(self.select_log)
        self.tabs.currentChanged.connect(self.refresh_results)

        footer = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        footer.rejected.connect(self.reject)
        outer.addWidget(footer)
        self.refresh()

    def prepare_recording(self):
        try:
            self.clear_pending()
            self.pending = prepare(self.game, self.seconds.value())
            self.option.setPlainText(launch_option(self.game, self.pending['token'], self.graphics))
            self.copy.setEnabled(True)
            self.cancel.setEnabled(True)
        except (OSError, ValueError) as error:
            self.instructions.setText(str(error))

    def clear_pending(self):
        if self.pending is not None:
            (self.pending['path'] / 'ready').unlink(missing_ok=True)
        self.pending = None
        self.option.clear()
        self.copy.setEnabled(False)
        self.cancel.setEnabled(False)

    def refresh_results(self, index):
        if index == 1:
            self.refresh()

    def refresh(self):
        current = self.results.currentData()
        self.results.blockSignals(True)
        self.results.clear()
        self.results.addItem('Selecione uma medição')
        for path in logs(self.game):
            date = datetime.fromtimestamp(path.stat().st_mtime).strftime('%d/%m/%Y %H:%M:%S')
            self.results.addItem(f'{date} · {path.name}', str(path))
        self.results.setCurrentIndex(max(0, self.results.findData(current)))
        self.results.blockSignals(False)

    def select_log(self):
        if path := self.results.currentData():
            self.analyze(path)

    def open_log(self):
        path, _ = QFileDialog.getOpenFileName(self, 'Abrir medição MangoHud', str(Path.home()), 'Registros CSV (*.csv)')
        if path:
            self.analyze(path)

    def analyze(self, path):
        if self.job is not None:
            return
        self.summary.setText('Analisando a medição…')
        self.chart.setRowCount(0)
        self.resources.clear()
        self.results.setEnabled(False)
        self.job = Query(lambda: report(path), self)
        self.job.result.connect(self.show_results)
        self.job.failed.connect(self.summary.setText)
        self.job.finished.connect(self.finished)
        self.job.start()

    def show_results(self, values):
        self.summary.setText(f"{values['frames']} amostras · mediana {values['median']:.1f} ms · média {values['mean']:.1f} ms\n"
                             f"Percentil 95 {values['p95']:.1f} ms · percentil 99 {values['p99']:.1f} ms · "
                             f"{values['dropped']} amostras acima de 33,3 ms")
        self.chart.setRowCount(len(values['distribution']))
        for row, (low, high, count) in enumerate(values['distribution']):
            bounds = f'Acima de {low:.1f} ms' if math.isinf(high) else f'{low:.1f} – {high:.1f} ms'
            for column, value in enumerate((bounds, str(count), f"{100 * count / values['frames']:.1f}%")):
                self.chart.setItem(row, column, QTableWidgetItem(value))
        labels = {'cpu_load': 'Uso de CPU', 'gpu_load': 'Uso de GPU', 'cpu_temp': 'Temperatura da CPU', 'gpu_temp': 'Temperatura da GPU'}
        details = [f"GPU registrada · {values['system']['gpu']}"] if values['system'].get('gpu') else []
        for key, (average, maximum) in values['resources'].items():
            unit = '%' if key.endswith('_load') else '°C'
            details.append(f'{labels[key]} · média {average:.1f} {unit} · pico {maximum:.1f} {unit}')
        self.resources.setText('\n'.join(details))

    def finished(self):
        self.job.deleteLater()
        self.job = None
        self.results.setEnabled(True)

    def reject(self):
        if self.job is None:
            super().reject()
