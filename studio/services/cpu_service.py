"""The Studio-owned CPU daemon only. Never control the shared Ollama service."""
import hashlib
import os
from pathlib import Path
import subprocess
import time

import requests
from django.conf import settings
from studio.services.coordination import ResourceBusy

UNIT = 'posthumous-studio-ollama-cpu.service'
CGROUP = Path('/sys/fs/cgroup')
_cache = {}


def _page_limit(actual, requested):
    # Kernel memory limits round down to whole pages; never accept an increase.
    return requested - os.sysconf('SC_PAGE_SIZE') < actual <= requested


def systemctl(*args):
    result = subprocess.run(['systemctl', '--user', *args], capture_output=True, text=True, timeout=15)
    if result.returncode:
        raise ResourceBusy('Owned CPU service control failed: ' + result.stderr.strip()[:300])
    return result.stdout


def unit_state(binding):
    if binding.unit != UNIT:
        raise ResourceBusy('Refusing to control an unrecognized CPU service.')
    raw = systemctl('show', UNIT, '--property=ActiveState,MainPID,InvocationID,ControlGroup,MemoryMax,MemoryHigh,MemorySwapMax,MemoryZSwapMax,KillMode,OOMPolicy,FragmentPath')
    state = dict(line.split('=', 1) for line in raw.splitlines() if '=' in line)
    if not binding.unit_hash or hashlib.sha256(Path(state.get('FragmentPath', '')).read_bytes()).hexdigest() != binding.unit_hash:
        raise ResourceBusy('Owned CPU unit file does not match the installed binding.')
    return state


def _number(path):
    value = path.read_text().strip()
    if not value.isdecimal():
        raise ResourceBusy('Owned CPU resource control is unavailable or unlimited: ' + path.name)
    return int(value)


def _environment(pid):
    return dict(value.split('=', 1) for value in Path(f'/proc/{pid}/environ').read_bytes().decode().split('\0') if '=' in value)


def snapshot(binding, *, cached=False):
    stamp = time.monotonic()
    key = (binding.marker, binding.url)
    if cached and key in _cache and stamp - _cache[key][0] < .75:
        return _cache[key][1]
    try:
        state = unit_state(binding)
        if state.get('ActiveState') != 'active' or int(state.get('MainPID', '0')) <= 0:
            raise ResourceBusy('The owned CPU service is not active.')
        if (not _page_limit(int(state.get('MemoryMax', '0')), binding.memory_max) or
                not _page_limit(int(state.get('MemoryHigh', '0')), binding.memory_high) or
                state.get('MemorySwapMax') != '0' or state.get('MemoryZSwapMax') != '0' or
                state.get('KillMode') != 'control-group' or state.get('OOMPolicy') != 'stop'):
            raise ResourceBusy('Owned CPU service resource enforcement does not match its binding.')
        relative = state.get('ControlGroup', '')
        if not relative.endswith('/' + UNIT) or '..' in relative.split('/'):
            raise ResourceBusy('Owned CPU cgroup identity could not be verified.')
        group = CGROUP / relative.lstrip('/')
        pid = int(state['MainPID'])
        env = _environment(pid)
        if (env.get('POSTHUMOUS_CPU_SERVICE_ID') != binding.marker or
                env.get('CUDA_VISIBLE_DEVICES') != '-1' or env.get('OLLAMA_VULKAN') != '0' or
                env.get('OLLAMA_IGPU_ENABLE') != '0' or env.get('OLLAMA_NO_CLOUD') != '1' or
                env.get('LLAMA_ARG_CACHE_RAM') != '0' or
                env.get('OLLAMA_HOST') != binding.url.removeprefix('http://') or
                env.get('OLLAMA_NUM_PARALLEL') != '1' or env.get('OLLAMA_MAX_LOADED_MODELS') != '1'):
            raise ResourceBusy('Owned CPU daemon placement/identity settings could not be verified.')
        if Path(f'/proc/{pid}/exe').resolve() != Path('/usr/local/bin/ollama'):
            raise ResourceBusy('Owned CPU daemon executable does not match the installed Ollama.')
        processes = [int(p) for p in (group / 'cgroup.procs').read_text().split()]
        if pid not in processes:
            raise ResourceBusy('Owned CPU daemon is outside its resource cgroup.')
        if (not _page_limit(_number(group / 'memory.max'), binding.memory_max) or
                not _page_limit(_number(group / 'memory.high'), binding.memory_high) or
                _number(group / 'memory.swap.max') != 0 or _number(group / 'memory.zswap.max') != 0):
            raise ResourceBusy('Owned CPU cgroup memory/swap enforcement is not effective.')
        events = dict(line.split() for line in (group / 'memory.events').read_text().splitlines())
        memory_stat = dict(line.split() for line in (group / 'memory.stat').read_text().splitlines())
        pressure = {}
        for line in (group / 'memory.pressure').read_text().splitlines():
            pieces = line.split()
            pressure[pieces[0]] = float(dict(p.split('=') for p in pieces[1:])['avg10'])
        pss = 0
        for process in processes:
            try:
                rollup = Path(f'/proc/{process}/smaps_rollup').read_text()
            except FileNotFoundError:
                continue
            pss += sum(int(line.split()[1]) * 1024 for line in rollup.splitlines() if line.startswith('Pss:'))
        result = {'unit': UNIT, 'invocation_id': state['InvocationID'], 'pid': pid,
                  'cgroup': relative, 'memory_current': _number(group / 'memory.current'),
                  'memory_peak': _number(group / 'memory.peak'),
                  'swap_current': _number(group / 'memory.swap.current'),
                  'process_pss_bytes': pss,
                  'reclaimable_file_bytes': max(0, int(memory_stat.get('inactive_file', 0)) - int(memory_stat.get('file_dirty', 0))),
                  'memory_events': {k: int(v) for k, v in events.items()}, 'pressure': pressure,
                  'cpu_stat': dict(line.split() for line in (group / 'cpu.stat').read_text().splitlines())}
        _cache[key] = (stamp, result)
        return result
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as exc:
        raise ResourceBusy('Owned CPU service evidence is unavailable: ' + str(exc)[:250]) from exc


