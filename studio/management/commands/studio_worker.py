"""Owner-launched singleton; never installed or enabled by importing Django."""
import signal
import threading
import uuid
from django.core.management.base import BaseCommand,CommandError
from django.db import close_old_connections
from studio.services import scheduler,governor,agora_sessions
from studio.services.coordination import host_lock,ResourceBusy
from studio.models import GovernorState


class Command(BaseCommand):
    help='Run the single controllable Studio scheduler. Autonomy still needs explicit owner authorization.'
    def add_arguments(self,parser):
        parser.add_argument('--once',action='store_true',help='One bounded pass, then exit.')
        parser.add_argument('--max-operations',type=int,default=None)
        parser.add_argument('--agora-session',type=str,default=None)
    def handle(self,*args,**options):
        stopped=threading.Event();session=uuid.uuid4().hex;claimed=False
        managed=options['agora_session']
        def stop():
            return stopped.is_set() or bool(managed and agora_sessions.worker_should_stop(managed))
        old={}
        if threading.current_thread() is threading.main_thread():
            for sig in [signal.SIGINT,signal.SIGTERM]:old[sig]=signal.signal(sig,lambda *_:stopped.set())
        try:
            with host_lock('studio-scheduler',timeout=0):
                claimed=True
                scheduler.recover(session)
                governor.log('worker_started','The singleton worker process connected; this does not authorize autonomous inference.',session=session)
                count=0;previous=None
                while not stop():
                    close_old_connections()
                    op,reason=scheduler.step(session,stop)
                    if reason!=previous:
                        self.stdout.write(reason);previous=reason
                        GovernorState.objects.filter(pk=1).update(last_reason=reason)
                    count+=bool(op)
                    if options['once'] or (options['max_operations'] is not None and count>=max(1,min(100,options['max_operations']))):break
                    stopped.wait(1)
                governor.log('worker_stopped','The worker process stopped; pending work remains durable.',session=session)
        except ResourceBusy as exc:raise CommandError('Another Studio worker owns the singleton lock.') from exc
        finally:
            if managed:
                agora_sessions.finish(managed,reason='worker_exit',stop_worker=False)
            if claimed:GovernorState.objects.filter(pk=1,worker_pid=__import__('os').getpid()).update(worker_pid=None,worker_heartbeat=None)
            for sig,handler in old.items():signal.signal(sig,handler)
            close_old_connections()
