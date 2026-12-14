"""Intellectual history and finite memory scheduling for every Studio persona."""
import json

from django.contrib import messages
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.cache import never_cache
from studio.phase_two_views import owner_only

from studio.models import MemoryOperation, Persona
from studio.services import conservation, experimental_forks, memory_engine, recollection


@require_GET
@never_cache
@owner_only
def workspace(request, slug):
    persona = get_object_or_404(Persona, slug=slug)
    cfg = conservation.configuration(persona)
    mode = ('introspective' if cfg.introspection_enabled and cfg.consolidation == 'conservator'
            else cfg.consolidation)
    encounters = persona.encounters.all()
    if request.GET.get('encounter'):
        address=request.GET['encounter']
        encounters=encounters.filter(pk=address) if address.isdigit() else encounters.none()
    query = request.GET.get('q', '')[:200]
    if query:
        from django.db.models import Q
        encounters = encounters.filter(Q(input_text__icontains=query) | Q(output_text__icontains=query) | Q(label__icontains=query))
    cards = Paginator(persona.persona_cards.order_by('-version'), 15).get_page(request.GET.get('cards'))
    comparison = None
    if request.GET.get('left') and request.GET.get('right'):
        try:
            comparison = recollection.invoke(persona, 'compare', request.GET.dict())
        except Exception as exc:
            comparison = {'error': str(exc)}
    operations = persona.memory_operations.order_by('-id')
    if request.GET.get('pending') == '1':
        operations = operations.filter(status__in=['queued','running','deferred'])
    recollections = [{'operation_id':op.pk, **event} for op in persona.memory_operations.order_by('-id')[:100]
                    for event in op.trace if event.get('event') == 'tool'][-20:]
    return render(request, 'studio/intellectual_history.html', {
        'persona': persona, 'config': cfg, 'mode': mode,
        'record_page_chars':memory_engine.config_snapshot(persona)['record_page_chars'],
        'is_experimental':conservation.is_experimental(persona),
        'historical_modes':cfg.profile == 'experimental',
        'pending_count':persona.memory_operations.filter(status__in=['queued','running','deferred']).count(),
        'encounters': Paginator(encounters, 15).get_page(request.GET.get('encounters')),
        'cards': cards, 'query': query, 'comparison': comparison,
        'operations': Paginator(operations, 20).get_page(request.GET.get('operations')),
        'recollections':recollections,
        'ollama_up': memory_engine.ollama.is_running(), 'model': memory_engine.model_name(),
    })


@require_POST
@owner_only
def configure(request, slug):
    persona = get_object_or_404(Persona, slug=slug)
    try:
        budgets = {key:request.POST[key] for key in ('context_chars','output_tokens','max_tool_calls') if key in request.POST}
        if conservation.configuration(persona).profile == 'experimental':
            conservation.configure(persona, request.POST.get('mode'), **budgets)
        else:
            if request.POST.get('mode'):
                raise ValueError('Production uses unified memory. Historical modes belong to experimental instances.')
            conservation.configure_production(persona, **budgets)
        messages.success(request, 'Memory limits saved. Existing queued operations retain their recorded settings.')
    except (ValueError, TypeError) as exc:
        messages.error(request, str(exc))
    return redirect('experimental_memory', slug=persona.slug)


@require_POST
@owner_only
def fork(request, slug):
    persona = get_object_or_404(Persona, slug=slug)
    try:
        clone = experimental_forks.fork(persona, request.POST.get('name', ''), request.POST.get('mode', 'passive'))
        return redirect('experimental_memory', slug=clone.slug)
    except (ValueError, IntegrityError, RuntimeError) as exc:
        messages.error(request, str(exc))
        return redirect('experimental_memory', slug=persona.slug)


@require_GET
@never_cache
@owner_only
def history(request, slug):
    persona = get_object_or_404(Persona, slug=slug)
    try:
        result = recollection.invoke(persona, request.GET.get('tool', 'search'), request.GET.dict())
        return JsonResponse(result)
    except Exception as exc:
        return JsonResponse({'error': str(exc)}, status=400)


@require_POST
@owner_only
def introspect(request, slug):
    persona = get_object_or_404(Persona, slug=slug)
    if not conservation.configuration(persona).introspection_enabled:
        return JsonResponse({'error': 'Enable introspection for this instance first.'}, status=400)
    op = memory_engine.operation(persona, 'introspect',
        question=request.POST.get('question', '')[:2000], publish=request.POST.get('publish') == 'on')
    return JsonResponse({'id': op.pk, 'status': op.status})


@require_GET
@never_cache
@owner_only
def operation_detail(request, slug, pk):
    persona = get_object_or_404(Persona, slug=slug)
    op = get_object_or_404(MemoryOperation, persona=persona, pk=pk)
    data = {key: getattr(op, key) for key in
        ('id', 'kind', 'status', 'mode', 'model', 'parent_id', 'encounter_id', 'parameters', 'context',
         'trace', 'result', 'metrics', 'error', 'cancel_requested', 'created_at', 'started_at', 'finished_at')}
    data['source_encounter_ids'] = list(op.sources.values_list('pk',flat=True))
    return JsonResponse(data)


@require_POST
@owner_only
def operation_action(request, slug, pk, action):
    persona = get_object_or_404(Persona, slug=slug)
    op = get_object_or_404(MemoryOperation, persona=persona, pk=pk)
    try:
        if action == 'cancel':
            memory_engine.cancel(op)
        elif action == 'defer':
            memory_engine.defer(op)
        elif action == 'run':
            if op.kind not in ('consolidate', 'introspect'):
                raise ValueError('This invocation is controlled by its conversation or writing request.')
            memory_engine.use_current_model(op)
            memory_engine.process_operation(op,human=True)
        elif action in {'retry','resume'}:
            memory_engine.retry(op)
        elif action == 'recover':
            memory_engine.recover(op)
        else:
            raise ValueError('Unknown operation action.')
        op.refresh_from_db()
        return JsonResponse({'id': op.pk, 'status': op.status, 'error': op.error})
    except Exception as exc:
        return JsonResponse({'error': str(exc)}, status=400)


@require_POST
@owner_only
def queue_pending(request, slug):
    persona = get_object_or_404(Persona, slug=slug)
    try:
        op = memory_engine.queue_pending(persona, limit=4)
        return JsonResponse({'id':op.pk if op else None, 'status':op.status if op else 'nothing_pending'})
    except (ValueError,RuntimeError) as exc:
        return JsonResponse({'error':str(exc)},status=400)
