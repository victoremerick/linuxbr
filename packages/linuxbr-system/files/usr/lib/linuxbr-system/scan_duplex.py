#!/usr/bin/python3
"""Acquire, review and combine front and back pages in a local PDF."""
from dataclasses import dataclass, replace
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from PyQt6.QtCore import QIODevice, QRectF, QSaveFile, QSize, Qt
from PyQt6.QtGui import QIcon, QImageReader, QPageSize, QPainter, QPdfWriter, QPixmap, QTransform
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QDialog, QFileDialog, QFormLayout, QHBoxLayout, QLabel, QListWidget,
    QMessageBox, QPushButton, QVBoxLayout,
)

from desktop_jobs import Query


SCANIMAGE = '/usr/bin/scanimage'
MAX_PAGES = 200


@dataclass(frozen=True)
class Page:
    path: Path
    label: str
    angle: int = 0


def sane_environment():
    return dict(os.environ, LC_ALL='C')


def scanners():
    result = subprocess.run([SCANIMAGE, '--formatted-device-list', '%d\t%v %m\n'], env=sane_environment(),
                            text=True, capture_output=True, timeout=30, check=True)
    found = []
    for row in result.stdout.splitlines():
        identity, divider, title = row.partition('\t')
        if divider and identity and len(identity) <= 350 and all(c.isprintable() for c in identity):
            found.append((title.strip() or identity, identity))
    return found


def sources(usage):
    match = re.search(r'^\s*--source\s+([\w| /_.()+-]+?)(?:\s+\[|$)', usage, re.M)
    if match is None:
        return ()
    return tuple(value.strip() for value in match[1].split('|') if value.strip())


def duplex_options(usage):
    available = sources(usage)
    selected = next((name for name in available
                    if re.search(r'\b(?:duplex|double.sided|both.sides|two.sided)\b', name, re.I)), '')
    if selected:
        return ('--source=' + selected,)
    if re.search(r'^\s*--duplex\s*\[?\s*=?(?:\(|yes\|no)', usage, re.M | re.I):
        feeder = next((name for name in available if re.search(r'\b(?:ADF|feeder)\b', name, re.I)), '')
        return (('--source=' + feeder,) if feeder else ()) + ('--duplex=yes',)
    return ()


def device_duplex_options(device):
    result = subprocess.run([SCANIMAGE, '--device-name=' + device, '--help'], env=sane_environment(),
                            text=True, capture_output=True, timeout=18, check=True)
    return duplex_options(result.stdout + '\n' + result.stderr)


def image_for(page, preview=None):
    reader = QImageReader(str(page.path))
    reader.setAutoTransform(True)
    if preview:
        full = reader.size()
        if full.isValid() and (full.width() > preview.width() or full.height() > preview.height()):
            reader.setScaledSize(full.scaled(preview, Qt.AspectRatioMode.KeepAspectRatio))
    image = reader.read()
    if image.isNull():
        raise ValueError(f'Não foi possível ler a página {page.label}.')
    return image.transformed(QTransform().rotate(page.angle)) if page.angle else image


def acquire(device, side, directory, limit):
    if not isinstance(device, str) or not device or len(device) > 350 or not device.isprintable():
        raise ValueError('Selecione um scanner válido.')
    if side not in ('Frente', 'Verso', 'Frente e verso') or not 1 <= limit <= MAX_PAGES:
        raise ValueError('Escolha o modo e verifique o limite de páginas.')
    command = [SCANIMAGE, '--device-name=' + device, '--format=png']
    if side == 'Frente e verso':
        duplex = device_duplex_options(device)
        if not duplex:
            raise ValueError('O scanner não anunciou duplex. Digitalize a frente e o verso em duas etapas.')
        command += [*duplex, '--batch=pagina-%04d.png', '--batch-count=' + str(limit)]
        result = subprocess.run(command, cwd=directory, env=sane_environment(), capture_output=True, timeout=480)
        produced = sorted(directory.glob('pagina-*.png'))
        if result.returncode not in (0, 7) or not produced or len(produced) > limit:
            raise ValueError('O alimentador não terminou a digitalização. Confira se há papel e tente novamente.')
        pages = [Page(path, ('Frente' if i % 2 == 0 else 'Verso') + f' · folha {i // 2 + 1}')
                 for i, path in enumerate(produced)]
    else:
        destination = directory / 'pagina.png'
        with destination.open('xb') as output:
            result = subprocess.run(command, stdout=output, stderr=subprocess.PIPE,
                                    env=sane_environment(), timeout=120)
        if result.returncode or not destination.stat().st_size:
            raise ValueError('Não foi possível digitalizar a página. Confira se o scanner está pronto.')
        pages = [Page(destination, side)]
    for page in pages:
        image_for(page, QSize(200, 200))
    return pages


