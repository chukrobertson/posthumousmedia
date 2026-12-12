"""Timed UI authorization, durable cutoff ownership and unchanged resource gates."""
import json
import uuid
from datetime import timedelta
from unittest import mock
from django.core.management import call_command
from django.test import TestCase,Client,override_settings
from django.utils import timezone
from studio.models import AgoraSession,GovernorConfig,GovernorState,ComputeAllowance,InferenceRequest,MemoryOperation,Persona
from studio.services import agora_sessions as sessions,governor as g,ollama,scheduler


class Backend:
    def __init__(self,fail=None):self.calls=[];self.fail=fail
    def step(self,name):
        self.calls.append(name)
        if self.fail==name:raise sessions.SessionError('Controlled service failure: '+name)
    def available(self):self.step('available')
    def install_cutoff(self,session):self.step('cutoff')
    def launch(self,session):
        self.step('launch')
        cfg=g.config()
        assert not any([cfg.worker_enabled,cfg.autonomous_enabled,cfg.agora_enabled])
    def ready(self,session):
        self.step('ready');GovernorState.objects.filter(pk=1).update(worker_pid=4321,worker_heartbeat=timezone.now());return 4321
    def stop(self,session):self.calls.append('stop');return []


@override_settings(GOVERNOR_ENABLED=True,OLLAMA_URL='http://127.0.0.1:9',MEMORY_AUTO_DISPATCH=False)
class TimedSessionTests(TestCase):
    def setUp(self):
        self.cfg=g.config();g.state()
        self.backend=Backend();self.token=uuid.uuid4()
        patch=mock.patch.object(ollama,'is_running',return_value=True);patch.start();self.addCleanup(patch.stop)
    def start(self):return sessions.start(120,self.token,backend=self.backend)
    def paused(self):
        cfg=g.config();self.assertEqual(cfg.mode,'paused')
        self.assertFalse(cfg.worker_enabled or cfg.autonomous_enabled or cfg.agora_enabled)

    def test_start_only_authorizes_after_cutoff_and_worker_ready_and_keeps_policy(self):
        before=GovernorConfig.objects.values().get(pk=1);session=self.start()
        self.assertEqual(self.backend.calls,['available','cutoff','launch','ready'])
        self.assertEqual(session.status,'running');self.assertEqual(session.allowance.limit_seconds,3600)
        self.assertEqual(session.allowance.max_requests,100)
        after=GovernorConfig.objects.values().get(pk=1)
        for k in before:
            if k not in ['mode','worker_enabled','autonomous_enabled','agora_enabled','updated_at']:self.assertEqual(before[k],after[k],k)
        self.assertFalse(MemoryOperation.objects.exists());self.assertFalse(InferenceRequest.objects.exists())

    def test_repeat_post_is_idempotent_and_different_post_cannot_overlap(self):
        first=self.start();calls=list(self.backend.calls)
        self.assertEqual(self.start().pk,first.pk);self.assertEqual(self.backend.calls,calls)
        with self.assertRaises(sessions.SessionError):sessions.start(30,uuid.uuid4(),backend=self.backend)
        self.assertEqual(ComputeAllowance.objects.count(),1)
        sessions.finish(first.pk,backend=self.backend)
        # Replaying an old successful submission cannot silently open another window.
        self.assertEqual(self.start().status,'stopped');self.assertEqual(ComputeAllowance.objects.count(),1)

    def test_start_failures_leave_no_authorization_and_retire_new_allowance(self):
        for point in ['cutoff','launch','ready']:
            with self.subTest(point=point):
                with self.assertRaises(sessions.SessionError):sessions.start(15,uuid.uuid4(),backend=Backend(point))
                self.paused();last=AgoraSession.objects.first()
                self.assertEqual(last.status,'failed');self.assertLessEqual(last.allowance.ends_at,timezone.now())
        self.assertFalse(InferenceRequest.objects.exists())

    def test_missing_background_manager_does_not_create_grant_or_change_controls(self):
        with self.assertRaises(sessions.SessionError):sessions.start(15,self.token,backend=Backend('available'))
        self.paused();self.assertFalse(AgoraSession.objects.exists());self.assertFalse(ComputeAllowance.objects.exists())

    def test_deadline_closes_gate_before_timer_even_with_older_unspent_grant(self):
        older=g.manual_grant(3600,requests=100,expires_minutes=240)
        session=self.start()
        self.assertEqual(g.allowance(g.config())[0].pk,session.allowance_id)
        later=session.ends_at+timedelta(seconds=1)
        self.assertIsNone(g.allowance(g.config(),instant=later)[0])
        self.assertIn('closed',g.independent_reason(g.config(),later,active_allowance=session.allowance_id))
        self.assertIn('does not own',g.independent_reason(g.config(),active_allowance=older.pk))
        with mock.patch('django.utils.timezone.now',return_value=later):
            self.assertTrue(sessions.worker_should_stop(session.pk))
            ended=sessions.finish(session.pk,reason='deadline',backend=self.backend)
        self.assertEqual(ended.status,'completed');self.paused()
        older.refresh_from_db();self.assertGreater(older.ends_at,later)

    def test_old_cutoff_and_old_pause_cannot_stop_successor_or_change_its_grant(self):
        first=self.start();sessions.finish(first.pk,backend=self.backend)
        second=sessions.start(30,uuid.uuid4(),backend=self.backend)
        sessions.finish(first.pk,reason='late_deadline',backend=self.backend)
        self.assertTrue(g.config().autonomous_enabled);second.refresh_from_db();self.assertEqual(second.status,'running')
        self.assertEqual(g.allowance(g.config())[0].pk,second.allowance_id)

    def test_owner_stop_preserves_histories_and_existing_thermal_recovery_state(self):
        persona=Persona.objects.create(name='Unchanged',slug='unchanged-session',persona_card='A prior identity.')
        GovernorState.objects.filter(pk=1).update(quiescence_required=True,quiet_samples=1,continuous_seconds=750)
        session=self.start();sessions.finish(session.pk,backend=self.backend)
        self.paused();state=g.state()
        self.assertTrue(state.quiescence_required);self.assertEqual(state.quiet_samples,1);self.assertEqual(state.continuous_seconds,750)
        persona.refresh_from_db();self.assertEqual(persona.persona_card,'A prior identity.')

    def test_thermal_and_gpu_contention_remain_effective_after_start(self):
        self.start();cfg=g.config();state=g.state();state.measured_at=timezone.now()
        state.telemetry={'gpu_temp_c':40,'cpu_temp_c':45,'gpu_util_percent':60,'vram_used_mb':2000,'vram_total_mb':12288,'ram_percent':30,'loaded_models':[]}
        self.assertIn('Competing GPU',g.hardware_reason(cfg,state))
        state.gpu_paused=True;self.assertIn('Thermal',g.hardware_reason(cfg,state))

    def test_gaming_and_existing_connected_worker_are_not_bypassed(self):
        self.cfg.mode='gaming';self.cfg.save()
        with self.assertRaises(sessions.SessionError):self.start()
        self.cfg.mode='paused';self.cfg.save()
        from studio.services.coordination import host_lock
        with host_lock('studio-scheduler',timeout=0):
            with self.assertRaises(sessions.SessionError):self.start()
        self.assertFalse(AgoraSession.objects.exists())

    def test_duration_validation_and_unauthorized_requests_do_not_launch_anything(self):
        for value in [0,1,10000,True,'120']:
            with self.assertRaises(sessions.SessionError):sessions.start(value,self.token,backend=self.backend)
        self.assertEqual(self.client.get('/agora/session/start/').status_code,405)
        self.assertEqual(self.client.post('/agora/session/start/',{'duration_minutes':120,'request_id':str(self.token)},REMOTE_ADDR='198.51.100.8').status_code,403)
        csrf=Client(enforce_csrf_checks=True)
        self.assertEqual(csrf.post('/agora/session/start/',{'duration_minutes':120,'request_id':str(self.token)}).status_code,403)
        self.assertFalse(ComputeAllowance.objects.exists())

    def test_start_and_pause_work_through_owner_ui(self):
        with mock.patch.object(sessions,'SystemdBackend',return_value=self.backend):
            r=self.client.post('/agora/session/start/',{'duration_minutes':30,'request_id':str(self.token)})
            self.assertRedirects(r,'/agora/live/')
            session=AgoraSession.objects.get(pk=self.token)
            self.assertContains(self.client.get('/agora/live/'),'Pause Agora now')
            r=self.client.post(f'/agora/session/{session.pk}/stop/')
            self.assertEqual(r.status_code,302)
        self.paused();session.refresh_from_db();self.assertEqual(session.status,'stopped')

    def test_reading_controls_and_status_never_starts_work_and_status_is_read_only(self):
        with mock.patch.object(sessions,'start') as launch,mock.patch.object(ollama,'chat_stream') as chat:
            self.assertContains(self.client.get('/agora/live/'),'Start Agora')
            self.assertContains(self.client.get('/governor/'),'Duration')
            before=GovernorConfig.objects.values().get(pk=1)
            for _ in range(2):self.assertEqual(self.client.get('/agora/session/status/').json(),{'session':None})
            self.assertEqual(GovernorConfig.objects.values().get(pk=1),before)
        launch.assert_not_called();chat.assert_not_called();self.assertFalse(AgoraSession.objects.exists())

    def test_global_pause_and_gaming_end_managed_session(self):
        for action in ['pause','gaming']:
            with self.subTest(action=action),mock.patch.object(sessions,'SystemdBackend',return_value=self.backend):
                if action=='gaming':g.config().__class__.objects.filter(pk=1).update(mode='paused')
                session=sessions.start(15,uuid.uuid4(),backend=self.backend)
                r=self.client.post('/governor/control/'+action+'/');self.assertEqual(r.status_code,302)
                session.refresh_from_db();self.assertEqual(session.status,'stopped')
                self.assertFalse(g.config().autonomous_enabled)

    def test_worker_exit_always_pauses_its_window_even_on_scheduler_error(self):
        session=self.start()
        with mock.patch.object(scheduler,'recover'),mock.patch.object(scheduler,'step',side_effect=RuntimeError('Controlled worker failure')):
            with self.assertRaises(RuntimeError):call_command('studio_worker',agora_session=str(session.pk),once=True)
        self.paused();session.refresh_from_db();self.assertEqual(session.status,'stopped')

    def test_systemd_argv_has_own_timer_worker_deadline_and_no_shell(self):
        session=self.start();backend=sessions.SystemdBackend()
        with mock.patch('studio.services.agora_sessions.subprocess.run') as run:
            run.return_value.returncode=0;run.return_value.stdout='active';run.return_value.stderr=''
            backend.install_cutoff(session);backend.launch(session)
        args=[call.args[0] for call in run.call_args_list]
        self.assertIn('--unit='+session.cutoff_unit,args[0])
        self.assertTrue(any(a.startswith('--on-calendar=') for a in args[0]))
        self.assertIn('--timer-property=Persistent=yes',args[0])
        self.assertIn('--agora-session='+str(session.pk),args[-1])
        self.assertTrue(any(a.startswith('--property=RuntimeMaxSec=') for a in args[-1]))
        self.assertFalse(any(call.kwargs.get('shell') for call in run.call_args_list))

    def test_expired_window_cleanup_after_restart_does_not_authorize_anything(self):
        session=self.start()
        later=session.ends_at+timedelta(seconds=5)
        with mock.patch('django.utils.timezone.now',return_value=later),mock.patch.object(sessions,'SystemdBackend',return_value=self.backend):
            call_command('agora_session','reap')
        self.paused();session.refresh_from_db();self.assertEqual(session.status,'completed')
        self.assertFalse(InferenceRequest.objects.exists())
