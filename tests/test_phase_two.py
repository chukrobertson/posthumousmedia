"""Governor hardware/clock contracts and Agora delivery/action invariants."""
import io
import json
from datetime import datetime,timedelta,timezone as utc
from unittest import mock
from django.core.management import call_command
from django.test import TestCase,override_settings,Client
from studio.models import (Persona,PersonaContinuityCard,ConservedEncounter,GovernorConfig,GovernorState,
    ComputeAllowance,InferenceRequest,MemoryOperation,StudioActivity,AgoraThread,AgoraPost,
    AgoraInvitation,AgoraParticipant,AgoraOpportunity,AgoraDelivery)
from studio.services import (governor as g,telemetry,agora,scheduler,memory_engine as engine,
    conservation,experimental_forks,ollama)
from studio.services.coordination import host_lock,ResourceBusy


class Clock:
    def __init__(self):self.value=datetime(2026,3,8,7,0,tzinfo=utc.utc);self.counter=100.
    def now(self):return self.value
    def monotonic(self):return self.counter
    def advance(self,seconds):self.value+=timedelta(seconds=seconds);self.counter+=seconds
    def sleep(self,seconds):self.advance(max(1,seconds))


@override_settings(GOVERNOR_ENABLED=True,MEMORY_AUTO_DISPATCH=False,OLLAMA_URL='http://127.0.0.1:9')
class PhaseTwoBase(TestCase):
    def setUp(self):
        self.clock=Clock();self.gpu=40;self.cpu=45;self.util=0;self.missing=None
        for target,method in [('django.utils.timezone.now',self.clock.now),
            ('studio.services.governor.time.monotonic',self.clock.monotonic),
            ('studio.services.governor.time.sleep',self.clock.sleep),
            ('studio.services.telemetry.sample',self.sample),
            ('studio.services.ollama._gpu_placement',lambda model:{'model':model,'size_bytes':100,'vram_bytes':100,'evidence':'mock measured GPU for admission tests'})]:
            patch=mock.patch(target,side_effect=method);patch.start();self.addCleanup(patch.stop)
        self.cfg=g.config();self.cfg.weekdays=list(range(7));self.cfg.save()
        self.state=g.state()
    def sample(self,previous=None):
        data={'observed_at':self.clock.now().isoformat(),'gpu_temp_c':self.gpu,'cpu_temp_c':self.cpu,
            'gpu_util_percent':self.util,'cpu_percent':10,'ram_percent':30,'vram_used_mb':2000,
            'vram_total_mb':12288,'gpu_power_w':None,'loaded_models':[{'name':'shared-model'}],
            'sources':{'gpu':'mock measured'},'errors':{},'exclusive_model_ownership':'unproven'}
        if self.missing:data[self.missing]=None
        return data
    def actor(self,name='Ada'):
        p=Persona.objects.create(name=name,slug=name.lower().replace(' ','-'),persona_card='A distinct inherited identity for '+name,status='ready')
        PersonaContinuityCard.objects.create(persona=p,version=4,summary='An unresolved inherited interpretation.')
        AgoraParticipant.objects.create(persona=p,enabled=True)
        return p
    def authorize(self,mode='scheduled'):
        self.cfg.mode=mode;self.cfg.worker_enabled=True;self.cfg.autonomous_enabled=True;self.cfg.agora_enabled=True;self.cfg.save()
    def auto(self,actor=None,kind='appearance'):
        return engine.operation(actor or self.actor(),kind,autonomous=True)


class WindowTests(PhaseTwoBase):
    def test_default_policy_is_ready_but_not_authorized(self):
        self.assertEqual(self.cfg.mode,'paused');self.assertFalse(self.cfg.worker_enabled)
        self.assertFalse(self.cfg.autonomous_enabled);self.assertFalse(self.cfg.agora_enabled)
        self.assertEqual(self.cfg.timezone,'America/New_York')
        self.assertEqual(self.cfg.cooldown_seconds,30);self.assertEqual(self.cfg.nightly_seconds,3600)
        self.assertEqual(self.cfg.autonomous_request_seconds,300)
        self.assertEqual((self.cfg.gpu_pause_c,self.cfg.gpu_resume_c,self.cfg.cpu_pause_c,self.cfg.cpu_resume_c),(75,60,80,65))
    def test_spring_window_opens_at_local_three(self):
        start=datetime(2026,3,8,7,tzinfo=utc.utc)
        self.assertIsNone(g.window(self.cfg,start-timedelta(seconds=1))[0])
        current,_=g.window(self.cfg,start);self.assertEqual(current['end']-current['start'],timedelta(hours=4))
        self.assertIsNone(g.window(self.cfg,current['end'])[0])
    def test_fall_window_uses_local_three_after_clock_change(self):
        current,_=g.window(self.cfg,datetime(2026,11,1,8,tzinfo=utc.utc))
        self.assertEqual(current['start'],datetime(2026,11,1,8,tzinfo=utc.utc))
        self.assertEqual(current['end'],datetime(2026,11,1,12,tzinfo=utc.utc))
    def test_configured_window_across_dst_measures_real_elapsed_time(self):
        self.cfg.window_start='01:00';self.cfg.window_end='04:00'
        spring,_=g.window(self.cfg,datetime(2026,3,8,6,tzinfo=utc.utc))
        fall,_=g.window(self.cfg,datetime(2026,11,1,5,tzinfo=utc.utc))
        self.assertEqual(spring['end']-spring['start'],timedelta(hours=2))
        self.assertEqual(fall['end']-fall['start'],timedelta(hours=4))
    def test_nonexistent_time_normalizes_forward(self):
        self.cfg.window_start='02:30';self.cfg.window_end='04:00'
        self.assertIsNone(g.window(self.cfg,datetime(2026,3,8,7,29,tzinfo=utc.utc))[0])
        current,_=g.window(self.cfg,datetime(2026,3,8,7,30,tzinfo=utc.utc))
        self.assertEqual(current['start'],datetime(2026,3,8,7,30,tzinfo=utc.utc))
    def test_overnight_window_belongs_to_opening_weekday(self):
        self.cfg.window_start='22:00';self.cfg.window_end='02:00';self.cfg.weekdays=[0]
        current,_=g.window(self.cfg,datetime(2026,3,10,5,tzinfo=utc.utc))
        self.assertIn('2026-03-09',current['key'])
        self.assertIsNone(g.window(self.cfg,datetime(2026,3,11,5,tzinfo=utc.utc))[0])
    def test_missed_windows_have_no_debt_and_budgets_do_not_reset_within_window(self):
        self.authorize();grant,_=g.allowance(self.cfg,create=True);grant.used_seconds=100;grant.save()
        again,_=g.allowance(self.cfg,create=True);self.assertEqual(again.pk,grant.pk);self.assertEqual(again.used_seconds,100)
        self.clock.advance(3*86400);later,_=g.allowance(self.cfg,create=True)
        self.assertEqual(later.used_seconds,0);self.assertEqual(ComputeAllowance.objects.count(),2)
    def test_manual_mode_requires_an_explicit_bounded_grant(self):
        self.authorize('manual');self.assertIn('grant',g.independent_reason(self.cfg))
        grant=g.manual_grant(120,requests=2);self.assertEqual(g.independent_reason(self.cfg),'')
        grant.requests=2;grant.save();self.assertIn('grant',g.independent_reason(self.cfg))
        with self.assertRaises(ValueError):g.manual_grant(3601)


