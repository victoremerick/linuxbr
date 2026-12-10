"""Match the public Debian security tracker to installed and candidate packages."""

from collections import defaultdict
from datetime import datetime, timezone
import gzip
from http.client import HTTPSConnection
import re
import time


HOST = 'security-tracker.debian.org'
ROUTE = '/tracker/data/json'
SUITE = 'trixie'
MAX_FEED_BYTES = 384 * 1024 ** 2
SOURCE_VERSION = re.compile(r'[0-9][A-Za-z0-9.+~:-]{0,199}')
ADVISORY = re.compile(r'CVE-[0-9]{4}-[0-9]{4,12}')


class BoundedFeed:
    def __init__(self, stream):
        self.stream = stream
        self.remaining = MAX_FEED_BYTES
        self.deadline = time.monotonic() + 60

    def read(self, size):
        if time.monotonic() > self.deadline:
            raise ValueError('O catálogo oficial não foi recebido no prazo.')
        content = self.stream.read(min(size, self.remaining + 1))
        self.remaining -= len(content)
        if self.remaining < 0:
            raise ValueError('O catálogo oficial excede o limite desta consulta.')
        return content


def debian_origin(origin):
    return origin.trusted and origin.origin == 'Debian' and origin.codename in (
        SUITE, SUITE + '-security', SUITE + '-updates')


def package_candidates(cache):
    packages = defaultdict(list)
    for package in cache:
        installed = package.installed
        if not installed or not SOURCE_VERSION.fullmatch(installed.source_version):
            continue
        origins = [origin for origin in installed.origins if origin.site]
        known_debian = any(debian_origin(origin) for origin in origins)
        if ('linuxbr' in installed.source_version.casefold() or installed.source_name.startswith('linuxbr-') or
                origins and not known_debian):
            continue
        candidate = package.candidate
        available = (candidate and candidate.source_name == installed.source_name and candidate.downloadable and
                     SOURCE_VERSION.fullmatch(candidate.source_version) and any(debian_origin(origin) for origin in candidate.origins))
        packages[installed.source_name].append({
            'name': package.fullname,
            'installed': installed.version,
            'installed_source': installed.source_version,
            'known_debian': known_debian,
            'candidate': candidate.version if available else None,
            'candidate_source': candidate.source_version if available else None,
        })
    return packages


def resolved_updates(records, packages, compare):
    found = []
    matched_sources = 0
    for source, updates in records:
        if source not in packages or not isinstance(updates, dict):
            continue
        matched_sources += 1
        for advisory, details in updates.items():
            if not ADVISORY.fullmatch(advisory) or not isinstance(details, dict):
                continue
            releases = details.get('releases')
            release = releases.get(SUITE) if isinstance(releases, dict) else None
            if not isinstance(release, dict) or release.get('status') != 'resolved':
                continue
            fixed = release.get('fixed_version')
            if not isinstance(fixed, str) or fixed == '0' or not SOURCE_VERSION.fullmatch(fixed):
                continue
            for package in packages[source]:
                if compare(package['installed_source'], fixed) >= 0:
                    continue
                corrected = package['candidate_source'] and compare(package['candidate_source'], fixed) >= 0
                found.append({'source': source, 'name': package['name'], 'installed': package['installed'],
                              'installed_source': package['installed_source'], 'known_debian': package['known_debian'],
                              'fixed_source': fixed, 'advisory': advisory,
                              'corrected_candidate': package['candidate'] if corrected else None})
    return sorted(found, key=lambda row: (not bool(row['corrected_candidate']), row['name'], row['advisory'])), matched_sources


def check_security_updates():
    import apt
    import apt_pkg
    import ijson

    with apt.Cache() as cache:
        packages = package_candidates(cache)
    connection = HTTPSConnection(HOST, timeout=12)
    try:
        connection.request('GET', ROUTE, headers={'Accept': 'application/json', 'Accept-Encoding': 'gzip'})
        response = connection.getresponse()
        if response.status != 200:
            raise ValueError(f'O Debian Security Tracker respondeu com HTTP {response.status}.')
        if response.headers.get_content_type() != 'application/json':
            raise ValueError('O Debian Security Tracker retornou um formato inesperado.')
        encoding = response.headers.get('Content-Encoding', 'identity').lower()
        if encoding == 'gzip':
            with gzip.GzipFile(fileobj=response) as stream:
                records = ijson.kvitems(BoundedFeed(stream), '')
                rows, matched = resolved_updates(records, packages, apt_pkg.version_compare)
        elif encoding == 'identity':
            records = ijson.kvitems(BoundedFeed(response), '')
            rows, matched = resolved_updates(records, packages, apt_pkg.version_compare)
        else:
            raise ValueError('A compactação do catálogo oficial não é reconhecida.')
    finally:
        connection.close()
    return {'checked_at': datetime.now(timezone.utc).isoformat(), 'matched': matched, 'rows': rows}
