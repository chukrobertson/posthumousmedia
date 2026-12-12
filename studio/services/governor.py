"""One admission lease per provider request, including tools and embeddings."""
import contextlib
import contextvars
from datetime import datetime,timedelta,time as clocktime,timezone as dtz
from zoneinfo import ZoneInfo
import os
from pathlib import Path
import time
import uuid

from django.conf import settings
from django.db import transaction
from django.db.models import F,Q
from django.utils import timezone
from studio.models import (GovernorConfig,GovernorState,ComputeAllowance,InferenceRequest,MemoryOperation,StudioActivity)
from studio.services.coordination import host_lock,ResourceBusy
from studio.services import telemetry

_scope=contextvars.ContextVar('studio_inference_scope',default={})


class Deferred(ResourceBusy):pass


def now():return timezone.now()
def boot_id():
    try:return Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    except OSError:return 'unknown'

def config():
    return GovernorConfig.objects.get_or_create(pk=1,defaults={'weekdays':list(range(7))})[0]

def state():return GovernorState.objects.get_or_create(pk=1)[0]

def log(kind,message,op=None,**details):
    return StudioActivity.objects.create(kind=kind,message=message,operation=op,
        persona_id=op.persona_id if op else None,details=details)


@contextlib.contextmanager
def operation_scope(op,*,human=False,worker=False,stop=None):
    current=_scope.get();human=human or current.get('human_override',False)
    token=_scope.set({'operation':op,'human_override':human,'autonomous':False if human else op.parameters.get('autonomous',False),
        'worker':worker or current.get('worker',False),'stop':stop or current.get('stop'),
        'deadline':current.get('deadline') or (now()+timedelta(seconds=config().autonomous_request_seconds) if op.parameters.get('autonomous') and not human else None)})
    try:yield
    finally:_scope.reset(token)


def _local(date,at,zone,fold):
    if isinstance(at,str):at=clocktime.fromisoformat(at)
    local=datetime.combine(date,at,tzinfo=zone).replace(fold=fold)
    # Round-trip moves nonexistent spring times forward; folds include both repeated hours.
    return local.astimezone(dtz.utc).astimezone(zone).astimezone(dtz.utc)


def window(cfg,instant=None):
    instant=instant or now();zone=ZoneInfo(cfg.timezone);date=instant.astimezone(zone).date()
    start=clocktime.fromisoformat(cfg.window_start) if isinstance(cfg.window_start,str) else cfg.window_start
    end=clocktime.fromisoformat(cfg.window_end) if isinstance(cfg.window_end,str) else cfg.window_end
    active=None;upcoming=[]
    for offset in range(-1,9):
        day=date+timedelta(days=offset)
        if day.weekday() not in cfg.weekdays:continue
        begin=_local(day,start,zone,0);finish=_local(day+timedelta(days=end<=start),end,zone,1)
        if finish<=begin:continue
        if begin<=instant<finish:active={'start':begin,'end':finish,'key':f'night:{cfg.timezone}:{day.isoformat()}'}
        if begin>instant:upcoming.append(begin)
    return active,min(upcoming) if upcoming else None


def allowance(cfg,instant=None,create=False):
    instant=instant or now()
    if cfg.mode=='scheduled':
        current,_=window(cfg,instant)
        if not current:return None,'Outside the scheduled availability window.'
        grant=ComputeAllowance.objects.filter(key=current['key']).first()
        if not grant and create:
            grant=ComputeAllowance.objects.create(key=current['key'],kind='night',starts_at=current['start'],
                ends_at=current['end'],limit_seconds=cfg.nightly_seconds)
        return grant,''
    if cfg.mode=='manual':
        from studio.services.agora_sessions import current
        session=current()
        if session:
            if session.status!='running' or instant>=session.ends_at:
                return None,'The timed Agora window is closed.'
            grant=ComputeAllowance.objects.get(pk=session.allowance_id)
            if not grant.starts_at<=instant<grant.ends_at or grant.used_seconds>=grant.limit_seconds or grant.requests>=grant.max_requests:
                return None,'The timed Agora allowance is exhausted or expired.'
            return grant,''
        grant=ComputeAllowance.objects.filter(kind='manual',starts_at__lte=instant,ends_at__gt=instant,
            used_seconds__lt=F('limit_seconds'),requests__lt=F('max_requests')).order_by('created_at').first()
        return grant,'' if grant else 'No active bounded owner grant.'
    return None,'Independent activity is paused.'


