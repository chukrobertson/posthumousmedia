"""Explicit placement bindings. Roles do not change persona identity or memory."""
import contextvars
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from urllib.parse import urlsplit

from django.conf import settings

from studio.services.coordination import ResourceBusy


@dataclass(frozen=True)
class Binding:
    name: str
    adapter: str
    url: str
    placement: str
    model: str
    digest: str = ''
    unit: str = ''
    marker: str = ''
    model_bytes: int = 0
    memory_max: int = 12000000000
    memory_high: int = 10500000000
    unit_hash: str = ''

    def record(self):
        return asdict(self)


_current = contextvars.ContextVar('studio_provider_binding', default=None)


def resolve(model, endpoint='chat'):
    from studio.services.governor import _scope
    op = _scope.get().get('operation')
    config = getattr(settings, 'CPU_AFTERCARE', None)
    if config and type(config.get('enabled',True)) is not bool:
        raise ResourceBusy('The installed aftercare placement selection is invalid.')
    # Explicit owner selection; keep the installed binding and model digest for
    # rollback and GPU verification. An unavailable selected CPU never falls back.
    cpu_selected = bool(config) and config.get('enabled',True)
    if cpu_selected and op is not None and op.kind == 'consolidate' and endpoint == 'chat':
        if config.get('unavailable'):
            raise ResourceBusy(config['unavailable'])
        if config['memory_max'] != 12000000000 or not 0 < config['memory_high'] < config['memory_max']:
            raise ResourceBusy('CPU aftercare memory controls do not match the authorized ceiling.')
        if model != config['model']:
            raise ResourceBusy('CPU aftercare requires the configured model; no provider fallback is permitted.')
        parsed = urlsplit(config['url'])
        if parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or not parsed.port or parsed.path:
            raise ResourceBusy('The owned CPU provider must use its explicit loopback endpoint.')
        if config.get('adapter', 'ollama') != 'ollama':
            raise ResourceBusy('The configured aftercare provider adapter is not implemented.')
        return Binding(name='cpu_aftercare', adapter='ollama', placement='cpu_only', **{
            key: config[key] for key in ('url', 'model', 'digest', 'unit', 'marker', 'model_bytes', 'memory_max', 'memory_high', 'unit_hash')})
    return Binding('shared_gpu', 'ollama', settings.OLLAMA_URL, 'gpu_all_layers', model,
                   config.get('digest', '') if config and config.get('model') == model else '')


def current(model=None):
    return _current.get() or resolve(model or settings.DEFAULT_MODEL)


@contextmanager
def use(binding):
    token = _current.set(binding)
    try:
        yield binding
    finally:
        _current.reset(token)

