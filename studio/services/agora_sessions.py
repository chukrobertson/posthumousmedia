"""Owner-started finite Agora windows, using the existing Governor and worker."""
import math
import os
import subprocess
import sys
import time
import uuid
from datetime import timedelta
from pathlib import Path

from django.db import transaction
from django.utils import timezone
from studio.models import AgoraSession, ComputeAllowance, GovernorConfig, GovernorState, InferenceRequest, MemoryOperation
from studio.services import governor
from studio.services.coordination import host_lock, ResourceBusy

DURATIONS = ((15,'15 minutes'),(30,'30 minutes'),(60,'1 hour'),(120,'2 hours'),(240,'4 hours'))
LIVE = ('starting','running')
PROJECT = Path(__file__).resolve().parents[2]


class SessionError(RuntimeError):
    pass


class SystemdBackend:
    """Separate deadline timer survives browser or worker exit. No shell commands."""
    def run(self, args, timeout=15):
        try:
            result=subprocess.run(args,capture_output=True,text=True,timeout=timeout)
        except (OSError,subprocess.TimeoutExpired) as exc:
            raise SessionError('The background session service is unavailable. No new activity was authorized.') from exc
        if result.returncode:
            raise SessionError('The background session service could not complete the request: '+result.stderr.strip()[:600])
        return result.stdout.strip()

    def available(self):
        self.run(['systemctl','--user','show-environment'],timeout=3)

    def environment(self):
        # Use the same Django deployment as the web process, including an
        # isolated test deployment; never silently switch its database/settings.
        return ['--setenv='+name+'='+os.environ[name] for name in ['DJANGO_SETTINGS_MODULE','PYTHONPATH','POSTHUMOUS_CPU_AFTERCARE'] if name in os.environ]

    def install_cutoff(self, session):
        # Round the timer up; admission itself closes at the exact grant deadline.
        end=session.ends_at+timedelta(seconds=1)
        self.run(['systemd-run','--user','--unit='+session.cutoff_unit,
            '--on-calendar='+end.strftime('%Y-%m-%d %H:%M:%S UTC'),
            '--timer-property=AccuracySec=1s','--timer-property=Persistent=yes',
            '--property=Restart=on-failure','--property=RestartSec=3',
            '--working-directory='+str(PROJECT),*self.environment(),sys.executable,str(PROJECT/'manage.py'),
            'agora_session','finish','--id='+str(session.pk),'--reason=deadline'])
        self.run(['systemctl','--user','is-active',session.cutoff_unit+'.timer'])

    def launch(self, session):
        remaining=max(1,math.ceil((session.ends_at-timezone.now()).total_seconds()))
        self.run(['systemd-run','--user','--unit='+session.worker_unit,
            '--working-directory='+str(PROJECT),'--property=Restart=no',
            '--property=KillSignal=SIGTERM','--property=TimeoutStopSec=20',
            '--property=RuntimeMaxSec='+str(remaining+30),*self.environment(),sys.executable,'-u',
            str(PROJECT/'manage.py'),'studio_worker','--agora-session='+str(session.pk)])

    def ready(self, session):
        for _ in range(10):
            pid=int(self.run(['systemctl','--user','show',session.worker_unit+'.service','--property=MainPID','--value']) or 0)
            state=governor.state()
            if pid and state.worker_pid==pid and state.worker_heartbeat and (timezone.now()-state.worker_heartbeat).total_seconds()<5:
                return pid
            time.sleep(.5)
        raise SessionError('The Agora worker did not connect. The window was left paused.')

    def stop(self, session):
        errors=[]
        for unit in [session.worker_unit+'.service',session.cutoff_unit+'.timer']:
            try:
                # Completed transient units may already have been released by
                # systemd. Their absence is a successful, idempotent stop.
                if self.unit_state(unit).get('LoadState')=='not-found':continue
                self.run(['systemctl','--user','stop',unit],timeout=30)
                state=self.unit_state(unit)
                if state.get('LoadState')!='not-found' and (state.get('ActiveState') not in ['inactive','failed'] or state.get('MainPID','0')!='0'):
                    raise SessionError('The session service has not stopped yet.')
            except SessionError as exc:
                try:
                    if self.unit_state(unit).get('LoadState')=='not-found':continue
                except SessionError:pass
                errors.append(str(exc))
        return errors

    def unit_state(self, unit):
        try:
            result=subprocess.run(['systemctl','--user','show',unit,'-p','LoadState','-p','ActiveState','-p','MainPID'],
                capture_output=True,text=True,timeout=5)
        except (OSError,subprocess.TimeoutExpired) as exc:
            raise SessionError('Could not inspect the session service.') from exc
        state=dict(line.split('=',1) for line in result.stdout.splitlines() if '=' in line)
        if result.returncode and state.get('LoadState')!='not-found':
            raise SessionError('Could not inspect the session service: '+result.stderr.strip()[:400])
        return state


