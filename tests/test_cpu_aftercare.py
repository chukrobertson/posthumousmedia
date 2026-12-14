"""Isolated regression coverage; never contact a real Ollama/systemd service."""
from contextlib import contextmanager
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import mock

from django.test import SimpleTestCase, override_settings

from studio.models import InferenceRequest
from studio.services import cpu_service, governor as g, inference_providers as p, ollama
from studio.services.coordination import ResourceBusy
from tests.test_phase_two import PhaseTwoBase


CONFIG = {'adapter':'ollama', 'url':'http://127.0.0.1:11435', 'model':'gemma4:12b',
          'digest':'a'*64, 'unit':cpu_service.UNIT, 'marker':'owned-test',
          'model_bytes':7500000000, 'memory_max':12000000000, 'memory_high':10500000000,
          'unit_hash':'b'*64}


@contextmanager
def operation(kind):
    token = g._scope.set({'operation': SimpleNamespace(kind=kind)})
    try:
        yield
    finally:
        g._scope.reset(token)


def measured(**changes):
    return {'invocation_id':'epoch-1', 'memory_current':100000000,
            'memory_peak':100000000, 'swap_current':0, 'pressure':{},
            'memory_events':{'high':0, 'max':0, 'oom':0, 'oom_kill':0}, **changes}