class AdmissionTests(PhaseTwoBase):
    def test_human_computation_works_while_independence_is_paused(self):
        with g.inference('model','chat') as checkpoint:self.clock.advance(2);checkpoint()
        request=InferenceRequest.objects.get();self.assertEqual(request.status,'completed')
        self.assertFalse(request.autonomous);self.assertAlmostEqual(request.elapsed_seconds,2)
    def test_unavailable_telemetry_fails_closed_before_any_model_admission(self):
        self.missing='gpu_temp_c';self.cfg.human_wait_seconds=1;self.cfg.save()
        with self.assertRaises(g.Deferred):
            with g.inference('model','chat'):self.fail('must not admit')
        self.assertEqual(InferenceRequest.objects.get().status,'deferred')
    def test_stale_telemetry_is_not_an_actual_current_measurement(self):
        s=g.refresh_telemetry();self.clock.advance(16)
        self.assertIn('stale',g.hardware_reason(self.cfg,s))
    def test_hysteresis_requires_both_resume_thresholds(self):
        self.gpu=76;self.cpu=81;s=g.refresh_telemetry(force=True)
        self.assertTrue(s.gpu_paused and s.cpu_paused)
        self.clock.advance(5);self.gpu=70;self.cpu=70;s=g.refresh_telemetry(force=True)
        self.assertTrue(s.gpu_paused and s.cpu_paused)
        self.clock.advance(5);self.gpu=60;self.cpu=65;s=g.refresh_telemetry(force=True)
        self.assertFalse(s.gpu_paused or s.cpu_paused)
    def test_heat_during_inference_stops_only_studio_and_requires_quiet_observation(self):
        with self.assertRaises(g.Deferred):
            with g.inference('model','chat') as checkpoint:
                self.clock.advance(5);self.gpu=76;checkpoint()
        self.assertEqual(InferenceRequest.objects.get().status,'stopped')
        self.assertTrue(g.state().quiescence_required)
    def test_cooldown_applies_between_individual_requests(self):
        with g.inference('model','chat'):self.clock.advance(2)
        first=InferenceRequest.objects.get()
        with g.inference('model','chat'):self.clock.advance(1)
        second=InferenceRequest.objects.order_by('id').last()
        self.assertGreaterEqual(second.started_at-first.finished_at,timedelta(seconds=30))
        self.assertEqual(second.elapsed_seconds,1)
    def test_slow_completion_logging_does_not_shorten_recorded_cooldown(self):
        log=g.log
        def slow_log(kind,*args,**kwargs):
            if kind=='inference_finished':self.clock.advance(2)
            return log(kind,*args,**kwargs)
        with mock.patch.object(g,'log',side_effect=slow_log):
            with g.inference('first','chat'):self.clock.advance(1)
        first=InferenceRequest.objects.get()
        self.assertEqual(g.state().cooldown_until,first.finished_at+timedelta(seconds=30))
        with g.inference('second','chat'):self.clock.advance(1)
        second=InferenceRequest.objects.order_by('id').last()
        self.assertGreaterEqual(second.started_at-first.finished_at,timedelta(seconds=30))
    def test_extended_cooling_is_persisted(self):
        self.cfg.cooling_after_seconds=10;self.cfg.cooling_break_seconds=300;self.cfg.save()
        with self.assertRaises(g.Deferred):
            with g.inference('model','chat') as checkpoint:self.clock.advance(10);checkpoint()
        self.assertEqual((g.state().cooling_until-self.clock.now()).total_seconds(),300)
        self.assertEqual(g.state().continuous_seconds,0)
    def test_concurrent_request_cannot_take_same_host_lease(self):
        self.cfg.human_wait_seconds=1;self.cfg.save()
        with g.inference('first','chat'):
            with self.assertRaises(g.Deferred):
                with g.inference('second','chat'):self.fail('overlap')
            self.assertEqual(InferenceRequest.objects.filter(status='running').count(),1)
    def test_allowance_accounts_each_call_and_prevents_new_calls_after_exhaustion(self):
        self.authorize();self.cfg.nightly_seconds=5;self.cfg.save();op=self.auto()
        with g.operation_scope(op):
            with g.inference('model','chat'):self.clock.advance(4)
            with self.assertRaises(g.Deferred):
                with g.inference('model','chat') as checkpoint:self.clock.advance(2);checkpoint()
            with self.assertRaises(g.Deferred):
                with g.inference('model','chat'):self.fail('budget exhausted')
        grant=ComputeAllowance.objects.get();self.assertEqual(grant.used_seconds,6);self.assertEqual(grant.requests,2)
    def test_last_permitted_manual_request_can_finish_but_next_request_cannot_start(self):
        self.authorize('manual');grant=g.manual_grant(30,requests=1);op=self.auto()
        with g.operation_scope(op):
            with g.inference('model','chat') as checkpoint:self.clock.advance(2);checkpoint()
            with self.assertRaises(g.Deferred):
                with g.inference('model','chat'):self.fail('request grant exhausted')
        self.assertEqual(InferenceRequest.objects.filter(status='completed').count(),1)
        self.assertEqual(g.independent_reason(self.cfg,active_allowance=grant.pk,allow_exhausted=True),'')

    def test_autonomous_window_end_cancels_current_request(self):
        self.authorize();self.clock.value=datetime(2026,3,8,10,59,59,tzinfo=utc.utc);op=self.auto()
        with self.assertRaises(g.Deferred):
            with g.operation_scope(op),g.inference('model','chat') as checkpoint:self.clock.advance(2);checkpoint()
    def test_human_waiter_preempts_autonomous_call(self):
        self.authorize();op=self.auto()
        with self.assertRaises(g.Deferred):
            with g.operation_scope(op),g.inference('model','chat') as checkpoint:
                InferenceRequest.objects.create(model='human',endpoint='chat',expires_at=self.clock.now()+timedelta(seconds=90),owner_pid=1,owner_boot='test')
                self.clock.advance(.3);checkpoint()
        self.assertEqual(InferenceRequest.objects.filter(autonomous=True).get().status,'stopped')
    def test_manual_owner_memory_priority_signal_preempts_auto(self):
        self.authorize();op=self.auto()
        with self.assertRaises(g.Deferred):
            with g.operation_scope(op),g.inference('model','chat') as checkpoint:
                g.signal_human_priority();self.clock.advance(.3);checkpoint()
    def test_gaming_never_unloads_shared_models_or_restarts_service(self):
        with mock.patch('requests.post') as post,mock.patch('subprocess.run') as command:
            message=g.gaming();post.assert_not_called();command.assert_not_called()
        self.assertIn('no model was unloaded',message)
        with self.assertRaises(g.Deferred):
            with g.inference('model','chat'):self.fail('gaming')
    def test_quiet_verification_needs_two_spaced_samples(self):
        g.refresh_telemetry();s=g.state();s.quiescence_required=True;s.save()
        self.clock.advance(5);self.assertEqual(g.refresh_telemetry(force=True).quiet_samples,1)
        self.assertEqual(g.refresh_telemetry(force=True).quiet_samples,1)
        self.clock.advance(5);self.assertFalse(g.refresh_telemetry(force=True).quiescence_required)
    def test_frequent_forced_observations_do_not_starve_quiet_verification(self):
        s=g.state();s.quiescence_required=True;s.save()
        self.clock.advance(5);self.assertEqual(g.refresh_telemetry(force=True).quiet_samples,1)
        for _ in range(5):
            self.clock.advance(1);g.refresh_telemetry(force=True)
        self.assertFalse(g.state().quiescence_required)
    def test_stale_gap_requires_a_new_pair_of_quiet_observations(self):
        s=g.state();s.quiescence_required=True;s.save()
        self.clock.advance(5);g.refresh_telemetry(force=True)
        self.clock.advance(16)
        self.assertTrue(g.refresh_telemetry(force=True).quiescence_required)
        self.clock.advance(5);self.assertFalse(g.refresh_telemetry(force=True).quiescence_required)
    def test_busy_missing_or_hot_reading_resets_quiet_pair_without_relaxing_limits(self):
        for condition in ['busy','missing','hot']:
            with self.subTest(condition=condition):
                self.gpu=40;self.util=0;self.missing=None
                s=g.state();s.quiescence_required=True;s.quiet_samples=0;s.quiet_observed_at=None;s.gpu_paused=False;s.save()
                self.clock.advance(5);self.assertEqual(g.refresh_telemetry(force=True).quiet_samples,1)
                if condition=='busy':self.util=11
                elif condition=='missing':self.missing='gpu_temp_c'
                else:self.gpu=75
                self.clock.advance(1);s=g.refresh_telemetry(force=True)
                self.assertTrue(s.quiescence_required);self.assertEqual(s.quiet_samples,0)
                self.gpu=40;self.util=0;self.missing=None
                self.clock.advance(1);self.assertTrue(g.refresh_telemetry(force=True).quiescence_required)
                self.clock.advance(5);self.assertFalse(g.refresh_telemetry(force=True).quiescence_required)
    def test_stale_and_future_readings_cannot_clear_recovery_or_poison_the_cache(self):
        for seconds in [-16,1]:
            with self.subTest(seconds=seconds):
                s=g.state();s.quiescence_required=True;s.quiet_samples=0;s.quiet_observed_at=None;s.save()
                sampled=self.sample();sampled['observed_at']=(self.clock.now()+timedelta(seconds=seconds)).isoformat()
                with mock.patch.object(telemetry,'sample',return_value=sampled):s=g.refresh_telemetry(force=True)
                self.assertTrue(s.quiescence_required);self.assertEqual(s.quiet_samples,0)
                self.assertTrue(g.hardware_reason(self.cfg,s))
                self.assertTrue(g.status()['telemetry_stale'])
                # A future cached timestamp must not prevent a new observation.
                fresh=g.refresh_telemetry()
                self.assertEqual(fresh.measured_at,self.clock.now())
    def test_recovery_clears_with_resident_model_and_expired_cooldown_under_quiet_conditions(self):
        old=InferenceRequest.objects.create(model='shared-model',endpoint='chat',status='running',owner_pid=999999,
            owner_boot='old',expires_at=self.clock.now(),started_at=self.clock.now()-timedelta(seconds=4))
        g.recover_requests();recovered=self.clock.now()
        with g.inference('shared-model','chat'):self.clock.advance(1)
        current=InferenceRequest.objects.order_by('id').last();old.refresh_from_db()
        self.assertGreaterEqual(current.started_at-recovered,timedelta(seconds=30))
        self.assertFalse(g.state().quiescence_required);self.assertEqual(current.status,'completed')
        self.assertEqual(old.accounting,'estimated_recovery_hold')
        self.assertEqual(g.state().telemetry['loaded_models'],[{'name':'shared-model'}])
    def test_restart_recovery_preserves_debit_without_double_charge(self):
        self.authorize();grant,_=g.allowance(self.cfg,create=True);grant.used_seconds=20;grant.save()
        s=g.state();s.continuous_seconds=20;s.save()
        request=InferenceRequest.objects.create(model='model',endpoint='chat',autonomous=True,allowance=grant,
            status='running',owner_pid=999999,owner_boot='old',expires_at=self.clock.now(),
            started_at=self.clock.now()-timedelta(seconds=120),accounted_seconds=20)
        g.recover_requests();request.refresh_from_db();grant.refresh_from_db()
        self.assertEqual(grant.used_seconds,120);self.assertEqual(g.state().continuous_seconds,120)
        self.assertEqual(request.accounting,'estimated_recovery_hold');self.assertTrue(g.state().quiescence_required)
        g.recover_requests();grant.refresh_from_db();self.assertEqual(grant.used_seconds,120)
    def test_multi_call_operation_deadline_includes_waiting(self):
        self.authorize();self.cfg.autonomous_request_seconds=5;self.cfg.save();op=self.auto()
        with g.operation_scope(op):
            with g.inference('model','chat'):self.clock.advance(3)
            with self.assertRaises(g.Deferred):
                with g.inference('model','chat'):self.fail('deadline must stop continuation')
        self.assertEqual(InferenceRequest.objects.filter(status='completed').count(),1)
    @mock.patch.object(ollama,'stream_events')
    def test_disabled_social_policy_stops_before_any_provider_request(self, transport):
        self.authorize();actor=self.actor();self.cfg.agora_enabled=False;self.cfg.save()
        op=engine.operation(actor,'agora',autonomous=True)
        with self.assertRaises(g.Deferred):
            with g.operation_scope(op):ollama.chat([{'role':'user','content':'An optional opportunity'}])
        transport.assert_not_called()
        self.assertFalse(InferenceRequest.objects.filter(status='running').exists())
    @mock.patch.object(ollama,'stream_events')
    def test_introspection_reenters_admission_on_all_three_functional_turns(self, transport):
        actor=self.actor();op=engine.operation(actor,'introspect',publish=False)
        outputs=['A deliberating uncertainty.','A conserving qualification.',json.dumps({'decision':'no_change','summary':None,'reason':'No revision needed.','unresolved':[],'disagreements':[]})]
        transport.side_effect=lambda *args,**kwargs:iter([{'message':{'content':outputs.pop(0)},'done':True}])
        engine.process_operation(op,human=True)
        self.assertEqual(op.status,'no_change',op.error)
        requests=list(InferenceRequest.objects.order_by('id'));self.assertEqual(len(requests),3)
        self.assertTrue(all(r.operation_id==op.pk for r in requests))
        self.assertGreaterEqual(requests[2].started_at-requests[1].finished_at,timedelta(seconds=30))

    @mock.patch.object(ollama,'stream_events')
    def test_native_tool_continuations_reenter_gate_and_cooldown(self, transport):
        actor=self.actor();source=ConservedEncounter.objects.create(persona=actor,source_key='own',kind='event',label='Own',output_text='An open question.')
        op=engine.begin_invocation(actor,'appearance')
        results=[{'message':{'tool_calls':[{'function':{'name':'record','arguments':{'id':source.pk,'kind':'encounter'}}}]},'done':True},
                 {'message':{'content':'I retain uncertainty.'},'done':True}]
        def packets(*args,**kwargs):self.clock.advance(1);yield results.pop(0)
        transport.side_effect=packets
        text=engine.controlled_reply(op,[{'role':'system','content':'A distinct voice'},{'role':'user','content':'Examine an open question.'}],'test')
        self.assertEqual(text,'I retain uncertainty.')
        requests=list(InferenceRequest.objects.order_by('id'));self.assertEqual(len(requests),2)
        self.assertGreaterEqual(requests[1].started_at-requests[0].finished_at,timedelta(seconds=30))
        self.assertIn('An open question.',json.dumps(op.context[-1]['messages']))
    @mock.patch.object(ollama,'stream_events')
    def test_nonstreaming_chat_and_embedding_use_same_interruptible_gate(self, transport):
        transport.side_effect=[iter([{'message':{'content':'A reply'},'done':True}]),iter([{'embeddings':[[.1,.2]]}])]
        self.assertEqual(ollama.chat([{'role':'user','content':'Speak'}]),'A reply')
        self.assertEqual(ollama.embed('A text'),[.1,.2])
        self.assertEqual(list(InferenceRequest.objects.order_by('id').values_list('endpoint',flat=True)),['chat','embed'])
        self.assertTrue(transport.call_args.kwargs['single_response'])


