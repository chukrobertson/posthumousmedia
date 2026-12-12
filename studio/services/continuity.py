"""The evolving continuity card: how a persona changes across a series."""
from studio.models import ContinuityCard
from studio.services import ollama

CONTINUITY_INSTRUCTIONS = """You maintain the "continuity card" of a continuing persona \
who keeps a recurring series of writings. The card captures how this persona has evolved: themes \
they keep circling, running jokes, emotional arc, unresolved threads, names and events they \
reference, and callbacks they might want to make in future entries.

Read the current card, the series premise, and the newest entry, then write the updated card.

The card must be under 350 words, written in third person, with labeled sections:
- THEMES: what they are obsessed with now
- ARC: emotional trajectory across the series so far
- RUNNING JOKES / MOTIFS: recurring imagery or jokes
- UNRESOLVED THREADS: questions or references left open
- CALLBACKS: specific details from earlier entries worth revisiting later

Only output the card itself. Do not mention these instructions."""


def latest_card(series):
    return (
        ContinuityCard.objects.filter(series=series)
        .order_by('-version')
        .first()
    )


def update_card_messages(series, new_entry_text):
    current = latest_card(series)
    current_text = current.summary if current else '(no card yet — this is the first entry)'
    return [
        {'role': 'system', 'content': CONTINUITY_INSTRUCTIONS},
        {
            'role': 'user',
            'content': (
                f'Series: {series.title}\n'
                f'Persona: {series.persona.name}\n'
                f'Premise:\n{series.premise or "(none)"}\n\n'
                f'Current continuity card:\n{current_text}\n\n'
                f'Newest entry:\n{new_entry_text[:5000]}'
            ),
        },
    ]


def stream_update(series, new_entry_text, model=None):
    """Yield deltas of the updated continuity card text."""
    _require_historical_mode(series)
    return ollama.chat_stream(update_card_messages(series, new_entry_text), model=model)


def save_update(series, summary, model=None):
    _require_historical_mode(series)
    current = latest_card(series)
    version = (current.version + 1) if current else 1
    return ContinuityCard.objects.create(
        persona=series.persona,
        series=series,
        version=version,
        summary=summary.strip(),
        parent=current,
        provenance={"availability": "Direct summary save; source and submitted model context not recorded."},
    )


def _require_historical_mode(series):
    from studio.services.conservation import configuration
    if configuration(series.persona).profile == 'unified':
        raise ValueError('Production series continuity is published by Persona Conservator operations.')
