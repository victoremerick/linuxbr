"""Application suggestions from locally determined MIME types."""
import re


APPLICATIONS = {
    'application/pdf': ('okular',),
    'application/epub+zip': ('okular',),
    'application/postscript': ('okular', 'gimp'),
    'application/msword': ('libreoffice',),
    'application/rtf': ('libreoffice', 'kate'),
    'application/vnd.ms-excel': ('libreoffice',),
    'application/vnd.ms-powerpoint': ('libreoffice',),
    'application/zip': ('ark', '7zip-wine'),
    'application/x-7z-compressed': ('ark', '7zip-wine'),
    'application/x-rar': ('ark', '7zip-wine'),
    'application/x-tar': ('ark',),
    'application/gzip': ('ark',),
    'application/x-bzip2': ('ark',),
    'application/x-xz': ('ark',),
    'application/json': ('kate',),
    'application/xml': ('kate',),
    'application/x-keepass2': ('keepassxc',),
    'application/x-bittorrent': ('transmission',),
    'application/x-kdenlive': ('kdenlive',),
    'application/x-krita': ('krita',),
    'application/x-gimp-image': ('gimp',),
    'image/svg+xml': ('inkscape', 'gwenview'),
    'text/csv': ('libreoffice', 'kate'),
    'text/html': ('firefox', 'chromium', 'kate'),
}
FAMILIES = {
    'application/vnd.oasis.opendocument.': ('libreoffice',),
    'application/vnd.openxmlformats-officedocument.': ('libreoffice',),
    'audio/': ('vlc', 'audacity'),
    'image/': ('gwenview', 'gimp', 'krita', 'kolourpaint'),
    'text/': ('kate',),
    'video/': ('vlc', 'kdenlive'),
}


def normalized(value):
    value = value.strip().lower()
    if not re.fullmatch(r'[a-z0-9][a-z0-9.+_-]{0,63}/[a-z0-9][a-z0-9.+_-]{0,127}', value):
        raise ValueError('Tipo de arquivo inválido.')
    return value


def suggestions(value, entries):
    value = normalized(value)
    keys = APPLICATIONS.get(value)
    if keys is None:
        keys = next((identifiers for prefix, identifiers in FAMILIES.items() if value.startswith(prefix)), ())
    return [item for item in entries if item['id'] in keys]
