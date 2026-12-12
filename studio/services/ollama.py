"""Thin client for the local Ollama HTTP API."""
import json
from functools import wraps

from studio.services.coordination import host_lock
from studio.services.ollama_transport import stream_events, TransportError
from studio.services import inference_providers as providers

import requests
from django.conf import settings


class OllamaError(Exception):
    pass


class EmptyOutputError(OllamaError):
    pass


class OutputBudgetError(OllamaError):
    pass


def _url(path):
    binding = providers._current.get()
    return f"{binding.url if binding else settings.OLLAMA_URL}{path}"


def is_running(timeout=2):
    try:
        requests.get(_url('/api/tags'), timeout=timeout)
        return True
    except requests.RequestException:
        return False


def list_models():
    resp = requests.get(_url('/api/tags'), timeout=10)
    resp.raise_for_status()
    models = [m['name'] for m in resp.json().get('models', [])]
    return sorted(models)


def _options(options=None):
    """Merge caller options with a sane context window and generous output cap."""
    merged = {
        'num_ctx': settings.OLLAMA_NUM_CTX,
        'num_predict': settings.GENERATION_MAX_TOKENS,
    }
    if options:
        merged.update(options)
    binding = providers.current()
    merged['num_gpu'] = 0 if binding.placement == 'cpu_only' else settings.OLLAMA_GPU_LAYERS
    if binding.placement == 'cpu_only':
        merged['num_thread'] = 4
    return merged


def _gpu_placement(model):
    """Confirm GPU residency, without claiming exclusive active ownership."""
    try:
        response=requests.get(_url('/api/ps'),timeout=2)
        response.raise_for_status()
        names={model,model+':latest' if ':' not in model else model}
        candidates=[m for m in response.json().get('models',[]) if m.get('name') in names or m.get('model') in names]
        for item in candidates:
            size=item.get('size',0);vram=item.get('size_vram',0)
            expected = providers.current(model).digest
            if expected and item.get('digest') != expected:
                raise OllamaError('GPU model digest does not match the aftercare model binding.')
            if size>0 and vram>0:
                return {'model':item.get('name',model),'size_bytes':size,'vram_bytes':vram,
                    'digest':item.get('digest'),
                    'evidence':'Ollama residency after an explicit all-layer GPU request; not active-client ownership.'}
    except (requests.RequestException,ValueError,TypeError) as exc:
        raise OllamaError('Project GPU placement could not be verified: '+str(exc)) from exc
    raise OllamaError('Project requires GPU inference; GPU residency was not observed for '+model+'. No CPU-only result was accepted.')


def _coordinated(function):
    @wraps(function)
    def call(*args, **kwargs):
        from studio.services import governor
        model=kwargs.get('model') or (args[1] if len(args)>1 else None) or settings.EMBED_MODEL
        stats=kwargs.get('stats')
        if stats is None:stats={};kwargs['stats']=stats
        binding = providers.resolve(model, 'embed')
        stats['provider_binding'] = binding.record()
        with providers.use(binding), governor.inference(model,'embed',cancelled=kwargs.get('cancelled'),stats=stats) as checkpoint:
            if checkpoint:checkpoint()
            kwargs['cancelled']=checkpoint
            return function(*args,**kwargs)
    return call


def _coordinated_stream(function):
    @wraps(function)
    def stream(*args, **kwargs):
        from studio.services import governor
        model=kwargs.get('model') or (args[1] if len(args)>1 else None) or settings.DEFAULT_MODEL
        stats=kwargs.get('stats')
        if stats is None:stats={};kwargs['stats']=stats
        binding = providers.resolve(model, 'chat')
        stats['provider_binding'] = binding.record()
        stats['requested_context'] = (kwargs.get('options') or {}).get('num_ctx',settings.OLLAMA_NUM_CTX)
        with providers.use(binding), governor.inference(model,'chat',cancelled=kwargs.get('cancelled'),stats=stats) as checkpoint:
            if checkpoint:checkpoint()
            if binding.placement == 'cpu_only':
                from studio.services import cpu_service
                stats['cpu_service_before'] = cpu_service.start_owned(binding)
                governor.record_transport(stats)
                if checkpoint:checkpoint()
            kwargs['cancelled']=checkpoint
            yield from function(*args,**kwargs)
    return stream


def chat(messages, model=None, options=None, timeout=900, stats=None, think=None, cancelled=None, idle_timeout=None, total_timeout=None, tools=None, response_format=None):
    """One interruptible governed streaming transport for both public chat APIs."""
    return ''.join(chat_stream(messages,model=model,options=options,stats=stats,think=think,
        cancelled=cancelled,idle_timeout=idle_timeout,total_timeout=total_timeout or timeout,
        tools=tools,response_format=response_format))


def _accumulate_tools(accumulated, calls):
    for call in calls:
        if not isinstance(call, dict) or not isinstance(call.get('function'), dict):
            raise OllamaError('Malformed native tool call.')
        fallback = max(accumulated) if accumulated and not call['function'].get('name') else len(accumulated)
        index = call.get('index', call['function'].get('index', fallback))
        if not isinstance(index, int) or index < 0 or index > 15:
            raise OllamaError('Native tool call index exceeds the bounded call limit.')
        current = accumulated.setdefault(index, {'function': {'name': '', 'arguments': ''}})['function']
        incoming = call['function']
        name = incoming.get('name', '')
        if name and current['name'] != name:
            current['name'] += name
        args = incoming.get('arguments', '')
        if isinstance(args, dict):
            if current['arguments'] and not isinstance(current['arguments'], dict):
                raise OllamaError('Native tool arguments changed encoding mid-stream.')
            current['arguments'] = {**(current['arguments'] or {}), **args}
        elif isinstance(args, str):
            if isinstance(current['arguments'], dict):
                if args:
                    raise OllamaError('Native tool arguments changed encoding mid-stream.')
            else:
                current['arguments'] += args
        else:
            raise OllamaError('Native tool arguments must be an object or JSON fragments.')
        if len(current['name']) > 200 or len(json.dumps(current['arguments'])) > 12000:
            raise OllamaError('Native tool request exceeded its bounded argument size.')


