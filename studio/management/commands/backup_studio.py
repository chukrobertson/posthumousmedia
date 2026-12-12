"""Database preservation is separate from Git. Use SQLite's online backup API."""
import hashlib
import json
import sqlite3
import tarfile
from pathlib import Path
from datetime import datetime, timezone

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = 'Make an integrity-checked SQLite backup and source/content archive, plus a checksum manifest.'

    def add_arguments(self, parser):
        parser.add_argument('--destination', type=Path)

    def handle(self, *args, **options):
        destination = options['destination'] or settings.BASE_DIR / 'backups' / datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ')
        if destination.exists():
            raise CommandError('Destination already exists; no backup will be overwritten.')
        destination = destination.resolve()
        destination.mkdir(parents=True)
        db_path = Path(settings.DATABASES['default']['NAME']).resolve()
        with sqlite3.connect(f'{db_path.as_uri()}?mode=ro', uri=True) as source, sqlite3.connect(destination/'db.sqlite3') as backup:
            source.backup(backup)
            if backup.execute('PRAGMA integrity_check').fetchone()[0] != 'ok':
                raise CommandError('Backup integrity check failed.')
            names = backup.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'studio_%'").fetchall()
            counts = {name: backup.execute('SELECT COUNT(*) FROM "'+name+'"').fetchone()[0] for name, in names}
        with tarfile.open(destination/'source-and-content.tar.gz', 'w:gz') as archive:
            for path in settings.BASE_DIR.iterdir():
                if path.name not in {'.git', '.venv', 'backups', '.agents', '.aws', '.codex', '__pycache__', 'db.sqlite3', 'db.sqlite3-wal', 'db.sqlite3-shm'} and path.resolve() != destination.resolve():
                    archive.add(path, arcname=path.name, filter=lambda item:
                        None if (settings.BASE_DIR / item.name).resolve().is_relative_to(destination) else item)
        manifest = {'created_at': datetime.now(timezone.utc).isoformat(), 'table_counts': counts,
                    'sha256': {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in destination.iterdir()}}
        (destination/'manifest.json').write_text(json.dumps(manifest, indent=2))
        self.stdout.write(str(destination))