def action(choice='none',body='',target=None,recipient=None,invitation=None):
    return json.dumps({'action':choice,'body':body,'target_post':target,'recipient_id':recipient,'invitation_id':invitation,'reason':'An optional recorded choice.'})


class SocialBase(PhaseTwoBase):
    def setUp(self):
        super().setUp();self.a=self.actor('Anam');self.b=self.actor('Aristotle');self.c=self.actor('Observer')
        self.post=agora.publish_human('What remains uncertain?',recipient_ids=[self.a.pk,self.b.pk])
    def run_action(self,choice='none',body='',target=None,recipient=None,invitation=None,auto=False):
        op=agora.opportunity(self.a,trigger=self.post,autonomous=auto)
        with mock.patch.object(ollama,'chat_stream',return_value=iter([action(choice,body,target,recipient,invitation)])):agora.process(op)
        op.refresh_from_db();return op

class AgoraTests(SocialBase):
    def test_reply_elsewhere_does_not_mark_offered_invitation_answered(self):
        other=agora.publish_human('Another available topic.',parent=self.post)
        invite=AgoraInvitation.objects.get(post=self.post,recipient=self.a)
        op=self.run_action('reply','I address the other topic.',target=other.pk,invitation=invite.pk)
        self.assertEqual(op.status,'succeeded',op.error)
        invite.refresh_from_db();self.assertEqual(invite.status,'pending')
        published=AgoraPost.objects.get(pk=op.result['post_id'])
        self.assertEqual(published.parent_id,other.pk)
        self.assertEqual(op.agora_opportunity.responded_to_id,other.pk)

    def test_reply_to_invited_post_marks_that_invitation_answered(self):
        invite=AgoraInvitation.objects.get(post=self.post,recipient=self.a)
        op=self.run_action('reply','I address the offered question.',target=self.post.pk,invitation=invite.pk)
        self.assertEqual(op.status,'succeeded',op.error)
        invite.refresh_from_db();self.assertEqual(invite.status,'responded')

    def test_a_private_inquiry_from_an_old_model_is_not_reused_after_model_correction(self):
        op=agora.opportunity(self.a,trigger=self.post,model='gemma4:e2b')
        old=engine.queue_private_introspection(op,'An open question.')
        op.model='gemma4:12b';op.save(update_fields=['model'])
        new=engine.queue_private_introspection(op,'An open question.')
        self.assertNotEqual(old.pk,new.pk);self.assertEqual(new.model,'gemma4:12b')
        self.assertEqual(engine.queue_private_introspection(op,'An open question.').pk,new.pk)

    def test_explicit_resume_uses_current_project_model_and_preserves_old_attempt(self):
        from studio.models import AppSetting
        AppSetting.objects.update_or_create(key='model',defaults={'value':'gemma4:12b'})
        op=agora.opportunity(self.a,trigger=self.post,model='gemma4:e2b')
        op.status='deferred';op.result={'partial_text':'An earlier attempt.'};op.save()
        agora.resume(op)
        self.assertEqual(op.model,'gemma4:12b')
        self.assertEqual(op.trace[-1]['prior_model'],'gemma4:e2b')
        self.assertEqual(op.trace[-1]['prior_result']['partial_text'],'An earlier attempt.')

    def test_deferred_private_inquiry_does_not_hold_later_conservator_work(self):
        private=engine.operation(self.a,'introspect',publish=False)
        engine.defer(private,'Private work retained for later.')
        op=self.run_action('reply','An ordinary contribution.',target=self.post.pk)
        cons=MemoryOperation.objects.get(kind='consolidate',encounter_id=op.result['encounter_id'])
        self.assertIn(cons.pk,engine.runnable_operations().values_list('pk',flat=True))
        result=json.dumps({'decision':'no_change','summary':None,'reason':'No revision is needed.','unresolved':[],'disagreements':[]})
        with mock.patch.object(ollama,'chat_stream',return_value=iter([result])):engine.process_operation(cons,human=True)
        self.assertEqual(cons.status,'no_change',cons.error)
        private.refresh_from_db();self.assertEqual(private.status,'deferred')
    def test_private_introspection_is_queued_without_blocking_social_publication(self):
        op=agora.opportunity(self.a,trigger=self.post,owner_request='Please give a brief reply.')
        responses=[iter([json.dumps({'tool':'introspect','arguments':{'question':'A private question'}})]),
            iter([action('reply','A brief contribution.',target=self.post.pk)])]
        with mock.patch.object(ollama,'chat_stream',side_effect=responses) as inference, mock.patch.object(engine,'process_operation') as private:
            agora.process(op,human=True)
        private.assert_not_called();self.assertEqual(inference.call_count,2)
        self.assertEqual(op.status,'succeeded',op.error)
        child=MemoryOperation.objects.get(kind='introspect',parameters__initiated_by=op.pk)
        self.assertEqual(child.status,'queued');self.assertFalse(child.parameters['publish'])
        self.assertEqual(child.context,[]);self.assertEqual(engine.queue_private_introspection(op,'Another question').pk,child.pk)
        self.assertIn('CURRENT OWNER REQUEST',json.dumps(op.context))
        self.assertTrue(AgoraPost.objects.filter(operation=op).exists())
    def test_directed_request_is_owner_only_and_address_schema_excludes_self(self):
        with self.assertRaises(ValueError):agora.opportunity(self.a,autonomous=True,owner_request='A directed instruction.')
        op=agora.opportunity(self.a,trigger=self.post,owner_request='Please reply.')
        agora.messages(op);schema=agora.action_schema(op)['oneOf'][0]['properties']
        self.assertNotIn(self.a.pk,schema['recipient_id']['enum'])
        self.assertIn(None,schema['recipient_id']['enum']);self.assertIn(self.b.pk,schema['recipient_id']['enum'])
        self.assertIn('none',schema['action']['enum']);self.assertIn('decline',schema['action']['enum'])
        self.assertEqual(agora.opportunity(self.b,trigger=self.post).parameters['owner_request'],'')
    def test_spent_tools_are_removed_from_declarations_and_format_with_none_still_valid(self):
        conservation.configure_production(self.a,max_tool_calls=1)
        op=agora.opportunity(self.a,trigger=self.post);calls=[]
        def response(messages,*args,**kwargs):
            calls.append(kwargs)
            if len(calls)==1:
                self.assertTrue(kwargs['tools']);self.assertIn('oneOf',kwargs['response_format'])
                return iter([json.dumps({'tool':'search','arguments':{'query':'an unexamined question'}})])
            self.assertEqual(kwargs['tools'],[])
            self.assertNotIn('oneOf',kwargs['response_format'])
            self.assertIn('none',kwargs['response_format']['properties']['action']['enum'])
            self.assertIn('decline',kwargs['response_format']['properties']['action']['enum'])
            return iter([action()])
        with mock.patch.object(ollama,'chat_stream',side_effect=response):agora.process(op,human=True)
        self.assertEqual(op.status,'no_change',op.error)
        self.assertEqual(op.context[-1]['runtime_capabilities']['history_calls_remaining'],0)
        self.assertEqual(op.context[-1]['runtime_capabilities']['history_tools'],[])
        self.assertFalse(AgoraPost.objects.filter(operation=op).exists())
    def test_optional_introspection_continues_without_duplicating_stored_perspectives(self):
        from studio.services import recollection
        op=engine.begin_invocation(self.a,'appearance')
        options={'temperature':.2,'seed':20261210,'num_predict':768,'num_ctx':16384}
        op.parameters['inference_options']=options;op.save(update_fields=['parameters'])
        outputs=[json.dumps({'tool':'introspect','arguments':{'question':'What remains uncertain?'}}),
            'A'*3000,'B'*3000,json.dumps({'decision':'no_change','summary':None,'reason':'An open question.','unresolved':[],'disagreements':[]}),
            action('reply','I leave this question open.',target=self.post.pk)]
        with mock.patch.object(ollama,'chat_stream',side_effect=[iter([output]) for output in outputs]):
            text=engine.controlled_reply(op,[{'role':'system','content':'A distinct voice.'},{'role':'user','content':'Consider the question.'}],'appearance',allow_introspection=True,response_format=agora.action_schema())
        self.assertEqual(json.loads(text)['action'],'reply')
        child=MemoryOperation.objects.get(kind='introspect',parameters__initiated_by=op.pk)
        self.assertEqual(child.parameters['inference_options'],options)
        self.assertEqual([v['text'] for v in child.result['dialogue'][:2]],['A'*3000,'B'*3000])
        self.assertEqual(child.result['dialogue'][2]['text'],outputs[3])
        event=next(t for t in op.trace if t.get('event')=='tool')
        self.assertNotIn('dialogue',event['result']['result'])
        page=recollection.invoke(self.a,'record',event['result']['transcript'])
        self.assertGreater(page['total_chars'],6000)
        self.assertEqual(child.status,'no_change')
    def test_shared_cli_routes_agora_without_treating_it_as_a_continuity_revision(self):
        op=agora.opportunity(self.a,trigger=self.post)
        with self.assertRaises(ValueError):engine.process_operation(op,human=True)
        with mock.patch.object(ollama,'chat_stream',return_value=iter([action()])):
            call_command('memory_operations','run',id=op.pk,stdout=io.StringIO())
        op.refresh_from_db();self.assertEqual(op.status,'no_change')
        self.assertEqual(self.a.persona_cards.count(),1)

    def test_portable_provider_shape_keeps_runtime_publication_caps(self):
        self.assertNotIn('maxLength',agora.action_schema()['oneOf'][0]['properties']['body'])
        op=agora.opportunity(self.a,trigger=self.post)
        self.assertEqual(agora.validate_action(op,json.loads(action('post','x'*4000)))['body'],'x'*4000)
        with self.assertRaises(ValueError):agora.validate_action(op,json.loads(action('post','x'*4001)))
        data=json.loads(action());data['reason']='x'*501
        with self.assertRaises(ValueError):agora.validate_action(op,data)

    def test_publication_does_not_create_persona_experiences_or_delivery(self):
        self.assertEqual(ConservedEncounter.objects.count(),0);self.assertEqual(AgoraDelivery.objects.count(),0)
        self.assertEqual(AgoraInvitation.objects.count(),2)
        self.assertIsNone(self.post.author)
    def test_recipient_specific_invocation_and_no_duplicate_consolidation(self):
        op=self.run_action('reply','A tentative answer.',self.post.pk)
        self.assertEqual(op.status,'succeeded',op.error)
        self.assertEqual(self.a.encounters.count(),1);self.assertEqual(self.b.encounters.count(),0);self.assertEqual(self.c.encounters.count(),0)
        self.assertEqual(self.a.encounters.get().consolidation_operations.count(),1)
        post=AgoraPost.objects.get(operation=op);self.assertEqual(post.author,self.a)
        self.assertEqual(AgoraDelivery.objects.filter(recipient=self.a,post=self.post).count(),1)
        self.assertEqual(AgoraDelivery.objects.filter(recipient=self.b).count(),0)
        self.assertEqual(conservation.conserve_message(post.message).pk,post.encounter_id)
    def test_none_and_decline_are_valid_without_a_publication_or_revision(self):
        invite=AgoraInvitation.objects.get(recipient=self.a)
        op=self.run_action('decline',invitation=invite.pk)
        self.assertEqual(op.status,'no_change',op.error);invite.refresh_from_db();self.assertEqual(invite.status,'declined')
        self.assertEqual(AgoraPost.objects.count(),1);self.assertEqual(self.a.persona_cards.get().version,4)
        self.assertEqual(op.agora_opportunity.outcome,'decline');self.assertGreater(AgoraParticipant.objects.get(persona=self.a).next_eligible_at,self.clock.now())
    def test_optional_introspection_queues_existing_memory_job(self):
        op=self.run_action('introspect');child=MemoryOperation.objects.get(pk=op.result['introspection_operation_id'])
        self.assertEqual(child.kind,'introspect');self.assertEqual(child.status,'queued');self.assertFalse(child.parameters['publish'])
        self.assertEqual(AgoraPost.objects.count(),1)
    def test_accept_and_defer_are_supported(self):
        invite=AgoraInvitation.objects.get(recipient=self.a)
        first=self.run_action('accept',invitation=invite.pk);invite.refresh_from_db();self.assertEqual(invite.status,'accepted')
        later=self.run_action('defer',invitation=invite.pk);invite.refresh_from_db();self.assertEqual(invite.status,'deferred')
        self.assertGreater(invite.next_eligible_at,self.clock.now());self.assertEqual(later.status,'no_change')
    def test_question_addresses_one_persona_without_delivering_it(self):
        op=self.run_action('question','Would you distinguish these?',recipient=self.b.pk)
        self.assertEqual(op.status,'succeeded',op.error);post=AgoraPost.objects.get(operation=op)
        self.assertTrue(AgoraInvitation.objects.filter(post=post,recipient=self.b).exists())
        self.assertEqual(self.b.encounters.count(),0);self.assertEqual(AgoraDelivery.objects.filter(recipient=self.b).count(),0)
    @mock.patch.object(ollama,'stream_events')
    def test_last_admitted_manual_grant_can_publish_its_already_computed_reply(self, transport):
        self.authorize('manual');g.manual_grant(60,requests=1)
        transport.return_value=iter([{'message':{'content':action('reply','An ordinary response.',target=self.post.pk)},'done':True}])
        op=agora.opportunity(self.a,trigger=self.post,autonomous=True)
        agora.process(op)
        self.assertEqual(op.status,'succeeded',op.error)
        self.assertTrue(AgoraPost.objects.filter(operation=op).exists())

    def test_owner_can_run_a_queued_autonomous_opportunity_while_paused(self):
        op=agora.opportunity(self.a,trigger=self.post,autonomous=True)
        with mock.patch.object(ollama,'chat_stream',return_value=iter([action()])):agora.process(op,human=True)
        self.assertEqual(op.status,'no_change',op.error)
        self.assertFalse(op.parameters['autonomous'])
        self.assertTrue(any(t.get('event')=='owner_override' for t in op.trace))

    def test_same_operation_cannot_publish_twice(self):
        op=self.run_action('post','An ordinary observation.')
        with mock.patch.object(ollama,'chat_stream') as model:agora.process(op)
        model.assert_not_called();self.assertEqual(AgoraPost.objects.filter(operation=op).count(),1)
    def test_forged_target_or_settings_action_fails_without_publication(self):
        for data in [action('reply','A reply',9999),json.dumps({'action':'set_governor','seconds':99999})]:
            op=agora.opportunity(self.a,trigger=self.post)
            with mock.patch.object(ollama,'chat_stream',return_value=iter([data])):agora.process(op)
            self.assertEqual(op.status,'failed');self.assertFalse(AgoraPost.objects.filter(operation=op).exists())
        self.assertFalse(g.config().autonomous_enabled)
    def test_foreign_invitation_cannot_be_bound_to_another_actor(self):
        invite=AgoraInvitation.objects.get(recipient=self.b)
        with self.assertRaises(ValueError):agora.opportunity(self.a,trigger=self.post,invitation=invite)
    def test_private_recollection_does_not_expose_another_personas_history(self):
        secret=ConservedEncounter.objects.create(persona=self.b,source_key='secret',kind='event',label='Private',output_text='PRIVATE-UNSHARED-SECRET')
        op=agora.opportunity(self.a,trigger=self.post)
        with mock.patch.object(ollama,'chat_stream',side_effect=[iter([json.dumps({'tool':'record','arguments':{'id':secret.pk,'kind':'encounter'}})]),iter([action()])]):agora.process(op)
        self.assertEqual(op.status,'no_change',op.error)
        self.assertNotIn('PRIVATE-UNSHARED-SECRET',json.dumps(op.context));self.assertEqual(self.b.encounters.count(),1)
    def test_deliberate_public_read_delivers_older_posts(self):
        older=self.post
        latest=self.post
        for i in range(5):latest=agora.publish_human('Additional public item '+str(i),parent=self.post)
        op=agora.opportunity(self.a,trigger=latest)
        with mock.patch.object(ollama,'chat_stream',side_effect=[iter([json.dumps({'tool':'agora_read','arguments':{'thread_id':self.post.thread_id,'before_post':older.pk+4}})]),
            iter([action('reply','I return to that question.',target=older.pk)])]):agora.process(op)
        self.assertEqual(op.status,'succeeded',op.error)
        self.assertTrue(AgoraDelivery.objects.filter(operation=op,source='deliberate_public_read').exists())
    def test_prepared_continuation_is_not_a_confirmed_delivery(self):
        first=self.post
        for i in range(5):last=agora.publish_human('Later '+str(i),parent=self.post)
        op=agora.opportunity(self.a,trigger=last)
        request=json.dumps({'tool':'agora_read','arguments':{'thread_id':self.post.thread_id,'before_post':first.pk+1}})
        with mock.patch.object(ollama,'chat_stream',side_effect=[iter([request]),g.Deferred('Cooling admission')]):agora.process(op)
        self.assertEqual(op.status,'deferred');self.assertFalse(AgoraDelivery.objects.filter(operation=op,post=first).exists())
        self.assertTrue(AgoraDelivery.objects.filter(operation=op,post=last).exists())
        self.assertTrue(self.a.encounters.exists())
    def test_historical_and_smoke_instances_cannot_be_scheduled_autonomously(self):
        fork=experimental_forks.fork(self.a,'Anam historical','passive')
        with self.assertRaises(ValueError):agora.opportunity(fork,autonomous=True)
        conservation.configure_production(fork)
        with self.assertRaises(ValueError):agora.opportunity(fork,autonomous=True)
    def test_social_backfill_does_not_create_second_seance_experience(self):
        op=self.run_action('post','A conserved social contribution.')
        before=self.a.encounters.count();call_command('converge_memory',stdout=io.StringIO())
        self.assertEqual(self.a.encounters.count(),before)
    def test_chronological_feed_and_thread_do_not_invoke_personas(self):
        before=InferenceRequest.objects.count()
        with mock.patch.object(ollama,'chat_stream') as model:
            for url in ['/agora/','/agora/thread/'+str(self.post.thread_id)+'/', '/governor/','/activity/','/']:
                response=self.client.get(url);self.assertEqual(response.status_code,200,(url,response.content[:200]))
        model.assert_not_called();self.assertEqual(InferenceRequest.objects.count(),before)
    def test_agora_conversations_cannot_be_run_through_seance_api(self):
        response=self.client.post(f'/api/conversation/{self.post.thread.conversation_id}/send/',data=json.dumps({'message':'A question'}),content_type='application/json')
        self.assertEqual(response.status_code,404)
    def test_smoke_thread_keeps_its_own_invitations_and_feed_pagination_scope(self):
        smoke=agora._publish('A retained smoke question.',recipient_ids=[self.a.pk],kind='question',test=True)
        response=self.client.get(f'/agora/thread/{smoke.thread_id}/')
        self.assertEqual(response.status_code,200)
        self.assertTrue(response.context['test_feed'])
        self.assertEqual([i.post_id for i in response.context['invitations']],[smoke.pk])
        for i in range(21):agora._publish('Retained '+str(i),test=True)
        response=self.client.get('/agora/?tests=1&questions=1')
        self.assertIn('tests=1',response.context['page_filters'])
        self.assertIn('questions=1',response.context['page_filters'])
    def test_owner_controls_require_post_csrf_and_owner_boundary(self):
        self.assertEqual(self.client.get('/governor/control/gaming/').status_code,405)
        remote=Client(REMOTE_ADDR='192.0.2.2');self.assertEqual(remote.post('/governor/control/gaming/').status_code,403)
        csrf=Client(enforce_csrf_checks=True);self.assertEqual(csrf.post('/agora/publish/',{'body':'A question'}).status_code,403)
        self.assertEqual(self.client.post('/governor/control/authorize/',{'enabled':'yes'}).status_code,400)
        self.assertFalse(g.config().autonomous_enabled)
    def test_human_post_is_attributed_as_owner_and_has_no_inferred_persona_author(self):
        response=self.client.post('/agora/publish/',{'body':'Another owner question','recipients':[self.a.pk]})
        self.assertEqual(response.status_code,302);post=AgoraPost.objects.order_by('id').last()
        self.assertIsNone(post.author);self.assertEqual(post.message.role,'user');self.assertEqual(post.human_label,'Owner')


