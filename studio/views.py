import json

from django.conf import settings
from django.db.models import Count, Q
from django.http import JsonResponse, StreamingHttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.views.decorators.cache import never_cache
from studio.phase_two_views import owner_only

from studio.models import (
    AncientSource,
    AncientText,
    AncientTextRevision,
    AppSetting,
    ChatMessage,
    ContinuityCard,
    Conversation,
    CorpusDocument,
    Generation,
    NewsFeed,
    Persona,
    Series,
)
from studio.services import (
    ancient_library,
    conservation,
    memory_engine,
    continuity,
    deadtalk,
    evolution,
    generation as gen_service,
    gutenberg,
    importers,
    living,
    memory,
    ollama,
    persona_builder,
    research,
    rss,
    seance as seance_service,
    series as series_service,
    deadcast as deadcast_service,
    web_research,
)


def active_model():
    setting = AppSetting.objects.filter(key='model').first()
    if setting and setting.value.strip():
        return setting.value.strip()
    return settings.DEFAULT_MODEL


def personas_with_counts(experiments=False):
    qs = Persona.objects.exclude(pk__in=conservation.production_personas()) if experiments else conservation.production_personas()
    personas = list(qs)
    for p in personas:
        p.doc_count = p.documents.count()
        p.words = sum(d.word_count for d in p.documents.all())
    return personas


# ---------------------------------------------------------------- pages


def home(request):
    from studio.models import AgoraPost,AgoraInvitation
    context = {
        'agora_preview':AgoraPost.objects.filter(thread__is_test=False).select_related('message__persona','thread')[:4],
        'agora_pending_invitations':AgoraInvitation.objects.filter(status='pending',post__thread__is_test=False).count(),
        'personas': personas_with_counts(experiments=request.GET.get('experiments') == '1'),
        'experiments':request.GET.get('experiments') == '1',
        'ollama_up': ollama.is_running(),
        'model': active_model(),
    }
    return render(request, 'studio/home.html', context)


@never_cache
@owner_only
def persona_detail(request, slug):
    persona = get_object_or_404(Persona, slug=slug)
    generations = persona.generations.all()[:20]
    series = persona.series.all()
    context = {
        'persona': persona,
        'is_experimental':conservation.is_experimental(persona),
        'documents': persona.documents.all(),
        'generations': generations,
        'series': series,
        'diary': series.filter(status=Series.STATUS_ACTIVE).first(),
        'memory_card': evolution.latest(persona),
        'memory_cards': persona.persona_cards.order_by('-version')[:10],
        'corpus_profile': research.corpus_profile(persona),
        'ollama_up': ollama.is_running(),
        'model': active_model(),
    }
    return render(request, 'studio/persona_detail.html', context)


def persona_create(request):
    if request.method == 'POST':
        name = request.POST.get('name', '').strip()
        if not name:
            return render(request, 'studio/persona_create.html', {'error': 'A name is required.'})
        from django.utils.text import slugify

        persona, created = Persona.objects.get_or_create(
            slug=slugify(name),
            defaults={
                'name': name,
                'epithet': request.POST.get('epithet', '').strip(),
                'era': request.POST.get('era', '').strip(),
                'blurb': request.POST.get('blurb', '').strip(),
            },
        )
        if not created:
            return render(
                request,
                'studio/persona_create.html',
                {'error': f'A persona named {persona.name!r} already exists.'},
            )
        living.awaken(persona)
        errors = []
        sep_slugs = [s.strip() for s in request.POST.get('sep_slugs', '').split(',') if s.strip()]
        for slug in sep_slugs[:4]:
            try:
                importers.import_sep(persona, slug)
            except Exception as exc:
                errors.append(f'SEP {slug}: {exc}')
        paste_title = request.POST.get('paste_title', '').strip()
        paste_text = request.POST.get('paste_text', '').strip()
        if paste_title and paste_text:
            importers.add_pasted(persona, paste_title, paste_text)
        if errors:
            return render(
                request,
                'studio/persona_create.html',
                {'error': '; '.join(errors), 'persona': persona},
            )
        return redirect('persona_detail', slug=persona.slug)
    return render(request, 'studio/persona_create.html')


def deadcast_page(request):
    feeds = NewsFeed.objects.filter(active=True)
    personas = [p for p in personas_with_counts() if p.is_summonable]
    anam = next((p for p in personas if p.slug == 'anam'), None)
    context = {
        'personas': personas,
        'feeds': feeds,
        'default_host_id': anam.pk if anam else (personas[0].pk if personas else None),
        'ollama_up': ollama.is_running(),
        'model': active_model(),
    }
    return render(request, 'studio/deadcast.html', context)


