"""Owner controls and browsable correspondence. GET never invokes a model."""
from functools import wraps
import uuid
from zoneinfo import ZoneInfo,ZoneInfoNotFoundError
from django import forms
from django.contrib import messages
from django.core.paginator import Paginator
from django.db.models import Q
from django.http import JsonResponse,HttpResponseForbidden
from django.shortcuts import render,redirect,get_object_or_404
from django.views.decorators.http import require_GET,require_POST
from django.views.decorators.cache import never_cache
from django.urls import reverse
from urllib.parse import urlencode
from studio.models import (GovernorConfig,ComputeAllowance,InferenceRequest,MemoryOperation,StudioActivity,
    AgoraThread,AgoraPost,AgoraInvitation,AgoraParticipant,Persona)
from studio.services import governor,agora,conservation,memory_engine,agora_sessions
from studio.models import AgoraSession
from studio.services.coordination import ResourceBusy


def owner_only(fn):
    @wraps(fn)
    def call(request,*args,**kwargs):
        if request.META.get('REMOTE_ADDR') not in ['127.0.0.1','::1'] and not (request.user.is_authenticated and request.user.is_staff):
            return HttpResponseForbidden('Owner controls require loopback access or an authenticated staff session.')
        return fn(request,*args,**kwargs)
    return call


class GovernorForm(forms.ModelForm):
    weekdays=forms.TypedMultipleChoiceField(choices=list(enumerate(['Monday','Tuesday','Wednesday','Thursday','Friday','Saturday','Sunday'])),coerce=int,widget=forms.CheckboxSelectMultiple)
    class Meta:
        model=GovernorConfig
        exclude=['id','worker_enabled','autonomous_enabled','agora_enabled','activities_enabled','updated_at']
        widgets={'window_start':forms.TimeInput(attrs={'type':'time'}),'window_end':forms.TimeInput(attrs={'type':'time'})}
    def clean(self):
        data=super().clean()
        try:ZoneInfo(data.get('timezone',''))
        except (ZoneInfoNotFoundError,ValueError,TypeError):self.add_error('timezone','Choose an IANA timezone, such as America/New_York.')
        if data.get('max_concurrent')!=1:self.add_error('max_concurrent','This local transport supports one concurrent Studio request.')
        for prefix in ['gpu','cpu']:
            if data.get(prefix+'_resume_c',0)>=data.get(prefix+'_pause_c',0):self.add_error(prefix+'_resume_c','Resume must be below pause.')
            if not 20<=data.get(prefix+'_pause_c',0)<=100:self.add_error(prefix+'_pause_c','Choose a policy threshold between 20 and 100°C.')
        bounds={'cooldown_seconds':(0,3600),'nightly_seconds':(1,14400),'autonomous_request_seconds':(1,600),
            'cooling_after_seconds':(1,7200),'cooling_break_seconds':(1,3600),'poll_seconds':(1,60),
            'stale_seconds':(2,180),'human_wait_seconds':(1,600),'max_thread_turns':(1,4),
            'thread_yield_seconds':(30,3600),'persona_rest_seconds':(60,86400),'ambient_opportunities':(0,12),
            'competing_gpu_percent':(0,100),'competing_cpu_percent':(0,100),'max_ram_percent':(10,99),'min_free_vram_mb':(0,12288)}
        for key,(low,high) in bounds.items():
            if key in data and not low<=data[key]<=high:self.add_error(key,f'Choose {low}–{high}.')
        if data.get('stale_seconds',0)<=data.get('poll_seconds',0):self.add_error('stale_seconds','Stale age must exceed the polling interval.')
        return data


def _base():
    data=governor.status();return {'ollama_up':memory_engine.ollama.is_running(),
        'model':memory_engine.model_name(),'governor':data,
        'agora_session':AgoraSession.objects.select_related('allowance').first(),
        'agora_start_token':uuid.uuid4(),'agora_durations':agora_sessions.DURATIONS}


@require_POST
@owner_only
def agora_session_start(request):
    try:
        duration=int(request.POST.get('duration_minutes','0'))
        selection=request.POST.get('studio_activities')=='on' if 'studio_selection_present' in request.POST else None
        session=agora_sessions.start(duration,request.POST.get('request_id'),activities_enabled=selection)
        messages.success(request,'Agora window '+session.get_status_display().lower()+'. It pauses automatically at its deadline.')
    except (ValueError,agora_sessions.SessionError,ResourceBusy) as exc:
        messages.error(request,str(exc))
    return redirect('agora_live')


