"""Native forms for DNS, split routes, failover, VLANs and IP diagnostics."""

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
                             QLabel, QLineEdit, QMessageBox, QPlainTextEdit, QPushButton, QSpinBox,
                             QTabWidget, QVBoxLayout, QWidget)

from desktop_jobs import Query
import network_advanced as network
import network_details


def label(text=''):
    item = QLabel(text)
    item.setWordWrap(True)
    item.setTextFormat(Qt.TextFormat.PlainText)
    return item


class NetworkPanel(QWidget):
    def __init__(self, owner, note):
        super().__init__(owner)
        self.owner = owner
        self.job = None
        self.result = None
        self.actions = []
        self.body = QVBoxLayout(self)
        self.body.addWidget(label(note))
        self.form = QFormLayout()
        self.form.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.body.addLayout(self.form)
        self.bar = QHBoxLayout()
        self.body.addLayout(self.bar)
        self.status = label()
        self.body.addWidget(self.status)
        self.output = QPlainTextEdit()
        self.output.setAccessibleName('Resultado da verificação de rede')
        self.output.setReadOnly(True)
        self.body.addWidget(self.output, 1)

    def button(self, title, callback):
        button = QPushButton(title)
        button.setAutoDefault(False)
        button.clicked.connect(callback)
        self.bar.addWidget(button)
        self.actions.append(button)
        return button

    def edit(self, caption, sample=''):
        field = QLineEdit()
        field.setPlaceholderText(sample)
        self.form.addRow(caption, field)
        return field

    def combo(self, caption):
        control = QComboBox()
        self.form.addRow(caption, control)
        return control

    def run(self, text, callback, deliver):
        if self.job is not None:
            return
        self.status.setText(text)
        self.output.clear()
        if self.result is not None:
            self.result = None
        self.job = Query(callback, self)
        self.job.result.connect(lambda value: self.store_result(deliver, value))
        self.job.failed.connect(self.status.setText)
        self.job.finished.connect(self.finished)
        for button in self.actions:
            button.setEnabled(False)
        self.job.start()

    def store_result(self, deliver, value):
        self.result = deliver, value

    def finished(self):
        self.job.deleteLater()
        self.job = None
        for button in self.actions:
            button.setEnabled(True)
        result, self.result = self.result, None
        if result is not None:
            deliver, value = result
            deliver(value)

    def show_results(self, status, lines):
        self.status.setText(status)
        self.output.setPlainText('\n'.join(lines))


class Diagnostics(NetworkPanel):
    def __init__(self, owner, interface):
        super().__init__(owner, 'Compare endereços, resolução, anúncios do roteador, rota e alcance nos dois protocolos.')
        self.adapter = self.combo('&Adaptador')
        self.target = self.edit('&Destino')
        self.target.setText('example.org')
        self.interface = interface
        self.button('Comparar IPv4 e IPv6', self.start)

    def set_adapters(self, devices):
        for row in devices:
            name = row.get('GENERAL.DEVICE')
            if name:
                self.adapter.addItem(name + ' · ' + (row.get('GENERAL.CONNECTION') or 'sem conexão'), name)
        if self.interface:
            self.adapter.setCurrentIndex(max(0, self.adapter.findData(self.interface)))

    def start(self):
        adapter, target = self.adapter.currentData(), self.target.text().strip()
        self.run('Consultando IPv4 e IPv6…', lambda: network.compare_ip(adapter, target), self.show_comparison)

    def show_comparison(self, rows):
        lines = []
        for family, result in rows.items():
            lines.extend([f'IPv{family}',
                'Endereços locais  ' + (', '.join(result['addresses']) or 'Nenhum'),
                'Resolução do destino  ' + (', '.join(result['dns']) or 'Sem endereço deste protocolo'),
                'Rota usada  ' + (result['route'] or 'Indisponível') + (f" via {result['gateway']}" if result['gateway'] else ''),
                'Rota padrão neste adaptador  ' + ('Presente' if result['default'] else 'Ausente'),
                'Resposta ICMP neste adaptador  ' + ('Recebida' if result['reachable'] else 'Não observada')])
            if family == 6:
                lines.append(result['advertisement'])
            lines.append('')
        self.show_results('Diagnóstico concluído.', lines)