def manual_grant(seconds,requests=4,expires_minutes=60):
    if not 1<=seconds<=3600 or not 1<=requests<=100 or not 1<=expires_minutes<=1440:
        raise ValueError('Grant 1–3600 seconds, 1–100 requests and 1–1440 minutes of validity.')
    grant=ComputeAllowance.objects.create(key='manual:'+uuid.uuid4().hex,kind='manual',starts_at=now(),
        ends_at=now()+timedelta(minutes=expires_minutes),limit_seconds=seconds,max_requests=requests)
    log('grant','Owner supplied a bounded computational grant.',grant_id=grant.pk,seconds=seconds,requests=requests)
    return grant


def refresh_telemetry(force=False):
    s=state();cfg=config();instant=now()
    if not force and s.measured_at and 0<=(instant-s.measured_at).total_seconds()<cfg.poll_seconds:return s
    try:
        with host_lock('governor-telemetry',timeout=0):
            s.refresh_from_db()
            if not force and s.measured_at and 0<=(instant-s.measured_at).total_seconds()<cfg.poll_seconds:return s
            measured=telemetry.sample(s.telemetry);stamp=datetime.fromisoformat(measured['observed_at'])
            from studio.services import cpu_service
            cpu_recovery_reason = cpu_service.recovery_reason()
            gpu=measured.get('gpu_temp_c');cpu=measured.get('cpu_temp_c')
            old=(s.gpu_paused,s.cpu_paused)
            if gpu is not None:s.gpu_paused=gpu>cfg.gpu_resume_c if s.gpu_paused else gpu>=cfg.gpu_pause_c
            if cpu is not None:s.cpu_paused=cpu>cfg.cpu_resume_c if s.cpu_paused else cpu>=cfg.cpu_pause_c
            was_recovering=s.quiescence_required
            if s.quiescence_required:
                fresh=timezone.is_aware(stamp) and 0<=(now()-stamp).total_seconds()<=cfg.stale_seconds
                quiet=(not cpu_recovery_reason and gpu is not None and cpu is not None and not s.gpu_paused and not s.cpu_paused
                    and measured.get('gpu_util_percent') is not None and measured['gpu_util_percent']<=10
                    and measured.get('cpu_percent') is not None and measured['cpu_percent']<=cfg.competing_cpu_percent
                    and measured.get('loaded_models') is not None)
                # Count spacing from the last qualifying observation, not every
                # telemetry refresh. Fast forced polls must neither starve progress
                # nor count twice; observations across a stale gap are not a pair.
                last=s.quiet_observed_at
                if not fresh or not quiet or (last and stamp<last):
                    s.quiet_samples=0;s.quiet_observed_at=None
                elif not last or not s.quiet_samples or (stamp-last).total_seconds()>cfg.stale_seconds:
                    s.quiet_samples=1;s.quiet_observed_at=stamp
                elif (stamp-last).total_seconds()>=cfg.poll_seconds:
                    s.quiet_samples=min(2,s.quiet_samples+1);s.quiet_observed_at=stamp
                if s.quiet_samples>=2:s.quiescence_required=False
            s.telemetry=measured;s.measured_at=stamp
            s.save(update_fields=['telemetry','measured_at','gpu_paused','cpu_paused','quiescence_required','quiet_samples','quiet_observed_at'])
            if was_recovering and not s.quiescence_required:
                log('quiescence','Two fresh, spaced quiet observations cleared recovery verification.',observed_at=stamp.isoformat())
            if old!=(s.gpu_paused,s.cpu_paused):log('thermal','Thermal admission latch changed.',gpu_paused=s.gpu_paused,cpu_paused=s.cpu_paused)
    except ResourceBusy:pass
    return s


