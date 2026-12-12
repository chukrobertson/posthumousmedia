"""A single owner-controlled worker; MemoryOperation remains the only work queue."""
import os
import uuid
from datetime import timedelta
from django.db.models import F,Q
from django.utils import timezone
from studio.models import (MemoryOperation,AgoraInvitation,AgoraParticipant,AgoraOpportunity,StudioEntry,
    AgoraPost,ComputeAllowance,GovernorState,InferenceRequest)
from studio.services import governor,memory_engine as engine,agora,conservation,activities
from studio.services.coordination import host_lock,ResourceBusy


def _due(field,instant):return Q(**{field+'__isnull':True})|Q(**{field+'__lte':instant})


def select_social(cfg,grant):
    """At most one offered opportunity, never a polling sweep of model invocations."""
    instant=timezone.now();agora.ensure_participants()
    people=AgoraParticipant.objects.filter(persona__in=agora.eligible_personas()).filter(_due('next_eligible_at',instant)).select_related('persona').order_by(
            F('last_opportunity_at').asc(nulls_first=True),'persona_id')
    for member in people:
        if not member.persona.is_summonable:continue
        if activities.busy(member.persona):continue
        invitations=AgoraInvitation.objects.filter(recipient=member.persona,status__in=['pending','accepted','deferred'],
            post__thread__is_test=False).exclude(post__thread__status='closed').filter(_due('next_eligible_at',instant)).select_related('post__thread').order_by('id')
        for invite in invitations:
            post=invite.post
            if post.thread.yield_until and post.thread.yield_until>instant:continue
            key=f'auto:{member.persona_id}:post:{post.pk}:{grant.key}'
            if AgoraOpportunity.objects.filter(dedupe_key=key).exists():continue
            if AgoraPost.objects.filter(parent=post,message__persona=member.persona).exists():continue
            return agora.opportunity(member.persona,trigger=post,invitation=invite,autonomous=True,key=key)
    # A published question is work to deliver, not another ambient polling sweep.
    # Offer an unanswered question once across grants, even when ambient starts are
    # exhausted. Keep ready invitees' rest/defer/busy periods; only open questions
    # or invitations to unavailable recipients use this bounded fallback.
    questions=agora.public_posts().filter(kind='question',replies__isnull=True).exclude(
        thread__status='closed').exclude(opportunities__autonomous=True).filter(
        _due('thread__yield_until',instant)).order_by('id')
    for post in questions:
        if post.invitations.filter(recipient__in=agora.eligible_personas(),
                status__in=['pending','accepted','deferred']).exists():continue
        for member in people:
            if member.persona_id==post.message.persona_id:continue
            if activities.busy(member.persona):continue
            if AgoraOpportunity.objects.filter(persona=member.persona,trigger_post=post,
                    outcome__in=['decline','defer','none']).exists():continue
            return agora.opportunity(member.persona,trigger=post,autonomous=True,key=f'question:{post.pk}')
    if cfg.activities_enabled:
        project=activities.select_project(people,grant)
        if project:return project
    if grant.ambient_used>=cfg.ambient_opportunities:return None
    # Other contextual opportunities and empty-feed starts retain the ambient cap.
    for member in people:
        if not member.persona.is_summonable:continue
        if activities.busy(member.persona):continue
        # The existing ambient ceiling is shared, not increased. Alternate the
        # kind of opportunity; all outcomes remain the persona's choice.
        if cfg.activities_enabled and grant.ambient_used % 2 == 0:
            key=f'studio-ambient:{member.persona_id}:{grant.key}'
            if not MemoryOperation.objects.filter(kind=activities.KIND,parameters__studio_key=key).exists():
                grant.ambient_used+=1;grant.save(update_fields=['ambient_used'])
                return activities.opportunity(member.persona,autonomous=True,key=key)
        posts=agora.public_posts().exclude(kind='question').exclude(message__persona=member.persona).exclude(thread__status='closed').filter(
            _due('thread__yield_until',instant)).order_by('-id')[:12]
        for post in posts:
            key=f'auto:{member.persona_id}:post:{post.pk}:{grant.key}'
            if AgoraOpportunity.objects.filter(dedupe_key=key).exists():continue
            if AgoraOpportunity.objects.filter(persona=member.persona,trigger_post=post,outcome='decline').exists():continue
            if AgoraPost.objects.filter(parent=post,message__persona=member.persona).exists():continue
            grant.ambient_used+=1;grant.save(update_fields=['ambient_used'])
            return agora.opportunity(member.persona,trigger=post,autonomous=True,key=key)
        if not agora.public_posts().exists():
            key=f'ambient:{member.persona_id}:{grant.key}'
            if AgoraOpportunity.objects.filter(dedupe_key=key).exists():continue
            grant.ambient_used+=1;grant.save(update_fields=['ambient_used'])
            return agora.opportunity(member.persona,autonomous=True,key=key)
    if cfg.activities_enabled:
        for member in people:
            key=f'studio-ambient:{member.persona_id}:{grant.key}'
            if activities.busy(member.persona) or MemoryOperation.objects.filter(kind=activities.KIND,parameters__studio_key=key).exists():continue
            grant.ambient_used+=1;grant.save(update_fields=['ambient_used'])
            return activities.opportunity(member.persona,autonomous=True,key=key)
    return None


