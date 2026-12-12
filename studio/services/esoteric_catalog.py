"""Seed and optionally download the curated ancient-and-esoteric catalogue."""

from django.db import transaction

from studio.data.esoteric_catalog import (
    CATALOG_SOURCES,
    CATALOG_WORKS,
    PUBLIC_DOMAIN_GUTENBERG_EDITIONS,
)
from studio.models import AncientSource, AncientText, AncientTextRevision, Persona
from studio.services import ancient_library, gutenberg


@transaction.atomic
def seed_catalog():
    """Create or correct catalogue metadata without making any network request."""
    source_count = 0
    work_count = 0
    for definition in CATALOG_SOURCES:
        values = definition.copy()
        slug = values.pop('slug')
        source, created = AncientSource.objects.update_or_create(
            slug=slug, defaults=values
        )
        source_count += int(created)

    hermes = Persona.objects.filter(slug='hermes-trismegistus').first()
    for definition in CATALOG_WORKS:
        values = definition.copy()
        source_slug = values.pop('source_slug')
        link_hermes = values.pop('hermes', False)
        external_id = values.pop('external_id')
        source = AncientSource.objects.get(slug=source_slug)
        values['rights_note'] = source.license_note
        work, created = AncientText.objects.update_or_create(
            source=source,
            external_id=external_id,
            defaults=values,
        )
        work_count += int(created)
        if hermes and link_hermes:
            work.linked_personas.add(hermes)
    return source_count, work_count


def download_public_domain(*, approve=False, stdout=None):
    """Fetch the exact allow-listed Gutenberg editions into versioned revisions."""
    seed_catalog()
    status = (
        AncientTextRevision.STATUS_APPROVED
        if approve
        else AncientTextRevision.STATUS_PENDING
    )
    imported = 0
    unchanged = 0
    errors = []
    source = AncientSource.objects.get(slug='project-gutenberg')
    for external_id, edition in PUBLIC_DOMAIN_GUTENBERG_EDITIONS.items():
        work = AncientText.objects.get(source=source, external_id=external_id)
        try:
            _download_title, text = gutenberg.fetch_book(
                edition['gutenberg_id'], title=work.title
            )
            revision, created = ancient_library.ingest_revision(
                source=source,
                external_id=external_id,
                title=work.title,
                record_type=work.record_type,
                tradition=work.tradition,
                language=work.language,
                period=work.period,
                genre=work.genre,
                provenance=work.provenance,
                attribution_note=work.attribution_note,
                source_url=work.source_url,
                rights_note=work.rights_note,
                edition_text=text,
                editor=edition['editor'],
                edition_note=(
                    f'Project Gutenberg ebook {edition["gutenberg_id"]}. '
                    'Downloaded as UTF-8 plain text with Gutenberg boilerplate removed.'
                ),
                source_date=edition['source_date'],
                status=status,
                personas=list(work.linked_personas.all()),
            )
            if approve and revision.status == AncientTextRevision.STATUS_PENDING:
                ancient_library.review_revision(
                    revision, AncientTextRevision.STATUS_APPROVED
                )
            imported += int(created)
            unchanged += int(not created)
            if stdout:
                marker = '+' if created else '='
                stdout.write(
                    f'{marker} {work.title}: revision {revision.revision_number} '
                    f'({revision.word_count:,} words, {revision.get_status_display()})'
                )
        except Exception as exc:
            errors.append((work, str(exc)))
            if stdout:
                stdout.write(f'! {work.title}: {exc}')
    return imported, unchanged, errors