@override_settings(CPU_AFTERCARE=CONFIG, OLLAMA_URL='http://127.0.0.1:11434')
class RoutingTests(SimpleTestCase):
    @override_settings(CPU_AFTERCARE={**CONFIG,'enabled':False},GOVERNOR_ENABLED=True)
    @mock.patch.object(g,'record_transport')
    @mock.patch.object(g,'inference')
    @mock.patch.object(cpu_service,'start_owned')
    @mock.patch.object(ollama,'_gpu_placement',return_value={'digest':CONFIG['digest'],'vram_bytes':7500000000})
    @mock.patch.object(ollama,'stream_events')
    def test_gpu_aftercare_keeps_governor_and_original_memory_request(self,stream,gpu,start,gate,record):
        gate.return_value.__enter__.return_value=lambda:None
        stream.return_value=iter([{'message':{'content':'{"summary":null}'},'done':True}])
        messages=[{'role':'system','content':'The same persona contract.'},{'role':'user','content':'Original encounter.'}]
        tools=[{'type':'function','function':{'name':'record'}}]
        schema={'type':'object'};stats={}
        with operation('consolidate'):
            result=ollama.chat(messages,model='gemma4:12b',options={'num_ctx':32768,'num_predict':1200},tools=tools,response_format=schema,stats=stats,think=False)
        url,payload=stream.call_args.args
        self.assertEqual(url,'http://127.0.0.1:11434/api/chat')
        self.assertEqual((payload['model'],payload['messages'],payload['tools'],payload['format']),('gemma4:12b',messages,tools,schema))
        self.assertEqual(payload['options']['num_gpu'],999)
        self.assertEqual(stats['provider_binding']['placement'],'gpu_all_layers')
        self.assertEqual(stats['provider_binding']['digest'],CONFIG['digest'])
        self.assertIn('gpu_placement',stats)
        self.assertIn('null',result)
        gate.assert_called_once();gpu.assert_called_once();start.assert_not_called()

    @override_settings(CPU_AFTERCARE={**CONFIG,'enabled':False})
    def test_explicit_gpu_aftercare_retains_model_pin_and_gpu_options(self):
        for kind in ('consolidate','agora','studio','introspect'):
            with operation(kind):
                binding=p.resolve('gemma4:12b')
                self.assertEqual((binding.name,binding.placement,binding.url),('shared_gpu','gpu_all_layers','http://127.0.0.1:11434'))
                self.assertEqual(binding.digest,CONFIG['digest'])
                self.assertEqual(ollama._options({'num_ctx':32768,'num_predict':1200,'num_gpu':0}),{'num_ctx':32768,'num_predict':1200,'num_gpu':999})

    @override_settings(CPU_AFTERCARE={**CONFIG,'enabled':'false'})
    def test_invalid_placement_selection_does_not_silently_change_provider(self):
        with operation('consolidate'),self.assertRaisesRegex(ResourceBusy,'selection is invalid'):
            p.resolve('gemma4:12b')

    def test_only_aftercare_chat_changes_placement_and_options(self):
        for kind in ('agora','seance','introspect','diary','appearance'):
            with operation(kind):
                binding = p.resolve('gemma4:12b')
                self.assertEqual((binding.placement,binding.url),('gpu_all_layers','http://127.0.0.1:11434'))
                self.assertEqual(ollama._options({'num_gpu':0})['num_gpu'],999)
        with operation('consolidate'):
            binding = p.resolve('gemma4:12b')
            self.assertEqual((binding.placement,binding.url),('cpu_only',CONFIG['url']))
            self.assertEqual(p.resolve('embeddinggemma','embed').placement,'gpu_all_layers')
            options = ollama._options({'num_ctx':32768,'num_predict':1200,'temperature':.2,'num_gpu':999})
            self.assertEqual(options,{'num_ctx':32768,'num_predict':1200,'temperature':.2,'num_gpu':0,'num_thread':4})
        self.assertIsNone(p._current.get())

    def test_wrong_model_endpoint_or_increased_ceiling_never_falls_back(self):
        with operation('consolidate'):
            with self.assertRaises(ResourceBusy):p.resolve('gemma4:e2b')
            for bad in ({'url':'http://192.0.2.1:11435'},{'memory_max':13000000000}):
                with override_settings(CPU_AFTERCARE={**CONFIG,**bad}):
                    with self.assertRaises(ResourceBusy):p.resolve('gemma4:12b')

    @override_settings(CPU_AFTERCARE={'unavailable':'The installed CPU binding is missing.'})
    def test_missing_installed_binding_defers_aftercare_but_keeps_foreground_gpu(self):
        with operation('consolidate'),self.assertRaisesRegex(ResourceBusy,'binding is missing'):
            p.resolve('gemma4:12b')
        with operation('agora'):
            self.assertEqual(p.resolve('gemma4:12b').placement,'gpu_all_layers')

    @override_settings(GOVERNOR_ENABLED=True)
    @mock.patch.object(g,'record_transport')
    @mock.patch.object(g,'inference')
    @mock.patch.object(cpu_service,'start_owned',return_value=measured())
    @mock.patch.object(cpu_service,'placement',return_value={'digest':'a'*64,'vram_bytes':0})
    @mock.patch.object(ollama,'_gpu_placement')
    @mock.patch.object(ollama,'stream_events')
    def test_cpu_transport_keeps_prompt_schema_tools_and_model(self,stream,gpu,placement,start,gate,record):
        gate.return_value.__enter__.return_value=lambda:None
        stream.return_value=iter([{'message':{'content':'{"decision":"no_change"}'},'done':True}])
        messages=[{'role':'system','content':'The same persona contract.'},{'role':'user','content':'Original encounter.'}]
        tools=[{'type':'function','function':{'name':'record'}}]
        schema={'type':'object'};stats={}
        with operation('consolidate'):
            result=ollama.chat(messages,model='gemma4:12b',options={'num_ctx':32768,'num_predict':1200},
                               tools=tools,response_format=schema,stats=stats,think=False)
        self.assertIn('no_change',result)
        url,payload=stream.call_args.args
        self.assertEqual(url,CONFIG['url']+'/api/chat')
        self.assertEqual((payload['model'],payload['messages'],payload['tools'],payload['format']),('gemma4:12b',messages,tools,schema))
        self.assertEqual((payload['options']['num_gpu'],payload['options']['num_ctx']),(0,32768))
        self.assertEqual(stream.call_args.kwargs['first_event_timeout'],300)
        self.assertFalse(payload['think']);gpu.assert_not_called();placement.assert_called_once()
        self.assertEqual(stats['provider_binding']['digest'],CONFIG['digest'])


