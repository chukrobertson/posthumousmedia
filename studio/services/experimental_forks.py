"""Explicit history snapshot forks. Future records and configurations are independent."""
from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify

from studio.models import (ConservedEncounter, ContinuityCard, CorpusDocument, Generation,
                           Persona, PersonaContinuityCard, PersonaMemoryConfig, Series, MemoryOperation)
from studio.services.conservation import conserve_generation, conserve_message, configure
from studio.services.coordination import host_lock


def fork(persona, name, mode='passive'):
    name = name.strip()
    slug = slugify(name)[:190]
    if not name or len(name) > 200 or not slug:
        raise ValueError('Use a distinct name of 1–200 characters that produces a URL slug.')
    with host_lock('memory-publication', timeout=1), transaction.atomic():
        # Snapshot existing original records before copying them; no interpretation is inferred.
        for generation in persona.generations.all():
            conserve_generation(generation, historical=True)
        from django.db.models import Q
        from studio.models import ChatMessage
        for message in ChatMessage.objects.filter(role='persona',conversation__channel='seance').filter(
                Q(persona=persona) | Q(persona__isnull=True, conversation__persona=persona)):
            conserve_message(message, historical=True)
        clone = Persona.objects.create(name=name, slug=slug, **{field: getattr(persona, field) for field in
            ('epithet', 'era', 'blurb', 'sep_slugs', 'gutenberg_terms', 'persona_card', 'status')})
        cfg = configure(clone, mode)
        original_cfg = PersonaMemoryConfig.objects.filter(persona=persona).first()
        if original_cfg:
            for key in ('context_chars', 'output_tokens', 'max_tool_calls'):
                setattr(cfg, key, getattr(original_cfg, key))
        cfg.forked_from, cfg.forked_at = persona, timezone.now()
        cfg.save()
        for doc in persona.documents.all():
            copied_document = CorpusDocument.objects.create(persona=clone, **{field: getattr(doc, field) for field in
                ('source_type', 'source_ref', 'source_role', 'title', 'text', 'word_count')})
            CorpusDocument.objects.filter(pk=copied_document.pk).update(imported_at=doc.imported_at)
        clone.ancient_texts.set(persona.ancient_texts.all())
        encounter_map, card_map, series_map, generation_map = {}, {}, {}, {}
        for encounter in persona.encounters.order_by('id'):
            encounter_map[encounter.pk] = ConservedEncounter.objects.create(persona=clone,
                source_key=f'fork:{persona.pk}:{encounter.pk}', label=encounter.label, kind=encounter.kind,
                input_text=encounter.input_text, output_text=encounter.output_text,
                context_snapshot=encounter.context_snapshot, occurred_at=encounter.occurred_at,
                status=encounter.status, provenance={**encounter.provenance,
                    'fork_origin': {'persona_id': persona.pk, 'encounter_id': encounter.pk},
                    'origin_references': 'References in inherited snapshots describe the original instance; recover the cloned encounter for an independent copy.'})
        for series in persona.series.all():
            series_map[series.pk] = Series.objects.create(persona=clone, title=series.title,
                slug=f'{clone.slug}-{series.pk}'[:300], premise=series.premise, status=series.status)
        for gen in persona.generations.order_by('created_at', 'id'):
            copy = Generation.objects.create(kind=gen.kind, title=gen.title,
                series=series_map.get(gen.series_id), entry_number=gen.entry_number, prompt=gen.prompt,
                markdown=gen.markdown, model=gen.model, status=gen.status, created_at=gen.created_at)
            copy.personas.set([clone])
            generation_map[gen.pk] = copy
        for card in persona.persona_cards.order_by('version'):
            copy = PersonaContinuityCard.objects.create(persona=clone, version=card.version,
                parent=card_map.get(card.parent_id), summary=card.summary, event_label=card.event_label,
                mode=card.mode, model=card.model, provenance={**card.provenance,
                'fork_origin': {'persona_id': persona.pk, 'continuity_id': card.pk},
                'origin_operation': card.provenance.get('operation_id'), 'original_timestamp': card.updated_at.isoformat()})
            copy.sources.set([encounter_map[s.pk] for s in card.sources.all() if s.pk in encounter_map])
            PersonaContinuityCard.objects.filter(pk=copy.pk).update(updated_at=card.updated_at)
            card_map[card.pk] = copy
        operation_map = {}
        for original in persona.memory_operations.order_by('id'):
            copy = MemoryOperation.objects.create(persona=clone, kind=original.kind,
                status=original.status if original.status in {'succeeded', 'no_change', 'failed', 'cancelled', 'conflict', 'interrupted'} else 'interrupted',
                mode=original.mode, model=original.model, parent=card_map.get(original.parent_id),
                encounter=encounter_map.get(original.encounter_id),
                parameters={**original.parameters, 'fork_inherited': True,
                            'fork_origin': {'persona_id': persona.pk, 'operation_id': original.pk},
                            'reference_namespace': 'Inherited context, trace, and result IDs refer to the original instance.'},
                context=original.context, trace=original.trace, result=original.result, metrics=original.metrics,
                error=original.error, started_at=original.started_at, finished_at=original.finished_at)
            MemoryOperation.objects.filter(pk=copy.pk).update(created_at=original.created_at)
            operation_map[original.pk] = copy
        for original in persona.persona_cards.all():
            copy = card_map[original.pk]
            source_op = operation_map.get(original.provenance.get('operation_id'))
            if source_op:
                copy.provenance['operation_id'] = source_op.pk
                copy.save(update_fields=['provenance'])
        # Conserved snapshots are immutable, including their original reference namespace.
        # Cloned operations are independent; retained context IDs still name origin records.
        from studio.models import ConsolidationInput
        for original in persona.memory_operations.filter(kind='consolidate'):
            inputs = list(original.sources.all()) or ([original.encounter] if original.encounter_id else [])
            ConsolidationInput.objects.bulk_create([ConsolidationInput(operation=operation_map[original.pk],
                encounter=encounter_map[source.pk]) for source in inputs if source.pk in encounter_map])
        series_card_map = {}
        for card in ContinuityCard.objects.filter(persona=persona).order_by('series_id', 'version'):
            copy = ContinuityCard.objects.create(persona=clone, series=series_map[card.series_id],
                version=card.version, parent=series_card_map.get(card.parent_id), summary=card.summary,
                source_generation=generation_map.get(card.source_generation_id),
                provenance={**card.provenance, 'fork_origin': {'series_continuity_id': card.pk},
                            'original_timestamp': card.updated_at.isoformat()})
            ContinuityCard.objects.filter(pk=copy.pk).update(updated_at=card.updated_at)
            series_card_map[card.pk] = copy
        return clone