def hardware_reason(cfg,s,instant=None,active=False):
    instant=instant or now();t=s.telemetry
    if not s.measured_at or not 0<=(instant-s.measured_at).total_seconds()<=cfg.stale_seconds:return 'Required telemetry is stale, future-dated or unavailable.'
    required=['gpu_temp_c','cpu_temp_c','gpu_util_percent','vram_used_mb','vram_total_mb','ram_percent']
    if any(t.get(k) is None for k in required) or t.get('loaded_models') is None:return 'Required telemetry is unavailable; admission fails closed.'
    if s.gpu_paused or s.cpu_paused:return 'Thermal protection is paused until both resume thresholds are satisfied.'
    if t['ram_percent']>cfg.max_ram_percent:return 'System RAM utilization exceeds policy.'
    if not active:
        if s.quiescence_required:return 'Cancellation/recovery acknowledged; resource quiescence has not yet been observed.'
        if InferenceRequest.objects.filter(transport__cpu_recovery_required=True).exists():return 'Owned CPU request completion has not yet been verified.'
        if t['gpu_util_percent']>cfg.competing_gpu_percent:return 'Competing GPU utilization exceeds policy.'
        if t.get('cpu_percent') is not None and t['cpu_percent']>cfg.competing_cpu_percent:return 'Competing CPU utilization exceeds policy.'
        if t['vram_total_mb']-t['vram_used_mb']<cfg.min_free_vram_mb:return 'Insufficient free VRAM under the configured reserve.'
    return ''


def independent_reason(cfg,instant=None,active_allowance=None,allow_exhausted=False):
    if cfg.mode=='gaming':return 'Gaming mode suspends all Studio inference.'
    if not cfg.worker_enabled:return 'The independent worker is stopped.'
    if not cfg.autonomous_enabled:return 'Independent inference has not been authorized by the owner.'
    if cfg.mode=='paused':return 'Independent activity is paused.'
    instant=instant or now()
    if active_allowance:
        from studio.services.agora_sessions import current
        session=current()
        if session and (session.status!='running' or instant>=session.ends_at or active_allowance!=session.allowance_id):
            return 'The timed Agora window is closed or does not own this request.'
        grant=ComputeAllowance.objects.filter(pk=active_allowance,starts_at__lte=instant,ends_at__gt=instant).first()
        if not grant:return 'The admitted computational grant has expired.'
        current,_=window(cfg,instant)
        if cfg.mode=='scheduled' and (not current or current['key']!=grant.key):return 'Outside the admitted scheduled availability window.'
        if cfg.mode=='manual' and grant.kind!='manual':return 'The admitted grant does not belong to Manual mode.'
        reason=''
    else:grant,reason=allowance(cfg,instant,create=False)
    if reason:return reason
    if grant and not allow_exhausted and (grant.used_seconds>=grant.limit_seconds or (not active_allowance and grant.requests>=grant.max_requests)):return 'Computational allowance exhausted.'
    return ''


def activity_reason(cfg,op):
    if op is None:return ''
    from studio.models import StudioEntry
    if StudioEntry.objects.filter(persona_id=op.persona_id,kind='meditate',quiet_until__gt=now()).exists():
        return 'This persona reserved a quiet interval; autonomous inference waits until it ends.'
    from studio.services.conservation import is_experimental
    if is_experimental(op.persona):return 'Historical and smoke instances are manual-only.'
    if op.kind=='agora':
        from studio.services import agora
        if not cfg.agora_enabled or not agora.eligible_personas().filter(pk=op.persona_id).exists():
            return 'Autonomous Agora participation is disabled or this persona is no longer ready.'
    elif op.kind=='studio':
        from studio.services import activities
        if not cfg.activities_enabled or not activities.eligible().filter(pk=op.persona_id).exists():
            return 'Voluntary Studio activities are disabled or this persona is no longer ready.'
    return ''


