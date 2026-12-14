"""Explicit owner deployment: private CoW models and one constrained CPU daemon.

Run with the project's Python. Does not generate, embed, load models, modify the
shared service, or enable autonomy. Never installed or run by importing the app.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid

import requests

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from studio.services.inference_providers import Binding
from studio.services import cpu_service

SOURCE = Path(os.environ.get('POSTHUMOUS_OLLAMA_MODELS',str(Path.home()/'.ollama/models')))
DESTINATION = Path(os.environ.get('POSTHUMOUS_CPU_ROOT',str(SOURCE.parent/'posthumous-ollama-cpu')))
MODEL = 'gemma4:12b'
DIGEST = '4eb23ef187e2c5462566d6a1d3bbbc2f1346d0b4327cbb66d58fffbcc9b2b05c'


def run(args):
    result = subprocess.run(args, capture_output=True, text=True, timeout=60)
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or 'Deployment command failed.')
    return result.stdout


def main():
    config_path = PROJECT / 'ops/runtime/cpu-aftercare.json'
    upgrade = '--upgrade' in sys.argv
    enabled = True
    if config_path.exists():
        installed = json.loads(config_path.read_text())
        # Installation metadata can be retained while GPU aftercare is selected.
        enabled = installed.pop('enabled',True)
        if type(enabled) is not bool:
            raise RuntimeError('The saved aftercare placement selection is invalid.')
        binding = Binding(name='cpu_aftercare', placement='cpu_only', **installed)
        if not upgrade:
            cpu_service.start_owned(binding)
            print('Existing owned CPU provider verified; no configuration overwritten.')
            return
        state = cpu_service.unit_state(binding)
        if state.get('ActiveState') not in ('inactive','failed') or state.get('MainPID','0') != '0':
            raise RuntimeError('Stop the verified owned CPU service before upgrading its unit.')
    manifest_relative = Path('manifests/registry.ollama.ai/library/gemma4/12b')
    manifest = (SOURCE / manifest_relative).read_bytes()
    if hashlib.sha256(manifest).hexdigest() != DIGEST:
        raise RuntimeError('Shared model manifest changed; deployment stopped without rewriting it.')
    unit = Path.home()/'.config/systemd/user'/cpu_service.UNIT
    artifact = PROJECT / 'ops/runtime/posthumous-studio-ollama-cpu.service'
    marker = None
    if unit.exists():
        if not artifact.exists() or unit.read_bytes() != artifact.read_bytes():
            raise RuntimeError('An unrelated CPU unit exists; refusing to overwrite it.')
        marker = next((line.split('=',2)[-1] for line in artifact.read_text().splitlines()
                       if line.startswith('Environment=POSTHUMOUS_CPU_SERVICE_ID=')),None)
        if not marker:
            raise RuntimeError('An existing unit lacks the saved deployment identity.')
    # Reflinks must stay on the source filesystem, independently of the repo/home.
    DESTINATION.mkdir(parents=True, exist_ok=True, mode=0o700)
    DESTINATION.chmod(0o700)
    if SOURCE.stat().st_dev != DESTINATION.stat().st_dev:
        raise RuntimeError('Private model staging is not on the shared source filesystem.')
    models = DESTINATION / 'models'
    layers = [json.loads(manifest)['config'], *json.loads(manifest)['layers']]
    total = 0
    for layer in layers:
        name = layer['digest'].replace(':', '-')
        source, destination = SOURCE / 'blobs' / name, models / 'blobs' / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        if not destination.exists():
            run(['cp', '--reflink=always', '--', str(source), str(destination)])
        if source.stat().st_ino == destination.stat().st_ino or destination.stat().st_size != layer['size']:
            raise RuntimeError('Private model blob is not an independent exact-size CoW file.')
        total += layer['size']
    target = models / manifest_relative
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and target.read_bytes() != manifest:
        raise RuntimeError('Private manifest differs; refusing to overwrite it.')
    target.write_bytes(manifest)
    marker = marker or str(uuid.uuid4())
    text = f'''[Unit]
Description=Posthumous Media owned CPU aftercare (no autonomous authorization)

[Service]
Type=simple
WorkingDirectory={DESTINATION}
Environment=POSTHUMOUS_CPU_SERVICE_ID={marker}
Environment=OLLAMA_HOST=127.0.0.1:11435
Environment=OLLAMA_MODELS={models}
Environment=CUDA_VISIBLE_DEVICES=-1
Environment=ROCR_VISIBLE_DEVICES=-1
Environment=HIP_VISIBLE_DEVICES=-1
Environment=GGML_VK_VISIBLE_DEVICES=-1
Environment=OLLAMA_VULKAN=0
Environment=OLLAMA_IGPU_ENABLE=0
Environment=OLLAMA_NO_CLOUD=1
Environment=OLLAMA_NOPRUNE=1
Environment=OLLAMA_NUM_PARALLEL=1
Environment=OLLAMA_MAX_LOADED_MODELS=1
Environment=OLLAMA_MAX_QUEUE=1
Environment=OLLAMA_CONTEXT_LENGTH=32768
Environment=OLLAMA_FLASH_ATTENTION=1
Environment=OLLAMA_KV_CACHE_TYPE=q8_0
Environment=LLAMA_ARG_CACHE_RAM=0
Environment=OLLAMA_KEEP_ALIVE=5m
ExecStart=/usr/local/bin/ollama serve
Restart=no
KillMode=control-group
TimeoutStopSec=15
OOMPolicy=stop
MemoryAccounting=yes
MemoryHigh=10500000000
MemoryMax=12000000000
MemorySwapMax=0
MemoryZSwapMax=0
NoNewPrivileges=yes
UMask=0077
'''
    # Keep a reviewable copy in the repository; no [Install] or boot enablement.
    if unit.exists() and unit.read_text() != text and not upgrade:
        raise RuntimeError('The existing unit differs from this deployment; no overwrite performed.')
    artifact.parent.mkdir(parents=True, exist_ok=True)
    artifact.write_text(text)
    run(['systemd-analyze', '--user', 'verify', str(artifact)])
    unit.parent.mkdir(parents=True, exist_ok=True)
    if not unit.exists() or upgrade:unit.write_text(text)
    config = {'adapter':'ollama', 'url':'http://127.0.0.1:11435', 'model':MODEL, 'digest':DIGEST,
              'unit':cpu_service.UNIT, 'marker':marker, 'model_bytes':total,
              'memory_max':12000000000, 'memory_high':10500000000,
              'unit_hash':hashlib.sha256(text.encode()).hexdigest()}
    binding = Binding(name='cpu_aftercare', placement='cpu_only', **config)
    try:
        run(['systemctl', '--user', 'daemon-reload'])
        cpu_service.start_owned(binding)
        for _ in range(30):
            try:
                response = requests.get(binding.url + '/api/version', timeout=1)
                response.raise_for_status()
                cpu_service.snapshot(binding)
                break
            except (requests.RequestException, RuntimeError):
                time.sleep(.5)
        else:
            raise RuntimeError('Owned CPU provider did not become ready.')
        # Publish application routing only after service/limits are verified.
        temporary = config_path.with_suffix('.tmp')
        temporary.write_text(json.dumps({**config,'enabled':enabled}, indent=2) + '\n')
        temporary.chmod(0o600)
        temporary.replace(config_path)
    except BaseException:
        run(['systemctl', '--user', 'stop', cpu_service.UNIT])
        raise
    if (SOURCE / manifest_relative).read_bytes() != manifest:
        raise RuntimeError('Shared source manifest changed during staging; inspect before proceeding.')
    print('Owned CPU service installed and verified. Models remain unloaded; autonomy remains paused.')


if __name__ == '__main__':
    main()