@require_POST
@owner_only
def agora_session_stop(request,pk):
    get_object_or_404(AgoraSession,pk=pk)
    try:
        agora_sessions.finish(pk,reason='owner_pause')
        messages.success(request,'This Agora window has ended. Its pending work and histories are preserved.')
    except (agora_sessions.SessionError,ResourceBusy) as exc:messages.error(request,str(exc))
    return redirect('agora_live')


@require_GET
@never_cache
@owner_only
def agora_session_status(request):
    latest=AgoraSession.objects.select_related('allowance').first()
    data=agora_sessions.describe(latest)
    if data:data['stop_url']=reverse('agora_session_stop',args=[latest.pk])
    return JsonResponse({'session':data})


@require_GET
@owner_only
def governor_page(request):
    data=_base();data.update(form=GovernorForm(instance=data['governor']['config']),
        pending=MemoryOperation.objects.filter(status__in=['queued','running','deferred']).order_by('id')[:30],
        requests=InferenceRequest.objects.select_related('persona','operation').order_by('-id')[:20],
        grants=ComputeAllowance.objects.order_by('-id')[:10],events=StudioActivity.objects.all()[:20])
    return render(request,'studio/governor.html',data)


@require_GET
@owner_only
def governor_status(request):
    data=governor.status(refresh=True);cfg=data['config'];s=data['state'];active=data['active']
    return JsonResponse({'mode':cfg.mode,'worker_enabled':cfg.worker_enabled,'autonomous_enabled':cfg.autonomous_enabled,
        'agora_enabled':cfg.agora_enabled,'activities_enabled':cfg.activities_enabled,'telemetry':data['telemetry'],'measured_at':s.measured_at,
        'telemetry_stale':data['telemetry_stale'],'cooldown_seconds':round(data['cooldown_seconds']),
        'cooling_seconds':round(data['cooling_seconds']),'thermal_paused':s.gpu_paused or s.cpu_paused,
        'remaining_seconds':round(data['remaining_seconds']),'next_opening':data['next_opening'],
        'window_end':data['window']['end'] if data['window'] else None,'reason':data['reason'],
        'worker_heartbeat':s.worker_heartbeat,'worker_pid':s.worker_pid,'worker_reason':s.last_reason,
        'quiescence_required':s.quiescence_required,'active':{'id':active.pk,'model':active.model,
            'operation_id':active.operation_id,'autonomous':active.autonomous,'started_at':active.started_at} if active else None})


@require_POST
@owner_only
def governor_control(request,action):
    cfg=governor.config()
    live=agora_sessions.current()
    if live and (action in ['pause','stop','gaming','scheduled'] or action=='authorize' and
                 (request.POST.get('enabled')!='yes' or request.POST.get('agora')!='yes')):
        if action=='authorize' and request.POST.get('authorization')!='yes':
            return JsonResponse({'error':'Explicit owner authorization is required.'},status=400)
        agora_sessions.finish(live.pk,reason='owner_control_'+action)
        cfg.refresh_from_db()
    if action=='save':
        form=GovernorForm(request.POST,instance=cfg)
        if not form.is_valid():
            data=_base();data['form']=form;return render(request,'studio/governor.html',data,status=400)
        form.save();governor.log('policy','Owner updated resource and schedule policy.')
    elif action=='grant':
        try:governor.manual_grant(int(request.POST.get('seconds','0')),int(request.POST.get('requests','4')),int(request.POST.get('expires_minutes','60')))
        except (ValueError,TypeError) as exc:messages.error(request,str(exc))
    elif action=='authorize':
        if request.POST.get('authorization')!='yes':return JsonResponse({'error':'Explicit owner authorization is required.'},status=400)
        cfg.autonomous_enabled=request.POST.get('enabled')=='yes';cfg.agora_enabled=request.POST.get('agora')=='yes'
        cfg.save(update_fields=['autonomous_enabled','agora_enabled','updated_at'])
        governor.log('authorization','Owner changed independent inference authorization.',enabled=cfg.autonomous_enabled,agora=cfg.agora_enabled)
    elif action=='gaming':messages.info(request,governor.gaming())
    elif action in ['pause','scheduled','manual','start','stop']:
        if action in ['start','stop']:cfg.worker_enabled=action=='start'
        else:cfg.mode={'pause':'paused'}.get(action,action)
        cfg.save(update_fields=['mode','worker_enabled','updated_at']);governor.log('control','Owner selected '+action+'.')
    else:return JsonResponse({'error':'Unknown control.'},status=400)
    return redirect('governor')