def waiting_reason(cfg,s,ticket,instant=None):
    instant=instant or now()
    if cfg.mode=='gaming':return 'Gaming mode suspends all Studio inference.'
    if ticket.autonomous:
        reason=independent_reason(cfg,instant)
        if reason:return reason
    reason=hardware_reason(cfg,s,instant)
    if reason:return reason
    if s.cooling_until and instant<s.cooling_until:return 'Extended cooling break.'
    if s.cooldown_until and instant<s.cooldown_until:return 'Cooldown between individual model requests.'
    if InferenceRequest.objects.filter(status='running').exclude(pk=ticket.pk).exists():return 'Another Studio model request owns admission.'
    if ticket.autonomous and ((s.human_priority_until and s.human_priority_until>instant) or InferenceRequest.objects.filter(status='waiting',autonomous=False,expires_at__gt=instant).exists()):return 'Human requests have priority.'
    if not ticket.autonomous and InferenceRequest.objects.filter(status='waiting',autonomous=False,id__lt=ticket.pk,expires_at__gt=instant).exists():return 'An earlier human request has priority.'
    return ''


class Lease:
    def __init__(self,ticket,cfg,original,scope,stats):
        self.ticket=ticket;self.cfg=cfg;self.original=original;self.scope=scope;self.stats=stats
        self.start=time.monotonic();self.last_account=0;self.last_policy=0
        self.initial_continuous=state().continuous_seconds
        self.remaining=(ticket.allowance.limit_seconds-ticket.allowance.used_seconds) if ticket.allowance_id else None

    def account(self,elapsed):
        delta=max(0,elapsed-self.last_account)
        with transaction.atomic():
            if self.ticket.allowance_id:ComputeAllowance.objects.filter(pk=self.ticket.allowance_id).update(used_seconds=F('used_seconds')+delta)
            GovernorState.objects.filter(pk=1).update(continuous_seconds=F('continuous_seconds')+delta)
            InferenceRequest.objects.filter(pk=self.ticket.pk).update(accounted_seconds=elapsed,heartbeat_at=now())
        self.last_account=elapsed

    def checkpoint(self):
        if self.original:self.original()
        if self.scope.get('stop') and self.scope['stop']():raise Deferred('Worker shutdown requested.')
        elapsed=time.monotonic()-self.start
        if self.ticket.autonomous:
            if elapsed>=self.cfg.autonomous_request_seconds:raise Deferred('Individual autonomous inference duration reached.')
            if self.scope.get('deadline') and now()>=self.scope['deadline']:raise Deferred('Bounded autonomous operation duration reached.')
            if self.remaining is not None and elapsed>=self.remaining:raise Deferred('Computational allowance exhausted.')
        if self.initial_continuous+elapsed>=self.cfg.cooling_after_seconds:raise Deferred('Extended cooling break is due.')
        if elapsed-self.last_policy>=0.2 or self.last_policy==0:
            self.last_policy=elapsed or 0.000001;cfg=config()
            if cfg.mode=='gaming':raise Deferred('Gaming mode cancelled Studio-owned inference.')
            if self.scope.get('worker') and not cfg.worker_enabled:raise Deferred('Worker stopped by the owner.')
            if InferenceRequest.objects.filter(pk=self.ticket.pk,cancel_requested=True).exists():raise Deferred('Owner cancelled this Studio request.')
            if self.ticket.autonomous:
                op=self.scope.get('operation')
                if op:
                    reason=activity_reason(cfg,op)
                    if reason:raise Deferred(reason)
                reason=independent_reason(cfg,active_allowance=self.ticket.allowance_id)
                if reason:raise Deferred(reason)
                if (state().human_priority_until and state().human_priority_until>now()) or InferenceRequest.objects.filter(status='waiting',autonomous=False,expires_at__gt=now()).exists():raise Deferred('Yielding autonomous inference to a human request.')
            s=refresh_telemetry();reason=hardware_reason(cfg,s,active=True)
            if reason:raise Deferred(reason)
            if self.stats.get('provider_binding', {}).get('placement') == 'cpu_only':
                from studio.services import cpu_service
                from studio.services.inference_providers import Binding
                binding = Binding(**self.stats['provider_binding'])
                # Before daemon startup only the admission forecast is checked.
                if self.stats.get('cpu_service_before'):
                    measured = cpu_service.admission(binding, s.telemetry, cfg, active=True)
                    initial = self.stats['cpu_service_before']
                    if measured['invocation_id'] != initial['invocation_id']:
                        raise Deferred('Owned CPU provider restarted during inference.')
                    if any(measured['memory_events'].get(k, 0) > initial['memory_events'].get(k, 0) for k in ('max','oom','oom_kill')):
                        raise Deferred('Owned CPU memory enforcement interrupted this request.')
                    self.stats['cpu_service_after'] = measured
        if elapsed-self.last_account>=self.cfg.poll_seconds:self.account(elapsed)


