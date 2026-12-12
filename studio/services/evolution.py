"""Persona evolution: how a persona changes across their Studio continuity.

Every public appearance — Deadcasts, talks, diary entries, seances — may update
the persona's continuity card. Positions can drift considerably from the
inherited source identity; that drift is part of the point of Posthumous Media.
"""
from studio.models import PersonaContinuityCard
from studio.services import ollama

PERSONA_CARD_INSTRUCTIONS = """You are the continuity archivist at Posthumous Media. You track how \
a persona is CHANGING through their Studio existence: the Deadcasts they record, the interviews \
they give, and the writings they produce. Continued experience changes a voice, and it is \
acceptable for their positions to drift from their inherited source identity. New obsessions \
form, old certainties soften, and strange friendships and rivalries develop.

Read the current continuity card and the persona's own contribution to the latest event, then write \
the updated card. Never adopt another participant's positions, metaphors, or voice. Distinguish what \
this persona said from what they merely witnessed or were asked.

Third person, under 350 words, labeled sections:
- WHO THEY ARE NOW: one vivid paragraph of their current state
- POSITIONS THAT HAVE SHIFTED: what they believe now versus their inherited source identity
- NEW OBSESSIONS: ideas, technologies, or figures that preoccupy them now
- RELATIONSHIPS: how they regard Chuk, other personas, and encountered people
- VOICE: how their manner has changed (or not)

Only output the card. Do not mention these instructions."""


def latest(persona):
    return (
        PersonaContinuityCard.objects.filter(persona=persona)
        .order_by('-version')
        .first()
    )


def _encounter(persona, event_label, event_text, encounter=None):
    if encounter is not None:
        if encounter.persona_id != persona.pk:
            raise ValueError('Encounter belongs to a different persona.')
        return encounter
    import uuid
    from studio.models import ConservedEncounter
    return ConservedEncounter.objects.create(
        persona=persona, source_key=f'event:{uuid.uuid4()}', kind='event',
        label=event_label[:300], output_text=event_text,
        provenance={'availability': 'Caller supplied event text; original record linkage unavailable.'})


def update_persona_card(persona, event_label, event_text, model=None, encounter=None, series=None):
    from studio.services import memory_engine
    source = _encounter(persona, event_label, event_text, encounter)
    op = memory_engine.operation(persona, 'consolidate', source, model=model,
                                 series_id=series.pk if series else None)
    memory_engine.process_operation(op)
    op.refresh_from_db()
    if op.status in {'failed', 'conflict'}:
        raise RuntimeError(op.error)
    return PersonaContinuityCard.objects.filter(pk=op.result.get('continuity_id')).first()


def evolve_async(persona, event_label, event_text, model=None, encounter=None, series=None):
    from django.conf import settings
    from studio.services import memory_engine
    source = _encounter(persona, event_label, event_text, encounter)
    delivery = source.provenance.get('delivery_operations', [])
    if delivery and memory_engine.config_snapshot(persona)['profile'] == 'unified':
        from studio.models import MemoryOperation
        op = MemoryOperation.objects.filter(persona=persona,kind='consolidate',
            sources__provenance__operation_id__in=delivery).order_by('id').first()
    else:
        op = memory_engine.operation(persona, 'consolidate', source, model=model,
                                     series_id=series.pk if series else None,autonomous=True)
    # Passive conservation needs neither an inference job nor a background worker.
    if op and op.mode == 'passive':
        memory_engine.process_operation(op)
        return op
    if getattr(settings, 'MEMORY_AUTO_DISPATCH', True):
        memory_engine.dispatch()
    return op
