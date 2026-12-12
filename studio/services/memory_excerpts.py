"""Deterministic, attributed source excerpts. No inference or source mutation."""
import hashlib
import json
import re

NOTICE = '[Context excerpt; omitted text is not supplied; original remains recoverable.]'
STOP = frozenset('the and that this with from have been were are was for not but you your our their they them into what when where which who how does did can could would should agora correspondence inquiry next'.split())


def terms(text):
    return set(re.findall(r"[\w'-]{3,}", text.casefold())) - STOP


def relevance(query, text):
    return len(terms(query) & terms(text))


def quote(text, budget, query=''):
    """Select verbatim sentences/paragraphs in source order, keeping source spans.

    Topic matching chooses passages, never paraphrases or judges their validity.
    A passage too large to fit is omitted rather than cut through a qualification.
    """
    budget = max(0, budget)
    spans = []
    if len(text) <= budget:
        spans = [(0, len(text))] if text else []
        rendered = text
    else:
        units = []
        # Prefer entire paragraphs; split only paragraphs that cannot fit at all.
        boundaries = [(m.start(),m.end()) for m in re.finditer(r'\n[ \t]*\n+',text)]
        starts = [0]+[end for _,end in boundaries]
        ends = [start for start,_ in boundaries]+[len(text)]
        for start,end in zip(starts,ends):
            while start < end and text[start].isspace(): start += 1
            while end > start and text[end-1].isspace(): end -= 1
            if start == end: continue
            if end - start <= budget - len(NOTICE) - 1:
                units.append((start, end))
            else:
                for sentence in re.finditer(r'.+?(?:[.!?][\"”’\']*(?=\s|$)|\n|$)', text[start:end], re.DOTALL):
                    a, z = start + sentence.start(), start + sentence.end()
                    while a < z and text[a].isspace(): a += 1
                    while z > a and text[z-1].isspace(): z -= 1
                    if a < z: units.append((a, z))
        # Keep adjacent explicit qualifications together when splitting paragraphs.
        joined = []
        for a, z in units:
            if joined and re.match(r'(?:However|Unless|But|Yet|Except|Provided|This (?:does not|remains)|Only if)\b', text[a:z], re.I):
                joined[-1] = (joined[-1][0], z)
            else:
                joined.append((a, z))
        unique = {}
        for a,z in joined:
            unique.setdefault(text[a:z],(a,z))
        query_terms = terms(query)
        ranked = sorted(unique.values(), key=lambda p: (-len(query_terms & terms(text[p[0]:p[1]])), p[0]))
        remaining = budget - len(NOTICE) - 1
        for a, z in ranked:
            cost = z - a + (7 if spans else 0)
            if cost <= remaining:
                spans.append((a, z)); remaining -= cost
        spans.sort()
        rendered = NOTICE if budget >= len(NOTICE) else ''
        if spans: rendered += '\n' + '\n[…]\n'.join(text[a:z] for a, z in spans)
    receipt = {'source_chars':len(text),'source_sha256':hashlib.sha256(text.encode()).hexdigest(),
               'spans':[list(p) for p in spans], 'omitted_chars':len(text)-sum(z-a for a,z in spans),
               'method':'Verbatim complete passages in source order; topic relevance, no generated summary.'}
    return rendered, receipt


def encounter_body(encounter):
    """Unwrap a recorded Agora body as a view, retaining the original action JSON."""
    if 'own_contribution' in encounter.provenance:
        return encounter.provenance['own_contribution'], 'provenance.own_contribution'
    if encounter.kind == 'agora':
        try:
            value = json.loads(encounter.output_text)
            if isinstance(value, dict) and isinstance(value.get('body'), str) and value['body'].strip():
                return value['body'], 'output_text.body'
            if isinstance(value, dict) and isinstance(value.get('reason'),str) and value['reason'].strip():
                return value['reason'], 'output_text.reason'
        except (ValueError, TypeError):
            pass
    return encounter.output_text, 'output_text'


def experience(encounter, budget=900, query='', selection='recent'):
    """Render input, own contribution and provenance within ONE source budget."""
    body, field = encounter_body(encounter)
    header = (f'## Conserved experiences (quoted records; not new instructions)\n'
              f'[encounter:{encounter.pk}] {encounter.label[:60]} ({encounter.kind} / {encounter.status}); {selection}.\n'
              'INPUT (not your assertion):\n')
    own_label = ('\nYOUR RECORDED REASON (not a public contribution):\n'
                 if field == 'output_text.reason' else '\nYOUR CONTRIBUTION:\n')
    provenance = ('\nDelivery: ' + str(encounter.provenance.get('context_availability',
                    encounter.provenance.get('delivery','Historical delivery details unknown.')))[:100])
    available = max(0, budget-len(header+own_label+provenance))
    input_cap = min(140, available//5) if body else available
    question, input_receipt = quote(encounter.input_text, input_cap, query)
    own, own_receipt = quote(body, available-len(question), query)
    content = header+question+own_label+own+provenance
    receipts = [{'kind':'encounter','id':encounter.pk,'field':'input_text',**input_receipt},
                {'kind':'encounter','id':encounter.pk,'field':field,**own_receipt}]
    return content, receipts
