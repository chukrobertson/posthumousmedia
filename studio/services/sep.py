"""Fetch and parse Stanford Encyclopedia of Philosophy entries."""
import re

import requests
from bs4 import BeautifulSoup

SEP_BASE = 'https://plato.stanford.edu'

HEADERS = {'User-Agent': 'PosthumousMediaPersonaStudio/1.0 (personal research; local use)'}


class SepError(Exception):
    pass


def fetch_entry(slug):
    """Fetch an SEP entry by slug and return (title, text)."""
    slug = slug.strip().strip('/')
    if '/' in slug:
        raise SepError(f'Invalid SEP slug: {slug!r} (use the part after /entries/)')
    url = f'{SEP_BASE}/entries/{slug}/'
    try:
        resp = requests.get(url, headers=HEADERS, timeout=60)
    except requests.RequestException as exc:
        raise SepError(f'Could not reach SEP: {exc}')
    if resp.status_code == 404:
        raise SepError(f'No SEP entry found for slug {slug!r}')
    if resp.status_code >= 400:
        raise SepError(f'SEP returned HTTP {resp.status_code}')
    soup = BeautifulSoup(resp.text, 'html.parser')

    title_el = soup.find('h1', id='title') or soup.find('title')
    title = title_el.get_text(' ', strip=True) if title_el else slug

    parts = []
    main = soup.find('div', id='aueditable')
    if main:
        parts.append(_clean_block(main))
    biblio = soup.find('div', id='bibliography')
    if biblio:
        parts.append('## Bibliography\n\n' + _clean_block(biblio))
    text = '\n\n'.join(parts).strip()
    if not text:
        raise SepError(f'No readable content in SEP entry {slug!r}')
    return title, text


def _clean_block(node):
    for tag in node.select('script, style, .noprint, #sep-cite, .scitabs, nav, form'):
        tag.decompose()
    for br in node.find_all(['br', 'hr']):
        br.replace_with('\n')
    for block in node.find_all(['p', 'li', 'h1', 'h2', 'h3', 'h4', 'blockquote', 'div']):
        block.append('\n')
    text = node.get_text('\n')
    text = re.sub(r'\n{3,}', '\n\n', text)
    return text.strip()
