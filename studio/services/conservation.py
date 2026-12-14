"""Preserve source encounters separately from their interpretations."""
import json
from types import SimpleNamespace
from django.db.models import Q

from studio.models import ConservedEncounter, PersonaMemoryConfig

MODES = {
    'legacy': ('legacy', False),
    'passive': ('passive', False),
    'conservator': ('conservator', False),
    'introspective': ('conservator', True),
}


def configuration(persona):
    row = PersonaMemoryConfig.objects.filter(persona=persona).first()
    if row and row.profile == 'experimental':
        return row
    return SimpleNamespace(profile='unified', consolidation='conservator', introspection_enabled=True,
        context_chars=row.context_chars if row else 16000,
        output_tokens=row.output_tokens if row else 1200,
        max_tool_calls=row.max_tool_calls if row else 3)


def production_personas():
    from studio.models import Persona
    return Persona.objects.exclude(memory_config__profile='experimental').exclude(
        memory_config__forked_from__isnull=False)


def is_experimental(persona):
    return PersonaMemoryConfig.objects.filter(persona=persona).filter(
        Q(profile='experimental') | Q(forked_from__isnull=False)).exists()


def _budgets(budgets):
    values = {}
    for name, low, high in [('context_chars', 6000, 48000), ('output_tokens', 256, 4096),
                            ('max_tool_calls', 0, 12)]:
        if name in budgets:
            value = int(budgets[name])
            if not low <= value <= high:
                raise ValueError(f'{name} must be between {low} and {high}.')
            values[name] = value
    return values


def configure_production(persona, **budgets):
    return PersonaMemoryConfig.objects.update_or_create(persona=persona, defaults={
        'profile':'unified', **_budgets(budgets)})[0]


def configure(persona, mode, **budgets):
    if mode not in MODES:
        raise ValueError('Unknown memory architecture.')
    values = dict(zip(('consolidation', 'introspection_enabled'), MODES[mode]))
    values.update(profile='experimental', **_budgets(budgets))
    return PersonaMemoryConfig.objects.update_or_create(persona=persona, defaults=values)[0]


def queue_interpretation(encounter, **parameters):
    """Durable scheduling only. Conservation never waits for inference."""
    if configuration(encounter.persona).profile != 'unified':
        return None
    from studio.services.memory_engine import operation
    parameters.setdefault('autonomous',True)
    return operation(encounter.persona, 'consolidate', encounter, **parameters)


def conserve_generation(generation, historical=False, invocation_ids=None, recipient=None):
    from studio.services.deadcast import participation_excerpt
    rows = []
    for persona in ([recipient] if recipient is not None else generation.personas.all()):
        from studio.models import MemoryOperation
        invocations = list(MemoryOperation.objects.filter(persona=persona, pk__in=invocation_ids or [],
            status='succeeded').exclude(kind__in=['consolidate','introspect']).order_by('created_at','id'))
        if generation.kind=='deadcast' and invocations:
            from studio.services.deadcast import strip_controls
            # Attributed invocation output is stronger evidence than parsing
            # names out of a published script (which can contain inner headings).
            own='\n\n'.join(op.result.get('action',{}).get('body','') if op.kind=='studio'
                else strip_controls(op.result.get('text','')) if op.kind=='deadcast_host'
                else op.result.get('text','') for op in invocations)
        else:
            own = (participation_excerpt(generation.markdown, persona.name,
                       participant_names=list(generation.personas.values_list('name',flat=True)))
                   if generation.kind == 'deadcast' else generation.markdown)
        row, created = ConservedEncounter.objects.get_or_create(
            persona=persona, source_key=f'generation:{generation.pk}', defaults={
                'label': generation.title[:300], 'kind': generation.kind,
                'input_text': generation.prompt, 'output_text': generation.markdown,
                'occurred_at': generation.created_at, 'status': generation.status,
                'provenance': {
                    'generation_id': generation.pk, 'series_id': generation.series_id,
                    'model': generation.model, 'own_contribution': own,
                    'delivery_operations':[op.pk for op in invocations],
                    'publication_record':bool(invocations),
                    'context_availability': 'unknown; legacy prompt is not an invocation manifest'
                    if historical else ('Exact per-turn delivery is recorded in delivery_operations; '
                        'the entire published work was not necessarily delivered to this persona.' if invocations
                        else 'Submitted context not linked; the publication alone does not prove delivery.'),
                    'historical_import': historical,
                },
            })
        rows.append(row)
        for invocation in invocations:
            source_id = invocation.result.get('encounter_id')
            if source_id:
                for pending in MemoryOperation.objects.filter(kind='consolidate', sources__id=source_id, status='queued'):
                    pending.parameters = {**pending.parameters,'generation_id':generation.pk}
                    pending.save(update_fields=['parameters'])
        if created and not historical and generation.status == 'complete' and not invocations:
            queue_interpretation(row, model=generation.model or None,
                                 series_id=generation.series_id)
    return rows


