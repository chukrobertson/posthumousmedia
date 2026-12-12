"""Search and import OCR full text from public Internet Archive items."""

from urllib.parse import quote

import requests

SEARCH_URL = 'https://archive.org/advancedsearch.php'
METADATA_URL = 'https://archive.org/metadata/{identifier}'
DOWNLOAD_URL = 'https://archive.org/download/{identifier}/{filename}'
USER_AGENT = 'PosthumousMediaStudio/1.0 (local-persona-research; model=local-ollama)'
MAX_TEXT_BYTES = 25 * 1024 * 1024


class ArchiveError(Exception):
    pass


def search(query, limit=24, keywords=''):
    """Return text items with a downloadable DjVu OCR text derivative."""
    cleaned = str(query).replace('"', ' ').strip()
    if not cleaned:
        return []
    lucene = (
        'mediatype:texts AND format:"DjVuTXT" AND '
        f'(creator:("{cleaned}") OR title:("{cleaned}"))'
    )
    extra = str(keywords).replace('"', ' ').strip()
    if extra:
        lucene += f' AND (title:("{extra}") OR description:("{extra}"))'
    params = [
        ('q', lucene),
        ('fl[]', 'identifier'),
        ('fl[]', 'title'),
        ('fl[]', 'creator'),
        ('fl[]', 'description'),
        ('fl[]', 'downloads'),
        ('fl[]', 'date'),
        ('fl[]', 'language'),
        ('fl[]', 'licenseurl'),
        ('rows', str(limit)),
        ('page', '1'),
        ('output', 'json'),
        ('sort[]', 'downloads desc'),
    ]
    try:
        response = requests.get(
            SEARCH_URL, params=params, headers={'User-Agent': USER_AGENT}, timeout=60
        )
        response.raise_for_status()
        docs = response.json().get('response', {}).get('docs', [])
    except (requests.RequestException, ValueError) as exc:
        raise ArchiveError(f'Could not search the Internet Archive: {exc}')

    results = []
    for item in docs:
        identifier = str(item.get('identifier', '')).strip()
        if not identifier:
            continue
        results.append(
            {
                'archive_id': identifier,
                'title': _first(item.get('title')) or identifier,
                'creators': _as_list(item.get('creator')),
                'description': _plain(_first(item.get('description')))[:500],
                'downloads': _int(item.get('downloads')),
                'date': _first(item.get('date')),
                'language': ', '.join(_as_list(item.get('language'))),
                'license_url': _first(item.get('licenseurl')),
                'url': f'https://archive.org/details/{quote(identifier)}',
            }
        )
    return results


def fetch_text(identifier):
    """Return ``(title, text, source_url)`` for an item's OCR text file."""
    identifier = str(identifier).strip()
    if not identifier or len(identifier) > 100:
        raise ArchiveError('Invalid Internet Archive identifier.')
    try:
        response = requests.get(
            METADATA_URL.format(identifier=quote(identifier, safe='')),
            headers={'User-Agent': USER_AGENT},
            timeout=60,
        )
        response.raise_for_status()
        payload = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise ArchiveError(f'Could not read Internet Archive metadata: {exc}')

    metadata = payload.get('metadata') or {}
    if str(metadata.get('access-restricted-item', '')).lower() == 'true':
        raise ArchiveError('This Internet Archive item is access restricted.')
    candidates = sorted(
        (f for f in payload.get('files', []) if _is_text_file(f)),
        key=_file_priority,
    )
    if not candidates:
        raise ArchiveError('No downloadable OCR text was found for this item.')
    file_info = candidates[0]
    size = _int(file_info.get('size'))
    if size and size > MAX_TEXT_BYTES:
        raise ArchiveError('The OCR text is too large to import safely (25 MB limit).')

    filename = file_info['name']
    source_url = DOWNLOAD_URL.format(
        identifier=quote(identifier, safe=''), filename=quote(filename, safe='')
    )
    try:
        response = requests.get(
            source_url,
            headers={'User-Agent': USER_AGENT},
            timeout=180,
            stream=True,
        )
        response.raise_for_status()
        chunks = []
        total = 0
        for chunk in response.iter_content(chunk_size=65536):
            total += len(chunk)
            if total > MAX_TEXT_BYTES:
                raise ArchiveError('The OCR text exceeded the 25 MB import limit.')
            chunks.append(chunk)
    except requests.RequestException as exc:
        raise ArchiveError(f'Could not download Internet Archive text: {exc}')
    text = b''.join(chunks).decode('utf-8', errors='replace').strip()
    if len(text.split()) < 200:
        raise ArchiveError('The available OCR text is too short to aid this persona.')
    return _first(metadata.get('title')) or identifier, text, source_url


def _is_text_file(file_info):
    name = str(file_info.get('name', '')).lower()
    fmt = str(file_info.get('format', '')).lower()
    return (
        name.endswith('.txt')
        and not name.endswith(('_files.txt', '_meta.txt'))
        and ('djvutxt' in fmt or 'full text' in fmt or name.endswith('_djvu.txt'))
    )


def _file_priority(file_info):
    name = str(file_info.get('name', '')).lower()
    return (0 if name.endswith('_djvu.txt') else 1, _int(file_info.get('size')) or MAX_TEXT_BYTES)


def _as_list(value):
    if value is None:
        return []
    return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def _first(value):
    values = _as_list(value)
    return values[0] if values else ''


def _int(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _plain(value):
    from bs4 import BeautifulSoup

    return BeautifulSoup(str(value or ''), 'html.parser').get_text(' ', strip=True)
