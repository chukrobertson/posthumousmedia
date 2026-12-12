"""Deterministic voluntary activity, privacy, provenance and resource contracts.

All utterances below are scripted test fixtures, not evidence of live persona choices.
"""
import io
import json
import socket
import uuid
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

from django.core.management import call_command
from django.test import TestCase, Client, override_settings
from django.utils import timezone

from studio.models import (Persona,PersonaContinuityCard,MemoryOperation,ConservedEncounter,Generation,
    AgoraParticipant,StudioEntry,StudioProject,StudioMember,StudioSource,ComputeAllowance,GovernorConfig)
from studio.services import (activities as a,agora,governor as g,memory_engine as engine,ollama,
    scheduler,studio_research as net,inference_providers)


def choice(action='none', **values):
    return dict(action=action,title='',body='',topic='',invitee_ids=[],source_ids=[],reason='',**{}) | values


@override_settings(GOVERNOR_ENABLED=False,CPU_AFTERCARE=None,MEMORY_AUTO_DISPATCH=False,OLLAMA_URL='http://127.0.0.1:9')
class ActivityTestBase(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.override=override_settings(CONTENT_ROOT=Path(self.tmp.name));self.override.enable();self.addCleanup(self.override.disable)
        self.ada=self.actor('Ada');self.nietzsche=self.actor('Nietzsche');self.aristotle=self.actor('Aristotle')
        cfg=g.config();cfg.activities_enabled=True;cfg.save();g.state()
        self.responses=[];self.submitted=[]
        for target,value in [('studio.services.ollama.chat_stream',self.stream),
            ('studio.services.memory.embed',lambda *args,**kwargs:[.1,.2]),
            ('studio.services.ollama.is_running',lambda:True)]:
            patch=mock.patch(target,side_effect=value);patch.start();self.addCleanup(patch.stop)
    def actor(self,name):
        p=Persona.objects.create(name=name,slug=name.lower(),persona_card='Distinct historical foundation for '+name,status='ready')
        PersonaContinuityCard.objects.create(persona=p,version=1,summary='An older unresolved view.')
        AgoraParticipant.objects.create(persona=p)
        return p
    def stream(self,messages,stats=None,**kwargs):
        self.submitted.append((messages,kwargs))
        response=self.responses.pop(0)
        if isinstance(response,BaseException):raise response
        if callable(response):response=response(messages,stats,kwargs)
        stats.update(prompt_eval_count=100,eval_count=50)
        yield json.dumps(response) if isinstance(response,dict) else response
    def run_choice(self,actor=None,project=None,action='none',**values):
        op=a.opportunity(actor or self.ada,project=project)
        self.responses.append(choice(action,**values));a.process(op);op.refresh_from_db()
        self.assertIn(op.status,['succeeded','no_change'],op.error)
        return op
    def project(self,kind='research',actor=None):
        op=self.run_choice(actor,action='research' if kind=='research' else 'propose_deadcast',
            title='A self chosen project',topic='What is learning?',body='An open plan.',
            invitee_ids=[] if kind=='research' else [self.nietzsche.pk,self.aristotle.pk])
        return StudioProject.objects.get(origin=op)


class ActivityTests(ActivityTestBase):
    def test_diary_is_private_retrievable_and_uses_existing_aftercare_without_forced_tools(self):
        before=self.ada.persona_card
        op=self.run_choice(action='diary',title='A doubtful observation',body='I need not settle this older question.')
        entry=op.studio_entry
        self.assertEqual(entry.visibility,'private');self.assertFalse(Generation.objects.exists())
        self.assertFalse(list(Path(self.tmp.name).rglob('*.md')))
        self.assertFalse(any(e['event']=='tool' for e in op.trace))
        self.assertEqual(self.ada.persona_cards.count(),1)
        care=MemoryOperation.objects.get(kind='consolidate',encounter_id=op.result['encounter_id'])
        self.assertTrue(care.parameters['autonomous']);self.assertIsNone(care.parameters.get('series_id'))
        self.assertEqual(care.model,op.model)
        self.ada.refresh_from_db();self.assertEqual(self.ada.persona_card,before)
        read=a.invoke_tool(op,'studio_read',{'kind':'entries','id':entry.pk})
        self.assertEqual(read['items'][0]['body'],entry.body)
        other=a.opportunity(self.nietzsche)
        self.assertNotIn(entry.body,json.dumps(a.messages(other)))
        self.assertEqual(a.invoke_tool(other,'studio_read',{'kind':'entries','id':entry.pk})['items'],[])

    def test_reflection_note_is_not_mandatory_introspection_or_revision(self):
        op=self.run_choice(action='reflect',body='I am unsure what this question means for me.')
        self.assertEqual(op.studio_entry.visibility,'private')
        self.assertFalse(MemoryOperation.objects.filter(kind='introspect').exists())
        self.assertEqual(self.ada.persona_cards.count(),1)

    def test_explicit_introspection_queues_existing_private_operation_without_recursive_inference(self):
        op=self.run_choice(action='introspect',body='Why did I revise my position?')
        child=MemoryOperation.objects.get(pk=op.result['introspection_operation_id'])
        self.assertEqual(child.kind,'introspect');self.assertFalse(child.parameters['publish'])
        self.assertEqual(child.parameters['initiated_by'],op.pk);self.assertEqual(child.status,'queued')
        self.assertEqual(len(self.submitted),1)

    def test_quiet_is_only_a_clock_interval_and_shared_rest_prevents_offers(self):
        before=timezone.now();op=self.run_choice(action='meditate')
        self.assertGreaterEqual(op.studio_entry.quiet_until,before+timedelta(minutes=5))
        member=AgoraParticipant.objects.get(persona=self.ada)
        self.assertGreaterEqual(member.next_eligible_at,op.studio_entry.quiet_until)
        self.assertFalse(MemoryOperation.objects.filter(kind='introspect').exists())
        self.assertEqual(len(self.submitted),1);self.assertEqual(op.studio_entry.body,'')
        care=MemoryOperation.objects.get(kind='consolidate',encounter_id=op.result['encounter_id'])
        self.assertIsNone(scheduler._fair(MemoryOperation.objects.filter(pk=care.pk)))
        self.assertIn('quiet interval',g.activity_reason(g.config(),care))

    def test_silence_and_defer_finish_without_publication_or_automatic_retries(self):
        op=self.run_choice(action='defer',reason='I prefer to wait.')
        self.assertEqual(op.status,'no_change');self.assertEqual(op.result['decision'],'defer')
        self.assertFalse(Generation.objects.exists());self.assertFalse(StudioProject.objects.exists())
        with self.assertRaises(ValueError):a.resume(op)
        self.assertGreater(AgoraParticipant.objects.get(persona=self.ada).next_eligible_at,timezone.now()+timedelta(minutes=29))

    def test_research_can_remain_a_notebook_and_publish_talk_only_on_later_choice(self):
        project=self.project()
        note=self.run_choice(project=project,action='research_note',body='Two conflicting interpretations remain possible.')
        self.assertFalse(Generation.objects.exists())
        with self.captureOnCommitCallbacks(execute=True):
            talk=self.run_choice(project=project,action='publish_talk',title='An unfinished certainty',body='This is a complete, tentative talk script.')
        project.refresh_from_db();gen=project.generation
        self.assertEqual(gen.kind,'deadtalk');self.assertEqual(gen.markdown,talk.studio_entry.body)
        self.assertTrue(Path(gen.file_path).is_file());self.assertEqual(gen.personas.get(),self.ada)
        self.assertEqual(project.status,'published');self.assertFalse(StudioSource.objects.exists())
        before=ConservedEncounter.objects.count();a.process(talk)
        self.assertEqual(Generation.objects.count(),1);self.assertEqual(ConservedEncounter.objects.count(),before)

    def test_optional_research_records_snippets_pages_and_exact_deliveries(self):
        project=self.project();op=a.opportunity(self.ada,project=project)
        found=[{'url':'https://example.org/paper','title':'A source','body':'A search summary.'}]
        page={'url':'https://example.org/paper','title':'A source','body':'Original excerpt with conflicting reasoning.'}
        def request_read(messages,stats,kwargs):
            source=StudioSource.objects.get(kind='snippet')
            return {'tool':'research_read','arguments':{'source_id':source.pk}}
        def finish(messages,stats,kwargs):
            source=StudioSource.objects.get(kind='page')
            return choice('research_note',body='The summary and original excerpt differ.',source_ids=[source.pk])
        self.responses.extend([{'tool':'research_search','arguments':{'query':'chosen question'}},request_read,finish])
        with mock.patch.object(net,'search',return_value=found) as search,mock.patch.object(net,'read',return_value=page) as read:
            a.process(op)
        op.refresh_from_db();self.assertEqual(op.status,'succeeded',op.error)
        self.assertEqual(StudioSource.objects.count(),2);self.assertEqual(len([t for t in op.trace if t['event']=='tool']),2)
        source=StudioSource.objects.get(kind='page');self.assertIn(source.pk,a.supplied_sources(op))
        self.assertEqual(op.studio_entry.source_ids,[source.pk]);self.assertEqual(source.sha256,net.fingerprint(page['body']))
        self.assertIn(page['body'],json.dumps(op.context))
        self.assertFalse(Generation.objects.exists())

    def test_stored_but_unsubmitted_source_cannot_be_cited(self):
        project=self.project();op=a.opportunity(self.ada,project=project)
        source=StudioSource.objects.create(operation=op,project=project,persona=self.ada,kind='snippet',url='https://example.org',title='Unexamined',body='Missing',sha256=net.fingerprint('Missing'))
        self.responses.append(choice('research_note',body='I read that.',source_ids=[source.pk]));a.process(op)
        self.assertEqual(op.status,'failed');self.assertFalse(StudioEntry.objects.filter(operation=op).exists())
        self.assertIn('actually submitted',op.error)

    def test_other_persona_cannot_read_research_or_private_diary_through_project_tools(self):
        project=self.project();other=a.opportunity(self.nietzsche)
        with self.assertRaises(StudioMember.DoesNotExist):a.invoke_tool(other,'studio_read',{'kind':'project','id':project.pk})
        with self.assertRaises(ValueError):a.invoke_tool(other,'research_search',{'query':'anything'})

    def test_deadcast_invitation_is_independent_and_decline_remains_valid(self):
        project=self.project('deadcast')
        self.assertEqual(project.members.get(persona=self.nietzsche).status,'invited')
        self.assertEqual(len(self.submitted),1)
        decline=self.run_choice(self.nietzsche,project=project,action='decline',reason='I do not wish to join.')
        self.assertEqual(project.members.get(persona=self.nietzsche).status,'declined')
        self.assertFalse(Generation.objects.exists())
        creator=a.opportunity(self.ada,project=project)
        self.responses.append(choice('contribute',body='Premature monologue.'));a.process(creator)
        self.assertEqual(creator.status,'failed');self.assertNotIn('Premature',json.dumps(list(project.entries.values('body'))))

    def test_invited_persona_sees_proposal_but_not_working_notes_before_accepting(self):
        project=self.project('deadcast')
        self.run_choice(project=project,action='plan',body='A shared plan only for accepted members.')
        invited=a.opportunity(self.nietzsche,project=project)
        data=a.invoke_tool(invited,'studio_read',{'kind':'project'})
        self.assertEqual(data['proposal'],'An open plan.');self.assertNotIn('entries',data)

    def test_deadcast_transcript_preserves_actual_turn_order_without_host_rewriting(self):
        project=self.project('deadcast')
        self.run_choice(self.nietzsche,project=project,action='accept')
        one=self.run_choice(project=project,action='contribute',body='I ask whether learning requires revision.')
        two=self.run_choice(self.nietzsche,project=project,action='contribute',body='Your question presupposes a stable learner.')
        # The second speaker receives the exact excerpt from the first turn.
        self.assertIn(one.studio_entry.body,json.dumps(two.context))
        with self.captureOnCommitCallbacks(execute=True):
            final=self.run_choice(project=project,action='publish_episode',title='Two learners')
        project.refresh_from_db();gen=project.generation
        self.assertEqual(gen.markdown,'## Ada\n\n'+one.studio_entry.body+'\n\n## Nietzsche\n\n'+two.studio_entry.body)
        self.assertEqual(set(gen.personas.values_list('pk',flat=True)),{self.ada.pk,self.nietzsche.pk})
        self.assertFalse(ConservedEncounter.objects.filter(persona=self.aristotle,source_key=f'generation:{gen.pk}').exists())
        for actor,turn in [(self.ada,one),(self.nietzsche,two)]:
            record=ConservedEncounter.objects.get(persona=actor,source_key=f'generation:{gen.pk}')
            self.assertIn(turn.pk,record.provenance['delivery_operations'])
            self.assertIn('not necessarily delivered',record.provenance['context_availability'])

    def test_host_cannot_publish_dialogue_for_another_speaker_or_rewrite_episode(self):
        project=self.project('deadcast');self.run_choice(self.nietzsche,project=project,action='accept')
        self.run_choice(project=project,action='contribute',body='Only one actual speaker.')
        op=a.opportunity(self.ada,project=project)
        self.responses.append(choice('publish_episode',body='Made up reply.'));a.process(op)
        self.assertEqual(op.status,'failed');self.assertFalse(Generation.objects.exists())

    def test_heading_only_turn_is_a_recording_failure_not_a_voluntary_refusal(self):
        project=self.project('deadcast');self.run_choice(self.nietzsche,project=project,action='accept')
        op=a.opportunity(self.nietzsche,project=project)
        self.responses.append(choice('contribute',body='### NIETZSCHE'));a.process(op);op.refresh_from_db()
        self.assertEqual(op.status,'failed');self.assertIn('labels alone',op.error)
        self.assertFalse(project.entries.filter(kind='contribute').exists())
        self.assertFalse(MemoryOperation.objects.filter(kind='consolidate',sources__source_key=f'operation:{op.pk}:experience').exists())

    def test_cancellation_and_empty_output_preserve_history_without_publication(self):
        for response in [engine.Cancelled('Owner cancelled.'),'']:
            op=a.opportunity(self.ada);self.responses.append(response);a.process(op)
            self.assertIn(op.status,['cancelled','failed']);self.assertFalse(StudioEntry.objects.filter(operation=op).exists())
            self.assertFalse(Generation.objects.exists());self.assertEqual(self.ada.persona_cards.count(),1)

    def test_export_failure_and_repair_do_not_repeat_inference_or_conservation(self):
        project=self.project()
        with mock.patch('studio.services.generation._write_file',side_effect=OSError('disk unavailable')):
            with self.captureOnCommitCallbacks(execute=True):op=self.run_choice(project=project,action='publish_talk',body='Preserved script.')
        self.assertEqual(op.status,'succeeded');project.refresh_from_db();self.assertEqual(project.generation.file_path,'')
        calls=len(self.submitted);encounters=ConservedEncounter.objects.count()
        a.export(project.generation_id);a.export(project.generation_id)
        project.generation.refresh_from_db();self.assertTrue(Path(project.generation.file_path).exists())
        self.assertEqual(len(self.submitted),calls);self.assertEqual(ConservedEncounter.objects.count(),encounters)

    def test_project_closed_during_inference_cannot_publish_late_output(self):
        project=self.project();op=a.opportunity(self.ada,project=project)
        def closed(messages,stats,kwargs):
            StudioProject.objects.filter(pk=project.pk).update(status='closed')
            return choice('publish_talk',body='Too late.')
        self.responses.append(closed);a.process(op)
        self.assertEqual(op.status,'failed');self.assertFalse(Generation.objects.exists())

    def test_pending_choice_dedup_and_resource_retry_preserve_old_attempt(self):
        op=a.opportunity(self.ada,key='same');self.assertEqual(a.opportunity(self.ada,key='same').pk,op.pk)
        self.responses.append(g.Deferred('Thermal limit'));a.process(op)
        self.assertEqual(op.status,'deferred');old=list(op.trace)
        a.resume(op);self.responses.append(choice('none'));a.process(op)
        self.assertEqual(op.status,'no_change');self.assertEqual(op.trace[:len(old)],old)
        self.assertEqual(StudioEntry.objects.filter(operation=op).count(),1)

    def test_read_only_owner_ui_has_no_inference_or_mutation_and_escapes_diary(self):
        self.run_choice(action='diary',body='<script>PRIVATE</script>')
        before=(MemoryOperation.objects.count(),StudioEntry.objects.count(),len(self.submitted))
        client=Client(REMOTE_ADDR='127.0.0.1')
        response=client.get('/studio/activities/')
        self.assertEqual(response.status_code,200);self.assertContains(response,'&lt;script&gt;PRIVATE&lt;/script&gt;')
        self.assertEqual((MemoryOperation.objects.count(),StudioEntry.objects.count(),len(self.submitted)),before)
        self.assertEqual(Client(REMOTE_ADDR='192.0.2.10').get('/studio/activities/').status_code,403)
        secure=Client(REMOTE_ADDR='127.0.0.1',enforce_csrf_checks=True)
        self.assertEqual(secure.post('/studio/activities/settings/',{'enabled':'on'}).status_code,403)
        self.assertEqual(client.get('/studio/activities/settings/').status_code,405)

    def test_scheduling_shares_ambient_cap_rest_and_keeps_forks_out(self):
        grant=g.manual_grant(100,requests=10);cfg=g.config()
        op=scheduler.select_social(cfg,grant)
        self.assertEqual(op.kind,a.KIND);grant.refresh_from_db();self.assertEqual(grant.ambient_used,1)
        self.assertTrue(op.parameters['autonomous']);self.assertNotEqual(op.persona_id,None)
        self.assertGreater(AgoraParticipant.objects.get(persona=op.persona).next_eligible_at,timezone.now())
        cfg.ambient_opportunities=1
        self.assertIsNone(scheduler.select_social(cfg,grant))
        from studio.services import conservation
        conservation.configure(self.aristotle,'passive')
        with self.assertRaises(ValueError):a.opportunity(self.aristotle,autonomous=True)

    def test_project_step_limit_stops_continuation_without_forcing_publication(self):
        project=self.project()
        grant=g.manual_grant(100,requests=10)
        MemoryOperation.objects.bulk_create([MemoryOperation(persona=self.ada,kind=a.KIND,status='no_change',parameters={'project_id':project.pk,'activity_grant_key':grant.key}) for _ in range(a.MAX_PROJECT_STEPS)])
        self.ada.agora_participation.next_eligible_at=None;self.ada.agora_participation.save()
        self.assertIsNone(a.select_project([self.ada.agora_participation],grant))
        project.refresh_from_db();self.assertEqual(project.status,'open');self.assertFalse(Generation.objects.exists())
        later=g.manual_grant(100,requests=10)
        self.assertIsNotNone(a.select_project([self.ada.agora_participation],later))

    def test_research_tool_error_does_not_force_retry_or_fabricate_source(self):
        project=self.project();op=a.opportunity(self.ada,project=project)
        self.responses.extend([{'tool':'research_search','arguments':{'query':'my question'}},choice('none',reason='The read failed; I leave it open.')])
        with mock.patch.object(net,'search',side_effect=net.ResearchError('Unavailable')):a.process(op)
        self.assertEqual(op.status,'no_change');self.assertFalse(StudioSource.objects.exists())
        self.assertTrue(any(e.get('status')=='failed' and e['event']=='tool' for e in op.trace))

    def test_private_diary_is_available_through_existing_scoped_history_tools(self):
        from studio.services import recollection
        op=self.run_choice(action='diary',title='An old unresolved question',body='I once held the opposite interpretation.')
        found=recollection.invoke(self.ada,'search',{'kind':'diaries','query':'unresolved'})
        self.assertEqual(found['items'][0]['kind'],'entry')
        read=recollection.invoke(self.ada,'record',{'kind':'entry','id':op.studio_entry.pk})
        self.assertEqual(read['text'],op.studio_entry.body)
        self.assertEqual(recollection.invoke(self.nietzsche,'search',{'kind':'diaries','query':'unresolved'})['items'],[])
        with self.assertRaises(StudioEntry.DoesNotExist):recollection.invoke(self.nietzsche,'record',{'kind':'entry','id':op.studio_entry.pk})

    def test_raw_private_history_and_continuity_screens_require_owner_access(self):
        op=self.run_choice(action='diary',body='A private self interpretation.')
        client=Client(REMOTE_ADDR='192.0.2.10')
        for url in [f'/persona/{self.ada.slug}/',f'/persona/{self.ada.slug}/memory/',
            f'/persona/{self.ada.slug}/memory/history/?tool=record&kind=entry&id={op.studio_entry.pk}',
            f'/persona/{self.ada.slug}/memory/operation/{op.pk}/']:
            self.assertEqual(client.get(url).status_code,403,url)
        response=Client(REMOTE_ADDR='127.0.0.1').get(f'/persona/{self.ada.slug}/memory/operation/{op.pk}/')
        self.assertEqual(response.status_code,200);self.assertIn('no-store',response.headers['Cache-Control'])

    def test_quiet_reservation_cannot_be_overridden_by_a_new_automatic_choice(self):
        self.run_choice(action='meditate')
        with self.assertRaises(ValueError):a.opportunity(self.ada,autonomous=True)
        self.assertEqual(len(self.submitted),1)

    def test_diary_care_runs_through_existing_conservator_and_accepts_no_change(self):
        op=self.run_choice(action='diary',body='I leave this position unresolved.')
        care=MemoryOperation.objects.get(kind='consolidate',encounter_id=op.result['encounter_id'])
        self.responses.append({'decision':'no_change','summary':None,'reason':'No change is warranted by this note.','unresolved':[],'disagreements':[]})
        engine.process_operation(care);care.refresh_from_db()
        self.assertEqual(care.status,'no_change',care.error);self.assertEqual(self.ada.persona_cards.count(),1)
        self.assertEqual(care.sources.get().pk,op.result['encounter_id'])

    def test_native_study_call_is_optional_and_uses_same_finite_tool_budget(self):
        project=self.project();op=a.opportunity(self.ada,project=project)
        def native(messages,stats,kwargs):
            self.assertIn('research_search',[t['function']['name'] for t in kwargs['tools']])
            stats['tool_calls']=[{'function':{'name':'research_search','arguments':{'query':'two interpretations'}}}]
            return ''
        self.responses.extend([native,choice('research_note',body='The search is unexamined beyond its excerpts.')])
        with mock.patch.object(net,'search',return_value=[]):a.process(op)
        self.assertEqual(op.status,'succeeded',op.error)
        self.assertEqual(len([e for e in op.trace if e['event']=='tool']),1)
        self.assertTrue(any(m['role']=='tool' for m in op.context[-1]['messages']))

    def test_invitation_and_project_pages_do_not_start_inference(self):
        project=self.project('deadcast');before=len(self.submitted)
        response=Client(REMOTE_ADDR='127.0.0.1').get(f'/studio/project/{project.pk}/')
        self.assertEqual(response.status_code,200);self.assertContains(response,'Invited')
        self.assertEqual(before,len(self.submitted))

    def test_long_proposals_and_shared_reasoning_remain_pageable_without_forced_reading(self):
        project=self.project('deadcast')
        full='An older line of reasoning. '*180
        StudioProject.objects.filter(pk=project.pk).update(proposal=full)
        project.refresh_from_db();op=a.opportunity(self.nietzsche,project=project)
        first=a.invoke_tool(op,'studio_read',{'kind':'project','part':'proposal','offset':0})
        second=a.invoke_tool(op,'studio_read',{'kind':'project','part':'proposal','offset':first['next_offset']})
        self.assertEqual(first['text']+second['text'],full[:2400])
        self.responses.append(choice('accept'));a.process(op)
        turn=self.run_choice(project=project,action='contribute',body='A long original argument. '*90)
        guest=a.opportunity(self.nietzsche,project=project)
        received=a.invoke_tool(guest,'studio_read',{'kind':'shared_entry','id':turn.studio_entry.pk,'offset':1200})
        self.assertEqual(received['text'],turn.studio_entry.body[1200:2400])
        outsider=a.opportunity(self.aristotle)
        with self.assertRaises(StudioMember.DoesNotExist):a.invoke_tool(outsider,'studio_read',{'kind':'shared_entry','id':turn.studio_entry.pk})

    def test_large_source_result_is_bounded_and_original_reasoning_can_be_paged(self):
        project=self.project();op=a.opportunity(self.ada,project=project)
        body='"Quoted reasoning with a different interpretation." '*140
        source=StudioSource.objects.create(operation=op,project=project,persona=self.ada,kind='page',
            url='https://example.org/'+'x'*275,title='T'*240,body=body,sha256=net.fingerprint(body))
        first=a.invoke_tool(op,'research_read',{'source_id':source.pk})
        self.assertLessEqual(len(json.dumps(first,ensure_ascii=False)),2300)
        row=first['items'][0];self.assertTrue(row['excerpt']);self.assertEqual(row['excerpt'],body[:row['next_offset']])
        second=a.invoke_tool(op,'research_read',{'source_id':source.pk,'offset':row['next_offset']})
        self.assertEqual(second['items'][0]['offset'],row['next_offset'])
        self.assertEqual(StudioSource.objects.count(),1)

    def test_agora_can_choose_studio_without_forcing_any_following_activity(self):
        op=agora.opportunity(self.ada)
        self.responses.append({'action':'studio','body':'','target_post':None,'recipient_id':None,'invitation_id':None,'reason':'I would like to consider private writing.'})
        agora.process(op);op.refresh_from_db()
        self.assertEqual(op.status,'succeeded',op.error)
        child=MemoryOperation.objects.get(pk=op.result['studio_operation_id'])
        self.assertEqual(child.status,'queued');self.assertFalse(StudioEntry.objects.filter(operation=child).exists())
        self.assertEqual(child.parameters['initiated_by'],op.pk)
        self.assertEqual(len(self.submitted),1)

    def test_remaining_ready_personas_can_receive_studio_choices_when_no_agora_post_fits(self):
        cfg=g.config();grant=g.manual_grant(100,requests=10)
        grant.ambient_used=1;grant.save()
        post=agora.publish_human('An existing public statement.',kind='post')
        for actor in [self.ada,self.nietzsche,self.aristotle]:
            prior=engine.operation(actor,'agora');prior.status='succeeded';prior.save(update_fields=['status'])
            from studio.models import AgoraOpportunity
            AgoraOpportunity.objects.create(operation=prior,persona=actor,trigger_post=post,
                dedupe_key=f'auto:{actor.pk}:post:{post.pk}:{grant.key}')
        selected=scheduler.select_social(cfg,grant)
        self.assertEqual(selected.kind,a.KIND)
        grant.refresh_from_db();self.assertEqual(grant.ambient_used,2)


class NetworkBoundaryTests(TestCase):
    def resolved(self,ip):return [(socket.AF_INET,socket.SOCK_STREAM,6,'',(ip,443))]
    def test_rejects_local_private_special_and_mixed_dns_addresses(self):
        for ip in ['127.0.0.1','10.0.0.2','169.254.169.254','::1','192.0.2.10']:
            with self.subTest(ip=ip),mock.patch.object(net.socket,'getaddrinfo',return_value=self.resolved(ip)):
                with self.assertRaises(net.ResearchError):net.addresses('https://example.org')
        with mock.patch.object(net.socket,'getaddrinfo',return_value=self.resolved('1.1.1.1')+self.resolved('127.0.0.1')):
            with self.assertRaises(net.ResearchError):net.addresses('https://example.org')
    def test_credentials_ports_and_non_http_schemes_are_not_available(self):
        for url in ['file:///etc/passwd','http://user:pass@example.org','http://example.org:11434','ftp://example.org']:
            with self.subTest(url=url),self.assertRaises(net.ResearchError):net.addresses(url)
    def test_checked_ip_is_used_without_second_dns_lookup_and_tls_keeps_host(self):
        parts=net.urlsplit('https://example.org/paper');sock=mock.Mock()
        with mock.patch.object(net.socket,'create_connection',return_value=sock) as connect,mock.patch.object(net.ssl,'create_default_context') as context:
            conn=net._connection(parts,'example.org','1.1.1.1')
        connect.assert_called_once_with(('1.1.1.1',443),timeout=2)
        context.return_value.wrap_socket.assert_called_once_with(sock,server_hostname='example.org')
    def test_redirect_revalidates_destination_before_connecting(self):
        response=mock.Mock(status=302);response.getheader.return_value='http://127.0.0.1/secret'
        conn=mock.Mock();conn.getresponse.return_value=response
        with mock.patch.object(net.socket,'getaddrinfo',side_effect=[self.resolved('1.1.1.1'),self.resolved('127.0.0.1')]),mock.patch.object(net,'_connection',return_value=conn) as connect:
            with self.assertRaises(net.ResearchError):net.fetch_html('https://example.org')
        self.assertEqual(connect.call_count,1);conn.close.assert_called_once()
    def test_bounded_download_and_cancellation_close_owned_connection(self):
        response=mock.Mock(status=200)
        response.getheader.side_effect=lambda key,default='':{'Content-Type':'text/html','Content-Encoding':'identity'}.get(key,default)
        response.read1.return_value=b'x'*8192
        conn=mock.Mock();conn.getresponse.return_value=response
        with mock.patch.object(net,'addresses',return_value=(net.urlsplit('https://example.org'),'example.org',['1.1.1.1'])),mock.patch.object(net,'_connection',return_value=conn):
            with self.assertRaises(net.ResearchError):net.fetch_html('https://example.org')
        conn.close.assert_called_once()


from tests.test_phase_two import PhaseTwoBase
from tests.test_agora_sessions import Backend


class ActivityGovernorTests(PhaseTwoBase):
    def setUp(self):
        super().setUp();self.ada=self.actor('Governed Ada')
        self.cfg.activities_enabled=True;self.cfg.save()
    def test_activity_admission_debits_same_allowance_and_enforces_cooldown(self):
        self.authorize('manual');grant=g.manual_grant(100,requests=4)
        op=a.opportunity(self.ada,autonomous=True)
        with g.operation_scope(op):
            with g.inference('model','chat'):self.clock.advance(2)
            with g.inference('model','chat'):self.clock.advance(3)
        rows=list(op.inference_requests.order_by('id'));grant.refresh_from_db()
        self.assertEqual(grant.requests,2);self.assertEqual(grant.used_seconds,5)
        self.assertGreaterEqual((rows[1].started_at-rows[0].finished_at).total_seconds(),30)
    def test_disabling_studio_choices_stops_active_activity_without_weakening_other_gates(self):
        self.authorize('manual');g.manual_grant(100,requests=4)
        op=a.opportunity(self.ada,autonomous=True)
        with self.assertRaises(g.Deferred),g.operation_scope(op),g.inference('model','chat') as checkpoint:
            GovernorConfig.objects.filter(pk=1).update(activities_enabled=False)
            self.clock.advance(1);checkpoint()
        self.assertEqual(op.inference_requests.get().status,'stopped')
    def test_cutoff_stops_activity_publication_and_keeps_saved_project(self):
        self.authorize('manual');grant=g.manual_grant(100,requests=4,expires_minutes=1)
        op=a.opportunity(self.ada,autonomous=True)
        self.clock.advance(61)
        with g.operation_scope(op),self.assertRaises(g.Deferred):a._check_live(op)
        self.assertFalse(Generation.objects.exists());self.assertFalse(StudioEntry.objects.exists())
    def test_studio_choice_toggle_does_not_change_cpu_aftercare_routing(self):
        from django.conf import settings
        config={'model':'gemma4:12b','url':'http://127.0.0.1:11435','digest':'pinned',
            'unit':'posthumous-studio-ollama-cpu.service','marker':'owned','model_bytes':7556508396,
            'memory_max':12000000000,'memory_high':10500000000,'unit_hash':'reviewed'}
        op=a.opportunity(self.ada)
        with override_settings(CPU_AFTERCARE=config),g.operation_scope(op):
            self.assertEqual(inference_providers.resolve('gemma4:12b').placement,'gpu_all_layers')
        encounter=ConservedEncounter.objects.create(persona=self.ada,source_key='after-activity',label='A real experience',kind='studio')
        care=engine.operation(self.ada,'consolidate',encounter)
        with override_settings(CPU_AFTERCARE=config),g.operation_scope(care):
            self.assertEqual(inference_providers.resolve('gemma4:12b').placement,'cpu_only')
    def test_timed_window_activity_optin_uses_same_deadline_then_pauses(self):
        from studio.services import agora_sessions
        before=GovernorConfig.objects.values().get(pk=1)
        session=agora_sessions.start(15,uuid.uuid4(),backend=Backend(),activities_enabled=True)
        self.assertTrue(g.config().activities_enabled)
        after=GovernorConfig.objects.values().get(pk=1)
        for key in before:
            if key not in ['mode','worker_enabled','autonomous_enabled','agora_enabled','activities_enabled','updated_at']:
                self.assertEqual(before[key],after[key],key)
        agora_sessions.finish(session.pk,backend=Backend());self.assertFalse(g.config().autonomous_enabled)
        op=a.opportunity(self.ada,autonomous=True)
        with g.operation_scope(op),self.assertRaises(g.Deferred):a._check_live(op)


class DeadcastParticipantLimitTests(ActivityTestBase):
    """2–6 participants, including the host; acceptance and contribution remain separate."""
    def test_six_total_is_permitted_seven_is_rejected_and_zero_guests_is_invalid(self):
        additional=[self.actor('Guest '+str(i)) for i in range(4)]
        guests=[self.nietzsche.pk,self.aristotle.pk]+[p.pk for p in additional]
        for count,valid in [(0,False),(1,True),(5,True),(6,False)]:
            with self.subTest(total=count+1):
                op=a.opportunity(self.ada)
                self.responses.append(choice('propose_deadcast',title='Capacity test',topic='An open question',invitee_ids=guests[:count]))
                a.process(op)
                self.assertEqual(op.status,'succeeded' if valid else 'failed',op.error)
                if valid:self.assertEqual(StudioProject.objects.get(origin=op).members.count(),count+1)
    def test_six_independent_speakers_produce_exactly_six_authored_turns(self):
        people=[self.nietzsche,self.aristotle]+[self.actor('Independent Guest '+str(i)) for i in range(3)]
        start=self.run_choice(action='propose_deadcast',topic='A six voice question',invitee_ids=[p.pk for p in people])
        project=StudioProject.objects.get(origin=start)
        for person in people:self.run_choice(person,project=project,action='accept')
        turns=[self.run_choice(person,project=project,action='contribute',body=person.name+' offers an independent interpretation.') for person in [self.ada]+people]
        final=self.run_choice(project=project,action='publish_episode')
        project.refresh_from_db();self.assertEqual(project.generation.personas.count(),6)
        expected='\n\n'.join('## '+op.persona.name+'\n\n'+op.studio_entry.body for op in turns)
        self.assertEqual(project.generation.markdown,expected)

    def test_manual_deadcast_also_rejects_more_than_five_guests_before_inference(self):
        actors=[self.actor('Manual Guest '+str(i)) for i in range(6)]
        response=Client().post('/api/deadcast/run/',json.dumps({'host_id':self.ada.pk,
            'persona_ids':[p.pk for p in actors],'topic':'A question'}),content_type='application/json')
        self.assertEqual(response.status_code,400);self.assertIn('2–6',response.json()['error'])
        self.assertFalse(self.submitted)