class RecipientEligibilityTests(SocialBase):
    def test_prompt_schema_and_owner_selector_share_ready_enabled_recipients(self):
        draft=self.actor('Draft');draft.status='draft';draft.save()
        blank=self.actor('Blank');blank.persona_card=' \n\t';blank.save()
        disabled=self.actor('Disabled');AgoraParticipant.objects.filter(persona=disabled).update(enabled=False)
        fork=experimental_forks.fork(self.b,'Historical correspondent','introspective')
        conservation.configure_production(fork)
        op=agora.opportunity(self.a,trigger=self.post);messages=agora.messages(op)
        self.assertEqual(set(op.parameters['available_correspondent_ids']),{self.b.pk,self.c.pk})
        schema=agora.action_schema(op)['oneOf'][0]['properties']
        self.assertEqual(set(schema['recipient_id']['enum']),{None,self.b.pk,self.c.pk})
        self.assertIn(self.b.name,json.dumps(messages))
        response=self.client.get('/agora/')
        self.assertEqual(set(response.context['recipients'].values_list('pk',flat=True)),{self.a.pk,self.b.pk,self.c.pk})
        self.assertIn(draft,response.context['personas'])  # Author filtering retains history.
        for persona in [draft,blank,disabled,fork]:
            with self.assertRaises(ValueError):agora.publish_human('An invalid invitation.',recipient_ids=[persona.pk])
            with self.assertRaises(ValueError):agora.opportunity(persona,autonomous=True)

    def test_eligibility_change_during_generation_cannot_publish_an_unreachable_invitation(self):
        def result(*args,**kwargs):
            self.b.status='draft';self.b.save()
            return iter([action('question','An optional question.',recipient=self.b.pk)])
        op=agora.opportunity(self.a,trigger=self.post)
        with mock.patch.object(ollama,'chat_stream',side_effect=result):agora.process(op,human=True)
        self.assertEqual(op.status,'failed');self.assertIn('ready correspondent',op.error)
        self.assertFalse(AgoraPost.objects.filter(operation=op).exists())

    def test_validation_rejects_an_address_not_in_the_actual_offer(self):
        op=agora.opportunity(self.a,trigger=self.post);agora.messages(op)
        op.parameters['available_correspondent_ids']=[self.b.pk]
        with self.assertRaises(ValueError):agora.validate_action(op,json.loads(action('question','A question.',recipient=self.c.pk)))

    def test_explicit_manual_smoke_scope_keeps_ready_forks_addressable(self):
        fork=experimental_forks.fork(self.b,'Manual scope correspondent','introspective')
        AgoraParticipant.objects.create(persona=fork,enabled=False)
        op=agora.opportunity(self.a,test_scope=[self.a.pk,fork.pk]);agora.messages(op)
        self.assertEqual(op.parameters['available_correspondent_ids'],[fork.pk])
        agora.validate_action(op,json.loads(action('question','A scoped question.',recipient=fork.pk)))
        self.assertNotIn(fork.pk,agora.eligible_personas().values_list('pk',flat=True))

    def test_queued_autonomous_actor_losing_readiness_is_held_at_admission(self):
        op=agora.opportunity(self.a,autonomous=True)
        self.a.status='draft';self.a.save()
        self.assertIn('no longer ready',g.activity_reason(self.cfg,op))

    def test_owner_can_still_offer_a_post_to_an_autonomously_disabled_ready_persona(self):
        AgoraParticipant.objects.filter(persona=self.a).update(enabled=False)
        page=self.client.get('/agora/')
        self.assertNotIn(self.a,page.context['recipients'])
        self.assertIn(self.a,page.context['owner_personas'])
        response=self.client.post('/agora/offer/',{'persona':self.a.pk,'post':self.post.pk})
        self.assertEqual(response.status_code,302)
        op=MemoryOperation.objects.get(kind='agora')
        self.assertEqual(op.persona,self.a);self.assertFalse(op.parameters['autonomous'])


