"""Synthetic Meta responses only. Never post a fixture to a real Facebook Page."""
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock

import requests
from django.test import TestCase,Client,override_settings
from django.utils import timezone

from studio.models import MetaPublication,Persona,PersonaMemoryConfig,Generation
from studio.services import meta_publication as meta,public_feed as feed,agora


@override_settings(GOVERNOR_ENABLED=False,CPU_AFTERCARE=None,OLLAMA_URL='http://127.0.0.1:9')
class MetaTests(TestCase):
    def setUp(self):
        self.tmp=TemporaryDirectory();self.addCleanup(self.tmp.cleanup);root=Path(self.tmp.name)
        for obj,field,value in [(meta,'RUNTIME',root/'meta'),(feed,'RUNTIME',root/'feed'),(feed,'CONFIG',root/'public.json')]:
            patch=mock.patch.object(obj,field,value);patch.start();self.addCleanup(patch.stop)
        self.config=feed.configure('owner/studio',True)
        self.ada=Persona.objects.create(name='Ada',slug='ada',status='ready',persona_card='PRIVATE_FOUNDATION_CANARY')
        self.other=Persona.objects.create(name='Aristotle',slug='aristotle',status='ready',persona_card='PRIVATE_OTHER_CANARY')
        self.original=agora._publish('An original question.',persona=self.ada)
        self.export()
        meta.RUNTIME.mkdir(parents=True);(meta.RUNTIME/'page-token').write_text('SECRET_CREDENTIAL_CANARY');os.chmod(meta.RUNTIME/'page-token',0o600)
        meta._write_config({'page_id':meta.PAGE_ID,'page_name':meta.PAGE_NAME,'enabled':False,'connected':True})
        self.identity={'id':meta.PAGE_ID,'name':meta.PAGE_NAME}

    def export(self):
        files,state=feed.build_export(self.config)
        for name,body in files.items():feed.atomic_write(feed.RUNTIME/'preview'/name,body)
        feed.atomic_write(feed.RUNTIME/'state.json',feed.encode({**state,'commit':'confirmed-commit','error':''}))
        return files,state

    def enable(self):
        with mock.patch.object(meta,'_api',return_value=self.identity):meta.enable()

    def reply(self,body='A reply with <literal> & text.'):
        row=agora._publish(body,persona=self.other,parent=self.original,kind='reply');self.export();return row

    def send(self):
        return mock.patch.object(meta,'_api',return_value={'id':meta.PAGE_ID+'_123'})

    def test_future_only_baseline_and_exact_speaker_correspondent_fields(self):
        self.enable()
        with self.send() as api:meta.publish_pending();api.assert_not_called()
        reply=self.reply()
        with self.send() as api:meta.publish_pending()
        self.assertEqual(api.call_count,1)
        body=api.call_args.kwargs['payload']
        self.assertEqual(api.call_args.args,('POST',meta.PAGE_ID+'/feed'))
        self.assertIn('Agora · Aristotle',body['message']);self.assertIn('Replying to Ada',body['message'])
        self.assertIn(reply.body,body['message']);self.assertNotIn('&lt;',body['message'])
        self.assertEqual(body['link'],self.config['site_url']+f'#agora-{reply.pk}')
        self.assertIn('AI-assisted philosophical fiction',body['message'])
        self.assertNotIn('PRIVATE_',json.dumps(body));self.assertNotIn('SECRET_',json.dumps(body))
        self.assertTrue(MetaPublication.objects.filter(source_guid=f'agora-{reply.pk}',status='published',facebook_id=meta.PAGE_ID+'_123').exists())

    def test_repeated_polls_restarts_and_metadata_changes_do_not_duplicate(self):
        self.enable();reply=self.reply()
        with self.send() as api:
            meta.publish_pending();meta.publish_pending();self.export();meta.publish_pending()
        self.assertEqual(api.call_count,1)
        self.assertEqual(MetaPublication.objects.filter(source_guid=f'agora-{reply.pk}').count(),1)

    def test_timeout_holds_and_never_retries_even_after_restart(self):
        self.enable();self.reply()
        with mock.patch.object(meta,'_api',side_effect=MetaTimeout('A secret response must not escape')) as api:
            first=meta.publish_pending();later=meta.publish_pending()
        self.assertEqual(api.call_count,1);self.assertTrue(first['held']);self.assertTrue(later['held'])
        record=MetaPublication.objects.get(status='uncertain')
        self.assertNotIn('secret',record.error.lower())
        with mock.patch.object(meta,'_api',return_value={'data':[]}):self.assertFalse(meta.reconcile(record.pk))
        with self.send() as api:meta.publish_pending();api.assert_not_called()

    def test_crash_after_post_but_before_receipt_cannot_cause_resend(self):
        self.enable();self.reply()
        def crash(*args,**kwargs):raise KeyboardInterrupt('Simulated process exit')
        with mock.patch.object(meta,'_api',side_effect=crash):
            with self.assertRaises(KeyboardInterrupt):meta.publish_pending()
        self.assertTrue(MetaPublication.objects.filter(status='sending').exists())
        with self.send() as api:result=meta.publish_pending();api.assert_not_called()
        self.assertTrue(result['held']);self.assertTrue(MetaPublication.objects.filter(status='uncertain').exists())

    def test_missing_or_wrong_page_acknowledgement_is_held(self):
        self.enable();self.reply()
        with mock.patch.object(meta,'_api',return_value={'id':'wrong-page_123'}):self.assertTrue(meta.publish_pending()['held'])
        self.assertFalse(MetaPublication.objects.filter(status='published').exists())

    def test_competing_worker_cannot_claim_the_same_source(self):
        from studio.services.coordination import host_lock,ResourceBusy
        self.enable();self.reply()
        with host_lock('meta-publication',timeout=0),self.send() as api:
            with self.assertRaises(ResourceBusy):meta.publish_pending()
            api.assert_not_called()

    def test_one_facebook_receipt_cannot_confirm_two_different_sources(self):
        self.enable();self.reply('First')
        with self.send():meta.publish_pending()
        self.reply('Second')
        with self.send():self.assertTrue(meta.publish_pending()['held'])
        self.assertEqual(MetaPublication.objects.filter(status='published').count(),1)
        self.assertEqual(MetaPublication.objects.filter(status='uncertain').count(),1)

    def test_read_only_reconciliation_matches_exact_message_and_never_posts(self):
        self.enable();self.reply()
        with mock.patch.object(meta,'_api',side_effect=MetaTimeout()):meta.publish_pending()
        record=MetaPublication.objects.get(status='uncertain')
        with mock.patch.object(meta,'_api',return_value={'data':[{'id':meta.PAGE_ID+'_987','message':record.message}]}) as api:
            self.assertTrue(meta.reconcile(record.pk))
        self.assertEqual(api.call_args.args,('GET',meta.PAGE_ID+'/published_posts'))
        record.refresh_from_db();self.assertEqual(record.facebook_id,meta.PAGE_ID+'_987')
        with self.send() as api:meta.publish_pending();api.assert_not_called()

    def test_similar_reply_mentioning_source_is_not_a_confirmed_match(self):
        self.enable();self.reply()
        with mock.patch.object(meta,'_api',side_effect=MetaTimeout()):meta.publish_pending()
        record=MetaPublication.objects.get(status='uncertain')
        with mock.patch.object(meta,'_api',return_value={'data':[{'id':meta.PAGE_ID+'_987','message':'Someone replies to '+record.source_link}]}):
            self.assertFalse(meta.reconcile(record.pk))
        record.refresh_from_db();self.assertEqual(record.status,'uncertain')

    def test_owner_skip_keeps_attempt_and_allows_future_sources_without_resending(self):
        self.enable();self.reply()
        with mock.patch.object(meta,'_api',side_effect=MetaTimeout()):meta.publish_pending()
        record=MetaPublication.objects.get(status='uncertain');meta.skip(record.pk)
        self.reply('A later public reply.')
        with self.send() as api:meta.publish_pending()
        self.assertEqual(api.call_count,1);record.refresh_from_db();self.assertEqual(record.status,'skipped')

    def test_pause_and_resume_do_not_backfill_paused_sources(self):
        self.enable();meta.pause();self.reply()
        with self.send() as api:meta.publish_pending();api.assert_not_called()
        self.enable()
        with self.send() as api:meta.publish_pending();api.assert_not_called()

    def test_stopping_during_a_batch_prevents_subsequent_sends(self):
        self.enable();self.reply('One');self.reply('Two')
        def send(*args,**kwargs):meta.pause();return {'id':meta.PAGE_ID+'_123'}
        with mock.patch.object(meta,'_api',side_effect=send) as api:meta.publish_pending()
        self.assertEqual(api.call_count,1)

    def test_failed_public_upload_or_changed_archive_blocks_meta_sends(self):
        self.enable();self.reply()
        state=feed.read_state();state['error']='GitHub unavailable';feed.atomic_write(feed.RUNTIME/'state.json',feed.encode(state))
        with self.send() as api,self.assertRaises(meta.MetaError):meta.publish_pending()
        api.assert_not_called();self.export()
        part=feed.RUNTIME/'preview/archive/part-00001.json';part.write_text('{}')
        with self.send() as api,self.assertRaises(meta.MetaError):meta.publish_pending()
        api.assert_not_called()

    def test_legacy_snapshot_with_a_credential_is_blocked_even_when_hashes_match(self):
        from studio.services import publication_safety
        self.enable();agora._publish('Accidental '+('EA'+'B2z9'*20),persona=self.ada)
        # Simulate an older unprotected export; never send a fixture to GitHub.
        with mock.patch.object(publication_safety,'require_safe'):self.export()
        with self.send() as api,self.assertRaises(meta.MetaError):meta.publish_pending()
        api.assert_not_called()

    def test_entire_archive_is_baselined_including_beyond_latest_rss_window(self):
        for index in range(105):agora._publish('Older public record '+str(index),persona=self.ada)
        self.export();self.enable();self.assertEqual(MetaPublication.objects.filter(status='baseline').count(),106)
        with self.send() as api:meta.publish_pending();api.assert_not_called()

    def test_experimental_and_private_records_never_enter_outbox(self):
        fork=Persona.objects.create(name='Test voice',slug='fork',status='ready')
        PersonaMemoryConfig.objects.create(persona=fork,profile='experimental',forked_from=self.ada)
        agora._publish('PRIVATE_TEST_CANARY',persona=fork)
        work=Generation.objects.create(kind='diary',status='complete',title='PRIVATE_DIARY_CANARY',markdown='Private')
        work.personas.set([self.ada]);self.export();self.enable()
        self.assertEqual(MetaPublication.objects.count(),1)

    def test_credentials_are_verified_for_correct_page_saved_privately_and_not_echoed(self):
        with mock.patch.object(meta,'_api',return_value=self.identity) as api:
            response=meta.connect('A_NEW_SECRET_CREDENTIAL')
        self.assertFalse(response['enabled']);self.assertTrue(response['connected'])
        self.assertNotIn('A_NEW_SECRET_CREDENTIAL',json.dumps(response))
        self.assertEqual((meta.RUNTIME/'page-token').stat().st_mode&0o777,0o600)
        self.assertEqual(meta.RUNTIME.stat().st_mode&0o777,0o700)
        self.assertNotIn('SECRET_CREDENTIAL', (meta.RUNTIME/'config.json').read_text())
        with mock.patch.object(meta,'_api',return_value={'id':'a-profile-id','name':'Person'}),self.assertRaises(meta.MetaError):meta.connect('OTHER_SECRET')

    def test_unsafe_credential_permissions_and_arbitrary_endpoints_are_rejected(self):
        os.chmod(meta.RUNTIME/'page-token',0o644)
        with self.assertRaises(meta.MetaError):meta._token()
        with self.assertRaises(meta.MetaError):meta._api('POST','other-page/feed')
        with self.assertRaises(meta.MetaError):meta._api('GET','https://attacker.example/')

    def test_http_uses_fixed_https_bearer_header_no_redirects_or_token_in_url(self):
        response=mock.Mock(status_code=200);response.json.return_value={'id':meta.PAGE_ID}
        session=mock.MagicMock();session.__enter__.return_value=session;session.request.return_value=response
        with mock.patch.object(meta.requests,'Session',return_value=session):meta._api('GET','me',params={'fields':'id,name'})
        args,kwargs=session.request.call_args
        self.assertEqual(args,('GET','https://graph.facebook.com/v27.0/me'))
        self.assertFalse(kwargs['allow_redirects']);self.assertFalse(session.trust_env)
        self.assertEqual(kwargs['headers']['Authorization'],'Bearer SECRET_CREDENTIAL_CANARY')
        self.assertNotIn('access_token',kwargs.get('params',{}))
        session.request.side_effect=requests.ConnectionError('SECRET_CREDENTIAL_CANARY')
        with mock.patch.object(meta.requests,'Session',return_value=session),self.assertRaises(meta.MetaError) as caught:meta._api('GET','me')
        self.assertNotIn('SECRET',str(caught.exception))

    @mock.patch('studio.services.ollama.is_running',return_value=False)
    def test_connection_failure_is_visible_without_flash_cookies_and_never_echoes_token(self,running):
        for error,expected in [
            (meta.MetaError('Meta rejected this request (HTTP 400, code 190). Check Page authorization.'),'HTTP 400, code 190'),
            (RuntimeError('SUBMITTED_PRIVATE_CANARY'),'The Meta operation could not be completed.'),
        ]:
            with self.subTest(error=type(error).__name__),mock.patch.object(meta,'connect',side_effect=error):
                response=self.client.post('/studio/meta/connect/',{'page_token':'SUBMITTED_PRIVATE_CANARY'})
            self.assertContains(response,'Page connection failed.',status_code=400)
            self.assertContains(response,expected,status_code=400)
            self.assertNotContains(response,'SUBMITTED_PRIVATE_CANARY',status_code=400)
            self.assertNotIn('Location',response)
            self.assertIn('no-store',response['Cache-Control'])

    @mock.patch('studio.services.ollama.is_running',return_value=False)
    def test_verified_result_survives_missing_flash_cookie_and_form_precedes_preview(self,running):
        with mock.patch.object(meta,'_api',return_value=self.identity):
            response=self.client.post('/studio/meta/connect/',{'page_token':'SUBMITTED_PRIVATE_CANARY'})
        self.assertRedirects(response,'/studio/meta/?connection=verified#meta-result',fetch_redirect_response=False)
        self.client.cookies.clear()
        response=self.client.get(response['Location'])
        self.assertContains(response,'The Posthumous Media Page was verified. Posting is still paused;')
        self.assertNotContains(response,'SUBMITTED_PRIVATE_CANARY')
        body=response.content.decode()
        self.assertLess(body.index('id="meta-token"'),body.index('Review the prepared message'))
        meta._write_config({'page_id':meta.PAGE_ID,'enabled':False,'connected':False})
        self.assertNotContains(self.client.get('/studio/meta/?connection=verified'),'The Posthumous Media Page was verified.')

    def test_failed_connection_with_unavailable_renderer_has_no_debug_secret(self):
        with mock.patch.object(meta,'connect',side_effect=RuntimeError('SUBMITTED_PRIVATE_CANARY')),mock.patch('studio.meta_views._page',side_effect=RuntimeError('renderer unavailable')):
            response=self.client.post('/studio/meta/connect/',{'page_token':'SUBMITTED_PRIVATE_CANARY'})
        self.assertEqual(response.status_code,503)
        self.assertNotContains(response,'SUBMITTED_PRIVATE_CANARY',status_code=503)
        self.assertNotContains(response,'renderer unavailable',status_code=503)

    @mock.patch('studio.services.ollama.is_running',return_value=False)
    def test_owner_ui_is_read_only_scoped_csrf_protected_and_never_displays_token(self,running):
        response=self.client.get('/studio/meta/');self.assertEqual(response.status_code,200)
        self.assertNotContains(response,'SECRET_CREDENTIAL_CANARY')
        self.assertEqual(self.client.get('/studio/meta/',REMOTE_ADDR='198.51.100.1').status_code,403)
        url='/studio/meta/connect/'
        self.assertEqual(Client(enforce_csrf_checks=True).post(url,{'page_token':'SECRET'}).status_code,403)
        self.assertEqual(self.client.get(url).status_code,405)
        with mock.patch.object(meta,'connect',side_effect=RuntimeError('SECRET_TOKEN_VALUE')):
            response=self.client.post(url,{'page_token':'SECRET_TOKEN_VALUE'},follow=True)
        self.assertNotContains(response,'SECRET_TOKEN_VALUE',status_code=400)
        with mock.patch.object(meta,'enable') as enable:
            self.client.post('/studio/meta/enable/',{});enable.assert_not_called()


class MetaTimeout(requests.Timeout):pass
