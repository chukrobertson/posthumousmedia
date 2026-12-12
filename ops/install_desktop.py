"""Install this project's local web launcher in the Linux menu and on the desktop."""
import os
from pathlib import Path
import shutil
import subprocess

PROJECT = Path(__file__).resolve().parents[1]
def quote(value):
    return '"' + str(value).replace('\\','\\\\').replace('"','\\"').replace('`','\\`').replace('$','\\$').replace('%','%%') + '"'

content = f'''[Desktop Entry]
Type=Application
Name=Posthumous Media
Comment=Open the live Agora, seances and media studio
Exec={quote(shutil.which('python3') or '/usr/bin/python3')} {quote(PROJECT / 'ops/open_studio.py')}
Path={PROJECT}
Icon={PROJECT / 'studio/static/studio/icon.svg'}
Terminal=false
StartupNotify=false
Categories=AudioVideo;
'''
applications = Path(os.environ.get('XDG_DATA_HOME', str(Path.home()/'.local/share'))) / 'applications'
applications.mkdir(parents=True, exist_ok=True)
locations = [applications / 'posthumous-media-studio.desktop']
if shutil.which('xdg-user-dir'):
    result = subprocess.run(['xdg-user-dir', 'DESKTOP'], capture_output=True, text=True, check=True)
    desktop = Path(result.stdout.strip())
else:
    desktop = Path.home() / 'Desktop'
if desktop != Path.home() and desktop.is_dir():
    locations.append(desktop / 'Posthumous Media.desktop')
for path in locations:
    if path.exists() and str(PROJECT / 'ops/open_studio.py') not in path.read_text():
        raise SystemExit(f'Refusing to replace an unrelated shortcut: {path}')
    path.write_text(content)
    path.chmod(0o755)
    if shutil.which('desktop-file-validate'):
        subprocess.run(['desktop-file-validate', str(path)], check=True)
    if path.parent == desktop and shutil.which('gio'):
        subprocess.run(['gio', 'set', str(path), 'metadata::trusted', 'true'], check=False)
    print(path)
if shutil.which('update-desktop-database'):
    subprocess.run(['update-desktop-database', str(applications)], check=True)
