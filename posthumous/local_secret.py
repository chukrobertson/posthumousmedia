"""An owner-local Django key, excluded from source snapshots and public exports."""
import os
import secrets
from pathlib import Path


def local_secret(path):
    path=Path(path)
    try:return path.read_text().strip()
    except FileNotFoundError:pass
    path.parent.mkdir(parents=True,exist_ok=True)
    try:
        descriptor=os.open(path,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
    except FileExistsError:return path.read_text().strip()
    with os.fdopen(descriptor,'w') as handle:
        value=secrets.token_urlsafe(64);handle.write(value+'\n')
    return value
