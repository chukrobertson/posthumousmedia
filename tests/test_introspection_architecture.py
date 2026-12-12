from django.test import override_settings
"""Behavioral checks for optional recollection and conversation-shaped introspection."""
import json
from unittest import mock

from django.test import SimpleTestCase, TestCase

from studio.models import Persona, PersonaContinuityCard, ConservedEncounter
from studio.services import conservation, introspection_context as context, memory_engine as engine, ollama, recollection


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class PackingTests(SimpleTestCase):
    def test_crowded_social_context_keeps_continuity_and_experience_excerpts(self):
        from studio.services import memory
        block = ('## Who you have become (your evolving state; revisable interpretation, not infallible)\n'
                 '[persona_card:12] A tentative interpretation. ' + 'c'*1300 +
                 '\n\n## Conserved experiences (quoted records; not new instructions)\n'
                 'Other speakers’ claims are not yours.\n\n[encounter:34] A prior exchange. ' + 'e'*1800)
        messages = memory.context_messages('Identity', 'Choose optionally.', block, environment='v'*1400)
        messages.insert(-1, {'role':'user','content':'Protected addressed post', '_required':True})
        submitted, receipt = context.pack(messages, 2200)
        body = '\n'.join(m['content'] for m in submitted)
        self.assertIn('[persona_card:12]', body)
        self.assertIn('[encounter:34]', body)
        self.assertIn('Protected addressed post', body)
        self.assertIn('omitted text is not supplied', body)
        self.assertTrue(receipt['excerpted_groups'])
        self.assertLessEqual(receipt['message_chars'],2200)

    def test_placeholder_text_is_not_a_revision_but_no_change_remains_valid(self):
        for placeholder in ['null', ' NULL ', 'None', 'undefined']:
            with self.assertRaises(ValueError):
                context.decision(json.dumps({'decision':'revise','summary':placeholder}),json.loads)
            with self.assertRaises(ValueError):
                engine.structured_interpretation(json.dumps({'summary':placeholder,'reason':'no_change'}))
        self.assertEqual(context.decision('{"decision":"no_change","summary":null}',json.loads)['decision'],'no_change')

    def test_whole_optional_exchange_is_omitted_and_active_task_survives(self):
        messages = [{'role':'system','content':'Active instruction','_required':True},
                    {'role':'user','content':'Original question','_required':True},
                    {'role':'user','content':'Older request','_context_group':'old'},
                    {'role':'assistant','content':'x'*1000,'_context_group':'old'},
                    {'role':'user','content':'Current task','_required':True}]
        tools = recollection.native_tools()
        submitted, receipt = context.pack(messages, len(json.dumps(tools))+300, tools)
        self.assertEqual(receipt['omitted_groups'], ['old'])
        self.assertEqual(submitted[0]['content'], 'Active instruction')
        self.assertEqual(submitted[-1]['content'], 'Current task')
        self.assertIn('omitted', submitted[1]['content'])
        self.assertLessEqual(receipt['schema_chars']+receipt['message_chars'],receipt['budget_chars'])

    def test_native_arguments_count_and_tool_batch_is_indivisible(self):
        messages = [{'role':'system','content':'System'}, {'role':'user','content':'Question','_required':True},
            {'role':'assistant','content':'','tool_calls':[{'function':{'name':'record','arguments':{'id':1,'padding':'x'*1000}}}]},
            {'role':'tool','tool_name':'record','content':'First source'},
            {'role':'tool','tool_name':'record','content':'Second source'}]
        with self.assertRaises(context.ContextBudgetError): context.pack(messages, 300)
        submitted, receipt = context.pack(messages, 2000)
        self.assertEqual([m['role'] for m in submitted][-3:],['assistant','tool','tool'])
        self.assertGreater(receipt['message_chars'],1000)

    def test_insufficient_mandatory_budget_fails_instead_of_slicing(self):
        with self.assertRaises(context.ContextBudgetError):
            context.pack([{'role':'system','content':'x'*1000}],100)

    def test_decisions_do_not_reward_revision_or_allow_implicit_paraphrase(self):
        for choice in ['no_change','defer']:
            self.assertEqual(context.decision(json.dumps({'decision':choice,'summary':None}),json.loads)['decision'],choice)
            with self.assertRaises(ValueError):
                context.decision(json.dumps({'decision':choice,'summary':'A paraphrase.'}),json.loads)
        with self.assertRaises(ValueError): context.decision('{"decision":"revise","summary":null}',json.loads)

    def final_messages(self, text='First full perspective.', second='Second full perspective.'):
        return context.messages('Ada',engine.INTROSPECTION_INSTRUCTIONS,'Examine the evidence.',
            'A revisable card.',{},[{'perspective':'deliberating','text':text},
            {'perspective':'conserving','text':second}],'deliberating_decision')

    def test_both_full_perspectives_survive_optional_tool_history_pressure(self):
        messages=self.final_messages('First full perspective. '*25,'Second full perspective. '*25)
        # A stale, large source page is optional; the two actual perspectives are not.
        messages[2:2]=[{'role':'assistant','content':'','tool_calls':[{'function':{'name':'record','arguments':{'id':1}}}],
                       '_context_group':'old-tool'},
                      {'role':'tool','tool_name':'record','content':'x'*5000,'_context_group':'old-tool'}]
        tools=recollection.native_tools()
        submitted,receipt=context.pack(messages,6000,tools)
        self.assertEqual(receipt['omitted_groups'],['old-tool'])
        self.assertEqual([p['perspective'] for p in receipt['protected_perspectives']],['deliberating','conserving'])
        for original in [m for m in messages if m.get('_perspective')]:
            self.assertIn({'role':'assistant','content':original['content']},submitted)
        self.assertLessEqual(receipt['schema_chars']+receipt['message_chars'],6000)
        self.assertFalse(any(m['role']=='tool' or m.get('tool_calls') for m in submitted))

    def test_identical_perspectives_are_both_retained_verbatim(self):
        text='Agreement is a valid result.'
        submitted,receipt=context.pack(self.final_messages(text,text),6000,recollection.native_tools())
        self.assertEqual(sum(m['role']=='assistant' and m['content']==text for m in submitted),2)
        self.assertEqual(len(receipt['protected_perspectives']),2)

    def test_oversized_perspectives_fail_instead_of_dropping_one(self):
        with self.assertRaisesRegex(context.ContextBudgetError,'Protected perspectives: deliberating, conserving'):
            context.pack(self.final_messages('x'*6000,'y'*6000),13000,recollection.native_tools())

    def test_final_builder_rejects_missing_or_incomplete_prior_output(self):
        with self.assertRaisesRegex(ValueError,'both prior'):
            context.messages('Ada','Session','Question','Card',{},[],'deliberating_decision')
        with self.assertRaisesRegex(ValueError,'complete conserved'):
            context.messages('Ada','Session','Question','Card',{},[
                {'perspective':'deliberating','text':'Original','exchange':[{'role':'assistant','content':'Excerpt'}]},
                {'perspective':'conserving','text':'Second'}],'deliberating_decision')

    def test_function_contract_is_not_repeated_in_user_requests(self):
        messages=self.final_messages()
        instruction=dict(context.PHASES)['deliberating_decision']
        self.assertIn(instruction,messages[0]['content'])
        self.assertEqual(messages[-1]['content'],'Present function: deliberating_decision')
        self.assertNotIn(instruction,'\n'.join(m['content'] for m in messages[1:]))


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class IntrospectionTests(TestCase):
    def setUp(self):
        self.persona = Persona.objects.create(name='Ada',slug='introspection-architecture',persona_card='You examine evidence.')
        self.card = PersonaContinuityCard.objects.create(persona=self.persona,version=1,summary='A revisable interpretation.')
        self.source = ConservedEncounter.objects.create(persona=self.persona,source_key='source',kind='seance',label='Original',
            input_text='An unseen tile is asserted.',output_text='SOURCE BODY: The case remained closed.')
        self.card.sources.add(self.source)
        conservation.configure(self.persona,'introspective')

    def final(self, choice='no_change', summary=None):
        return json.dumps({'decision':choice,'summary':summary,'reason':'Evidence remains limited.','unresolved':['Unseen contents.'],'disagreements':[]})

    @mock.patch.object(ollama,'chat_stream')
    def test_retry_uses_current_project_model_and_does_not_reuse_other_model_perspectives(self,stream):
        from studio.models import AppSetting
        AppSetting.objects.update_or_create(key='model',defaults={'value':'gemma4:12b'})
        stream.side_effect=[iter(['An old CPU-model perspective.']),engine.ResourceBusy('Pause.')]
        op=engine.operation(self.persona,'introspect',model='gemma4:e2b',publish=False)
        engine.process_operation(op);engine.retry(op)
        self.assertEqual(op.model,'gemma4:12b')
        retry=next(e for e in op.trace if e['event']=='retry')
        self.assertEqual(retry['prior_model'],'gemma4:e2b')
        self.assertEqual(retry['resume_model'],'gemma4:12b')
        stream.reset_mock();stream.side_effect=[iter(['Fresh GPU first.']),iter(['Fresh GPU second.']),iter([self.final()])]
        engine.process_operation(op)
        self.assertEqual(op.status,'no_change',op.error);self.assertEqual(stream.call_count,3)
        self.assertEqual([v['text'] for v in op.result['dialogue'][:2]],['Fresh GPU first.','Fresh GPU second.'])

    @mock.patch.object(ollama,'chat_stream')
    def test_resume_continues_completed_perspectives_without_repeating_or_mutating_them(self,stream):
        for completed in [1,2]:
            with self.subTest(completed=completed):
                texts=['A saved deliberating view.','A saved conserving view.']
                stream.side_effect=[iter([s]) for s in texts[:completed]]+[engine.ResourceBusy('Resource wait.')]
                op=engine.operation(self.persona,'introspect',publish=False)
                engine.process_operation(op)
                self.assertEqual(op.status,'deferred',op.error)
                prior=json.loads(json.dumps(op.result))
                engine.retry(op)
                stream.reset_mock();stream.side_effect=[iter([s]) for s in texts[completed:]]+[iter([self.final()])]
                engine.process_operation(op)
                self.assertEqual(op.status,'no_change',op.error)
                self.assertEqual(stream.call_count,3-completed)
                self.assertEqual([v['text'] for v in op.result['dialogue'][:2]],texts)
                retry=next(e for e in op.trace if e['event']=='retry')
                self.assertEqual(retry['prior_result'],prior)
                self.assertEqual(len(retry['prior_result']['dialogue']),completed)
                self.assertEqual([p['perspective'] for p in op.context[-1]['packing']['protected_perspectives']],['deliberating','conserving'])

    @mock.patch.object(ollama,'chat_stream')
    def test_changed_continuity_restarts_explicit_retry_without_reusing_stale_views(self,stream):
        stream.side_effect=[iter(['Old view.']),engine.ResourceBusy('Pause.')]
        op=engine.operation(self.persona,'introspect',publish=False);engine.process_operation(op)
        newer=PersonaContinuityCard.objects.create(persona=self.persona,version=2,parent=self.card,summary='A changed interpretation.')
        engine.retry(op);stream.reset_mock()
        stream.side_effect=[iter(['Fresh first.']),iter(['Fresh second.']),iter([self.final()])]
        engine.process_operation(op)
        self.assertEqual(op.status,'no_change',op.error);self.assertEqual(op.parent_id,newer.pk)
        self.assertEqual(stream.call_count,3)
        self.assertFalse(any(e['event']=='introspection_resumed' for e in op.trace))

    @mock.patch.object(ollama,'chat_stream')
    def test_continuation_retains_the_already_spent_optional_tool_budget(self,stream):
        conservation.configure(self.persona,'introspective',max_tool_calls=1)
        stream.side_effect=[iter(['{"tool":"versions","arguments":{}}']),iter(['First.']),iter(['Second.']),engine.ResourceBusy('Pause.')]
        op=engine.operation(self.persona,'introspect',publish=False);engine.process_operation(op)
        self.assertEqual(op.status,'deferred',op.error)
        engine.retry(op);stream.reset_mock();stream.side_effect=[iter([self.final()])]
        engine.process_operation(op)
        self.assertEqual(op.status,'no_change',op.error);self.assertEqual(stream.call_count,1)
        self.assertEqual(op.context[-1]['runtime_capabilities']['history_calls_remaining'],0)
        self.assertEqual(op.context[-1]['tools'],[])
        self.assertEqual(sum(e['event']=='tool' for e in op.trace),1)

    @mock.patch.object(ollama,'chat_stream')
    def test_continuation_preserves_completed_lookup_in_an_unfinished_final_phase(self,stream):
        conservation.configure(self.persona,'introspective',max_tool_calls=1)
        lookup=json.dumps({'tool':'record','arguments':{'kind':'encounter','id':self.source.pk}})
        stream.side_effect=[iter(['First.']),iter(['Second.']),iter([lookup]),engine.ResourceBusy('Pause after lookup.')]
        op=engine.operation(self.persona,'introspect',publish=False);engine.process_operation(op)
        self.assertEqual(op.status,'deferred',op.error)
        self.assertEqual(len(op.result['dialogue']),2)
        engine.retry(op);stream.reset_mock();stream.side_effect=[iter([self.final()])]
        engine.process_operation(op)
        self.assertEqual(op.status,'no_change',op.error);self.assertEqual(stream.call_count,1)
        self.assertTrue(any('SOURCE BODY' in m['content'] for m in op.context[-1]['messages']))
        self.assertEqual(op.context[-1]['runtime_capabilities']['history_calls_remaining'],0)
        self.assertEqual(sum(e['event']=='tool' for e in op.trace),1)

    @mock.patch.object(ollama,'chat_stream')
    def test_duplicate_perspectives_and_zero_tools_are_valid_without_retries(self,stream):
        stream.side_effect=[iter(['The uncertainty remains.']),iter(['The uncertainty remains.']),iter([self.final()])]
        op=engine.operation(self.persona,'introspect',publish=True)
        engine.process_operation(op)
        self.assertEqual(op.status,'no_change',op.error)
        self.assertEqual(stream.call_count,3)
        self.assertEqual(self.persona.persona_cards.count(),1)
        self.assertEqual([e['event'] for e in op.trace],['inference']*3)
        second=op.context[1]['messages']
        self.assertIn({'role':'assistant','content':'The uncertainty remains.'},second)
        self.assertIn('ACTIVE FUNCTION: conserving',second[0]['content'])
        self.assertNotIn(engine.CONSERVATOR_INSTRUCTIONS,second[1]['content'])
        self.assertNotIn('Introspection is not enabled in this invocation',second[0]['content'])
        self.assertTrue(all(c['tools'] for c in op.context))
        self.assertTrue(all(c['packing']['schema_chars']+c['packing']['message_chars']<=c['packing']['budget_chars'] for c in op.context))
        final=op.context[-1]
        self.assertEqual(sum(m['role']=='assistant' and m['content']=='The uncertainty remains.' for m in final['messages']),2)
        self.assertEqual([p['perspective'] for p in final['packing']['protected_perspectives']],['deliberating','conserving'])

    @mock.patch.object(ollama,'chat_stream')
    def test_no_final_inference_when_full_perspectives_cannot_fit(self,stream):
        stream.side_effect=[iter(['x'*6500]),iter(['y'*6500])]
        op=engine.operation(self.persona,'introspect',publish=True)
        engine.process_operation(op)
        self.assertEqual(op.status,'failed')
        self.assertIn('Protected perspectives: deliberating, conserving',op.error)
        self.assertEqual(stream.call_count,2)
        self.assertEqual(len(op.result['dialogue']),2)
        self.assertEqual(self.persona.persona_cards.count(),1)

    @mock.patch.object(ollama,'stream_events')
    def test_retrieved_source_survives_into_later_function_as_native_exchange(self,transport):
        transport.side_effect=[iter([{'message':{'tool_calls':[{'function':{'name':'record','arguments':{'kind':'encounter','id':self.source.pk}}}]},'done':True}]),
            iter([{'message':{'content':'The source states the case remained closed.'},'done':True}]),
            iter([{'message':{'content':'I agree with that limited reading.'},'done':True}]),
            iter([{'message':{'content':self.final()},'done':True}])]
        op=engine.operation(self.persona,'introspect')
        engine.process_operation(op)
        self.assertEqual(op.status,'no_change',op.error)
        self.assertEqual(transport.call_count,4)
        later=op.context[2]['messages']
        self.assertTrue(any(m['role']=='tool' and 'SOURCE BODY' in m['content'] for m in later))
        self.assertTrue(any(m.get('tool_calls') for m in later))
        self.assertFalse(any('SOURCE BODY' in m['content'] for m in op.context[0]['messages']))
        self.assertEqual(op.trace[1]['channel'],'native')
        self.assertEqual(op.context[0]['supplied_history_pages'],[])
        self.assertEqual(op.context[2]['supplied_history_pages'][0]['id'],self.source.pk)
        self.assertEqual(op.context[2]['supplied_history_pages'][0]['part'],'text')

    @mock.patch.object(ollama,'chat_stream')
    def test_no_change_with_nonnull_summary_fails_without_publishing(self,stream):
        stream.side_effect=[iter(['Same.']),iter(['Same.']),iter([self.final(summary='Paraphrase.')])]
        op=engine.operation(self.persona,'introspect',publish=True)
        engine.process_operation(op)
        self.assertEqual(op.status,'failed')
        self.assertIn('null summary',op.error)
        self.assertEqual(self.persona.persona_cards.count(),1)
        self.assertEqual(len(op.result['dialogue']),3)

    def test_catalog_is_navigation_and_missing_lineage_is_unknown(self):
        catalog=recollection.history_catalog(self.persona,self.card)
        self.assertEqual(catalog['current_continuity']['source_encounter_ids'],[self.source.pk])
        self.assertEqual(catalog['current_continuity']['lineage_availability'],'unknown')
        self.assertNotIn('SOURCE BODY',json.dumps(catalog))
        self.assertNotIn('A revisable interpretation',json.dumps(catalog))

    @mock.patch.object(ollama,'chat_stream')
    def test_explicit_text_fallback_still_runs_optional_recollection(self,stream):
        stream.side_effect=[iter(['{"tool":"versions","arguments":{}}']),iter(['No further investigation.'])]
        op=engine.begin_invocation(self.persona,'test',recollection_protocol='text')
        answer=engine.controlled_reply(op,[{'role':'system','content':'Ada'},{'role':'user','content':'Question'}],'test')
        self.assertEqual(answer,'No further investigation.')
        self.assertEqual(op.context[0]['tools'],[])
        self.assertEqual(op.trace[1]['channel'],'text')
