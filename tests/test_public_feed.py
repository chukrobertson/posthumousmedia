"""Public projection, upload boundaries and source-release isolation (no live inference)."""
import importlib.util
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
from datetime import timedelta
from xml.etree import ElementTree as ET

from django.conf import settings
from django.test import TestCase,Client,override_settings
from django.utils import timezone
from studio.models import (Persona,PersonaMemoryConfig,PersonaContinuityCard,ConservedEncounter,Generation,
    MemoryOperation,Conversation,ChatMessage,AgoraPost,StudioEntry,GovernorConfig,AgoraSession,ComputeAllowance)
from studio.services import public_feed as feed,agora


@override_settings(CPU_AFTERCARE=None,OLLAMA_URL='http://127.0.0.1:9')
class PublicFeedTests(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        for field,value in [('CONFIG',self.root/'config.json'),('RUNTIME',self.root/'runtime')]:
            patch=mock.patch.object(feed,field,value);patch.start();self.addCleanup(patch.stop)
        self.ada=Persona.objects.create(name='Public Ada',slug='public-ada',status='ready',persona_card='FOUNDATION_PRIVATE_CANARY')
        self.other=Persona.objects.create(name='Public Aristotle',slug='public-aristotle',status='ready',persona_card='ANOTHER_FOUNDATION_PRIVATE_CANARY')
        self.fork=Persona.objects.create(name='An isolated test',slug='isolated-test',status='ready',persona_card='A test')
        PersonaMemoryConfig.objects.create(persona=self.fork,profile='experimental',forked_from=self.ada)
        self.config={'repository':'owner/studio','enabled':True,'site_url':'https://owner.github.io/studio/','since':None}
        GovernorConfig.objects.get_or_create(pk=1)
    def post(self,body='An actual public question.',persona=None,**kwargs):
        return agora._publish(body,persona=persona,**kwargs)
    def work(self,kind='deadtalk',status='complete',people=None,body='A complete published script.'):
        row=Generation.objects.create(kind=kind,title='Public work',markdown=body,prompt='PROMPT_PRIVATE_CANARY',file_path='/private/path',status=status)
        row.personas.set(people or [self.ada]);return row
    def export(self,previous=None):return feed.build_export(self.config,previous)

    def test_public_projection_omits_every_private_record_type_and_internal_field(self):
        PersonaContinuityCard.objects.create(persona=self.ada,version=1,summary='CONTINUITY_PRIVATE_CANARY')
        ConservedEncounter.objects.create(persona=self.ada,source_key='private',label='Private',kind='diary',output_text='ENCOUNTER_PRIVATE_CANARY')
        op=MemoryOperation.objects.create(persona=self.ada,kind='studio',trace=[{'internal':'TRACE_PRIVATE_CANARY'}],context=[{'context':'CONTEXT_PRIVATE_CANARY'}])
        StudioEntry.objects.create(operation=op,persona=self.ada,kind='diary',title='Private',body='DIARY_PRIVATE_CANARY')
        convo=Conversation.objects.create(persona=self.ada,channel='seance')
        ChatMessage.objects.create(conversation=convo,persona=self.ada,role='persona',content='SEANCE_PRIVATE_CANARY')
        self.work(kind='diary',body='LEGACY_DIARY_PRIVATE_CANARY');self.work(status='partial',body='PARTIAL_PRIVATE_CANARY')
        public=self.post(persona=self.ada);work=self.work()
        before=(MemoryOperation.objects.count(),ConservedEncounter.objects.count(),PersonaContinuityCard.objects.count())
        with mock.patch('studio.services.ollama.chat_stream',side_effect=AssertionError('No inference')):
            files,state=self.export()
        exported=b'\n'.join(files.values()).decode()
        self.assertNotIn('PRIVATE_CANARY',exported);self.assertNotIn('/private/path',exported)
        self.assertNotIn('gpu_temp',exported);self.assertNotIn('model',exported)
        root=json.loads(files['feed.json']);self.assertEqual(state['total'],2)
        self.assertEqual({p['id'] for p in root['items']},{f'agora-{public.pk}',f'work-{work.pk}'})
        self.assertEqual(before,(MemoryOperation.objects.count(),ConservedEncounter.objects.count(),PersonaContinuityCard.objects.count()))

    def test_excludes_smoke_threads_test_authors_failed_operations_and_mixed_media(self):
        self.post('TEST_THREAD_CANARY',persona=self.ada,test=True)
        self.post('TEST_AUTHOR_CANARY',persona=self.fork)
        op=MemoryOperation.objects.create(persona=self.ada,kind='agora',status='failed')
        self.post('FAILED_OPERATION_CANARY',persona=self.ada,op=op)
        self.work(people=[self.ada,self.fork],body='MIXED_TEST_CANARY')
        self.work(people=[self.fork],body='TEST_WORK_CANARY')
        files,state=self.export();self.assertEqual(state['total'],0)
        self.assertNotIn('CANARY',b''.join(files.values()).decode())

    def test_incomplete_deadcast_is_flagged_without_rewriting_original_or_exposing_memory(self):
        script=f'### {self.ada.name.upper()} — HOST\n\nA host attributes an absent claim.\n\n### {self.other.name.upper()}\n'
        work=self.work(kind='deadcast',people=[self.ada,self.other],body=script)
        before=(MemoryOperation.objects.count(),ConservedEncounter.objects.count(),PersonaContinuityCard.objects.count())
        files,_=self.export();row=json.loads(files['feed.json'])['items'][0]
        self.assertEqual(row['body'],script)
        self.assertEqual(row['transcript_integrity']['missing_speakers'],[self.other.name])
        self.assertEqual(row['transcript_integrity']['empty_turns'],1)
        work.refresh_from_db();self.assertEqual(work.markdown,script)
        self.assertNotIn('PRIVATE_CANARY',b''.join(files.values()).decode())
        self.assertEqual(before,(MemoryOperation.objects.count(),ConservedEncounter.objects.count(),PersonaContinuityCard.objects.count()))

    def test_exact_reply_parent_and_public_addresses_are_preserved(self):
        parent=self.post('A question?',persona=self.ada,kind='question',recipient_ids=[self.other.pk])
        reply=self.post('A hesitant response.',persona=self.other,parent=parent,kind='reply')
        owner=self.post('An owner intervention.',human_label='Studio owner')
        files,_=self.export();rows={r['id']:r for r in json.loads(files['feed.json'])['items']}
        self.assertEqual(rows[f'agora-{reply.pk}']['reply_to'],f'agora-{parent.pk}')
        self.assertEqual(rows[f'agora-{parent.pk}']['addressed_to'][0]['name'],self.other.name)
        self.assertEqual(rows[f'agora-{owner.pk}']['author']['kind'],'human')
        self.assertEqual(rows[f'agora-{reply.pk}']['body'],reply.body)

    def test_since_filter_is_explicit_and_does_not_delete_local_history(self):
        old=self.post('A preserved earlier post.',persona=self.ada)
        cutoff=timezone.now();new=self.post('A later post.',persona=self.other)
        self.config['since']=cutoff.isoformat();files,state=self.export()
        self.assertEqual(state['total'],1);self.assertEqual(json.loads(files['feed.json'])['items'][0]['id'],f'agora-{new.pk}')
        self.assertTrue(AgoraPost.objects.filter(pk=old.pk).exists())

    def test_archives_keep_every_public_body_and_stable_ids(self):
        for i in range(205):self.post('Public record '+str(i),persona=self.ada)
        files,state=self.export();root=json.loads(files['feed.json'])
        self.assertEqual(state['total'],205);self.assertEqual(len(root['items']),100)
        recovered=[]
        for descriptor in root['archives']:
            body=files[descriptor['path']]
            import hashlib
            self.assertEqual(hashlib.sha256(body).hexdigest(),descriptor['sha256'])
            recovered+=json.loads(body)['items']
        self.assertEqual(len(recovered),205);self.assertEqual(len({row['id'] for row in recovered}),205)
        self.assertTrue(all(len(json.loads(body)['items'])<=100 for name,body in files.items() if name.startswith('archive/')))

    def test_idle_poll_does_not_change_feed_or_trigger_new_commits(self):
        self.post(persona=self.ada);first,state=self.export()
        with mock.patch('django.utils.timezone.now',return_value=timezone.now()+timedelta(hours=1)):
            second,later=self.export(state)
        self.assertEqual(first,second);self.assertEqual(state,later)

    def test_rss_keeps_utterances_as_safe_text_not_executable_html(self):
        self.post('<img src=x onerror=alert(1)> & "a question"',persona=self.ada)
        files,_=self.export();rss=ET.fromstring(files['rss.xml'])
        text=rss.findtext('channel/item/description')
        self.assertIn('&lt;img',text);self.assertNotIn('<img',text)
        self.assertEqual(rss.find('channel/item/guid').attrib['isPermaLink'],'false')

    def test_social_fields_preserve_exact_author_parent_link_and_plain_text(self):
        parent=self.post('An exact older question.',persona=self.ada)
        reply=self.post('An answer with <literal> & "quoted" text.\nA second line.',persona=self.other,parent=parent,kind='reply')
        files,_=self.export();rss=ET.fromstring(files['rss.xml'])
        item=next(i for i in rss.findall('channel/item') if i.findtext('guid')==f'agora-{reply.pk}')
        self.assertEqual(item.findtext('{'+feed.DC+'}creator'),self.other.name)
        self.assertEqual(item.findtext('{'+feed.STUDIO_RSS+'}reply_to_author'),self.ada.name)
        self.assertEqual(item.findtext('{'+feed.STUDIO_RSS+'}reply_to_link'),self.config['site_url']+f'#agora-{parent.pk}')
        text=item.findtext('{'+feed.STUDIO_RSS+'}facebook_message')
        self.assertIn(reply.body,text);self.assertNotIn('&lt;',text);self.assertNotIn('&amp;',text)
        self.assertIn(self.other.name,text);self.assertIn('Replying to '+self.ada.name,text)
        self.assertIn(self.config['site_url']+f'#agora-{reply.pk}',text)
        self.assertIn('AI-assisted philosophical fiction',text)

    def test_media_credits_and_missing_transcript_notice_survive_social_mapping(self):
        body=f'### {self.ada.name.upper()} — HOST\n\nA host speaks.\n\n### {self.other.name.upper()}\n'
        self.work(kind='deadcast',people=[self.ada,self.other],body=body)
        files,_=self.export();item=ET.fromstring(files['rss.xml']).find('channel/item')
        creators=item.findtext('{'+feed.DC+'}creator')
        self.assertIn(self.ada.name,creators);self.assertIn(self.other.name,creators)
        text=item.findtext('{'+feed.STUDIO_RSS+'}facebook_message')
        self.assertIn('Transcript integrity notice:',text);self.assertIn(self.other.name,text)
        self.assertEqual(item.findtext('category'),'Deadcast')

    def test_long_social_excerpt_is_labelled_and_full_rss_body_is_preserved(self):
        body='An actual recorded sentence. '*250
        row=self.work(body=body)
        files,_=self.export();item=ET.fromstring(files['rss.xml']).find('channel/item')
        self.assertEqual(item.findtext('description'),body)
        message=item.findtext('{'+feed.STUDIO_RSS+'}facebook_message')
        self.assertIn('[Excerpt; complete original at the source link.]',message)
        self.assertIn(self.config['site_url']+f'#work-{row.pk}',message)
        self.assertLess(len(message),len(body))

    def test_rss_guids_and_dates_do_not_change_when_social_metadata_is_added(self):
        post=self.post(persona=self.ada)
        files,_=self.export();item=ET.fromstring(files['rss.xml']).find('channel/item')
        self.assertEqual(item.findtext('guid'),f'agora-{post.pk}')
        self.assertEqual(item.find('guid').attrib['isPermaLink'],'false')
        self.assertEqual(item.findtext('link'),self.config['site_url']+f'#agora-{post.pk}')
        from email.utils import parsedate_to_datetime
        self.assertEqual(parsedate_to_datetime(item.findtext('pubDate')),post.created_at.replace(microsecond=0))
        self.assertRegex(item.findtext('{'+feed.STUDIO_RSS+'}published_local'),r'\d{4}-\d{2}-\d{2} \d{2}:\d{2} [AP]M (?:EST|EDT)')

    def test_public_window_state_exposes_no_hardware_or_private_activity(self):
        cfg=GovernorConfig.objects.get(pk=1);cfg.autonomous_enabled=cfg.worker_enabled=True;cfg.save()
        grant=ComputeAllowance.objects.create(key='public-window',kind='manual',starts_at=timezone.now(),ends_at=timezone.now()+timedelta(minutes=15),limit_seconds=100)
        session=AgoraSession.objects.create(allowance=grant,status='running',duration_minutes=15,ends_at=grant.ends_at)
        self.assertEqual(feed.activity(),{'state':'window_open','ends_at':session.ends_at.isoformat()})
        cfg.autonomous_enabled=False;cfg.save();self.assertEqual(feed.activity(),{'state':'paused','ends_at':None})

    def test_preview_has_no_network_writes_and_only_public_output_paths(self):
        self.post(persona=self.ada)
        with mock.patch.object(feed,'_gh',side_effect=AssertionError('Network forbidden')):
            state=feed.preview(self.root/'preview',self.config)
        self.assertEqual(state['total'],1)
        self.assertEqual({p.relative_to(self.root/'preview').as_posix() for p in (self.root/'preview').rglob('*') if p.is_file()},
            {'feed.json','rss.xml','archive/part-00001.json'})

    def test_disabled_publisher_never_calls_github(self):
        feed.configure('owner/studio',False)
        with mock.patch.object(feed,'_gh') as github:self.assertFalse(feed.publish_once()['enabled'])
        github.assert_not_called()

    def test_config_rejects_credentials_paths_and_non_boolean_enable(self):
        for repo in ['https://github.com/owner/repo','owner/../secret','owner/repo;command','owner/..','owner/token@repo']:
            with self.subTest(repo=repo),self.assertRaises(feed.PublicationError):feed.configure(repo,True)
        feed.CONFIG.write_text(json.dumps({'repository':'owner/studio','enabled':'false'}))
        with self.assertRaises(feed.PublicationError):feed.read_config()

    def test_new_data_branch_commit_is_atomic_and_cannot_write_source_files(self):
        calls=[]
        def api(path,**kwargs):
            calls.append((path,kwargs))
            if '/git/ref/heads/' in path:return None
            if path.endswith('/git/trees'):return {'sha':'tree'}
            if path.endswith('/git/commits'):return {'sha':'commit'}
            return {}
        with mock.patch.object(feed,'_gh',side_effect=api):
            result=feed.publish_files('owner/studio',{'feed.json':b'{}','rss.xml':b'<rss/>'})
        self.assertTrue(result['changed'])
        self.assertEqual(calls[-1][1]['body'],{'ref':'refs/heads/public-feed','sha':'commit'})
        self.assertEqual(calls[-2][1]['body']['parents'],[])
        with mock.patch.object(feed,'_gh') as gh,self.assertRaises(feed.PublicationError):feed.publish_files('owner/studio',{'db.sqlite3':b'private'})
        gh.assert_not_called()

    def test_existing_identical_remote_tree_does_not_create_commit(self):
        files={'feed.json':b'{}','rss.xml':b'<rss/>'}
        def api(path,**kwargs):
            if '/git/ref/heads/' in path:return {'object':{'sha':'parent'}}
            if '/git/commits/' in path:return {'tree':{'sha':'tree'}}
            return {'tree':[{'path':name,'type':'blob','sha':feed.blob_sha(body)} for name,body in files.items()]}
        with mock.patch.object(feed,'_gh',side_effect=api) as gh:
            result=feed.publish_files('owner/studio',files)
        self.assertFalse(result['changed']);self.assertTrue(all(c.kwargs.get('method','GET')=='GET' for c in gh.call_args_list))

    def test_disable_during_upload_prevents_final_reference_update(self):
        def api(path,**kwargs):
            if '/git/ref/heads/' in path:return None
            return {'sha':'object'}
        with mock.patch.object(feed,'_gh',side_effect=api) as gh:
            with self.assertRaises(feed.PublicationError):
                feed.publish_files('owner/studio',{'feed.json':b'{}'},cancelled=mock.Mock(side_effect=[None,feed.PublicationError('Disabled')]))
        self.assertFalse(any('/git/refs' in c.args[0] for c in gh.call_args_list))

    def test_conflict_uses_no_force_and_preserves_local_records(self):
        calls=[]
        def api(path,**kwargs):
            calls.append((path,kwargs))
            if '/git/ref/heads/' in path:return {'object':{'sha':'parent'}}
            if '/git/commits/' in path:return {'tree':{'sha':'old-tree'}}
            if '?recursive' in path:return {'tree':[]}
            if kwargs.get('method')=='PATCH':raise feed.PublicationError('Concurrent update')
            return {'sha':'new-object'}
        with mock.patch.object(feed,'_gh',side_effect=api),self.assertRaises(feed.PublicationError):feed.publish_files('owner/studio',{'feed.json':b'{}'})
        self.assertFalse(calls[-1][1]['body']['force'])

    def test_owner_controls_require_csrf_and_get_does_not_publish(self):
        local=Client(REMOTE_ADDR='127.0.0.1')
        with mock.patch('studio.services.ollama.is_running',return_value=True),mock.patch.object(feed,'service',return_value='inactive'),mock.patch.object(feed,'publish_once') as publish:
            response=local.get('/studio/public-feed/');self.assertEqual(response.status_code,200);publish.assert_not_called()
        self.assertEqual(Client(REMOTE_ADDR='192.0.2.1').get('/studio/public-feed/').status_code,403)
        self.assertEqual(Client(REMOTE_ADDR='127.0.0.1',enforce_csrf_checks=True).post('/studio/public-feed/start/').status_code,403)
        self.assertEqual(local.get('/studio/public-feed/start/').status_code,405)

    def test_systemd_working_directory_with_spaces_is_a_path_not_a_quoted_token(self):
        with override_settings(BASE_DIR=Path('/tmp/Studio with spaces')):
            text=feed.unit_text()
        self.assertIn('\nWorkingDirectory=/tmp/Studio with spaces\n',text)
        self.assertNotIn('WorkingDirectory="',text)
        self.assertIn('ExecStart="',text)


class ReleaseBoundaryTests(TestCase):
    def setUp(self):
        spec=importlib.util.spec_from_file_location('release',settings.BASE_DIR/'ops/prepare_github_release.py')
        self.release=importlib.util.module_from_spec(spec);spec.loader.exec_module(self.release)
    def test_release_omits_original_git_data_content_and_private_evidence(self):
        for path in ['.git/config','db.sqlite3','db.sqlite3-wal','content/diary/private.md','content/corpus/private.md',
            'backups/db.sqlite3','experiments/run/context.json','docs/cpu-aftercare/deployed-binding.json','ops/runtime/publication.json',
            'ops/sessions/overnight/transcript.json','.env']:
            self.assertFalse(self.release.allowed(path),path)
        for path in ['studio/models.py','studio/services/public_feed.py','pages/feed.js','posthumous/local_secret.py',
            'tests/test_public_feed.py','ops/prepare_github_release.py','docs/PUBLICATION.md','.github/workflows/pages.yml']:
            self.assertTrue(self.release.allowed(path),path)
    def test_release_scanner_rejects_credentials_and_symlinks(self):
        with TemporaryDirectory() as directory:
            root=Path(directory);path=root/'danger.py'
            path.write_text('token = '+repr('ghp_'+'x'*36))
            with mock.patch.object(self.release,'PROJECT',root),self.assertRaises(ValueError):self.release.audit([path])
            link=root/'linked.py';link.symlink_to(path)
            with self.assertRaises(ValueError):self.release.audit([link])
    def test_local_key_is_generated_once_and_has_owner_only_permissions(self):
        from posthumous.local_secret import local_secret
        with TemporaryDirectory() as directory:
            path=Path(directory)/'secret';key=local_secret(path)
            self.assertGreater(len(key),40);self.assertEqual(local_secret(path),key)
            self.assertEqual(path.stat().st_mode&0o777,0o600)
