"""Bounded, public-only research reads. No imports, embeddings, proxies or credentials."""
import concurrent.futures
import hashlib
import http.client
import ipaddress
import socket
import ssl
import time
import threading
from urllib.parse import urlencode, urljoin, urlsplit, urlunsplit

from bs4 import BeautifulSoup
from studio.services import web_research

MAX_BYTES = 524288
DNS = concurrent.futures.ThreadPoolExecutor(max_workers=2, thread_name_prefix='studio-dns')


class ResearchError(ValueError):
    pass


def addresses(url):
    parts = urlsplit(url)
    if (parts.scheme not in ('http','https') or not parts.hostname or parts.username or parts.password
            or parts.port not in (None, 80 if parts.scheme == 'http' else 443)):
        raise ResearchError('Research requires a public HTTP(S) address without credentials or alternate ports.')
    name = parts.hostname.encode('idna').decode('ascii')
    future = DNS.submit(socket.getaddrinfo, name, parts.port or (443 if parts.scheme == 'https' else 80),
                        type=socket.SOCK_STREAM)
    try:
        resolved = list(dict.fromkeys(item[4][0] for item in future.result(timeout=3)))
    except (OSError, concurrent.futures.TimeoutError) as exc:
        future.cancel()
        raise ResearchError('Public source name resolution was unavailable.') from exc
    if not resolved or any(not ipaddress.ip_address(ip).is_global for ip in resolved):
        raise ResearchError('Local, private and special-use network addresses are unavailable to research.')
    return parts, name, resolved


def _connection(parts, name, ip):
    """Connect to the checked IP, retaining the original TLS/Host identity (no DNS rebind)."""
    port = parts.port or (443 if parts.scheme == 'https' else 80)
    connection = http.client.HTTPConnection(name, port, timeout=2)
    connection.sock = socket.create_connection((ip, port), timeout=2)
    try:
        if parts.scheme == 'https':
            connection.sock = ssl.create_default_context().wrap_socket(connection.sock, server_hostname=name)
    except BaseException:
        connection.close()
        raise
    return connection


def fetch_html(url, cancelled=lambda:None):
    started = time.monotonic()
    for redirect in range(3):
        cancelled()
        parts, name, resolved = addresses(url)
        cancelled()
        connection = _connection(parts, name, resolved[0])
        def interrupt():
            try:connection.sock.shutdown(socket.SHUT_RDWR)
            except (OSError,AttributeError):pass
        # Socket idle timeouts alone cannot bound a slowly dripped header.
        timer=threading.Timer(max(.01,15-(time.monotonic()-started)),interrupt)
        timer.daemon=True;timer.start()
        try:
            target = urlunsplit(('', '', parts.path or '/', parts.query, ''))
            connection.request('GET', target, headers={'Host':name, 'User-Agent':web_research.USER_AGENT,
                'Accept':'text/html,text/plain', 'Accept-Encoding':'identity', 'Connection':'close'})
            response = connection.getresponse()
            if response.status in (301,302,303,307,308):
                location = response.getheader('Location')
                if not location or redirect == 2:raise ResearchError('Source redirected too many times.')
                url = urljoin(url, location)
                continue
            if response.status != 200:raise ResearchError('Source returned HTTP '+str(response.status)+'.')
            media = response.getheader('Content-Type','').split(';')[0].strip().lower()
            if media not in ('text/html','text/plain','application/xhtml+xml'):
                raise ResearchError('Only public text or HTML excerpts are supported.')
            if response.getheader('Content-Encoding','identity').lower() not in ('','identity'):
                raise ResearchError('Compressed source responses are not supported by this bounded reader.')
            chunks=[];size=0
            while True:
                cancelled()
                if time.monotonic()-started > 15:raise ResearchError('Source exceeded the bounded read time.')
                chunk=response.read1(min(8192,MAX_BYTES+1-size))
                if not chunk:break
                size+=len(chunk)
                if size>MAX_BYTES:raise ResearchError('Source exceeds the bounded download size.')
                chunks.append(chunk)
            return url, b''.join(chunks).decode('utf-8',errors='replace')
        finally:
            timer.cancel()
            connection.close()
    raise ResearchError('Source unavailable.')


def search(query, cancelled=lambda:None):
    query=' '.join(query.split())[:500]
    if not query:raise ResearchError('A search query is required.')
    _, html = fetch_html(web_research.SEARCH_URL+'?'+urlencode({'q':query}), cancelled)
    soup=BeautifulSoup(html,'html.parser');results=[]
    for result in soup.select('.result'):
        link=result.select_one('.result__a')
        if not link:continue
        url=web_research._result_url(link.get('href',''))
        if not web_research._public_http_url(url):continue
        title=link.get_text(' ',strip=True)[:240]
        snippet=result.select_one('.result__snippet')
        if title and len(url)<=2000:
            results.append({'url':url,'title':title,'body':snippet.get_text(' ',strip=True)[:700] if snippet else ''})
        if len(results)==3:break
    return results


def read(url, cancelled=lambda:None):
    final, html=fetch_html(url,cancelled)
    soup=BeautifulSoup(html,'html.parser')
    title=soup.title.get_text(' ',strip=True)[:240] if soup.title else final[:240]
    for tag in soup(['script','style','nav','footer','header','noscript','form']):tag.decompose()
    text=' '.join(soup.get_text(' ',strip=True).split())[:8000]
    return {'url':final,'title':title,'body':text}


def fingerprint(text):
    return hashlib.sha256(text.encode()).hexdigest()
