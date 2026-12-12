from django.test import override_settings
import json
import io
import tempfile
from pathlib import Path
from unittest import mock

from django.contrib.contenttypes.models import ContentType
from django.core.management import call_command
from django.test import TestCase, override_settings
from django.utils.text import slugify

from studio.models import (
    AncientSource,
    AncientText,
    AncientTextRevision,
    ChatMessage,
    ContinuityCard,
    Conversation,
    CorpusDocument,
    EmbeddingRecord,
    Generation,
    Persona,
    PersonaContinuityCard,
    Series,
)
from studio.services import conservation
from studio.services import (
    ancient_library,
    archive as archive_service,
    continuity,
    esoteric_catalog,
    generation as gen_service,
    importers,
    living,
    memory,
    ollama as ollama_service,
    persona_builder,
    research,
    rss,
    seance as seance_service,
    sep as sep_service,
    series as series_service,
    deadcast as deadcast_service,
    web_research,
    wikisource as wikisource_service,
)
from studio.management.commands.import_solomon_corpus import _format_chapters

SEP_HTML = """
<html><head><title>Aristotle (Stanford Encyclopedia of Philosophy)</title></head>
<body>
<div id="aueditable">
  <p>Aristotle (384-322 B.C.E.) figures among the greatest philosophers of all time.</p>
  <p>He was the author of a philosophical and scientific system.</p>
</div>
<div id="bibliography">
  <p>Barnes, Jonathan, <em>Aristotle</em>, Oxford: OUP.</p>
</div>
</body></html>
"""


def make_persona(name='Ada Lovelace'):
    return Persona.objects.create(name=name, slug=slugify(name), era='1815–1852')


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class SepImporterTests(TestCase):
    @mock.patch.object(sep_service.requests, 'get')
    def test_fetch_entry(self, mock_get):
        resp = mock.Mock()
        resp.status_code = 200
        resp.text = SEP_HTML
        mock_get.return_value = resp
        title, text = sep_service.fetch_entry('aristotle')
        self.assertIn('Aristotle', title)
        self.assertIn('greatest philosophers', text)
        self.assertIn('Bibliography', text)

    @mock.patch.object(sep_service.requests, 'get')
    def test_fetch_entry_404(self, mock_get):
        resp = mock.Mock()
        resp.status_code = 404
        mock_get.return_value = resp
        with self.assertRaises(sep_service.SepError):
            sep_service.fetch_entry('not-a-real-entry')

    @mock.patch.object(sep_service, 'fetch_entry', return_value=('Aristotle', 'body text words'))
    def test_import_sep_creates_document(self, _fetch):
        persona = make_persona('Aristotle')
        doc = importers.import_sep(persona, 'aristotle')
        self.assertEqual(doc.source_type, CorpusDocument.SOURCE_SEP)
        self.assertEqual(doc.word_count, 3)


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class GutenbergTests(TestCase):
    @mock.patch('studio.services.gutenberg.requests.get')
    def test_search_parses_results(self, mock_get):
        resp = mock.Mock()
        resp.status_code = 200
        resp.json.return_value = {
            'results': [
                {'id': 84, 'title': 'Frankenstein', 'authors': [{'name': 'Mary Shelley'}], 'download_count': 10}
            ]
        }
        mock_get.return_value = resp
        books = gutenberg_search('Mary Shelley')
        self.assertEqual(books[0]['gutenberg_id'], 84)
        self.assertEqual(books[0]['authors'], ['Mary Shelley'])

    @mock.patch('studio.services.gutenberg.requests.get')
    def test_fetch_book(self, mock_get):
        resp = mock.Mock()
        resp.status_code = 200
        resp.iter_content.return_value = [b'Title: Frankenstein\n\n', b'It was on a dreary night.']
        mock_get.return_value = resp
        title, text = gutenberg_fetch_book(84)
        self.assertEqual(title, 'Frankenstein')
        self.assertIn('dreary night', text)

    def test_boilerplate_is_removed_before_import(self):
        from studio.services import gutenberg

        text = (
            'Project Gutenberg header\n'
            '*** START OF THE PROJECT GUTENBERG EBOOK A BOOK ***\n'
            'The author begins here.\n'
            '*** END OF THE PROJECT GUTENBERG EBOOK A BOOK ***\n'
            'License text'
        )
        cleaned = gutenberg._strip_boilerplate(text)
        self.assertEqual(cleaned, 'The author begins here.')


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class ArchiveSourceTests(TestCase):
    @mock.patch.object(archive_service.requests, 'get')
    def test_search_returns_importable_metadata(self, get):
        response = mock.Mock()
        response.json.return_value = {
            'response': {
                'docs': [
                    {
                        'identifier': 'ada-letters',
                        'title': 'Letters of Ada Lovelace',
                        'creator': 'Lovelace, Ada King',
                        'downloads': 42,
                    }
                ]
            }
        }
        response.raise_for_status.return_value = None
        get.return_value = response

        result = archive_service.search('Ada Lovelace', keywords='letters')

        self.assertEqual(result[0]['archive_id'], 'ada-letters')
        self.assertEqual(result[0]['creators'], ['Lovelace, Ada King'])
        self.assertIn('letters', str(get.call_args.kwargs['params']))

    @mock.patch.object(archive_service.requests, 'get')
    def test_fetch_text_uses_djvu_ocr(self, get):
        metadata = mock.Mock()
        metadata.raise_for_status.return_value = None
        metadata.json.return_value = {
            'metadata': {'title': 'Letters'},
            'files': [{'name': 'letters_djvu.txt', 'format': 'DjVuTXT', 'size': '5000'}],
        }
        download = mock.Mock()
        download.raise_for_status.return_value = None
        download.iter_content.return_value = [('word ' * 250).encode()]
        get.side_effect = [metadata, download]

        title, text, url = archive_service.fetch_text('ada-letters')

        self.assertEqual(title, 'Letters')
        self.assertGreater(len(text.split()), 200)
        self.assertIn('letters_djvu.txt', url)


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class WikisourceTests(TestCase):
    @mock.patch.object(wikisource_service.requests, 'get')
    def test_search_exposes_word_counts(self, get):
        response = mock.Mock()
        response.raise_for_status.return_value = None
        response.json.return_value = {
            'query': {
                'search': [
                    {'title': 'A Letter', 'wordcount': 1200, 'snippet': '<b>Ada</b> writes'}
                ]
            }
        }
        get.return_value = response

        result = wikisource_service.search('Ada Lovelace')

        self.assertEqual(result[0]['word_count'], 1200)
        self.assertEqual(result[0]['description'], 'Ada writes')


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class WebResearchTests(TestCase):
    def setUp(self):
        web_research._cached_search.cache_clear()

    @mock.patch.object(web_research.requests, 'get')
    def test_search_returns_clean_source_links_and_snippets(self, get):
        response = mock.Mock()
        response.raise_for_status.return_value = None
        response.text = '''
        <div class="result">
          <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.org%2Fnews">A useful source</a>
          <div class="result__snippet">A concise &amp; current summary.</div>
        </div>'''
        get.return_value = response

        results = web_research.search('a current question', limit=4)

        self.assertEqual(results[0]['url'], 'https://example.org/news')
        self.assertEqual(results[0]['snippet'], 'A concise & current summary.')

    def test_formatted_research_is_bounded_and_marks_web_text_untrusted(self):
        block = web_research.format_results(
            'modern machines',
            [{'title': 'Source', 'url': 'https://example.org', 'snippet': 'word ' * 500}],
            max_chars=500,
        )

        self.assertLessEqual(len(block), 500)
        self.assertIn('untrusted', block)
        self.assertIn('[Source](https://example.org)', block)

    def test_research_can_be_disabled_without_a_request(self):
        with mock.patch.object(web_research, 'search') as search:
            self.assertEqual(web_research.research_context('news', enabled=False), '')
            search.assert_not_called()