class EncryptedDNS(NetworkPanel):
    def __init__(self, owner):
        super().__init__(owner, 'Escolha o perfil e informe os endereços dos servidores com o nome do certificado. O teste consulta a rede antes de salvar.')
        self.profile = self.combo('&Conexão')
        self.mode = self.combo('&Modo de DNS')
        for name, value in [('Política padrão', 'default'), ('Exigir DNS por TLS', 'yes'),
                            ('Usar TLS e autorizar alternativa sem criptografia', 'opportunistic')]:
            self.mode.addItem(name, value)
        self.servers = self.edit('&Servidores', 'IP#nome do certificado, separados por vírgula')
        self.name = self.edit('&Nome a consultar')
        self.name.setText('example.org')
        self.tested = None
        self.button('Ler configuração', self.load)
        self.button('Testar servidores', self.probe)
        self.button('Salvar para próxima conexão', self.save)

    def load(self):
        identifier = self.profile.currentData()
        if identifier is not None:
            self.run('Lendo as propriedades do perfil…', lambda: (network.fields(identifier,
                ('connection.dns-over-tls', 'ipv4.dns', 'ipv6.dns')), network.dns_backend()), self.loaded)

    def loaded(self, result):
        values, resolver = result
        mode = values['connection.dns-over-tls']
        index = self.mode.findData(mode.split()[-1].strip('()')) if mode else 0
        self.mode.setCurrentIndex(max(0, index))
        servers = [values[key] for key in ('ipv4.dns', 'ipv6.dns') if values[key] not in ('', '--')]
        self.servers.setText(','.join(servers))
        self.status.setText('O NetworkManager usa ' + (resolver or 'um resolvedor indisponível para consulta') + '.')

    def inputs(self):
        return self.profile.currentData(), self.mode.currentData(), self.servers.text().strip(), self.name.text().strip()

    def probe(self):
        inputs = self.inputs()
        self.tested = None
        self.run('Consultando os servidores DNS…', lambda: network.verify_dns(inputs[2], inputs[1], inputs[3]),
                 lambda values: self.show_probe(inputs, values))

    def show_probe(self, inputs, values):
        if all(row['mode'] != 'failed' for row in values):
            self.tested = inputs
        names = {'tls': 'Resposta protegida por TLS e certificado validado',
                 'fallback': 'Alternativa sem criptografia usada neste teste', 'failed': 'Sem resposta no modo escolhido'}
        self.show_results('Teste concluído.', [row['server'] + ' · ' + names[row['mode']] for row in values])

    def save(self):
        user = self.inputs()
        if user[0] is None:
            return
        if user[1] != 'default' and user != self.tested:
            self.status.setText('Os servidores precisam responder no modo escolhido antes de salvar.')
            return
        self.run('Salvando configuração…', lambda: network.save_dns(*user[:3]),
                 lambda _: self.status.setText('Configuração salva. Reconecte para aplicá-la.'))


