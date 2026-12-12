from django.test import override_settings
"""Production capability, scheduling, delivery and migration invariants."""
import io
import json
import tempfile
from pathlib import Path
from unittest import mock

from django.apps import apps
from django.core.management import call_command
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import TestCase, TransactionTestCase, override_settings

from studio.models import (ChatMessage, ConservedEncounter, ContinuityCard, Conversation,
    Generation, MemoryOperation, Persona, PersonaContinuityCard, PersonaMemoryConfig, Series)
from studio.services import (conservation, deadcast, deadtalk, evolution, experimental_forks,
    generation, memory, memory_engine as engine, seance, series as diary)
from studio.services.coordination import ResourceBusy


def decision(summary=None, choice=None, reason='The experience leaves this interpretation open.'):
    return json.dumps({'decision':choice or ('revise' if summary else 'no_change'),
        'summary':summary,'reason':reason,'unresolved':['A question remains.'],
        'disagreements':['Two readings remain defensible.']})


@override_settings(MEMORY_AUTO_DISPATCH=False)
@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class UnifiedMemoryTests(TestCase):
    def setUp(self):
        self.persona = Persona.objects.create(name='A voice',slug='voice',persona_card='You examine testimony carefully.')
        self.card = PersonaContinuityCard.objects.create(persona=self.persona,version=7,
            summary='An inherited, unresolved position.')
        self.source = ConservedEncounter.objects.create(persona=self.persona,source_key='first',
            kind='event',label='A conserved question',input_text='A witness disagrees.',output_text='I leave it open.')

    def test_new_personas_share_capabilities_without_rebuilding_identity(self):
        for name in ['Anam','Nietzsche','Aristotle']:
            p = Persona.objects.create(name=name,slug=name.lower(),persona_card='Distinct '+name)
            cfg = conservation.configuration(p)
            self.assertEqual((cfg.profile,cfg.consolidation,cfg.introspection_enabled),('unified','conservator',True))
            self.assertEqual(p.persona_card,'Distinct '+name)
            self.assertEqual(p.persona_cards.count(),0)
        self.assertEqual(self.persona.persona_cards.get().version,7)

    def test_production_overlays_keep_old_stored_settings_and_budgets(self):
        row = PersonaMemoryConfig.objects.create(persona=self.persona,consolidation='legacy',
            context_chars=13000,output_tokens=2048,max_tool_calls=2)
        cfg = conservation.configuration(self.persona)
        self.assertEqual(cfg.consolidation,'conservator')
        self.assertTrue(cfg.introspection_enabled)
        self.assertEqual(cfg.context_chars,13000)
        row.refresh_from_db();self.assertEqual(row.consolidation,'legacy')
        conservation.configure(self.persona,'passive')
        self.assertEqual(conservation.configuration(self.persona).consolidation,'passive')

    def test_conserved_records_reject_rewrite_delete_and_upsert(self):
        self.source.output_text = 'A replacement'
        for action in [lambda:self.source.save(),lambda:self.source.delete(),
            lambda:ConservedEncounter.objects.filter(pk=self.source.pk).update(output_text='Replacement'),
            lambda:ConservedEncounter.objects.filter(pk=self.source.pk).delete(),
            lambda:ConservedEncounter.objects.bulk_update([self.source],['output_text']),
            lambda:ConservedEncounter.objects.bulk_create([self.source],update_conflicts=True,
                update_fields=['output_text'],unique_fields=['persona','source_key'])]:
            with self.assertRaises(ValueError):action()
        self.source.refresh_from_db();self.assertEqual(self.source.output_text,'I leave it open.')

    @mock.patch.object(engine.ollama,'chat_stream')
    def test_external_delivery_is_durable_idempotent_and_recipient_scoped(self, stream):
        other = Persona.objects.create(name='Bystander',slug='bystander')
        row = conservation.conserve_external(self.persona,'feed:123','Delivered letter','A purple witness declines certainty.')
        repeated = conservation.conserve_external(self.persona,'feed:123','Changed','Rewritten')
        self.assertEqual(row.pk,repeated.pk)
        self.assertEqual(repeated.input_text,'A purple witness declines certainty.')
        self.assertEqual(other.encounters.count(),0)
        self.assertEqual(row.consolidation_operations.get().status,'queued')
        self.assertIn('purple witness',memory.memory_context(self.persona,'purple'))
        stream.assert_not_called()

    @mock.patch.object(engine.ollama,'chat_stream')
    def test_bounded_batch_preserves_all_individual_sources(self, stream):
        sources = [self.source]+[self.source_row(str(i)) for i in range(3)]
        op = engine.operation(self.persona,'consolidate',encounters=sources)
        stream.return_value = iter([decision('A tentative shared interpretation.')])
        engine.process_operation(op)
        self.assertEqual(op.status,'succeeded',op.error)
        self.assertEqual(set(self.persona.persona_cards.first().sources.all()),set(sources))
        payload = json.loads(op.context[0]['messages'][1]['content'].split('\n',1)[1])
        self.assertEqual(set(payload['encounter_ids']),{e.pk for e in sources})
        self.assertIn('SAME persona',op.context[0]['messages'][0]['content'])
        self.assertEqual(engine.operation(self.persona,'consolidate',encounters=sources).pk,op.pk)
        self.assertEqual(stream.call_count,1)

    def source_row(self, key, **kwargs):
        return ConservedEncounter.objects.create(persona=self.persona,source_key=key,
            label=key,kind='event',output_text='A separate contribution '+key,**kwargs)

    def test_batch_bounds_ownership_and_overlapping_claims(self):
        second = self.source_row('second')
        engine.operation(self.persona,'consolidate',self.source)
        with self.assertRaises(ValueError):engine.operation(self.persona,'consolidate',encounters=[self.source,second])
        outsider = Persona.objects.create(name='Other',slug='other')
        foreign = ConservedEncounter.objects.create(persona=outsider,source_key='outside',kind='event',label='Outside')
        with self.assertRaises(ValueError):engine.operation(self.persona,'consolidate',encounters=[second,foreign])
        five = [second]+[self.source_row(str(i)) for i in range(4)]
        with self.assertRaises(ValueError):engine.operation(self.persona,'consolidate',encounters=five)
        with self.assertRaises(ValueError):engine.operation(self.persona,'consolidate',encounters=[second,second])

    def test_backlog_queue_is_bounded_and_skips_linked_publications(self):
        for i in range(5):self.source_row(str(i))
        self.source_row('publication',provenance={'publication_record':True})
        batch1 = engine.queue_pending(self.persona,4)
        batch2 = engine.queue_pending(self.persona,4)
        self.assertEqual(batch1.sources.count(),4)
        self.assertEqual(batch2.sources.count(),2)
        self.assertFalse(set(batch1.sources.all()) & set(batch2.sources.all()))
        self.assertIsNone(engine.queue_pending(self.persona,4))

    @mock.patch.object(engine.ollama,'chat_stream')
    def test_no_change_keeps_uncertainty_and_does_not_create_a_version(self, stream):
        stream.return_value = iter([decision()])
        op = engine.operation(self.persona,'consolidate',self.source)
        engine.process_operation(op)
        self.assertEqual(op.status,'no_change',op.error)
        self.assertEqual(self.persona.persona_cards.count(),1)
        self.assertEqual(op.result['disagreements'],['Two readings remain defensible.'])
        self.assertEqual(op.result['unresolved'],['A question remains.'])
        self.assertFalse([t for t in op.trace if t['event']=='tool'])
        self.assertIn('decision',op.context[0]['response_format']['oneOf'][0]['properties'])

    @mock.patch.object(engine.ollama,'chat_stream')
    def test_model_deferral_blocks_later_work_and_resumes_with_audit(self, stream):
        first = engine.operation(self.persona,'consolidate',self.source)
        later = engine.operation(self.persona,'consolidate',self.source_row('later'))
        stream.return_value = iter([decision(choice='defer')]);engine.process_operation(first)
        self.assertEqual(first.status,'deferred',first.error)
        engine.process_operation(later);self.assertEqual(later.status,'queued')
        self.assertEqual(stream.call_count,1)
        engine.retry(first)
        stream.return_value = iter([decision('A limited revision.')]);engine.process_operation(first)
        self.assertEqual(first.status,'succeeded',first.error)
        retry = next(t for t in first.trace if t['event']=='retry')
        self.assertEqual(retry['prior_result']['decision'],'defer')
        stream.return_value = iter([decision()]);engine.process_operation(later)
        self.assertEqual(later.parent_id,first.result['continuity_id'])

    @mock.patch.object(engine.ollama,'chat_stream',side_effect=ResourceBusy('Occupied'))
    def test_resource_deferral_keeps_claim_and_does_not_block_other_personas(self, stream):
        op = engine.operation(self.persona,'consolidate',self.source);engine.process_operation(op)
        self.assertEqual(op.status,'deferred')
        self.assertEqual(op.sources.get(),self.source)
        blocked = engine.operation(self.persona,'introspect')
        other = Persona.objects.create(name='Other',slug='other')
        free = engine.operation(other,'introspect')
        self.assertEqual(list(engine.runnable_operations()),[free])
        self.assertEqual(self.persona.persona_cards.count(),1)

    def test_manual_defer_cancel_and_resume_preserve_provenance(self):
        op = engine.operation(self.persona,'consolidate',self.source)
        engine.defer(op,'Human priority')
        self.assertEqual(op.result['reason'],'Human priority')
        engine.cancel(op);self.assertEqual(op.status,'cancelled')
        engine.retry(op);self.assertEqual(op.status,'queued')
        self.assertFalse(op.cancel_requested)
        self.assertEqual(op.sources.get(),self.source)
        self.assertEqual(self.source.output_text,'I leave it open.')

    @mock.patch.object(engine.ollama,'chat_stream')
    def test_stale_parent_cannot_publish(self, stream):
        op = engine.operation(self.persona,'consolidate',self.source)
        def interfere(*args,**kwargs):
            PersonaContinuityCard.objects.create(persona=self.persona,version=8,parent=self.card,summary='Concurrent version')
            yield decision('Stale proposed version')
        stream.side_effect=interfere;engine.process_operation(op)
        self.assertEqual(op.status,'conflict')
        self.assertEqual(self.persona.persona_cards.count(),2)
        self.assertEqual(op.result['summary'],'Stale proposed version')

    @mock.patch.object(engine.ollama,'chat_stream')
    def test_persona_and_series_interpretations_remain_distinct(self, stream):
        series = Series.objects.create(persona=self.persona,title='Diary',slug='diary')
        original = ContinuityCard.objects.create(persona=self.persona,series=series,version=3,summary='A literary motif')
        stream.side_effect=[iter([decision()]),iter([decision('A new series motif')])]
        op = engine.operation(self.persona,'consolidate',self.source,series_id=series.pk)
        engine.process_operation(op)
        self.assertEqual(op.status,'succeeded',op.error)
        self.assertEqual(self.persona.persona_cards.count(),1)
        self.assertEqual(series.continuity_cards.first().parent,original)
        self.assertEqual(op.result['series_interpretation']['unresolved'],['A question remains.'])

    @mock.patch.object(engine.ollama,'chat_stream')
    def test_series_deferral_does_not_partially_publish_persona_revision(self, stream):
        series = Series.objects.create(persona=self.persona,title='Diary',slug='diary')
        stream.side_effect=[iter([decision('A proposed persona revision')]),iter([decision(choice='defer')])]
        op=engine.operation(self.persona,'consolidate',self.source,series_id=series.pk);engine.process_operation(op)
        self.assertEqual(op.status,'deferred',op.error)
        self.assertEqual(self.persona.persona_cards.count(),1)
        self.assertEqual(series.continuity_cards.count(),0)
        self.assertEqual(op.result['series_interpretation']['decision'],'defer')

    @mock.patch.object(engine.ollama,'chat_stream')
    def test_all_literary_builders_use_memory_and_the_same_optional_tools(self, stream):
        series = Series.objects.create(persona=self.persona,title='Diary',slug='diary')
        ContinuityCard.objects.create(persona=self.persona,series=series,version=2,summary='A literary marker')
        conversation=Conversation.objects.create(persona=self.persona)
        messages=[seance.turn_messages(conversation,'On testimony')[0],
            deadtalk.talk_messages(self.persona,'On testimony'),
            diary.propose_messages(series,[]),diary.entry_messages(series,'Investigate','On testimony',1),
            deadcast.topic_messages(self.persona),
            deadcast.host_messages(self.persona,'On testimony','Earlier words',['Guest'],['Guest'],'opening'),
            deadcast.guest_messages(self.persona,'Host','On testimony','Earlier words',['Guest'])]
        for index,built in enumerate(messages):
            with self.subTest(interface=index):
                self.assertIn('I leave it open.','\n'.join(m['content'] for m in built))
                op=engine.begin_invocation(self.persona,'appearance')
                stream.return_value=iter(['An unchanged question.'])
                self.assertEqual(''.join(engine.stream_invocation(op,built)),'An unchanged question.')
                self.assertEqual({t['function']['name'] for t in op.context[0]['tools']},
                    {'search','record','versions','compare','sources','mechanism','introspect',
                     'petition','petition_read','petition_respond'})
                self.assertNotIn('tool_choice',stream.call_args.kwargs)
                self.assertEqual(op.context[0]['retrieved_candidates'][0]['kind'],'encounter')

    @mock.patch.object(engine.ollama,'chat_stream')
    @override_settings(GENERATION_MAX_TOKENS=4096)
    def test_unified_writing_preserves_long_form_budget_and_explicit_overrides(self, stream):
        stream.side_effect=lambda *args,**kwargs:iter(['A complete work.'])
        for kind in ['talk','diary','appearance']:
            list(engine.persona_stream(self.persona,memory.context_messages('A voice','Write a work.'),kind=kind))
            self.assertEqual(stream.call_args.kwargs['options']['num_predict'],4096)
        list(engine.persona_stream(self.persona,memory.context_messages('A voice','Briefly.'),
            kind='talk',options={'num_predict':512}))
        self.assertEqual(stream.call_args.kwargs['options']['num_predict'],512)

    @mock.patch.object(engine.ollama,'chat_stream',return_value=iter(['A brief answer.']))
    def test_large_optional_context_cannot_displace_current_question(self, stream):
        messages=deadcast.guest_messages(self.persona,'Host','PINNED-NEEDLE',
            'Older words '*1800,['Guest'],research_block='Research '*3000)
        op=engine.begin_invocation(self.persona,'appearance')
        list(engine.stream_invocation(op,messages))
        submitted=op.context[0]
        self.assertIn('PINNED-NEEDLE','\n'.join(m['content'] for m in submitted['messages']))
        self.assertTrue(submitted['packing']['omitted_groups'])
        self.assertLessEqual(submitted['packing']['message_chars']+submitted['packing']['schema_chars'],16000)

    @mock.patch.object(engine.ollama,'chat_stream')
    def test_partial_buffered_output_is_conserved_without_interpretation(self, stream):
        op=engine.begin_invocation(self.persona,'appearance')
        def interrupted(*args,**kwargs):
            yield 'A partial thought'
            MemoryOperation.objects.filter(pk=op.pk).update(cancel_requested=True)
            raise engine.Cancelled('Stop')
        stream.side_effect=interrupted
        with self.assertRaises(engine.Cancelled):list(engine.stream_invocation(op,
            memory.context_messages('You are a voice.','Speak.')))
        self.assertEqual(op.result['partial_text'],'A partial thought')
        row=self.persona.encounters.get(kind='incomplete_operation')
        self.assertEqual(row.output_text,'A partial thought')
        self.assertEqual(row.status,'cancelled')
        self.assertFalse(row.consolidation_operations.exists())

    @mock.patch.object(engine.ollama,'chat_stream',return_value=iter(['Only my own turn.']))
    @mock.patch.object(memory,'remember')
    def test_publication_does_not_deliver_later_turns_or_duplicate_consolidation(self, remember, stream):
        operations=[]
        list(engine.persona_stream(self.persona,memory.context_messages('A voice','A question'),
            kind='deadcast_guest',operation_ids=operations))
        own=ConservedEncounter.objects.get(source_key=f'operation:{operations[0]}:experience')
        with tempfile.TemporaryDirectory() as tmp, override_settings(CONTENT_ROOT=Path(tmp)):
            work=generation.save_generation('deadcast','Published',[self.persona],
                '### A VOICE\n\nOnly my own turn.\n\n### OTHER\n\nLATER-UNDELIVERED-NEEDLE',
                invocation_ids=operations)
        self.assertEqual(self.persona.memory_operations.filter(kind='consolidate').count(),1)
        publication=conservation.generation_encounter(work,self.persona)
        self.assertTrue(publication.provenance['publication_record'])
        self.assertEqual(publication.provenance['delivery_operations'],operations)
        self.assertNotIn('LATER-UNDELIVERED-NEEDLE',memory.memory_context(self.persona,'Published'))
        self.assertEqual(own.context_snapshot,json.dumps(MemoryOperation.objects.get(pk=operations[0]).context,ensure_ascii=False))
        self.assertEqual(own.consolidation_operations.get().parameters['generation_id'],work.pk)

    @mock.patch.object(engine.ollama,'chat_stream',return_value=iter(['A completed thought.']))
    def test_conservation_survives_a_later_publication_failure(self, stream):
        operations=[]
        list(engine.persona_stream(self.persona,memory.context_messages('A voice','Think'),operation_ids=operations))
        with mock.patch.object(generation,'_write_file',side_effect=OSError('Disk unavailable')):
            with self.assertRaises(OSError):generation.save_generation('deadtalk','A work',[self.persona],
                'A completed thought.',invocation_ids=operations)
        self.assertTrue(self.persona.encounters.filter(output_text='A completed thought.').exists())
        self.assertEqual(self.persona.memory_operations.filter(kind='consolidate',status='queued').count(),1)

    @mock.patch.object(engine.ollama,'is_running',return_value=False)
    def test_workspace_hides_modes_for_production_and_retains_experiment_inspection(self, running):
        clone=experimental_forks.fork(self.persona,'Historical trial','passive')
        response=self.client.get('/persona/voice/memory/')
        self.assertContains(response,'Memory capabilities')
        self.assertNotContains(response,'<select name="mode">',html=False)
        self.assertContains(response,'Pending work')
        self.assertContains(response,'Recollection history')
        self.client.post('/persona/voice/memory/configure/',{'mode':'legacy'})
        self.assertEqual(conservation.configuration(self.persona).profile,'unified')
        self.assertContains(self.client.get('/'),'A voice')
        self.assertNotContains(self.client.get('/'),'Historical trial')
        self.assertContains(self.client.get('/?experiments=1'),'Historical trial')
        self.assertContains(self.client.get(f'/persona/{clone.slug}/memory/'),'Historical experiment settings')
        op=engine.operation(self.persona,'consolidate',self.source)
        self.client.post(f'/persona/voice/memory/operation/{op.pk}/defer/')
        data=self.client.get(f'/persona/voice/memory/operation/{op.pk}/').json()
        self.assertEqual(data['status'],'deferred');self.assertEqual(data['source_encounter_ids'],[self.source.pk])

    def test_production_retires_direct_archivist_series_updates(self):
        from studio.services import continuity
        series=Series.objects.create(persona=self.persona,title='Diary',slug='diary')
        with self.assertRaises(ValueError):continuity.save_update(series,'External biography')
        with self.assertRaises(ValueError):continuity.stream_update(series,'A new entry')
        self.assertEqual(series.continuity_cards.count(),0)

    @mock.patch.object(engine.ollama,'chat_stream')
    def test_finite_cli_batch_honors_limit_and_leaves_overflow_queued(self, stream):
        for source in [self.source,self.source_row('two'),self.source_row('three')]:
            engine.operation(self.persona,'consolidate',source)
        stream.side_effect=lambda *args,**kwargs:iter([decision()])
        call_command('memory_operations','run',limit=2,stdout=io.StringIO())
        self.assertEqual(self.persona.memory_operations.filter(status='no_change').count(),2)
        self.assertEqual(self.persona.memory_operations.filter(status='queued').count(),1)
        self.assertEqual(stream.call_count,2)

    def test_automatic_retrieval_supplies_relevant_older_experience(self):
        old=self.source_row('unique',input_text='A QUARTZ-NEEDLE inquiry')
        for i in range(4):self.source_row('recent'+str(i))
        block=memory.memory_context(self.persona,'QUARTZ-NEEDLE')
        self.assertIn('QUARTZ-NEEDLE',block)
        self.assertIn('[encounter:'+str(old.pk)+']',block)

    @mock.patch.object(engine.ollama,'chat_stream',return_value=iter(['I retain uncertainty.']))
    def test_long_persona_and_series_cards_cannot_starve_new_evidence(self, stream):
        self.card.summary='An old interpretation. '*500
        self.card.save()
        series=Series.objects.create(persona=self.persona,title='Long diary',slug='long-diary')
        ContinuityCard.objects.create(persona=self.persona,series=series,version=1,summary='A literary interpretation. '*500)
        body='Rowan saw only the exterior of an unopened copper case marked C-7F2A91. Its contents remain unverified.'
        self.source_row('new-evidence',input_text='',provenance={'own_contribution':body})
        conversation=Conversation.objects.create(persona=self.persona)
        messages,_=seance.turn_messages(conversation,'What did Rowan observe?')
        op=engine.begin_invocation(self.persona,'seance')
        list(engine.stream_invocation(op,messages))
        actual='\n'.join(m['content'] for m in op.context[0]['messages'])
        self.assertIn(body,actual)
        self.assertIn('Context excerpt',actual)
        self.assertFalse([t for t in op.trace if t.get('event')=='tool'])
        self.assertEqual(self.card.summary,PersonaContinuityCard.objects.get(pk=self.card.pk).summary)

    @mock.patch.object(engine.ollama,'chat_stream')
    def test_introspection_remains_optional_and_preserves_full_prior_views(self, stream):
        stream.side_effect=[iter(['A deliberating doubt.']),iter(['A conserving qualification.']),iter([decision()])]
        op=engine.operation(self.persona,'introspect',publish=False)
        engine.process_operation(op)
        self.assertEqual(op.status,'no_change',op.error)
        self.assertEqual(self.persona.persona_cards.count(),1)
        final=op.context[-1]
        self.assertEqual(len(final['packing']['protected_perspectives']),2)
        self.assertIn('A deliberating doubt.','\n'.join(m['content'] for m in final['messages']))
        self.assertIn('A conserving qualification.','\n'.join(m['content'] for m in final['messages']))
        self.assertFalse([t for t in op.trace if t.get('event')=='tool'])

    @mock.patch.object(engine.ollama,'chat_stream')
    def test_migration_backfill_is_idempotent_and_never_interprets_or_merges_forks(self, stream):
        clone=experimental_forks.fork(self.persona,'Old fork','passive')
        work=Generation.objects.create(kind='deadtalk',title='Old work',markdown='Historical words')
        work.personas.set([self.persona,clone])
        for _ in range(2):call_command('converge_memory',stdout=io.StringIO())
        self.assertEqual(self.persona.encounters.filter(source_key=f'generation:{work.pk}').count(),1)
        self.assertFalse(clone.encounters.filter(source_key=f'generation:{work.pk}').exists())
        self.assertEqual(self.persona.persona_cards.get().version,7)
        self.assertEqual(self.persona.memory_operations.count(),0)
        self.assertEqual(clone.memory_config.profile,'experimental')
        stream.assert_not_called()


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class UnifiedMigrationTests(TransactionTestCase):
    def test_schema_migration_preserves_old_identity_modes_operations_and_lineage(self):
        executor=MigrationExecutor(connection);executor.migrate([('studio','0011_message_processing_status')])
        old=executor.loader.project_state([('studio','0011_message_processing_status')]).apps
        P=old.get_model('studio','Persona');C=old.get_model('studio','PersonaMemoryConfig')
        E=old.get_model('studio','ConservedEncounter');O=old.get_model('studio','MemoryOperation')
        Card=old.get_model('studio','PersonaContinuityCard')
        original=P.objects.create(name='Original',slug='original',persona_card='Inherited identity')
        card=Card.objects.create(persona=original,version=12,summary='Inherited continuity')
        fork=P.objects.create(name='Experimental',slug='experimental',persona_card='Inherited identity')
        cfg=C.objects.create(persona=fork,forked_from=original,consolidation='passive',introspection_enabled=False)
        e=E.objects.create(persona=fork,source_key='old',kind='event',label='Old',output_text='Original text')
        op=O.objects.create(persona=fork,kind='consolidate',encounter=e,mode='passive',status='no_change',
            parameters={'configuration':{'consolidation':'passive','introspection_enabled':False}},trace=[{'old':'trace'}])
        try:
            executor=MigrationExecutor(connection);executor.migrate([('studio','0017_quiet_observation_spacing')])
            self.assertEqual(Persona.objects.get(pk=original.pk).persona_card,'Inherited identity')
            self.assertEqual(PersonaContinuityCard.objects.get(pk=card.pk).version,12)
            row=PersonaMemoryConfig.objects.get(pk=cfg.pk)
            self.assertEqual((row.profile,row.consolidation,row.introspection_enabled),('experimental','passive',False))
            saved=MemoryOperation.objects.get(pk=op.pk)
            self.assertEqual(saved.trace,[{'old':'trace'}]);self.assertEqual(saved.sources.get().pk,e.pk)
            self.assertNotIn('profile',saved.parameters['configuration'])
            self.assertTrue(conservation.configuration(Persona.objects.get(pk=original.pk)).introspection_enabled)
        finally:
            MigrationExecutor(connection).migrate([('studio','0018_timed_agora_sessions')])