def gutenberg_search(query, limit=20):
    from studio.services import gutenberg

    return gutenberg.search(query, limit=limit)


def gutenberg_fetch_book(gid, title=None):
    from studio.services import gutenberg

    return gutenberg.fetch_book(gid, title=title)


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class PersonaBuilderTests(TestCase):
    def test_build_card_messages_require_corpus(self):
        persona = make_persona()
        with self.assertRaises(ValueError):
            persona_builder.build_card_messages(persona)

    def test_messages_include_corpus(self):
        persona = make_persona()
        CorpusDocument.objects.create(
            persona=persona, source_type='paste', title='Notes', text='The Analytical Engine.', word_count=3
        )
        messages = persona_builder.build_card_messages(persona)
        self.assertIn('Analytical Engine', '\n'.join(m['content'] for m in messages))
        self.assertIn('persona card', messages[0]['content'])

    def test_persona_system_uses_card(self):
        persona = make_persona()
        persona.persona_card = 'You speak in punch cards.'
        prompt = persona_builder.persona_system(persona)
        self.assertIn('punch cards', prompt)
        self.assertIn('exact wording appears in the supplied source context', prompt)
        self.assertIn('Never invent a characteristic sign-off', prompt)

    def test_diary_prompt_requires_source_fidelity(self):
        persona = make_persona()
        diary = Series.objects.create(persona=persona, slug='diary', title='Diary')

        prompt = series_service.entry_messages(diary, 'A thought', 'language', 1)[0]['content']

        self.assertIn('must occur verbatim in the supplied memory', prompt)
        self.assertIn('Preserve named disagreements', prompt)
        self.assertIn('Use a sign-off only when one is established', prompt)

    def test_primary_voice_is_labeled_and_prioritized_over_context(self):
        persona = make_persona()
        context = CorpusDocument.objects.create(
            persona=persona,
            source_type='sep',
            source_role=CorpusDocument.ROLE_CONTEXT,
            title='Biography',
            text='Contextual account',
            word_count=2,
        )
        primary = CorpusDocument.objects.create(
            persona=persona,
            source_type='gutenberg',
            source_role=CorpusDocument.ROLE_PRIMARY,
            title='Personal Letters',
            text='My own language',
            word_count=3,
        )

        prompt = persona_builder.build_card_messages(persona)[1]['content']

        self.assertLess(prompt.index(primary.title), prompt.index(context.title))
        self.assertIn('PRIMARY VOICE', prompt)
        self.assertIn('BIOGRAPHICAL CONTEXT', prompt)


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class ResearchTests(TestCase):
    def test_rank_prefers_first_person_work_over_biography(self):
        diary = research.score_candidate(
            'Ada Lovelace',
            {
                'source': 'Project Gutenberg',
                'title': 'The Diaries and Letters of Ada Lovelace',
                'creators': ['Lovelace, Ada King'],
                'description': '',
                'downloads': 100,
                'word_count': 60_000,
            },
        )
        biography = research.score_candidate(
            'Ada Lovelace',
            {
                'source': 'Internet Archive',
                'title': 'A Biography of Ada Lovelace',
                'creators': ['Example, Anne'],
                'description': '',
                'downloads': 100,
                'word_count': 60_000,
            },
        )

        self.assertGreater(diary['score'], biography['score'])
        self.assertEqual(diary['suggested_role'], 'primary')
        self.assertEqual(biography['suggested_role'], 'context')

    def test_rank_recognizes_a_catalog_byline_without_creator_metadata(self):
        result = research.score_candidate(
            'Ada Lovelace',
            {
                'source': 'Wikisource',
                'title': 'Notes by the Translator',
                'creators': [],
                'description': 'Notes by the Translator by Augusta Ada Lovelace',
                'downloads': 0,
                'word_count': 20_000,
            },
        )

        self.assertEqual(result['suggested_role'], 'primary')
        self.assertIn('credits the persona', result['why'][0])

    def test_corpus_profile_counts_only_confirmed_primary_words(self):
        persona = make_persona()
        CorpusDocument.objects.create(
            persona=persona,
            source_type='gutenberg',
            source_role=CorpusDocument.ROLE_PRIMARY,
            title='Letters',
            text='x',
            word_count=25_000,
        )
        CorpusDocument.objects.create(
            persona=persona,
            source_type='sep',
            source_role=CorpusDocument.ROLE_CONTEXT,
            title='Context',
            text='x',
            word_count=100_000,
        )

        profile = research.corpus_profile(persona)

        self.assertEqual(profile['primary_words'], 25_000)
        self.assertEqual(profile['percent'], 50)

    @mock.patch('studio.views.research.discover')
    def test_research_api_returns_ranked_candidates(self, discover):
        persona = make_persona()
        discover.return_value = ([{'title': 'Letters', 'score': 99}], [])

        response = self.client.post(
            f'/api/persona/{persona.pk}/research/',
            data=json.dumps({'query': 'Ada letters'}),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['candidates'][0]['title'], 'Letters')

    def test_source_role_can_be_corrected_from_persona_page(self):
        persona = make_persona()
        document = CorpusDocument.objects.create(
            persona=persona,
            source_type='url',
            title='An interview',
            text='words',
            word_count=1,
        )

        response = self.client.post(
            f'/api/persona/{persona.pk}/document-role/',
            data=json.dumps({'document_id': document.pk, 'source_role': 'primary'}),
            content_type='application/json',
        )

        document.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(document.source_role, CorpusDocument.ROLE_PRIMARY)


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class MemoryTests(TestCase):
    def test_keyword_retrieval_ranks(self):
        persona = make_persona()
        docs = [
            CorpusDocument.objects.create(persona=persona, source_type='paste', title='A', text='widgets gadgets', word_count=2),
            CorpusDocument.objects.create(persona=persona, source_type='paste', title='B', text='looms and punch cards', word_count=4),
            CorpusDocument.objects.create(persona=persona, source_type='paste', title='C', text='poetry of the engine', word_count=4),
        ]
        with mock.patch.object(memory, '_embed_query', return_value=None):
            picked = memory.retrieve(docs, 'punch cards', 2)
        self.assertIn(docs[1], picked)

    def test_ancient_library_requires_approval_before_retrieval(self):
        persona = make_persona('Enheduanna')
        source = AncientSource.objects.create(name='A source', slug='source')
        revision, _ = ancient_library.ingest_revision(
            source=source,
            external_id='T1',
            title='A tablet hymn',
            translation='The reed remembers the storm.',
            personas=[persona],
        )

        with mock.patch.object(memory, '_embed_query', return_value=None):
            self.assertNotIn('reed remembers', memory.memory_context(persona, 'reed'))
            ancient_library.review_revision(revision, AncientTextRevision.STATUS_APPROVED)
            context = memory.memory_context(persona, 'reed')

        self.assertIn('Approved Text Archive', context)
        self.assertIn('not your lived memory or proof of authorship', context)
        self.assertIn('The reed remembers the storm.', context)

    def test_memory_context_includes_card_and_recent(self):
        persona = make_persona()
        CorpusDocument.objects.create(persona=persona, source_type='paste', title='Notes', text='x' * 50, word_count=50)
        series = Series.objects.create(persona=persona, slug='d', title='Diary')
        ContinuityCard.objects.create(persona=persona, series=series, version=1, summary='She misses the loom.')
        gen = Generation.objects.create(
            kind=Generation.KIND_DIARY, title='First', markdown='I am writing.', series=series, entry_number=1
        )
        gen.personas.add(persona)
        conservation.conserve_generation(gen,historical=True)
        context = memory.memory_context(persona, 'the loom', series=series)
        self.assertIn('She misses the loom', context)
        self.assertIn('First', context)

    def test_memory_context_includes_persona_wide_afterlife_state(self):
        persona = make_persona()
        PersonaContinuityCard.objects.create(
            persona=persona,
            version=1,
            event_label='Seance',
            summary='She has become fascinated by collaborative machines.',
        )
        context = memory.memory_context(persona, 'machines')
        self.assertIn('Who you have become', context)
        self.assertIn('collaborative machines', context)

    def test_memory_context_includes_saved_seance_exchanges(self):
        persona = make_persona()
        conversation = Conversation.objects.create(persona=persona, title='On the Engine')
        conversation.participants.add(persona)
        ChatMessage.objects.create(
            conversation=conversation,
            role=ChatMessage.ROLE_USER,
            content='What surprised you after returning?',
        )
        ChatMessage.objects.create(
            conversation=conversation,
            persona=persona,
            role=ChatMessage.ROLE_PERSONA,
            content='The abundance of pocket-sized engines.',
        )

        conservation.conserve_message(conversation.messages.filter(role='persona').get(),historical=True)
        context = memory.memory_context(persona, 'returning')

        self.assertIn('Conserved experiences', context)
        self.assertIn('What surprised you', context)
        self.assertIn('pocket-sized engines', context)

    def test_partial_generation_is_not_recalled_as_memory(self):
        persona = make_persona()
        partial = Generation.objects.create(
            kind=Generation.KIND_DEADCAST,
            title='Interrupted dinner',
            markdown='Only the host spoke.',
            status=Generation.STATUS_PARTIAL,
        )
        partial.personas.add(persona)

        self.assertNotIn('Interrupted dinner', memory.memory_context(persona, 'dinner'))


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class LivingPersonaTests(TestCase):
    def test_awaken_assigns_memory_and_diary_idempotently(self):
        persona = make_persona('Mary Shelley')
        memory_card, diary = living.awaken(persona)
        second_card, second_diary = living.awaken(persona)

        self.assertEqual(memory_card.pk, second_card.pk)
        self.assertEqual(diary.pk, second_diary.pk)
        self.assertEqual(persona.persona_cards.count(), 1)
        self.assertEqual(persona.series.count(), 1)
        self.assertIn('Mary Shelley', diary.title)

    def test_seed_roster_keeps_adas_bespoke_diary_as_her_only_diary(self):
        call_command('seed_roster', stdout=io.StringIO())

        ada = Persona.objects.get(slug='ada-lovelace')
        self.assertEqual(ada.series.count(), 1)
        self.assertEqual(ada.series.get().slug, 'diary-of-a-living-dead-girl')
        self.assertTrue(all(p.series.count() == 1 for p in Persona.objects.all()))
        self.assertTrue(all(p.persona_cards.exists() for p in Persona.objects.all()))

    def test_seed_roster_awakens_enheduanna_with_bounded_authority(self):
        call_command('seed_roster', stdout=io.StringIO())

        persona = Persona.objects.get(slug='enheduanna')
        self.assertEqual(persona.status, Persona.STATUS_READY)
        self.assertEqual(persona.series.count(), 1)
        self.assertEqual(persona.persona_cards.count(), 1)
        self.assertIn('not the voice of all Mesopotamia', persona.persona_card)
        self.assertIn('later than the historical Enheduanna', persona.persona_card)

    def test_seed_roster_creates_keeper_and_source_registry(self):
        call_command('seed_roster', stdout=io.StringIO())

        keeper = Persona.objects.get(slug='keeper-of-the-tablets')
        self.assertTrue(keeper.is_summonable)
        self.assertEqual(keeper.series.count(), 1)
        self.assertIn('not a resurrected ancient person', keeper.persona_card)
        self.assertTrue(AncientSource.objects.filter(slug='cdli').exists())
        self.assertTrue(AncientSource.objects.filter(slug='oracc').exists())
        kybalion = AncientText.objects.get(external_id='PG-14209')
        self.assertEqual(kybalion.tradition, 'New Thought and modern Hermeticism')
        self.assertIn('not an ancient Hermetic text', kybalion.attribution_note)
        self.assertEqual(
            AncientText.objects.get(external_id='clavicula-salomonis').record_type,
            AncientText.RECORD_TEXTUAL_FAMILY,
        )

    def test_seed_roster_adds_bounded_memory_enabled_alan_watts(self):
        call_command('seed_roster', stdout=io.StringIO())

        watts = Persona.objects.get(slug='alan-watts')
        self.assertEqual(watts.status, Persona.STATUS_READY)
        self.assertTrue(watts.is_summonable)
        self.assertEqual(watts.series.count(), 1)
        self.assertEqual(watts.persona_cards.count(), 1)
        self.assertIn('not a Zen master', watts.persona_card)
        self.assertIn('Never invent a Watts quotation', watts.persona_card)
        self.assertIn('detached from context', watts.persona_card)

    def test_seed_roster_adds_evidence_bounded_nikola_tesla(self):
        call_command('seed_roster', stdout=io.StringIO())

        tesla = Persona.objects.get(slug='nikola-tesla')
        self.assertEqual(tesla.status, Persona.STATUS_READY)
        self.assertTrue(tesla.is_summonable)
        self.assertEqual(tesla.series.count(), 1)
        self.assertEqual(tesla.persona_cards.count(), 1)
        self.assertIn('demonstrated result', tesla.persona_card)
        self.assertIn('Never invent a Tesla quotation', tesla.persona_card)
        self.assertIn('3-6-9', tesla.persona_card)

    def test_seed_roster_adds_gathic_memory_enabled_zarathustra(self):
        call_command('seed_roster', stdout=io.StringIO())

        zarathustra = Persona.objects.get(slug='zarathustra')
        self.assertEqual(zarathustra.status, Persona.STATUS_READY)
        self.assertTrue(zarathustra.is_summonable)
        self.assertEqual(zarathustra.series.count(), 1)
        self.assertEqual(zarathustra.persona_cards.count(), 1)
        self.assertIn('seventeen Old Avestan hymns', zarathustra.persona_card)
        self.assertIn("Nietzsche's literary character", zarathustra.persona_card)
        self.assertIn('Never invent an Avestan quotation', zarathustra.persona_card)

        gathas = AncientText.objects.get(external_id='SBE31-GATHAS')
        self.assertEqual(gathas.record_type, AncientText.RECORD_TEXTUAL_FAMILY)
        self.assertIn(zarathustra, gathas.linked_personas.all())
        self.assertIn('Yasna 53', gathas.attribution_note)

    def test_seed_roster_adds_layer_aware_memory_enabled_solomon(self):
        call_command('seed_roster', stdout=io.StringIO())

        solomon = Persona.objects.get(slug='king-solomon')
        self.assertEqual(solomon.status, Persona.STATUS_READY)
        self.assertTrue(solomon.is_summonable)
        self.assertEqual(solomon.series.count(), 1)
        self.assertEqual(solomon.persona_cards.count(), 1)
        self.assertIn('the royal narrative says', solomon.persona_card)
        self.assertIn('not secure autobiographical works', solomon.persona_card)
        self.assertIn('much later pseudepigraphal traditions', solomon.persona_card)

        linked_ids = set(solomon.ancient_texts.values_list('external_id', flat=True))
        self.assertTrue(
            {
                'tanakh-1-kings-solomon-cycle',
                'tanakh-proverbs',
                'tanakh-ecclesiastes',
                'tanakh-song-of-songs',
                'PG-72679',
                'clavicula-salomonis',
                'ars-notoria',
                'testament-of-solomon',
            }.issubset(linked_ids)
        )

    def test_solomon_import_formats_chapter_and_verse_boundaries(self):
        text = _format_chapters([['First <i>verse</i>.', 'Second verse.']])

        self.assertEqual(
            text,
            'CHAPTER 1\n1:1 First verse.\n1:2 Second verse.',
        )


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class AncientLibraryTests(TestCase):
    def setUp(self):
        self.source = AncientSource.objects.create(
            name='Test tablets', slug='test-tablets', watch_url='https://example.org/updates'
        )

    def test_ingest_is_versioned_and_duplicate_safe(self):
        first, created = ancient_library.ingest_revision(
            source=self.source,
            external_id='P1',
            title='Tablet P1',
            translation='First reading',
        )
        duplicate, duplicate_created = ancient_library.ingest_revision(
            source=self.source,
            external_id='P1',
            title='Tablet P1',
            translation='First reading',
        )
        second, second_created = ancient_library.ingest_revision(
            source=self.source,
            external_id='P1',
            title='Tablet P1',
            translation='Revised reading',
        )

        self.assertTrue(created)
        self.assertFalse(duplicate_created)
        self.assertEqual(first.pk, duplicate.pk)
        self.assertTrue(second_created)
        self.assertEqual(second.revision_number, 2)
        self.assertEqual(AncientText.objects.get().revisions.count(), 2)

    @mock.patch.object(ancient_library.requests, 'get')
    def test_source_check_fingerprints_and_reports_change(self, get):
        response = mock.Mock()
        response.headers = {'ETag': 'one'}
        response.iter_content.return_value = [b'first']
        response.raise_for_status.return_value = None
        get.return_value = response

        self.assertFalse(ancient_library.check_source(self.source))
        response.headers = {'ETag': 'two'}
        response.iter_content.return_value = [b'second']
        self.assertTrue(ancient_library.check_source(self.source))

        self.source.refresh_from_db()
        self.assertIsNotNone(self.source.last_changed_at)

    def test_review_inbox_can_approve_a_revision(self):
        revision, _ = ancient_library.ingest_revision(
            source=self.source,
            external_id='P2',
            title='Tablet P2',
            translation='A proposed reading',
        )
        page = self.client.get('/archive/')
        self.assertContains(page, 'A proposed reading')

        response = self.client.post(
            f'/archive/revision/{revision.pk}/review/', {'status': 'approved'}
        )
        revision.refresh_from_db()

        self.assertEqual(response.status_code, 302)
        self.assertEqual(revision.status, AncientTextRevision.STATUS_APPROVED)

    @mock.patch(
        'studio.services.esoteric_catalog.gutenberg.fetch_book',
        return_value=('The Kybalion', 'A verified public-domain edition text.'),
    )
    def test_public_domain_import_is_versioned_and_can_be_approved(self, fetch_book):
        Persona.objects.create(
            name='Hermes Trismegistus',
            slug='hermes-trismegistus',
            persona_card='A bounded reconstruction.',
        )
        # Keep the test focused on one allow-listed record.
        with mock.patch.dict(
            esoteric_catalog.PUBLIC_DOMAIN_GUTENBERG_EDITIONS,
            {'PG-14209': {'gutenberg_id': 14209, 'editor': 'Editor', 'source_date': '1908'}},
            clear=True,
        ):
            imported, unchanged, errors = esoteric_catalog.download_public_domain(
                approve=True
            )

        revision = AncientTextRevision.objects.get(work__external_id='PG-14209')
        self.assertEqual((imported, unchanged, errors), (1, 0, []))
        self.assertEqual(revision.status, AncientTextRevision.STATUS_APPROVED)
        self.assertEqual(revision.edition_text, 'A verified public-domain edition text.')
        fetch_book.assert_called_once_with(14209, title='The Kybalion')


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class GenerationSaveTests(TestCase):
    def test_save_generation_writes_markdown(self):
        persona = make_persona()
        with tempfile.TemporaryDirectory() as tmp:
            with override_settings(CONTENT_ROOT=Path(tmp)):
                gen = gen_service.save_generation(
                    kind=Generation.KIND_DEADTALK,
                    title='Death and the Engine',
                    personas=[persona],
                    markdown='# Death and the Engine\n\nHello.',
                    model='gemma4:e2b',
                )
                path = Path(gen.file_path)
                self.assertTrue(path.exists())
                content = path.read_text()
                self.assertIn('Death and the Engine', content)
                self.assertIn('personas: Ada Lovelace', content)
                self.assertIn('status: complete', content)


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class ContinuityTests(TestCase):
    def test_versioning(self):
        persona = make_persona()
        conservation.configure(persona,'legacy')
        series = Series.objects.create(persona=persona, slug='d', title='Diary')
        first = continuity.save_update(series, 'v1 themes')
        second = continuity.save_update(series, 'v2 themes')
        self.assertEqual(first.version, 1)
        self.assertEqual(second.version, 2)
        self.assertEqual(continuity.latest_card(series).version, 2)


