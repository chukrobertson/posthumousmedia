"""Voice-first multi-source discovery and corpus quality assessment."""

import math
import re
from concurrent.futures import ThreadPoolExecutor, as_completed

from studio.services import archive, gutenberg, wikisource

VOICE_CUES = [
    (('diary', 'diaries', 'journal'), 'Diary or journal', 38),
    (('letters', 'correspondence', 'epistles'), 'Letters or correspondence', 36),
    (('autobiography', 'memoir', 'reminiscences', 'confessions'), 'Memoir or autobiography', 34),
    (('interview', 'conversation', 'oral history'), 'Interview or conversation', 32),
    (('notebook', 'notes', 'commonplace'), 'Personal notes or notebooks', 30),
    (('speech', 'speeches', 'address', 'lecture', 'testimony'), 'Speech or lecture', 25),
    (('essays', 'writings', 'works', 'papers'), 'Collected original writings', 18),
]
CONTEXT_CUES = (
    'biography', 'life of', 'history of', 'criticism', 'study of', 'introduction to',
    'about ', 'recollections of',
)
TARGET_PRIMARY_WORDS = 50_000


def discover(persona, query=''):
    """Search multiple public collections and rank likely first-person sources."""
    raw_query = (query or '').strip()
    persona_tokens = set(_tokens(persona.name))
    query_tokens = _tokens(raw_query)
    has_identity = bool(persona_tokens & set(query_tokens))
    search_term = raw_query if has_identity else f'{persona.name} {raw_query}'.strip()
    archive_keywords = ' '.join(token for token in query_tokens if token not in persona_tokens)
    jobs = {
        'Project Gutenberg': lambda: gutenberg.search(search_term, limit=24),
        'Internet Archive': lambda: archive.search(
            persona.name, limit=24, keywords=archive_keywords
        ),
        'Wikisource': lambda: wikisource.search(search_term, limit=16),
    }
    raw_results = []
    errors = []
    with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
        futures = {pool.submit(fn): source for source, fn in jobs.items()}
        for future in as_completed(futures):
            source = futures[future]
            try:
                raw_results.extend(_normalize(source, row) for row in future.result())
            except Exception as exc:
                errors.append(f'{source}: {exc}')

    existing = set(persona.documents.values_list('source_ref', flat=True))
    candidates = []
    seen = set()
    for candidate in raw_results:
        key = (candidate['source'], candidate['ref'])
        if not candidate['ref'] or key in seen:
            continue
        seen.add(key)
        candidate.update(score_candidate(persona.name, candidate))
        candidate['already_added'] = candidate['ref'] in existing
        candidates.append(candidate)
    candidates.sort(
        key=lambda item: (item['already_added'], -item['score'], -item.get('word_count', 0), item['title'])
    )
    return candidates[:48], errors


def score_candidate(persona_name, candidate):
    title = candidate.get('title', '')
    creators = candidate.get('creators') or []
    haystack = f'{title} {candidate.get("description", "")}'.lower()
    catalog_match = any(_name_match(persona_name, creator) for creator in creators)
    byline_match = _byline_match(persona_name, haystack)
    direct = catalog_match or byline_match
    score = 50 if direct else 5
    reasons = []
    if catalog_match:
        reasons.append('Creator metadata matches the persona')
    elif byline_match:
        reasons.append('The catalog snippet credits the persona')
    kind = 'Original work' if direct else 'Authorship needs review'
    for words, label, points in VOICE_CUES:
        if any(word in haystack for word in words):
            if points > (0 if kind == 'Original work' else _kind_points(kind)):
                kind = label
            score += points
            reasons.append(f'Likely {label.lower()}')
            break
    if any(cue in haystack for cue in CONTEXT_CUES) and 'autobiography' not in haystack:
        score -= 28
        reasons.append('May be commentary about the person')
    source_bonus = {'Project Gutenberg': 15, 'Wikisource': 10, 'Internet Archive': 6}
    score += source_bonus.get(candidate.get('source'), 0)
    score += min(8, int(math.log10(max(1, candidate.get('downloads', 0) + 1)) * 2))
    if candidate.get('word_count', 0) >= 10_000:
        score += 8
        reasons.append('Substantial text length')
    score = max(0, min(100, score))
    if direct and score >= 75:
        tier, role = 'Excellent voice source', 'primary'
    elif direct and score >= 58:
        tier, role = 'Strong voice source', 'primary'
    elif score >= 45:
        tier, role = 'Promising — review authorship', 'uncertain'
    else:
        tier, role = 'Context or uncertain', 'context' if not direct else 'uncertain'
    return {
        'score': score,
        'tier': tier,
        'suggested_role': role,
        'material_kind': kind,
        'why': reasons[:3] or ['Relevant catalog match; inspect before importing'],
    }