def deadtalks_page(request):
    context = {
        'personas': [p for p in personas_with_counts() if p.is_summonable],
        'talks': Generation.objects.filter(kind=Generation.KIND_DEADTALK)[:15],
        'ollama_up': ollama.is_running(),
        'model': active_model(),
    }
    return render(request, 'studio/deadtalks.html', context)


def diary_index(request):
    for persona in conservation.production_personas():
        living.awaken(persona)
    series_list = Series.objects.select_related('persona').filter(persona__in=conservation.production_personas())
    for s in series_list:
        s.entry_count = s.entries.count()
        s.latest = s.entries.first()
    context = {
        'series_list': series_list,
        'ollama_up': ollama.is_running(),
        'model': active_model(),
    }
    return render(request, 'studio/diary_index.html', context)


def seance_page(request):
    conversations = Conversation.objects.filter(channel='seance').select_related('persona').prefetch_related('participants')
    for conv in conversations:
        conv.msg_count = conv.messages.count()
    context = {
        'conversations': conversations,
        'personas': [p for p in personas_with_counts() if p.is_summonable],
        'ollama_up': ollama.is_running(),
        'model': active_model(),
    }
    return render(request, 'studio/seance_index.html', context)


@never_cache
@owner_only
def seance_room(request, pk):
    conversation = get_object_or_404(
        Conversation.objects.filter(channel='seance').select_related('persona').prefetch_related('participants'), pk=pk
    )
    participants = conversation.participant_list()
    context = {
        'conversation': conversation,
        'persona': conversation.persona,
        'participants': participants,
        'messages': conversation.messages.select_related('persona'),
        'ollama_up': ollama.is_running(),
        'model': active_model(),
    }
    return render(request, 'studio/seance_room.html', context)


def seance_with_persona(request, slug):
    persona = get_object_or_404(Persona, slug=slug)
    conversation = (
        persona.group_conversations.annotate(participant_count=Count('participants'))
        .filter(participant_count=1,channel='seance')
        .order_by('-updated_at')
        .first()
    )
    if conversation is None:
        conversation = persona.conversations.filter(channel='seance').order_by('-updated_at').first()
    if conversation is None:
        conversation = Conversation.objects.create(persona=persona)
        conversation.participants.add(persona)
    return redirect('seance_room', pk=conversation.pk)


def ancient_library_page(request):
    query = request.GET.get('q', '').strip()
    tradition = request.GET.get('tradition', '').strip()
    works = AncientText.objects.select_related('source').prefetch_related(
        'linked_personas', 'revisions'
    )
    if query:
        works = works.filter(
            Q(title__icontains=query)
            | Q(external_id__icontains=query)
            | Q(language__icontains=query)
            | Q(period__icontains=query)
            | Q(genre__icontains=query)
            | Q(tradition__icontains=query)
            | Q(provenance__icontains=query)
            | Q(attribution_note__icontains=query)
            | Q(revisions__translation__icontains=query)
            | Q(revisions__transliteration__icontains=query)
        ).distinct()
    if tradition:
        works = works.filter(tradition=tradition)
    pending = AncientTextRevision.objects.filter(
        status=AncientTextRevision.STATUS_PENDING
    ).select_related('work', 'work__source')
    context = {
        'sources': AncientSource.objects.annotate(text_count=Count('texts')),
        'works': works[:100],
        'pending': pending[:100],
        'pending_count': pending.count(),
        'work_count': AncientText.objects.count(),
        'approved_count': AncientTextRevision.objects.filter(
            status=AncientTextRevision.STATUS_APPROVED
        ).count(),
        'personas': Persona.objects.filter(status=Persona.STATUS_READY),
        'source_kinds': AncientSource.KIND_CHOICES,
        'record_types': AncientText.RECORD_CHOICES,
        'traditions': AncientText.objects.exclude(tradition='')
        .order_by('tradition')
        .values_list('tradition', flat=True)
        .distinct(),
        'query': query,
        'selected_tradition': tradition,
        'ollama_up': ollama.is_running(),
        'model': active_model(),
    }
    return render(request, 'studio/ancient_library.html', context)


@require_POST
def ancient_text_add(request):
    source = get_object_or_404(AncientSource, pk=request.POST.get('source_id'))
    persona_ids = request.POST.getlist('persona_ids')
    personas = Persona.objects.filter(pk__in=persona_ids)
    try:
        ancient_library.ingest_revision(
            source=source,
            external_id=request.POST.get('external_id', ''),
            title=request.POST.get('title', ''),
            record_type=request.POST.get('record_type', AncientText.RECORD_WORK),
            tradition=request.POST.get('tradition', ''),
            language=request.POST.get('language', ''),
            period=request.POST.get('period', ''),
            genre=request.POST.get('genre', ''),
            provenance=request.POST.get('provenance', ''),
            attribution_note=request.POST.get('attribution_note', ''),
            source_url=request.POST.get('source_url', ''),
            rights_note=request.POST.get('rights_note', ''),
            transliteration=request.POST.get('transliteration', ''),
            translation=request.POST.get('translation', ''),
            edition_text=request.POST.get('edition_text', ''),
            editor=request.POST.get('editor', ''),
            edition_note=request.POST.get('edition_note', ''),
            source_date=request.POST.get('source_date', ''),
            personas=personas,
        )
    except ValueError as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    return redirect('ancient_library')