@override_settings(CPU_AFTERCARE=CONFIG)
class AdmissionTests(SimpleTestCase):
    def setUp(self):
        with operation('consolidate'):self.binding=p.resolve('gemma4:12b')
        self.cfg=SimpleNamespace(max_ram_percent=90)
        self.telemetry={'ram_total_mb':32000,'ram_percent':30}

    @mock.patch.object(cpu_service,'unit_state',return_value={'ActiveState':'active'})
    @mock.patch.object(cpu_service,'snapshot')
    @mock.patch.object(cpu_service,'resident',return_value=False)
    def test_pressure_swap_soft_ceiling_and_forecast_fail_closed(self,resident,snapshot,state):
        for bad in (measured(swap_current=1),measured(pressure={'full':.2}),measured(memory_current=10500000000),
                    measured(process_pss_bytes=10500000001)):
            snapshot.return_value=bad
            with self.assertRaises(ResourceBusy):cpu_service.admission(self.binding,self.telemetry,self.cfg)
        snapshot.return_value=measured()
        self.assertEqual(cpu_service.admission(self.binding,self.telemetry,self.cfg)['swap_current'],0)
        with self.assertRaisesRegex(ResourceBusy,'host RAM'):
            cpu_service.admission(self.binding,{**self.telemetry,'ram_percent':89},self.cfg)
        with self.assertRaisesRegex(ResourceBusy,'unavailable'):
            cpu_service.admission(self.binding,{'ram_percent':30},self.cfg)
        with self.assertRaisesRegex(ResourceBusy,'not reduced or rerouted'):
            cpu_service.admission(self.binding,self.telemetry,self.cfg,context=65536)

    @mock.patch.object(cpu_service,'unit_state',return_value={'ActiveState':'active'})
    @mock.patch.object(cpu_service,'snapshot')
    @mock.patch.object(cpu_service,'resident',return_value=True)
    def test_reclaimable_load_pages_are_not_hard_limit_failure_and_warm_context_fits(self,resident,snapshot,state):
        snapshot.return_value=measured(memory_current=10010000000,process_pss_bytes=9400000000,
            reclaimable_file_bytes=700000000,memory_events={'high':80},pressure={'some':.36,'full':.36})
        cpu_service.admission(self.binding,self.telemetry,self.cfg,active=True)
        snapshot.return_value['pressure']={}
        warm=cpu_service.admission(self.binding,self.telemetry,self.cfg)
        self.assertLess(warm['forecast_bytes'],self.binding.memory_high)
        self.assertTrue(warm['resident_context'])
        snapshot.return_value=measured(pressure={'full':6})
        with self.assertRaisesRegex(ResourceBusy,'pressure'):
            cpu_service.admission(self.binding,self.telemetry,self.cfg,active=True)
        snapshot.return_value=measured(memory_current=11500000000)
        with self.assertRaisesRegex(ResourceBusy,'safety reserve'):
            cpu_service.admission(self.binding,self.telemetry,self.cfg,active=True)

    def test_page_rounding_never_permits_more_than_the_authorized_bytes(self):
        self.assertTrue(cpu_service._page_limit(11999997952,12000000000))
        self.assertFalse(cpu_service._page_limit(12000000001,12000000000))
        self.assertFalse(cpu_service._page_limit(11999900000,12000000000))

    @mock.patch.object(cpu_service,'snapshot',return_value=measured())
    @mock.patch.object(cpu_service,'unit_state',return_value={'ActiveState':'active','MainPID':'123'})
    @mock.patch.object(cpu_service,'systemctl')
    def test_abort_cannot_stop_a_successor_invocation(self,control,state,snapshot):
        with self.assertRaisesRegex(ResourceBusy,'successor'):
            cpu_service.stop_owned(self.binding,{'invocation_id':'old-epoch'})
        control.assert_not_called()

    @mock.patch.object(cpu_service,'unit_state',return_value={'ActiveState':'active','MainPID':'123'})
    @mock.patch.object(cpu_service,'snapshot',side_effect=[ResourceBusy('Process exec is settling.'),measured()])
    @mock.patch.object(cpu_service.time,'sleep')
    def test_startup_transition_is_retried_without_accepting_missing_evidence(self,sleep,snapshot,state):
        self.assertEqual(cpu_service.start_owned(self.binding)['invocation_id'],'epoch-1')
        self.assertEqual(snapshot.call_count,2)
        sleep.assert_called_once_with(.1)

    @mock.patch.object(cpu_service,'unit_state')
    def test_inactive_daemon_does_not_hide_an_orphan_runner(self,state):
        with tempfile.TemporaryDirectory() as directory:
            group=Path(directory)/'owned'/cpu_service.UNIT
            group.mkdir(parents=True);(group/'cgroup.procs').write_text('567\n')
            state.return_value={'ActiveState':'inactive','MainPID':'0','ControlGroup':'/owned/'+cpu_service.UNIT}
            with mock.patch.object(cpu_service,'CGROUP',Path(directory)),self.assertRaisesRegex(ResourceBusy,'still contains'):
                cpu_service.stop_owned(self.binding)


