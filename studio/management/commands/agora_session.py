"""Deadline callback for a specific persisted owner-started window."""
from django.core.management.base import BaseCommand
from studio.services import agora_sessions


class Command(BaseCommand):
    help='Finish one timed Agora session; invoked by its independent cutoff timer.'
    def add_arguments(self,parser):
        parser.add_argument('action',choices=['finish','reap'])
        parser.add_argument('--id')
        parser.add_argument('--reason',default='deadline')
    def handle(self,*args,**options):
        if options['action']=='reap':
            from django.utils import timezone
            from studio.models import AgoraSession
            for identifier in AgoraSession.objects.filter(status__in=agora_sessions.LIVE,ends_at__lte=timezone.now()).values_list('pk',flat=True):
                agora_sessions.finish(identifier,reason='expired_on_startup')
            return
        if not options['id']:
            from django.core.management.base import CommandError
            raise CommandError('Finishing a window requires its session ID.')
        session=agora_sessions.finish(options['id'],reason=options['reason'])
        self.stdout.write(str(session.pk)+' '+session.status)
