from django.core.management.base import BaseCommand, CommandError
from studio.models import MemoryOperation, Persona
from studio.services import memory_engine,agora


class Command(BaseCommand):
    help = 'Inspect, queue, defer, resume or run bounded durable memory work. No resident worker.'

    def add_arguments(self, parser):
        parser.add_argument('action', choices=['list','run','recover','retry','resume','defer','cancel','batch'])
        parser.add_argument('--id', type=int)
        parser.add_argument('--persona', help='Persona slug for a new bounded backlog batch.')
        parser.add_argument('--limit', type=int, default=4)

    def handle(self, *args, **options):
        action = options['action']
        if action == 'batch':
            if not options['persona']:
                raise CommandError('--persona is required for batch.')
            try:
                op = memory_engine.queue_pending(Persona.objects.get(slug=options['persona']), options['limit'])
                self.stdout.write(f'Queued {op.pk}' if op else 'No unprocessed encounters.')
                return
            except (Persona.DoesNotExist,ValueError,RuntimeError) as exc:
                raise CommandError(str(exc)) from exc
        qs = MemoryOperation.objects.all()
        if options['id']:
            qs = qs.filter(pk=options['id'])
        elif action == 'run':
            qs = memory_engine.runnable_operations().filter(parameters__configuration__profile='unified',parameters__scheduling='on_demand')
        elif action != 'list':
            raise CommandError('--id is required for this action.')
        handled = 0
        while handled < max(1,min(32,options['limit'])):
            # Refresh eligibility after each publication; no persona can jump its queue.
            op = qs.order_by('id').first() if action == 'run' else qs.order_by('id')[handled:handled+1].first()
            if not op:
                break
            try:
                if action == 'run':
                    memory_engine.use_current_model(op)
                    if op.kind=='agora':agora.process(op,human=True)
                    else:memory_engine.process_operation(op,human=True)
                elif action == 'recover':memory_engine.recover(op)
                elif action in {'retry','resume'}:
                    if op.kind=='agora':agora.resume(op)
                    else:memory_engine.retry(op)
                elif action == 'defer':memory_engine.defer(op)
                elif action == 'cancel':memory_engine.cancel(op)
                op.refresh_from_db()
                self.stdout.write(f'{op.pk}: {op.persona.name} {op.kind} [{op.status}] {op.error}')
                handled += 1
                if options['id'] or (action=='run' and op.status=='queued'):
                    break
            except Exception as exc:
                raise CommandError(str(exc)) from exc