def current():
    return AgoraSession.objects.filter(status__in=LIVE).first()


def _close(session, *, reason, failed=False):
    """Caller owns control lock. End only this still-current authorization."""
    with transaction.atomic():
        session=AgoraSession.objects.select_for_update().get(pk=session.pk)
        if session.status not in LIVE:return session
        instant=timezone.now()
        cfg=GovernorConfig.objects.select_for_update().get(pk=1)
        # Gaming is stronger than a pause and remains an explicit owner choice.
        if cfg.mode!='gaming':cfg.mode='paused'
        cfg.worker_enabled=cfg.autonomous_enabled=cfg.agora_enabled=False
        cfg.save(update_fields=['mode','worker_enabled','autonomous_enabled','agora_enabled','updated_at'])
        session.status='failed' if failed else 'completed' if instant>=session.ends_at else 'stopped'
        session.finished_at=instant;session.error=reason if failed else ''
        session.save(update_fields=['status','finished_at','error'])
        ComputeAllowance.objects.filter(pk=session.allowance_id,ends_at__gt=instant).update(ends_at=instant)
        governor.log('agora_session_ended','The timed Agora window ended; independent activity and processing are paused.',
            session_id=str(session.pk),status=session.status,reason=reason,grant_id=session.allowance_id)
        return session


def finish(identifier, *, reason='owner_pause', stop_worker=True, failed=False, backend=None):
    backend=backend or SystemdBackend()
    with host_lock('agora-session-control',timeout=15):
        session=AgoraSession.objects.get(pk=identifier)
        session=_close(session,reason=reason,failed=failed)
    # Never hold the control lock while waiting for worker finally/cleanup.
    if stop_worker:
        errors=backend.stop(session)
        if errors:governor.log('agora_session_cleanup','Authorization is paused; session service cleanup reported an error.',
            session_id=str(session.pk),errors=errors)
        elif session.worker_pid:
            GovernorState.objects.filter(pk=1,worker_pid=session.worker_pid).update(worker_pid=None,worker_heartbeat=None)
    return session


