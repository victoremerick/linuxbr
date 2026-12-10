#!/usr/bin/python3
"""Exercise the installed webapps in Debian Chromium with X11 and a local TLS fixture.

Use a private network namespace with loopback and port 443 available to the test
account. Map app.linuxbr.example.org to 127.0.0.1 and source the test flags from
a dedicated /etc/chromium.d fragment. See the report for the fragment.
"""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import json
import os
from pathlib import Path
import ssl
import stat
import subprocess
import sys
import threading
import time
from unittest.mock import patch
import urllib.parse
import urllib.request

from PyQt6.QtCore import Qt
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication, QPushButton

sys.path.insert(0, '/usr/lib/linuxbr-system')
import webapps as desktop
import webapps_actions as actions
import webapps_backend as backend
import webapps_links as links


HOST = 'app.linuxbr.example.org'
ORIGIN = f'https://{HOST}'
HOME_PAGE = ORIGIN + '/app/'
MENU = {'shortcuts': [{'name': 'Nova nota', 'url': '/app/nova?tipo=nota#editor'},
                      {'name': 'Outro site', 'url': 'https://example.org/'}]}
HISTORY_ITEMS = """JSON.stringify(
  Array.from(document.querySelector('downloads-manager')?.shadowRoot?.querySelectorAll('downloads-item') ?? [],
             node => node.data).filter(Boolean),
  (_key, value) => typeof value === 'bigint' ? value.toString() : value)
"""


class AppPage(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urllib.parse.urlsplit(self.path)
        if url.path == '/manifest.json':
            self.reply('application/manifest+json', json.dumps(MENU).encode())
        elif url.path == '/app/download':
            name = urllib.parse.parse_qs(url.query).get('perfil', [''])[0]
            if name not in ('pessoal', 'trabalho'):
                self.send_error(404)
                return
            payload = (('Arquivo do perfil ' + name + '\n') * 6144).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('Content-Disposition', f'attachment; filename="arquivo-{name}.txt"')
            self.send_header('Content-Length', str(len(payload)))
            self.end_headers()
            try:
                for offset in range(0, len(payload), 4096):
                    self.wfile.write(payload[offset:offset+4096])
                    time.sleep(.25)
            except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
                pass
        else:
            self.reply('text/html; charset=utf-8', '''<!doctype html><meta charset="utf-8">
<title>Anotações — laboratório Linux BR</title><link rel="manifest" href="/manifest.json">
<style>html{font:18px system-ui;background:#eef3fa;color:#20364d}
main{max-width:640px;margin:65px auto;padding:30px;background:white;border:1px solid #ced9e6;border-radius:12px}
h1{color:#175791}a{display:inline-block;margin:10px 10px 0 0}</style>
<main><h1>Anotações</h1><p>Página de ensaio dos perfis de aplicativos web.</p>
<p id="marker"></p><a id="pessoal" href="/app/download?perfil=pessoal">Baixar arquivo pessoal</a>
<a id="trabalho" href="/app/download?perfil=trabalho">Baixar arquivo de trabalho</a></main>
<script>const titles={'/app/nova':'Nova nota','/app/recebido':'Link recebido'};
document.querySelector('h1').textContent=titles[location.pathname] || 'Anotações';
function updateMarker(){document.querySelector('#marker').textContent=localStorage.getItem('session') || 'Nenhum dado salvo neste perfil.'} updateMarker()</script>'''.encode())

    def reply(self, content, body):
        self.send_response(200)
        self.send_header('Content-Type', content)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ssl.SSLError):
            pass

    def log_message(self, *_args):
        pass


class AppServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        if not isinstance(sys.exception(), (BrokenPipeError, ConnectionResetError, ssl.SSLError)):
            super().handle_error(request, client_address)


