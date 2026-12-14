"""Synthetic secrets constructed at runtime; no credential values in reports."""
import json
import os
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import mock
from urllib.parse import quote

from django.test import SimpleTestCase,TestCase,override_settings

from studio.services import publication_safety as safety,public_feed as feed,meta_publication as meta
from studio.models import Persona,Generation


class DetectionTests(SimpleTestCase):
    def test_recognizes_common_credential_formats_without_reporting_values(self):
        examples=[('EA'+'B2z9'*20,'meta_access_token'),('ghp_'+'B2z9'*12,'github_token'),
            ('sk-proj-'+'B2z9'*15,'api_secret'),('sk_live_'+'B2z9'*10,'stripe_secret'),
            ('xoxb-'+'112233-Az3bC4'*5,'slack_token'),('AIza'+'B2z9'*10,'google_api_key'),
            ('AKIA'+'B2Z9'*4,'aws_access_key'),
            ('-----BEGIN '+'PRIVATE KEY-----\nnot-a-real-key','private_key'),
            ('Authorization: Bearer '+'A1b2'*16,'authorization_header'),
            ('https://service.example/?access_token='+'A1b2'*8,'credential_url')]
        for value,rule in examples:
            with self.subTest(rule=rule):
                self.assertIn(rule,safety.findings(value,known_values=[]))
                with self.assertRaises(safety.UnsafePublication) as caught:safety.require_safe(value,known_values=[])
                self.assertNotIn(value,str(caught.exception));self.assertEqual(caught.exception.args,(str(caught.exception),))

    def test_quoted_passwords_structured_fields_and_encoded_secrets_are_blocked(self):
        secret='A_private_runtime_value_7cZ9'
        for text in [secret,quote(secret,safe=''),json.dumps({'password':secret}),
                'api_key="'+secret+'"','https://user:'+secret+'@service.example/']:
            self.assertTrue(safety.findings(text,known_values=[secret]))
        encoded='https://service.example/?access_token%3D'+('EA'+'B2z9'*20)
        self.assertTrue(safety.findings(encoded,known_values=[]))

    def test_plain_philosophical_words_and_public_ids_are_not_secrets(self):
        self.assertEqual(safety.findings('The key question is whether privacy requires a password. Page 1420501751157628; encounter #12.',known_values=[]),[])
        self.assertEqual(safety.findings({'body':'Passwords and keys can be metaphors.','id':'agora-12'},known_values=[]),[])

    def test_app_secrets_and_unquoted_environment_credentials_are_blocked(self):
        value='0123456789abcdef'*2
        for text in ['META_APP_SECRET='+value,'POSTHUMOUS_SECRET_KEY='+value,'app_secret="'+value+'"']:
            self.assertIn('credential_assignment',safety.findings(text,strict=False,known_values=[]))

    def test_source_fixtures_do_not_exempt_live_publications_or_known_credentials(self):
        fixture='https://user:password@example.com/'
        self.assertEqual(safety.findings(fixture,strict=False,known_values=[]),[])
        self.assertIn('url_password',safety.findings(fixture,strict=True,known_values=[]))
        self.assertIn('known_local_credential',safety.findings(fixture,strict=False,known_values=['password']))

    def test_reads_only_owned_studio_credential_sources_and_rejects_symlinks(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp);path=root/'ops/runtime/meta-publication/page-token';path.parent.mkdir(parents=True)
            secret='runtime_only_secret_3J8z';path.write_text(secret)
            self.assertIn('known_local_credential',safety.findings('A quote containing '+secret,root=root))
            path.unlink();path.symlink_to(root/'not-a-credential')
            with self.assertRaises(safety.UnsafePublication):safety.known_secrets(root)

    def test_outgoing_history_gate_catches_a_secret_deleted_in_a_later_commit(self):
        from ops.pre_push_safety import check_update
        with TemporaryDirectory() as tmp:
            repo=Path(tmp)
            def git(*args):return subprocess.run(['git',*args],cwd=repo,capture_output=True,text=True,check=True).stdout.strip()
            git('init','-b','main');(repo/'studio').mkdir()
            path=repo/'studio'/'fixture.py';path.write_text('token = '+repr('EA'+'B2z9'*20))
            git('add','studio/fixture.py');git('-c','user.name=Fixture','-c','user.email=fixture@example.test','commit','-m','Fixture')
            path.write_text('token = None\n');git('add','studio/fixture.py');git('-c','user.name=Fixture','-c','user.email=fixture@example.test','commit','-m','Remove fixture')
            with self.assertRaises(safety.UnsafePublication):check_update(repo,git('rev-parse','HEAD'),'0'*40,'refs/heads/main')

    def test_outgoing_history_gate_rejects_private_paths_even_without_recognizable_tokens(self):
        from ops.pre_push_safety import check_update
        with TemporaryDirectory() as tmp:
            repo=Path(tmp)
            def git(*args):return subprocess.run(['git',*args],cwd=repo,capture_output=True,text=True,check=True).stdout.strip()
            git('init','-b','main');(repo/'.env').write_text('A private configuration fixture\n')
            git('add','.env');git('-c','user.name=Fixture','-c','user.email=fixture@example.test','commit','-m','Fixture')
            with self.assertRaises(ValueError):check_update(repo,git('rev-parse','HEAD'),'0'*40,'refs/heads/main')


