"""Turn external sources into CorpusDocument records for a persona."""
import re

import requests
from bs4 import BeautifulSoup

from studio.models import CorpusDocument
from studio.services import archive as archive_service
from studio.services import sep as sep_service
from studio.services import gutenberg as gutenberg_service
from studio.services import wikisource as wikisource_service
from studio.services.ollama import embed, OllamaError


def import_sep(persona, slug):
    title, text = sep_service.fetch_entry(slug)
    doc = CorpusDocument.objects.create(
        persona=persona,
        source_type=CorpusDocument.SOURCE_SEP,
        source_ref=slug,
        source_role=CorpusDocument.ROLE_CONTEXT,
        title=title,
        text=text,
        word_count=_count_words(text),
    )
    _embed_document(doc)
    return doc


def import_gutenberg(persona, gutenberg_id, title=None, source_role=CorpusDocument.ROLE_UNCERTAIN):
    existing = CorpusDocument.objects.filter(
        persona=persona,
        source_type=CorpusDocument.SOURCE_GUTENBERG,
        source_ref=str(gutenberg_id),
    ).first()
    if existing:
        return existing
    title, text = gutenberg_service.fetch_book(gutenberg_id, title=title)
    doc = CorpusDocument.objects.create(
        persona=persona,
        source_type=CorpusDocument.SOURCE_GUTENBERG,
        source_ref=str(gutenberg_id),
        source_role=_valid_role(source_role),
        title=title,
        text=text,
        word_count=_count_words(text),
    )
    _embed_document(doc)
    return doc


def add_pasted(persona, title, text, source_role=CorpusDocument.ROLE_UNCERTAIN):
    doc = CorpusDocument.objects.create(
        persona=persona,
        source_type=CorpusDocument.SOURCE_PASTE,
        title=title,
        source_role=_valid_role(source_role),
        text=text,
        word_count=_count_words(text),
    )
    _embed_document(doc)
    return doc


def add_url(persona, url, title=None, source_role=CorpusDocument.ROLE_UNCERTAIN):
    resp = requests.get(url, timeout=60, headers={'User-Agent': 'Mozilla/5.0 (Posthumous Media Studio)'})
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, 'html.parser')
    page_title = soup.find('title')
    main = soup.find('article') or soup.find('main') or soup.body or soup
    for tag in main.select('script, style, nav, form, footer, aside'):
        tag.decompose()
    text = re.sub(r'\n{3,}', '\n\n', main.get_text('\n')).strip()
    title = title or (page_title.get_text(strip=True) if page_title else url)
    doc = CorpusDocument.objects.create(
        persona=persona,
        source_type=CorpusDocument.SOURCE_URL,
        source_ref=url,
        source_role=_valid_role(source_role),
        title=title,
        text=text,
        word_count=_count_words(text),
    )
    _embed_document(doc)
    return doc


def import_archive(persona, identifier, source_role=CorpusDocument.ROLE_UNCERTAIN):
    existing = CorpusDocument.objects.filter(
        persona=persona,
        source_type=CorpusDocument.SOURCE_ARCHIVE,
        source_ref=str(identifier),
    ).first()
    if existing:
        return existing
    title, text, _source_url = archive_service.fetch_text(identifier)
    doc = CorpusDocument.objects.create(
        persona=persona,
        source_type=CorpusDocument.SOURCE_ARCHIVE,
        source_ref=str(identifier),
        source_role=_valid_role(source_role),
        title=title,
        text=text,
        word_count=_count_words(text),
    )
    _embed_document(doc)
    return doc


def import_wikisource(persona, page_title, source_role=CorpusDocument.ROLE_UNCERTAIN):
    existing = CorpusDocument.objects.filter(
        persona=persona,
        source_type=CorpusDocument.SOURCE_WIKISOURCE,
        source_ref=str(page_title),
    ).first()
    if existing:
        return existing
    title, text, _source_url = wikisource_service.fetch_text(page_title)
    doc = CorpusDocument.objects.create(
        persona=persona,
        source_type=CorpusDocument.SOURCE_WIKISOURCE,
        source_ref=str(page_title),
        source_role=_valid_role(source_role),
        title=title,
        text=text,
        word_count=_count_words(text),
    )
    _embed_document(doc)
    return doc


def _count_words(text):
    return len(re.findall(r'\S+', text or ''))


def _valid_role(value):
    valid = {choice[0] for choice in CorpusDocument.ROLE_CHOICES}
    return value if value in valid else CorpusDocument.ROLE_UNCERTAIN


def _embed_document(doc):
    """Best-effort embedding of a corpus document for later retrieval."""
    try:
        vector = embed(doc.text[:6000])
    except (OllamaError, requests.RequestException):
        return
    from studio.models import EmbeddingRecord

    EmbeddingRecord.objects.update_or_create(
        content_type_id=_content_type_id(CorpusDocument),
        object_id=doc.pk,
        defaults={'vector': _dump(vector), 'model': 'embeddinggemma'},
    )


def _content_type_id(model):
    from django.contrib.contenttypes.models import ContentType

    return ContentType.objects.get_for_model(model).pk


def _dump(vector):
    import json

    return json.dumps(vector)
