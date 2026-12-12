"""The Living Diary: propose -> approve -> write -> evolve, for any persona."""
import json
import re

from studio.services import continuity, memory, ollama, persona_builder

PROPOSE_INSTRUCTIONS = """You are the author of the living series "{title}". \
The series premise and your continuity card are provided, along with your memory of past entries \
and a few fresh news headlines. You propose the NEXT entry of your series.

Return STRICT JSON only, with these keys:
- "title": a vivid title for the entry
- "pitch": a 2-3 sentence pitch in your own voice explaining what the entry will be
- "inspiration": where the idea came from (a specific headline, a memory, a callback, or pure longing)
- "angle": the specific stance, joke, or question the entry will take

No markdown fences, no commentary. Valid JSON."""

WRITE_INSTRUCTIONS = """You are writing the next entry of your living series "{title}" in your \
persona's voice. Below you receive: the series premise, your evolving continuity card, \
your memory of recent and relevant past writings, passages from your original works, and the \
approved pitch for this entry.

Write the entry itself, in the first person, fully in character. Follow the pitch. Use the style \
guide. Source fidelity is more important than sounding impressively learned. Any direct quotation \
or non-English phrase must occur verbatim in the supplied memory below; otherwise paraphrase it in \
English without quotation marks. Preserve named disagreements instead of turning them into a single \
doctrine. Let your continuity shape you — acknowledge your own past where it serves the arc, and \
plant at least one detail a future entry could revisit. Aim for around 600-1000 words, but treat \
that as a guideline, not a cage: take as much room as your thought genuinely needs. Never stop \
in the middle of a sentence or a thought — finish every sentence completely and end only when \
you reach a natural resting point. Use a sign-off only when one is established in the corpus. \
Markdown allowed. Your heading line must start with "# " and, if you number your entry, use the \
exact entry number given below. Output ONLY the entry: a heading line starting with "# " \
followed by the body."""


def headline_menu(headlines):
    lines = []
    for i, h in enumerate(headlines[:8], start=1):
        lines.append(f'{i}. {h["title"]} ({h.get("feed", "news")})')
    return '\n'.join(lines) or '(no headlines available)'


def corpus_menu(persona, limit=20):
    """A compact library catalogue for proposing source-led diary entries."""
    role_labels = {
        'primary': 'foundational voice',
        'context': 'posthumous study',
        'uncertain': 'needs review',
    }
    documents = list(persona.documents.order_by('source_role', 'title')[:limit])
    return '\n'.join(
        f'- {document.title} [{role_labels.get(document.source_role, "needs review")}]'
        for document in documents
    ) or '(no sources held yet)'


def propose_messages(series, headlines):
    card = continuity.latest_card(series)
    recent = memory.recent_generations(series.persona, 6)
    recent_block = '\n\n'.join(
        f'[{g.created_at:%Y-%m-%d}] {g.title}: {g.markdown[:600]}' for g in recent
    ) or '(no entries yet)'
    mem = memory.memory_context(series.persona, 'Next inquiry for '+series.title, series=series)
    if memory.unified(series.persona):
        return memory.context_messages(persona_builder.persona_system(series.persona)+'\n\n'+
            PROPOSE_INSTRUCTIONS.format(title=series.title), 'Propose the next entry of '+series.title+'.',
            mem, series_premise=series.premise, library=corpus_menu(series.persona),
            fresh_headlines=headline_menu(headlines))
    return [
        {
            'role': 'system',
            'content': (
                persona_builder.persona_system(series.persona)
                + '\n\n'
                + PROPOSE_INSTRUCTIONS.format(title=series.title)
            ),
        },
        {
            'role': 'user',
            'content': (
                f'Series premise:\n{series.premise or "(none)"}\n\n'
                f'Your continuity card:\n{card.summary if card else "(none yet)"}\n\n'
                f'Recent entries:\n{recent_block}\n\n'
                f'Persona memory and series continuity (distinct interpretations):\n{mem}\n\n'
                f'Your library — choose a source when it suggests a worthwhile next inquiry:\n'
                f'{corpus_menu(series.persona)}\n\n'
                f'Fresh headlines:\n{headline_menu(headlines)}'
            ),
        },
    ]


def propose_entry(series, headlines=None, model=None):
    from studio.services.memory_engine import persona_chat
    text = persona_chat(series.persona, propose_messages(series, headlines or []), model=model,
                        kind='diary_proposal', series_id=series.pk)
    return parse_proposal(text)


def parse_proposal(text):
    cleaned = re.sub(r'```(json)?', '', text).strip()
    start, end = cleaned.find('{'), cleaned.rfind('}')
    if start != -1 and end > start:
        cleaned = cleaned[start : end + 1]
    try:
        data = json.loads(cleaned)
    except ValueError:
        return {
            'title': 'Untitled proposal',
            'pitch': text.strip()[:500],
            'inspiration': 'unknown',
            'angle': 'unknown',
        }
    return {
        'title': str(data.get('title', 'Untitled proposal')),
        'pitch': str(data.get('pitch', '')),
        'inspiration': str(data.get('inspiration', '')),
        'angle': str(data.get('angle', '')),
    }


def entry_messages(series, pitch, topic, entry_number):
    card = continuity.latest_card(series)
    mem = memory.memory_context(series.persona, topic, series=series)
    if memory.unified(series.persona):
        return memory.context_messages(persona_builder.persona_system(series.persona)+'\n\n'+
            WRITE_INSTRUCTIONS.format(title=series.title),
            f'Entry number: {entry_number}\nApproved pitch: {pitch}\nApproved topic/seed: {topic}',
            mem, series_premise=series.premise)
    return [
        {
            'role': 'system',
            'content': (
                persona_builder.persona_system(series.persona)
                + '\n\n'
                + WRITE_INSTRUCTIONS.format(title=series.title)
            ),
        },
        {
            'role': 'user',
            'content': (
                f'Entry number: {entry_number}\n'
                f'Series premise:\n{series.premise or "(none)"}\n\n'
                f'Your continuity card:\n{card.summary if card else "(none yet)"}\n\n'
                f'Approved pitch: {pitch}\n'
                f'Approved topic/seed: {topic}\n\n'
                f'Your memory:\n{mem or "(no memory yet — this is the beginning)"}'
            ),
        },
    ]


def stream_entry(series, pitch, topic, entry_number, model=None, operation_ids=None):
    from studio.services.memory_engine import persona_stream
    yield from persona_stream(series.persona, entry_messages(series, pitch, topic, entry_number),
                              model=model, kind='diary', series_id=series.pk, operation_ids=operation_ids)