def certificate(work):
    authority, authority_key = work/'authority.pem', work/'authority.key'
    crt, key, request = work/'certificate.pem', work/'certificate.key', work/'certificate.csr'
    extensions = work/'certificate.ext'
    extensions.write_text('basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\n'
                          'extendedKeyUsage=serverAuth\nsubjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid,issuer\n'
                          'subjectAltName=DNS:'+HOST+'\n')
    subprocess.run(['openssl', 'req', '-newkey', 'rsa:2048', '-x509', '-nodes', '-days', '2',
                    '-subj', '/CN=Autoridade do laboratório Linux BR', '-addext', 'basicConstraints=critical,CA:TRUE',
                    '-addext', 'keyUsage=critical,keyCertSign,cRLSign', '-addext', 'subjectKeyIdentifier=hash',
                    '-keyout', str(authority_key), '-out', str(authority)], check=True, capture_output=True)
    subprocess.run(['openssl', 'req', '-newkey', 'rsa:2048', '-nodes', '-subj', '/CN='+HOST,
                    '-keyout', str(key), '-out', str(request)], check=True, capture_output=True)
    subprocess.run(['openssl', 'x509', '-req', '-in', str(request), '-CA', str(authority), '-CAkey', str(authority_key),
                    '-CAcreateserial', '-days', '1', '-extfile', str(extensions), '-out', str(crt)],
                   check=True, capture_output=True)
    return crt, key, authority


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('workspace', type=Path)
    args = parser.parse_args()
    if os.geteuid() == 0:
        parser.error('Execute o Chromium em uma conta isolada sem privilégios administrativos.')
    work = args.workspace.resolve()
    if work.exists():
        parser.error('Escolha um diretório novo para os dados do ensaio.')
    work.mkdir()
    for name in ('home', 'config', 'data', 'cache', 'state', 'runtime', 'downloads'):
        (work/name).mkdir(mode=0o700)
    os.environ.update(HOME=str(work/'home'), XDG_CONFIG_HOME=str(work/'config'), XDG_DATA_HOME=str(work/'data'),
                      XDG_CACHE_HOME=str(work/'cache'), XDG_STATE_HOME=str(work/'state'),
                      XDG_RUNTIME_DIR=str(work/'runtime'), QT_QPA_PLATFORM='xcb')
    crt, key, authority = certificate(work)
    nssdb = work/'home/.pki/nssdb'
    nssdb.mkdir(parents=True)
    subprocess.run(['certutil', '-N', '-d', 'sql:'+str(nssdb), '--empty-password'], check=True)
    subprocess.run(['certutil', '-A', '-d', 'sql:'+str(nssdb), '-t', 'C,,', '-n',
                    'Certificado local de ensaio do Linux BR', '-i', str(authority)], check=True)
    flags = ['--remote-debugging-port=0', '--no-proxy-server', '--disable-background-networking', '--lang=pt-BR',
             '--disable-component-update', '--disable-gpu', '--disable-dev-shm-usage']
    os.environ['LINUXBR_CHROMIUM_TEST_FLAGS'] = ' '.join(flags)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(crt, key)
    server = AppServer(('127.0.0.1', 443), AppPage)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    verified = ssl.create_default_context(cafile=str(authority))
    with urllib.request.urlopen(HOME_PAGE, context=verified, timeout=5) as response:
        assert b'Linux BR' in response.read()
    qt = QApplication([])
    qt.setQuitOnLastWindowClosed(False)
    clients = []
    helper_path = Path(__file__).with_name('webapps-desktop-chromium-08.py')
    specification = importlib.util.spec_from_file_location('browser_helpers', helper_path)
    helpers = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(helpers)

    def write_status(message):
        print(message, flush=True)

    def targets(profile):
        port = int((profile/'DevToolsActivePort').read_text().splitlines()[0])
        with urllib.request.urlopen(f'http://127.0.0.1:{port}/json/list', timeout=2) as response:
            return json.load(response)

    def client_for(profile, expected):
        target = helpers.wait_for(lambda: next((entry for entry in targets(profile) if entry['url'] == expected), None),
                                  seconds=30)
        client = helpers.Client(target)
        clients.append(client)
        ready = 'location.href === '+json.dumps(expected)+' && document.readyState === "complete"'
        if expected.startswith(ORIGIN):
            ready += ' && Boolean(document.querySelector("main"))'
        try:
            helpers.wait_for(lambda: client.evaluate(ready))
        except RuntimeError as error:
            raise AssertionError(client.evaluate('({url:location.href, body:document.body?.innerText})')) from error
        return client

    def capture(name, client=None):
        if client is not None:
            client.call('Page.bringToFront')
            window = client.call('Browser.getWindowForTarget')['windowId']
            client.call('Browser.setWindowBounds', {'windowId': window, 'bounds': {'windowState': 'maximized'}})
        QTest.qWait(350)
        assert qt.primaryScreen().grabWindow(0).save(str(work/(name+'.png')))

    def state(client):
        return client.evaluate('({cookie:document.cookie, local:localStorage.getItem("session")})')

    def history(client):
        return json.loads(client.evaluate(HISTORY_ITEMS))

    def browser_pid(profile):
        return (profile/'SingletonLock').readlink().name.rsplit('-', 1)[1]

    def qt_window(title, pid=None):
        def visible_window():
            matches = subprocess.run(['xdotool', 'search', '--onlyvisible', '--name', title],
                                     text=True, capture_output=True).stdout.splitlines()
            if pid is not None:
                matches = [window for window in matches if subprocess.run(
                    ['xdotool', 'getwindowpid', window], text=True, capture_output=True).stdout.strip() == pid]
            return matches[-1] if matches else None
        return helpers.wait_for(visible_window, seconds=20)

    def keyboard(window, *keys):
        subprocess.run(['xdotool', 'windowfocus', '--sync', window, 'key', '--clearmodifiers', *keys],
                       check=True, timeout=10)

    processes = []
    try:
        write_status(subprocess.check_output(['chromium', '--version'], text=True).strip())
        records = []
        for label in ('pessoal', 'trabalho'):
            identifier = backend.install({'url': HOME_PAGE, 'name': 'Anotações', 'session': label.capitalize(),
                                          'new_session': True})
            profile = backend.record_path(identifier)/'profile'
            default = profile/'Default'
            default.mkdir(parents=True, mode=0o700)
            download = work/'downloads'/label
            download.mkdir()
            (default/'Preferences').write_text(json.dumps({'download': {'default_directory': str(download),
                                                                        'prompt_for_download': False}}))
            processes.append(backend.launch(identifier))
            records.append((identifier, profile, label, download))
        pages = []
        for _, profile, label, _ in records:
            page = client_for(profile, HOME_PAGE)
            page.evaluate(f'localStorage.setItem("session", {json.dumps(label)});'
                          f'document.cookie = "session={label}; Path=/; Secure; Max-Age=86400"; updateMarker()')
            assert state(page) == {'cookie': 'session='+label, 'local': label}
            pages.append(page)

        identifier = records[0][0]
        guest_address = ORIGIN + '/app/recebido?origem=convidado#trecho'
        try:
            backend.launch_guest(identifier, 'https://example.org/app/recebido')
        except ValueError:
            pass
        else:
            raise AssertionError('O convidado aceitou um endereço de outra origem.')
        picker = desktop.ProfilePicker(backend.sessions(HOME_PAGE), address=guest_address)
        picker.show()
        guest_button = next(button for button in picker.findChildren(QPushButton) if button.text() == 'Abrir como convidado')
        QTest.mouseClick(guest_button, Qt.MouseButton.LeftButton)
        runtime = work/'runtime'
        guest = helpers.wait_for(lambda: next(runtime.glob('linuxbr-webapp-guest-*'), None))
        assert stat.S_IMODE(guest.stat().st_mode) == 0o700 and guest.stat().st_uid == os.getuid()
        page = client_for(guest, guest_address)
        assert state(page) == {'cookie': '', 'local': None}
        capture('02-convidado-sem-conta', page)
        page.evaluate('localStorage.setItem("session","convidado"); document.cookie="session=convidado; Path=/; Secure";')
        assert state(page) == {'cookie': 'session=convidado', 'local': 'convidado'}
        second_address = HOME_PAGE + '?janela=2'
        first_target = page.call('Target.getTargetInfo')['targetInfo']['targetId']
        page.call('Target.createTarget', {'url': second_address, 'newWindow': True})
        second_page = client_for(guest, second_address)
        assert second_page.call('Target.closeTarget', {'targetId': first_target})['success']
        helpers.wait_for(lambda: all(entry['id'] != first_target for entry in targets(guest)))
        assert guest.is_dir() and state(second_page) == {'cookie': 'session=convidado', 'local': 'convidado'}
        second_page.call('Page.bringToFront')
        keyboard(qt_window('Anotações .* laboratório Linux BR', browser_pid(guest)), 'ctrl+w')
        helpers.wait_for(lambda: not guest.exists(), seconds=20)
        processes.append(backend.launch_guest(identifier))
        replacement = helpers.wait_for(lambda: next(runtime.glob('linuxbr-webapp-guest-*'), None))
        assert guest != replacement
        page = client_for(replacement, HOME_PAGE)
        assert state(page) == {'cookie': '', 'local': None}
        page.call('Browser.close')
        helpers.wait_for(lambda: not replacement.exists(), seconds=20)
        for page, (_, _, label, _) in zip(pages, records):
            assert state(page) == {'cookie': 'session='+label, 'local': label}
        write_status('158 PASS — Convidado limpo no endereço recebido. Dados preservados entre janelas e apagados ao fechar a última. Perfis persistentes intactos.')

        histories = []
        for app_page, (identifier, profile, label, directory) in zip(pages, records):
            before = browser_pid(profile)
            app_page.evaluate(f'document.querySelector("#{label}").click()')
            launch = backend.open_profile_settings(identifier, 'download-history')
            launch.wait(timeout=15)
            assert launch.returncode == 0
            native = client_for(profile, 'chrome://downloads/')
            assert browser_pid(profile) == before
            progressed = helpers.wait_for(lambda: next((row for row in history(native)
                                                        if 0 < (row.get('percent') or 0) < 100), None))
            assert f'/app/download?perfil={label}' in json.dumps(progressed)
            capture('03-download-em-andamento' if label == 'pessoal' else '04-download-trabalho', native)
            path = directory/f'arquivo-{label}.txt'
            helpers.wait_for(path.is_file, seconds=20)
            assert path.read_text().startswith('Arquivo do perfil '+label+'\n')
            rows = helpers.wait_for(lambda: history(native))
            assert len(rows) == 1 and path.name in json.dumps(rows) and str(path) in json.dumps(rows)
            histories.append((native, path))
            capture('05-historico-pessoal' if label == 'pessoal' else '06-historico-trabalho', native)
        native, file_path = histories[0]
        native.evaluate("document.querySelector('downloads-manager').shadowRoot.querySelector('downloads-toolbar').shadowRoot.querySelector('#clearAll').click()")
        helpers.wait_for(lambda: not history(native))
        assert file_path.is_file() and len(history(histories[1][0])) == 1
        capture('08-historico-pessoal-limpo', native)
        write_status('160 PASS — Progresso, origem e destino conferidos no Chromium já aberto. Limpar o histórico preservou o arquivo e o outro perfil.')

        for page in pages:
            page.call('Browser.close')
        for process in processes:
            process.wait(timeout=20)
        identifiers = [row[0] for row in records]
        backend.set_preferred_profile(identifiers[0])
        for scheme in ('http', 'https'):
            links.select_browser('chromium.desktop', scheme)
        links.set_scope(identifiers[0], ORIGIN + '/app')
        links.set_handler(True)
        address = ORIGIN + '/app/recebido?origem=atalho#trecho'
        assert [item['id'] for item in links.matching_profiles(address)] == identifiers
        assert links.matching_profiles(ORIGIN + '/outro') == []
        subprocess.run(['gio', 'open', address], check=True, timeout=10)
        selector = qt_window('Escolher perfis .* Anotações')
        capture('01-escolha-de-perfis')
        keyboard(selector, 'Return')
        receive = client_for(records[0][1], address)
        assert state(receive) == {'cookie': 'session=pessoal', 'local': 'pessoal'}
        assert not (records[1][1]/'SingletonSocket').is_symlink()
        launch = backend.open_profile_settings(identifiers[0], 'download-history')
        assert launch.wait(timeout=15) == 0
        assert not history(client_for(records[0][1], 'chrome://downloads/')) and file_path.is_file()
        links.set_handler(False)
        assert all(links.registered(scheme) == 'chromium.desktop' for scheme in ('http', 'https'))
        receive.call('Browser.close')
        helpers.wait_for(lambda: not (records[0][1]/'SingletonSocket').is_symlink())
        write_status('157 PASS — O link HTTPS acionou o seletor via Gio. Caminho, consulta e fragmento conferidos. Navegador padrão restaurado.')

        def fixture_fetch(url, maximum, *, origin, accept):
            assert urllib.parse.urlsplit(url).hostname == HOST == origin
            request = urllib.request.Request(url, headers={'Accept': accept})
            with urllib.request.urlopen(request, context=verified, timeout=5) as response:
                return response.read(maximum), response.geturl()

        with patch('webapp_icons.fetch', fixture_fetch):
            discovered = actions.discover(identifiers[0])
        assert [row['name'] for row in discovered] == ['Nova nota']
        actions.approve(identifiers[0], discovered)
        entry = backend.apps_dir()/f'linuxbr-webapp-site-{backend.app_id(HOME_PAGE)}.desktop'
        menu = links.Gio.DesktopAppInfo.new_from_filename(str(entry))
        action_id = 'action-' + discovered[0]['id']
        assert list(menu.list_actions()) == [action_id] and menu.get_action_name(action_id) == 'Nova nota'
        menu.launch_action(action_id, None)
        selector = qt_window('Escolher perfis .* Anotações')
        keyboard(selector, 'Return')
        target = client_for(records[0][1], ORIGIN + '/app/nova?tipo=nota#editor')
        assert state(target) == {'cookie': 'session=pessoal', 'local': 'pessoal'}
        capture('07-acao-do-menu', target)
        target.call('Browser.close')
        write_status('159 PASS — Manifesto servido por HTTPS e ação externa excluída. O Gio abriu a ação cadastrada no perfil escolhido.')
    finally:
        for client in clients:
            client.close()
        server.shutdown()
        server.server_close()


if __name__ == '__main__':
    main()
