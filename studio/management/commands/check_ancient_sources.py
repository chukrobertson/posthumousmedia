from django.core.management.base import BaseCommand

from studio.services import ancient_library


class Command(BaseCommand):
    help = (
        'Check active Ancient Text Library source manifests and changelogs. '
        'This never auto-approves or overwrites an edition.'
    )

    def handle(self, *args, **options):
        changed = 0
        failed = 0
        for source, did_change, error in ancient_library.check_all_sources():
            if error:
                failed += 1
                self.stderr.write(self.style.ERROR(f'! {source.name}: {error}'))
            elif did_change:
                changed += 1
                self.stdout.write(self.style.WARNING(f'Δ {source.name}: update surface changed'))
            else:
                self.stdout.write(f'= {source.name}: no detected change')
        self.stdout.write(
            self.style.SUCCESS(
                f'Done. {changed} changed source(s); {failed} check(s) failed. '
                'Review changed projects before adding a new edition.'
            )
        )