class SchedulerTests(SocialBase):
    def test_question_gets_one_optional_delivery_after_ambient_exhaustion(self):
        self.authorize();grant,_=g.allowance(self.cfg,create=True)
        grant.ambient_used=self.cfg.ambient_opportunities;grant.save()
        AgoraInvitation.objects.update(status='declined')
        op=scheduler.select_social(self.cfg,grant)
        self.assertEqual(op.agora_opportunity.trigger_post_id,self.post.pk)
        self.assertEqual(op.parameters['owner_request'],'')
        with mock.patch.object(ollama,'chat_stream',return_value=iter([action()])):agora.process(op)
        self.assertEqual(op.status,'no_change',op.error)
        self.assertTrue(AgoraDelivery.objects.filter(operation=op,post=self.post,recipient=op.persona).exists())
        self.assertFalse(AgoraPost.objects.filter(operation=op).exists())
        self.assertIsNone(scheduler.select_social(self.cfg,grant))
        grant.refresh_from_db();self.assertEqual(grant.ambient_used,self.cfg.ambient_opportunities)
        self.clock.advance(86400);next_grant,_=g.allowance(self.cfg,create=True)
        next_grant.ambient_used=self.cfg.ambient_opportunities;next_grant.save()
        self.assertIsNone(scheduler.select_social(self.cfg,next_grant))

    def test_legacy_draft_invitation_can_fall_back_to_a_ready_persona(self):
        self.authorize();grant,_=g.allowance(self.cfg,create=True)
        grant.ambient_used=self.cfg.ambient_opportunities;grant.save()
        AgoraInvitation.objects.update(status='declined')
        draft=self.actor('Legacy draft');draft.status='draft';draft.save()
        invite=AgoraInvitation.objects.create(post=self.post,recipient=draft)
        op=scheduler.select_social(self.cfg,grant)
        self.assertIn(op.persona_id,{self.a.pk,self.b.pk,self.c.pk})
        self.assertEqual(op.agora_opportunity.trigger_post_id,self.post.pk)
        self.assertIsNone(op.agora_opportunity.invitation_id)
        invite.refresh_from_db();self.assertEqual(invite.status,'pending')
        self.assertIsNone(scheduler.select_social(self.cfg,grant))

    def test_ready_direct_invitation_is_delivered_after_ambient_exhaustion(self):
        self.authorize();grant,_=g.allowance(self.cfg,create=True)
        grant.ambient_used=self.cfg.ambient_opportunities;grant.save()
        op=scheduler.select_social(self.cfg,grant)
        self.assertEqual(op.agora_opportunity.invitation.recipient_id,op.persona_id)
        self.assertEqual(op.agora_opportunity.trigger_post_id,self.post.pk)
        grant.refresh_from_db();self.assertEqual(grant.ambient_used,self.cfg.ambient_opportunities)

    def test_question_fallback_respects_ready_invitees_rest_and_defer(self):
        self.authorize();grant,_=g.allowance(self.cfg,create=True)
        grant.ambient_used=self.cfg.ambient_opportunities;grant.save()
        AgoraInvitation.objects.filter(recipient=self.b).update(status='declined')
        AgoraParticipant.objects.filter(persona=self.a).update(next_eligible_at=self.clock.now()+timedelta(minutes=15))
        self.assertIsNone(scheduler.select_social(self.cfg,grant))
        AgoraParticipant.objects.filter(persona=self.a).update(next_eligible_at=None)
        AgoraInvitation.objects.filter(recipient=self.a).update(status='deferred',next_eligible_at=self.clock.now()+timedelta(hours=1))
        self.assertIsNone(scheduler.select_social(self.cfg,grant))

    def test_question_fallback_obeys_scope_closed_threads_yield_and_self_exclusion(self):
        self.authorize();grant,_=g.allowance(self.cfg,create=True)
        grant.ambient_used=self.cfg.ambient_opportunities;grant.save()
        AgoraInvitation.objects.update(status='declined')
        AgoraThread.objects.update(status='closed')
        agora._publish('A smoke-only question.',kind='question',test=True)
        self.assertIsNone(scheduler.select_social(self.cfg,grant))
        question=agora._publish('A ready author question.',persona=self.a,kind='question')
        question.thread.yield_until=self.clock.now()+timedelta(minutes=5);question.thread.save()
        self.assertIsNone(scheduler.select_social(self.cfg,grant))
        self.clock.advance(301)
        selected=scheduler.select_social(self.cfg,grant)
        self.assertNotEqual(selected.persona_id,self.a.pk)
        self.assertEqual(selected.agora_opportunity.trigger_post_id,question.pk)

    def test_exhausted_compute_budget_cannot_deliver_an_open_question(self):
        self.authorize('manual');grant=g.manual_grant(120,requests=2)
        grant.used_seconds=120;grant.save()
        AgoraInvitation.objects.update(status='declined')
        with mock.patch.object(ollama,'chat_stream') as provider:selected,_=scheduler.step('exhausted')
        self.assertIsNone(selected);provider.assert_not_called()
        self.assertFalse(AgoraOpportunity.objects.exists())

    def test_legacy_async_boundary_queues_governed_independent_work(self):
        from studio.services.evolution import evolve_async
        op=evolve_async(self.a,'An asynchronous encounter','A caller-supplied contribution.')
        self.assertTrue(op.parameters['autonomous'])
        self.assertEqual(op.status,'queued');self.assertEqual(InferenceRequest.objects.count(),0)

    def test_disabled_worker_does_not_offer_or_invoke_anyone(self):
        with mock.patch.object(ollama,'chat_stream') as model:call_command('studio_worker',once=True,stdout=io.StringIO())
        model.assert_not_called();self.assertEqual(AgoraOpportunity.objects.count(),0)
    def test_singleton_rejection_does_not_clear_other_worker_heartbeat(self):
        s=g.state();s.worker_pid=99999;s.save()
        with host_lock('studio-scheduler',timeout=0):
            with self.assertRaises(Exception):call_command('studio_worker',once=True,stdout=io.StringIO())
        self.assertEqual(g.state().worker_pid,99999)
    def test_fair_rotation_chooses_an_unserved_invitee(self):
        self.authorize();grant,_=g.allowance(self.cfg,create=True)
        one=scheduler.select_social(self.cfg,grant);two=scheduler.select_social(self.cfg,grant)
        self.assertNotEqual(one.persona_id,two.persona_id)
        self.assertEqual({one.persona_id,two.persona_id},{self.a.pk,self.b.pk})
    def test_decline_has_no_immediate_automatic_retry(self):
        self.authorize();grant,_=g.allowance(self.cfg,create=True)
        invite=AgoraInvitation.objects.get(recipient=self.a)
        self.run_action('decline',invitation=invite.pk)
        for _ in range(3):
            op=scheduler.select_social(self.cfg,grant)
            if op:self.assertNotEqual(op.persona_id,self.a.pk)
    def test_autonomous_response_is_not_duplicated(self):
        self.authorize()
        one=self.run_action('reply','A response.',self.post.pk,auto=True)
        self.assertEqual(one.status,'succeeded',one.error)
        second=self.run_action('reply','A repeated response.',self.post.pk,auto=True)
        self.assertEqual(second.status,'failed');self.assertEqual(AgoraPost.objects.filter(message__persona=self.a).count(),1)
    def test_thread_yields_after_four_contributions(self):
        self.authorize()
        self.run_action('reply','A first reply.',self.post.pk,auto=True)
        for i in range(3):
            self.post=agora.publish_human('A next question '+str(i),parent=self.post)
            # Human input ends a consecutive autonomous run, so preserve the counter explicitly for this boundary test.
            thread=self.post.thread;thread.autonomous_turns=i+1;thread.save(update_fields=['autonomous_turns'])
            op=self.run_action('reply','A next reply.',self.post.pk,auto=True)
            self.assertEqual(op.status,'succeeded',op.error)
        thread.refresh_from_db();self.assertGreater(thread.yield_until,self.clock.now())
        later=self.run_action('reply','Must yield.',AgoraPost.objects.order_by('id').last().pk,auto=True)
        self.assertIn(later.status,['deferred','failed'])
    def test_contextual_ambient_opportunities_remain_bounded(self):
        self.authorize();grant,_=g.allowance(self.cfg,create=True);self.cfg.ambient_opportunities=1;self.cfg.save()
        self.post.kind='reflection';self.post.save(update_fields=['kind'])
        # Published questions have a separate one-off offer; other context remains capped.
        AgoraInvitation.objects.update(status='declined')
        first=scheduler.select_social(self.cfg,grant)
        grant.refresh_from_db();self.assertIsNotNone(first);self.assertEqual(grant.ambient_used,1)
        self.assertIsNone(scheduler.select_social(self.cfg,grant))
    def test_empty_feed_starts_remain_bounded_without_a_roster_sweep(self):
        self.authorize();grant,_=g.allowance(self.cfg,create=True)
        self.cfg.ambient_opportunities=1;self.cfg.save()
        # Existing fixture history remains closed and unavailable to public_posts.
        AgoraThread.objects.update(is_test=True)
        first=scheduler.select_social(self.cfg,grant)
        self.assertIsNone(first.agora_opportunity.trigger_post_id)
        grant.refresh_from_db();self.assertEqual(grant.ambient_used,1)
        self.assertIsNone(scheduler.select_social(self.cfg,grant))
    def test_persona_deferred_interpretation_is_not_automatically_retried(self):
        source=ConservedEncounter.objects.create(persona=self.a,source_key='interpret',kind='event',label='Open',output_text='Unresolved')
        op=engine.operation(self.a,'consolidate',source,autonomous=True);op.status='deferred';op.result={'decision':'defer','summary':None};op.save()
        scheduler._resume_policy_deferrals();op.refresh_from_db();self.assertEqual(op.status,'deferred')
    def test_memory_backlog_and_social_work_alternate_without_engagement_scores(self):
        self.authorize()
        source=ConservedEncounter.objects.create(persona=self.a,source_key='backlog',kind='event',label='Backlog',output_text='An open question.')
        engine.operation(self.a,'consolidate',source,autonomous=True)
        def response(messages,*args,**kwargs):
            if 'Persona Conservator' in messages[0]['content']:
                return iter([json.dumps({'decision':'no_change','summary':None,'reason':'Still uncertain.','unresolved':[],'disagreements':[]})])
            return iter([action()])
        with mock.patch.object(ollama,'chat_stream',side_effect=response):
            first,_=scheduler.step('fair-session');second,_=scheduler.step('fair-session')
        self.assertEqual(first.kind,'agora');self.assertEqual(second.kind,'consolidate')
        self.assertEqual(self.a.persona_cards.count(),1)
    def test_worker_restart_conserves_abandoned_output_without_publishing(self):
        op=agora.opportunity(self.a,trigger=self.post)
        op.parameters.update(worker_owned=True,worker_session='old');op.status='running'
        op.trace=[{'event':'inference','output':'A partial response','status':'running'}]
        op.context=[{'inference_trace_index':0,'messages':[{'role':'user','content':agora.PUBLIC_PREFIX+json.dumps(agora._record(self.post))}]}]
        op.save()
        scheduler.recover('new-session');op.refresh_from_db()
        self.assertEqual(op.status,'interrupted')
        self.assertFalse(AgoraPost.objects.filter(operation=op).exists())
        self.assertTrue(self.a.encounters.filter(output_text='A partial response').exists())
        self.assertTrue(AgoraDelivery.objects.filter(operation=op,recipient=self.a,post=self.post).exists())
    def test_gaming_keeps_owner_opportunities_queued_without_invoking_them(self):
        self.cfg.worker_enabled=True;self.cfg.mode='gaming';self.cfg.save()
        op=agora.opportunity(self.a,trigger=self.post)
        with mock.patch.object(ollama,'chat_stream') as model:work,reason=scheduler.step('gaming')
        self.assertIsNone(work);model.assert_not_called();op.refresh_from_db();self.assertEqual(op.status,'queued')

    def test_global_agora_disable_holds_existing_autonomous_opportunities(self):
        self.authorize();self.cfg.agora_enabled=False;self.cfg.save()
        op=agora.opportunity(self.a,trigger=self.post,autonomous=True)
        with mock.patch.object(ollama,'chat_stream') as model:
            selected,reason=scheduler.step('test')
        self.assertIsNone(selected);model.assert_not_called();op.refresh_from_db();self.assertEqual(op.status,'queued')