@require_POST
def ancient_source_add(request):
    from django.utils.text import slugify

    name = request.POST.get('name', '').strip()
    if not name:
        return JsonResponse({'error': 'A source name is required.'}, status=400)
    kind = request.POST.get('kind', AncientSource.KIND_MANUAL)
    if kind not in {choice[0] for choice in AncientSource.KIND_CHOICES}:
        kind = AncientSource.KIND_MANUAL
    AncientSource.objects.get_or_create(
        slug=slugify(name),
        defaults={
            'name': name,
            'kind': kind,
            'homepage_url': request.POST.get('homepage_url', '').strip(),
            'watch_url': request.POST.get('watch_url', '').strip(),
            'license_note': request.POST.get('license_note', '').strip(),
        },
    )
    return redirect('ancient_library')


@require_POST
def ancient_revision_review(request, pk):
    revision = get_object_or_404(AncientTextRevision, pk=pk)
    try:
        ancient_library.review_revision(revision, request.POST.get('status', ''))
    except ValueError as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    return redirect('ancient_library')


@require_POST
def ancient_source_check(request, pk):
    source = get_object_or_404(AncientSource, pk=pk)
    try:
        ancient_library.check_source(source)
    except Exception:
        # The error is persisted on the source and shown in the archive UI.
        pass
    return redirect('ancient_library')


@require_POST
def ancient_sources_check_all(request):
    ancient_library.check_all_sources()
    return redirect('ancient_library')


def diary_detail(request, series_slug):
    series = get_object_or_404(Series, slug=series_slug)
    entries = series.entries.all()
    card = continuity.latest_card(series)
    cards = series.continuity_cards.order_by('-version')[:10]
    context = {
        'series': series,
        'entries': entries,
        'card': card,
        'cards': cards,
        'feeds': NewsFeed.objects.filter(active=True),
        'ollama_up': ollama.is_running(),
        'model': active_model(),
    }
    return render(request, 'studio/diary_detail.html', context)


def settings_page(request):
    feeds = NewsFeed.objects.all()
    context = {
        'feeds': feeds,
        'model': active_model(),
        'default_model': settings.DEFAULT_MODEL,
        'models': ollama.list_models() if ollama.is_running() else [],
        'ollama_up': ollama.is_running(),
    }
    return render(request, 'studio/settings.html', context)


@require_POST
def settings_save(request):
    model = request.POST.get('model', '').strip()
    if model:
        AppSetting.objects.update_or_create(key='model', defaults={'value': model})
    feed_title = request.POST.get('feed_title', '').strip()
    feed_url = request.POST.get('feed_url', '').strip()
    if feed_title and feed_url:
        NewsFeed.objects.create(title=feed_title, url=feed_url)
    return redirect('settings')


@require_POST
def feed_toggle(request, pk):
    feed = get_object_or_404(NewsFeed, pk=pk)
    feed.active = not feed.active
    feed.save()
    return redirect('settings')


@require_POST
def feed_delete(request, pk):
    NewsFeed.objects.filter(pk=pk).delete()
    return redirect('settings')


# ---------------------------------------------------------------- sse helper


def _sse(generator):
    def events():
        try:
            for event, data in generator:
                if isinstance(data, (dict, list)):
                    data = json.dumps(data)
                payload = ''.join(f'data: {line}\n' for line in str(data).split('\n'))
                yield f'event: {event}\n{payload}\n'
        finally:
            if hasattr(generator, 'close'):
                generator.close()

    response = StreamingHttpResponse(events(), content_type='text/event-stream')
    response['Cache-Control'] = 'no-cache'
    response['X-Accel-Buffering'] = 'no'
    return response


def _post_json(request):
    return json.loads(request.body or '{}')


# ---------------------------------------------------------------- persona api


@csrf_exempt
@require_POST
def api_build_card(request, pk):
    persona = get_object_or_404(Persona, pk=pk)
    model = active_model()

    def run():
        try:
            yield 'phase', f'Distilling {persona.name} from the corpus…'
            parts = []
            for delta in persona_builder.stream_card(persona, model=model):
                parts.append(delta)
                yield 'delta', delta
            card = ''.join(parts).strip()
            persona.persona_card = card
            persona.status = Persona.STATUS_READY
            persona.save()
            living.awaken(persona)
            yield 'done', {'message': 'Persona card built.', 'ready': True}
        except Exception as exc:
            yield 'error', str(exc)

    return _sse(run())


