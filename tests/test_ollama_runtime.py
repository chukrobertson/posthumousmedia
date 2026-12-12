from django.test import override_settings
"""Deterministic channel/protocol checks and actual cancellable local HTTP I/O."""
import json
import socket
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings

from studio.models import Persona, MemoryOperation
from studio.services import memory_engine, ollama
from studio.services.ollama_transport import stream_events, TransportError


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class ChannelTests(SimpleTestCase):
    @mock.patch.object(ollama.requests,'get')
    def test_cpu_residency_is_rejected_and_gpu_residency_is_recorded(self,get):
        get.return_value.json.return_value={'models':[{'name':'gemma4:12b','size':8000,'size_vram':0}]}
        with self.assertRaisesRegex(ollama.OllamaError,'No CPU-only result was accepted'):
            ollama._gpu_placement('gemma4:12b')
        get.return_value.json.return_value={'models':[{'name':'gemma4:12b','size':8000,'size_vram':8000}]}
        self.assertEqual(ollama._gpu_placement('gemma4:12b')['vram_bytes'],8000)

    @override_settings(GOVERNOR_ENABLED=True)
    @mock.patch('studio.services.governor.inference')
    @mock.patch.object(ollama.requests,'get')
    @mock.patch.object(ollama,'stream_events')
    def test_a_cpu_only_response_is_not_emitted_as_a_persona_answer(self,transport,get,gate):
        gate.return_value.__enter__.return_value=lambda:None
        transport.return_value=iter([{'message':{'content':'A CPU fallback response.'},'done':True}])
        get.return_value.json.return_value={'models':[{'name':'gemma4:12b','size':8000,'size_vram':0}]}
        stats={}
        with self.assertRaisesRegex(ollama.OllamaError,'Project requires GPU inference'):
            list(ollama.chat_stream([{'role':'user','content':'Answer.'}],model='gemma4:12b',stats=stats))
        self.assertEqual(stats['content_chars'],0)

    @mock.patch.object(ollama,'stream_events')
    def test_project_chat_requests_gpu_even_if_old_options_requested_cpu(self,transport):
        transport.return_value=iter([{'message':{'content':'GPU-routed response.'},'done':True}])
        list(ollama.chat_stream([{'role':'user','content':'A bounded request.'}],model='gemma4:12b',options={'num_gpu':0}))
        self.assertEqual(transport.call_args.args[1]['model'],'gemma4:12b')
        self.assertEqual(transport.call_args.args[1]['options']['num_gpu'],999)

    @mock.patch.object(ollama,'stream_events')
    def test_project_embeddings_request_gpu_without_changing_shared_model_defaults(self,transport):
        transport.return_value=iter([{'embeddings':[[.1,.2]],'done':True}])
        self.assertEqual(ollama.embed('A bounded embedding.'),[.1,.2])
        self.assertTrue(transport.call_args.args[0].endswith('/api/embed'))
        self.assertEqual(transport.call_args.args[1]['options']['num_gpu'],999)

    @mock.patch.object(ollama, 'stream_events')
    def test_final_event_content_is_delivered_and_explicit_policy_is_top_level(self, transport):
        transport.return_value=iter([{'message':{'content':'A complete answer.'},'done':True,'done_reason':'stop'}])
        stats={}
        self.assertEqual(''.join(ollama.chat_stream([{'role':'user','content':'Answer'}],think=False,stats=stats)), 'A complete answer.')
        payload=transport.call_args.args[1]
        self.assertIs(payload['think'],False)
        self.assertNotIn('think',payload['options'])
        self.assertEqual(stats['content_chars'],len('A complete answer.'))

    @mock.patch.object(ollama, 'stream_events')
    def test_thinking_is_observed_as_metadata_never_as_answer(self, transport):
        transport.return_value=iter([{'message':{'thinking':'private generated text'}},
            {'message':{'content':'Visible.'},'done':True,'done_reason':'stop'}])
        stats={}
        self.assertEqual(''.join(ollama.chat_stream([{'role':'user','content':'Answer'}],stats=stats)),'Visible.')
        self.assertEqual(stats['thinking_chars'],22)
        self.assertNotIn('private generated text',json.dumps(stats))

    @mock.patch.object(ollama, 'stream_events')
    def test_true_thinking_only_completion_has_a_diagnostic_error(self, transport):
        transport.return_value=iter([{'message':{'thinking':'reasoning'}}, {'done':True,'done_reason':'stop','eval_count':8}])
        stats={}
        with self.assertRaises(ollama.EmptyOutputError):
            list(ollama.chat_stream([{'role':'user','content':'Answer'}],stats=stats))
        self.assertEqual(stats['thinking_chars'],9)
        self.assertEqual(stats['done_reason'],'stop')
        self.assertEqual(stats['eval_count'],8)

    @mock.patch.object(ollama, 'stream_events')
    def test_native_tool_fragments_are_assembled_even_on_final_event(self, transport):
        transport.return_value=iter([
            {'message':{'tool_calls':[{'index':0,'function':{'name':'record','arguments':'{"kind":"encounter",'}}]}},
            {'message':{'tool_calls':[{'index':0,'function':{'arguments':'"id":7}'}}]},'done':True,'done_reason':'stop'}])
        stats={}
        self.assertEqual(''.join(ollama.chat_stream([{'role':'user','content':'Recall'}],stats=stats)),'')
        self.assertEqual(stats['tool_calls'],[{'function':{'name':'record','arguments':{'kind':'encounter','id':7}}}])

    @mock.patch.object(ollama, 'stream_events')
    def test_budget_failure_is_not_a_successful_partial_tool_request(self, transport):
        transport.return_value=iter([{'message':{'tool_calls':[{'function':{'name':'versions','arguments':{}}}]},
                                     'done':True,'done_reason':'length'}])
        with self.assertRaises(ollama.OutputBudgetError):
            list(ollama.chat_stream([{'role':'user','content':'Recall'}]))


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class NativeEngineTests(TestCase):
    @mock.patch.object(ollama, 'stream_events')
    def test_native_only_response_runs_real_scoped_recollection_and_continues(self, transport):
        persona=Persona.objects.create(name='Ada test',slug='ada-runtime')
        op=memory_engine.begin_invocation(persona,'controlled_encounter')
        transport.side_effect=[iter([{'message':{'tool_calls':[{'function':{'name':'versions','arguments':{}}}]},'done':True,'done_reason':'stop'}]),
                               iter([{'message':{'content':'No earlier versions are recorded.'},'done':True,'done_reason':'stop'}])]
        answer=memory_engine.controlled_reply(op,[{'role':'system','content':'Ada'},{'role':'user','content':'Recall'}],'test')
        self.assertEqual(answer,'No earlier versions are recorded.')
        self.assertEqual(op.trace[1]['event'],'tool')
        self.assertEqual(op.trace[1]['result']['items'],[])
        self.assertEqual(op.trace[0]['response_channel'],'native_tool_calls')
        self.assertIs(op.context[0]['model_controls']['think'],False)
        self.assertEqual(op.context[1]['messages'][2]['tool_calls'][0]['function']['name'],'versions')
        self.assertEqual(op.context[1]['messages'][3]['role'],'tool')
        self.assertEqual(op.context[1]['messages'][3]['tool_name'],'versions')
        self.assertTrue(transport.call_args.args[1]['tools'])
        self.assertNotIn('tool_choice',transport.call_args.args[1])

    @mock.patch.object(ollama, 'stream_events')
    def test_native_batch_shares_the_operation_tool_budget(self, transport):
        persona=Persona.objects.create(name='Ada batch',slug='ada-batch')
        op=memory_engine.begin_invocation(persona,'controlled_encounter')
        op.parameters['configuration']['max_tool_calls']=1
        transport.side_effect=[iter([{'message':{'tool_calls':[{'function':{'name':'versions','arguments':{}}},
                                                           {'function':{'name':'mechanism','arguments':{}}}]},'done':True}]),
                               iter([{'message':{'content':'I retain uncertainty.'},'done':True}])]
        self.assertEqual(memory_engine.controlled_reply(op,[{'role':'system','content':'Ada'},{'role':'user','content':'Recall'}],'test'),'I retain uncertainty.')
        self.assertEqual(sum(e.get('event')=='tool' for e in op.trace),1)
        self.assertEqual(sum(e.get('event')=='tool_budget' for e in op.trace),1)

    def test_cancellation_flows_through_engine_during_silent_generation(self):
        persona=Persona.objects.create(name='Ada transport',slug='ada-transport')
        from studio.models import ConservedEncounter
        source=ConservedEncounter.objects.create(persona=persona,source_key='runtime-test',kind='seance',label='Test',output_text='Original response.')
        op=memory_engine.operation(persona,'consolidate',source)
        with fake_server('thinking') as (url,entered,disconnected):
            started=time.monotonic()
            original_check=memory_engine.check_cancelled
            def check(operation):
                if entered.is_set() and time.monotonic()-started>=0.2:
                    MemoryOperation.objects.filter(pk=operation.pk).update(cancel_requested=True)
                original_check(operation)
            with override_settings(OLLAMA_URL=url.removesuffix('/api/chat')), mock.patch.object(memory_engine,'check_cancelled',side_effect=check):
                memory_engine.process_operation(op)
            self.assertEqual(op.status,'cancelled')
            self.assertLess(time.monotonic()-started,1.5)
            self.assertTrue(disconnected.wait(1))
            self.assertTrue(op.trace[0]['metrics']['reader_stopped'])
            self.assertEqual(persona.persona_cards.count(),0)
            source.refresh_from_db()
            self.assertEqual(source.output_text,'Original response.')

    def test_cancellation_of_deliberating_parent_cancels_child_introspection(self):
        persona=Persona.objects.create(name='Ada parent',slug='ada-parent')
        parent=memory_engine.begin_invocation(persona,'seance')
        child=memory_engine.operation(persona,'introspect',initiated_by=parent.pk)
        MemoryOperation.objects.filter(pk=parent.pk).update(cancel_requested=True)
        with self.assertRaises(memory_engine.Cancelled):
            memory_engine.check_cancelled(child)


