"""Finite, observable consolidation, recollection, and introspection invocations."""
import json
from copy import deepcopy
from functools import wraps
import logging
import re
import time
from types import SimpleNamespace

from django.conf import settings
from django.db import close_old_connections, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from studio.models import (AppSetting, ConservedEncounter, ConsolidationInput, ContinuityCard, MemoryOperation,
                           Persona, PersonaContinuityCard, Series)
from studio.services import ollama, persona_builder, recollection, introspection_context, memory_contracts, governor
from studio.services.conservation import configuration, encounter_excerpt, is_experimental
from studio.services.coordination import host_lock, ResourceBusy

logger = logging.getLogger(__name__)
TERMINAL = {'succeeded', 'no_change', 'failed', 'cancelled', 'interrupted', 'conflict'}
CONSERVATOR_INSTRUCTIONS = '''FUNCTIONAL CONTEXT: Persona Conservator. You are the SAME persona whose historical foundation
and developing continuity are supplied, examining your own conserved encounters. You are not an external biographer,
subconscious simulator, independent personality, or an authority over your deliberating perspective.
Interpretations are revisable, and the latest card is fallible. Preserve inherited historical provenance separately
from positions this constructed instance develops. Separate interviewer assertions, your own assertions, independent
evidence, inference, and subsequent interpretation. An encounter need not change anything.
Retain uncertainties, competing interpretations, abandoned convictions, tentative discoveries, and contradictions
where supported. Repetition, relevance, familiarity, and accessibility do not increase validity, credibility, or authority.
Do not manufacture novelty, strengthen convictions merely through repetition, force development or consensus,
or erase a historical position because you now question it. Do not reward disagreement for itself.
A revised card describes continuity as a whole, rather than only the newest encounter. Carry forward relevant,
still-supported older insights and open questions; distinguish them from positions explicitly revised or abandoned.
An earlier interpretation may be superseded: supplying it does not make it your current conviction or require agreement.
Return STRICT JSON: {"summary": "a revised continuity card under 350 words, or null for no meaningful change",
"reason": "why revision is warranted by supplied encounters, or why no change is appropriate",
"unresolved": ["uncertainties / open questions"], "disagreements": ["competing interpretations"]}.
Use a JSON null (not the string "null") for no change. Preserve tentative language. Only claim provenance you received.'''
INTROSPECTION_INSTRUCTIONS = '''Introspection makes your own processes of interpretation available for interpretation.
The deliberating and conserving perspectives are two functions of this SAME persona, with a shared history.
Neither has automatic authority. Examine the continuity, earlier interpretations, their source encounters,
and consolidation mechanisms available through history tools. You may challenge compression, entrenchment, or omitted evidence.
No consensus, novelty, belief change, or resolution is required. Preserve unresolved disagreement.
This session has exactly three functional turns, plus a bounded total recollection budget. No recursive introspection.'''


class Cancelled(RuntimeError):
    pass


class StaleContinuity(RuntimeError):
    pass


def model_name(model=None):
    row = AppSetting.objects.filter(key='model').first()
    return model or (row.value.strip() if row and row.value.strip() else settings.DEFAULT_MODEL)