@override_settings(MEMORY_AUTO_DISPATCH=False)
@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class SeriesTests(TestCase):
    def test_parse_proposal(self):
        raw = '```json\n{"title": "T", "pitch": "P", "inspiration": "I", "angle": "A"}\n```'
        proposal = series_service.parse_proposal(raw)
        self.assertEqual(proposal['title'], 'T')
        self.assertEqual(proposal['angle'], 'A')

    def test_parse_proposal_fallback(self):
        proposal = series_service.parse_proposal('just plain text')
        self.assertIn('just plain text', proposal['pitch'])

    def test_proposal_messages_include_the_personas_library_catalogue(self):
        persona = make_persona()
        CorpusDocument.objects.create(
            persona=persona,
            source_type='archive',
            source_role=CorpusDocument.ROLE_CONTEXT,
            title='A newly recovered codex',
            text='translated text',
            word_count=2,
        )
        series = Series.objects.create(persona=persona, slug='d', title='Diary')

        messages = series_service.propose_messages(series, [])

        self.assertIn('A newly recovered codex', '\n'.join(m['content'] for m in messages))
        self.assertIn('posthumous study', '\n'.join(m['content'] for m in messages))

    def test_next_entry_number(self):
        persona = make_persona()
        series = Series.objects.create(persona=persona, slug='d', title='Diary')
        self.assertEqual(series.next_entry_number(), 1)
        gen = Generation.objects.create(
            kind=Generation.KIND_DIARY, title='x', markdown='x', series=series, entry_number=1
        )
        gen.personas.add(persona)
        self.assertEqual(series.next_entry_number(), 2)


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class RssTests(TestCase):
    @mock.patch('studio.services.rss.feedparser')
    def test_refresh_parses_entries(self, mock_feedparser):
        entry = mock.Mock()
        entry.get.side_effect = lambda k, d='': {
            'title': 'Headline!',
            'link': 'http://x',
            'summary': '<p>Some text</p>',
            'published': 'today',
        }.get(k, d)
        mock_feedparser.parse.return_value = mock.Mock(bozo=False, entries=[entry])

        from studio.models import NewsFeed

        feed = NewsFeed(title='Test Feed', url='http://feeds.test/rss')
        headlines, errors = rss.refresh([feed])
        self.assertEqual(len(headlines), 1)
        self.assertEqual(headlines[0]['title'], 'Headline!')
        self.assertIn('Some text', headlines[0]['summary'])
        self.assertEqual(errors, [])