@require_GET
def agora_page(request,thread_id=None):
    agora.ensure_participants()
    tests=request.GET.get('tests')=='1'
    posts=agora.public_posts(test=tests)
    thread=get_object_or_404(AgoraThread,pk=thread_id) if thread_id else None
    if thread:
        tests=thread.is_test
        posts=AgoraPost.objects.filter(thread=thread).select_related('message__persona','operation','encounter','parent').order_by('id')
    if request.GET.get('persona'):
        if not request.GET['persona'].isdigit():return JsonResponse({'error':'Invalid persona filter.'},status=400)
        posts=posts.filter(message__persona_id=request.GET['persona'])
    if request.GET.get('questions')=='1':posts=posts.filter(kind='question')
    reply_to=None
    if thread:
        selected=AgoraPost.objects.filter(thread=thread,pk=request.GET.get('reply_to')) .first() if request.GET.get('reply_to','').isdigit() else None
        selected=selected or AgoraPost.objects.filter(thread=thread).order_by('-id').first()
        reply_to=selected.pk if selected else None
    filters=request.GET.copy();filters.pop('page',None)
    data=_base();data.update(page_filters=filters.urlencode(),reply_to=reply_to,posts=Paginator(posts,20).get_page(request.GET.get('page')),thread=thread,
        personas=conservation.production_personas(),recipients=agora.eligible_personas(),owner_personas=agora.eligible_personas(include_disabled=True),invitations=AgoraInvitation.objects.filter(post__thread__is_test=tests).select_related('recipient','post') .order_by('-id')[:20],
        unfinished=AgoraThread.objects.filter(is_test=tests).exclude(status='closed').order_by('-updated_at')[:10],
        eligibility=AgoraParticipant.objects.filter(persona__in=conservation.production_personas()).select_related('persona'),
        opportunities=MemoryOperation.objects.filter(kind='agora').select_related('persona').order_by('-id')[:15],test_feed=tests)
    return render(request,'studio/agora.html',data)


def _live_scope(request):
    posts=agora.public_posts().select_related('parent__message__persona')
    identifier=request.GET.get('thread','')
    if identifier:
        if not identifier.isdecimal() or not 0<int(identifier)<2**63:raise ValueError('Invalid thread address.')
        thread=get_object_or_404(AgoraThread,pk=int(identifier),is_test=False)
        posts=posts.filter(thread=thread)
        return posts,thread
    return posts,None


def _live_record(post):
    parent=post.parent
    return {'id':post.pk,'author':post.author.name if post.author else post.human_label or 'Owner',
        'author_url':reverse('persona_detail',args=[post.author.slug]) if post.author else None,
        'body':post.body,'kind':post.kind,'created_at':post.created_at.isoformat(),
        'thread_id':post.thread_id,'thread_url':reverse('agora_thread',args=[post.thread_id]),
        'parent_id':post.parent_id,
        'parent_author':(parent.author.name if parent.author else parent.human_label or 'Owner') if parent else None,
        'parent_url':reverse('agora_thread',args=[parent.thread_id])+f'#post-{parent.pk}' if parent else None}


def _live_state():
    # Reading publications never refreshes hardware, starts a worker or invokes a model.
    cfg=GovernorConfig.objects.filter(pk=1).first()
    from studio.models import GovernorState
    state=GovernorState.objects.filter(pk=1).first()
    authorized=bool(cfg and cfg.worker_enabled and cfg.autonomous_enabled and cfg.agora_enabled and cfg.mode in ['manual','scheduled'])
    return {'authorized':authorized,'mode':cfg.get_mode_display() if cfg else 'Paused',
        'reason':state.last_reason if state else ''}


