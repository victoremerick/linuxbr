"""Read supplier disclosures about PC requirements, DRM and anti-cheat."""

from html.parser import HTMLParser
import json
from pathlib import Path
import re

from game_performance import APP_ID


PUBLISHED = Path('/usr/share/linuxbr/windows/game-requirements-v1.json')
DISCLOSURE = re.compile(r'^(?:Incorporates 3rd-party DRM|Requires 3rd-Party Account|Uses Kernel Level Anti-Cheat|VAC \(Valve Anti-Cheat\))', re.I)


def steam_url(identifier):
    if not isinstance(identifier, str) or not APP_ID.fullmatch(identifier):
        raise ValueError('Identificador Steam inválido.')
    return 'https://store.steampowered.com/app/' + identifier + '/'


class StoreDisclosures(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = False
        self.entries = []

    def handle_starttag(self, tag, _attrs):
        if tag in ('script', 'style'):
            self.skip = True

    def handle_endtag(self, tag):
        if tag in ('script', 'style'):
            self.skip = False

    def handle_data(self, content):
        value = ' '.join(content.split())
        if not self.skip and DISCLOSURE.match(value) and value not in self.entries and len(value) <= 300:
            self.entries.append(value)


def current_disclosures(identifier):
    from webapp_icons import fetch

    url = steam_url(identifier)
    payload, landed = fetch(url + '?l=english', 3 * 1024**2, origin='store.steampowered.com', accept='text/html')
    if f'/app/{identifier}/' not in landed or '/agecheck/' in landed:
        raise ValueError('Abra a ficha da Steam para consultar os requisitos atuais deste jogo.')
    parser = StoreDisclosures()
    parser.feed(payload.decode('utf-8', errors='replace'))
    return parser.entries[:12]


def listed(identifier):
    url = steam_url(identifier)
    try:
        data = json.loads(PUBLISHED.read_text(encoding='utf-8'))
        item = data['games'].get(identifier, {})
    except (OSError, ValueError, KeyError, AttributeError):
        item = {}
    return dict(item, steam=url, evidence='Sem evidência publicada de funcionamento nesta versão do Linux BR.')
