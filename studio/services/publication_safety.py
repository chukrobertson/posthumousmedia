"""Credential preflight for external publication. Never returns matched values.

This is a conservative detector, not a claim to recognize every possible secret.
It does not rewrite original records or send text to another scanning service.
"""
import html
import math
import os
from pathlib import Path
import re
from urllib.parse import unquote,urlsplit

ROOT=Path(__file__).resolve().parents[2]
PATTERNS=[
    ('private_key',re.compile(r'-----BEGIN(?: [A-Z0-9]+)* PRIVATE KEY-----')),
    ('github_token',re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b')),
    ('meta_access_token',re.compile(r'\bEA[A-Za-z0-9]{38,}\b')),
    ('api_secret',re.compile(r'\bsk-(?:proj-|svcacct-)?[A-Za-z0-9_-]{20,}\b')),
    ('stripe_secret',re.compile(r'\b(?:sk|rk)_live_[A-Za-z0-9]{20,}\b')),
    ('slack_token',re.compile(r'\bxox[baprs]-[A-Za-z0-9-]{20,}\b')),
    ('google_api_key',re.compile(r'\bAIza[A-Za-z0-9_-]{30,}\b')),
    ('aws_access_key',re.compile(r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b')),
    ('jwt_credential',re.compile(r'\beyJ[A-Za-z0-9_-]{15,}\.eyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{16,}')),
    ('authorization_header',re.compile(r'(?i)\b(?:authorization\s*[:=]\s*[\"\x27]?|bearer\s+|basic\s+)(?:Bearer\s+|Basic\s+)?[A-Za-z0-9._~+/=-]{16,}')),
    ('credential_url',re.compile(r'(?i)https?://[^\s\"\x27<>]+[?&](?:access_token|api_key|apikey|password|client_secret|secret)=[^&\s\"\x27<>]{4,}')),
    ('url_password',re.compile(r'''(?i)\b(?:https?|postgres(?:ql)?|mysql|mongodb|redis)://[^\s/:]+:[^\s/@]{3,}@[^\s<>"']+''')),
]
KEY_NAME=r'(?:password|passwd|api[_-]?key|access[_-]?token|client[_-]?secret|app[_-]?secret|secret[_-]?key|private[_-]?key|page[_-]?token|token)'
ASSIGNMENT=re.compile(r'''(?ix)\b(?:[a-z][a-z0-9]*[_-])*'''+KEY_NAME+r'''\b["']?\s*[:=]\s*(?:"([^"\r\n]{4,8192})"|'([^'\r\n]{4,8192})'|([a-z0-9_./+=|%-]{4,8192}))''')
PLACEHOLDERS={'redacted','[redacted]','<redacted>','<token>','your-token','your_token','your-api-key','your_api_key','example','changeme','replace-me','replace_me'}


class UnsafePublication(ValueError):
    def __init__(self,rules):
        self.rules=sorted(set(rules))
        super().__init__('Possible credentials detected; external publication blocked ('+', '.join(self.rules)+'). No matched values are shown.')


def known_secrets(root=None):
    root=Path(root or ROOT);values=[]
    for rel in ['ops/runtime/django-secret-key','ops/runtime/meta-publication/page-token']:
        path=root/rel
        if path.is_symlink():raise UnsafePublication(['unsafe_credential_source'])
        try:
            value=path.read_text().strip()
            if len(value)>=8:values.append(value)
        except FileNotFoundError:pass
        except (OSError,UnicodeError):raise UnsafePublication(['unreadable_credential_source']) from None
    for name in ['POSTHUMOUS_SECRET_KEY','POSTHUMOUS_META_PAGE_TOKEN']:
        value=os.environ.get(name,'').strip()
        if len(value)>=8:values.append(value)
    return values


def _views(text):
    result=[text]
    for _ in range(2):
        decoded=unquote(html.unescape(result[-1]))
        if decoded==result[-1]:break
        result.append(decoded)
    return result


def _random_looking(value):
    if len(value)<20 or any(char.isspace() for char in value):return False
    classes=sum(bool(re.search(pattern,value)) for pattern in ['[a-z]','[A-Z]','[0-9]','[^a-zA-Z0-9]'])
    entropy=-sum((value.count(char)/len(value))*math.log2(value.count(char)/len(value)) for char in set(value))
    return entropy>=3.5 and (classes>=3 or bool(re.fullmatch(r'[a-fA-F0-9]{32,128}',value)))


def _source_fixture(rule,match):
    # Published security tests deliberately exercise rejected URLs and headers.
    # This allowance applies only to source review, never a live public post;
    # known credentials and provider-token rules still apply independently.
    if rule=='authorization_header' and match.group(0).split()[-1]=='SECRET_CREDENTIAL_CANARY':return True
    if rule=='url_password':
        try:host=urlsplit(match.group(0)).hostname or ''
        except ValueError:return False
        return host in ['example.com','example.net','example.org','localhost','127.0.0.1'] or host.endswith(('.example','.test','.invalid'))
    return False


def findings(value,*,strict=True,known_values=None,root=None):
    """Return rule names only; values, excerpts and credentials never enter logs."""
    secrets=known_secrets(root) if known_values is None else known_values
    if isinstance(value,bytes):value=value.decode('utf-8',errors='replace')
    if isinstance(value,dict):
        rules=set()
        for item in value.values():rules.update(findings(item,strict=strict,known_values=secrets))
        # Structured credential fields need context even when not serialized yet.
        for key,item in value.items():
            if isinstance(item,str) and re.fullmatch(r'(?i)(?:[a-z][a-z0-9]*[_-])*'+KEY_NAME,str(key)):
                if len(item)>=4 and item.casefold() not in PLACEHOLDERS and (strict or _random_looking(item)):rules.add('credential_assignment')
        return sorted(rules)
    if isinstance(value,(list,tuple)):
        return sorted({rule for item in value for rule in findings(item,strict=strict,known_values=secrets)})
    if not isinstance(value,str):return []
    rules=set()
    for text in _views(value):
        if any(secret and secret in text for secret in secrets):rules.add('known_local_credential')
        for name,pattern in PATTERNS:
            if any(strict or not _source_fixture(name,match) for match in pattern.finditer(text)):rules.add(name)
        for match in ASSIGNMENT.finditer(text):
            candidate=next(part for part in match.groups() if part is not None)
            if candidate.casefold() not in PLACEHOLDERS and (strict or _random_looking(candidate)):
                rules.add('credential_assignment')
    return sorted(rules)


def require_safe(value,**kwargs):
    rules=findings(value,**kwargs)
    if rules:raise UnsafePublication(rules)