def resident(binding, context):
    response = requests.get(binding.url + '/api/ps', timeout=2)
    response.raise_for_status()
    for item in response.json().get('models', []):
        if item.get('name') == binding.model:
            if item.get('digest') != binding.digest or item.get('size_vram') != 0:
                raise ResourceBusy('CPU residency changed; model/placement must be verified before admission.')
            return item.get('context_length', 0) >= context
    return False


def admission(binding, telemetry, cfg, *, active=False, context=None):
    state = unit_state(binding)
    if not active and state.get('ActiveState') in ('inactive', 'failed') and state.get('MainPID', '0') == '0':
        measured = {'memory_current': 0, 'swap_current': 0, 'pressure': {}, 'inactive': True}
    else:
        measured = snapshot(binding, cached=active)
    if measured['swap_current']:
        raise ResourceBusy('Owned CPU service has swap usage; admission is deferred.')
    # Cold loading legitimately reclaims clean input pages. Keep admission
    # strict; during a bounded request stop on sustained pressure rather than
    # treating a few milliseconds of normal reclaim as memory exhaustion.
    some_limit, full_limit = (10, 5) if active else (1, .1)
    if measured['pressure'].get('some', 0) >= some_limit or measured['pressure'].get('full', 0) >= full_limit:
        raise ResourceBusy('Owned CPU memory pressure requires deferral/recovery.')
    working = max(measured['memory_current'] - measured.get('reclaimable_file_bytes', 0),
                  measured.get('process_pss_bytes', 0))
    if active and max(measured['memory_current'], measured.get('process_pss_bytes', 0)) >= binding.memory_max - 500000000:
        raise ResourceBusy('Owned CPU hard-limit safety reserve reached.')
    if not active and working >= binding.memory_high:
        raise ResourceBusy('Owned CPU soft memory ceiling reached.')
    if not active:
        context = context or settings.OLLAMA_NUM_CTX
        if context > 32768:
            raise ResourceBusy('CPU context exceeds the validated memory plan; it was not reduced or rerouted.')
        warm = not measured.get('inactive') and resident(binding, context)
        # An already allocated context needs less incremental space. Account
        # clean inactive file pages as reclaimable, not as live model buffers.
        forecast = working + 250000000 if warm else max(working, binding.model_bytes + 2200000000) + 500000000
        if forecast >= binding.memory_high:
            raise ResourceBusy('The unchanged aftercare settings cannot fit the CPU admission reserve.')
        total = telemetry.get('ram_total_mb', 0) * 1024 * 1024
        if not total or telemetry.get('ram_percent') is None:
            raise ResourceBusy('Host RAM forecasting telemetry is unavailable.')
        increment = max(0, forecast - working)
        if total * telemetry['ram_percent'] / 100 + increment > total * cfg.max_ram_percent / 100:
            raise ResourceBusy('Loading CPU aftercare would exceed the existing host RAM protection.')
        measured = {**measured, 'forecast_bytes': forecast, 'working_bytes': working, 'resident_context': warm}
    return measured


