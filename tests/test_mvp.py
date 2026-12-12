from django.test import override_settings
import json
import tempfile
from pathlib import Path
from unittest import mock

from django.core.management import call_command
from django.test import Client, TestCase, override_settings

from studio.models import (ChatMessage, ConservedEncounter, ContinuityCard, Conversation,
                           CorpusDocument, Generation, MemoryOperation, Persona,
                           PersonaContinuityCard, Series)
from studio.services import conservation, evolution, experimental_forks, memory, memory_engine, ollama, recollection


def interpretation(summary=None, reason='The evidence does not warrant a change.', **extra):
    return json.dumps({'decision': 'revise' if summary is not None else 'no_change', 'summary': summary, 'reason': reason, 'unresolved': ['Still uncertain.'],
                       'disagreements': ['The earlier reading may remain defensible.'], **extra})


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9')
class MVPTests(TestCase):
    def setUp(self):
        self.persona = Persona.objects.create(name='Ada', slug='ada', persona_card='You examine analytical engines.')
        conservation.configure(self.persona, 'legacy')
        self.original = PersonaContinuityCard.objects.create(persona=self.persona, version=1, summary='An inherited uncertainty.')
        self.encounter = ConservedEncounter.objects.create(persona=self.persona, source_key='test:1',
            label='Inquiry', kind='seance', input_text='What follows?', output_text='I do not yet know.')

    def consolidate(self):
        op = memory_engine.operation(self.persona, 'consolidate', self.encounter, model='test-model')
        memory_engine.process_operation(op)
        op.refresh_from_db()
        return op

    @mock.patch('studio.services.ollama.chat_stream', return_value=iter(['Legacy card.']))
    def test_explicit_legacy_preserves_archivist_and_records_real_lineage(self, stream):
        op = self.consolidate()
        self.assertEqual(op.status, 'succeeded')
        card = self.persona.persona_cards.first()
        self.assertEqual(card.parent, self.original)
        self.assertEqual(card.model, 'test-model')
        self.assertEqual(list(card.sources.all()), [self.encounter])
        self.assertIn(evolution.PERSONA_CARD_INSTRUCTIONS, op.context[0]['messages'][0]['content'])
        self.assertEqual(self.original.provenance, {})
        self.assertEqual(self.original.mode, 'unknown')
        self.assertEqual(self.encounter.output_text, 'I do not yet know.')

    @mock.patch('studio.services.ollama.chat_stream')
    def test_passive_never_interprets_persona_or_series(self, stream):
        conservation.configure(self.persona, 'passive')
        series = Series.objects.create(persona=self.persona, title='Diary', slug='diary')
        op = memory_engine.operation(self.persona, 'consolidate', self.encounter, series_id=series.pk)
        memory_engine.process_operation(op)
        stream.assert_not_called()
        self.assertEqual(op.status, 'no_change')
        self.assertEqual(self.persona.persona_cards.count(), 1)
        self.assertEqual(series.continuity_cards.count(), 0)

    @mock.patch('studio.services.ollama.chat_stream')
    def test_conservator_same_persona_can_make_no_change(self, stream):
        conservation.configure(self.persona, 'conservator')
        stream.return_value = iter([interpretation()])
        op = self.consolidate()
        self.assertEqual(op.status, 'no_change')
        self.assertEqual(self.persona.persona_cards.count(), 1)
        system = op.context[0]['messages'][0]['content']
        self.assertIn('You are Ada', system)
        self.assertIn('Persona Conservator', system)
        self.assertIn('Still uncertain.', op.result['unresolved'])

    def test_long_input_cannot_remove_persona_response(self):
        self.encounter.input_text = 'question ' * 10000
        self.encounter.output_text = 'A response that must survive.'
        excerpt = conservation.encounter_excerpt(self.encounter, 2000)
        self.assertIn('A response that must survive.', excerpt)
        self.assertLessEqual(len(excerpt), 2000)

    @mock.patch('studio.services.ollama.chat_stream')
    def test_ordered_consolidation_reads_published_parent(self, stream):
        second_source = ConservedEncounter.objects.create(persona=self.persona, source_key='test:2', label='Second', kind='seance')
        first = memory_engine.operation(self.persona, 'consolidate', self.encounter)
        second = memory_engine.operation(self.persona, 'consolidate', second_source)
        stream.side_effect = [iter(['First update.']), iter(['Second update.'])]
        memory_engine.process_operation(second)
        self.assertEqual(second.status, 'queued')
        stream.assert_not_called()
        memory_engine.process_operation(first)
        memory_engine.process_operation(second)
        second.refresh_from_db()
        card = self.persona.persona_cards.first()
        self.assertEqual(card.parent.summary, 'First update.')
        self.assertIn('First update.', second.context[0]['messages'][1]['content'])

    @mock.patch('studio.services.ollama.chat_stream')
    def test_duplicate_consolidation_is_idempotent(self, stream):
        stream.return_value = iter(['Updated.'])
        first = self.consolidate()
        second = self.consolidate()
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(stream.call_count, 1)
        self.assertEqual(self.persona.persona_cards.count(), 2)

    @mock.patch('studio.services.ollama.chat_stream')
    def test_recollection_actually_continues_invocation_and_links_source(self, stream):
        conservation.configure(self.persona, 'conservator')
        earlier = ConservedEncounter.objects.create(persona=self.persona, source_key='earlier', label='Earlier evidence',
                                                    kind='diary', output_text='The original question remains open.')
        stream.side_effect = [iter([json.dumps({'tool': 'record', 'arguments': {'kind': 'encounter', 'id': earlier.pk}})]),
                              iter([interpretation('A tentative revised interpretation.', reason='The recovered original retains the uncertainty.')])]
        op = self.consolidate()
        self.assertEqual(op.status, 'succeeded')
        self.assertIn('The original question remains open.', op.context[1]['messages'][-1]['content'])
        self.assertEqual(op.trace[1]['request']['tool'], 'record')
        self.assertEqual(set(self.persona.persona_cards.first().sources.values_list('pk', flat=True)), {earlier.pk, self.encounter.pk})

    def test_recollection_scoped_paginated_and_honest_about_old_provenance(self):
        outsider = Persona.objects.create(name='Other', slug='other')
        secret = ConservedEncounter.objects.create(persona=outsider, source_key='secret', kind='event', label='Other history', output_text='Private other instance.')
        with self.assertRaises(ConservedEncounter.DoesNotExist):
            recollection.invoke(self.persona, 'record', {'id': secret.pk})
        for n in range(8):
            ConservedEncounter.objects.create(persona=self.persona, source_key=f'page:{n}', label='Page', kind='event')
        page = recollection.invoke(self.persona, 'search', {'limit': 2})
        self.assertEqual(len(page['items']), 2)
        self.assertEqual(page['next_offset'], 2)
        sources = recollection.invoke(self.persona, 'sources', {'version': 1})
        self.assertIn('unknown', sources['provenance']['availability'])
        self.assertEqual(sources['items'], [])

    @mock.patch('studio.services.ollama.chat_stream')
    def test_introspection_preserves_disagreement_without_publishing(self, stream):
        conservation.configure(self.persona, 'introspective')
        stream.side_effect = [iter(['I question the earlier certainty.']), iter(['The source may support two readings.']),
                              iter([interpretation('An alternative interpretation.', reason='Two readings remain plausible.')])]
        op = memory_engine.operation(self.persona, 'introspect', publish=False)
        memory_engine.process_operation(op)
        self.assertEqual(op.status, 'succeeded')
        self.assertEqual(len(op.result['dialogue']), 3)
        self.assertEqual(len(op.result['disagreements']), 1)
        self.assertEqual(self.persona.persona_cards.count(), 1)
        self.assertTrue(all('You are Ada' in c['messages'][0]['content'] for c in op.context))

    @mock.patch('studio.services.ollama.chat_stream')
    def test_introspection_can_publish_or_preserve_no_change(self, stream):
        conservation.configure(self.persona, 'introspective')
        stream.side_effect = [iter(['A question.']), iter(['A tension.']), iter([interpretation(None)])]
        op = memory_engine.operation(self.persona, 'introspect', publish=True)
        memory_engine.process_operation(op)
        self.assertEqual(op.status, 'no_change')
        self.assertEqual(self.persona.persona_cards.count(), 1)
        stream.side_effect = [iter(['A challenge.']), iter(['An uncertainty.']), iter([interpretation('A revised card.', reason='The previous reading omitted uncertainty.')])]
        op = memory_engine.operation(self.persona, 'introspect', publish=True)
        memory_engine.process_operation(op)
        self.assertEqual(self.persona.persona_cards.first().parent_id, self.original.pk)

    @mock.patch('studio.services.ollama.chat_stream')
    def test_cancellation_during_inference_does_not_publish(self, stream):
        op = memory_engine.operation(self.persona, 'consolidate', self.encounter)
        def chunks(*args, **kwargs):
            yield 'Partial interpretation.'
            MemoryOperation.objects.filter(pk=op.pk).update(cancel_requested=True)
            yield 'More output.'
        stream.side_effect = chunks
        memory_engine.process_operation(op)
        self.assertEqual(op.status, 'cancelled')
        self.assertEqual(self.persona.persona_cards.count(), 1)
        self.assertEqual(op.trace[0]['output'], 'Partial interpretation.')
        self.assertEqual(self.encounter.output_text, 'I do not yet know.')

    @mock.patch('studio.services.ollama.chat_stream')
    def test_failure_recovery_and_retry_retain_prior_trace(self, stream):
        def broken(*args, **kwargs):
            yield 'Incomplete.'
            raise ollama.OllamaError('stream interrupted')
        stream.side_effect = broken
        op = self.consolidate()
        self.assertEqual(op.status, 'failed')
        self.assertEqual(self.persona.persona_cards.count(), 1)
        self.assertEqual(op.trace[0]['output'], 'Incomplete.')
        memory_engine.retry(op)
        stream.side_effect = None
        stream.return_value = iter(['Recovered interpretation.'])
        memory_engine.process_operation(op)
        self.assertEqual(op.status, 'succeeded')
        self.assertEqual(op.trace[1]['event'], 'retry')
        self.assertEqual(op.trace[0]['output'], 'Incomplete.')
        abandoned = memory_engine.operation(self.persona, 'introspect')
        abandoned.status='running'; abandoned.save(update_fields=['status'])
        memory_engine.recover(abandoned)
        self.assertEqual(abandoned.status, 'interrupted')

    @mock.patch('studio.services.ollama.chat_stream')
    def test_stale_parent_does_not_publish_misleading_lineage(self, stream):
        def racing(*args, **kwargs):
            PersonaContinuityCard.objects.create(persona=self.persona, version=2, summary='An external update.')
            yield 'A stale interpretation.'
        stream.side_effect = racing
        op = self.consolidate()
        self.assertEqual(op.status, 'conflict')
        self.assertEqual(self.persona.persona_cards.count(), 2)
        self.assertEqual(op.trace[0]['output'], 'A stale interpretation.')

    @mock.patch('studio.views.evolution.evolve_async')
    @mock.patch('studio.services.memory.memory_context', return_value='A supplied memory.')
    @mock.patch('studio.services.ollama.chat_stream')
    def test_failed_conversation_conserves_partial_response_and_context(self, stream, _memory, evolve):
        def broken(*args, **kwargs):
            yield 'An unfinished response'
            raise ollama.OllamaError('connection lost')
        stream.side_effect = broken
        conversation = Conversation.objects.create(persona=self.persona)
        response = self.client.post(f'/api/conversation/{conversation.pk}/send/',
            json.dumps({'message': 'What remains?'}), content_type='application/json')
        body = b''.join(response.streaming_content).decode()
        self.assertIn('connection lost', body)
        reply = conversation.messages.get(role='persona')
        self.assertEqual(reply.status, 'partial')
        snapshot = self.persona.encounters.get(source_key=f'message:{reply.pk}')
        self.assertEqual(snapshot.output_text, 'An unfinished response')
        self.assertEqual(snapshot.context_snapshot, 'A supplied memory.')
        self.assertEqual(snapshot.input_text, 'What remains?')
        self.assertEqual(self.persona.memory_operations.get().status, 'failed')
        evolve.assert_not_called()

    @mock.patch('studio.services.ollama.chat_stream')
    def test_tool_budget_is_finite_even_if_model_keeps_requesting(self, stream):
        conservation.configure(self.persona, 'conservator', max_tool_calls=1)
        request = json.dumps({'tool': 'versions', 'arguments': {}})
        stream.side_effect = lambda *a, **k: iter([request])
        op = self.consolidate()
        self.assertEqual(op.status, 'failed')
        self.assertEqual(stream.call_count, 3)
        self.assertEqual(self.persona.persona_cards.count(), 1)

    def test_exact_context_budget_and_version_comparison(self):
        supplied = memory_engine.bounded_messages([{'role': 'system', 'content': 's'*10000},
            {'role': 'user', 'content': 'u'*10000}, {'role': 'user', 'content': 'v'*10000}], 6000)
        self.assertLessEqual(sum(len(m['content']) for m in supplied), 6000)
        PersonaContinuityCard.objects.create(persona=self.persona, version=2, parent=self.original, summary='A newly tentative reading.')
        comparison = recollection.invoke(self.persona, 'compare', {'left':1, 'right':2})
        self.assertIn('-An inherited uncertainty.', comparison['diff'])
        self.assertIn('+A newly tentative reading.', comparison['diff'])

    def test_historical_import_is_idempotent_and_leaves_cards_unchanged(self):
        conversation = Conversation.objects.create(persona=self.persona)
        ChatMessage.objects.create(conversation=conversation, role='user', content='Earlier input')
        ChatMessage.objects.create(conversation=conversation, persona=self.persona, role='persona', content='Earlier response')
        call_command('conserve_history', verbosity=0)
        count = ConservedEncounter.objects.count()
        call_command('conserve_history', verbosity=0)
        self.assertEqual(ConservedEncounter.objects.count(), count)
        self.original.refresh_from_db()
        self.assertEqual(self.original.summary, 'An inherited uncertainty.')
        imported = self.persona.encounters.exclude(pk=self.encounter.pk).get()
        self.assertIn('inferred', imported.provenance['question_link'])

    def test_fork_isolates_corpus_continuity_sources_and_future_works(self):
        CorpusDocument.objects.create(persona=self.persona, source_type='paste', title='Notes', text='Original text')
        self.original.sources.add(self.encounter)
        clone = experimental_forks.fork(self.persona, 'Ada trial', 'passive')
        self.assertEqual(clone.persona_cards.first().summary, self.original.summary)
        self.assertEqual(clone.persona_cards.first().updated_at, self.original.updated_at)
        cloned_source = clone.persona_cards.first().sources.get()
        self.assertNotEqual(cloned_source.pk, self.encounter.pk)
        PersonaContinuityCard.objects.create(persona=clone, version=2, parent=clone.persona_cards.first(), summary='Independent future')
        doc = clone.documents.get(); doc.text='Different text'; doc.save()
        self.assertEqual(self.persona.persona_cards.count(), 1)
        self.assertEqual(self.persona.documents.get().text, 'Original text')
        self.assertEqual(conservation.configuration(self.persona).consolidation, 'legacy')
        self.assertEqual(conservation.configuration(clone).consolidation, 'passive')

    def test_workspace_controls_and_instance_scoping(self):
        response = self.client.get('/persona/ada/memory/')
        self.assertContains(response, 'Intellectual history')
        self.assertContains(response, 'Passive Conservation')
        self.assertContains(response, 'Recover original')
        response = self.client.post('/persona/ada/memory/configure/', {'mode':'introspective', 'context_chars':6000})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(conservation.configuration(self.persona).introspection_enabled)
        outsider = Persona.objects.create(name='Other', slug='other')
        op = memory_engine.operation(outsider, 'introspect')
        self.assertEqual(self.client.get(f'/persona/ada/memory/operation/{op.pk}/').status_code, 404)
        csrf_client = Client(enforce_csrf_checks=True)
        self.assertEqual(csrf_client.post('/persona/ada/memory/configure/', {'mode':'passive'}).status_code,403)

    @mock.patch.object(ollama, 'stream_events')
    def test_eof_without_completion_is_an_error(self, post):
        response = mock.MagicMock(); response.status_code=200
        response.iter_lines.return_value=[b'{"message":{"content":"Partial"}}']
        post.return_value=(json.loads(line) for line in response.iter_lines.return_value)
        with self.assertRaises(ollama.OllamaError):
            list(ollama.chat_stream([{'role':'user','content':'Test'}]))

    @mock.patch('studio.services.ollama.chat_stream')
    def test_series_and_persona_publication_are_atomic_on_failure(self, stream):
        conservation.configure(self.persona, 'conservator')
        series = Series.objects.create(persona=self.persona, slug='diary', title='Diary')
        stream.side_effect = [iter([interpretation('A persona revision.', reason='A tentative discovery.')]),
                              ollama.OllamaError('series inference failed')]
        op = memory_engine.operation(self.persona, 'consolidate', self.encounter, series_id=series.pk)
        with self.assertLogs(memory_engine.logger, level='ERROR'):
            memory_engine.process_operation(op)
        self.assertEqual(op.status, 'failed')
        self.assertEqual(self.persona.persona_cards.count(), 1)
        self.assertEqual(series.continuity_cards.count(), 0)

    @mock.patch('studio.services.ollama.chat_stream')
    def test_resource_contention_defers_recoverably_after_start(self, stream):
        from studio.services.coordination import ResourceBusy
        stream.side_effect = ResourceBusy('inference occupied')
        op = memory_engine.operation(self.persona, 'consolidate', self.encounter)
        memory_engine.process_operation(op)
        self.assertEqual(op.status, 'deferred')
        self.assertIn('occupied', op.error)
        self.assertEqual(self.persona.persona_cards.count(), 1)

    def test_recover_refuses_to_interrupt_a_live_invocation(self):
        from studio.services.coordination import host_lock, ResourceBusy
        op = memory_engine.begin_invocation(self.persona, 'seance')
        with host_lock(f'operation-{op.pk}', timeout=0):
            with self.assertRaises(ResourceBusy):
                memory_engine.recover(op)
        op.refresh_from_db()
        self.assertEqual(op.status, 'running')

    def test_running_worker_cannot_be_overwritten_by_duplicate_run(self):
        from studio.services.coordination import host_lock
        op = memory_engine.operation(self.persona, 'consolidate', self.encounter)
        op.status='running'; op.save(update_fields=['status'])
        with host_lock('memory-publication', timeout=0):
            memory_engine.process_operation(op)
        op.refresh_from_db()
        self.assertEqual(op.status, 'running')

    @mock.patch('studio.services.ollama.chat_stream')
    def test_persona_initiated_introspection_is_real_and_nonrecursive(self, stream):
        conservation.configure(self.persona, 'introspective')
        stream.side_effect = [iter([json.dumps({'tool':'introspect','arguments':{'question':'What remains uncertain?'}})]),
            iter(['I challenge the compression.']), iter(['Two interpretations remain possible.']),
            iter([interpretation()]), iter(['My uncertainty remains unresolved.'])]
        op = memory_engine.begin_invocation(self.persona, 'seance')
        text = ''.join(memory_engine.stream_invocation(op, [
            {'role':'system','content':'You are Ada.'}, {'role':'user','content':'Examine this.'}]))
        self.assertEqual(text, 'My uncertainty remains unresolved.')
        child = self.persona.memory_operations.get(kind='introspect')
        self.assertEqual(child.status, 'no_change')
        self.assertEqual(len(child.result['dialogue']), 3)
        self.assertIn('no_change', op.context[-1]['messages'][-1]['content'])
        self.assertNotIn('- introspect:', child.context[0]['messages'][0]['content'])

    def test_historical_mechanism_and_context_are_recoverable_with_pagination(self):
        op = memory_engine.operation(self.persona, 'consolidate', self.encounter)
        op.context=[{'messages':[{'role':'system','content':'A historical instruction.'}]}]
        op.save(update_fields=['context'])
        result = recollection.invoke(self.persona, 'record', {'kind':'operation','id':op.pk, 'limit':20})
        self.assertEqual(result['next_offset'], 20)
        rest = recollection.invoke(self.persona, 'record', {'kind':'operation','id':op.pk, 'offset':20})
        self.assertIn('historical instruction', rest['text'])

    @mock.patch('studio.services.ollama.chat_stream')
    def test_failed_writing_is_conserved_without_a_new_interpretation(self, stream):
        def interrupted(*args, **kwargs):
            yield 'A partial diary thought.'
            raise ollama.OllamaError('lost connection')
        stream.side_effect=interrupted
        with self.assertRaises(ollama.OllamaError):
            list(memory_engine.persona_stream(self.persona, [{'role':'system','content':'Ada'},
                                                          {'role':'user','content':'Write.'}], kind='diary'))
        record = self.persona.encounters.get(kind='incomplete_operation')
        self.assertEqual(record.output_text, 'A partial diary thought.')
        self.assertEqual(record.status, 'failed')
        self.assertEqual(self.persona.persona_cards.count(),1)

    def test_multiline_sse_and_disconnect_close_the_underlying_operation(self):
        from studio.views import _sse
        closed=[]
        def events():
            try:
                yield 'delta', 'First line.\n\nThird line.'
            finally:
                closed.append(True)
        response = _sse(events())
        body=b''.join(response.streaming_content).decode()
        self.assertIn('data: First line.\ndata: \ndata: Third line.\n\n',body)
        self.assertTrue(closed)

    @mock.patch.object(ollama, 'stream_events')
    def test_token_budget_exhaustion_is_incomplete(self, post):
        response=mock.MagicMock(); response.status_code=200
        response.iter_lines.return_value=[b'{"message":{"content":"Partial"}}', b'{"done":true,"done_reason":"length","eval_count":1200}']
        post.return_value=(json.loads(line) for line in response.iter_lines.return_value)
        stats={}
        with self.assertRaises(ollama.OllamaError):
            list(ollama.chat_stream([{'role':'user','content':'Write'}], stats=stats))
        self.assertEqual(stats['done_reason'],'length')

    def test_fork_preserves_historical_invocation_manifests_independently(self):
        original_op=memory_engine.operation(self.persona,'consolidate',self.encounter)
        original_op.status='succeeded'; original_op.context=[{'messages':[{'role':'system','content':'Actual prior instructions.'}]}]
        original_op.save(update_fields=['status','context'])
        self.original.provenance={'operation_id':original_op.pk}; self.original.save(update_fields=['provenance'])
        clone=experimental_forks.fork(self.persona,'Independent Ada','passive')
        inherited=clone.memory_operations.get()
        self.assertNotEqual(inherited.pk,original_op.pk)
        self.assertEqual(inherited.created_at,original_op.created_at)
        self.assertEqual(clone.persona_cards.first().provenance['operation_id'],inherited.pk)
        original_op.context=[]; original_op.save(update_fields=['context'])
        inherited.refresh_from_db()
        self.assertIn('Actual prior instructions.',json.dumps(inherited.context))

    def test_workspace_renders_successful_failed_and_empty_comparisons(self):
        PersonaContinuityCard.objects.create(persona=self.persona, version=2, summary='A different interpretation.')
        response=self.client.get('/persona/ada/memory/?left=1&right=2')
        self.assertContains(response,'--- v1')
        self.assertContains(response,'+++ v2')
        response=self.client.get('/persona/ada/memory/?left=1&right=1')
        self.assertEqual(response.status_code,200)
        response=self.client.get('/persona/ada/memory/?left=1&right=9999')
        self.assertContains(response,'matching query does not exist')

    def test_long_record_recollection_can_select_response_without_reading_all_input(self):
        self.encounter=ConservedEncounter.objects.create(persona=self.persona,source_key='long-record',
            kind='event',label='Long record',input_text='Question '*20000,output_text='I do not yet know.')
        result=recollection.invoke(self.persona,'record',{'id':self.encounter.pk,'part':'output'})
        self.assertEqual(result['text'],'I do not yet know.')
        self.assertGreater(result['input_chars'],100000)

    def test_deleting_original_message_does_not_delete_conserved_encounter(self):
        conversation=Conversation.objects.create(persona=self.persona)
        question=ChatMessage.objects.create(conversation=conversation,role='user',content='Original question.')
        reply=ChatMessage.objects.create(conversation=conversation,persona=self.persona,role='persona',content='Original response.')
        saved=conservation.conserve_message(reply,question)
        conversation.delete()
        saved.refresh_from_db()
        self.assertEqual(saved.input_text,'Original question.')
        self.assertEqual(saved.output_text,'Original response.')

    def test_backup_command_copies_sqlite_and_excludes_its_own_destination(self):
        import hashlib, sqlite3, tarfile
        from types import SimpleNamespace
        from studio.management.commands.backup_studio import Command
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            database=root/'db.sqlite3'
            with sqlite3.connect(database) as connection:
                connection.execute('CREATE TABLE studio_example (id INTEGER PRIMARY KEY, content TEXT)')
                connection.execute("INSERT INTO studio_example VALUES (1,'Original preserved text')")
            (root/'source.py').write_text('original = True')
            destination=root/'custom'/'snapshot'
            fake_settings=SimpleNamespace(BASE_DIR=root,DATABASES={'default':{'NAME':database}})
            with mock.patch('studio.management.commands.backup_studio.settings',fake_settings):
                Command().handle(destination=destination)
            with sqlite3.connect(destination/'db.sqlite3') as connection:
                self.assertEqual(connection.execute('SELECT content FROM studio_example').fetchone()[0],'Original preserved text')
            with tarfile.open(destination/'source-and-content.tar.gz') as archive:
                self.assertIn('source.py',archive.getnames())
                self.assertFalse(any(name.startswith('custom/snapshot') for name in archive.getnames()))
            manifest=json.loads((destination/'manifest.json').read_text())
            self.assertEqual(manifest['sha256']['db.sqlite3'],hashlib.sha256((destination/'db.sqlite3').read_bytes()).hexdigest())

    @mock.patch('studio.services.memory.remember')
    @mock.patch('studio.services.ollama.chat_stream',return_value=iter(['# First entry\n\nAn uncertainty remains.']))
    def test_passive_diary_workflow_conserves_without_any_card_updates(self, stream, remember):
        conservation.configure(self.persona,'passive')
        series=Series.objects.create(persona=self.persona,title='Diary',slug='diary')
        with tempfile.TemporaryDirectory() as directory, override_settings(CONTENT_ROOT=Path(directory)):
            response=self.client.post(f'/api/series/{series.pk}/write/',json.dumps({'topic':'An open question'}),content_type='application/json')
            body=b''.join(response.streaming_content).decode()
        self.assertIn('event: done',body)
        self.assertEqual(series.entries.count(),1)
        self.assertEqual(series.continuity_cards.count(),0)
        self.assertEqual(self.persona.persona_cards.count(),1)
        self.assertEqual(self.persona.memory_operations.get(kind='consolidate').status,'no_change')
        self.assertEqual(stream.call_count,1)
        self.assertEqual(self.persona.encounters.filter(kind='diary').count(),1)

    def test_concurrent_diary_request_reports_contention_without_generating(self):
        from studio.services.coordination import host_lock
        series=Series.objects.create(persona=self.persona,title='Diary',slug='diary')
        with host_lock(f'series-writing-{series.pk}',timeout=0), mock.patch('studio.services.ollama.chat_stream') as stream:
            response=self.client.post(f'/api/series/{series.pk}/write/',json.dumps({'topic':'A question'}),content_type='application/json')
            body=b''.join(response.streaming_content).decode()
            self.assertIn('busy',body)
            stream.assert_not_called()
        self.assertEqual(series.entries.count(),0)

    @mock.patch('studio.views.evolution.evolve_async')
    @mock.patch('studio.services.memory.memory_context',return_value='A memory snapshot.')
    @mock.patch('studio.services.ollama.chat_stream')
    def test_disconnect_conserves_partial_conversation_and_cancels_invocation(self, stream, memory_context, evolve):
        stream.return_value=iter(['A partial reply.','More text.'])
        conversation=Conversation.objects.create(persona=self.persona)
        response=self.client.post(f'/api/conversation/{conversation.pk}/send/',json.dumps({'message':'Tell me.'}),content_type='application/json')
        chunks=iter(response.streaming_content)
        while b'event: delta' not in next(chunks):
            pass
        response.close()
        reply=conversation.messages.get(role='persona')
        self.assertEqual(reply.status,'cancelled')
        self.assertEqual(reply.content,'A partial reply.')
        self.assertEqual(self.persona.memory_operations.get().status,'cancelled')
        self.assertEqual(self.persona.encounters.get(source_key=f'message:{reply.pk}').output_text,'A partial reply.')
        evolve.assert_not_called()

    @mock.patch('studio.services.ollama.chat_stream')
    def test_spoken_airtime_excludes_private_recollection_output_tokens(self, stream):
        conservation.configure(self.persona,'conservator')
        responses=iter([(json.dumps({'tool':'versions','arguments':{}}),10),('A spoken answer.',100)])
        def output(*args,**kwargs):
            text,count=next(responses)
            kwargs['stats']['eval_count']=count
            return iter([text])
        stream.side_effect=output
        op=memory_engine.begin_invocation(self.persona,'deadcast_guest')
        stats={}
        self.assertEqual(''.join(memory_engine.stream_invocation(op,[{'role':'system','content':'Ada'},{'role':'user','content':'Respond.'}],stats=stats)),'A spoken answer.')
        self.assertEqual(stats['eval_count'],100)
        self.assertEqual(op.metrics['eval_count'],110)

    @override_settings(OLLAMA_NUM_CTX=2048)
    @mock.patch('studio.services.ollama.chat_stream')
    def test_insufficient_context_reserve_fails_before_inference(self, stream):
        conservation.configure(self.persona,'conservator')
        with self.assertLogs(memory_engine.logger,level='ERROR'):
            op=self.consolidate()
        self.assertEqual(op.status,'failed')
        self.assertIn('insufficient input room',op.error)
        stream.assert_not_called()
        self.assertEqual(self.persona.persona_cards.count(),1)

    @mock.patch.object(ollama,'stream_events')
    def test_malformed_stream_cannot_silently_drop_output(self, post):
        response=mock.MagicMock(); response.status_code=200
        post.side_effect=ollama.TransportError('Malformed Ollama streaming JSON')
        with self.assertRaises(ollama.OllamaError):
            list(ollama.chat_stream([{'role':'user','content':'Speak'}]))
