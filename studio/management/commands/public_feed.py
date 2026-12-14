"""An explicit public export worker; never an inference or Agora worker."""
import signal
import threading
from pathlib import Path
from django.core.management.base import BaseCommand,CommandError
from django.db import close_old_connections
from studio.services import public_feed
from studio.services.coordination import host_lock,ResourceBusy


class Command(BaseCommand):
    help='Preview or publish the allowlisted public feed. No inference is invoked.'
    def publish(self):
        result=public_feed.publish_once()
        if result.get('enabled'):
            from studio.services import meta_publication
            try:meta_publication.publish_pending()
            except (meta_publication.MetaError,ResourceBusy) as exc:self.stderr.write(str(exc))
        return result
    def add_arguments(self,parser):
        parser.add_argument('--repository',help='Configure GitHub owner/repository.')
        parser.add_argument('--enable',action='store_true')
        parser.add_argument('--disable',action='store_true')
        parser.add_argument('--since',help='Optional aware ISO timestamp; omit to include existing public publications.')
        parser.add_argument('--preview',type=Path,help='Export public-only files locally, without network calls.')
        parser.add_argument('--once',action='store_true')
        parser.add_argument('--watch',action='store_true')
        parser.add_argument('--install-service',action='store_true')
        parser.add_argument('--start-if-enabled',action='store_true',help='Reconnect an already authorized publisher; do not install or enable new publication.')
    def handle(self,*args,**options):
        try:
            if options['enable'] and options['disable']:raise CommandError('Choose enable or disable.')
            if options['repository']:
                public_feed.configure(options['repository'],options['enable'],since=options['since'])
            elif options['disable']:
                cfg=public_feed.read_config();public_feed.configure(cfg['repository'],False,since=cfg.get('since'))
            if options['install_service']:public_feed.service('install')
            if options['start_if_enabled']:
                if public_feed.read_config().get('enabled'):public_feed.service('start')
                return
            if options['preview']:
                self.stdout.write(str(public_feed.preview(options['preview'])));return
            if options['once']:self.stdout.write(str(self.publish()));return
            if options['watch']:
                stopped=threading.Event()
                for sig in (signal.SIGINT,signal.SIGTERM):signal.signal(sig,lambda *_:stopped.set())
                with host_lock('public-feed-worker',timeout=0):
                    while not stopped.is_set():
                        close_old_connections()
                        try:self.publish()
                        except (public_feed.PublicationError,ResourceBusy) as exc:self.stderr.write(str(exc))
                        stopped.wait(60)
            else:self.stdout.write(str(public_feed.read_config()))
        except (public_feed.PublicationError,ResourceBusy) as exc:raise CommandError(str(exc)) from exc