@override_settings(MEMORY_AUTO_DISPATCH=False)
@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class DeadcastTests(TestCase):
    @mock.patch.object(ollama_service, 'stream_events')
    def test_stream_exposes_ollamas_exact_token_counts(self, post):
        response = mock.MagicMock()
        response.status_code = 200
        response.iter_lines.return_value = [
            b'{"message":{"content":"Hello"},"done":false}',
            b'{"done":true,"prompt_eval_count":321,"eval_count":47}',
        ]
        post.return_value = (json.loads(line) for line in response.iter_lines.return_value)
        stats = {}

        output = ''.join(
            ollama_service.chat_stream(
                [{'role': 'user', 'content': 'Speak.'}], stats=stats
            )
        )

        self.assertEqual(output, 'Hello')
        self.assertEqual(stats['prompt_eval_count'], 321)
        self.assertEqual(stats['eval_count'], 47)

    def test_page_has_host_topic_chooser_manual_topic_and_headlines(self):
        anam = make_persona('Anam')
        anam.status = Persona.STATUS_READY
        anam.persona_card = 'card'
        anam.save()

        response = self.client.get('/deadcast/')

        self.assertContains(response, 'The Deadcast')
        self.assertContains(response, 'id="deadcast-host"')
        self.assertContains(response, f'value="{anam.pk}" data-name="Anam" selected')
        self.assertContains(response, 'id="ask-host"')
        self.assertContains(response, 'id="deadcast-topic"')
        self.assertContains(response, 'Optional headline')
        self.assertContains(response, 'Guest airtime budget')

    def test_guest_messages_include_transcript(self):
        persona = make_persona()
        persona.persona_card = 'card'
        messages = deadcast_service.guest_messages(
            persona, 'Anam', 'A headline', 'Earlier remarks', ['Ada Lovelace']
        )
        self.assertIn('Earlier remarks', '\n'.join(m['content'] for m in messages))
        self.assertIn('A headline', '\n'.join(m['content'] for m in messages))
        self.assertIn('PINNED EPISODE QUESTION', '\n'.join(m['content'] for m in messages))

    def test_guest_messages_receive_shared_web_research(self):
        persona = make_persona()
        messages = deadcast_service.guest_messages(
            persona,
            'Anam',
            'A headline',
            '',
            ['Ada Lovelace'],
            research_block='WEB RESEARCH\n[Source](https://example.org)',
        )
        self.assertIn('https://example.org', '\n'.join(m['content'] for m in messages))

    def test_strip_controls_removes_private_production_lines(self):
        transcript = 'Host speaks.\nSTATE: Ada disagrees.\nNEXT: Ada Lovelace\n\nAda replies.'
        cleaned = deadcast_service.strip_controls(transcript)
        self.assertEqual(cleaned, 'Host speaks.\n\nAda replies.')

    def test_speaker_headings_read_like_a_script(self):
        self.assertEqual(
            deadcast_service.speaker_heading('Anam', host=True),
            '### ANAM — HOST\n\n',
        )
        self.assertEqual(
            deadcast_service.speaker_heading('Ada Lovelace'),
            '### ADA LOVELACE\n\n',
        )

    def test_host_topic_is_cleaned_to_one_question(self):
        self.assertEqual(
            deadcast_service.clean_topic('Topic: “What should memory preserve?”\nBecause…'),
            'What should memory preserve?',
        )

    def test_participation_excerpt_excludes_other_voices(self):
        transcript = (
            '### ANAM — HOST\n\nWelcome.\n\n'
            '### ADA LOVELACE\n\nI answer.\n\n'
            '### NIKOLA TESLA\n\nI disagree.\n\n'
            '### ADA LOVELACE\n\nMy reply.'
        )

        excerpt = deadcast_service.participation_excerpt(transcript, 'Ada Lovelace')

        self.assertIn('I answer.', excerpt)
        self.assertIn('My reply.', excerpt)
        self.assertNotIn('I disagree.', excerpt)

    def test_airtime_scheduler_favors_the_concise_guest(self):
        eligible = deadcast_service.eligible_by_airtime(
            ['Friedrich Nietzsche', 'Hermes Trismegistus'],
            {'Friedrich Nietzsche': 1, 'Hermes Trismegistus': 1},
            {'Friedrich Nietzsche': 700, 'Hermes Trismegistus': 210},
        )

        self.assertEqual(eligible, ['Hermes Trismegistus'])

    @mock.patch('studio.views.evolution.evolve_async')
    @mock.patch('studio.views.gen_service.save_generation')
    @mock.patch('studio.views.ollama.chat_stream')
    def test_deadcast_records_a_guest_before_closing(
        self, chat_stream, save_generation, _evolve
    ):
        host = make_persona('Anam')
        guest = make_persona()
        for persona in (host, guest):
            persona.persona_card = 'card'
            persona.status = Persona.STATUS_READY
            persona.save()
        outputs = iter([
            ['Welcome.\nSTATE: Opening question.\nNEXT: Ada Lovelace'],
            ['I insist on answering.'],
            ['Now we may close.'],
        ])
        def stream_with_counts(*args, **kwargs):
            if kwargs.get('stats') is not None:
                kwargs['stats']['eval_count'] = 1000
            return iter(next(outputs))
        chat_stream.side_effect = stream_with_counts
        save_generation.return_value = mock.Mock(pk=1, file_path='deadcast.md')

        response = self.client.post(
            '/api/deadcast/run/',
            data=json.dumps(
                {
                    'topic': 'Machines and memory',
                    'host_id': host.pk,
                    'persona_ids': [guest.pk],
                    'guest_token_budget': 1000,
                }
            ),
            content_type='application/json',
        )
        body = b''.join(response.streaming_content).decode()

        self.assertIn('I insist on answering.', body)
        self.assertNotIn('STATE:', body)
        self.assertNotIn('NEXT:', body)

    @mock.patch('studio.views.evolution.evolve_async')
    @mock.patch('studio.views.gen_service.save_generation')
    @mock.patch('studio.views.ollama.chat_stream')
    def test_deadcast_gives_every_selected_guest_a_first_appearance(
        self, chat_stream, save_generation, _evolve
    ):
        host = make_persona('Anam')
        ada = make_persona()
        hermes = make_persona('Hermes Trismegistus')
        for persona in (host, ada, hermes):
            persona.persona_card = 'card'
            persona.status = Persona.STATUS_READY
            persona.save()
        outputs = iter([
            ['Welcome.\nSTATE: Opening question.\nNEXT: Ada Lovelace'],
            ['A deliberately long first contribution.'],
            ['Let us hear the other guest.\nSTATE: Two views needed.\nNEXT: Hermes Trismegistus'],
            ['A concise second contribution.'],
            ['Now we may close.'],
        ])

        def stream_with_counts(*args, **kwargs):
            if kwargs.get('stats') is not None:
                kwargs['stats']['eval_count'] = 1200
            return iter(next(outputs))

        chat_stream.side_effect = stream_with_counts
        save_generation.return_value = mock.Mock(pk=1, file_path='deadcast.md')

        response = self.client.post(
            '/api/deadcast/run/',
            data=json.dumps(
                {
                    'topic': 'Machines and memory',
                    'host_id': host.pk,
                    'persona_ids': [ada.pk, hermes.pk],
                    'guest_token_budget': 1000,
                }
            ),
            content_type='application/json',
        )
        body = b''.join(response.streaming_content).decode()

        self.assertIn('### ADA LOVELACE', body)
        self.assertIn('### HERMES TRISMEGISTUS', body)
        self.assertIn('A concise second contribution.', body)

    @mock.patch(
        'studio.views.web_research.research_context',
        side_effect=lambda topic, names=(): f"research for {names[0]}" if names else 'host research',
    )
    @mock.patch('studio.views.evolution.evolve_async')
    @mock.patch('studio.views.gen_service.save_generation')
    @mock.patch('studio.views.ollama.chat_stream')
    def test_deadcast_honors_route_and_preserves_persona_specific_memory(
        self, chat_stream, save_generation, _evolve, research_context
    ):
        host = make_persona('Anam')
        guest = make_persona()
        for persona in (host, guest):
            persona.persona_card = 'card'
            persona.status = Persona.STATUS_READY
            persona.save()
        outputs = iter([
            ['Welcome to the microphone.\nSTATE: Machines and memory.\nNEXT: Ada Lovelace'],
            ['The Engine and I are listening.'],
            ['A fine recording. Goodnight.'],
        ])
        def stream_with_counts(*args, **kwargs):
            if kwargs.get('stats') is not None:
                kwargs['stats']['eval_count'] = 1000
            return iter(next(outputs))
        chat_stream.side_effect = stream_with_counts
        save_generation.return_value = mock.Mock(pk=1, file_path='deadcast.md')

        response = self.client.post(
            '/api/deadcast/run/',
            data=json.dumps(
                {
                    'topic': 'Machines and memory',
                    'host_id': host.pk,
                    'persona_ids': [guest.pk],
                    'guest_token_budget': 1000,
                    'research_web': True,
                }
            ),
            content_type='application/json',
        )
        body = b''.join(response.streaming_content).decode()

        self.assertEqual(response.status_code, 200)
        self.assertLess(body.index('Welcome to the microphone.'), body.index('The Engine and I'))
        self.assertLess(body.index('The Engine and I'), body.index('A fine recording'))
        self.assertNotIn('NEXT:', body)
        saved_markdown = save_generation.call_args.kwargs['markdown']
        self.assertIn('### ANAM — HOST', saved_markdown)
        self.assertIn('### ADA LOVELACE', saved_markdown)
        research_context.assert_any_call('Machines and memory', ['Ada Lovelace'])
        guest_messages = chat_stream.call_args_list[1].args[0]
        self.assertIn('research for Ada Lovelace', '\n'.join(m['content'] for m in guest_messages))
        guest_evolution = next(
            call for call in _evolve.call_args_list if call.args[0] == guest
        )
        self.assertIn('### ADA LOVELACE', guest_evolution.args[2])
        self.assertNotIn('### ANAM', guest_evolution.args[2])

    @mock.patch('studio.views.ollama.chat_stream', return_value=iter(['What should a machine be allowed to remember?']))
    def test_ask_host_returns_a_topic(self, chat):
        host = make_persona('Anam')
        host.persona_card = 'card'
        host.status = Persona.STATUS_READY
        host.save()

        response = self.client.post(
            '/api/deadcast/topic/',
            data=json.dumps({'host_id': host.pk, 'headlines': ['A current story']}),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()['topic'], 'What should a machine be allowed to remember?')
        self.assertIn('A current story', '\n'.join(m['content'] for m in chat.call_args.args[0]))


