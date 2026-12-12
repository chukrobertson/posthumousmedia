"""Persist generated content: DB record + publishable Markdown file."""
import re

from django.conf import settings
from django.utils import timezone

from studio.services import memory


def save_generation(
    kind,
    title,
    personas,
    markdown,
    prompt='',
    series=None,
    model='',
    status=None,
    entry_number=None,
    invocation_ids=None,
):
    from studio.models import Generation

    generation = Generation.objects.create(
        kind=kind,
        title=title,
        series=series,
        entry_number=entry_number,
        prompt=prompt,
        markdown=markdown,
        model=model,
        status=status or Generation.STATUS_COMPLETE,
    )
    generation.personas.set(personas)
    from studio.services.conservation import conserve_generation
    conserve_generation(generation, invocation_ids=invocation_ids)
    generation.file_path = _write_file(generation)
    generation.save(update_fields=['file_path'])
    memory.remember(generation)
    return generation


def _write_file(generation):
    if generation.series:
        directory = settings.CONTENT_ROOT / 'diary' / generation.series.slug
        base = f"entry-{generation.entry_number:03d}-{generation.created_at:%Y-%m-%d}"
    else:
        directory = settings.CONTENT_ROOT / _folder_for_kind(generation.kind)
        slug = _slugify(generation.title)
        base = f"{generation.created_at:%Y-%m-%d}-{slug}"
    directory.mkdir(parents=True, exist_ok=True)

    names = [p.name for p in generation.personas.all()]
    header_lines = [
        '---',
        f'title: "{generation.title}"',
        f'kind: {generation.get_kind_display()}',
        f'personas: {", ".join(names)}',
        f'model: {generation.model}',
        f'status: {generation.status}',
        f'date: {generation.created_at:%Y-%m-%d}',
    ]
    if generation.series:
        header_lines.append(f'series: "{generation.series.title}"')
        header_lines.append(f'entry: {generation.entry_number}')
    header_lines.append('---')
    header = '\n'.join(header_lines) + '\n\n'

    path = directory / f'{base}-{generation.pk}.md'
    path.write_text(header + generation.markdown.rstrip() + '\n', encoding='utf-8')
    return str(path)


def _folder_for_kind(kind):
    from studio.models import Generation

    if kind == Generation.KIND_DEADCAST:
        return 'deadcasts'
    if kind == Generation.KIND_DEADTALK:
        return 'deadtalks'
    return 'blog'


def _slugify(text):
    slug = re.sub(r'[^a-z0-9]+', '-', text.lower()).strip('-')
    return slug[:60] or 'piece'