@contextlib.contextmanager
def inference(model,endpoint,*,cancelled=None,stats=None):
    """Shared gate. Holding an application lock never claims ownership of Ollama."""
    if not getattr(settings,'GOVERNOR_ENABLED',True):
        # Test dependency injection only; no production setting or UI disables the gate.
        with host_lock('inference',timeout=30,cancelled=cancelled):yield cancelled
        return
    stats=stats if stats is not None else {}
    scope=_scope.get();op=scope.get('operation');auto=scope.get('autonomous',False);cfg=config()
    deadline=now()+timedelta(seconds=cfg.autonomous_request_seconds if auto else cfg.human_wait_seconds)
    ticket=InferenceRequest.objects.create(operation=op,persona_id=op.persona_id if op else None,
        autonomous=auto,model=model,endpoint=endpoint,owner_pid=os.getpid(),owner_boot=boot_id(),expires_at=deadline,
        transport=transport_record(stats))
    stats['governor_request_id']=ticket.pk
    lock=None;lease=None;success=False;error=''
    try:
        while True:
            if cancelled:cancelled()
            cfg=config()
            if scope.get('stop') and scope['stop']():raise Deferred('Worker shutdown requested while awaiting admission.')
            if scope.get('worker') and not cfg.worker_enabled:raise Deferred('Worker processing was stopped.')
            s=refresh_telemetry();instant=now()
            if auto:
                reason=independent_reason(cfg,instant) or activity_reason(cfg,op)
                if reason:raise Deferred(reason)
                if scope.get('deadline') and instant>=scope['deadline']:raise Deferred('Autonomous operation deadline reached while waiting.')
            if cfg.mode=='gaming':raise Deferred('Gaming mode suspends all Studio inference.')
            if instant>=deadline:raise Deferred(ticket.reason or 'Resource admission timed out.')
            entered=False
            try:
                candidate=host_lock('inference',timeout=0);candidate.__enter__();entered=True
                with host_lock('governor-admission',timeout=0),transaction.atomic():
                    # Stale waiter tickets cannot hold human priority indefinitely.
                    InferenceRequest.objects.filter(status='waiting',expires_at__lte=instant).exclude(pk=ticket.pk).update(status='expired')
                    s=state();reason=waiting_reason(cfg,s,ticket,instant)
                    if not reason and stats.get('provider_binding', {}).get('placement') == 'cpu_only':
                        from studio.services import cpu_service
                        from studio.services.inference_providers import Binding
                        try:
                            stats['cpu_admission'] = cpu_service.admission(Binding(**stats['provider_binding']), s.telemetry, cfg,
                                context=stats.get('requested_context'))
                        except Exception as exc:
                            reason = str(exc)
                    if not reason:
                        grant=None
                        if auto:
                            grant,reason=allowance(cfg,instant,create=True)
                            if not grant or grant.used_seconds>=grant.limit_seconds or grant.requests>=grant.max_requests:reason=reason or 'Computational allowance exhausted.'
                        if not reason:
                            ticket.status='running';ticket.started_at=instant;ticket.heartbeat_at=instant;ticket.allowance=grant
                            ticket.save(update_fields=['status','started_at','heartbeat_at','allowance'])
                            if grant:ComputeAllowance.objects.filter(pk=grant.pk).update(requests=F('requests')+1)
                            lock=candidate
                if lock:break
                candidate.__exit__(None,None,None)
            except ResourceBusy:
                if entered:candidate.__exit__(None,None,None)
                reason='Another Studio request holds the inference lease.'
            except BaseException:
                if entered:candidate.__exit__(None,None,None)
                raise
            if ticket.reason!=reason:
                ticket.reason=reason;ticket.save(update_fields=['reason']);log('admission_wait',reason,op,request_id=ticket.pk)
            # Frequent cancellation polling; expensive telemetry is cached separately.
            time.sleep(0.1)
        lease=Lease(ticket,cfg,cancelled,scope,stats)
        log('inference_started','A Studio provider request acquired admission.',op,request_id=ticket.pk,autonomous=auto,model=model)
        yield lease.checkpoint
        lease.checkpoint();success=True
    except BaseException as exc:
        error=str(exc) or type(exc).__name__
        raise
    finally:
        try:
            elapsed=time.monotonic()-lease.start if lease else 0
            finished=now()
            if lease:
                if stats.get('provider_binding', {}).get('placement') == 'cpu_only' and not success:
                    abort_cpu(stats)
                    elapsed=time.monotonic()-lease.start
                lease.account(elapsed)
                finished=now()
                with transaction.atomic():
                    s=state();s.cooldown_until=finished+timedelta(seconds=cfg.cooldown_seconds)
                    if s.continuous_seconds>=cfg.cooling_after_seconds:
                        s.cooling_until=finished+timedelta(seconds=cfg.cooling_break_seconds);s.continuous_seconds=0
                        log('cooling','Extended cooling break started.',op,until=s.cooling_until.isoformat())
                    if not success and stats.get('provider_binding', {}).get('placement') != 'cpu_only':
                        s.quiescence_required=True;s.quiet_samples=0;s.quiet_observed_at=None
                    s.save(update_fields=['continuous_seconds','cooldown_until','cooling_until','quiescence_required','quiet_samples','quiet_observed_at'])
                log('inference_finished' if success else 'inference_stopped',
                    'Provider request completed.' if success else 'Studio stopped its request; GPU completion is not established.',
                    op,request_id=ticket.pk,elapsed_seconds=round(elapsed,3),reason=error)
            InferenceRequest.objects.filter(pk=ticket.pk).update(status='completed' if success else 'stopped' if lease else 'deferred',
                reason=error,finished_at=finished,elapsed_seconds=elapsed,transport=transport_record(stats))
        finally:
            if lock:lock.__exit__(None,None,None)