def write_pdf(pages, destination):
    if not 1 <= len(pages) <= MAX_PAGES:
        raise ValueError('Adicione pelo menos uma página ao PDF.')
    document = QSaveFile(str(destination))
    document.setDirectWriteFallback(False)
    if not document.open(QIODevice.OpenModeFlag.WriteOnly):
        raise OSError('Não foi possível preparar o arquivo PDF.')
    writer = QPdfWriter(document)
    writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
    writer.setResolution(150)
    writer.setCreator('Linux BR')
    painter = QPainter()
    try:
        if not painter.begin(writer):
            raise OSError('Não foi possível gravar o PDF.')
        for index, page in enumerate(pages):
            if index and not writer.newPage():
                raise OSError('Não foi possível criar uma página do PDF.')
            image = image_for(page)
            size = image.size().scaled(writer.width(), writer.height(), Qt.AspectRatioMode.KeepAspectRatio)
            left = (writer.width() - size.width()) / 2
            top = (writer.height() - size.height()) / 2
            painter.fillRect(QRectF(0, 0, writer.width(), writer.height()), Qt.GlobalColor.white)
            painter.drawImage(QRectF(left, top, size.width(), size.height()), image)
    except (OSError, ValueError):
        painter.end()
        del writer
        document.cancelWriting()
        raise
    painter.end()
    del writer
    if not document.commit():
        raise OSError('Não foi possível concluir o PDF.')