class SplitVPN(NetworkPanel):
    def __init__(self, owner):
        super().__init__(owner, 'Consulte as rotas e os domínios da VPN. Para testar alterações, o Linux BR abre um perfil temporário e restaura a conexão anterior ao concluir.')
        self.profile = self.combo('&VPN')
        self.networks = self.edit('&Redes que passam pelo túnel', '10.0.0.0/8, fd00::/64')
        self.domains = self.edit('&Domínios da VPN', 'empresa.com.br')
        self.targets = self.edit('&Destinos para verificar', 'IP ou domínio dentro do túnel')
        self.tested = None
        self.button('Consultar agora', self.current)
        self.button('Testar temporariamente…', self.trial)
        self.button('Salvar para próxima conexão', self.save)

    def current(self):
        profile = self.profile.currentData()
        if profile:
            self.run('Consultando a VPN…', lambda: network.vpn_state(profile), self.current_result)

    def current_result(self, result):
        rows = []
        for family in (4, 6):
            configured = result['configured']
            prefix = f'ipv{family}'
            rows.extend([f'IPv{family}', 'DNS  ' + (configured[prefix + '.dns'] or 'Automático'),
                         'Domínios  ' + (configured[prefix + '.dns-search'] or 'Nenhum configurado'),
                         'Rotas do perfil  ' + (configured[prefix + '.routes'] or 'Nenhuma específica')])
            rows.extend(f"{entry.get('dst', 'default')} · {entry.get('gateway', 'Direta')}" for entry in result['active'][family])
            rows.append('')
        self.show_results('VPN ativa em ' + result['profile']['interface'] if result['profile']['interface'] else 'Perfil VPN desconectado.', rows)

    def inputs(self):
        return (self.profile.currentData(), self.networks.text().strip(), self.domains.text().strip(), self.targets.text().strip())

    def trial(self):
        inputs = self.inputs()
        if inputs[0] and confirm(self, 'Testar túnel dividido', 'A VPN será reconectada temporariamente durante o teste. Continuar?'):
            self.tested = None
            self.run('Testando a VPN temporária…', lambda: network.vpn_trial(*inputs), lambda result: self.test_result(inputs, result))

    def test_result(self, inputs, result):
        if result['ok']:
            self.tested = inputs, result
        rows = [f"{row['target']} · {row['address'] or 'Sem resolução'} · "
                + ('Pelo túnel' if row['via_vpn'] else row['interface'] or 'Sem rota') for row in result['routes']]
        rows.extend(f"DNS de {name} · {'respondeu pelo túnel' if ok else 'sem resposta pelo túnel'}" for name, ok in result['dns'].items())
        self.show_results('Teste da VPN concluído. A configuração anterior foi restaurada.', rows)

    def save(self):
        if not self.tested or self.tested[0] != self.inputs():
            self.status.setText('Confirme as rotas e o DNS pelo túnel em um teste antes de salvar.')
            return
        chosen = self.tested[1]
        self.run('Salvando propriedades da VPN…', lambda: network.vpn_save(chosen),
                 lambda _: self.status.setText('Perfil salvo para a próxima conexão da VPN.'))


class ReserveConnection(NetworkPanel):
    def __init__(self, owner):
        super().__init__(owner, 'Escolha uma conexão principal e outra de reserva para este local. O teste interrompe brevemente a principal e restaura as duas conexões.')
        self.main = self.combo('Conexão &principal')
        self.reserve = self.combo('Conexão de &reserva')
        self.target = self.edit('&Destino para verificar')
        self.target.setText('example.org')
        self.metered = QCheckBox('Permitir rede de reserva &tarifada')
        self.form.addRow(self.metered)
        self.tested = None
        self.button('Testar rede de reserva…', self.trial)
        self.button('Salvar prioridade', self.save)

    def inputs(self):
        return self.main.currentData(), self.reserve.currentData(), self.metered.isChecked(), self.target.text().strip()

    def trial(self):
        values = self.inputs()
        if values[0] and values[1] and confirm(self, 'Testar reserva', 'A rede principal será desconectada durante a verificação. Continuar?'):
            self.tested = None
            self.run('Verificando a rede de reserva…', lambda: network.fallback_trial(*values), lambda result: self.show_trial(values, result))

    def show_trial(self, values, result):
        if result['ok']:
            self.tested = values, result
        self.show_results('As conexões originais foram restauradas.', [
            f"IPv{row['family']} · {row['route'] or 'Rota ausente'} · " + ('Resposta pela reserva' if row['reachable'] else 'Sem resposta pela reserva')
            for row in result['results']])

    def save(self):
        if not self.tested or self.inputs() != self.tested[0]:
            self.status.setText('A rede de reserva precisa responder durante o teste antes de salvar.')
            return
        result = self.tested[1]
        self.run('Salvando prioridade…', lambda: network.fallback_save(result),
                 lambda _: self.status.setText('Prioridade salva nos dois perfis. A alteração vale na próxima conexão.'))