@contextmanager
def fake_server(mode):
    entered=threading.Event(); disconnected=threading.Event(); release=threading.Event()
    class Handler(BaseHTTPRequestHandler):
        protocol_version='HTTP/1.1'
        def log_message(self,*args):
            pass
        def do_POST(self):
            self.rfile.read(int(self.headers.get('Content-Length',0)))
            entered.set()
            if mode=='slow_first':
                time.sleep(.25)
                self.send_response(200); self.send_header('Content-Type','application/x-ndjson'); self.end_headers()
                self.wfile.write(b'{"message":{"content":"complete"},"done":true}\n'); self.wfile.flush(); return
            if mode=='thinking':
                self.send_response(200); self.send_header('Content-Type','application/x-ndjson'); self.end_headers()
                self.wfile.write(b'{"message":{"thinking":"hidden activity"}}\n'); self.wfile.flush()
            elif mode=='malformed':
                self.send_response(200); self.end_headers()
                self.wfile.write(b'{malformed\n'); self.wfile.flush(); return
            # Detect the actual client socket shutdown while headers or body are silent.
            self.connection.settimeout(0.05)
            while not release.is_set():
                try:
                    if self.connection.recv(1)==b'':
                        disconnected.set(); return
                except socket.timeout:
                    pass
                except OSError:
                    disconnected.set(); return
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    server.daemon_threads=True
    worker=threading.Thread(target=server.serve_forever,daemon=True); worker.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}/api/chat',entered,disconnected
    finally:
        release.set(); server.shutdown(); server.server_close(); worker.join(timeout=1)


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class TransportTests(SimpleTestCase):
    def test_cpu_prefill_can_exceed_idle_timeout_before_first_event(self):
        with fake_server('slow_first') as (url,entered,disconnected):
            result=list(stream_events(url,{},idle_timeout=.1,first_event_timeout=.6,total_timeout=2))
            self.assertTrue(result[-1]['done'])

    def test_prefill_allowance_does_not_extend_idle_after_first_event(self):
        with fake_server('thinking') as (url,entered,disconnected):
            with self.assertRaises(TransportError):
                list(stream_events(url,{},idle_timeout=.15,first_event_timeout=1,total_timeout=2))
            self.assertTrue(disconnected.wait(timeout=1))

    def test_prefill_allowance_cannot_extend_total_wall_deadline(self):
        with fake_server('headers') as (url,entered,disconnected):
            with self.assertRaises(TransportError):
                list(stream_events(url,{},idle_timeout=1,first_event_timeout=2,total_timeout=.15))
            self.assertTrue(disconnected.wait(timeout=1))

    def _cancel(self, mode):
        class Stop(Exception): pass
        with fake_server(mode) as (url,entered,disconnected):
            started=time.monotonic()
            def check():
                if entered.is_set() and time.monotonic()-started>0.2:
                    raise Stop('cancelled')
            stats={}
            with self.assertRaises(Stop):
                list(stream_events(url,{'model':'fake','stream':True},cancelled=check,stats=stats))
            self.assertLess(time.monotonic()-started,1.5)
            self.assertTrue(disconnected.wait(timeout=1))
            self.assertTrue(stats['reader_stopped'])
            self.assertFalse(stats['transport_completed'])
            self.assertTrue(stats['transport_closed'])

    def test_cancel_before_http_headers_closes_real_request(self):
        self._cancel('headers')

    def test_cancel_during_thinking_then_silent_body_closes_real_request(self):
        self._cancel('thinking')

    def test_idle_loading_timeout_is_bounded(self):
        with fake_server('headers') as (url,entered,disconnected):
            with self.assertRaises(TransportError):
                list(stream_events(url,{},idle_timeout=0.2,total_timeout=2))
            self.assertTrue(disconnected.wait(timeout=1))

    def test_total_deadline_closes_silent_request(self):
        with fake_server('headers') as (url,entered,disconnected):
            with self.assertRaises(TransportError):
                list(stream_events(url,{},idle_timeout=2,total_timeout=0.2))
            self.assertTrue(disconnected.wait(timeout=1))

    def test_malformed_http_event_cannot_silently_lose_text(self):
        with fake_server('malformed') as (url,entered,disconnected):
            with self.assertRaises(TransportError):
                list(stream_events(url,{},idle_timeout=1,total_timeout=2))