def corpus_profile(persona):
    documents = list(persona.documents.all())
    primary = [d for d in documents if d.source_role == d.ROLE_PRIMARY]
    uncertain = [d for d in documents if d.source_role == d.ROLE_UNCERTAIN]
    primary_words = sum(d.word_count for d in primary)
    percent = min(100, round(primary_words / TARGET_PRIMARY_WORDS * 100))
    if primary_words >= TARGET_PRIMARY_WORDS and len(primary) >= 3:
        guidance = 'Strong voice foundation. Add context only where it improves factual grounding.'
    elif primary_words >= 20_000:
        guidance = 'A useful start. Add another diary, interview, letter collection, or major authored work.'
    else:
        guidance = 'Build toward 50,000 primary-source words across at least three distinct works.'
    return {
        'primary_words': primary_words,
        'primary_count': len(primary),
        'uncertain_count': len(uncertain),
        'target_words': TARGET_PRIMARY_WORDS,
        'percent': percent,
        'guidance': guidance,
    }


def document_priority(document):
    role_score = {
        document.ROLE_PRIMARY: 100,
        document.ROLE_UNCERTAIN: 45,
        document.ROLE_CONTEXT: 10,
    }[document.source_role]
    title = document.title.lower()
    cue_score = max(
        (points for words, _label, points in VOICE_CUES if any(word in title for word in words)),
        default=0,
    )
    return role_score + cue_score + min(15, document.word_count // 10_000)


def _normalize(source, row):
    if source == 'Project Gutenberg':
        gid = str(row.get('gutenberg_id', ''))
        return {
            'source': source,
            'source_key': 'gutenberg',
            'ref': gid,
            'title': row.get('title', 'Untitled'),
            'creators': row.get('authors', []),
            'description': '',
            'downloads': int(row.get('downloads') or 0),
            'word_count': 0,
            'url': f'https://www.gutenberg.org/ebooks/{gid}',
        }
    if source == 'Internet Archive':
        return {
            'source': source,
            'source_key': 'archive',
            'ref': row.get('archive_id', ''),
            'title': row.get('title', 'Untitled'),
            'creators': row.get('creators', []),
            'description': row.get('description', ''),
            'downloads': int(row.get('downloads') or 0),
            'word_count': 0,
            'url': row.get('url', ''),
        }
    return {
        'source': source,
        'source_key': 'wikisource',
        'ref': row.get('wikisource_title', ''),
        'title': row.get('title', 'Untitled'),
        'creators': row.get('creators', []),
        'description': row.get('description', ''),
        'downloads': 0,
        'word_count': int(row.get('word_count') or 0),
        'url': row.get('url', ''),
    }


def _name_match(persona_name, creator):
    wanted = set(_tokens(persona_name))
    actual = set(_tokens(creator))
    if not wanted or not actual:
        return False
    required = 1 if len(wanted) == 1 else min(2, len(wanted))
    return len(wanted & actual) >= required and next(reversed(_tokens(persona_name)), '') in actual


def _byline_match(persona_name, text):
    wanted = set(_tokens(persona_name))
    if not wanted:
        return False
    for match in re.finditer(r'\b(?:by|translated by|interview with)\b', text):
        nearby = set(_tokens(text[match.end():match.end() + 80]))
        if wanted.issubset(nearby):
            return True
    return False


def _tokens(value):
    return [w for w in re.findall(r"[a-z]+", str(value).lower()) if len(w) > 1]


def _kind_points(kind):
    for _words, label, points in VOICE_CUES:
        if label == kind:
            return points
    return 0