class VLAN(NetworkPanel):
    def __init__(self, owner):
        super().__init__(owner, 'A interface de teste usa DHCP ou SLAAC. Após a verificação, você pode salvar um perfil permanente para conectar quando desejar.')
        self.parent_port = self.combo('Adaptador &Ethernet')
        self.name = self.edit('&Nome da interface', 'vlan-42')
        self.name.setMaxLength(15)
        self.number = QSpinBox()
        self.number.setRange(1, 4094)
        self.form.addRow('&ID da VLAN', self.number)
        self.mtu = QSpinBox()
        self.mtu.setRange(1280, 65535)
        self.mtu.setValue(1500)
        self.form.addRow('&MTU', self.mtu)
        self.target = self.edit('&Destino na VLAN', 'IP ou nome alcançável pela VLAN')
        self.tested = None
        self.button('Testar VLAN temporária', self.trial)
        self.button('Criar perfil VLAN', self.save)

    def inputs(self):
        return self.parent_port.currentData(), self.name.text().strip(), self.number.value(), self.mtu.value(), self.target.text().strip()

    def trial(self):
        values = self.inputs()
        self.tested = None
        self.run('Criando e testando a VLAN temporária…', lambda: network.vlan_trial(*values), lambda result: self.preview(values, result))

    def preview(self, values, result):
        if result['ok']:
            self.tested = values, result
        self.show_results('O perfil de teste foi removido.', [
            f"{result['name']} · ID {result['number']} · MTU {result['mtu']}",
            'Destinos pela interface  ' + (', '.join(result['addresses']) or 'Nenhum'),
            'Resposta recebida pela VLAN' if result['ok'] else 'Nenhuma resposta alcançável pela VLAN',
        ])

    def save(self):
        if not self.tested or self.tested[0] != self.inputs():
            self.status.setText('Teste a configuração atual e confirme uma resposta pela VLAN antes de salvar.')
            return
        result = self.tested[1]
        self.run('Criando perfil VLAN…', lambda: network.vlan_save(result),
                 lambda _: self.status.setText('Perfil VLAN criado e disponível nas conexões do sistema.'))


def confirm(parent, title, prompt):
    return QMessageBox.question(parent, title, prompt, QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                                QMessageBox.StandardButton.Cancel) == QMessageBox.StandardButton.Yes


class AdvancedNetwork(QDialog):
    def __init__(self, interface=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle('Rede avançada')
        self.resize(800, 605)
        layout = QVBoxLayout(self)
        self.pages = QTabWidget()
        layout.addWidget(self.pages, 1)
        self.diagnostics = Diagnostics(self, interface)
        self.dns = EncryptedDNS(self)
        self.vpn = SplitVPN(self)
        self.reserve = ReserveConnection(self)
        self.vlan = VLAN(self)
        for title, panel in [('IPv4 e IPv6', self.diagnostics), ('DNS protegido', self.dns), ('VPN dividida', self.vpn),
                             ('Reserva', self.reserve), ('VLAN', self.vlan)]:
            self.pages.addTab(panel, title)
        self.status = label('Consultando o NetworkManager…')
        layout.addWidget(self.status)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)
        self.job = Query(lambda: (network.profile_list(), network_details.inventory()), self)
        self.job.result.connect(self.loaded)
        self.job.failed.connect(self.status.setText)
        self.job.finished.connect(self.finished)
        self.job.start()

    def loaded(self, result):
        profiles, devices = result
        self.diagnostics.set_adapters(devices)
        for row in profiles:
            caption = row['name'] + (' · ' + row['interface'] if row['interface'] else '')
            if row['kind'] in network.PHYSICAL:
                for control in (self.dns.profile, self.reserve.main, self.reserve.reserve):
                    control.addItem(caption, row['id'])
            elif row['kind'] in ('vpn', 'wireguard', 'tun'):
                self.vpn.profile.addItem(caption, row['id'])
        for item in devices:
            name = item.get('GENERAL.DEVICE')
            if name and item.get('GENERAL.TYPE') == 'ethernet':
                self.vlan.parent_port.addItem(name, name)
        self.status.setText('')

    def finished(self):
        self.job.deleteLater()
        self.job = None

    def reject(self):
        if self.job is None and not any(panel.job for panel in (self.diagnostics, self.dns, self.vpn, self.reserve, self.vlan)):
            super().reject()
