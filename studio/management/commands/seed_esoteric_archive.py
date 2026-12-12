from django.core.management.base import BaseCommand

from studio.services import esoteric_catalog


class Command(BaseCommand):
    help = (
        'Seed the curated ancient-and-esoteric catalogue and optionally download '
        'allow-listed public-domain Project Gutenberg editions.'
    )

    def add_arguments(self, parser):
        parser.add_argument(
            '--download',
            action='store_true',
            help='Download allow-listed Project Gutenberg full texts.',
        )
        parser.add_argument(
            '--approve',
            action='store_true',
            help='Approve downloaded editions immediately instead of using the review inbox.',
        )

    def handle(self, *args, **options):
        sources, works = esoteric_catalog.seed_catalog()
        self.stdout.write(
            self.style.SUCCESS(
                f'Catalogue ready: {sources} new sources, {works} new records.'
            )
        )
        if not options['download']:
            self.stdout.write('Metadata only. Add --download to fetch approved-source texts.')
            return
        imported, unchanged, errors = esoteric_catalog.download_public_domain(
            approve=options['approve'], stdout=self.stdout
        )
        summary = f'{imported} imported, {unchanged} unchanged, {len(errors)} failed.'
        if errors:
            raise RuntimeError(summary)
        self.stdout.write(self.style.SUCCESS(summary))