def start(duration_minutes, request_id, *, backend=None, activities_enabled=None):
    if activities_enabled is not None and type(activities_enabled) is not bool:
        raise SessionError('Studio activity selection must be true or false.')
    if type(duration_minutes) is not int or duration_minutes not in dict(DURATIONS):
        raise SessionError('Choose one of the listed durations.')
    try:identifier=uuid.UUID(str(request_id))
    except (TypeError,ValueError,AttributeError) as exc:raise SessionError('Refresh the page before starting a new window.') from exc
    backend=backend or SystemdBackend();created=None
    try:
        with host_lock('agora-session-control',timeout=0):
            existing=AgoraSession.objects.filter(pk=identifier).first()
            if existing:return existing  # A repeated POST never adds time or budget.
            live=current()
            if live and live.ends_at<=timezone.now():_close(live,reason='expired_before_new_start')
            elif live:raise SessionError('An Agora window is already open. Pause it before starting another.')
            cfg=governor.config()
            if cfg.mode=='gaming':raise SessionError('Gaming mode is active. Leave Gaming mode before starting the Agora.')
            if InferenceRequest.objects.filter(status__in=['running','waiting']).exists() or MemoryOperation.objects.filter(status='running').exists():
                raise SessionError('Studio work is in progress. Let it finish before opening a new window.')
            # A legacy/manual worker must not be stolen or restarted by this UI.
            try:
                with host_lock('studio-scheduler',timeout=0):pass
            except ResourceBusy as exc:raise SessionError('Another Studio worker is connected. Stop that worker before starting a timed window.') from exc
            backend.available()
            snapshot=GovernorConfig.objects.values().get(pk=1)
            with transaction.atomic():
                grant=governor.manual_grant(min(3600,cfg.nightly_seconds),requests=100,expires_minutes=duration_minutes)
                created=AgoraSession.objects.create(id=identifier,allowance=grant,duration_minutes=duration_minutes,
                    ends_at=grant.ends_at,policy_snapshot={**snapshot,
                        'session_activities_enabled':cfg.activities_enabled if activities_enabled is None else activities_enabled})
                # No inference is authorized until the deadline and worker are ready.
                cfg.mode='paused';cfg.worker_enabled=cfg.autonomous_enabled=cfg.agora_enabled=False
                cfg.save(update_fields=['mode','worker_enabled','autonomous_enabled','agora_enabled','updated_at'])
            backend.install_cutoff(created)
            backend.launch(created)
            pid=backend.ready(created)
            with transaction.atomic():
                created=AgoraSession.objects.select_for_update().get(pk=created.pk)
                now=timezone.now()
                if created.status!='starting' or now>=created.ends_at:raise SessionError('The startup window expired; the Agora remains paused.')
                actual=GovernorConfig.objects.select_for_update().get(pk=1)
                policy=GovernorConfig.objects.values().get(pk=1)
                protected=[key for key in snapshot if key not in ['mode','worker_enabled','autonomous_enabled','agora_enabled','updated_at']]
                if actual.mode!='paused' or actual.worker_enabled or actual.autonomous_enabled or actual.agora_enabled or any(policy[k]!=snapshot[k] for k in protected):
                    raise SessionError('Owner controls changed during startup; the Agora remains paused.')
                actual.mode='manual';actual.worker_enabled=actual.autonomous_enabled=actual.agora_enabled=True
                if activities_enabled is not None:actual.activities_enabled=activities_enabled
                actual.save(update_fields=['mode','worker_enabled','autonomous_enabled','agora_enabled','activities_enabled','updated_at'])
                created.status='running';created.worker_pid=pid;created.save(update_fields=['status','worker_pid'])
                governor.log('agora_session_started','Owner started a timed Agora window; choices and resource admission remain voluntary and governed.',
                    session_id=str(created.pk),grant_id=created.allowance_id,ends_at=created.ends_at.isoformat(),duration_minutes=duration_minutes,
                    activities_enabled=actual.activities_enabled)
            # Reconnect only an already authorized, explicitly installed public
            # publisher. A feed outage must not change inference authorization.
            from studio.services import public_feed
            try:
                if public_feed.read_config().get('enabled'):public_feed.service('start')
            except public_feed.PublicationError as exc:
                governor.log('public_feed_unavailable','The Agora window opened; its public publisher could not reconnect.',error=str(exc))
            return created
    except BaseException as exc:
        if created:finish(created.pk,reason=str(exc),failed=True,backend=backend)
        raise


def worker_should_stop(identifier):
    session=AgoraSession.objects.filter(pk=identifier).first()
    return not session or session.status not in LIVE or timezone.now()>=session.ends_at


def describe(session):
    if not session:return None
    return {'id':str(session.pk),'status':session.status,'ends_at':session.ends_at.isoformat(),
        'finished_at':session.finished_at.isoformat() if session.finished_at else None,
        'duration_minutes':session.duration_minutes,'error':session.error,
        'live':session.status in LIVE and timezone.now()<session.ends_at,
        'used_seconds':session.allowance.used_seconds,'limit_seconds':session.allowance.limit_seconds,
        'requests':session.allowance.requests,'max_requests':session.allowance.max_requests}
