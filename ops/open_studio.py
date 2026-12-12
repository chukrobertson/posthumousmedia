"""Open the existing local Studio, reusing its web service on repeated launches.

This launcher never starts a community worker, authorizes inference, seeds data,
or starts/stops Ollama. All Studio features use the existing project database.
"""
import argparse
import fcntl
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser

PROJECT = Path(__file__).resolve().parents[1]

def healthy(url):
    try:
        with urllib.request.urlopen(url + '/studio/health/', timeout=2) as response:
            return json.load(response).get('application') == 'posthumous-media-studio'
    except (OSError, ValueError, urllib.error.URLError):
        return False

def launch(*, port=8000, browser=True):
    url = f'http://127.0.0.1:{port}'
    runtime = PROJECT / 'ops/runtime'
    runtime.mkdir(exist_ok=True)
    with (runtime / 'web-launch.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not healthy(url):
            with socket.socket() as probe:
                if probe.connect_ex(('127.0.0.1', port)) == 0:
                    raise RuntimeError(f'Port {port} is occupied by a service that is not this Studio. Use POSTHUMOUS_PORT to choose another port.')
            python = PROJECT / '.venv/bin/python'
            if not python.exists():
                raise RuntimeError('Run ./quick-start.sh once to set up the Studio, then use this launcher.')
            check = subprocess.run([str(python), 'manage.py', 'migrate', '--check'], cwd=PROJECT, capture_output=True, text=True)
            if check.returncode:
                raise RuntimeError('The database needs setup or a migration. Run ./quick-start.sh in a terminal first. No records were changed by the launcher.')
            # After a reboot transient timers may be gone. Retire only expired
            # saved windows before opening the app; this never authorizes work.
            expired = subprocess.run([str(python), 'manage.py', 'agora_session', 'reap'], cwd=PROJECT, capture_output=True, text=True)
            if expired.returncode:
                raise RuntimeError('Could not verify expired Agora windows; no session was started. '+expired.stderr.strip())
            command = [str(python), 'manage.py', 'runserver', '--noreload', f'127.0.0.1:{port}']
            unit = f'posthumous-studio-web-{port}'
            if shutil.which('systemd-run') and subprocess.run(['systemctl', '--user', 'show-environment'], capture_output=True).returncode == 0:
                result = subprocess.run(['systemd-run', '--user', '--unit=' + unit,
                    '--description=Posthumous Media Studio web interface', '--working-directory=' + str(PROJECT),
                    '--property=Restart=on-failure', '--property=RestartSec=3', *command], capture_output=True, text=True)
                if result.returncode:
                    raise RuntimeError(result.stderr.strip() + f'\nInspect: journalctl --user -u {unit}')
            else:
                with (runtime / 'web.log').open('a') as output:
                    subprocess.Popen(command, cwd=PROJECT, stdin=subprocess.DEVNULL, stdout=output,
                        stderr=subprocess.STDOUT, start_new_session=True)
            for _ in range(60):
                if healthy(url):
                    break
                time.sleep(.25)
            else:
                raise RuntimeError(f'The web interface did not become ready. Inspect journalctl --user -u {unit} or ops/runtime/web.log.')
    destination = url + '/agora/live/'
    # Publication is a separately saved owner authorization, never inference.
    # Merely cloning/opening a Studio with no enabled preference starts nothing.
    try:
        preference=json.loads((runtime/'publication.json').read_text())
        if preference.get('enabled') is True:
            subprocess.run([str(PROJECT/'.venv/bin/python'),str(PROJECT/'manage.py'),
                'public_feed','--start-if-enabled'],cwd=PROJECT,capture_output=True,timeout=8,check=False)
    except (OSError,ValueError,subprocess.TimeoutExpired):pass
    print('Studio ready: ' + destination, flush=True)
    if browser:
        webbrowser.open(destination, new=2)
    return destination

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--no-browser', action='store_true', help='Start/reuse the interface and print its address.')
    args = parser.parse_args()
    try:
        port = int(os.environ.get('POSTHUMOUS_PORT', '8000'))
        if not 1024 <= port <= 65535:
            raise ValueError('POSTHUMOUS_PORT must be between 1024 and 65535.')
        launch(port=port, browser=not args.no_browser)
    except (OSError, ValueError, RuntimeError) as exc:
        print('Could not open Posthumous Media: ' + str(exc), file=sys.stderr)
        if not args.no_browser and shutil.which('zenity'):
            subprocess.run(['zenity', '--error', '--title=Posthumous Media', '--text=' + str(exc)])
        return 1
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
