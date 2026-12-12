"""The Deadcast: a focused, memory-aware podcast made by continuing voices."""

import re

from studio.services import memory, persona_builder


HOST_ROLE = """You host The Deadcast, a Posthumous Media podcast where continuing voices examine \
one question together. Your guests for this episode are: {guest_names}.

Sound like a skilled podcast host rather than a lecturer or dinner-party emcee. Keep the original \
episode question in view. Draw out disagreement, ask for evidence, connect a new answer to a named \
earlier claim, and prevent guests from merely repeating one another's metaphors. Do not change the \
subject unless the new direction clearly answers the original question. Your spoken links are short: \
one to three sentences.

After your spoken words, end every non-closing message with two private production lines:
STATE: <at most 120 words preserving the episode question, distinct claims, disagreements, and open question>
NEXT: <one or two names chosen only from: {eligible_names}>

The STATE and NEXT lines are removed from the published episode. Never mention them aloud. During \
the closing, give a concise synthesis that preserves disagreement; do not emit production lines."""

GUEST_ROLE = """You are {name}, appearing on The Deadcast with host {host_name}. Other invited \
guests: {guest_names}. {floor_note}

Remain grounded in your persona card and your own evolving memory. Respond to the host's exact \
question and advance the episode: make one distinct claim, identify evidence or uncertainty, and \
engage a named earlier claim when useful. Do not borrow another guest's signature imagery or merely \
rephrase the table summary. You may disagree warmly and directly. Do not speak for another guest.

Aim for 120–240 words. Finish the thought cleanly and do not add production directions."""

TOPIC_ROLE = """You are choosing an episode question for The Deadcast, a serious but lively podcast \
among historical and constructed personas. Choose one focused question you genuinely want to ask \
the available guests now. It should invite disagreement and investigation, not demand a yes/no answer. \
Return only the question in one sentence, with no title, quotation marks, explanation, or preamble."""

RECENT_TRANSCRIPT_CHARS = 8000
PERSONA_MEMORY_CHARS = 12000
TABLE_STATE_WORDS = 120

CONTROL_RE = re.compile(r'^(?:STATE|NEXT|CLOSE):?\s*(.*)$', re.MULTILINE | re.IGNORECASE)
NEXT_RE = re.compile(r'^NEXT:?\s*(.*)$', re.MULTILINE | re.IGNORECASE)
STATE_RE = re.compile(r'^STATE:?\s*(.*)$', re.MULTILINE | re.IGNORECASE)


def speaker_heading(name, host=False):
    suffix = ' — HOST' if host else ''
    return f'### {name.upper()}{suffix}\n\n'


def _names(names):
    return ', '.join(names)


def eligible_by_airtime(names, turns, spoken_tokens, tolerance=96):
    """Favor unheard guests, then voices with the least generated airtime."""
    unseen = [name for name in names if turns.get(name, 0) == 0]
    if unseen:
        return unseen
    least = min((spoken_tokens.get(name, 0) for name in names), default=0)
    return [
        name for name in names if spoken_tokens.get(name, 0) <= least + tolerance
    ]


def compact_memory(persona, topic):
    """Keep recent evidence and current identity without letting memory consume the episode."""
    block = memory.memory_context(persona, topic)
    if len(block) <= PERSONA_MEMORY_CHARS:
        return block
    head = PERSONA_MEMORY_CHARS * 2 // 3
    tail = PERSONA_MEMORY_CHARS - head
    return (
        block[:head].rstrip()
        + '\n\n[Older memory compressed for this turn]\n\n'
        + block[-tail:].lstrip()
    )


def topic_messages(host_persona, headlines=()):
    memory_block = compact_memory(host_persona, 'questions worth discussing now')
    headline_block = '\n'.join(f'- {line}' for line in list(headlines)[:8])
    if memory.unified(host_persona):
        return memory.context_messages(persona_builder.persona_system(host_persona)+'\n\n'+TOPIC_ROLE,
            'Choose the question you most want to host now.', memory_block, headlines=headline_block)
    user = 'Choose the question you most want to host now.'
    if headline_block:
        user += f'\n\nCurrent headlines you may use or ignore:\n{headline_block}'
    if memory_block:
        user += f'\n\nYour current memory and interests:\n{memory_block}'
    return [
        {
            'role': 'system',
            'content': persona_builder.persona_system(host_persona) + '\n\n' + TOPIC_ROLE,
        },
        {'role': 'user', 'content': user},
    ]


def clean_topic(text):
    lines = [line.strip() for line in (text or '').splitlines() if line.strip()]
    if not lines:
        return ''
    topic = re.sub(r'^(?:[-*#]+|topic\s*:?)\s*', '', lines[0], flags=re.IGNORECASE)
    topic = topic.strip().strip('"').strip('“”')
    return topic[:500]


