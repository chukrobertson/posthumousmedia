"""Conserve missing production history without inference or identity reconstruction."""
import json
from django.core.management.base import BaseCommand
from django.db.models import Q
from studio.models import ChatMessage, ConservedEncounter, Generation, PersonaMemoryConfig
from studio.services.conservation import production_personas, conserve_generation, conserve_message


class Command(BaseCommand):
    help = 'Idempotently finish unified-memory migration; retain forks and every prior interpretation.'

    def handle(self, *args, **options):
        personas = production_personas()
        before = ConservedEncounter.objects.count()
        for persona in personas:
            PersonaMemoryConfig.objects.get_or_create(persona=persona, defaults={
                'profile':'unified','consolidation':'conservator','introspection_enabled':True})
        # Iterate only production recipients: no writes to experimental histories.
        for generation in Generation.objects.filter(personas__in=personas).distinct().iterator(chunk_size=50):
            # Historical publications may have shared recipients. Do not snapshot any fork here.
            for persona in generation.personas.filter(pk__in=personas):
                conserve_generation(generation, historical=True, recipient=persona)
        for message in ChatMessage.objects.filter(role='persona',conversation__channel='seance').filter(
                Q(persona__in=personas) | Q(persona__isnull=True,conversation__persona__in=personas)):
            conserve_message(message, historical=True)
        self.stdout.write(json.dumps({'production_personas':personas.count(),
            'new_historical_snapshots':ConservedEncounter.objects.count()-before,
            'inference_calls':0,'continuity_versions_created':0,'identities_rebuilt':0}))
