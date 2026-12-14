"""Local source-push gate. Inspect outgoing committed objects, never print values."""
import subprocess
import sys
from pathlib import Path

PROJECT=Path(__file__).resolve().parents[1]
if str(PROJECT) not in sys.path:sys.path.insert(0,str(PROJECT))
from ops.prepare_github_release import allowed
from studio.services import publication_safety as safety


def check_update(repo,local_sha,remote_sha,remote_ref):
    if not local_sha.strip('0'):return
    args=['git','rev-list','--objects',local_sha]
    if remote_sha.strip('0'):args.append('^'+remote_sha)
    entries=subprocess.run(args,cwd=repo,capture_output=True,text=True,check=True).stdout.splitlines()
    known=safety.known_secrets(repo)
    with subprocess.Popen(['git','cat-file','--batch'],cwd=repo,stdin=subprocess.PIPE,stdout=subprocess.PIPE) as reader:
        try:
            for entry in entries:
                sha,_,path=entry.partition(' ')
                reader.stdin.write((sha+'\n').encode());reader.stdin.flush()
                header=reader.stdout.readline().decode().split()
                body=reader.stdout.read(int(header[2]));reader.stdout.read(1)
                if header[1] not in ['blob','commit']:continue
                if path and not allowed(path):raise ValueError('Outgoing commits contain a file outside the public source allowlist. Push blocked.')
                safety.require_safe(body,strict=False,known_values=known)
        finally:
            reader.stdin.close();reader.wait()


def main():
    try:
        repo=Path(subprocess.run(['git','rev-parse','--show-toplevel'],capture_output=True,text=True,check=True).stdout.strip())
        # Review tracked files as well as outgoing history. No live scanning API.
        subprocess.run([sys.executable,str(PROJECT/'ops/prepare_github_release.py'),'--audit-only'],cwd=repo,check=True,stdout=subprocess.DEVNULL)
        for line in sys.stdin:
            _local_ref,local_sha,remote_ref,remote_sha=line.split()
            check_update(repo,local_sha,remote_sha,remote_ref)
    except (ValueError,OSError,subprocess.SubprocessError) as exc:
        # Exceptions contain rule names or fixed diagnostics, never object text.
        print('Public-source push blocked by local publication safety check: '+str(exc),file=sys.stderr)
        return 1
    return 0


if __name__=='__main__':raise SystemExit(main())