def transport_record(stats):
    keys = ('transport_completed','transport_closed','reader_stopped','packets_received','first_packet_seconds',
            'total_duration','load_duration','prompt_eval_count','prompt_eval_duration','eval_count','eval_duration',
            'requested_num_gpu','requested_context','first_event_timeout','gpu_placement','provider_binding','cpu_placement','cpu_admission',
            'cpu_service_before','cpu_service_after','cpu_recovery','cpu_recovery_required')
    return {k:v for k,v in stats.items() if k in keys}


def record_transport(stats):
    if stats.get('governor_request_id'):
        InferenceRequest.objects.filter(pk=stats['governor_request_id']).update(transport=transport_record(stats))


def abort_cpu(stats):
    from studio.services import cpu_service
    from studio.services.inference_providers import Binding
    stats['cpu_recovery_required'] = True
    try:
        stats['cpu_recovery'] = cpu_service.stop_owned(Binding(**stats['provider_binding']), stats.get('cpu_service_before'))
        stats['cpu_recovery_required'] = not stats['cpu_recovery']['verified']
    except Exception as exc:
        stats['cpu_recovery'] = {'verified': False, 'error': str(exc)[:500]}


def status(refresh=False):
    cfg=config();s=refresh_telemetry() if refresh else state();instant=now();current,next_start=window(cfg,instant)
    grant,reason=allowance(cfg,instant)
    remaining=max(0,grant.limit_seconds-grant.used_seconds) if grant else cfg.nightly_seconds if cfg.mode=='scheduled' else 0
    return {'config':cfg,'state':s,'telemetry':{k:v for k,v in s.telemetry.items() if not k.startswith('_')},
        'cpu_aftercare':getattr(settings,'CPU_AFTERCARE',None),
        'cpu_recovery_required':InferenceRequest.objects.filter(transport__cpu_recovery_required=True).exists(),
        'telemetry_stale':not s.measured_at or not 0<=(instant-s.measured_at).total_seconds()<=cfg.stale_seconds,
        'cooldown_seconds':max(0,(s.cooldown_until-instant).total_seconds()) if s.cooldown_until else 0,
        'cooling_seconds':max(0,(s.cooling_until-instant).total_seconds()) if s.cooling_until else 0,
        'remaining_seconds':remaining,'window':current,'next_opening':next_start,
        'reason':independent_reason(cfg,instant) or hardware_reason(cfg,s,instant) or reason,
        'active':InferenceRequest.objects.filter(status='running').select_related('operation','persona').first()}


