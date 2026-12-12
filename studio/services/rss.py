"""Curated RSS headline pulling for The Deadcast."""
import feedparser


def refresh(feeds):
    """Fetch all active feeds and return parsed headline items."""
    headlines = []
    errors = []
    for feed in feeds:
        try:
            parsed = feedparser.parse(feed.url)
            if parsed.bozo and not parsed.entries:
                errors.append(f'{feed.title}: unreachable or unparseable')
                continue
            for entry in parsed.entries[:10]:
                headlines.append({
                    'feed': feed.title,
                    'title': entry.get('title', '(untitled)'),
                    'link': entry.get('link', ''),
                    'summary': _clean(entry.get('summary', '') or entry.get('description', '')),
                    'published': entry.get('published', '') or entry.get('updated', ''),
                })
        except Exception as exc:  # feedparser can throw on malformed data
            errors.append(f'{feed.title}: {exc}')
    return headlines, errors


def _clean(text):
    import re

    text = re.sub(r'<[^>]+>', ' ', text or '')
    return re.sub(r'\s+', ' ', text).strip()[:500]


def story_text(headline):
    """A headline + summary block for an episode prompt."""
    parts = [headline.get('title', '')]
    if headline.get('summary'):
        parts.append(headline['summary'])
    if headline.get('link'):
        parts.append(f'Source: {headline["link"]}')
    return '\n'.join(p for p in parts if p)
