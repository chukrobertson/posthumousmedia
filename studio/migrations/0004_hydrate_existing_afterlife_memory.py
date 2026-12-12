from django.db import migrations


KIND_LABELS = {
    'symposium': 'Symposium',
    'deadtalk': 'DeAd Talk',
    'diary': 'Diary entry',
    'blog': 'Writing',
}


def hydrate_existing_memory(apps, schema_editor):
    Persona = apps.get_model('studio', 'Persona')
    PersonaContinuityCard = apps.get_model('studio', 'PersonaContinuityCard')
    Generation = apps.get_model('studio', 'Generation')
    ChatMessage = apps.get_model('studio', 'ChatMessage')

    for persona in Persona.objects.all():
        events = []
        generations = Generation.objects.filter(personas=persona).order_by('-created_at')[:12]
        for generation in generations:
            label = KIND_LABELS.get(generation.kind, generation.kind.title())
            events.append(
                f'- {label} ({generation.created_at:%Y-%m-%d}): {generation.title}'
            )

        replies = ChatMessage.objects.filter(persona=persona, role='persona')
        if replies.exists():
            conversations = replies.values('conversation_id').distinct().count()
            events.append(
                f'- Seances: {replies.count()} saved replies across '
                f'{conversations} conversation(s).'
            )

        if not events:
            continue
        card = PersonaContinuityCard.objects.filter(persona=persona, version=1).first()
        if not card or card.event_label != 'Resurrection':
            continue
        card.summary = (
            f'WHO THEY ARE NOW: {persona.name} has entered the Posthumous Media '
            'afterlife and begun building a life after their historical one.\n\n'
            'RECORDED AFTERLIFE:\n' + '\n'.join(events)
        )
        card.event_label = 'Resurrection and recovered archive'
        card.save(update_fields=['summary', 'event_label'])


class Migration(migrations.Migration):

    dependencies = [
        ('studio', '0003_persona_memory_diaries_and_group_seances'),
    ]

    operations = [
        migrations.RunPython(hydrate_existing_memory, migrations.RunPython.noop),
    ]
