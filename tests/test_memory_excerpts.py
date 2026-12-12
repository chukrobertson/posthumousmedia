"""Preserve original older insights while supplying truthful, bounded quotations."""
import hashlib
import json
from unittest import mock

from django.test import SimpleTestCase, TestCase, override_settings
from studio.models import Persona, PersonaContinuityCard, ConservedEncounter
from studio.services import memory, memory_excerpts as excerpts, introspection_context as packing, memory_engine as engine


class PassageTests(SimpleTestCase):
    def test_middle_insight_and_negation_remain_verbatim_with_checkable_spans(self):
        source=('A greeting without evidence. '*30+'\n\n'
                'The copper case remains unopened; its contents are not verified.\n\n'
                +'A customary farewell. '*30)
        text, receipt=excerpts.quote(source,230,'copper case contents')
        self.assertIn('The copper case remains unopened; its contents are not verified.',text)
        self.assertLessEqual(len(text),230)
        self.assertEqual(receipt['source_sha256'],hashlib.sha256(source.encode()).hexdigest())
        for a,z in receipt['spans']:self.assertIn(source[a:z],text)
        self.assertGreater(receipt['omitted_chars'],0)

    def test_explicit_qualification_is_not_separated_from_claim(self):
        source='A long preliminary note. '*35+'The lattice appears stable. However, this remains unverified. '+ 'A closing observation. '*35
        text, _=excerpts.quote(source,200,'lattice stable')
        if 'The lattice appears stable.' in text:
            self.assertIn('However, this remains unverified.',text)
        self.assertLessEqual(len(text),200)

    def test_a_sentence_that_does_not_fit_is_not_sliced_into_a_false_statement(self):
        source='Evidence '*100+'does not establish the claim.'
        text, receipt=excerpts.quote(source,100,'Evidence')
        self.assertEqual(receipt['spans'],[])
        self.assertIn('omitted text',text)
        self.assertNotIn('Evidence',text)


@override_settings(GOVERNOR_ENABLED=False,OLLAMA_URL='http://127.0.0.1:9',MEMORY_AUTO_DISPATCH=False,
                   MEMORY_CORPUS_EXCERPTS=0)