class Window(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle('Digitalizar frente e verso')
        self.setWindowIcon(QIcon.fromTheme('scanner'))
        self.resize(960, 680)
        self.scratch = tempfile.TemporaryDirectory(prefix='linuxbr-digitalizacao-')
        self.pages = []
        self.job = None
        body = QVBoxLayout(self)
        intro = QLabel('Digitalize pelo alimentador duplex ou capture cada lado. Confira a ordem e a orientação antes de salvar.')
        intro.setWordWrap(True)
        body.addWidget(intro)
        form = QFormLayout()
        self.device = QComboBox()
        self.device.setAccessibleName('Scanner')
        field = QHBoxLayout()
        field.addWidget(self.device, 1)
        self.detect = QPushButton(QIcon.fromTheme('view-refresh'), 'Detectar scanners')
        self.detect.clicked.connect(self.refresh)
        field.addWidget(self.detect)
        form.addRow('Scanner', field)
        body.addLayout(form)
        row = QHBoxLayout()
        self.scan_buttons = []
        for label, side, icon in [('Digitalizar frente', 'Frente', 'scanner'),
                                  ('Digitalizar verso', 'Verso', 'document-page-setup'),
                                  ('Digitalizar duplex', 'Frente e verso', 'view-page-side-by-side')]:
            button = QPushButton(QIcon.fromTheme(icon), label)
            button.clicked.connect(lambda _=False, value=side: self.scan(value))
            self.scan_buttons.append(button)
            row.addWidget(button)
        self.import_button = QPushButton(QIcon.fromTheme('document-import'), 'Importar imagens…')
        self.import_button.clicked.connect(self.import_pages)
        row.addWidget(self.import_button)
        body.addLayout(row)
        content = QHBoxLayout()
        self.listing = QListWidget()
        self.listing.setAccessibleName('Ordem das páginas no PDF')
        self.listing.currentRowChanged.connect(self.show_page)
        content.addWidget(self.listing, 1)
        self.preview = QLabel('As páginas aparecem aqui.')
        self.preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.setMinimumSize(350, 320)
        self.preview.setAccessibleName('Prévia da página selecionada')
        self.preview.setStyleSheet('background:palette(base);border:1px solid palette(mid);border-radius:6px')
        content.addWidget(self.preview, 2)
        body.addLayout(content, 1)
        actions = QHBoxLayout()
        self.edit_buttons = []
        for label, icon, action in [('Subir', 'go-up', lambda: self.move(-1)), ('Descer', 'go-down', lambda: self.move(1)),
                                    ('Girar', 'object-rotate-right', self.rotate), ('Remover', 'edit-delete', self.remove)]:
            button = QPushButton(QIcon.fromTheme(icon), label)
            button.clicked.connect(action)
            self.edit_buttons.append(button)
            actions.addWidget(button)
        actions.addStretch()
        self.save_button = QPushButton(QIcon.fromTheme('application-pdf'), 'Salvar PDF…')
        self.save_button.clicked.connect(self.save)
        actions.addWidget(self.save_button)
        body.addLayout(actions)
        self.status = QLabel()
        self.status.setTextFormat(Qt.TextFormat.PlainText)
        self.status.setWordWrap(True)
        body.addWidget(self.status)
        self.refresh()

    def run_job(self, label, callback, completed):
        if self.job is not None:
            return
        job = self.job = Query(callback, self)
        job.result.connect(completed)
        job.failed.connect(self.status.setText)
        job.finished.connect(self.finished)
        job.finished.connect(job.deleteLater)
        self.status.setText(label)
        self.buttons()
        job.start()

    def finished(self):
        self.job = None
        self.buttons()

    def refresh(self):
        self.run_job('Detectando scanners…', scanners, self.load_scanners)

    def load_scanners(self, values):
        previous = self.device.currentData()
        self.device.clear()
        for title, key in values:
            self.device.addItem(title, key)
        self.device.setCurrentIndex(max(0, self.device.findData(previous)))
        self.status.setText('Selecione o modo de digitalização.' if values else
                            'Nenhum scanner disponível. Você pode importar imagens de frente e verso.')

    def scan(self, side):
        selected = self.device.currentData()
        if selected and len(self.pages) < MAX_PAGES:
            stage = Path(tempfile.mkdtemp(prefix='páginas-', dir=self.scratch.name))
            remaining = MAX_PAGES - len(self.pages)
            self.run_job('Digitalizando as páginas…', lambda: acquire(selected, side, stage, remaining), self.add_pages)

    def add_pages(self, values):
        if len(values) + len(self.pages) > MAX_PAGES:
            self.status.setText(f'O documento pode reunir até {MAX_PAGES} páginas.')
            return
        start = len(self.pages)
        self.pages.extend(values)
        self.load_pages(start)
        self.status.setText(f'{len(self.pages)} páginas no documento.')

    def import_pages(self):
        files, _ = QFileDialog.getOpenFileNames(self, 'Importar imagens de páginas', '',
                                               'Imagens (*.png *.jpg *.jpeg *.tif *.tiff *.bmp);;Todos os arquivos (*)')
        if not files:
            return
        if len(files) + len(self.pages) > MAX_PAGES:
            self.status.setText(f'O documento pode reunir até {MAX_PAGES} páginas.')
            return
        def load():
            pages = [Page(Path(filename), Path(filename).name) for filename in files]
            for page in pages:
                image_for(page, QSize(200, 200))
            return pages
        self.run_job('Conferindo as imagens…', load, self.add_pages)

    def load_pages(self, index):
        self.listing.blockSignals(True)
        self.listing.clear()
        for number, page in enumerate(self.pages, 1):
            self.listing.addItem(f'{number:02d}  {page.label}' + (f' · {page.angle}°' if page.angle else ''))
        self.listing.setCurrentRow(min(index, len(self.pages) - 1))
        self.listing.blockSignals(False)
        self.show_page()

    def show_page(self):
        index = self.listing.currentRow()
        self.preview.clear()
        if 0 <= index < len(self.pages):
            try:
                image = image_for(self.pages[index], QSize(680, 680))
                pixmap = QPixmap.fromImage(image).scaled(self.preview.size(), Qt.AspectRatioMode.KeepAspectRatio,
                                                         Qt.TransformationMode.SmoothTransformation)
                self.preview.setPixmap(pixmap)
            except ValueError as error:
                self.preview.setText(str(error))
        else:
            self.preview.setText('As páginas aparecem aqui.')
        self.buttons()

    def buttons(self):
        idle = self.job is None
        index = self.listing.currentRow()
        for button in self.scan_buttons:
            button.setEnabled(idle and self.device.currentData() is not None and len(self.pages) < MAX_PAGES)
        for button in (self.detect, self.import_button):
            button.setEnabled(idle)
        self.save_button.setEnabled(idle and bool(self.pages))
        for button, allowed in zip(self.edit_buttons, (index > 0, 0 <= index < len(self.pages) - 1, index >= 0, index >= 0)):
            button.setEnabled(idle and allowed)

    def move(self, offset):
        origin = self.listing.currentRow()
        target = origin + offset
        if 0 <= origin < len(self.pages) and 0 <= target < len(self.pages):
            self.pages.insert(target, self.pages.pop(origin))
            self.load_pages(target)

    def rotate(self):
        index = self.listing.currentRow()
        if 0 <= index < len(self.pages):
            self.pages[index] = replace(self.pages[index], angle=(self.pages[index].angle + 90) % 360)
            self.load_pages(index)

    def remove(self):
        index = self.listing.currentRow()
        if 0 <= index < len(self.pages):
            self.pages.pop(index)
            self.load_pages(index)

    def save(self):
        file, _ = QFileDialog.getSaveFileName(self, 'Salvar páginas em PDF', 'Digitalização.pdf', 'Documentos PDF (*.pdf)')
        if not file:
            return
        destination = Path(file)
        if destination.suffix.lower() != '.pdf':
            destination = Path(file + '.pdf')
            if destination.exists() and QMessageBox.question(
                    self, 'Substituir PDF', 'Já existe um PDF com esse nome. Deseja substituí-lo?') != QMessageBox.StandardButton.Yes:
                return
        snapshot = tuple(self.pages)
        self.run_job('Gerando o PDF…', lambda: write_pdf(snapshot, destination),
                     lambda _: self.status.setText(f'PDF gravado · {len(snapshot)} páginas.'))

    def reject(self):
        if self.job is None:
            super().reject()

    def closeEvent(self, event):
        if self.job is None:
            super().closeEvent(event)
        else:
            event.ignore()


def main():
    app = QApplication(sys.argv)
    app.setDesktopFileName('linuxbr-scan-duplex')
    window = Window()
    window.show()
    exit_code = app.exec()
    window.scratch.cleanup()
    sys.exit(exit_code)


if __name__ == '__main__':
    main()