@csrf_exempt
@require_POST
def api_import_sep(request, pk):
    persona = get_object_or_404(Persona, pk=pk)
    slug = _post_json(request).get('slug', '').strip()
    if not slug:
        return JsonResponse({'error': 'No SEP slug provided.'}, status=400)
    try:
        doc = importers.import_sep(persona, slug)
    except Exception as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    return JsonResponse({'id': doc.pk, 'title': doc.title, 'words': doc.word_count})


@csrf_exempt
@require_POST
def api_import_gutenberg(request, pk):
    persona = get_object_or_404(Persona, pk=pk)
    data = _post_json(request)
    gid = data.get('gutenberg_id')
    if not gid:
        return JsonResponse({'error': 'No Gutenberg id provided.'}, status=400)
    try:
        doc = importers.import_gutenberg(
            persona,
            gid,
            title=data.get('title'),
            source_role=data.get('source_role', CorpusDocument.ROLE_UNCERTAIN),
        )
    except Exception as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    return JsonResponse({'id': doc.pk, 'title': doc.title, 'words': doc.word_count})


@csrf_exempt
@require_POST
def api_paste(request, pk):
    persona = get_object_or_404(Persona, pk=pk)
    data = _post_json(request)
    title = data.get('title', '').strip()
    text = data.get('text', '').strip()
    if not title or not text:
        return JsonResponse({'error': 'Both a title and text are required.'}, status=400)
    doc = importers.add_pasted(
        persona,
        title,
        text,
        source_role=data.get('source_role', CorpusDocument.ROLE_UNCERTAIN),
    )
    return JsonResponse({'id': doc.pk, 'title': doc.title, 'words': doc.word_count})


@csrf_exempt
@require_POST
def api_import_url(request, pk):
    persona = get_object_or_404(Persona, pk=pk)
    data = _post_json(request)
    url = data.get('url', '').strip()
    if not url:
        return JsonResponse({'error': 'No URL provided.'}, status=400)
    try:
        doc = importers.add_url(
            persona,
            url,
            source_role=data.get('source_role', CorpusDocument.ROLE_UNCERTAIN),
        )
    except Exception as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    return JsonResponse({'id': doc.pk, 'title': doc.title, 'words': doc.word_count})


@csrf_exempt
@require_POST
def api_persona_research(request, pk):
    persona = get_object_or_404(Persona, pk=pk)
    query = _post_json(request).get('query', '').strip()
    candidates, errors = research.discover(persona, query=query)
    return JsonResponse(
        {
            'candidates': candidates,
            'errors': errors,
            'profile': research.corpus_profile(persona),
        }
    )


@csrf_exempt
@require_POST
def api_import_archive(request, pk):
    persona = get_object_or_404(Persona, pk=pk)
    data = _post_json(request)
    identifier = str(data.get('archive_id', '')).strip()
    if not identifier:
        return JsonResponse({'error': 'No Internet Archive identifier provided.'}, status=400)
    try:
        doc = importers.import_archive(
            persona,
            identifier,
            source_role=data.get('source_role', CorpusDocument.ROLE_UNCERTAIN),
        )
    except Exception as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    return JsonResponse({'id': doc.pk, 'title': doc.title, 'words': doc.word_count})


@csrf_exempt
@require_POST
def api_import_wikisource(request, pk):
    persona = get_object_or_404(Persona, pk=pk)
    data = _post_json(request)
    title = str(data.get('page_title', '')).strip()
    if not title:
        return JsonResponse({'error': 'No Wikisource page title provided.'}, status=400)
    try:
        doc = importers.import_wikisource(
            persona,
            title,
            source_role=data.get('source_role', CorpusDocument.ROLE_UNCERTAIN),
        )
    except Exception as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    return JsonResponse({'id': doc.pk, 'title': doc.title, 'words': doc.word_count})


@csrf_exempt
@require_POST
def api_document_role(request, pk):
    persona = get_object_or_404(Persona, pk=pk)
    data = _post_json(request)
    document = get_object_or_404(CorpusDocument, pk=data.get('document_id'), persona=persona)
    role = data.get('source_role')
    valid = {choice[0] for choice in CorpusDocument.ROLE_CHOICES}
    if role not in valid:
        return JsonResponse({'error': 'Invalid source role.'}, status=400)
    document.source_role = role
    document.save(update_fields=['source_role'])
    return JsonResponse({'ok': True, 'role': role})


@csrf_exempt
@require_POST
def api_delete_document(request, pk):
    doc = get_object_or_404(CorpusDocument, pk=pk)
    persona = doc.persona
    doc.delete()
    return JsonResponse({'ok': True, 'persona': persona.slug})