@_coordinated_stream
def chat_stream(messages, model=None, options=None, stats=None, *, think=None,
                cancelled=None, idle_timeout=None, total_timeout=None, tools=None, response_format=None):
    """Stream visible content; retain channel metadata and native calls separately.

    Thinking is never substituted for the persona's answer. Cancellation is
    checked by the transport while loading, waiting, and receiving ANY channel.
    """
    observed = stats if stats is not None else {}
    payload = {'model': model or settings.DEFAULT_MODEL, 'messages': messages,
               'stream': True, 'options': _options(options)}
    observed['requested_num_gpu']=payload['options']['num_gpu']
    if response_format is not None:
        payload['format'] = response_format
    if tools:
        payload['tools'] = tools
    if think is not None:
        payload['think'] = think
    observed['thinking_policy'] = 'provider_default' if think is None else think
    observed.setdefault('thinking_chars', 0)
    observed.setdefault('content_chars', 0)
    cpu_first_event = 300 if providers.current().placement == 'cpu_only' else None
    if cpu_first_event is not None:
        observed['first_event_timeout'] = cpu_first_event
    native = {}
    completed = False
    events = None
    try:
        events = stream_events(_url('/api/chat'), payload, cancelled=cancelled,
            idle_timeout=idle_timeout or getattr(settings, 'OLLAMA_STREAM_IDLE_TIMEOUT', 120),
            total_timeout=total_timeout or getattr(settings, 'OLLAMA_OPERATION_TIMEOUT', 600), stats=observed,
            first_event_timeout=cpu_first_event)
        for data in events:
            if cancelled:
                cancelled()
            if data.get('error'):
                raise OllamaError(data['error'])
            if (getattr(settings,'GOVERNOR_ENABLED',True) and 'gpu_placement' not in observed
                    and 'cpu_placement' not in observed
                    and (data.get('message') is not None or data.get('done'))):
                if providers.current().placement == 'cpu_only':
                    from studio.services import cpu_service
                    observed['cpu_placement'] = cpu_service.placement(providers.current())
                else:
                    observed['gpu_placement']=_gpu_placement(payload['model'])
            message = data.get('message') or {}
            observed['thinking_chars'] += len(message.get('thinking') or '')
            if message.get('tool_calls'):
                _accumulate_tools(native, message['tool_calls'])
                observed['native_tool_calls_observed'] = len(native)
            # Final packets can contain content or a tool call too.
            delta = message.get('content') or ''
            if not isinstance(delta, str):
                raise OllamaError('Ollama content must be text.')
            observed['content_chars'] += len(delta)
            if data.get('done'):
                completed = True
                for key in ('prompt_eval_count', 'eval_count', 'prompt_eval_duration',
                            'eval_duration', 'load_duration', 'total_duration', 'done_reason'):
                    if key in data:
                        observed[key] = data[key]
            if delta:
                yield delta
            if completed:
                break
        observed['tool_calls'] = []
        for index in sorted(native):
            function = native[index]['function']
            args = function['arguments']
            if isinstance(args, str):
                try:
                    args = json.loads(args or '{}')
                except ValueError as exc:
                    raise OllamaError('Incomplete native tool argument JSON.') from exc
            observed['tool_calls'].append({'function': {'name': function['name'], 'arguments': args}})
        if not completed:
            raise OllamaError('Ollama stream ended before a completion event; output is incomplete.')
        if observed.get('done_reason') == 'length':
            raise OutputBudgetError('Output token budget reached; response is incomplete. Increase the explicit generation budget or choose an explicit thinking policy.')
        if not observed['content_chars'] and not observed['tool_calls']:
            raise EmptyOutputError('Ollama completed without visible content or tool calls '
                                   f'(thinking chars: {observed["thinking_chars"]}, '
                                   f'done reason: {observed.get("done_reason", "unknown")}).')
    except TransportError as exc:
        raise OllamaError(str(exc)) from exc
    finally:
        if events is not None and hasattr(events, 'close'):
            events.close()


@_coordinated
def embed(text, model=None, *, cancelled=None, stats=None):
    """Embeddings use the same admission, accounting and cancellation transport."""
    payload={'model':model or settings.EMBED_MODEL,'input':text,
        'options':{'num_gpu':settings.OLLAMA_GPU_LAYERS}}
    if stats is not None:stats['requested_num_gpu']=payload['options']['num_gpu']
    events=stream_events(_url('/api/embed'),payload,cancelled=cancelled,
        total_timeout=300,idle_timeout=120,stats=stats,single_response=True)
    try:
        result=next(events)
        if getattr(settings,'GOVERNOR_ENABLED',True):
            placement=_gpu_placement(payload['model'])
            if stats is not None:stats['gpu_placement']=placement
        vectors=result.get('embeddings')
        if not vectors:raise OllamaError('No embedding returned by Ollama')
        return [float(value) for value in vectors[0]]
    except TransportError as exc:raise OllamaError(str(exc)) from exc
    finally:
        if hasattr(events,'close'):events.close()
