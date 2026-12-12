"""Recording integrity, not judgments about a persona's philosophical intent.

All inference is mocked; these fixtures cannot change production histories.
"""
import json
from unittest import mock

from django.test import TestCase, override_settings

from studio.models import Persona, MemoryOperation, ConservedEncounter, Generation
from studio.services import deadcast, memory, memory_engine as engine


class TranscriptIntegrityTests(TestCase):
    def test_controls_require_a_colon_and_cannot_consume_the_next_line(self):
        words='State power needs scrutiny.\nNext comes a question.\nClose examination matters.'
        self.assertEqual(deadcast.strip_controls(words),words)
        self.assertEqual(deadcast.parse_next('NEXT:\nAda offers an argument.',['Ada']),[])
        self.assertEqual(deadcast.parse_state('STATE:\nAnother sentence.'),'')
        self.assertEqual(deadcast.parse_next('NEXT: Ada',['Ada']),['Ada'])

    def test_empty_legacy_turns_are_not_speech_or_intent(self):
        script='### HOST — HOST\n\nGuest, you argued for doubt.\n\n### GUEST\n\n### HOST — HOST\n\nGoodnight.'
        audit=deadcast.transcript_integrity(script,['Host','Guest'])
        self.assertEqual(audit['status'],'incomplete')
        self.assertEqual(audit['missing_speakers'],['Guest'])
        self.assertEqual(audit['empty_turns'],1)
        self.assertEqual(deadcast.participation_excerpt(script,'Guest',participant_names=['Host','Guest']),'')
        with self.assertRaises(ValueError):deadcast.validate_transcript(script,['Host','Guest'])

    def test_two_formats_keep_actual_reasoning_and_uncredited_host_boundaries(self):
        for heading in ['##','###']:
            script=f'{heading} Ada\n\nI doubt it.\n\n### An argument\n\nHere is why.\n\n{heading} Other — HOST\n\nNot Ada\n\n{heading} Guest\n\nI decline to answer.'
            own=deadcast.participation_excerpt(script,'Ada',participant_names=['Ada','Guest'])
            self.assertIn('Here is why.',own);self.assertNotIn('Not Ada',own)
            self.assertEqual(deadcast.validate_transcript(script,['Ada','Guest'])['status'],'text_present')

    def test_headings_alone_and_unknown_formats_do_not_pass_validation(self):
        self.assertFalse(deadcast.has_spoken_words('### ADA\n\n## An argument'))
        self.assertTrue(deadcast.has_spoken_words('I choose not to answer.'))
        self.assertEqual(deadcast.transcript_integrity('An old freeform script.',['Ada','Guest'])['status'],'unverified_format')
        with self.assertRaises(ValueError):deadcast.validate_transcript('An old freeform script.',['Ada','Guest'])


@override_settings(GOVERNOR_ENABLED=False,CPU_AFTERCARE=None,MEMORY_AUTO_DISPATCH=False,OLLAMA_URL='http://127.0.0.1:9')
class RecordingIntegrityTests(TestCase):
    def setUp(self):
        self.host=Persona.objects.create(name='Host',slug='host',status='ready',persona_card='A host.')
        self.guest=Persona.objects.create(name='Guest',slug='guest',status='ready',persona_card='A guest.')

    def test_labels_or_controls_fail_before_successful_conservation_or_aftercare(self):
        for actor,kind,output in [(self.guest,'deadcast_guest','### GUEST'),
                (self.host,'deadcast_host','STATE: An uncertain question.\nNEXT: Guest')]:
            ids=[]
            with mock.patch.object(engine.ollama,'chat_stream',return_value=iter([output])):
                with self.assertRaises(engine.ollama.EmptyOutputError):
                    list(engine.persona_stream(actor,memory.context_messages('Speak in your own voice.','A question'),kind=kind,operation_ids=ids))
            op=MemoryOperation.objects.get(pk=ids[0])
            self.assertEqual(op.status,'failed');self.assertEqual(op.result['partial_text'],output)
            record=ConservedEncounter.objects.get(persona=actor,source_key=f'operation:{op.pk}:incomplete')
            self.assertEqual(record.status,'failed')
            self.assertFalse(MemoryOperation.objects.filter(kind='consolidate',persona=actor).exists())

    def record(self):
        response=self.client.post('/api/deadcast/run/',json.dumps({'topic':'An open question',
            'host_id':self.host.pk,'persona_ids':[self.guest.pk],'guest_token_budget':1000}),content_type='application/json')
        return b''.join(response.streaming_content).decode()

    def test_empty_or_heading_only_guest_is_not_published_or_explained_by_host(self):
        for output in ['', '### GUEST']:
            with mock.patch.object(engine.ollama,'chat_stream',side_effect=[iter(['Welcome.\nNEXT: Guest']),iter([output])]) as stream, \
                    mock.patch('studio.views.gen_service.save_generation') as save:
                self.assertIn('error',self.record())
                self.assertEqual(stream.call_count,2);save.assert_not_called()
        self.assertFalse(Generation.objects.exists())

    def test_guest_prose_and_literal_controls_are_not_stripped_from_script(self):
        words='State power requires scrutiny.\nNext comes a question.\nNEXT: is a label I am discussing.'
        def stream(*args,stats=None,**kwargs):
            if stats is not None:stats['eval_count']=1000
            return iter([next(outputs)])
        outputs=iter(['Welcome.\nNEXT: Guest',words,'Goodnight.'])
        with mock.patch.object(engine.ollama,'chat_stream',side_effect=stream), \
                mock.patch('studio.views.gen_service.save_generation',return_value=mock.Mock(pk=1,file_path='test.md')) as save, \
                mock.patch('studio.views.evolution.evolve_async'):
            self.record()
        self.assertIn(words,save.call_args.kwargs['markdown'])

