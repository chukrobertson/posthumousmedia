"""Lifecycle helpers shared by persona creation, memory, and diary views."""

from studio.models import PersonaContinuityCard, Series


def default_diary_title(persona):
    return f"{persona.name}'s Living Diary"


def default_diary_premise(persona):
    return (
        f'{persona.name} keeps a private first-person diary after being resurrected by '
        'Posthumous Media. Each entry records what they have encountered, written, and '
        'reconsidered since their return. The voice should remain recognizably their own '
        'while allowing new interests, relationships, doubts, jokes, and convictions to '
        'develop naturally across entries.'
    )


def ensure_diary(persona):
    """Give every persona exactly one default living diary when none exists."""
    existing = persona.series.filter(status=Series.STATUS_ACTIVE).order_by('created_at').first()
    if existing:
        return existing
    return Series.objects.create(
        persona=persona,
        title=default_diary_title(persona),
        slug=f'{persona.slug}-living-diary',
        premise=default_diary_premise(persona),
    )


def ensure_memory(persona):
    """Create the initial persona-wide memory card without inventing experiences."""
    card = PersonaContinuityCard.objects.filter(persona=persona).order_by('-version').first()
    if card:
        return card
    return PersonaContinuityCard.objects.create(
        persona=persona,
        version=1,
        event_label='Resurrection',
        summary=(
            f'WHO THEY ARE NOW: {persona.name} has newly entered the Posthumous Media '
            'afterlife. No post-resurrection appearances have yet been recorded; this '
            'memory will evolve after every diary, talk, Deadcast, and seance.'
        ),
    )


def awaken(persona):
    """Provision the persistent memory and living diary for a persona."""
    return ensure_memory(persona), ensure_diary(persona)