def placement(binding):
    measured = snapshot(binding)
    response = requests.get(binding.url + '/api/ps', timeout=2)
    response.raise_for_status()
    rows = [r for r in response.json().get('models', []) if r.get('name') == binding.model]
    if not rows or rows[0].get('digest') != binding.digest or rows[0].get('size', 0) <= 0 or rows[0].get('size_vram') != 0:
        raise ResourceBusy('CPU model digest/residency does not match the explicit CPU binding.')
    group = CGROUP / measured['cgroup'].lstrip('/')
    runners = []
    for value in (group / 'cgroup.procs').read_text().split():
        pid = int(value)
        if pid == measured['pid']:
            continue
        command = Path(f'/proc/{pid}/cmdline').read_bytes().decode().split('\0')
        if not command or 'llama-server' not in command[0]:
            continue
        env = _environment(pid)
        if env.get('CUDA_VISIBLE_DEVICES') != '-1':
            raise ResourceBusy('CPU runner did not inherit device exclusion.')
        offload = next((flag for flag in ('-ngl','--n-gpu-layers') if flag in command), None)
        if not offload or command[command.index(offload) + 1] != '0':
            raise ResourceBusy('CPU runner zero-layer offload was not verified.')
        for descriptor in Path(f'/proc/{pid}/fd').iterdir():
            try:
                target = os.readlink(descriptor)
            except FileNotFoundError:
                continue
            if target.startswith(('/dev/nvidia', '/dev/dri/', '/dev/kfd')):
                raise ResourceBusy('Owned CPU runner has an open GPU device.')
        runners.append(pid)
    if not runners:
        raise ResourceBusy('The owned CPU model runner was not observed.')
    return {'model': binding.model, 'digest': binding.digest, 'size_bytes': rows[0]['size'],
            'vram_bytes': 0, 'runner_pids': runners, 'service': measured,
            'evidence': 'Explicit zero-offload request, excluded devices, owned constrained runner, matching digest and zero VRAM.'}


def stop_owned(binding, expected=None):
    """Stop only this verified owned invocation; never a successor or shared model."""
    state = unit_state(binding)
    if state.get('ActiveState') in ('inactive', 'failed') and state.get('MainPID', '0') == '0':
        _require_empty_group(state, expected)
        return {'verified': True, 'state': state.get('ActiveState')}
    measured = snapshot(binding)
    if expected and measured['invocation_id'] != expected.get('invocation_id'):
        raise ResourceBusy('CPU service invocation changed; refusing to stop a successor.')
    systemctl('stop', UNIT)
    _cache.clear()
    state = unit_state(binding)
    if state.get('ActiveState') not in ('inactive', 'failed') or state.get('MainPID', '0') != '0':
        raise ResourceBusy('Owned CPU request completion remains unverified.')
    group = CGROUP / measured['cgroup'].lstrip('/')
    if group.exists() and (group / 'cgroup.procs').read_text().strip():
        raise ResourceBusy('Owned CPU cgroup still contains processes.')
    return {'verified': True, 'stopped_invocation': measured['invocation_id'], 'before_stop': measured}


def _require_empty_group(state, expected=None):
    relative = (expected or {}).get('cgroup') or state.get('ControlGroup')
    if not relative:
        return  # systemd released this inactive unit's cgroup.
    if not relative.endswith('/' + UNIT) or '..' in relative.split('/'):
        raise ResourceBusy('CPU completion cgroup identity is unavailable.')
    group = CGROUP / relative.lstrip('/')
    if group.exists() and (group / 'cgroup.procs').read_text().strip():
        raise ResourceBusy('Owned CPU cgroup still contains processes.')


def start_owned(binding):
    state = unit_state(binding)
    if state.get('ActiveState') in ('inactive', 'failed'):
        # The unit is installed by the explicit owner deployment, never on import.
        systemctl('start', UNIT)
        _cache.clear()
    # systemd can report the forked MainPID before exec/credential setup settles.
    # Keep verification fail-closed, but allow that short startup transition.
    deadline = time.monotonic() + 5
    while True:
        try:
            return snapshot(binding)
        except ResourceBusy:
            if time.monotonic() >= deadline:
                raise
            time.sleep(.1)


def recovery_reason():
    from studio.models import InferenceRequest
    from studio.services.inference_providers import Binding
    for ticket in InferenceRequest.objects.filter(transport__cpu_recovery_required=True):
        try:
            binding = Binding(**ticket.transport['provider_binding'])
            state = unit_state(binding)
            if state.get('ActiveState') not in ('inactive', 'failed') or state.get('MainPID', '0') != '0':
                return 'Owned CPU completion is not yet verified.'
            _require_empty_group(state, ticket.transport.get('cpu_service_before'))
            ticket.transport = {**ticket.transport, 'cpu_recovery_required': False,
                                'cpu_recovery': {'verified': True, 'state': state.get('ActiveState')}}
            ticket.save(update_fields=['transport'])
        except (ResourceBusy, OSError, KeyError, TypeError):
            return 'Owned CPU recovery evidence is unavailable.'
    return ''
