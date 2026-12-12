import re

import requests
from bs4 import BeautifulSoup
from django.core.management.base import BaseCommand, CommandError

from studio.models import AncientSource, AncientText, AncientTextRevision, Persona
from studio.services import ancient_library


API_URL = 'https://www.sefaria.org/api/texts/{title}'
ENGLISH_VERSION = 'The Holy Scriptures: A New Translation (JPS 1917)'
HEBREW_VERSION = "Tanach with Ta'amei Hamikra"

BOOKS = (
    ('I Kings', 'tanakh-1-kings-solomon-cycle', 11),
    ('II Chronicles', 'tanakh-2-chronicles-solomon-cycle', 9),
    ('Proverbs', 'tanakh-proverbs', None),
    ('Ecclesiastes', 'tanakh-ecclesiastes', None),
    ('Song of Songs', 'tanakh-song-of-songs', None),
)


def _plain(value):
    text = re.sub(r'\s+', ' ', BeautifulSoup(str(value), 'html.parser').get_text(' ')).strip()
    return re.sub(r'\s+([,.;:!?])', r'\1', text)


def _format_chapters(chapters):
    rendered = []
    for chapter_number, verses in enumerate(chapters, start=1):
        rendered.append(f'CHAPTER {chapter_number}')
        for verse_number, verse in enumerate(verses, start=1):
            text = _plain(verse)
            if text:
                rendered.append(f'{chapter_number}:{verse_number} {text}')
    return '\n'.join(rendered)


def _fetch_book(title, chapter_limit=None):
    response = requests.get(
        API_URL.format(title=title),
        params={
            'context': 0,
            'pad': 0,
            'commentary': 0,
            'ven': ENGLISH_VERSION,
            'vhe': HEBREW_VERSION,
        },
        headers={'User-Agent': 'Posthumous Media Studio/1.0 (Sefaria edition importer)'},
        timeout=60,
    )
    response.raise_for_status()
    payload = response.json()
    if payload.get('versionTitle') != ENGLISH_VERSION or payload.get('license') != 'Public Domain':
        raise CommandError(f'{title}: expected public-domain JPS 1917 English edition.')
    if payload.get('heVersionTitle') != HEBREW_VERSION or payload.get('heLicense') != 'Public Domain':
        raise CommandError(f'{title}: expected public-domain Tanach Hebrew edition.')
    english = payload.get('text') or []
    hebrew = payload.get('he') or []
    if chapter_limit:
        english = english[:chapter_limit]
        hebrew = hebrew[:chapter_limit]
    if not english or not hebrew:
        raise CommandError(f'{title}: Sefaria returned an incomplete edition.')
    return _format_chapters(english), _format_chapters(hebrew)


class Command(BaseCommand):
    help = 'Import exact public-domain biblical witnesses linked to King Solomon.'

    def handle(self, *args, **options):
        try:
            solomon = Persona.objects.get(slug='king-solomon')
            source = AncientSource.objects.get(slug='sefaria')
        except (Persona.DoesNotExist, AncientSource.DoesNotExist) as exc:
            raise CommandError('Run seed_roster before importing Solomon’s corpus.') from exc

        for title, external_id, chapter_limit in BOOKS:
            work = AncientText.objects.get(source=source, external_id=external_id)
            english, hebrew = _fetch_book(title, chapter_limit)
            revision, created = ancient_library.ingest_revision(
                source=source,
                external_id=external_id,
                title=work.title,
                record_type=work.record_type,
                tradition=work.tradition,
                language=work.language,
                period=work.period,
                genre=work.genre,
                provenance=work.provenance,
                attribution_note=work.attribution_note,
                source_url=work.source_url,
                rights_note=(
                    'English: JPS 1917, public domain. Hebrew: Tanach with Ta\'amei '
                    'Hamikra, public domain. Digitization supplied by Sefaria.'
                ),
                translation=english,
                edition_text=hebrew,
                editor=(
                    f'{ENGLISH_VERSION}; {HEBREW_VERSION}; Sefaria digital editions'
                ),
                edition_note=(
                    f'Exact named editions retrieved through the Sefaria Texts API. '
                    f'{"Only chapters 1–" + str(chapter_limit) + " retained. " if chapter_limit else ""}'
                    'Linked as an external textual witness, not authenticated personal authorship.'
                ),
                source_date='JPS translation 1917; Sefaria retrieval 2026',
                status=AncientTextRevision.STATUS_APPROVED,
                personas=[solomon],
            )
            marker = '+' if created else '='
            self.stdout.write(
                f'{marker} {work.title}: revision {revision.revision_number}, '
                f'{revision.word_count:,} words'
            )

        self.stdout.write(
            self.style.SUCCESS(
                f'Solomon archive ready: {solomon.ancient_texts.count()} linked records, '
                f'{len(ancient_library.approved_revisions_for(solomon))} approved editions.'
            )
        )