@override_settings(MEMORY_AUTO_DISPATCH=False)
@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class SeanceTests(TestCase):
    def test_turn_messages_include_history_memory_and_system(self):
        persona = make_persona()
        persona.persona_card = 'card text'
        persona.save()
        CorpusDocument.objects.create(
            persona=persona, source_type='paste', title='Notes', text='punch cards and looms', word_count=4
        )
        conversation = Conversation.objects.create(persona=persona, title='Interview')
        ChatMessage.objects.create(conversation=conversation, role='user', content='Hello Ada')
        ChatMessage.objects.create(conversation=conversation, role='persona', content='Hello, my dear interviewer')

        with mock.patch.object(memory, '_embed_query', return_value=None):
            messages, memory_block = seance_service.turn_messages(conversation, 'Tell me about your recent diary')

        self.assertEqual(messages[0]['role'], 'system')
        self.assertIn('card text', messages[0]['content'])
        roles = [m['role'] for m in messages]
        self.assertIn('assistant', roles)
        self.assertIn('user', roles)
        self.assertEqual(messages[-1]['role'], 'user')
        self.assertIn('diary', '\n'.join(m['content'] for m in messages))
        self.assertIn('Notes', memory_block)

    @mock.patch.object(memory, '_embed_query', return_value=None)
    def test_biographical_corpus_is_not_presented_as_personas_own_voice(self, _embed):
        persona = make_persona()
        CorpusDocument.objects.create(
            persona=persona,
            source_type='sep',
            source_role=CorpusDocument.ROLE_CONTEXT,
            title='A scholarly biography',
            text='Context about the historical figure.',
            word_count=6,
        )

        block = memory.memory_context(persona, 'history')

        self.assertIn('BIOGRAPHICAL CONTEXT', block)
        self.assertNotIn('Passages from your own writings', block)

    @mock.patch.object(memory, 'memory_context', return_value='personal memory')
    def test_turn_messages_preserve_web_research_with_memory(self, _memory):
        persona = make_persona()
        conversation = Conversation.objects.create(persona=persona)
        messages, context_used = seance_service.turn_messages(
            conversation,
            'What happened today?',
            research_block='WEB RESEARCH\n[Source](https://example.org)',
        )

        self.assertIn('https://example.org', '\n'.join(m['content'] for m in messages))
        self.assertIn('personal memory', context_used)
        self.assertIn('WEB RESEARCH', context_used)

    def test_active_series_prefers_active(self):
        persona = make_persona()
        retired = Series.objects.create(persona=persona, slug='r', title='Retired', status=Series.STATUS_RETIRED)
        active = Series.objects.create(persona=persona, slug='a', title='Active', status=Series.STATUS_ACTIVE)
        self.assertEqual(seance_service.active_series(persona).pk, active.pk)

    def test_display_title_fallback(self):
        persona = make_persona()
        conversation = Conversation.objects.create(persona=persona)
        self.assertEqual(conversation.display_title(), 'Seance with Ada Lovelace')

    def test_group_seance_names_and_personal_memory(self):
        ada = make_persona()
        mary = make_persona('Mary Shelley')
        conversation = Conversation.objects.create(persona=ada)
        conversation.participants.set([ada, mary])
        ChatMessage.objects.create(
            conversation=conversation,
            persona=mary,
            role=ChatMessage.ROLE_PERSONA,
            content='Creation is a responsibility.',
        )

        with mock.patch.object(memory, 'memory_context', return_value='Ada remembers the Engine.'):
            messages, memory_block = seance_service.turn_messages(
                conversation, 'What have you learned?', persona=ada
            )

        self.assertEqual(conversation.participant_names(), 'Ada Lovelace and Mary Shelley')
        self.assertIn('Mary Shelley', messages[0]['content'])
        self.assertIn('[Mary Shelley said:]', '\n'.join(m['content'] for m in messages))
        self.assertEqual(memory_block, 'Ada remembers the Engine.')

    def test_new_conversation_accepts_multiple_personas(self):
        ada = make_persona()
        mary = make_persona('Mary Shelley')
        for persona in (ada, mary):
            persona.status = Persona.STATUS_READY
            persona.persona_card = 'ready'
            persona.save()

        response = self.client.post(
            '/api/conversation/new/',
            data=json.dumps({'persona_ids': [mary.pk, ada.pk]}),
            content_type='application/json',
        )

        self.assertEqual(response.status_code, 200)
        conversation = Conversation.objects.get(pk=response.json()['id'])
        self.assertEqual(conversation.persona, mary)
        self.assertCountEqual(conversation.participants.all(), [ada, mary])

    @mock.patch('studio.views.evolution.evolve_async')
    @mock.patch('studio.views.ollama.chat_stream')
    @mock.patch.object(memory, 'memory_context', return_value='personal memory')
    def test_group_send_streams_and_saves_each_speaker(
        self, _memory_context, chat_stream, _evolve
    ):
        ada = make_persona()
        mary = make_persona('Mary Shelley')
        conversation = Conversation.objects.create(persona=mary)
        conversation.participants.set([mary, ada])
        chat_stream.side_effect = [iter(['Mary replies.']), iter(['Ada replies.'])]

        response = self.client.post(
            f'/api/conversation/{conversation.pk}/send/',
            data=json.dumps({'message': 'What have you done since returning?'}),
            content_type='application/json',
        )
        body = b''.join(response.streaming_content).decode()

        replies = conversation.messages.filter(role=ChatMessage.ROLE_PERSONA)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(replies.count(), 2)
        self.assertEqual(list(replies.values_list('persona__name', flat=True)), ['Mary Shelley', 'Ada Lovelace'])
        self.assertIn('"name": "Mary Shelley"', body)
        self.assertIn('"name": "Ada Lovelace"', body)


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class EmbeddingTests(TestCase):
    def test_remember_stores_vector(self):
        persona = make_persona()
        gen = Generation.objects.create(kind=Generation.KIND_BLOG, title='t', markdown='body')
        gen.personas.add(persona)
        with mock.patch('studio.services.memory.embed', return_value=[0.1, 0.2, 0.3]):
            memory.remember(gen)
        record = EmbeddingRecord.objects.get(
            content_type=ContentType.objects.get_for_model(Generation), object_id=gen.pk
        )
        self.assertEqual(json.loads(record.vector), [0.1, 0.2, 0.3])

    def test_deleting_source_removes_its_embedding(self):
        persona = make_persona()
        gen = Generation.objects.create(kind=Generation.KIND_BLOG, title='t', markdown='body')
        gen.personas.add(persona)
        content_type = ContentType.objects.get_for_model(Generation)
        EmbeddingRecord.objects.create(
            content_type=content_type,
            object_id=gen.pk,
            vector='[0.1]',
            model='test',
        )
        generation_id = gen.pk

        gen.delete()

        self.assertFalse(
            EmbeddingRecord.objects.filter(
                content_type=content_type, object_id=generation_id
            ).exists()
        )

    def test_remember_no_embed_model(self):
        import requests

        persona = make_persona()
        gen = Generation.objects.create(kind=Generation.KIND_BLOG, title='t', markdown='body')
        gen.personas.add(persona)
        with mock.patch('studio.services.memory.embed', side_effect=requests.RequestException('down')):
            memory.remember(gen)
        self.assertEqual(EmbeddingRecord.objects.count(), 0)
