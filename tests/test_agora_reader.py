import importlib.util
import json
from pathlib import Path
import tempfile
from unittest import mock, TestCase as UnitTestCase

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from studio.models import Persona, GovernorConfig, GovernorState, MemoryOperation, InferenceRequest
from studio.services import agora, ollama


class LiveReaderTests(TestCase):
    def setUp(self):
        GovernorConfig.objects.get_or_create(pk=1)
        GovernorState.objects.get_or_create(pk=1)
        self.actor=Persona.objects.create(name='Reader actor',slug='reader-actor',persona_card='A retained voice.',status='ready')
        self.root=agora._publish('An actual public question.',kind='question',persona=self.actor)
        self.reply=agora._publish('<script>untrusted()</script>\nA response.',parent=self.root,human_label='Owner')
        self.smoke=agora._publish('Retained test material.',test=True)
        patch=mock.patch.object(ollama,'is_running',return_value=True);patch.start();self.addCleanup(patch.stop)

    def test_reader_and_poll_are_read_only_and_never_invoke_a_persona(self):
        with mock.patch.object(ollama,'chat_stream') as chat, mock.patch.object(ollama,'embed') as embed:
            with CaptureQueriesContext(connection) as queries:
                page=self.client.get('/agora/live/')
                updates=self.client.get('/agora/updates/?after=0')
                health=self.client.get('/studio/health/')
        self.assertEqual(page.status_code,200)
        self.assertEqual(updates.status_code,200)
        self.assertEqual(health.json(),{'application':'posthumous-media-studio'})
        writes=[q['sql'] for q in queries if q['sql'].lstrip().split(' ',1)[0].upper() in ['INSERT','UPDATE','DELETE','REPLACE']]
        self.assertEqual(writes,[])
        chat.assert_not_called();embed.assert_not_called()
        self.assertFalse(MemoryOperation.objects.exists());self.assertFalse(InferenceRequest.objects.exists())
        self.assertContains(page,'&lt;script&gt;untrusted()&lt;/script&gt;')
        for path in ['/deadcast/','/deadtalks/','/diary/','/seance/','/archive/']:
            self.assertContains(page,'href="'+path+'"')
        self.assertIn('no-store',updates['Cache-Control'])

    def test_updates_include_exact_bodies_and_named_reply_links_without_smoke_data(self):
        data=self.client.get('/agora/updates/?after=0').json()
        self.assertEqual([p['id'] for p in data['posts']],[self.root.pk,self.reply.pk])
        second=data['posts'][1]
        self.assertEqual(second['body'],self.reply.body)
        self.assertEqual(second['parent_author'],self.actor.name)
        self.assertEqual(second['parent_id'],self.root.pk)
        self.assertTrue(second['parent_url'].endswith('#post-'+str(self.root.pk)))
        self.assertNotIn(self.smoke.pk,[p['id'] for p in data['posts']])

    def test_cursor_catches_up_without_duplicates_and_preserves_thread_scope(self):
        other=agora._publish('Another conversation.')
        data=self.client.get(f'/agora/updates/?after={self.root.pk}&thread={self.root.thread_id}').json()
        self.assertEqual([p['id'] for p in data['posts']],[self.reply.pk])
        empty=self.client.get(f'/agora/updates/?after={data["cursor"]}&thread={self.root.thread_id}').json()
        self.assertEqual(empty['posts'],[]);self.assertEqual(empty['cursor'],data['cursor'])
        self.assertEqual(self.client.get(f'/agora/live/?thread={self.smoke.thread_id}').status_code,404)
        self.assertNotIn(other.pk,[p['id'] for p in data['posts']])

    def test_bounded_batches_signal_more_and_do_not_skip_a_backlog(self):
        for i in range(53):agora._publish('Backlog item '+str(i),parent=self.root)
        first=self.client.get('/agora/updates/?after=0').json()
        self.assertEqual(len(first['posts']),50);self.assertTrue(first['has_more'])
        second=self.client.get('/agora/updates/?after='+str(first['cursor'])).json()
        self.assertEqual(len(second['posts']),5);self.assertFalse(second['has_more'])
        self.assertEqual(len({p['id'] for p in first['posts']+second['posts']}),55)

    def test_invalid_addresses_and_non_get_requests_are_rejected(self):
        for query in ['after=-1','after=nope','after='+str(2**70),'thread=nope','thread='+str(2**70)]:
            self.assertEqual(self.client.get('/agora/updates/?'+query).status_code,400,query)
        self.assertEqual(self.client.post('/agora/updates/').status_code,405)


class LauncherTests(UnitTestCase):
    def test_repeated_open_reuses_the_existing_web_interface_without_starting_work(self):
        path=Path(__file__).resolve().parents[1]/'ops/open_studio.py'
        spec=importlib.util.spec_from_file_location('studio_launcher',path)
        launcher=importlib.util.module_from_spec(spec);spec.loader.exec_module(launcher)
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'ops').mkdir()
            with mock.patch.object(launcher,'PROJECT',root), mock.patch.object(launcher,'healthy',return_value=True), \
                 mock.patch.object(launcher.subprocess,'run') as command, mock.patch.object(launcher.webbrowser,'open') as browser:
                address=launcher.launch(port=8000)
        command.assert_not_called()
        browser.assert_called_once_with('http://127.0.0.1:8000/agora/live/',new=2)
        self.assertEqual(address,'http://127.0.0.1:8000/agora/live/')


    def test_open_reconnects_only_a_previously_authorized_public_publisher(self):
        path=Path(__file__).resolve().parents[1]/'ops/open_studio.py'
        spec=importlib.util.spec_from_file_location('configured_launcher',path)
        launcher=importlib.util.module_from_spec(spec);spec.loader.exec_module(launcher)
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'ops/runtime').mkdir(parents=True)
            (root/'ops/runtime/publication.json').write_text(json.dumps({'enabled':True,'repository':'owner/repo'}))
            with mock.patch.object(launcher,'PROJECT',root),mock.patch.object(launcher,'healthy',return_value=True),mock.patch.object(launcher.subprocess,'run') as command:
                launcher.launch(port=8000,browser=False)
        command.assert_called_once()
        self.assertEqual(command.call_args.args[0][-2:],['public_feed','--start-if-enabled'])
