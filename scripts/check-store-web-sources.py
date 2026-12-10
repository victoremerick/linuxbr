#!/usr/bin/env python3
"""Check selected public web application pages without using browser accounts."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from html.parser import HTMLParser
import ipaddress
import json
from pathlib import Path
import socket
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = ''
        self.inside_title = False
        self.complete_title = False
        self.app_name = ''
        self.manifest = ''
        self.icon = ''

    def handle_starttag(self, tag, attr):
        attr = dict(attr)
        if tag == 'title' and not self.complete_title:
            self.inside_title = True
        elif tag == 'meta' and (attr.get('name') == 'application-name' or attr.get('property') == 'og:site_name'):
            self.app_name = attr.get('content') or ''
        elif tag == 'link':
            rel = (attr.get('rel') or '').lower().split()
            if 'manifest' in rel:
                self.manifest = attr.get('href') or ''
            if 'icon' in rel or 'apple-touch-icon' in rel:
                self.icon = attr.get('href') or ''

    def handle_endtag(self, tag):
        if tag == 'title' and self.inside_title:
            self.inside_title = False
            self.complete_title = True

    def handle_data(self, data):
        if self.inside_title:
            self.title += data


def public_https(url):
    ref = urlsplit(url)
    if (ref.scheme != 'https' or not ref.hostname or ref.username or ref.password or ref.port not in (443, None)
            or '.' not in ref.hostname or ref.hostname.endswith(('.internal', '.local', '.localhost', '.test'))):
        raise ValueError('O endereço não aponta a um domínio público HTTPS.')
    addresses = socket.getaddrinfo(ref.hostname, 443, type=socket.SOCK_STREAM)
    if not addresses or any(not ipaddress.ip_address(address[4][0]).is_global for address in addresses):
        raise ValueError('O domínio retornou um endereço reservado.')
    return ref


def domain(hostname):
    parts = hostname.split('.')
    joined = '.'.join(parts[-2:])
    return '.'.join(parts[-3:]) if joined in ('com.br', 'gov.br', 'co.uk', 'github.io', 'js.org') else joined


class SameService(HTTPRedirectHandler):
    max_redirections = 3
    max_repeats = 1

    def __init__(self, base):
        self.base = base

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = public_https(newurl)
        if domain(target.hostname) != self.base:
            raise ValueError('Redirecionamento para outro serviço.')
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def safe_page_url(url):
    ref = urlsplit(url)
    return urlunsplit((ref.scheme, ref.netloc, ref.path, '', ''))


def asset(base, value):
    if not value:
        return ''
    resolved = urljoin(base, value)
    ref = urlsplit(resolved)
    if ref.scheme == 'https' and ref.hostname == urlsplit(base).hostname and not ref.username and not ref.password:
        return safe_page_url(resolved)
    return ''


def check(row):
    name, category, url = row
    output = dict(name=name, category=category, url=url, status=0, result='', final='',
                  content_type='', title='', manifest='', icon='')
    try:
        ref = public_https(url)
        if ref.query or ref.fragment:
            raise ValueError('A referência precisa abrir sem parâmetros ou fragmentos.')
        request = Request(url, headers={'User-Agent': 'LinuxBR-Store-Catalog/1',
                                        'Accept': 'text/html,application/xhtml+xml',
                                        'Accept-Language': 'pt-BR,en;q=0.8'})
        with build_opener(SameService(domain(ref.hostname))).open(request, timeout=10) as response:
            output.update(status=response.status, final=safe_page_url(response.url),
                          content_type=response.headers.get_content_type())
            if response.status != 200 or output['content_type'] != 'text/html':
                raise ValueError('A resposta não é uma página HTML pública.')
            page = Page()
            html = response.read(256 * 1024).decode(response.headers.get_content_charset() or 'utf-8', errors='replace')
            page.feed(html)
            title = ' '.join((page.title or page.app_name).split())[:240]
            if not title or any(fragment in title.casefold() for fragment in (
                    'access denied', 'just a moment', 'page not found', 'domain for sale',
                    'request rejected', 'forbidden', 'security check', '404 error', 'captcha', 'bad request',
                    'temporarily unavailable', 'temporary unavailability', 'client challenge', 'redirecting to')):
                raise ValueError('A página não pôde ser confirmada como aplicativo.')
            output.update(result='HTML funcional para revisar', title=title,
                          manifest=asset(output['final'], page.manifest), icon=asset(output['final'], page.icon))
    except HTTPError as error:
        output.update(status=error.code, result=f'HTTP {error.code}')
    except (OSError, URLError, ValueError, LookupError) as error:
        output['result'] = str(error)
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destino', type=Path)
    parser.add_argument('--enderecos', type=Path, default=Path(__file__).with_name('store-web-sources.tsv'))
    args = parser.parse_args()
    with args.enderecos.open(encoding='utf-8') as stream:
        rows = list(csv.reader((line for line in stream if not line.startswith('#')), delimiter='\t'))
    with ThreadPoolExecutor(max_workers=6) as pool:
        result = list(pool.map(check, rows))
    args.destino.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'{len(result)} endereços conferidos · {sum(bool(row["title"]) for row in result)} páginas com metadados HTML')


if __name__ == '__main__':
    main()
