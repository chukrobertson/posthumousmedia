from django.core.management.base import BaseCommand
from studio.models import ChatMessage, ConservedEncounter, Generation
from studio.services.conservation import conserve_generation, conserve_message


class Command(BaseCommand):
    help = 'Idempotently snapshot existing original records without interpreting them or inventing lineage.'

    def handle(self, *args, **options):
        before = ConservedEncounter.objects.count()
        for generation in Generation.objects.prefetch_related('personas').iterator(chunk_size=50):
            conserve_generation(generation, historical=True)
        for message in ChatMessage.objects.filter(role='persona',conversation__channel='seance').select_related('persona', 'conversation').iterator(chunk_size=100):
            conserve_message(message, historical=True)
        self.stdout.write(f'Conserved {ConservedEncounter.objects.count()-before} new encounter snapshots. Existing cards were not changed.')