def _fair(ops):
    quiet=StudioEntry.objects.filter(kind='meditate',quiet_until__gt=timezone.now()).values('persona_id')
    candidates=list(ops.exclude(Q(parameters__autonomous=True)&Q(persona_id__in=quiet))[:100]);last={}
    for op in candidates:
        last[op.persona_id]=InferenceRequest.objects.filter(persona_id=op.persona_id,started_at__isnull=False).order_by('-started_at').values_list('started_at',flat=True).first()
    epoch=timezone.now()-timedelta(days=36500)
    return min(candidates,key=lambda op:(last[op.persona_id] or epoch,op.created_at,op.pk)) if candidates else None


def _resume_policy_deferrals():
    for op in MemoryOperation.objects.filter(status='deferred',parameters__autonomous=True).order_by('id')[:100]:
        if op.parameters.get('governor_deferrals',0)>=3:continue
        # A persona's own defer decision is not a resource error and is never auto-retried.
        if op.result.get('decision')=='defer':continue
        if not op.inference_requests.filter(status__in=['stopped','deferred']).exists():continue
        when=op.finished_at or op.created_at
        if timezone.now()-when<timedelta(seconds=governor.config().cooldown_seconds):continue
        if op.kind=='agora':agora.resume(op)
        elif op.kind==activities.KIND:activities.resume(op)
        else:engine.retry(op)
        op.parameters['governor_deferrals']=op.parameters.get('governor_deferrals',0)+1
        op.save(update_fields=['parameters'])


def step(session,stop=lambda:False):
    cfg=governor.config();s=governor.state()
    GovernorState.objects.filter(pk=1).update(worker_pid=os.getpid(),worker_boot=governor.boot_id(),worker_heartbeat=timezone.now())
    if not cfg.worker_enabled or stop():return None,'Worker processing is stopped.'
    if cfg.mode=='gaming':return None,'Gaming mode suspends Studio inference; pending work is retained.'
    # Explicit owner opportunities may be served even while independent computation is off.
    owner=_fair(MemoryOperation.objects.filter(kind__in=['agora',activities.KIND],status='queued',parameters__autonomous=False))
    if owner:op=owner
    else:
        reason=governor.independent_reason(cfg)
        if reason:return None,reason
        s=governor.refresh_telemetry();reason=governor.hardware_reason(cfg,s)
        if reason:return None,reason
        if s.cooldown_until and s.cooldown_until>timezone.now():return None,'Cooldown between model requests.'
        if s.cooling_until and s.cooling_until>timezone.now():return None,'Extended cooling break.'
        if (s.human_priority_until and s.human_priority_until>timezone.now()) or InferenceRequest.objects.filter(status='waiting',autonomous=False,expires_at__gt=timezone.now()).exists():return None,'Human work has priority.'
        grant,reason=governor.allowance(cfg,create=True)
        if not grant:return None,reason
        _resume_policy_deferrals()
        memory_op=_fair(engine.runnable_operations().filter(parameters__autonomous=True,
            persona__in=conservation.production_personas()).filter(Q(parameters__fork_inherited__isnull=True)|Q(parameters__fork_inherited=False)))
        social=_fair(MemoryOperation.objects.filter(kind__in=['agora',activities.KIND] if cfg.activities_enabled else ['agora'],status='queued',parameters__autonomous=True,
            persona__in=conservation.production_personas())) if cfg.agora_enabled else None
        if cfg.agora_enabled and not social and (not memory_op or s.last_work_kind!='agora'):
            social=select_social(cfg,grant)
        if social and (not memory_op or s.last_work_kind!='agora'):op=social
        else:op=memory_op or social
        if not op:return None,'No eligible bounded work; waiting without invoking personas.'
    op.parameters.update(worker_owned=True,worker_session=session)
    op.save(update_fields=['parameters'])
    if op.kind=='agora':agora.process(op,worker=True,stop=stop)
    elif op.kind==activities.KIND:activities.process(op,worker=True,stop=stop)
    else:
        with governor.operation_scope(op,worker=True,stop=stop):engine.process_operation(op)
    GovernorState.objects.filter(pk=1).update(last_work_kind='agora' if op.kind in ['agora',activities.KIND] else 'memory')
    return op,op.error or op.status


def recover(session):
    try:governor.recover_requests()
    except ResourceBusy:return
    for op in MemoryOperation.objects.filter(status='running',parameters__worker_owned=True).exclude(parameters__worker_session=session):
        try:
            engine.recover(op)
            governor.log('worker_recovery','An abandoned worker operation was conserved as interrupted; retry remains explicit.',op)
        except ResourceBusy:continue