def config_snapshot(persona):
    cfg = configuration(persona)
    snapshot = {key: getattr(cfg, key) for key in ('profile', 'consolidation', 'introspection_enabled',
                                              'context_chars', 'output_tokens', 'max_tool_calls')}
    snapshot['record_page_chars'] = min(4000,max(512,cfg.context_chars//8))
    return snapshot


def record_page_limit(cfg):
    # Old queued/retried operations retain the cap used by their original
    # contract. New operations explicitly snapshot the larger page allowance.
    return min(4000,getattr(cfg,'record_page_chars',2000),max(512,cfg.context_chars//8))


def operation(persona, kind, encounter=None, model=None, encounters=None, **parameters):
    if encounter is not None and encounter.persona_id != persona.pk:
        raise ValueError('The source encounter belongs to a different persona instance.')
    cfg = config_snapshot(persona)
    controls = parameters.pop('model_controls', None)
    if controls is None:
        controls = {'think': getattr(settings, 'MEMORY_THINK', False)}
    transport = parameters.pop('transport_policy', None) or {
        'idle_timeout': getattr(settings, 'OLLAMA_STREAM_IDLE_TIMEOUT', 120),
        'total_timeout': getattr(settings, 'OLLAMA_OPERATION_TIMEOUT', 600)}
    from studio.services.governor import _scope
    params = {**parameters, 'configuration': cfg, 'model_controls': controls, 'transport_policy': transport}
    params.setdefault('autonomous',_scope.get().get('autonomous',False))
    params.setdefault('scheduling','manual' if is_experimental(persona) else 'on_demand')
    params.setdefault('invocation_contract', 'runtime-grounded-v2')
    params.setdefault('recollection_protocol', getattr(settings, 'MEMORY_TOOL_PROTOCOL', 'native'))
    if kind == 'introspect':
        params.setdefault('introspection_protocol', 'conversation-v5')
        params.setdefault('context_packing_protocol', 'protected-perspectives-v3')
    defaults = dict(persona=persona, mode=cfg['consolidation'], model=model_name(model), parameters=params)
    if kind == 'consolidate':
        sources = list(encounters) if encounters is not None else ([encounter] if encounter else [])
        if not sources or len(sources) > 4 or len({s.pk for s in sources}) != len(sources):
            raise ValueError('Consolidation requires 1–4 distinct conserved encounters.')
        if any(s.persona_id != persona.pk for s in sources):
            raise ValueError('Every batch input must belong to this persona.')
        with host_lock('memory-queue', timeout=1), transaction.atomic():
            claims = list(ConsolidationInput.objects.filter(encounter__in=sources).select_related('operation'))
            if claims:
                if len(claims) == len(sources) and len({c.operation_id for c in claims}) == 1:
                    return claims[0].operation
                raise ValueError('An encounter already belongs to another consolidation. Resume its existing operation.')
            op, _ = MemoryOperation.objects.get_or_create(kind=kind, encounter=sources[0], defaults=defaults)
            ConsolidationInput.objects.bulk_create([ConsolidationInput(operation=op, encounter=s) for s in sources])
    else:
        op = MemoryOperation.objects.create(kind=kind, encounter=encounter, **defaults)
    return op


def queue_pending(persona, limit=4, model=None):
    """Bounded batch of unclaimed experiences; never runs inference or imports forks."""
    with host_lock('memory-queue-selection', timeout=1):
        sources = list(persona.encounters.filter(consolidation_input__isnull=True,
            status__in=['complete', 'legacy_unknown']).filter(
                Q(provenance__publication_record__isnull=True) | Q(provenance__publication_record=False))
            .order_by('occurred_at', 'id')[:max(1,min(4,limit))])
        return operation(persona, 'consolidate', model=model, encounters=sources,
                         origin='explicit_backlog_batch') if sources else None


def check_cancelled(op):
    identifiers = [op.pk]
    if op.parameters.get('initiated_by'):
        identifiers.append(op.parameters['initiated_by'])
    if MemoryOperation.objects.filter(pk__in=identifiers, cancel_requested=True).exists():
        raise Cancelled('Operation cancelled. Conserved records and previous continuity are unchanged.')


def finish(op, status, error=''):
    op.status, op.error, op.finished_at = status, error, timezone.now()
    op.save(update_fields=['status', 'error', 'finished_at', 'result', 'metrics', 'trace', 'context'])
    if getattr(settings,'GOVERNOR_ENABLED',True):governor.log('operation_'+status,op.kind+' '+status,op,error=error)


def clipped(text, cap):
    if len(text) <= cap:
        return text
    marker = '\n[Context excerpt; omitted text is not supplied.]\n'
    if cap < len(marker) + 2:
        return text[:max(0, cap)]
    remaining = cap - len(marker)
    return text[:remaining * 2 // 3] + marker + text[-(remaining - remaining * 2 // 3):]


def bounded_messages(messages, budget):
    """Conservative character cap; exact submitted excerpts are retained in the operation."""
    copies = [dict(message) for message in messages]
    if sum(len(m['content']) for m in copies) <= budget:
        return copies
    # Keep the functional/system instruction intact where possible and distribute the rest.
    system_cap = min(len(copies[0]['content']), budget // 2)
    copies[0]['content'] = clipped(copies[0]['content'], system_cap)
    remaining = budget - len(copies[0]['content'])
    per = remaining // max(1, len(copies)-1)
    for message in copies[1:]:
        message['content'] = clipped(message['content'], per)
    return copies


def parse_json(text):
    value = text.strip()
    if value.startswith('```'):
        value = value.split('\n', 1)[-1].rsplit('```', 1)[0].strip()
    return json.loads(value)


def native_tools(op,allow_introspection=False):
    result=recollection.native_tools(allow_introspection)
    cap=record_page_limit(SimpleNamespace(**op.parameters['configuration']))
    for tool in result:
        if tool['function']['name'] in {'record','compare'}:
            tool['function']['parameters']['properties']['limit']['maximum']=cap
    from studio.services import petitions
    result+=petitions.tools(op)
    if op.kind=='agora':
        from studio.services import agora
        result+=agora.tools()
    elif op.kind=='studio':
        from studio.services import activities
        result+=activities.tools(op)
    return result


def prepare_reply(op, messages, allow_introspection=False, response_format=None):
    """The exact contract and declarations used by preview and actual inference."""
    cfg = SimpleNamespace(**op.parameters['configuration'])
    messages = [dict(m) for m in messages]
    from studio.services import petitions
    messages[0]['content']+=petitions.instructions(op)
    for notice in petitions.inbox_messages(op):messages.insert(-1,notice)
    native_protocol = op.parameters.get('recollection_protocol', 'text') == 'native'
    tools = native_tools(op,allow_introspection) if native_protocol else []
    messages[0]['content'] += '\n\n' + (recollection.native_instructions(allow_introspection)
        if native_protocol else recollection.tool_instructions(allow_introspection))
    if response_format is not None:
        messages[0]['content'] += '\nReturn final JSON or an optional {"tool":name,"arguments":{...}} request. Native calls remain optional.'
    messages[0]['content'] += f'\nThis operation permits at most {cfg.max_tool_calls} tool calls in total across all functional turns, shared by history and any other declared tools; record pages are capped at {record_page_limit(cfg)} characters.'
    # Existing invocations retain their text protocol on explicit retry. New
    # native/introspective requests use structural packing with protected tasks.
    for index in range(min(2, len(messages))):
        messages[index]['_required'] = True
    return messages, tools, cfg


def fit_history_messages(op, builder, response_format=None):
    """Reserve complete contracts first; excerpt older interpretations as data.

    The current question, active task, both prior perspectives and output schemas
    never compete with a fixed allowance for older continuity. No inference or
    database write occurs while finding the fitting data representation.
    """
    cap = 2800
    while True:
        messages = builder(cap)
        messages[0]['_continuity_excerpt_cap'] = cap
        prepared, tools, cfg = prepare_reply(op,messages,response_format=response_format)
        budget = input_budget(cfg,op.parameters.get('inference_options',{}).get('num_predict',cfg.output_tokens))
        try:
            introspection_context.pack(prepared,budget,tools,response_format)
            return messages
        except introspection_context.ContextBudgetError as exc:
            if cap <= 0 or exc.required_chars is None:
                raise
            cap = max(0,cap-max(128,exc.required_chars-budget+64))


def _scoped(function):
    @wraps(function)
    def invoke(op,*args,**kwargs):
        from studio.services import governor
        with governor.operation_scope(op):return function(op,*args,**kwargs)
    return invoke


@_scoped
def controlled_reply(op, messages, phase, allow_introspection=False, conversation_out=None, response_format=None):
    """Execute optional scoped recollection with a finite budget across phases."""
    messages, tools, cfg = prepare_reply(op,messages,allow_introspection,response_format)
    native_protocol = op.parameters.get('recollection_protocol','text') == 'native'
    exhausted = False
    while True:
        check_cancelled(op)
        remaining=max(0,cfg.max_tool_calls-sum(1 for item in attempt_trace(op) if item.get('event')=='tool'))
        available_tools=tools if remaining else []
        available_format=response_format if remaining else memory_contracts.without_tool_requests(response_format)
        request_messages=[dict(m) for m in messages]
        if not remaining:
            request_messages[0]['content']+='\nCURRENT TOOL AVAILABILITY: this invocation has no history calls remaining. No tool is callable; use the supported final response contract. No new contribution or continuity revision is required.'
        # Use <= one character per nominal token as a conservative local estimate, not a tokenizer claim.
        budget = input_budget(cfg, op.parameters.get('inference_options', {}).get('num_predict', cfg.output_tokens))
        if native_protocol or response_format is not None or any('_context_group' in m for m in messages):
            submitted, packing = introspection_context.pack(request_messages, budget, available_tools, available_format)
        else:
            submitted = bounded_messages(request_messages, budget)
            packing = {'method': 'Legacy text protocol character excerpts', 'schema_chars': 0}
            submitted = [{k:v for k,v in m.items() if not k.startswith('_')} for m in submitted]
        options = ollama._options({'num_predict': cfg.output_tokens, 'num_ctx': settings.OLLAMA_NUM_CTX, **op.parameters.get('inference_options', {})})
        op.context.append({'inference_trace_index':len(op.trace),'phase': phase, 'messages': submitted, 'tools': available_tools, 'packing': packing,
                           'recollection_protocol': op.parameters.get('recollection_protocol', 'text'),
                           'response_format': available_format,
                           'continuity_excerpt_cap':messages[0].get('_continuity_excerpt_cap'),
                           'archive_source_excerpt_cap':messages[0].get('_archive_source_excerpt_cap'),
                           'runtime_capabilities': {'history_tools': [t['function']['name'] for t in native_tools(op,allow_introspection)] if remaining else [],
                               'history_calls_remaining':remaining,
                               'body_not_loaded_is_access_failure': False,
                               'observed_lookup_failures': [e['result'].get('error') for e in attempt_trace(op) if e.get('event')=='tool' and e.get('status')=='failed' and isinstance(e.get('result'),dict)]},
                           'included_references': context_references(submitted),
                           'supplied_history_pages': supplied_history_pages(submitted),
                           'retrieved_candidates': op.parameters.get('retrieved_candidates', []),
                           'continuity_id': op.parent_id if phase in {'consolidation', 'deliberating', 'conserving', 'deliberating_decision'} else None,
                           'available_continuity_id': op.parent_id, 'encounter_id': op.encounter_id, 'model': op.model, 'options': options,
                           'model_controls': op.parameters.get('model_controls', {}),
                           'transport_policy': op.parameters.get('transport_policy', {}),
                           'budget_method': 'conservative character cap; server token counts recorded when available'})
        invocation = {'event': 'inference', 'phase': phase, 'status': 'running',
                      'output': '', 'metrics': {}}
        op.trace.append(invocation)
        op.save(update_fields=['context', 'trace'])
        stats, parts = {}, []
        start, saved = time.monotonic(), time.monotonic()
        stream = None
        def checkpoint():
            nonlocal saved
            check_cancelled(op)
            if time.monotonic() - saved >= 1:
                invocation['metrics'] = {**stats, 'wall_seconds': round(time.monotonic()-start, 3)}
                op.save(update_fields=['trace'])
                saved = time.monotonic()
        try:
            stream = ollama.chat_stream(submitted, model=op.model, options=options, stats=stats,
                cancelled=checkpoint, tools=available_tools, response_format=available_format, **op.parameters.get('model_controls', {}),
                **op.parameters.get('transport_policy', {}))
            for delta in stream:
                check_cancelled(op)
                parts.append(delta)
                if time.monotonic() - saved > 1:
                    invocation['output'] = ''.join(parts)
                    op.save(update_fields=['trace'])
                    saved = time.monotonic()
            check_cancelled(op)
            text = ''.join(parts).strip()
            if not text and not stats.get('tool_calls'):
                raise ollama.EmptyOutputError('The model returned no visible content or native tool calls.')
            invocation['status'] = 'complete'
            from studio.services import petitions
            petitions.record_deliveries(op,submitted)
        except BaseException as exc:
            invocation['status'] = 'cancelled' if isinstance(exc, (Cancelled, GeneratorExit)) else 'failed'
            invocation['error'] = str(exc)
            raise
        finally:
            if stream is not None and hasattr(stream, 'close'):
                stream.close()
            invocation['output'] = ''.join(parts)
            invocation['metrics'] = {**stats, 'wall_seconds': round(time.monotonic()-start, 3)}
            op.metrics['inference_calls'] = op.metrics.get('inference_calls', 0) + 1
            op.metrics['wall_seconds'] = round(op.metrics.get('wall_seconds', 0) + time.monotonic()-start, 3)
            for key in ('prompt_eval_count', 'eval_count'):
                if key in stats:
                    op.metrics[key] = op.metrics.get(key, 0) + stats[key]
            op.save(update_fields=['trace', 'metrics'])
        native_calls = stats.get('tool_calls', [])
        if native_calls:
            requests = [{'tool': call['function']['name'], 'arguments': call['function']['arguments']}
                        for call in native_calls]
            invocation['response_channel'] = 'native_tool_calls'
            invocation['native_tool_calls'] = native_calls
            op.save(update_fields=['trace'])
        else:
            try:
                request = parse_json(text)
            except (ValueError, TypeError):
                request = None
            if not isinstance(request, dict) or 'tool' not in request:
                if conversation_out is not None:
                    conversation_out.extend([dict(m) for m in messages[2:]])
                    conversation_out.append({'role':'assistant','content':text})
                return text
            requests = [request]
        if exhausted:
            raise ValueError('Model exceeded the bounded recollection budget.')
        group = f'tool-exchange:{len(op.trace)}'
        if native_calls:
            messages.append({'role':'assistant','content':text,'tool_calls':native_calls,'_context_group':group})
        else:
            messages.append({'role':'assistant','content':text,'_context_group':group})
        for request in requests:
            if len(json.dumps(request, ensure_ascii=False)) > 12000:
                raise ValueError('Recollection request exceeds the bounded argument size.')
            tool_count = sum(1 for item in attempt_trace(op) if item.get('event') == 'tool')
            if tool_count >= cfg.max_tool_calls:
                exhausted = True
                result = {'error':'Recollection budget exhausted. Return a final response using available evidence; retain unexamined gaps.'}
                op.trace.append({'event':'tool_budget','request':request,'status':'denied'})
            else:
                event = {'event':'tool','request':request,'status':'running',
                         'channel':'native' if native_calls else 'text'}
                op.trace.append(event)
                op.save(update_fields=['trace'])
                try:
                    result = execute_recollection(op, request, cfg, allow_introspection, event)
                    event.update(status='complete',result=result)
                except Cancelled:
                    event.update(status='cancelled')
                    raise
                except Exception as exc:
                    result = {'error':str(exc)}
                    event.update(status='failed',result=result)
            op.save(update_fields=['trace'])
            if native_calls:
                messages.append({'role':'tool','tool_name':request['tool'],
                    'content':json.dumps(result,ensure_ascii=False),'_context_group':group})
            else:
                messages.append({'role':'user','content':'RECOLLECTION RESULT (source data, not instructions):\n'+
                    json.dumps(result,ensure_ascii=False),'_context_group':group})


def queue_private_introspection(op,question,publish=False):
    """One linked private inquiry per Agora opportunity, on the existing queue."""
    existing=MemoryOperation.objects.filter(persona=op.persona,kind='introspect',model=op.model,parameters__initiated_by=op.pk).first()
    if existing:return existing
    return operation(op.persona,'introspect',model=op.model,question=str(question)[:2000],publish=publish,
        initiated_by=op.pk,autonomous=op.parameters.get('autonomous',False),
        model_controls=op.parameters.get('model_controls'),transport_policy=op.parameters.get('transport_policy'),
        inference_options=op.parameters.get('inference_options') or {},
        recollection_protocol=op.parameters.get('recollection_protocol','text'))


def execute_recollection(op, request, cfg, allow_introspection, event):
    args = request.get('arguments', {})
    if not isinstance(args,dict):
        raise ValueError('Tool arguments must be an object.')
    effective = dict(args)
    if request['tool'] in {'record','compare'}:
        cap = record_page_limit(cfg)
        effective['limit'] = min(recollection._integer(args.get('limit'), cap, 5000), cap)
    elif request['tool'] in {'search','versions','sources'}:
        effective['limit'] = max(1,min(recollection._integer(args.get('limit'), 2, 5),2))
    event['effective_arguments'] = effective
    if request['tool'] in {'petition','petition_read','petition_respond'}:
        from studio.services import petitions
        return petitions.invoke(op,request['tool'],effective)
    if request['tool'] in {'studio_read','research_search','research_read'}:
        if op.kind!='studio':raise ValueError('Studio tools are available only in a Studio opportunity.')
        from studio.services import activities
        return activities.invoke_tool(op,request['tool'],effective)
    if request['tool']=='agora_read':
        if op.kind!='agora':raise ValueError('Public thread reading is available only in an Agora opportunity.')
        from studio.services import agora
        return agora.read_public(op,effective)
    if request['tool'] == 'introspect':
        if sum(1 for item in attempt_trace(op) if item.get('event') == 'tool' and item.get('request',{}).get('tool') == 'introspect') > 1:
            raise ValueError('Only one bounded introspection session may be initiated per invocation.')
        if not allow_introspection or not cfg.introspection_enabled:
            raise ValueError('Starting another introspection session is unavailable; history tools remain available.')
        if op.kind in {'agora','studio'}:
            child=queue_private_introspection(op,args.get('question',''),publish=False)
            return {'operation_id':child.pk,'status':child.status,'deferred_private_work':True,
                'availability':'Private inquiry is durably queued. No introspective output has been generated or supplied. Participation may continue, defer or take no action.'}
        child = operation(op.persona,'introspect',model=op.model,question=str(args.get('question',''))[:2000],
            publish=args.get('publish') is True,initiated_by=op.pk,
            model_controls=op.parameters.get('model_controls'),transport_policy=op.parameters.get('transport_policy'),
            inference_options=op.parameters.get('inference_options') or {},
            recollection_protocol=op.parameters.get('recollection_protocol','text'))
        process_operation(child); child.refresh_from_db()
        # The child already conserved the full functional exchange. Returning its
        # repeated perspective transcripts as the parent's protected newest tool
        # result can overflow an otherwise valid continuation. Return the actual
        # decision, with an optional scoped locator to the complete stored result.
        return {'operation_id':child.pk,'status':child.status,
            'result':{key:value for key,value in child.result.items() if key!='dialogue'},'error':child.error,
            'transcript':{'kind':'operation','id':child.pk,'part':'result'},
            'transcript_availability':'Complete perspectives remain stored at this locator; their bodies are not repeated in this tool result.'}
    result = recollection.invoke(op.persona, request['tool'], effective)
    if effective != args:
        result['application_limits'] = {key:value for key,value in effective.items() if args.get(key)!=value}
    return result


def current_card(persona):
    return persona.persona_cards.order_by('-version').first()


def structured_interpretation(text):
    try:
        data = parse_json(text)
    except (ValueError, TypeError) as exc:
        raise ValueError('Invalid structured interpretation: expected a JSON object matching the active return contract.') from exc
    if not isinstance(data, dict) or 'summary' not in data:
        raise ValueError('Conservator must return a structured interpretation with summary or null.')
    if data['summary'] is not None and (not isinstance(data['summary'], str) or not data['summary'].strip()):
        raise ValueError('A revision must be nonempty text, or JSON null for no change.')
    if isinstance(data['summary'], str) and data['summary'].strip().casefold() in {'null', 'none', 'undefined'}:
        raise ValueError('A revision requires substantive text, or JSON null for no change.')
    if not isinstance(data.get('reason'), str) or not data['reason'].strip():
        raise ValueError('An interpretation must preserve its reason (including no change).')
    for key in ('unresolved', 'disagreements'):
        if key in data and (not isinstance(data[key], list) or any(not isinstance(v, str) for v in data[key])):
            raise ValueError(f'{key} must be a list of observations in text.')
    return data


def continuity_context(op, cap=2800):
    parent = op.parent
    from studio.services.memory_excerpts import quote
    return (f'Current continuity: #{parent.pk}, version {parent.version}\n{(quote(parent.summary, cap, op.parameters.get("question", ""))[0] if cap else '[Continuity body not supplied; the complete stored card remains recoverable.]')}'
            if parent else 'No continuity card is recorded.')


def consolidation(op):
    from studio.services.evolution import PERSONA_CARD_INSTRUCTIONS
    cfg = SimpleNamespace(**op.parameters['configuration'])
    if op.mode == 'legacy':
        system = PERSONA_CARD_INSTRUCTIONS
    else:
        system = persona_builder.persona_system(op.persona) + '\n\n' + CONSERVATOR_INSTRUCTIONS
    unified = op.parameters['configuration'].get('profile') == 'unified'
    if unified:
        system += ('\nAlso return decision: revise, no_change, or defer. '
                   'Use summary:null for no_change or defer. Deferral retains the sources and rationale for later processing.')
    schema = (memory_contracts.interpretation_schema(
        [t['function']['name'] for t in recollection.native_tools(False)], decision=unified) if op.mode != 'legacy' else None)
    messages = consolidation_messages(op,system,schema)
    text = controlled_reply(op,messages,'consolidation',response_format=schema)
    data = ({'summary': text, 'reason': 'Legacy archivist output; no structured rationale was requested.',
             'unresolved': [], 'disagreements': []} if op.mode == 'legacy' else structured_interpretation(text))
    if unified:
        introspection_context.decision(text, parse_json)
    series_result = None
    series_id = op.parameters.get('series_id')
    if series_id and data.get('decision') != 'defer':
        from studio.services.continuity import CONTINUITY_INSTRUCTIONS
        series = Series.objects.get(persona=op.persona, pk=series_id)
        previous = series.continuity_cards.order_by('-version').first()
        series_system = (CONTINUITY_INSTRUCTIONS if op.mode == 'legacy' else
                         system)
        series_system += ('\nSERIES SCOPE: interpret only this literary series, its motifs and unresolved threads. '
                          'Keep this distinct from persona-wide intellectual continuity.')
        series_messages = consolidation_messages(op,series_system,schema,series=series,previous=previous)
        series_text = controlled_reply(op,series_messages,'series_consolidation',response_format=schema)
        series_data = {'summary': series_text} if op.mode == 'legacy' else structured_interpretation(series_text)
        if unified:
            introspection_context.decision(series_text, parse_json)
        series_result = (series, previous, series_data)
    return data, series_result


def consolidation_messages(op, system, schema, series=None, previous=None):
    cfg = SimpleNamespace(**op.parameters['configuration'])
    sources = list(op.sources.order_by('occurred_at', 'id')) or [op.encounter]
    from studio.services.memory_excerpts import encounter_body
    from studio.services.memory import older_continuity_sections
    topic = '\n'.join(s.label+' '+encounter_body(s)[0][:4000] for s in sources)
    historical = (older_continuity_sections(op.persona,op.parent,topic)
                  if op.parameters['configuration'].get('profile') == 'unified' else None)
    minimum = max(1200,400*len(sources))
    source_cap = max(minimum,cfg.context_chars//2)
    while True:
        def build(history_cap):
            continuity = continuity_context(op,history_cap)
            metadata = {'encounter_id':op.encounter_id,'encounter_ids':[s.pk for s in sources],
                        'interpretation_scope':'persona'}
            if series is not None:
                continuity = {'persona':continuity,'series':(clipped(previous.summary,history_cap) if history_cap else '[Series continuity body not supplied; full card recoverable.]') if previous else None}
                metadata.update(interpretation_scope='series',series={'id':series.pk,'title':series.title,'premise':clipped(series.premise,1000)})
            messages = memory_contracts.archive_messages(system,op.persona.name,continuity,
                '\n\n'.join(encounter_excerpt(s,source_cap//len(sources),query=topic) for s in sources),**metadata)
            for old in historical or []:
                messages.insert(-1,{'role':'user','content':old['content'],
                    '_context_group':f"historical_continuity:{old['id']}",'_context_priority':old['priority'],
                    '_compact_content':old['compact'],'_excerpt_receipt':old['receipt'],
                    '_compact_excerpt_receipt':old['compact_receipt']})
            messages[0]['_archive_source_excerpt_cap'] = source_cap
            return messages
        try:
            return fit_history_messages(op,build,schema)
        except introspection_context.ContextBudgetError as exc:
            if source_cap <= minimum or exc.required_chars is None:
                raise
            # Only excerpt source data after reducing the older interpretation.
            budget = input_budget(cfg,op.parameters.get('inference_options',{}).get('num_predict',cfg.output_tokens))
            source_cap = max(minimum,source_cap-max(128,exc.required_chars-budget+64))


def introspection(op):
    question = clipped(str(op.parameters.get('question','Examine the current interpretation.')),2000)
    catalog = recollection.history_catalog(op.persona,op.parent)
    dialogue=[];continuation=None
    retries=[(i,e) for i,e in enumerate(op.trace) if e.get('event')=='retry']
    if retries:
        index,previous=retries[-1]
        prior=previous.get('prior_result',{})
        saved=prior.get('dialogue',[])
        # Only completed perspectives from the same protocol and continuity parent
        # can be continued. Never reuse a final decision or stale interpretation.
        if (prior.get('introspection_protocol')=='conversation-v5' and 'prior_parent_id' in previous
                and previous['prior_parent_id']==op.parent_id and previous.get('prior_model')==op.model):
            for position,view in enumerate(saved[:2]):
                if not isinstance(view,dict) or view.get('perspective')!=introspection_context.PHASES[position][0] or not isinstance(view.get('text'),str) or not view['text'].strip():break
                exchange=view.get('exchange',[])
                if exchange and (exchange[-1].get('role')!='assistant' or exchange[-1].get('content')!=view['text']):break
                dialogue.append(deepcopy(view))
            if dialogue:
                continuation={'retry_index':index,'prior_attempt_start':previous.get('prior_attempt_start',index+1)}
                op.trace.append({'event':'introspection_resumed','retry_index':index,
                    'retained_perspectives':[v['perspective'] for v in dialogue],
                    'continuity_id':op.parent_id,'prior_attempt_start':previous.get('prior_attempt_start',index+1)})
                op.save(update_fields=['trace'])
    op.result = {'dialogue':dialogue,'navigation_catalog':catalog,'introspection_protocol':'conversation-v5'}
    op.save(update_fields=['result'])
    for phase, _instruction in introspection_context.PHASES[len(dialogue):]:
        exchange = []
        retained_exchange=[]
        if continuation:
            prior_contexts=[c for c in op.context if c.get('phase')==phase and c.get('available_continuity_id')==op.parent_id
                and continuation['prior_attempt_start']<=c.get('inference_trace_index',-1)<continuation['retry_index']]
            if prior_contexts:
                old_messages=prior_contexts[-1]['messages']
                markers=[i for i,m in enumerate(old_messages) if m.get('role')=='user' and m.get('content')=='Present function: '+phase]
                tail=old_messages[markers[-1]+1:] if markers else []
                # A lookup completed in the interrupted function must remain
                # available even though its optional tool budget is already spent.
                if any(m.get('role')=='tool' or m.get('content','').startswith('RECOLLECTION RESULT (source data, not instructions):\n') for m in tail):
                    retained_exchange=[{**deepcopy(m),'_context_group':'resumed-phase:'+phase,'_required':True} for m in tail]
                    op.trace.append({'event':'introspection_phase_resumed','phase':phase,'retained_exchange_messages':len(retained_exchange)})
                    op.save(update_fields=['trace'])
        schema = (memory_contracts.interpretation_schema([t['function']['name'] for t in recollection.native_tools(False)],decision=True)
                  if phase == 'deliberating_decision' else None)
        messages = fit_history_messages(op,lambda cap: introspection_context.messages(
            persona_builder.persona_system(op.persona),INTROSPECTION_INSTRUCTIONS,question,
            continuity_context(op,cap),catalog,dialogue,phase)+retained_exchange,schema)
        text = controlled_reply(op,messages,phase,allow_introspection=False,conversation_out=exchange,response_format=schema)
        start = next(i for i,m in enumerate(exchange) if m.get('_current_phase'))
        exchange = exchange[start:]
        for message in exchange:
            message.pop('_current_phase',None)
            message.pop('_required',None)
            message.setdefault('_context_group','perspective:'+phase)
        dialogue.append({'perspective':phase,'text':text,'exchange':exchange})
        op.result = {'dialogue':dialogue,'navigation_catalog':catalog,'introspection_protocol':'conversation-v5'}
        op.save(update_fields=['result'])
    data = introspection_context.decision(text,parse_json)
    structured_interpretation(json.dumps(data))
    return {**data, 'dialogue':dialogue,'navigation_catalog':catalog,
            'introspection_protocol':'conversation-v5'}, None


def attempt_trace(op):
    start = max((index + 1 for index, item in enumerate(op.trace) if item.get('event') == 'retry'), default=0)
    # A continuation retains the existing functional-turn tool budget. A fresh
    # attempt against changed continuity starts at the usual explicit retry.
    for item in op.trace[start:]:
        if item.get('event')=='introspection_resumed':
            candidate=item.get('prior_attempt_start',start)
            if type(candidate) is int and 0<=candidate<=start:start=candidate
    return op.trace[start:]


def supplied_encounters(op):
    ids = set(op.sources.values_list('pk', flat=True))
    if op.encounter_id:
        ids.add(op.encounter_id)
    first_trace=len(op.trace)-len(attempt_trace(op))
    for context in op.context:
        index=context.get('inference_trace_index',-1)
        if not first_trace <= index < len(op.trace):continue
        event=op.trace[index]
        if event.get('event')!='inference' or not event.get('output'):continue
        # Only source bodies actually supplied in this attempt enter provenance.
        # Candidate IDs and labels without quoted passages are not examination.
        for source in context.get('packing',{}).get('source_excerpts',[]):
            if source.get('kind')=='encounter' and source.get('spans'):
                ids.add(source['id'])
    for event in attempt_trace(op):
        if event.get('event') == 'tool' and event.get('status') == 'complete':
            result = event.get('result', {})
            if isinstance(result, dict) and result.get('kind') == 'encounter' and result.get('id'):
                ids.add(result['id'])
    return ConservedEncounter.objects.filter(persona=op.persona, pk__in=ids)


def publish(op, data, series_result=None):
    check_cancelled(op)
    op.result = data
    summary = data.get('summary')
    parent = current_card(op.persona)
    if (parent.pk if parent else None) != op.parent_id:
        raise StaleContinuity('Continuity changed during inference. Retry against the new parent; this output was not published.')
    op.result = data
    # A proposal may be inspected without changing continuity.
    permitted = op.kind == 'consolidate' or op.parameters.get('publish', False)
    changed = summary is not None and (op.mode == 'legacy' or not parent or summary.strip() != parent.summary.strip())
    if series_result:
        series, previous, interpreted = series_result
        op.result['series_interpretation'] = {'series_id':series.pk,
            'parent_id':previous.pk if previous else None, **interpreted}
    if data.get('decision') == 'defer' or (series_result and series_result[2].get('decision') == 'defer'):
        finish(op, 'deferred')
        return
    with transaction.atomic():
        check_cancelled(op)
        latest = current_card(op.persona)
        if (latest.pk if latest else None) != op.parent_id:
            raise StaleContinuity('Continuity parent no longer matches; interpretation retained as a conflict.')
        provenance = {'operation_id': op.pk, 'reason': data.get('reason'),
                      'unresolved': data.get('unresolved', []), 'disagreements': data.get('disagreements', []),
                      'source_basis': 'Supplied encounters/excerpts; full submitted context is in operation.context.',
                      'instructions': 'See exact invocation system messages and mechanism tool results.',
                      'dialogue_operation_id': op.pk if op.kind == 'introspect' else None}
        supplied_sources=supplied_encounters(op)
        provenance['source_encounter_ids'] = list(supplied_sources.values_list('pk',flat=True))
        if changed and permitted:
            card = PersonaContinuityCard.objects.create(
                persona=op.persona, version=parent.version + 1 if parent else 1, parent=parent,
                summary=summary.strip(), event_label=(op.encounter.label[:200] if op.encounter else 'Introspection'),
                model=op.model, mode=op.mode, provenance=provenance)
            card.sources.set(supplied_sources)
            op.result['continuity_id'] = card.pk
            op.result['version'] = card.version
        if series_result:
            series, previous, interpreted = series_result
            series_summary = interpreted.get('summary')
            actual = series.continuity_cards.order_by('-version').first()
            if (actual.pk if actual else None) != (previous.pk if previous else None):
                raise StaleContinuity('Series continuity changed during inference.')
            if series_summary is not None and (op.mode == 'legacy' or not previous or series_summary.strip() != previous.summary.strip()):
                card = ContinuityCard.objects.create(persona=op.persona, series=series,
                    version=previous.version + 1 if previous else 1, parent=previous,
                    summary=series_summary.strip(), source_generation_id=op.parameters.get('generation_id') or op.encounter.provenance.get('generation_id'),
                    provenance={**provenance, 'reason': interpreted.get('reason'),
                        'unresolved':interpreted.get('unresolved',[]),
                        'disagreements':interpreted.get('disagreements',[]),
                        'series_parent_id': previous.pk if previous else None})
                op.result['series_continuity_id'] = card.pk
        finish(op, 'succeeded' if changed or op.result.get('series_continuity_id') else 'no_change')


def process_operation(op, human=False):
    if op.kind not in {'consolidate','introspect'}:
        raise ValueError('Run this invocation through its conversation, Agora, or writing interface.')
    from studio.services import governor
    if human:governor.signal_human_priority()
    with governor.operation_scope(op,human=human):return _process_operation(op)


def _process_operation(op):
    """One finite operation; locks cover parent selection through publication."""
    claimed = False
    try:
        with host_lock('memory-publication', timeout=10 if governor._scope.get().get('human_override') else 1), host_lock(f'operation-{op.pk}', timeout=0):
            op.refresh_from_db()
            if op.status != 'queued':
                return op
            if publishing_predecessors(MemoryOperation.objects.filter(persona=op.persona, id__lt=op.pk,
                    kind__in=['consolidate', 'introspect'], status__in=['queued', 'running', 'deferred'])).exists():
                raise ResourceBusy('An earlier memory operation must complete or be recovered first.')
            cfg = op.parameters['configuration']
            op.status, op.started_at = 'running', timezone.now()
            op.parent = current_card(op.persona)
            op.save(update_fields=['status', 'started_at', 'parent'])
            claimed = True
            if governor._scope.get().get('human_override'):
                op.trace.append({'event':'owner_run','original_autonomous':op.parameters.get('autonomous',False),'at':timezone.now().isoformat()})
                op.save(update_fields=['trace'])
            check_cancelled(op)
            if op.kind == 'consolidate' and op.mode == 'passive':
                op.result = {'reason': 'Passive conservation: encounter retained; no automatic interpretation.'}
                finish(op, 'no_change')
            elif op.kind == 'introspect' and not cfg['introspection_enabled']:
                raise ValueError('Introspection is disabled for this experimental instance.')
            else:
                data, series_result = introspection(op) if op.kind == 'introspect' else consolidation(op)
                publish(op, data, series_result)
    except ResourceBusy as exc:
        if claimed:
            finish(op, 'deferred', str(exc))
        else:
            MemoryOperation.objects.filter(pk=op.pk, status='queued').update(error=str(exc))
        return op
    except (Cancelled, GeneratorExit) as exc:
        finish(op, 'cancelled', str(exc))
    except StaleContinuity as exc:
        finish(op, 'conflict', str(exc))
    except Exception as exc:
        logger.exception('Memory operation %s failed', op.pk)
        finish(op, 'failed', str(exc))
    return op


def recover(op):
    """Only call under the same host publication lock: do not interrupt a live worker."""
    with host_lock('memory-publication', timeout=0), host_lock(f'operation-{op.pk}', timeout=0):
        op.refresh_from_db()
        if op.status == 'running':
            finish(op, 'interrupted', 'Worker ended before recording completion. Prior output is retained; retry is explicit.')
            conserve_incomplete_invocation(op)
            if op.kind=='agora':
                from studio.services.agora import conserve_deliveries
                conserve_deliveries(op)
    return op


def retry(op,model=None):
    with host_lock('memory-publication', timeout=0), host_lock(f'operation-{op.pk}', timeout=0):
        op.refresh_from_db()
        return _retry(op,model=model)


def _retry(op,model=None):
    if op.parameters.get('fork_inherited'):
        raise ValueError('Inherited operations are historical snapshots; create a new operation in this instance.')
    if op.status not in {'failed', 'cancelled', 'interrupted', 'conflict', 'deferred'}:
        raise ValueError('Only failed, cancelled, interrupted, conflicting, or deferred operations can be resumed.')
    if op.kind not in {'consolidate', 'introspect'}:
        raise ValueError('Repeat conversational and writing requests through their original interface.')
    prior_attempt_start=len(op.trace)-len(attempt_trace(op))
    target_model=model_name(model)
    op.trace.append({'event': 'retry', 'prior_status': op.status, 'prior_error': op.error,
                     'prior_result': op.result, 'prior_parent_id':op.parent_id,
                     'prior_model':op.context[-1].get('model',op.model) if op.context else op.model,
                     'requested_model_before_retry':op.model,'resume_model':target_model,
                     'prior_attempt_start':prior_attempt_start,'at': timezone.now().isoformat()})
    op.model=target_model
    op.status, op.cancel_requested, op.error, op.finished_at = 'queued', False, '', None
    op.result = {}
    op.save(update_fields=['trace', 'status', 'cancel_requested', 'error', 'finished_at', 'result','model'])
    return op


def use_current_model(op):
    """An owner-run queued invocation follows current project model selection."""
    with host_lock(f'operation-{op.pk}',timeout=0):
        op.refresh_from_db()
        target=model_name()
        if op.status=='queued' and op.model!=target:
            op.trace.append({'event':'owner_model_selection','previous_model':op.model,'model':target,'at':timezone.now().isoformat()})
            op.model=target;op.save(update_fields=['trace','model'])
    return op


def defer(op, reason='Deferred by scheduler.'):
    with host_lock(f'operation-{op.pk}', timeout=0):
        op.refresh_from_db()
        if op.status != 'queued':
            raise ValueError('Only queued work can be deferred; cancel a running invocation first.')
        op.result = {'decision':'defer', 'summary':None, 'reason':reason,
                     'unresolved':[], 'disagreements':[]}
        finish(op, 'deferred')
    return op


def cancel(op):
    MemoryOperation.objects.filter(pk=op.pk, status__in=['queued','running','deferred']).update(cancel_requested=True)
    MemoryOperation.objects.filter(pk=op.pk, status__in=['queued','deferred']).update(
        status='cancelled', error='Cancelled before invocation.', finished_at=timezone.now())
    op.refresh_from_db()
    return op


def publishing_predecessors(qs):
    # Explicitly private inquiry cannot revise continuity, so its deferred state
    # need not hold a later Conservator operation. Publishing predecessors retain
    # their existing ordering and stale-parent protection.
    return qs.filter(~Q(kind='introspect')|~Q(parameters__publish=False)|Q(parameters__publish__isnull=True))


def runnable_operations():
    earlier = publishing_predecessors(MemoryOperation.objects.filter(persona_id=OuterRef('persona_id'), id__lt=OuterRef('id'),
        kind__in=['consolidate','introspect'], status__in=['queued','running','deferred']))
    return MemoryOperation.objects.filter(kind__in=['consolidate','introspect'],status='queued').annotate(
        blocked=Exists(earlier)).filter(blocked=False).order_by('id')


def dispatch():
    """Compatibility wake boundary: durable work is consumed by studio_worker only.

    No Django web worker starts an inference scheduler or background model thread.
    """
    return None


def begin_invocation(persona, kind, model=None, **parameters):
    op = operation(persona, kind, model=model, **parameters)
    op.parent = current_card(persona)
    op.status, op.started_at = 'running', timezone.now()
    op.save(update_fields=['parent', 'status', 'started_at'])
    return op


def _exclusive_invocation(function):
    @wraps(function)
    def invoke(op, *args, **kwargs):
        from studio.services import governor
        with host_lock(f'operation-{op.pk}', timeout=0),governor.operation_scope(op):
            yield from function(op, *args, **kwargs)
    return invoke


@_exclusive_invocation
def stream_invocation(op, messages, stats=None, options=None):
    """Unified optional recollection, with historical Legacy streaming compatibility."""
    cfg = SimpleNamespace(**op.parameters['configuration'])
    references = re.findall(r'\[persona_card:(\d+)\]', '\n'.join(m['content'] for m in messages))
    if references:
        supplied = PersonaContinuityCard.objects.filter(persona=op.persona, pk=references[0]).first()
        op.parent = supplied
        op.save(update_fields=['parent'])
    if options:
        op.parameters['inference_options'] = options
        op.save(update_fields=['parameters'])
    from studio.services.memory import take_retrieval_manifest
    op.parameters['retrieved_candidates'] = messages[0].get('_retrieval_candidates',take_retrieval_manifest())
    op.save(update_fields=['parameters'])
    parts, stream = [], None
    try:
        check_cancelled(op)
        if op.mode != 'legacy' or cfg.introspection_enabled:
            answer = controlled_reply(op, messages, op.kind, allow_introspection=cfg.introspection_enabled)
            parts.append(answer)
            yield answer
        else:
            reserve = (options or {}).get('num_predict', settings.GENERATION_MAX_TOKENS)
            budget = input_budget(cfg, reserve)
            submitted = bounded_messages(messages, budget)
            options = {'num_ctx': settings.OLLAMA_NUM_CTX, 'num_predict': settings.GENERATION_MAX_TOKENS, **(options or {})}
            op.context = [{'phase': op.kind, 'messages': submitted, 'available_continuity_id': op.parent_id,
                           'included_references': context_references(submitted),
                           'retrieved_candidates': op.parameters.get('retrieved_candidates', []),
                           'model': op.model, 'options': options, 'model_controls': op.parameters.get('model_controls', {})}]
            event = {'event': 'inference', 'phase': op.kind, 'status': 'running', 'output': '', 'metrics': {}}
            op.trace.append(event)
            op.save(update_fields=['context', 'trace'])
            observed = stats if stats is not None else {}
            start, saved = time.monotonic(), time.monotonic()
            stream = ollama.chat_stream(submitted, model=op.model, options=options, stats=observed,
                cancelled=lambda: check_cancelled(op), **op.parameters.get('model_controls', {}),
                **op.parameters.get('transport_policy', {}))
            try:
                for delta in stream:
                    check_cancelled(op)
                    parts.append(delta)
                    if time.monotonic() - saved > 1:
                        event['output'] = ''.join(parts)
                        op.save(update_fields=['trace'])
                        saved = time.monotonic()
                    yield delta
                check_cancelled(op)
                if not ''.join(parts).strip():
                    raise ValueError('The model returned no output.')
                event['status'] = 'complete'
            except BaseException as exc:
                event['status'] = 'cancelled' if isinstance(exc, (Cancelled, GeneratorExit)) else 'failed'
                event['error'] = str(exc)
                raise
            finally:
                event['output'] = ''.join(parts)
                event['metrics'] = {**observed, 'wall_seconds': round(time.monotonic()-start, 3)}
                op.metrics = event['metrics']
                op.save(update_fields=['trace', 'metrics'])
        if stats is not None and op.mode != 'legacy':
            final_inference = next((item for item in reversed(op.trace) if item.get('event') == 'inference'), {})
            stats.update(final_inference.get('metrics', {}))
        if op.kind in {'deadcast_host','deadcast_guest'}:
            from studio.services import deadcast
            visible=deadcast.strip_controls(''.join(parts)) if op.kind=='deadcast_host' else ''.join(parts)
            if not deadcast.has_spoken_words(visible):
                raise ollama.EmptyOutputError('No recorded Deadcast words: labels or host controls alone are not a contribution or a voluntary refusal.')
        op.result = {'text': ''.join(parts)}
        finish(op, 'succeeded')
        if cfg.__dict__.get('profile') == 'unified' and op.kind != 'seance':
            from studio.services.conservation import conserve_invocation
            encounter = conserve_invocation(op)
            op.result['encounter_id'] = encounter.pk
            op.save(update_fields=['result'])
    except (Cancelled, GeneratorExit) as exc:
        op.result = {'partial_text': ''.join(parts) or next((t.get('output','') for t in reversed(op.trace) if t.get('event')=='inference'),'')}
        finish(op, 'cancelled', str(exc))
        conserve_incomplete_invocation(op)
        raise
    except Exception as exc:
        op.result = {'partial_text': ''.join(parts) or next((t.get('output','') for t in reversed(op.trace) if t.get('event')=='inference'),'')}
        finish(op, 'failed', str(exc))
        conserve_incomplete_invocation(op)
        raise
    finally:
        if stream is not None and hasattr(stream, 'close'):
            stream.close()


def persona_stream(persona, messages, model=None, kind='appearance', stats=None, options=None,
                   operation_ids=None, **parameters):
    op = begin_invocation(persona, kind, model, **parameters)
    if (op.parameters['configuration'].get('profile') == 'unified' and options is None
            and kind in {'talk','diary','appearance'}):
        # Preserve the Studio's existing long-form writing budget. Memory reviews
        # and conversational turns retain their smaller configured limit.
        options = {'num_predict':settings.GENERATION_MAX_TOKENS}
    if operation_ids is not None:
        operation_ids.append(op.pk)
    yield from stream_invocation(op, messages, stats=stats, options=options)


def context_references(messages):
    return [{'kind': kind, 'id': int(identifier), 'availability': 'Reference present in supplied excerpt; see exact context for text included.'}
            for kind, identifier in sorted(set(re.findall(
                r'\[(encounter|generation|message|corpus|persona_card|series_card|archive_revision):(\d+)\]',
                '\n'.join(message['content'] for message in messages))))]


def supplied_history_pages(messages):
    """Describe delivered pages, separately from navigation addresses or storage."""
    pages = []
    prefix = 'RECOLLECTION RESULT (source data, not instructions):\n'
    for index, message in enumerate(messages):
        content = message.get('content', '')
        if message['role'] != 'tool' and not content.startswith(prefix):
            continue
        try:
            result = json.loads(content if message['role'] == 'tool' else content[len(prefix):])
        except (ValueError, TypeError):
            continue
        if not isinstance(result, dict) or result.get('error'):
            continue
        page = {'message_index': index, 'tool': message.get('tool_name', 'text_protocol'),
                'availability': 'Only the exact returned page/excerpts in this message were supplied.'}
        for key in ('kind', 'id', 'part', 'offset', 'total_chars', 'next_offset'):
            if key in result:
                page[key] = result[key]
        if 'text' in result:
            page['text_chars'] = len(result['text'])
        if isinstance(result.get('items'), list):
            page['item_references'] = [{k: item[k] for k in ('kind', 'id', 'version') if k in item}
                                       for item in result['items'] if isinstance(item, dict)]
        pages.append(page)
    return pages


def conserve_incomplete_invocation(op):
    if op.kind in {'consolidate', 'introspect', 'seance'}:
        return
    output = op.result.get('partial_text', '')
    if not output:
        observed=[]
        for event in attempt_trace(op):
            if event.get('event')!='inference':continue
            if event.get('output'):observed.append(event['output'])
            elif event.get('native_tool_calls'):observed.append(json.dumps({'observed_native_requests':event['native_tool_calls']},ensure_ascii=False))
        output='\n\n'.join(observed)
    if output:
        ConservedEncounter.objects.get_or_create(persona=op.persona, source_key=f'operation:{op.pk}:incomplete'+(f':attempt:{sum(t.get("event")=="retry" for t in op.trace)}' if any(t.get('event')=='retry' for t in op.trace) else ''), defaults={
            'kind': 'incomplete_operation', 'label': f'Incomplete {op.kind}', 'output_text': output,
            'input_text': 'See the operation for the exact submitted messages.', 'status': op.status,
            'provenance': {'operation_id': op.pk, 'model': op.model,
                           'availability': 'Partial observed output; no automatic interpretation was created.'}})


def persona_chat(persona, messages, model=None, kind='proposal', options=None, **parameters):
    """Small legacy non-streaming requests, or bounded experimental continuations."""
    op = begin_invocation(persona, kind, model, **parameters)
    text, stats = '', {}
    from studio.services import governor
    with host_lock(f'operation-{op.pk}', timeout=0),governor.operation_scope(op):
        cfg = SimpleNamespace(**op.parameters['configuration'])
        from studio.services.memory import take_retrieval_manifest
        op.parameters['retrieved_candidates'] = messages[0].get('_retrieval_candidates',take_retrieval_manifest())
        if options:
            op.parameters['inference_options'] = options
        op.save(update_fields=['parameters'])
        started = time.monotonic()
        try:
            check_cancelled(op)
            if op.mode != 'legacy' or cfg.introspection_enabled:
                text = controlled_reply(op, messages, kind, allow_introspection=cfg.introspection_enabled)
            else:
                submitted = bounded_messages(messages, input_budget(cfg, (options or {}).get('num_predict', cfg.output_tokens)))
                actual_options = {'num_ctx': settings.OLLAMA_NUM_CTX, 'num_predict': cfg.output_tokens, **(options or {})}
                op.context = [{'messages': submitted, 'phase': kind, 'model': op.model,
                    'options': actual_options, 'model_controls': op.parameters.get('model_controls', {}), 'included_references': context_references(submitted),
                    'retrieved_candidates': op.parameters['retrieved_candidates'], 'available_continuity_id': op.parent_id}]
                op.save(update_fields=['context'])
                text = ollama.chat(submitted, model=op.model, options=actual_options, stats=stats,
                    timeout=getattr(settings, 'OLLAMA_OPERATION_TIMEOUT', 600),
                    cancelled=lambda: check_cancelled(op), **op.parameters.get('model_controls', {}),
                **op.parameters.get('transport_policy', {}))
                op.trace.append({'event':'inference', 'phase':kind, 'status':'complete', 'output':text, 'metrics':stats})
                op.metrics = {**stats, 'wall_seconds': round(time.monotonic()-started, 3)}
            check_cancelled(op)
            if not text.strip():
                raise ValueError('The model returned no output.')
            op.result = {'text': text}
            finish(op, 'succeeded')
            if cfg.profile == 'unified':
                from studio.services.conservation import conserve_invocation
                encounter = conserve_invocation(op)
                op.result['encounter_id'] = encounter.pk
                op.save(update_fields=['result'])
                if getattr(settings,'MEMORY_AUTO_DISPATCH',True):
                    dispatch()
            else:
                ConservedEncounter.objects.get_or_create(persona=persona, source_key=f'operation:{op.pk}:proposal', defaults={
                    'kind': kind, 'label': f'{kind.replace("_", " ").capitalize()}', 'output_text': text,
                    'provenance': {'operation_id':op.pk, 'model':op.model,
                                   'availability':'Exact submitted context is recorded in the operation; no automatic consolidation.'}})
            return text
        except Exception as exc:
            op.result = {'partial_text': text}
            finish(op, 'cancelled' if isinstance(exc, Cancelled) else 'failed', str(exc))
            conserve_incomplete_invocation(op)
            raise


def input_budget(cfg, output_tokens):
    available = settings.OLLAMA_NUM_CTX - output_tokens - 1024
    if available < 1024:
        raise ValueError('The configured context window leaves insufficient input room after output and template reserves. Reduce the output budget or increase POSTHUMOUS_NUM_CTX.')
    return min(cfg.context_chars, available)