def environment():
    data=status();cfg=data['config'];s=data['state']
    return {'observed_at':s.measured_at.isoformat() if s.measured_at else None,'mode':cfg.mode,
        'opportunity_class':'independent' if _scope.get().get('autonomous') else 'owner_directed',
        'owner_directed_permitted':cfg.mode!='gaming',
        'remaining_allowance_seconds':round(data['remaining_seconds']),
        'window_seconds_remaining':max(0,int((data['window']['end']-now()).total_seconds())) if data['window'] else 0,
        'limits':{'max_request_seconds':cfg.autonomous_request_seconds,'history_calls':'See this operation capability contract.'},
        'gpu_temp_c':s.telemetry.get('gpu_temp_c'),'cpu_temp_c':s.telemetry.get('cpu_temp_c'),
        'telemetry_stale':data['telemetry_stale'],'pending_memory_operations':MemoryOperation.objects.filter(status='queued').count(),
        'authority':'Read-only conditions, not biological drives. No control or host-command tools are available.'}


def recover_requests():
    """Caller owns worker singleton; never recover a live inference-lock holder."""
    with host_lock('inference',timeout=0),host_lock('governor-admission',timeout=0):
        for ticket in InferenceRequest.objects.filter(status='running'):
            if ticket.transport.get('provider_binding', {}).get('placement') == 'cpu_only':
                abort_cpu(ticket.transport)
                ticket.save(update_fields=['transport'])
            with transaction.atomic():
                elapsed=max(ticket.accounted_seconds,(now()-ticket.started_at).total_seconds())
                delta=max(0,elapsed-ticket.accounted_seconds)
                if ticket.allowance_id:ComputeAllowance.objects.filter(pk=ticket.allowance_id).update(used_seconds=F('used_seconds')+delta)
                ticket.status='interrupted';ticket.elapsed_seconds=elapsed;ticket.accounted_seconds=elapsed;ticket.accounting='estimated_recovery_hold';ticket.finished_at=now();ticket.reason='Worker ended; elapsed hold conservatively estimated until recovery.'
                ticket.save(update_fields=['status','elapsed_seconds','accounted_seconds','accounting','finished_at','reason'])
                s=state()
                if ticket.transport.get('provider_binding', {}).get('placement') != 'cpu_only':
                    s.quiescence_required=True;s.quiet_samples=0;s.quiet_observed_at=None
                s.continuous_seconds+=delta
                cfg=config();s.cooldown_until=now()+timedelta(seconds=cfg.cooldown_seconds)
                if s.continuous_seconds>=cfg.cooling_after_seconds:
                    s.cooling_until=now()+timedelta(seconds=cfg.cooling_break_seconds);s.continuous_seconds=0
                s.save(update_fields=['quiescence_required','quiet_samples','quiet_observed_at','cooldown_until','continuous_seconds','cooling_until'])
                log('recovery',ticket.reason,ticket.operation,request_id=ticket.pk)


def signal_human_priority():
    GovernorState.objects.filter(pk=1).update(human_priority_until=now()+timedelta(seconds=10))


def gaming():
    cfg=config();cfg.mode='gaming';cfg.save(update_fields=['mode','updated_at'])
    InferenceRequest.objects.filter(status='running').update(cancel_requested=True)
    message='Studio cancellation requested. Shared-model ownership cannot be established; no model was unloaded and the shared service was not restarted.'
    log('gaming',message)
    return message