def conserve_invocation(op):
    """Conserve an actual invocation before publication or optional interpretation."""
    text = op.result.get('text',op.result.get('partial_text',''))
    if not text:
        text = next((t.get('output','') for t in reversed(op.trace) if t.get('event')=='inference'),'')
    first = op.context[0]['messages'] if op.context else []
    task = next((m['content'] for m in first if m['role']=='user'),'')
    row, created = ConservedEncounter.objects.get_or_create(persona=op.persona,
        source_key=f'operation:{op.pk}:experience', defaults={'kind':op.kind,
        'label':op.kind.replace('_',' ').capitalize(), 'input_text':task, 'output_text':text,
        'context_snapshot':json.dumps(op.context,ensure_ascii=False),
        'status':'complete' if op.status=='succeeded' else op.status,
        'provenance':{'operation_id':op.pk,'model':op.model,
            'context_availability':'Exact submitted contexts and delivery receipts are recorded in this operation.'}})
    if created and op.status == 'succeeded':
        queue_interpretation(row, model=op.model, series_id=op.parameters.get('series_id'))
    return row


def conserve_message(message, question=None, operation=None, historical=False):
    if message.conversation.channel=='agora':
        from studio.models import AgoraPost
        publication=AgoraPost.objects.filter(message=message).first()
        if publication and publication.encounter_id:return publication.encounter
        raise ValueError('Agora experience is conserved by its actual invocation, not a second message snapshot.')
    persona = message.persona or message.conversation.persona
    inferred = False
    if question is None:
        question = message.conversation.messages.filter(role='user', created_at__lt=message.created_at).last()
        inferred = True
    row, created = ConservedEncounter.objects.get_or_create(
        persona=persona, source_key=f'message:{message.pk}', defaults={
            'label': message.conversation.display_title()[:300], 'kind': 'seance',
            'input_text': question.content if question else '', 'output_text': message.content,
            'context_snapshot': message.memory_used, 'occurred_at': message.created_at,
            'status': getattr(message, 'status', 'legacy_unknown'),
            'provenance': {
                'message_id': message.pk, 'conversation_id': message.conversation_id,
                'question_id': question.pk if question else None,
                'question_link': 'inferred preceding interviewer message; not recorded at invocation'
                if inferred else 'recorded at invocation',
                'operation_id': operation.pk if operation else None,
                'context_availability': 'memory block only; full historical context unknown'
                if historical else 'operation stores messages actually submitted',
                'historical_import': historical,
            },
        })
    if created and not historical and message.status == 'complete':
        queue_interpretation(row, model=operation.model if operation else None)
    return row


def conserve_external(persona, source_key, label, text, *, delivered_context='',
                      provenance=None, enqueue=True):
    """Explicit delivery to ONE recipient. No publication fanout or inference.

    A stable event key makes repeated delivery idempotent without rewriting the original.
    """
    row, created = ConservedEncounter.objects.get_or_create(persona=persona,
        source_key='external:'+source_key, defaults={'kind':'external', 'label':label[:300],
        'input_text':text, 'context_snapshot':delivered_context, 'status':'complete',
        'provenance':{**(provenance or {}), 'delivery':'Explicit delivery to this persona only.'}})
    if created and enqueue:
        queue_interpretation(row, origin='external_delivery')
    return row


def encounter_excerpt(encounter, budget=8000, query=''):
    """Allocate input and response independently, so questions cannot consume replies."""
    from studio.services.memory_excerpts import encounter_body, quote
    response, _field = encounter_body(encounter)
    header = f'Encounter #{encounter.pk}: {encounter.label[:min(160,budget//4)]} [{encounter.status}]\n'
    input_header = 'INTERVIEWER / INPUT (not the persona\'s assertion):\n'
    response_header = ('\n\nTHIS PERSONA\'S RECORDED REASON (not a public contribution):\n'
                       if _field == 'output_text.reason' else '\n\nTHIS PERSONA\'S CONTRIBUTION:\n')
    remaining = max(0,budget-len(header+input_header+response_header))
    input_budget = remaining // 4
    response_budget = remaining - input_budget
    question, _ = quote(encounter.input_text,input_budget,query)
    own, _ = quote(response,response_budget,query)
    return header+input_header+question+response_header+own


def generation_encounter(generation, persona):
    return ConservedEncounter.objects.filter(persona=persona, source_key=f'generation:{generation.pk}').first()
