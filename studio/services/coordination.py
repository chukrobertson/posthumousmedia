"""Host-local, cross-process inference coordination; no daemon or DB transaction."""
import contextlib
import fcntl
import hashlib
import tempfile
import time
from pathlib import Path

from django.conf import settings


class ResourceBusy(RuntimeError):
    pass


@contextlib.contextmanager
def host_lock(name, timeout=30, cancelled=None):
    digest = hashlib.sha256(str(settings.BASE_DIR).encode()).hexdigest()[:20]
    path = Path(tempfile.gettempdir()) / f'posthumous-{digest}-{name}.lock'
    with path.open('a') as handle:
        deadline = time.monotonic() + timeout
        while True:
            if cancelled:
                cancelled()
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ResourceBusy('Local inference is busy; retry this recorded operation later.')
                time.sleep(0.1)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)