@override_settings(GOVERNOR_ENABLED=False,CPU_AFTERCARE=None,OLLAMA_URL='http://127.0.0.1:9')
class BoundaryTests(TestCase):
    def test_public_export_stops_without_rewriting_the_original(self):
        actor=Persona.objects.create(name='Public author',slug='public-author',status='ready')
        secret='EA'+'B2z9'*20
        row=Generation.objects.create(kind='deadtalk',status='complete',title='A public draft',markdown='Accidental credential '+secret)
        row.personas.set([actor])
        with self.assertRaises(feed.PublicationError) as caught:feed.build_export({'site_url':'https://example.org/'})
        self.assertNotIn(secret,str(caught.exception));row.refresh_from_db();self.assertIn(secret,row.markdown)

    def test_github_network_boundary_rechecks_even_prebuilt_files(self):
        secret='ghp_'+'B2z9'*12
        with mock.patch.object(feed,'_gh') as network,self.assertRaises(feed.PublicationError) as caught:
            feed.publish_files('owner/studio',{'feed.json':json.dumps({'body':secret}).encode()})
        network.assert_not_called();self.assertNotIn(secret,str(caught.exception))

    def test_blocked_export_records_safe_owner_status_without_network_or_redaction(self):
        actor=Persona.objects.create(name='Public author',slug='public-author',status='ready')
        secret='EA'+'B2z9'*20
        row=Generation.objects.create(kind='deadtalk',status='complete',title='A public draft',markdown=secret)
        row.personas.set([actor])
        with TemporaryDirectory() as tmp,mock.patch.object(feed,'RUNTIME',Path(tmp)/'runtime'),mock.patch.object(feed,'CONFIG',Path(tmp)/'config.json'):
            feed.configure('owner/studio',True)
            with mock.patch.object(feed,'_gh') as network,self.assertRaises(feed.PublicationError):feed.publish_once()
            network.assert_not_called();state=feed.read_state()
            self.assertIn('external publication blocked',state['error']);self.assertNotIn(secret,json.dumps(state))
            self.assertFalse((feed.RUNTIME/'preview/feed.json').exists())
        row.refresh_from_db();self.assertEqual(row.markdown,secret)

    def test_meta_boundary_scans_content_but_allows_token_only_in_authentication(self):
        secret='A_runtime_secret_8zK3'
        with mock.patch.object(meta,'_token',return_value=secret),mock.patch.object(meta.requests,'Session') as network:
            with self.assertRaises(meta.MetaError):meta._api('POST',meta.PAGE_ID+'/feed',payload={'message':'Accidental '+secret})
            network.assert_not_called()
            with self.assertRaises(meta.MetaError):meta._api('GET','me',params={'access_token':secret})
            network.assert_not_called()
        response=mock.Mock(status_code=200);response.json.return_value={'id':meta.PAGE_ID}
        session=mock.MagicMock();session.__enter__.return_value=session;session.request.return_value=response
        with mock.patch.object(meta,'_token',return_value=secret),mock.patch.object(meta.requests,'Session',return_value=session):
            meta._api('GET','me',params={'fields':'id,name'})
        self.assertEqual(session.request.call_args.kwargs['headers']['Authorization'],'Bearer '+secret)