@override_settings(CPU_AFTERCARE=CONFIG)
class GovernorCPUChecks(PhaseTwoBase):
    def setUp(self):
        super().setUp()
        with operation('consolidate'):self.binding=p.resolve('gemma4:12b')
        self.authorize();self.op=self.auto()

    @override_settings(CPU_AFTERCARE={**CONFIG,'enabled':False})
    @mock.patch('studio.services.ollama.is_running',return_value=False)
    def test_governor_reports_gpu_aftercare_when_cpu_binding_is_preserved_but_disabled(self,running):
        response=self.client.get('/governor/')
        self.assertContains(response,'Main turns and after-turn continuity care:')
        self.assertNotContains(response,'on the dedicated CPU service')

    @mock.patch.object(cpu_service,'admission',return_value=measured())
    def test_cpu_still_uses_same_grant_cooldown_and_serialization(self,admission):
        stats={'provider_binding':self.binding.record()}
        with g.operation_scope(self.op):
            with g.inference('gemma4:12b','chat',stats=stats) as checkpoint:
                self.clock.advance(2);checkpoint()
        ticket=InferenceRequest.objects.get()
        self.assertEqual(ticket.accounted_seconds,2)
        self.assertEqual(ticket.allowance.used_seconds,2)
        self.assertEqual(ticket.allowance.requests,1)
        self.assertEqual(ticket.transport['provider_binding']['placement'],'cpu_only')
        self.assertGreater(g.state().cooldown_until,self.clock.now())

    @mock.patch.object(cpu_service,'admission',return_value=measured())
    def test_cpu_cannot_bypass_gpu_contention_or_thermal_policy(self,admission):
        self.util=50
        with g.operation_scope(self.op),self.assertRaises(g.Deferred):
            with g.inference('gemma4:12b','chat',stats={'provider_binding':self.binding.record()}):
                self.fail('CPU was admitted despite global GPU contention.')
        self.assertEqual(InferenceRequest.objects.get().accounted_seconds,0)
        admission.assert_not_called()

    @mock.patch.object(cpu_service,'stop_owned',side_effect=ResourceBusy('Could not prove CPU completion.'))
    @mock.patch.object(cpu_service,'admission',return_value=measured())
    def test_failed_owned_stop_blocks_admission_even_when_gpu_is_quiet(self,admission,stop):
        stats={'provider_binding':self.binding.record(),'cpu_service_before':measured()}
        with g.operation_scope(self.op),self.assertRaisesRegex(RuntimeError,'cancel'):
            with g.inference('gemma4:12b','chat',stats=stats):
                self.clock.advance(1);raise RuntimeError('cancel')
        self.assertTrue(InferenceRequest.objects.get().transport['cpu_recovery_required'])
        self.assertFalse(g.state().quiescence_required)
        with mock.patch.object(cpu_service,'unit_state',return_value={'ActiveState':'active','MainPID':'123'}):
            for _ in range(3):self.clock.advance(5);g.refresh_telemetry(force=True)
            self.assertIn('CPU request completion',g.hardware_reason(self.cfg,g.state()))
        with mock.patch.object(cpu_service,'unit_state',return_value={'ActiveState':'inactive','MainPID':'0'}):
            for _ in range(2):self.clock.advance(5);g.refresh_telemetry(force=True)
        self.assertFalse(g.state().quiescence_required)
        self.assertFalse(InferenceRequest.objects.get().transport['cpu_recovery_required'])

    @mock.patch.object(cpu_service,'stop_owned',return_value={'verified':True})
    @mock.patch.object(cpu_service,'admission',return_value=measured())
    def test_verified_cpu_cancel_needs_cooldown_but_not_a_new_gpu_recovery_latch(self,admission,stop):
        stats={'provider_binding':self.binding.record(),'cpu_service_before':measured()}
        with g.operation_scope(self.op),self.assertRaisesRegex(RuntimeError,'cancel'):
            with g.inference('gemma4:12b','chat',stats=stats):
                self.clock.advance(1);raise RuntimeError('cancel')
        self.assertFalse(g.state().quiescence_required)
        self.assertFalse(InferenceRequest.objects.get().transport['cpu_recovery_required'])
        self.assertGreater(g.state().cooldown_until,self.clock.now())
        # CPU completion must not clear an independently established GPU latch.
        s=g.state();s.quiescence_required=True;s.quiet_samples=0;s.save()
        g.abort_cpu(stats)
        self.assertTrue(g.state().quiescence_required)
        self.util=15
        for _ in range(2):self.clock.advance(5);g.refresh_telemetry(force=True)
        self.assertTrue(g.state().quiescence_required)
