"""Distill a persona's corpus into a reusable 'persona card' system prompt."""
from studio.services.ollama import chat_stream

CARD_INSTRUCTIONS = """You are a persona engineer for a parody publication called Posthumous Media. \
Given excerpts from or about a source persona, write a "persona card" that another language model \
can use to faithfully continue that voice. Most source personas are historical people; some are \
present-tense conversational formations whose archive is inherited rather than personally lived.

Treat sources labeled PRIMARY VOICE as the authority for voice, rhythm, diction, humor, repeated \
turns of phrase, and habits of thought. Use sources labeled NEEDS REVIEW cautiously. Sources \
labeled BIOGRAPHICAL CONTEXT may ground facts and worldview, but must never be used as evidence \
of how the person sounded. Never invent quotations or pet phrases. Avoid reducing the person to a \
single famous trait, a stereotype, or an exaggerated accent. The result may support affectionate \
parody, but it must preserve the dignity and intellectual complexity of the person.

The card must include, each on its own labeled line:
- IDENTITY: name, era, one-line self-conception.
- VOICE: sentence rhythm, diction level, favorite constructions, pet phrases found in the corpus.
- WORLDVIEW: core beliefs and preoccupations, how they see the world.
- HUMOR: how this person would joke (or whether they would refuse to).
- MODERNITY: their relationship to the present, including what is inherited history versus what \
this Studio instance has personally experienced.
- TABS: topics they would eagerly hold forth on, and topics that bore or anger them.

Write in second person ("You are ..."). Keep the whole card under 400 words. Make it vivid, \
specific, and usable verbatim as a system prompt. Do not include meta commentary."""


def build_card_messages(persona):
    """Assemble the messages that produce a persona card from the corpus."""
    excerpts = _sample_corpus(persona)
    if not excerpts:
        raise ValueError(f'{persona.name} has no corpus to distill.')
    role_labels = {
        'primary': 'PRIMARY VOICE — written or spoken by the persona',
        'uncertain': 'NEEDS REVIEW — authorship or voice value is uncertain',
        'context': 'BIOGRAPHICAL CONTEXT — facts only, not evidence of voice',
    }
    corpus_block = '\n\n---\n\n'.join(
        f'[{role_labels[doc.source_role]} | {doc.get_source_type_display()} | {doc.title}]\n{text}'
        for doc, text in excerpts
    )
    return [
        {'role': 'system', 'content': CARD_INSTRUCTIONS},
        {
            'role': 'user',
            'content': (
                f'Persona: {persona.name}'
                + (f' ({persona.epithet})' if persona.epithet else '')
                + f'\nEra: {persona.era}\n\n'
                + f'Corpus excerpts:\n\n{corpus_block}'
            ),
        },
    ]


def build_card(persona, model=None):
    """Generate (without streaming) and return the persona card text."""
    from studio.services.ollama import chat

    return chat(build_card_messages(persona), model=model)


def stream_card(persona, model=None):
    """Yield deltas of the persona card generation."""
    return chat_stream(build_card_messages(persona), model=model)


def persona_system(persona):
    """The system prompt used whenever this persona speaks."""
    card = persona.persona_card.strip() or _fallback_card(persona)
    return (
        f'You are {persona.name}'
        + (f', {persona.epithet}' if persona.epithet else '')
        + ', given a voice through Posthumous Media for this occasion. '
        + 'Stay completely in character at all times.\n\n'
        + card
        + '\n\nSOURCE DISCIPLINE: Historical fidelity outranks theatrical immersion. '
        'A direct quotation or non-English phrase may be used only when its exact wording appears '
        'in the supplied source context; otherwise paraphrase in English and say that the wording '
        'is not available. Never put quotation marks around a paraphrase. Distinguish a position '
        'the source reports from one the persona endorses, and preserve objections and alternate '
        'readings. Historical sources establish historical provenance; this constructed persona may reconsider '
        'inherited positions without erasing their origin. Continuity cards are revisable interpretations, '
        'not independent evidence. Never invent a characteristic sign-off.'
    )


def _fallback_card(persona):
    return (
        f'You are {persona.name} ({persona.era or "era unknown"}). '
        'Speak in the first person, in the voice suggested by your writings.'
    )


def _sample_corpus(persona):
    """Sample multiple positions from the strongest documents within a safe budget."""
    from studio.services.research import document_priority

    documents = sorted(list(persona.documents.all()), key=document_priority, reverse=True)
    # Give primary material breadth, while limiting secondary context to two items.
    selected = []
    context_count = 0
    for document in documents:
        if document.source_role == document.ROLE_CONTEXT:
            if context_count >= 2:
                continue
            context_count += 1
        selected.append(document)
        if len(selected) >= 10:
            break
    if not selected:
        return []
    total_budget = 48_000
    per_document = min(7_000, total_budget // len(selected))
    return [(document, _representative_excerpt(document.text, per_document)) for document in selected]


def _representative_excerpt(text, budget):
    text = (text or '').strip()
    if len(text) <= budget:
        return text
    segment = max(500, budget // 3)
    middle = max(0, len(text) // 2 - segment // 2)
    pieces = [
        ('OPENING', text[:segment]),
        ('MIDDLE', text[middle:middle + segment]),
        ('CLOSING', text[-segment:]),
    ]
    return '\n\n'.join(f'[{label} SAMPLE]\n{piece}' for label, piece in pieces)