class RetentionTests(TestCase):
    def setUp(self):
        self.persona=Persona.objects.create(name='A voice',slug='retention',persona_card='A distinct historical identity.')
        self.old=PersonaContinuityCard.objects.create(persona=self.persona,version=1,
            summary='The amber lattice may preserve a distinct signature. This remains uncertain.')
        self.current=PersonaContinuityCard.objects.create(persona=self.persona,version=2,parent=self.old,
            summary='The latest discussion concerns a separate topic, with an unresolved question.')

    def encounter(self,key,body='A recent reflection.',**kwargs):
        return ConservedEncounter.objects.create(persona=self.persona,source_key=key,kind=kwargs.pop('kind','event'),label=key,
            input_text=kwargs.pop('input_text','An external assertion, not my conclusion.'),output_text=body,**kwargs)

    def test_archive_search_reaches_relevant_experience_beyond_newest_200(self):
        old=self.encounter('old evidence','The amber lattice may preserve a signature; this is unverified.')
        ConservedEncounter.objects.bulk_create([ConservedEncounter(persona=self.persona,source_key=f'recent-{i}',
            kind='event',label='An unrelated encounter',input_text='An unrelated question.',output_text='An unrelated response.') for i in range(205)])
        block=memory.memory_context(self.persona,'amber lattice signature')
        self.assertIn(f'[encounter:{old.pk}]',block)
        self.assertIn('this is unverified',block)
        self.assertIn('older topical experience',block)
        self.assertLessEqual(len(block),5000)

    def test_superseded_ancestor_is_labeled_and_unrelated_branch_is_not_selected(self):
        branch=PersonaContinuityCard.objects.create(persona=self.persona,version=3,parent=self.old,
            summary='The amber lattice signature has many amber lattice details.')
        self.encounter('recent')
        section=memory.older_continuity_section(self.persona,self.current,'amber lattice')
        self.assertEqual(section['id'],self.old.pk)
        self.assertIn('historical; may be superseded, not your current position',section['content'])
        self.assertNotIn(f'[persona_card:{branch.pk}]',section['content'])
        self.assertIn('This remains uncertain.',section['content'])

    def test_foreign_incomplete_and_undelivered_publication_records_are_excluded(self):
        other=Persona.objects.create(name='Other',slug='other-retention')
        foreign=ConservedEncounter.objects.create(persona=other,source_key='foreign',kind='event',label='amber lattice',output_text='FOREIGN-NEEDLE')
        failed=self.encounter('failed','FAILED-NEEDLE amber lattice',status='failed')
        publication=self.encounter('publication','UNDLVD-NEEDLE amber lattice',provenance={'publication_record':True})
        own=self.encounter('own','The amber lattice is unverified.')
        block=memory.memory_context(self.persona,'amber lattice')
        self.assertIn(f'[encounter:{own.pk}]',block)
        for excluded in [foreign,failed,publication]:self.assertNotIn(f'[encounter:{excluded.pk}]',block)

    def test_compact_memory_is_rendered_from_original_with_intact_labels_and_body(self):
        body='A conventional salutation. '*30+'\n\nThe amber lattice does not prove a surviving self.\n\n'+'A conventional ending. '*30
        event=self.encounter('old conclusion',json.dumps({'action':'reply','body':body,'reason':'A reply.'}),kind='agora')
        self.encounter('recent one');self.encounter('recent two')
        block=memory.memory_context(self.persona,'amber lattice surviving self')
        messages=memory.context_messages('Identity','Choose freely.',block)
        submitted, receipt=packing.pack(messages,2800)
        actual='\n'.join(m['content'] for m in submitted)
        self.assertIn(f'[encounter:{event.pk}]',actual)
        self.assertIn('YOUR CONTRIBUTION:\n',actual)
        self.assertIn('The amber lattice does not prove a surviving self.',actual)
        self.assertNotIn('YOUR CONTRIB\n',actual)
        source=[r for r in receipt['source_excerpts'] if r['kind']=='encounter' and r['id']==event.pk and r['field']=='output_text.body']
        self.assertTrue(source)
        for r in source:
            for a,z in r['spans']:self.assertIn(body[a:z],actual)
        self.assertLessEqual(receipt['message_chars'],2800)
        event.refresh_from_db();self.assertEqual(json.loads(event.output_text)['body'],body)

    @mock.patch.object(engine.ollama,'chat_stream')
    def test_conservator_receives_old_insight_and_can_choose_no_change_without_tools(self,stream):
        event=self.encounter('new encounter','The amber lattice remains an open question.')
        before=list(self.persona.persona_cards.values())
        stream.return_value=iter([json.dumps({'decision':'no_change','summary':None,'reason':'Older uncertainty remains appropriate.',
            'unresolved':['The original uncertainty remains.'],'disagreements':[]})])
        op=engine.operation(self.persona,'consolidate',event);engine.process_operation(op)
        self.assertEqual(op.status,'no_change',op.error)
        text='\n'.join(m['content'] for m in op.context[0]['messages'])
        self.assertIn(f'[persona_card:{self.old.pk}]',text)
        self.assertIn('may be superseded',text)
        self.assertFalse([t for t in op.trace if t.get('event')=='tool'])
        self.assertEqual(list(self.persona.persona_cards.values()),before)
        self.assertEqual(stream.call_count,1)

    def test_context_keeps_literal_headers_inside_source_as_data(self):
        event=self.encounter('quoted headings','## A heading in the original\nThe amber lattice remains uncertain.')
        block=memory.memory_context(self.persona,'amber lattice')
        submitted, receipt=packing.pack(memory.context_messages('Identity','Task',block),6000)
        groups=[g for g in receipt['omitted_groups'] if str(event.pk) in g]
        self.assertEqual(groups,[])
        actual='\n'.join(m['content'] for m in submitted)
        self.assertIn('## A heading in the original',actual)
        self.assertIn('The amber lattice remains uncertain.',actual)

    def test_declining_reason_is_preserved_without_being_labeled_as_public_speech(self):
        event=self.encounter('decline',json.dumps({'action':'none','body':'','reason':'The amber lattice requires more evidence.'}),kind='agora')
        text, receipt=excerpts.experience(event,700,'amber lattice')
        self.assertIn('YOUR RECORDED REASON (not a public contribution):',text)
        self.assertIn('The amber lattice requires more evidence.',text)
        self.assertEqual(receipt[1]['field'],'output_text.reason')

    def historical_pair(self):
        first=self.encounter('prism observation','The prism pattern persisted in the first trial. I tentatively accepted continuity of identity.')
        changed=self.encounter('prism counterexample','The prism fractured during the second trial. I withdrew the original identity claim because its predicted pattern failed.')
        a=PersonaContinuityCard.objects.create(persona=self.persona,version=3,parent=self.current,
            summary='The prism may preserve identity, according to an early interpretation.',
            provenance={'reason':'The first trial suggested a persistent pattern; this was tentative.','source_encounter_ids':[first.pk]})
        a.sources.add(first)
        b=PersonaContinuityCard.objects.create(persona=self.persona,version=4,parent=a,
            summary='The prism does not establish continuity of identity; the earlier interpretation was abandoned.',
            provenance={'reason':'The second trial contradicted the predicted persistent pattern.','source_encounter_ids':[changed.pk]})
        b.sources.add(changed)
        latest=PersonaContinuityCard.objects.create(persona=self.persona,version=5,parent=b,summary='The latest inquiry concerns an unrelated subject.')
        self.encounter('newest unrelated experience')
        return a,b,latest,first,changed

    def packed(self,topic,**kwargs):
        block=memory.memory_context(self.persona,topic,**kwargs)
        submitted,receipt=packing.pack(memory.context_messages('Identity','Choose freely.',block),6500)
        return '\n'.join(m['content'] for m in submitted),receipt

    def test_abandoned_insight_remains_accessible_with_its_original_reason_and_source(self):
        a,b,latest,first,changed=self.historical_pair()
        actual,receipt=self.packed('prism identity persistent pattern')
        self.assertIn(a.summary,actual)
        self.assertIn('The first trial suggested a persistent pattern; this was tentative.',actual)
        self.assertIn(f'[encounter:{first.pk}]',actual)
        self.assertIn('historical; may be superseded, not your current position',actual)
        self.assertEqual(list(self.persona.persona_cards.order_by('-version'))[0].pk,latest.pk)

    def test_old_unresolved_question_is_searchable_even_when_absent_from_recent_summary(self):
        source=self.encounter('old open question',input_text='Could the delta compass work without an observer?',body='I cannot answer that question from this trial.')
        old=PersonaContinuityCard.objects.create(persona=self.persona,version=3,parent=self.current,summary='A provisional framework.',
            provenance={'reason':'The experiment was inconclusive.','unresolved':['Could the delta compass work without an observer?'],'source_encounter_ids':[source.pk]})
        old.sources.add(source)
        PersonaContinuityCard.objects.create(persona=self.persona,version=4,parent=old,summary='Recent discussions concern an unrelated subject.')
        for i in range(5):self.encounter('recent-'+str(i))
        actual,_=self.packed('delta compass observer')
        self.assertIn('Could the delta compass work without an observer?',actual)
        self.assertIn('UNRESOLVED AT THIS VERSION (may now be resolved)',actual)
        self.assertIn(f'[encounter:{source.pk}]',actual)

    def test_two_conflicting_historical_interpretations_keep_separate_reasons_and_sources(self):
        a,b,latest,first,changed=self.historical_pair()
        actual,receipt=self.packed('prism identity persistent pattern')
        for card,event in [(a,first),(b,changed)]:
            self.assertIn(f'[persona_card:{card.pk}]',actual)
            self.assertIn(card.summary,actual)
            self.assertIn(f'[encounter:{event.pk}]',actual)
            sources=[r for r in receipt['source_excerpts'] if r.get('interpretation_id')==card.pk and r['kind']=='encounter']
            self.assertEqual({r['id'] for r in sources},{event.pk})
        self.assertEqual(actual.count('historical; may be superseded, not your current position'),2)

    def test_experience_explaining_changed_position_is_supplied_not_only_conclusion(self):
        a,b,latest,first,changed=self.historical_pair()
        actual,_=self.packed('prism identity predicted pattern trial')
        self.assertIn('I withdrew the original identity claim because its predicted pattern failed.',actual)
        self.assertIn('The second trial contradicted the predicted persistent pattern.',actual)
        self.assertIn(b.summary,actual)

    def test_older_relational_experience_is_retrieved_for_current_correspondent(self):
        related=self.encounter('a relational encounter','Mary Shelley challenged my metaphor. I acknowledged that her objection remained unanswered.')
        for i in range(205):self.encounter('new unrelated encounter '+str(i),'I considered unrelated mechanisms.')
        actual,_=self.packed('mechanisms',correspondent='Mary Shelley')
        self.assertIn(f'[encounter:{related.pk}]',actual)
        self.assertIn('Mary Shelley challenged my metaphor.',actual)
        self.assertIn('not evidence of present agreement',actual)

    def test_packing_never_separates_historical_claim_from_recorded_rationale_and_source(self):
        a,b,latest,first,changed=self.historical_pair()
        sections=memory.older_continuity_sections(self.persona,latest,'prism identity')
        block=memory.MemoryBlock(sections,5000)
        for budget in [700,1600,3000,6500]:
            actual,receipt=packing.pack(memory.context_messages('Identity','Task',block),budget)
            text='\n'.join(m['content'] for m in actual)
            self.assertLessEqual(receipt['message_chars'],budget)
            for card,event in [(a,first),(b,changed)]:
                if f'[persona_card:{card.pk}]' in text:
                    self.assertIn('RECORDED RATIONALE (historical):',text)
                    self.assertIn(f'[encounter:{event.pk}]',text)
                    self.assertTrue(any(r.get('interpretation_id')==card.pk for r in receipt['source_excerpts']))
                    self.assertTrue(any(r['id']==card.pk and r['kind']=='persona_card'
                        and r['field']=='provenance.reason' and r['spans'] for r in receipt['source_excerpts']))
                    self.assertTrue(any(r.get('interpretation_id')==card.pk
                        and r['field']!='input_text' and r['spans'] for r in receipt['source_excerpts']))

    @mock.patch.object(engine.ollama,'chat_stream')
    def test_new_interpretation_provenance_includes_supplied_old_source_not_only_trigger(self,stream):
        a,b,latest,first,changed=self.historical_pair()
        trigger=self.encounter('current prism question','Can the prism preserve identity after the failed trial?')
        stream.return_value=iter([json.dumps({'decision':'revise','summary':'The prism question remains unsettled after conflicting trials.',
            'reason':'Both earlier trials are relevant.','unresolved':['Whether another trial can distinguish the accounts.'],'disagreements':[]})])
        op=engine.operation(self.persona,'consolidate',trigger);engine.process_operation(op)
        self.assertEqual(op.status,'succeeded',op.error)
        new=PersonaContinuityCard.objects.get(pk=op.result['continuity_id'])
        self.assertTrue({first.pk,changed.pk,trigger.pk}<=set(new.sources.values_list('pk',flat=True)))
        self.assertEqual(set(new.provenance['source_encounter_ids']),set(new.sources.values_list('pk',flat=True)))
        self.assertEqual(list(op.sources.values_list('pk',flat=True)),[trigger.pk])
        self.assertFalse([e for e in op.trace if e.get('event')=='tool'])
