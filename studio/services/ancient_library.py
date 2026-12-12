"""Versioned, approval-gated ancient and esoteric text archive."""

import hashlib

import requests
from django.db import transaction
from django.utils import timezone

from studio.models import AncientSource, AncientText, AncientTextRevision, Persona


USER_AGENT = 'Posthumous Media Studio/1.0 (ancient text provenance watcher)'
MAX_WATCH_BYTES = 2_000_000


def content_hash(
    transliteration='', translation='', editor='', edition_note='', edition_text=''
):
    values = [transliteration, translation, editor, edition_note]
    # Preserve hashes created before edition_text existed when it is unused.
    if edition_text.strip():
        values.append(edition_text)
    payload = '\n\0\n'.join(value.strip() for value in values)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


@transaction.atomic
def ingest_revision(
    *,
    source,
    external_id,
    title,
    record_type=AncientText.RECORD_WORK,
    tradition='',
    transliteration='',
    translation='',
    edition_text='',
    editor='',
    edition_note='',
    source_date='',
    status=AncientTextRevision.STATUS_PENDING,
    language='',
    period='',
    genre='',
    provenance='',
    attribution_note='',
    source_url='',
    rights_note='',
    personas=(),
):
    """Create a new immutable revision, or return the matching existing one."""
    if not external_id.strip() or not title.strip():
        raise ValueError('A stable source identifier and title are required.')
    if not transliteration.strip() and not translation.strip() and not edition_text.strip():
        raise ValueError('Add an edition text, a transliteration, a translation, or both.')
    valid_statuses = {choice[0] for choice in AncientTextRevision.STATUS_CHOICES}
    if status not in valid_statuses:
        status = AncientTextRevision.STATUS_PENDING

    work, _ = AncientText.objects.get_or_create(
        source=source,
        external_id=external_id.strip(),
        defaults={'title': title.strip()},
    )
    metadata = {
        'title': title.strip(),
        'record_type': record_type
        if record_type in {choice[0] for choice in AncientText.RECORD_CHOICES}
        else AncientText.RECORD_WORK,
        'tradition': tradition.strip(),
        'language': language.strip(),
        'period': period.strip(),
        'genre': genre.strip(),
        'provenance': provenance.strip(),
        'attribution_note': attribution_note.strip(),
        'source_url': source_url.strip(),
        'rights_note': rights_note.strip(),
    }
    changed_fields = []
    for field, value in metadata.items():
        if value and getattr(work, field) != value:
            setattr(work, field, value)
            changed_fields.append(field)
    if changed_fields:
        work.save(update_fields=changed_fields + ['updated_at'])

    digest = content_hash(
        transliteration, translation, editor, edition_note, edition_text
    )
    existing = work.revisions.filter(content_hash=digest).first()
    if existing:
        revision, created = existing, False
    else:
        last = work.revisions.order_by('-revision_number').first()
        revision = AncientTextRevision.objects.create(
            work=work,
            revision_number=(last.revision_number + 1) if last else 1,
            content_hash=digest,
            transliteration=transliteration.strip(),
            translation=translation.strip(),
            edition_text=edition_text.strip(),
            editor=editor.strip(),
            edition_note=edition_note.strip(),
            source_date=source_date.strip(),
            status=status,
            reviewed_at=timezone.now()
            if status != AncientTextRevision.STATUS_PENDING
            else None,
        )
        created = True

    linked = list(personas)
    keeper = Persona.objects.filter(slug='keeper-of-the-tablets').first()
    cuneiform_sources = {
        AncientSource.KIND_CDLI,
        AncientSource.KIND_ORACC,
        AncientSource.KIND_EBL,
        AncientSource.KIND_ETCSL,
    }
    if keeper and source.kind in cuneiform_sources and keeper not in linked:
        linked.append(keeper)
    if linked:
        work.linked_personas.add(*linked)
    return revision, created


def review_revision(revision, status):
    if status not in {
        AncientTextRevision.STATUS_APPROVED,
        AncientTextRevision.STATUS_REJECTED,
    }:
        raise ValueError('Review status must be approved or rejected.')
    revision.status = status
    revision.reviewed_at = timezone.now()
    revision.save(update_fields=['status', 'reviewed_at'])
    return revision


def approved_revisions_for(persona):
    """Return only the newest approved snapshot of each text visible to a persona."""
    works = persona.ancient_texts.prefetch_related('revisions', 'source').all()
    revisions = []
    for work in works:
        revision = next(
            (
                item
                for item in work.revisions.all()
                if item.status == AncientTextRevision.STATUS_APPROVED
            ),
            None,
        )
        if revision:
            revisions.append(revision)
    return revisions


def excerpts_for(persona, query, limit=4):
    from studio.services import memory

    revisions = approved_revisions_for(persona)
    if len(revisions) <= limit:
        return revisions
    return memory.retrieve(revisions, query, limit)


def reference(revision):
    work = revision.work
    details = [
        f'{work.source.name}:{work.external_id}',
        f'revision {revision.revision_number}',
    ]
    if revision.editor:
        details.append(f'editor/translator: {revision.editor}')
    if revision.source_date:
        details.append(f'source date: {revision.source_date}')
    if work.language:
        details.append(f'language: {work.language}')
    if work.period:
        details.append(f'period: {work.period}')
    return ' | '.join(details)


def check_source(source):
    """Fingerprint a source's update surface without importing unreviewed prose."""
    now = timezone.now()
    if not source.watch_url:
        source.last_checked_at = now
        source.last_error = 'No watch URL configured.'
        source.save(update_fields=['last_checked_at', 'last_error'])
        return False
    try:
        response = requests.get(
            source.watch_url,
            timeout=45,
            stream=True,
            headers={'User-Agent': USER_AGENT},
        )
        response.raise_for_status()
        chunks = []
        size = 0
        for chunk in response.iter_content(64 * 1024):
            if not chunk:
                continue
            remaining = MAX_WATCH_BYTES - size
            if remaining <= 0:
                break
            chunks.append(chunk[:remaining])
            size += min(len(chunk), remaining)
        validators = '|'.join(
            [response.headers.get('ETag', ''), response.headers.get('Last-Modified', '')]
        ).encode('utf-8')
        digest = hashlib.sha256(validators + b'\0' + b''.join(chunks)).hexdigest()
        changed = bool(source.fingerprint and source.fingerprint != digest)
        source.fingerprint = digest
        source.last_checked_at = now
        source.last_error = ''
        if changed:
            source.last_changed_at = now
        source.save(
            update_fields=[
                'fingerprint',
                'last_checked_at',
                'last_changed_at',
                'last_error',
            ]
        )
        return changed
    except requests.RequestException as exc:
        source.last_checked_at = now
        source.last_error = str(exc)[:1000]
        source.save(update_fields=['last_checked_at', 'last_error'])
        raise


def check_all_sources():
    results = []
    for source in AncientSource.objects.filter(active=True):
        try:
            changed = check_source(source)
            results.append((source, changed, ''))
        except requests.RequestException as exc:
            results.append((source, False, str(exc)))
    return results
