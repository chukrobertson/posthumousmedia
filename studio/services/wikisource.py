"""Discover and fetch freely licensed primary-source pages from Wikisource."""

from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

API_URL = 'https://en.wikisource.org/w/api.php'
USER_AGENT = 'PosthumousMediaStudio/1.0 (local-persona-research; model=local-ollama)'


class WikisourceError(Exception):
    pass


def search(query, limit=16):
    params = {
        'action': 'query',
        'list': 'search',
        'srsearch': f'"{str(query).strip()}"',
        'srnamespace': '0',
        'srlimit': str(limit),
        'srprop': 'wordcount|snippet|size',
        'format': 'json',
        'formatversion': '2',
    }
    try:
        response = requests.get(
            API_URL, params=params, headers={'User-Agent': USER_AGENT}, timeout=60
        )
        response.raise_for_status()
        rows = response.json().get('query', {}).get('search', [])
    except (requests.RequestException, ValueError) as exc:
        raise WikisourceError(f'Could not search Wikisource: {exc}')
    categories = _categories_for([row.get('pageid') for row in rows if row.get('pageid')])
    return [
        {
            'wikisource_title': row.get('title', ''),
            'title': row.get('title', 'Untitled'),
            'creators': _creators_from_categories(categories.get(row.get('pageid'), [])),
            'description': BeautifulSoup(row.get('snippet', ''), 'html.parser').get_text(' ', strip=True),
            'word_count': int(row.get('wordcount') or 0),
            'url': f'https://en.wikisource.org/wiki/{quote(row.get("title", "").replace(" ", "_"))}',
        }
        for row in rows
        if row.get('title')
    ]


def _categories_for(page_ids):
    if not page_ids:
        return {}
    params = {
        'action': 'query',
        'pageids': '|'.join(str(page_id) for page_id in page_ids),
        'prop': 'categories',
        'cllimit': 'max',
        'format': 'json',
        'formatversion': '2',
    }
    try:
        response = requests.get(
            API_URL, params=params, headers={'User-Agent': USER_AGENT}, timeout=60
        )
        response.raise_for_status()
        pages = response.json().get('query', {}).get('pages', [])
    except (requests.RequestException, ValueError):
        return {}
    return {
        page.get('pageid'): [category.get('title', '') for category in page.get('categories', [])]
        for page in pages
    }


def _creators_from_categories(categories):
    creators = []
    for category in categories:
        for prefix in ('Category:Works by ', 'Category:Translations by '):
            if category.startswith(prefix):
                creators.append(category.removeprefix(prefix))
    return creators


def fetch_text(title):
    params = {
        'action': 'parse',
        'page': title,
        'prop': 'text|displaytitle',
        'format': 'json',
        'formatversion': '2',
    }
    try:
        response = requests.get(
            API_URL, params=params, headers={'User-Agent': USER_AGENT}, timeout=90
        )
        response.raise_for_status()
        parsed = response.json().get('parse') or {}
    except (requests.RequestException, ValueError) as exc:
        raise WikisourceError(f'Could not fetch Wikisource text: {exc}')
    html = parsed.get('text', '')
    soup = BeautifulSoup(html, 'html.parser')
    for tag in soup.select('script, style, nav, form, .mw-editsection, .ws-noexport'):
        tag.decompose()
    text = soup.get_text('\n', strip=True)
    if len(text.split()) < 100:
        raise WikisourceError('This Wikisource page is too short to aid the persona.')
    clean_title = BeautifulSoup(parsed.get('displaytitle') or title, 'html.parser').get_text(' ', strip=True)
    source_url = f'https://en.wikisource.org/wiki/{quote(str(title).replace(" ", "_"))}'
    return clean_title, text, source_url
