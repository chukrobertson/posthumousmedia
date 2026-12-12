"""Interruptible HTTP transport for one finite local inference at a time.

A single bounded reader owns the socket. The caller polls cancellation even
while headers/model loading or body reads are silent, and shuts down that same
socket on abort. No model is unloaded, and no unrelated request is cancelled.
"""
import http.client
import json
import queue
import socket
import threading
import time
from urllib.parse import urlsplit


class TransportError(RuntimeError):
    pass


# A stalled reader must finish before another is launched in this process.
_reader_slot = threading.BoundedSemaphore(1)


def stream_events(url, payload, *, cancelled=None, idle_timeout=120, total_timeout=600,
                  connect_timeout=10, stats=None, single_response=False, first_event_timeout=None):
    parsed = urlsplit(url)
    if parsed.scheme not in ('http', 'https') or not parsed.hostname:
        raise TransportError('Ollama URL must be an HTTP(S) endpoint.')
    if not _reader_slot.acquire(blocking=False):
        raise TransportError('The previous inference transport is still closing; retry later.')
    events = queue.Queue(maxsize=16)
    stopped = threading.Event()
    holder = {}
    started = time.monotonic()
    statistics = stats if stats is not None else {}
    first_timeout = first_event_timeout if first_event_timeout is not None else idle_timeout

    def emit(kind, value):
        while not stopped.is_set():
            try:
                events.put((kind, value), timeout=0.05)
                return
            except queue.Full:
                pass

    def reader():
        connection = None
        try:
            cls = http.client.HTTPSConnection if parsed.scheme == 'https' else http.client.HTTPConnection
            connection = cls(parsed.hostname, parsed.port, timeout=connect_timeout)
            holder['connection'] = connection
            connection.connect()
            # Retain the connected socket even if HTTPResponse detaches it at EOF.
            holder['socket'] = connection.sock
            if stopped.is_set():
                return
            connection.sock.settimeout(first_timeout)
            path = parsed.path or '/'
            if parsed.query:
                path += '?' + parsed.query
            body = json.dumps(payload, ensure_ascii=False).encode('utf-8')
            connection.request('POST', path, body=body,
                               headers={'Content-Type': 'application/json', 'Accept': 'application/x-ndjson'})
            response = connection.getresponse()
            holder['response'] = response
            if response.status >= 400:
                raise TransportError(f'Ollama HTTP {response.status}: {response.read(1024).decode("utf-8", "replace")}')
            while not stopped.is_set():
                line = response.readline(2 * 1024 * 1024 + 1)
                if not line:
                    break
                if len(line) > 2 * 1024 * 1024:
                    raise TransportError('Ollama event exceeded the bounded packet size.')
                if line.strip():
                    if connection.sock is not None:
                        connection.sock.settimeout(idle_timeout)
                    try:
                        event = json.loads(line)
                    except (ValueError, UnicodeDecodeError) as exc:
                        raise TransportError('Malformed Ollama streaming JSON; output is incomplete.') from exc
                    if not isinstance(event, dict):
                        raise TransportError('Ollama stream event must be an object.')
                    emit('event', event)
                    if event.get('done') or event.get('error'):
                        break
            emit('eof', None)
        except Exception as exc:
            emit('error', exc)
        finally:
            if connection is not None:
                connection.close()
            _reader_slot.release()

    worker = threading.Thread(target=reader, name='studio-ollama-reader', daemon=True)
    worker.start()
    last_packet = started
    complete = False
    received_any = False
    try:
        while True:
            if cancelled:
                cancelled()
            now = time.monotonic()
            if now - started >= total_timeout:
                raise TransportError(f'Ollama operation exceeded its {total_timeout:g}-second wall-time limit.')
            silence_limit = idle_timeout if received_any else first_timeout
            if now - last_packet >= silence_limit:
                raise TransportError(f'Ollama sent no event for {silence_limit:g} seconds (loading/stream idle timeout).')
            try:
                kind, value = events.get(timeout=0.05)
            except queue.Empty:
                continue
            if cancelled:
                cancelled()
            if kind == 'error':
                raise TransportError(str(value)) from value
            if kind == 'eof':
                break
            last_packet = time.monotonic()
            received_any = True
            statistics.setdefault('first_packet_seconds', round(last_packet-started, 3))
            statistics['packets_received'] = statistics.get('packets_received', 0) + 1
            if value.get('done') or single_response:
                complete = True
            yield value
            if complete:
                break
    finally:
        stopped.set()
        statistics['transport_completed'] = complete
        sock = holder.get('socket')
        if sock is not None and not complete:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
        connection = holder.get('connection')
        if connection is not None:
            connection.close()
        worker.join(timeout=1)
        statistics['reader_stopped'] = not worker.is_alive()
        statistics['transport_closed'] = True
