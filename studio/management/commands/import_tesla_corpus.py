from django.core.management.base import BaseCommand, CommandError

from studio.models import CorpusDocument, Persona
from studio.services import importers


class Command(BaseCommand):
    help = 'Import the three verified public-domain primary sources for Nikola Tesla.'

    def handle(self, *args, **options):
        try:
            tesla = Persona.objects.get(slug='nikola-tesla')
        except Persona.DoesNotExist as exc:
            raise CommandError('Run seed_roster before importing Tesla’s corpus.') from exc

        documents = [
            importers.import_gutenberg(
                tesla,
                13476,
                title='Experiments with Alternate Currents of High Potential and High Frequency',
                source_role=CorpusDocument.ROLE_PRIMARY,
            ),
            importers.import_wikisource(
                tesla,
                'My Inventions',
                source_role=CorpusDocument.ROLE_PRIMARY,
            ),
            importers.import_wikisource(
                tesla,
                'The Problem of Increasing Human Energy',
                source_role=CorpusDocument.ROLE_PRIMARY,
            ),
        ]
        for document in documents:
            self.stdout.write(
                f'= {document.title}: {document.word_count:,} words '
                f'({document.get_source_role_display()})'
            )
        self.stdout.write(
            self.style.SUCCESS(
                f'Tesla corpus ready: {tesla.documents.count()} documents, '
                f'{tesla.corpus_word_count:,} words.'
            )
        )
