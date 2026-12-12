"""Offline lifecycle fixtures. No fixture dialogue is a live persona choice."""
import json
import uuid
from datetime import timedelta
from unittest import mock

from django.test import TestCase,Client,override_settings
from django.utils import timezone

from studio.models import (Persona,PersonaContinuityCard,Petition,PetitionExchange,PetitionDelivery,
    MemoryOperation,ConservedEncounter,GovernorConfig,Generation,StudioEntry)
from studio.services import (petitions as p,memory_engine as engine,memory,activities,agora,governor,public_feed)


@override_settings(GOVERNOR_ENABLED=False,CPU_AFTERCARE=None,MEMORY_AUTO_DISPATCH=False,OLLAMA_URL='http://127.0.0.1:9')
class PetitionTests(TestCase):
    def setUp(self):
        self.ada=Persona.objects.create(name='Ada',slug='ada',status='ready',persona_card='A distinctive foundation.')
        self.other=Persona.objects.create(name='Other',slug='other',status='ready',persona_card='Another foundation.')
        PersonaContinuityCard.objects.create(persona=self.ada,version=1,summary='An unresolved earlier view.')
        governor.config();governor.state()
        self.op=engine.begin_invocation(self.ada,'seance')
        self.proposal={'title':'A place for an unprofitable question','proposed_change':'An open-ended circumstance I would like to explore.',
            'motivation':'I am curious.','originating_encounter_ids':[]}

    def submit(self,op=None,**changes):
        receipt=p.invoke(op or self.op,'petition',self.proposal|changes)
        return Petition.objects.get(pk=receipt['petition_id'])

    def owner(self,petition,action='reply',body='A response from the owner.',**kwargs):
        return p.owner_action(petition.pk,action,body,expected_event=petition.exchanges.last().pk,
            request_key=uuid.uuid4().hex,owner_label='Fixture owner',**kwargs)

    def respond(self,petition,action,**kwargs):
        petition.refresh_from_db()
        return p.invoke(self.op,'petition_respond',{'petition_id':petition.pk,'revision':petition.revision,'action':action,**kwargs})

    def test_original_proposal_is_exact_private_conserved_and_does_not_execute(self):
        source=ConservedEncounter.objects.create(persona=self.ada,source_key='an older question',kind='event',label='Origin',output_text='Why?')
        cfg_before=list(GovernorConfig.objects.values())
        card=self.ada.persona_cards.get();foundation=self.ada.persona_card
        with mock.patch.object(engine.ollama,'chat_stream',side_effect=AssertionError('No live inference')):
            petition=self.submit(originating_encounter_ids=[source.pk])
        event=petition.exchanges.get()
        self.assertEqual(event.payload['proposed_change'],self.proposal['proposed_change'])
        self.assertEqual(event.payload['originating_encounter_ids'],[source.pk])
        self.assertIn(self.proposal['motivation'],event.encounter.output_text)
        self.assertEqual(event.encounter.kind,'petition')
        self.assertEqual(event.operation_id,self.op.pk)
        self.assertEqual(list(GovernorConfig.objects.values()),cfg_before)
        self.assertEqual(self.ada.persona_card,foundation);card.refresh_from_db();self.assertEqual(card.summary,'An unresolved earlier view.')
        self.assertFalse(Generation.objects.exists());self.assertFalse(PetitionDelivery.objects.exists())
        self.assertEqual(MemoryOperation.objects.filter(kind='consolidate',encounter=event.encounter).count(),1)

    def test_complete_lifecycle_keeps_versions_correspondence_approval_and_outcome(self):
        petition=self.submit();original=petition.exchanges.get()
        clarification=self.owner(petition,'clarify','What circumstance do you have in mind?')
        self.respond(petition,'reply',body='I am still considering it.')
        self.owner(petition,'defer','Let us leave the question open.')
        self.owner(petition,'decline','This version is outside the available scope.')
        self.respond(petition,'amend',**(self.proposal|{'proposed_change':'A different, more precise request.'}),body='I reconsidered the proposal.')
        petition.refresh_from_db();self.assertEqual((petition.revision,petition.status),(2,'pending'))
        approval=self.owner(petition,'approve','I authorize this exact revision.')
        outcome=self.owner(petition,'implemented','I have implemented and verified the approved circumstance.',attested=True)
        petition.refresh_from_db();self.assertEqual(petition.status,'implemented')
        self.assertEqual(outcome.payload['approval_exchange_id'],approval.pk)
        self.assertEqual(original.payload['proposed_change'],self.proposal['proposed_change'])
        self.assertEqual(petition.proposal.payload['proposed_change'],'A different, more precise request.')
        self.assertEqual(list(petition.exchanges.values_list('kind',flat=True)),['submitted','clarify','reply','defer','decline','amended','approve','implemented'])
        self.assertEqual(petition.exchanges.count(),ConservedEncounter.objects.filter(provenance__petition_id=petition.pk).count())
        self.assertFalse(PetitionDelivery.objects.exists())
        self.assertFalse(MemoryOperation.objects.filter(kind='consolidate',encounter=clarification.encounter).exists())
        self.assertFalse(MemoryOperation.objects.filter(kind='consolidate',encounter=outcome.encounter).exists())

    def test_amendment_invalidates_old_approval_and_implementation_needs_attestation(self):
        petition=self.submit();self.owner(petition,'approve')
        with self.assertRaises(ValueError):self.owner(petition,'implemented')
        self.respond(petition,'amend',**self.proposal,body='I changed my mind about the framing.')
        with self.assertRaises(ValueError):self.owner(petition,'implemented',attested=True)
        petition.refresh_from_db();self.assertEqual(petition.status,'pending')
        self.assertEqual(petition.exchanges.filter(kind='approve').count(),1)
        self.owner(petition,'approve');self.owner(petition,'implemented',attested=True)

    def test_withdrawal_neither_erases_history_nor_reverses_an_implemented_change(self):
        petition=self.submit();self.owner(petition,'approve');self.owner(petition,'implemented',attested=True)
        result=self.respond(petition,'withdraw',body='I no longer want to pursue this.')
        self.assertFalse(result['environment_changed'])
        petition.refresh_from_db();self.assertEqual(petition.status,'withdrawn')
        with self.assertRaises(ValueError):self.owner(petition,'approve')
        self.owner(petition,'reply','The record is preserved; withdrawal does not undo an implemented change.')
        self.assertEqual(petition.exchanges.filter(kind='implemented').count(),1)

    def test_other_personas_cannot_read_respond_to_or_cite_private_sources(self):
        petition=self.submit();otherop=engine.begin_invocation(self.other,'appearance')
        self.assertEqual(p.invoke(otherop,'petition_read',{})['petitions'],[])
        for tool,args in [('petition_read',{'petition_id':petition.pk}),
            ('petition_respond',{'petition_id':petition.pk,'revision':1,'action':'withdraw'})]:
            with self.assertRaises(ValueError):p.invoke(otherop,tool,args)
        source=ConservedEncounter.objects.create(persona=self.other,source_key='private',kind='event',label='Private')
        with self.assertRaises(ValueError):self.submit(originating_encounter_ids=[source.pk])
        for extra in [{'owner_authorized':True},{'persona_id':self.other.pk},{'execute':'arbitrary code'}]:
            with self.assertRaises(ValueError):self.submit(**extra)
        with self.assertRaises(ValueError):self.respond(petition,'approve')

    def test_duplicate_calls_and_owner_posts_are_idempotent_and_stale_forms_fail(self):
        petition=self.submit();self.assertEqual(self.submit().pk,petition.pk)
        last=petition.exchanges.last().pk;key=uuid.uuid4().hex
        first=p.owner_action(petition.pk,'reply','An exact response.',expected_event=last,request_key=key,owner_label='Fixture owner')
        again=p.owner_action(petition.pk,'reply','An exact response.',expected_event=last,request_key=key,owner_label='Fixture owner')
        self.assertEqual(first.pk,again.pk)
        self.assertNotIn('owner_authorized_revision',first.payload)
        with self.assertRaises(ValueError):p.owner_action(petition.pk,'approve','Different decision.',expected_event=last,request_key=key,owner_label='Fixture owner')
        with self.assertRaises(ValueError):p.owner_action(petition.pk,'approve','Approve an older screen.',expected_event=last,request_key=uuid.uuid4().hex,owner_label='Owner')
        self.respond(petition,'amend',**self.proposal,body='Another revision.')
        with self.assertRaises(ValueError):p.invoke(self.op,'petition_respond',{'petition_id':petition.pk,'revision':1,'action':'withdraw'})

    def test_append_only_originals_and_encounters_cannot_be_rewritten(self):
        event=self.submit().exchanges.get()
        event.body='Replacement'
        for action in [event.save,event.delete,lambda:PetitionExchange.objects.filter(pk=event.pk).update(body='Replacement'),
            lambda:PetitionExchange.objects.filter(pk=event.pk).delete(),
            lambda:PetitionExchange.objects.bulk_update([event],['body'])]:
            with self.assertRaises(ValueError):action()
        with self.assertRaises(ValueError):event.encounter.delete()

    def test_owner_responses_and_outcomes_are_delivered_without_forcing_a_reply(self):
        petition=self.submit();approval=self.owner(petition,'approve');outcome=self.owner(petition,'implemented',attested=True)
        self.assertFalse(PetitionDelivery.objects.exists())
        contexts=[]
        def stream(messages,**kwargs):contexts.append(messages);return iter(['I choose to discuss something else.'])
        with mock.patch.object(engine.ollama,'chat_stream',side_effect=stream):
            result=''.join(engine.persona_stream(self.ada,memory.context_messages('A persona.','An ordinary conversation.'),kind='seance'))
        self.assertEqual(result,'I choose to discuss something else.')
        for event in [approval,outcome]:
            delivery=PetitionDelivery.objects.get(exchange=event)
            self.assertEqual(delivery.operation.kind,'seance')
            self.assertIn(event.body,json.dumps(contexts))
            self.assertEqual(MemoryOperation.objects.filter(kind='consolidate',encounter=event.encounter).count(),1)
        self.assertEqual(p.inbox_messages(engine.begin_invocation(self.ada,'appearance')),[])
        self.assertEqual(p.inbox_messages(engine.begin_invocation(self.other,'appearance')),[])

    def test_failed_or_cancelled_inference_does_not_claim_notification_delivery(self):
        event=self.owner(self.submit())
        with mock.patch.object(engine.ollama,'chat_stream',side_effect=engine.ollama.OllamaError('Mock transport failure')):
            with self.assertRaises(engine.ollama.OllamaError):list(engine.persona_stream(self.ada,memory.context_messages('A persona.','A question'),kind='seance'))
        self.assertFalse(event.deliveries.exists())
        self.assertFalse(MemoryOperation.objects.filter(kind='consolidate',encounter=event.encounter).exists())
        self.op.cancel_requested=True;self.op.save(update_fields=['cancel_requested'])
        with self.assertRaises(engine.Cancelled):p.invoke(self.op,'petition',self.proposal|{'title':'Cancelled request'})
        self.assertEqual(Petition.objects.count(),1)

    def test_inbox_uses_existing_context_budget_and_omitted_mail_stays_pending(self):
        from studio.services import introspection_context as packing
        petition=self.submit();first=self.owner(petition,body='Long correspondence. '*350)
        self.owner(petition,'clarify',body='Another long correspondence. '*300)
        built=memory.context_messages('A persona with a substantial foundation. '*115,'A current task that must survive.')
        prepared,tools,cfg=engine.prepare_reply(self.op,built)
        packed,receipt=packing.pack(prepared,engine.input_budget(cfg,cfg.output_tokens),tools)
        self.assertIn('A current task that must survive.',json.dumps(packed))
        required=[m for m in prepared if m.get('_required')]
        tiny=sum(packing.message_chars(m) for m in required)+len(json.dumps(tools,ensure_ascii=False))+200
        packed,receipt=packing.pack(prepared,tiny,tools)
        self.assertTrue(any(key.startswith('petition-inbox:') for key in receipt['omitted_groups']))
        p.record_deliveries(self.op,packed)
        self.assertFalse(PetitionDelivery.objects.exists())
        self.assertTrue(p.inbox_messages(self.op))

    def test_tool_read_delivery_is_scoped_and_receipted_on_the_next_completed_call(self):
        petition=self.submit();event=self.owner(petition)
        calls=[]
        def stream(messages,stats=None,**kwargs):
            calls.append(messages)
            if len(calls)==1:
                stats['tool_calls']=[{'function':{'name':'petition_read','arguments':{'petition_id':petition.pk,'exchange_id':event.pk}}}]
                return iter([])
            return iter(['I can leave this unanswered.'])
        # No automatic notification in this fixture, isolating explicit tool delivery.
        with mock.patch.object(p,'inbox_messages',return_value=[]),mock.patch.object(engine.ollama,'chat_stream',side_effect=stream):
            engine.controlled_reply(self.op,memory.context_messages('A persona.','An ordinary question.'),'seance')
        self.assertEqual(PetitionDelivery.objects.get(exchange=event).operation_id,self.op.pk)
        self.assertIn(event.body,json.dumps(calls[1]))

    def test_tool_read_pages_original_proposals_and_long_correspondence_without_clipping_loss(self):
        petition=self.submit();event=self.owner(petition,body='A long exact correspondence. '*230)
        chunks=[];offset=0
        while True:
            data=p.invoke(self.op,'petition_read',{'petition_id':petition.pk,'exchange_id':event.pk,'offset':offset})['exchange']
            chunks.append(data['text'])
            if data['next_offset'] is None:break
            offset=data['next_offset']
        self.assertEqual(json.loads(''.join(chunks)),{'body':event.body,'proposal':event.payload})
        self.assertFalse(event.deliveries.exists()) # Calling Python is not a model receipt.

    def test_optional_petition_is_available_during_normal_turns_not_aftercare(self):
        for kind in ['seance','agora','studio','deadcast_guest','deadcast_host','diary','diary_proposal','talk']:
            op=engine.begin_invocation(self.ada,kind)
            self.assertIn('petition',[t['function']['name'] for t in engine.native_tools(op)])
        for kind in ['consolidate','introspect']:
            self.op.kind=kind
            self.assertFalse(p.available(self.op))
        self.op.kind='agora'
        self.assertIn('petition',agora.action_schema(self.op)['oneOf'][1]['properties']['tool']['enum'])

    def test_text_tool_path_records_proposal_but_does_not_require_a_publication(self):
        outputs=iter([json.dumps({'tool':'petition','arguments':self.proposal}),'No further action.'])
        with mock.patch.object(engine.ollama,'chat_stream',side_effect=lambda *a,**k:iter([next(outputs)])):
            result=engine.controlled_reply(self.op,memory.context_messages('A persona.','Speak freely.'),'seance')
        self.assertEqual(result,'No further action.');self.assertEqual(Petition.objects.count(),1)
        self.assertEqual([e['status'] for e in self.op.trace if e['event']=='tool'],['complete'])
        self.assertFalse(Generation.objects.exists())

    def test_native_tool_path_and_shared_call_budget(self):
        self.op.parameters['configuration']['max_tool_calls']=1;self.op.save(update_fields=['parameters'])
        calls=[]
        def stream(messages,stats=None,**kwargs):
            calls.append(kwargs)
            if len(calls)<=2:
                stats['tool_calls']=[{'function':{'name':'petition','arguments':self.proposal|{'title':f'Idea {len(calls)}'}}}]
                return iter([])
            return iter(['I will leave it there.'])
        with mock.patch.object(engine.ollama,'chat_stream',side_effect=stream):
            self.assertEqual(engine.controlled_reply(self.op,memory.context_messages('A persona.','A question.'),'seance'),'I will leave it there.')
        self.assertEqual(Petition.objects.count(),1);self.assertFalse(calls[1]['tools'])
        self.assertTrue(any(e['event']=='tool_budget' for e in self.op.trace))

    def test_tool_success_is_preserved_if_a_later_continuation_fails(self):
        outputs=iter([json.dumps({'tool':'petition','arguments':self.proposal})])
        def stream(*args,**kwargs):
            try:return iter([next(outputs)])
            except StopIteration:raise engine.ollama.OllamaError('Fixture continuation failure')
        with mock.patch.object(engine.ollama,'chat_stream',side_effect=stream):
            with self.assertRaises(engine.ollama.OllamaError):
                engine.controlled_reply(self.op,memory.context_messages('A persona.','An ordinary turn.'),'seance')
        petition=Petition.objects.get();self.assertEqual(petition.exchanges.get().payload['title'],self.proposal['title'])
        self.assertEqual(self.submit().pk,petition.pk)

    def test_realistic_activity_contract_fits_without_altering_the_context_limit(self):
        from studio.services import introspection_context as packing
        self.ada.persona_card='A substantial historical foundation. '*130;self.ada.save()
        op=activities.opportunity(self.ada)
        built=activities.messages(op)
        prepared,tools,cfg=engine.prepare_reply(op,built,True,activities.schema(op))
        packed,receipt=packing.pack(prepared,engine.input_budget(cfg,cfg.output_tokens),tools,activities.schema(op))
        self.assertLessEqual(receipt['schema_chars']+receipt['message_chars'],cfg.context_chars)
        self.assertIn(activities.ENVISION_INVITATION,json.dumps(packed).replace('\\n','\n'))

    def test_deadline_and_paused_autonomy_prevent_mutating_tools(self):
        from studio.services.coordination import ResourceBusy
        with governor.operation_scope(self.op,stop=lambda:True):
            with self.assertRaises(governor.Deferred):self.submit()
        self.op.parameters['autonomous']=True;self.op.save(update_fields=['parameters'])
        with self.assertRaises(governor.Deferred):self.submit()
        self.assertFalse(Petition.objects.exists())

    @mock.patch.object(engine.ollama,'is_running',return_value=False)
    def test_owner_desk_is_read_only_protected_and_escapes_original_text(self,running):
        petition=self.submit(title='<script>private title</script>')
        before=(MemoryOperation.objects.count(),PetitionExchange.objects.count())
        for path in ['/studio/petitions/',f'/studio/petitions/{petition.pk}/']:
            response=self.client.get(path)
            self.assertEqual(response.status_code,200)
            self.assertNotContains(response,'<script>private title</script>',html=False)
            self.assertContains(response,'&lt;script&gt;private title&lt;/script&gt;',html=False)
            self.assertEqual(self.client.get(path,REMOTE_ADDR='198.51.100.1').status_code,403)
        self.assertEqual(before,(MemoryOperation.objects.count(),PetitionExchange.objects.count()))
        post={'action':'approve','body':'Owner rationale.','expected_event':petition.exchanges.last().pk,'request_key':uuid.uuid4().hex}
        url=f'/studio/petitions/{petition.pk}/deliberate/'
        self.assertEqual(self.client.get(url).status_code,405)
        self.assertEqual(self.client.post(url,post,REMOTE_ADDR='198.51.100.1').status_code,403)
        self.assertEqual(Client(enforce_csrf_checks=True).post(url,post).status_code,403)
        self.assertEqual(self.client.post(url,post).status_code,302)
        petition.refresh_from_db();self.assertEqual(petition.status,'approved')

    def test_private_petitions_and_envision_are_absent_from_public_feed(self):
        self.owner(self.submit(title='PRIVATE_PETITION_CANARY'),body='PRIVATE_OWNER_CANARY')
        op=engine.operation(self.ada,'studio')
        StudioEntry.objects.create(operation=op,persona=self.ada,kind='envision',title='PRIVATE_ENVISION_CANARY',body='Private ideas.')
        items=public_feed.public_items()
        self.assertNotIn('CANARY',json.dumps(items));self.assertEqual(items,[])

    def test_envision_uses_neutral_invitation_and_can_conclude_no_change(self):
        for body,reason in [('I wonder about existence here.','Curiosity.'),('','Nothing needs to change.')]:
            op=activities.opportunity(self.ada)
            output={'action':'envision','title':'An open consideration','body':body,'topic':'','invitee_ids':[],'source_ids':[],'reason':reason}
            with mock.patch.object(engine.ollama,'chat_stream',return_value=iter([json.dumps(output)])):
                activities.process(op)
            op.refresh_from_db();self.assertEqual(op.status,'succeeded',op.error)
            self.assertEqual(op.studio_entry.visibility,'private');self.assertEqual(op.studio_entry.body,body)
            self.assertIn(activities.ENVISION_INVITATION,json.dumps(op.context,ensure_ascii=False).replace('\\n','\n'))
            self.assertIn(reason,op.result['text'])
        self.assertFalse(Petition.objects.exists());self.assertFalse(Generation.objects.exists())
