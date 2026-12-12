"""Search and fetch public-domain books from Project Gutenberg (via Gutendex)."""
import re

import requests

GUTENDEX = 'https://gutendex.com'


class GutenbergError(Exception):
    pass


def search(query, limit=20):
    """Search Gutenberg for plain-text books matching an author/query.

    Returns a list of dicts: {gutenberg_id, title, authors, downloads}.
    """
    params = {'search': query, 'mime_type': 'text/plain'}
    try:
        resp = requests.get(f'{GUTENDEX}/books', params=params, timeout=60)
    except requests.RequestException as exc:
        raise GutenbergError(f'Could not reach Gutendex: {exc}')
    if resp.status_code >= 400:
        raise GutenbergError(f'Gutendex returned HTTP {resp.status_code}')
    books = resp.json().get('results', [])[:limit]
    return [
        {
            'gutenberg_id': b['id'],
            'title': b.get('title', 'Untitled'),
            'authors': [a.get('name', '') for a in b.get('authors', [])],
            'downloads': b.get('download_count', 0),
        }
        for b in books
    ]


def fetch_book(gutenberg_id, title=None):
    """Download the plain text of a Gutenberg book. Returns (title, text)."""
    gid = int(gutenberg_id)
    candidates = [
        f'https://www.gutenberg.org/cache/epub/{gid}/pg{gid}.txt',
        f'https://www.gutenberg.org/files/{gid}/{gid}-0.txt',
        f'https://www.gutenberg.org/files/{gid}/{gid}.txt',
    ]
    last_error = None
    for url in candidates:
        try:
            resp = requests.get(url, timeout=180, stream=True)
        except requests.RequestException as exc:
            last_error = exc
            continue
        if resp.status_code == 200:
            content = b''
            for chunk in resp.iter_content(chunk_size=65536):
                content += chunk
            text = content.decode('utf-8', errors='replace')
            parsed_title = _parse_title(text) or title or f'Gutenberg #{gid}'
            return parsed_title, _strip_boilerplate(text)
        last_error = GutenbergError(f'HTTP {resp.status_code} for {url}')
    raise GutenbergError(f'Could not download Gutenberg #{gid}: {last_error}')


def _parse_title(text):
    """Gutenberg plain texts usually declare the title in the header."""
    for line in text[:4000].splitlines():
        line = line.strip()
        if line.lower().startswith('title: '):
            return line.split(':', 1)[1].strip()
    return None


def _strip_boilerplate(text):
    """Remove Gutenberg license/header blocks before voice sampling."""
    start = re.search(r'^\*{3}\s*START OF (?:THE|THIS) PROJECT GUTENBERG EBOOK.*$', text, re.I | re.M)
    end = re.search(r'^\*{3}\s*END OF (?:THE|THIS) PROJECT GUTENBERG EBOOK.*$', text, re.I | re.M)
    if start:
        text = text[start.end():]
    if end:
        # The end marker was located in the original string, so find it again
        # after trimming the header rather than reusing its old offset.
        end_after_trim = re.search(
            r'^\*{3}\s*END OF (?:THE|THIS) PROJECT GUTENBERG EBOOK.*$',
            text,
            re.I | re.M,
        )
        if end_after_trim:
            text = text[:end_after_trim.start()]
    return text.strip()