@require_GET
@never_cache
def agora_live(request):
    try:posts,thread=_live_scope(request)
    except ValueError as exc:return JsonResponse({'error':str(exc)},status=400)
    recent=list(posts.order_by('-id')[:30]);recent.reverse()
    data=_base()
    data.update(live_posts=[_live_record(post) for post in recent],thread=thread,
        live_settings={'cursor':recent[-1].pk if recent else 0,
            'updates_url':reverse('agora_updates')+('?' + urlencode({'thread':thread.pk}) if thread else ''),
            'state':_live_state()})
    return render(request,'studio/agora_live.html',data)


@require_GET
@never_cache
def agora_updates(request):
    try:
        after=request.GET.get('after','0')
        if not after.isdecimal() or not 0<=int(after)<2**63:raise ValueError('Invalid post cursor.')
        posts,_=_live_scope(request)
        rows=list(posts.filter(pk__gt=int(after)).order_by('id')[:51])
    except ValueError as exc:return JsonResponse({'error':str(exc)},status=400)
    visible=rows[:50]
    return JsonResponse({'posts':[_live_record(post) for post in visible],
        'cursor':visible[-1].pk if visible else int(after),'has_more':len(rows)>50,'state':_live_state()})


@require_GET
@never_cache
def studio_health(request):
    return JsonResponse({'application':'posthumous-media-studio'})


@require_POST
@owner_only
def agora_publish(request):
    try:
        parent=get_object_or_404(AgoraPost,pk=request.POST['parent']) if request.POST.get('parent') else None
        if parent and parent.thread.is_test:raise ValueError('Smoke records are retained for inspection only in this interface.')
        post=agora.publish_human(request.POST.get('body',''),parent=parent,recipient_ids=request.POST.getlist('recipients'),label='Owner',kind=request.POST.get('kind','question'))
        return redirect('agora_thread',thread_id=post.thread_id)
    except ValueError as exc:messages.error(request,str(exc));return redirect('agora')


@require_POST
@owner_only
def agora_offer(request):
    try:
        persona=get_object_or_404(agora.eligible_personas(include_disabled=True),pk=request.POST.get('persona'))
        post=get_object_or_404(AgoraPost,pk=request.POST['post']) if request.POST.get('post') else None
        op=agora.opportunity(persona,trigger=post,autonomous=False,owner_request=request.POST.get('owner_request',''))
        return redirect('agora_operation',pk=op.pk)
    except ValueError as exc:messages.error(request,str(exc));return redirect('agora')


@require_POST
@owner_only
def eligibility(request,pk):
    persona=get_object_or_404(conservation.production_personas(),pk=pk)
    row,_=AgoraParticipant.objects.get_or_create(persona=persona);row.enabled=request.POST.get('enabled')=='yes';row.save(update_fields=['enabled'])
    governor.log('eligibility','Owner changed autonomous participation eligibility.',persona_id=pk,enabled=row.enabled)
    return redirect('agora')


@require_GET
@owner_only
def agora_operation(request,pk):
    op=get_object_or_404(MemoryOperation,pk=pk,kind='agora');data=_base();data['operation']=op
    return render(request,'studio/agora_operation.html',data)


@require_POST
@owner_only
def agora_action(request,pk,action):
    op=get_object_or_404(MemoryOperation,pk=pk,kind='agora')
    try:
        if action=='run':
            memory_engine.use_current_model(op)
            governor.signal_human_priority();agora.process(op,human=True)
        elif action=='cancel':memory_engine.cancel(op)
        elif action=='resume':agora.resume(op)
        else:raise ValueError('Unknown action.')
    except (ValueError,RuntimeError) as exc:return JsonResponse({'error':str(exc)},status=400)
    op.refresh_from_db();return JsonResponse({'id':op.pk,'status':op.status,'result':op.result,'error':op.error})


@require_GET
@owner_only
def activity(request):
    data=_base();data['events']=Paginator(StudioActivity.objects.select_related('persona','operation'),40).get_page(request.GET.get('page'))
    return render(request,'studio/activity.html',data)


@require_POST
@owner_only
def thread_state(request,thread_id):
    thread=get_object_or_404(AgoraThread,pk=thread_id,is_test=False)
    value=request.POST.get('status')
    if value not in ['open','unfinished','closed']:return JsonResponse({'error':'Unknown thread state.'},status=400)
    thread.status=value;thread.save(update_fields=['status','updated_at'])
    governor.log('thread_state','Owner marked a conversation '+value+'.',thread_id=thread.pk)
    return redirect('agora_thread',thread_id=thread.pk)