@csrf_exempt
@require_POST
def api_gutenberg_search(request):
    query = _post_json(request).get('query', '').strip()
    if not query:
        return JsonResponse({'error': 'Empty query.'}, status=400)
    try:
        books = gutenberg.search(query)
    except Exception as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    return JsonResponse({'books': books})


# ---------------------------------------------------------------- news api


@csrf_exempt
@require_POST
def api_news_refresh(request):
    feeds = NewsFeed.objects.filter(active=True)
    if not feeds.exists():
        return JsonResponse({'error': 'No active news feeds configured.'}, status=400)
    headlines, errors = rss.refresh(feeds)
    return JsonResponse({'headlines': headlines, 'errors': errors})


# ---------------------------------------------------------------- deadcast api


@csrf_exempt
@require_POST
def api_deadcast_topic(request):
    data = _post_json(request)
    host = get_object_or_404(
        Persona, pk=data.get('host_id'), status=Persona.STATUS_READY
    )
    headlines = [str(item).strip() for item in data.get('headlines', []) if str(item).strip()]
    try:
        text = memory_engine.persona_chat(
            host, deadcast_service.topic_messages(host, headlines), kind='deadcast_topic',
            model=active_model(),
            options={'num_predict': 180, 'temperature': 0.85},
        )
        topic = deadcast_service.clean_topic(text)
        if not topic:
            raise ValueError(f'{host.name} did not return a usable topic.')
        return JsonResponse({'topic': topic, 'host': host.name})
    except Exception as exc:
        return JsonResponse({'error': str(exc)}, status=400)