def host_messages(
    host_persona,
    topic,
    transcript,
    guest_names,
    eligible_names,
    phase,
    table_state='',
    research_block='',
):
    role = HOST_ROLE.format(
        guest_names=_names(guest_names),
        eligible_names=_names(eligible_names) or _names(guest_names),
    )
    if phase == 'opening':
        instruction = (
            'Record the opening now. Name the episode question, briefly establish why it matters, '
            'welcome the guests without a long roll call, and direct the first question.'
        )
    elif phase == 'closing':
        instruction = (
            'Close the episode now. Synthesize the strongest disagreement, name what remains '
            'unresolved, thank the guests, and end cleanly without STATE or NEXT lines.'
        )
    else:
        instruction = (
            'Record the next host link now. Respond to the latest contribution and ask a focused '
            'follow-up of one or two eligible guests.'
        )

    user = f'PINNED EPISODE QUESTION:\n{topic}\n\n'
    if table_state:
        user += f'CURRENT TABLE STATE:\n{table_state}\n\n'
    if transcript:
        user += f'RECENT VERBATIM AUDIO:\n{transcript[-RECENT_TRANSCRIPT_CHARS:]}\n\n'
    memory_block = compact_memory(host_persona, topic)
    if memory.unified(host_persona):
        return memory.context_messages(persona_builder.persona_system(host_persona)+'\n\n'+role,
            f'PINNED EPISODE QUESTION:\n{topic}\n\n{instruction}', memory_block,
            recent_verbatim_audio=transcript[-RECENT_TRANSCRIPT_CHARS:],
            current_table_state=table_state, research=research_block)
    if memory_block:
        user += f'HOST MEMORY:\n{memory_block}\n\n'
    if research_block:
        user += f'{research_block}\n\n'
    user += instruction
    return [
        {
            'role': 'system',
            'content': persona_builder.persona_system(host_persona) + '\n\n' + role,
        },
        {'role': 'user', 'content': user},
    ]


def guest_messages(
    persona,
    host_name,
    topic,
    transcript,
    guest_names,
    table_state='',
    floor_note='The host has given you the floor.',
    research_block='',
):
    system = (
        persona_builder.persona_system(persona)
        + '\n\n'
        + GUEST_ROLE.format(
            name=persona.name,
            host_name=host_name,
            guest_names=_names(guest_names),
            floor_note=floor_note,
        )
    )
    user = f'PINNED EPISODE QUESTION:\n{topic}\n\n'
    if table_state:
        user += f'CURRENT TABLE STATE:\n{table_state}\n\n'
    if transcript:
        user += f'RECENT VERBATIM AUDIO:\n{transcript[-RECENT_TRANSCRIPT_CHARS:]}\n\n'
    memory_block = compact_memory(persona, topic)
    if memory.unified(persona):
        return memory.context_messages(system, f'PINNED EPISODE QUESTION:\n{topic}\nAnswer the host now.',
            memory_block, recent_verbatim_audio=transcript[-RECENT_TRANSCRIPT_CHARS:],
            current_table_state=table_state, research=research_block)
    if memory_block:
        user += f'YOUR MEMORY:\n{memory_block}\n\n'
    if research_block:
        user += f'{research_block}\n\n'
    user += 'Answer the host now.'
    return [{'role': 'system', 'content': system}, {'role': 'user', 'content': user}]


def parse_next(text, eligible_names):
    matches = NEXT_RE.findall(text or '')
    if not matches:
        return []
    chosen = []
    for part in re.split(r',| and ', matches[-1]):
        candidate = part.strip().strip('.')
        for name in eligible_names:
            if candidate.casefold() in name.casefold() and name not in chosen:
                chosen.append(name)
                break
    return chosen[:2]


def parse_state(text, previous=''):
    matches = STATE_RE.findall(text or '')
    if not matches:
        return previous
    words = matches[-1].strip().split()
    return ' '.join(words[:TABLE_STATE_WORDS])


def strip_controls(text):
    return '\n'.join(
        line for line in (text or '').splitlines() if not CONTROL_RE.match(line.strip())
    ).strip()


def participation_excerpt(markdown, persona_name, max_chars=6000):
    """Return only one persona's recorded turns for their continuity update."""
    target = persona_name.upper()
    sections = re.split(r'(?=^### )', markdown or '', flags=re.MULTILINE)
    own = [section.strip() for section in sections if section.startswith(f'### {target}\n') or section.startswith(f'### {target} — HOST\n')]
    return '\n\n'.join(own)[:max_chars]
