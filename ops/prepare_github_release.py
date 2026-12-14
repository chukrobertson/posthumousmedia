"""Build a source-only release without copying this workspace's Git history/data."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

PROJECT=Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:sys.path.insert(0,str(PROJECT))
from studio.services import publication_safety
ROOT_FILES={'.gitignore','.env.example','README.md','requirements.txt','manage.py','quick-start.sh','open-studio.sh'}
OPS={'open_studio.py','install_desktop.py','install_cpu_aftercare.py','prepare_github_release.py','pre_push_safety.py'}
GUIDES={'PUBLICATION.md','ARCHITECTURE.md','OPERATIONS.md'}
ALLOWED_SUFFIXES={'.py','.html','.css','.js','.svg','.json','.xml','.yml','.yaml','.md'}
SECRET_PATTERNS=[re.compile(r'gh[pousr]_[A-Za-z0-9]{30,}'),re.compile(r'github_pat_[A-Za-z0-9_]{30,}'),
                 re.compile(r'-----BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY-----')]


def allowed(path):
    parts=Path(path).parts
    if any(p in {'__pycache__','.git','.venv','runtime','sessions'} for p in parts):return False
    if path in ROOT_FILES:return True
    if parts[0] in {'studio','posthumous','tests','pages'}:
        return Path(path).suffix in ALLOWED_SUFFIXES
    if parts[:2]==('.github','workflows'):return Path(path).suffix in {'.yml','.yaml'}
    if parts[0]=='ops':return len(parts)==2 and parts[1] in OPS
    if parts[0]=='docs':return len(parts)==2 and parts[1] in GUIDES
    return False


def source_files():
    for root in ['studio','posthumous','tests','pages','.github','ops','docs']:
        directory=PROJECT/root
        if directory.exists():
            for path in directory.rglob('*'):
                if path.is_file() and allowed(path.relative_to(PROJECT).as_posix()):yield path
    for name in sorted(ROOT_FILES):
        if (PROJECT/name).is_file():yield PROJECT/name


def audit(paths):
    checks=[]
    for path in paths:
        if path.is_symlink():raise ValueError('Release sources must not be symlinks: '+str(path))
        text=path.read_text()
        if any(pattern.search(text) for pattern in SECRET_PATTERNS):raise ValueError('A credential pattern needs review: '+str(path))
        try:publication_safety.require_safe(text,strict=False,root=PROJECT)
        except publication_safety.UnsafePublication as exc:raise ValueError(str(exc)+' Source file: '+str(path.relative_to(PROJECT))) from None
        checks.append({'path':path.relative_to(PROJECT).as_posix(),'bytes':path.stat().st_size,
            'sha256':hashlib.sha256(path.read_bytes()).hexdigest()})
    return checks


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--destination',type=Path)
    parser.add_argument('--audit-only',action='store_true')
    options=parser.parse_args();paths=sorted(set(source_files()))
    manifest={'files':audit(paths),'scope':'Source, synthetic tests, static reader and public operation guides only. No original Git history, database, records, corpus, content folder, experiments, logs or runtime config.'}
    if options.audit_only:
        if (PROJECT/'.git').exists():
            tracked=subprocess.run(['git','ls-files','-z'],cwd=PROJECT,capture_output=True,check=True).stdout.decode().split('\0')
            rejected=[name for name in tracked if name and not allowed(name)]
            if rejected:raise SystemExit('Tracked files outside the public source allowlist: '+', '.join(rejected[:12]))
        print(json.dumps({'files_checked':len(paths),'passed':True}));return
    if not options.destination:parser.error('--destination is required unless --audit-only is used')
    destination=options.destination.resolve()
    if destination.exists():raise SystemExit('Choose a fresh destination; no release will be overwritten.')
    destination.mkdir(parents=True)
    for path in paths:
        target=destination/path.relative_to(PROJECT);target.parent.mkdir(parents=True,exist_ok=True)
        shutil.copy2(path,target)
    # Keep the manifest outside the publishable tree. It documents the exact file set.
    (destination.parent/(destination.name+'-manifest.json')).write_text(json.dumps(manifest,indent=2)+'\n')
    print(json.dumps({'destination':str(destination),'files':len(paths),'bytes':sum(x['bytes'] for x in manifest['files'])},indent=2))


if __name__=='__main__':main()