@csrf_exempt
@require_POST
def api_deadcast_run(request):
    data = _post_json(request)
    topic = (data.get('topic') or '').strip()
    headline = (data.get('headline') or '').strip()
    if not topic:
        topic = headline
        headline = ''
    discussion_prompt = topic
    if headline:
        discussion_prompt += f'\n\nCurrent headline offered as context:\n{headline}'
    persona_ids = data.get('persona_ids', [])
    host_id = data.get('host_id')
    guest_token_budget = max(1000, min(int(data.get('guest_token_budget', 6000)), 24000))
    research_enabled = _as_bool(data.get('research_web', False))
    if not topic:
        return JsonResponse({'error': 'Choose a headline or topic first.'}, status=400)
    personas = list(Persona.objects.filter(pk__in=persona_ids, status=Persona.STATUS_READY))
    if not personas:
        return JsonResponse({'error': 'Select at least one summonable guest.'}, status=400)
    host = Persona.objects.filter(pk=host_id, status=Persona.STATUS_READY).first()
    if not host:
        host = Persona.objects.filter(slug='anam', status=Persona.STATUS_READY).first()
    if not host:
        return JsonResponse({'error': 'Choose a summonable host.'}, status=400)
    personas = [persona for persona in personas if persona.pk != host.pk]
    if not personas:
        return JsonResponse({'error': 'Select at least one guest other than the host.'}, status=400)
    if len(personas)>5:
        return JsonResponse({'error': 'A Deadcast needs 2–6 participants including the host; choose at most five guests.'}, status=400)
    model = active_model()
    names = [p.name for p in personas]
    by_name = {p.name: p for p in personas}
    host_name = host.name
    turns = {name: 0 for name in names}
    spoken_tokens = {name: 0 for name in names}
    appearance_operations = []

    def eligible_speakers():
        return deadcast_service.eligible_by_airtime(names, turns, spoken_tokens)

    def host_turn(transcript, phase, table_state='', research_block=''):
        eligible = eligible_speakers()
        messages = deadcast_service.host_messages(
            host,
            discussion_prompt,
            transcript,
            names,
            eligible,
            phase,
            table_state,
            research_block,
        )
        parts = []
        for delta in memory_engine.persona_stream(host, messages, model=model, kind='deadcast_host',
                                                 operation_ids=appearance_operations):
            parts.append(delta)
        text = ''.join(parts)
        spoken = deadcast_service.strip_controls(text)
        if not deadcast_service.has_spoken_words(spoken):raise RuntimeError('The host returned no publishable words. No empty turn was counted.')
        speakers = deadcast_service.parse_next(text, eligible)
        next_state = deadcast_service.parse_state(text, table_state)
        if spoken:
            yield 'delta', spoken
        yield 'result', (speakers, next_state)

    def fallback_speaker():
        order = sorted(
            eligible_speakers(), key=lambda name: (spoken_tokens[name], turns[name], names.index(name))
        )
        return [order[0]] if order else []

    def run():
        transcript_parts = []
        try:
            guest_research = {}
            host_research = ''
            if research_enabled:
                for persona in personas:
                    yield 'phase', f'{persona.name} researches the topic…'
                    guest_research[persona.name] = web_research.research_context(
                        discussion_prompt, [persona.name]
                    )
                yield 'phase', f'{host.name} prepares the episode…'
                host_research = web_research.research_context(
                    discussion_prompt, [host.name]
                )
            yield 'phase', f'{host_name} opens the microphones…'
            opening_label = (
                '# The Deadcast\n\n'
                + f'**Episode question:** {topic}\n\n'
                + deadcast_service.speaker_heading(host_name, host=True)
            )
            transcript_parts.append(opening_label)
            yield 'delta', opening_label
            opening_result = None
            table_state = ''
            for event, payload in host_turn('', 'opening', table_state, host_research):
                if event == 'delta':
                    transcript_parts.append(payload)
                    yield 'delta', payload
                else:
                    opening_result = payload
            transcript_parts.append('\n\n')

            speakers, table_state = opening_result or ([], '')
            if not speakers:
                speakers = fallback_speaker()
            guest_tokens = 0
            contribution_count = 0
            spoken_names = set()

            def unheard_guests_remain():
                return any(turns[name] == 0 for name in names)

            # The selected guests are commitments, not suggestions. The token budget is
            # an airtime target, so finish each guest's first appearance even when an
            # unexpectedly long answer crosses it.
            while (
                guest_tokens < guest_token_budget or unheard_guests_remain()
            ) and contribution_count < 48:
                eligible = set(eligible_speakers())
                speakers = [name for name in speakers if name in eligible][:2]
                if not speakers:
                    speakers = fallback_speaker()

                for name in speakers:
                    remaining = guest_token_budget - guest_tokens
                    if remaining <= 0 and turns[name] > 0:
                        break
                    if contribution_count >= 48:
                        break
                    persona = by_name[name]
                    if turns[name] > 0:
                        floor_note = 'The host has returned the microphone to you.'
                    else:
                        floor_note = 'The host has given you the microphone.'
                    yield 'phase', f'{name} comes onto the mic…'
                    speaker_label = deadcast_service.speaker_heading(name)
                    transcript_parts.append(speaker_label)
                    yield 'delta', '\n\n' + speaker_label
                    stats = {}
                    guest_parts = []
                    for delta in memory_engine.persona_stream(
                        persona, deadcast_service.guest_messages(
                            persona,
                            host_name,
                            discussion_prompt,
                            ''.join(transcript_parts),
                            names,
                            table_state,
                            floor_note,
                            guest_research.get(name, '') if turns[name] == 0 else '',
                        ),
                        model=model,
                        options={'num_predict': min(600, max(192, remaining))}, kind='deadcast_guest',
                        stats=stats,
                        operation_ids=appearance_operations,
                    ):
                        guest_parts.append(delta)
                        transcript_parts.append(delta)
                        yield 'delta', delta
                    if not deadcast_service.has_spoken_words(''.join(guest_parts)):
                        raise RuntimeError(f'{name} returned no recorded words. This is not a voluntary decline; no empty turn was counted.')
                    turns[name] += 1
                    contribution_count += 1
                    spoken_names.add(name)
                    used = int(stats.get('eval_count') or 0)
                    if used <= 0:
                        used = max(1, len(''.join(guest_parts).split()) * 4 // 3)
                    spoken_tokens[name] += used
                    guest_tokens += used
                    transcript_parts.append('\n\n')

                if (
                    guest_tokens >= guest_token_budget and not unheard_guests_remain()
                ) or contribution_count >= 48:
                    break
                yield 'phase', f'{host_name} follows the thread…'
                host_label = deadcast_service.speaker_heading(host_name, host=True)
                transcript_parts.append(host_label)
                yield 'delta', '\n\n' + host_label
                result = None
                for event, payload in host_turn(
                    ''.join(transcript_parts), 'mid', table_state
                ):
                    if event == 'delta':
                        transcript_parts.append(payload)
                        yield 'delta', payload
                    else:
                        result = payload
                transcript_parts.append('\n\n')
                speakers, table_state = result or ([], table_state)

            yield 'phase', f'{host_name} records the closing…'
            host_label = deadcast_service.speaker_heading(host_name, host=True)
            transcript_parts.append(host_label)
            yield 'delta', '\n\n' + host_label
            for event, payload in host_turn(
                ''.join(transcript_parts), 'closing', table_state
            ):
                if event == 'delta':
                    transcript_parts.append(payload)
                    yield 'delta', payload
            transcript_parts.append('\n\n')

            # Host production directives were removed within each host turn.
            # Never run that filter over guests' actual published sentences.
            markdown = ''.join(transcript_parts).strip()
            guest_labels = [deadcast_service.speaker_heading(name).strip() for name in names]
            if contribution_count == 0 or not any(label in markdown for label in guest_labels):
                raise RuntimeError(
                    'The host opened The Deadcast, but no guest completed a contribution. '
                    'Nothing was saved; please try again.'
                )
            title = topic.splitlines()[0].strip()[:200] if topic else 'The Deadcast'
            participants = [by_name[name] for name in names if name in spoken_names] + [host]
            deadcast_service.validate_transcript(markdown,[p.name for p in participants])
            research_record = '\n\n'.join(
                f'RESEARCH FOR {name.upper()}\n{block}'
                for name, block in guest_research.items()
                if block
            )
            if host_research:
                research_record += (
                    ('\n\n' if research_record else '')
                    + f'RESEARCH FOR {host_name.upper()}\n{host_research}'
                )
            generation = gen_service.save_generation(
                kind=Generation.KIND_DEADCAST,
                invocation_ids=appearance_operations,
                title=title,
                personas=participants,
                markdown=markdown,
                prompt=web_research.prompt_with_research(
                    discussion_prompt, research_record
                ),
                model=model,
            )
            for persona in participants:
                own_audio = deadcast_service.participation_excerpt(markdown, persona.name,
                    participant_names=[p.name for p in participants])
                if not own_audio:
                    continue
                evolution.evolve_async(
                    persona, f'Deadcast: {title}', own_audio, model=model,
                    encounter=conservation.generation_encounter(generation, persona)
                )
            yield 'done', {
                'title': title,
                'generation_id': generation.pk,
                'file_path': generation.file_path,
                'guest_tokens': guest_tokens,
                'contributions': contribution_count,
                'airtime': spoken_tokens,
            }
        except Exception as exc:
            yield 'error', str(exc)

    return _sse(run())


# ---------------------------------------------------------------- deadtalks api


@csrf_exempt
@require_POST
def api_deadtalk_run(request):
    data = _post_json(request)
    topic = data.get('topic', '').strip()
    persona = get_object_or_404(Persona, pk=data.get('persona_id'))
    if not topic:
        return JsonResponse({'error': 'Give the talk a topic.'}, status=400)
    research_enabled = _as_bool(data.get('research_web', False))
    model = active_model()

    def run():
        parts = []
        try:
            research_block = ''
            if research_enabled:
                yield 'phase', f'{persona.name} consults the living web…'
                research_block = web_research.research_context(topic, [persona.name])
            yield 'phase', f'{persona.name} walks to the lectern…'
            appearance_operations = []
            for delta in memory_engine.persona_stream(
                persona, deadtalk.talk_messages(persona, topic, research_block), model=model, kind='talk',
                operation_ids=appearance_operations,
            ):
                parts.append(delta)
                yield 'delta', delta
            markdown = ''.join(parts).strip()
            title = _title_from_text(markdown, default=f'{persona.name} on {topic}')
            generation = gen_service.save_generation(
                kind=Generation.KIND_DEADTALK,
                invocation_ids=appearance_operations,
                title=title,
                personas=[persona],
                markdown=markdown,
                prompt=web_research.prompt_with_research(topic, research_block),
                model=model,
            )
            evolution.evolve_async(
                persona, f'DeAd Talk: {title}', markdown, model=model,
                encounter=conservation.generation_encounter(generation, persona)
            )
            yield 'done', {
                'title': title,
                'generation_id': generation.pk,
                'file_path': generation.file_path,
            }
        except Exception as exc:
            yield 'error', str(exc)

    return _sse(run())


# ---------------------------------------------------------------- seance api


@csrf_exempt
@require_POST
def api_conversation_new(request):
    data = _post_json(request)
    persona_ids = data.get('persona_ids') or [data.get('persona_id')]
    persona_ids = [int(pk) for pk in persona_ids if pk]
    by_id = {
        p.pk: p
        for p in Persona.objects.filter(pk__in=persona_ids, status=Persona.STATUS_READY)
    }
    personas = [by_id[pk] for pk in persona_ids if pk in by_id]
    if not personas:
        return JsonResponse({'error': 'Select at least one summonable persona.'}, status=400)
    conversation = Conversation.objects.create(persona=personas[0])
    conversation.participants.set(personas)
    return JsonResponse({'id': conversation.pk})


@csrf_exempt
@require_POST
def api_conversation_send(request, pk):
    conversation = get_object_or_404(
        Conversation.objects.filter(channel='seance').select_related('persona').prefetch_related('participants'), pk=pk
    )
    data = _post_json(request)
    user_text = data.get('message', '').strip()
    if not user_text:
        return JsonResponse({'error': 'Say something first.'}, status=400)
    model = active_model()
    question = ChatMessage.objects.create(
        conversation=conversation, role=ChatMessage.ROLE_USER, content=user_text, status='complete'
    )
    if not conversation.title:
        conversation.title = user_text[:80]
        conversation.save(update_fields=['title'])

    def run():
        try:
            replies = []
            participants = conversation.participant_list()
            research_block = ''
            if _as_bool(data.get('research_web', False)):
                yield 'phase', 'The circle consults the living web…'
                research_block = web_research.research_context(user_text, [p.name for p in participants])
            for persona in participants:
                parts = []
                op = memory_engine.begin_invocation(persona, 'seance', model,
                    conversation_id=conversation.pk, question_id=question.pk)
                message = ChatMessage.objects.create(conversation=conversation, persona=persona,
                    role=ChatMessage.ROLE_PERSONA, content='', status='running')
                try:
                    messages, memory_block = seance_service.turn_messages(
                        conversation, user_text, persona=persona, research_block=research_block)
                    message.memory_used = memory_block
                    yield 'speaker', {'id': persona.pk, 'name': persona.name, 'operation_id': op.pk}
                    yield 'phase', f'{persona.name} leans toward the candlelight…'
                    for delta in memory_engine.stream_invocation(op, messages):
                        parts.append(delta)
                        yield 'delta', delta
                    message.content, message.status = ''.join(parts).strip(), 'complete'
                    message.save(update_fields=['content', 'status', 'memory_used'])
                    encounter = conservation.conserve_message(message, question, op)
                    op.result.update(message_id=message.pk, encounter_id=encounter.pk)
                    op.save(update_fields=['result'])
                    replies.append({'message_id': message.pk, 'persona_id': persona.pk,
                                    'reply': message.content, 'operation_id': op.pk})
                    evolution.evolve_async(persona, f'Seance: {conversation.display_title()}',
                        message.content, model=model, encounter=encounter)
                except BaseException as exc:
                    if message.status == 'running':
                        message.content = ''.join(parts) or op.result.get('partial_text','')
                        message.status = ('cancelled' if isinstance(exc, (GeneratorExit, memory_engine.Cancelled))
                                          else 'partial' if message.content else 'failed')
                        message.save(update_fields=['content', 'status', 'memory_used'])
                        conservation.conserve_message(message, question, op)
                    if op.status == 'running':
                        memory_engine.finish(op, 'cancelled' if isinstance(exc, GeneratorExit) else 'failed', str(exc))
                    raise
            conversation.save(update_fields=['updated_at'])
            yield 'done', {'replies': replies}
        except Exception as exc:
            yield 'error', str(exc)
    return _sse(run())


# ---------------------------------------------------------------- diary api


@csrf_exempt
@require_POST
def api_series_propose(request, pk):
    series = get_object_or_404(Series, pk=pk)
    data = _post_json(request)
    headlines = data.get('headlines') or []
    model = active_model()
    try:
        proposal = series_service.propose_entry(series, headlines, model=model)
    except Exception as exc:
        return JsonResponse({'error': str(exc)}, status=400)
    return JsonResponse({'proposal': proposal})


@csrf_exempt
@require_POST
def api_series_write(request, pk):
    series = get_object_or_404(Series, pk=pk)
    data = _post_json(request)
    title = data.get('title', '').strip()
    pitch = data.get('pitch', '').strip()
    topic = data.get('topic', '').strip()
    if not pitch and not topic:
        return JsonResponse({'error': 'Approve or edit a pitch first.'}, status=400)
    model = active_model()
    def run():
        parts = []
        entry_number = None
        lease = None
        try:
            from studio.services.coordination import host_lock
            lease = host_lock(f'series-writing-{series.pk}', timeout=0)
            lease.__enter__()
            entry_number = series.next_entry_number()
            yield 'phase', f'{series.persona.name} takes up the pen (entry {entry_number})…'
            appearance_operations = []
            for delta in series_service.stream_entry(series, pitch, topic, entry_number, model=model,
                                                     operation_ids=appearance_operations):
                parts.append(delta)
                yield 'delta', delta
            markdown = ''.join(parts).strip()
            final_title = title or _title_from_text(markdown, default=f'{series.title} — Entry {entry_number}')
            generation = gen_service.save_generation(
                kind=Generation.KIND_DIARY,
                invocation_ids=appearance_operations,
                title=final_title,
                personas=[series.persona],
                markdown=markdown,
                prompt=f'{pitch} — {topic}',
                series=series,
                model=model,
                entry_number=entry_number,
            )
            evolution.evolve_async(
                series.persona, f'Diary: {final_title}', markdown, model=model,
                encounter=conservation.generation_encounter(generation, series.persona), series=series,
            )
            yield 'done', {
                'title': final_title,
                'entry_number': entry_number,
                'generation_id': generation.pk,
                'file_path': generation.file_path,
            }
        except Exception as exc:
            yield 'error', str(exc)
        finally:
            if lease is not None:
                lease.__exit__(None, None, None)

    return _sse(run())


def _title_from_text(markdown, default='Piece'):
    for line in markdown.splitlines():
        line = line.strip()
        if line.startswith('#'):
            title = line.lstrip('#').strip()
            if title:
                return title[:200]
    return default


def _as_bool(value):
    return value not in (False, 0, '0', 'false', 'False', 'off', None)
