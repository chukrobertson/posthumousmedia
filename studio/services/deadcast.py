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
the closing, give a concise synthesis that preserves disagreement; do not emit production lines.
Attribute a guest's position only to their supplied recorded words. Your table-state notes are your
fallible summary, not additional guest speech or independent evidence. A missing or empty turn is
not a recorded contribution or proof of a voluntary refusal; do not invent a response to fill it."""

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

CONTROL_RE = re.compile(r'^[ \t]*(?:STATE|NEXT|CLOSE):[ \t]*(.*)$', re.MULTILINE | re.IGNORECASE)
NEXT_RE = re.compile(r'^[ \t]*NEXT:[ \t]*(.*)$', re.MULTILINE | re.IGNORECASE)
STATE_RE = re.compile(r'^[ \t]*STATE:[ \t]*(.*)$', re.MULTILINE | re.IGNORECASE)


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
        user += f'HOST NOTES (fallible summary, not additional guest speech):\n{table_state}\n\n'
    if transcript:
        user += f'RECENT VERBATIM AUDIO:\n{transcript[-RECENT_TRANSCRIPT_CHARS:]}\n\n'
    memory_block = compact_memory(host_persona, topic)
    if memory.unified(host_persona):
        return memory.context_messages(persona_builder.persona_system(host_persona)+'\n\n'+role,
            f'PINNED EPISODE QUESTION:\n{topic}\n\n{instruction}', memory_block,
            recent_verbatim_audio=transcript[-RECENT_TRANSCRIPT_CHARS:],
            host_notes=('Fallible host summary; not additional guest speech:\n'+table_state) if table_state else '', research=research_block)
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
        user += f'HOST NOTES (fallible summary, not additional guest speech):\n{table_state}\n\n'
    if transcript:
        user += f'RECENT VERBATIM AUDIO:\n{transcript[-RECENT_TRANSCRIPT_CHARS:]}\n\n'
    memory_block = compact_memory(persona, topic)
    if memory.unified(persona):
        return memory.context_messages(system, f'PINNED EPISODE QUESTION:\n{topic}\nAnswer the host now.',
            memory_block, recent_verbatim_audio=transcript[-RECENT_TRANSCRIPT_CHARS:],
            host_notes=('Fallible host summary; not additional guest speech:\n'+table_state) if table_state else '', research=research_block)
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
        if not candidate:continue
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


def has_spoken_words(text):
    """Formatting labels alone are not a contribution or a voluntary decision."""
    return any(line.strip() and not re.match(r'^#{1,6}[ \t]+',line.strip()) for line in (text or '').splitlines())


def transcript_turns(markdown, participant_names=None):
    """Parse application speaker labels, retaining inner argument headings.

    A legacy uncredited HOST marker is still a boundary, never another guest's
    words. This is a text-presence check, not proof of historical delivery.
    """
    names={name.casefold():name for name in participant_names or []}
    markers=[]
    for match in re.finditer(r'^#{2,3}[ \t]+([^\r\n]+)[ \t]*$',markdown or '',re.MULTILINE):
        label=match.group(1).strip()
        speaker=re.sub(r'[ \t]+[—-][ \t]+HOST$','',label,flags=re.IGNORECASE)
        host=speaker!=label
        if names and speaker.casefold() not in names and not host:continue
        markers.append((match,names.get(speaker.casefold(),speaker),host))
    return [{'speaker':name,'host':host,'heading':match.group(0),
        'body':(markdown or '')[match.end():markers[index+1][0].start() if index+1<len(markers) else len(markdown or '')].strip()}
        for index,(match,name,host) in enumerate(markers)]


def transcript_integrity(markdown, participant_names):
    names=list(dict.fromkeys(participant_names));turns=transcript_turns(markdown,names)
    if not turns:return {'status':'unverified_format','missing_speakers':[],
        'empty_turns':0,'notice':'Older transcript format; speaker completeness could not be checked.'}
    spoken={turn['speaker'].casefold() for turn in turns if has_spoken_words(turn['body'])}
    missing=[name for name in names if name.casefold() not in spoken]
    empty=sum(not has_spoken_words(turn['body']) for turn in turns)
    incomplete=bool(missing or empty)
    return {'status':'incomplete' if incomplete else 'text_present','missing_speakers':missing,
        'empty_turns':empty,'notice':('This saved transcript has incomplete speaker text'+
            ('. No recorded words are present for: '+', '.join(missing) if missing else '')+
            '. Host descriptions do not recover missing contributions. The original text is preserved.') if incomplete else ''}


def validate_transcript(markdown, participant_names):
    names=list(dict.fromkeys(participant_names))
    integrity=transcript_integrity(markdown,names)
    if not 2<=len(names)<=6 or integrity['status']!='text_present':
        raise ValueError('A complete Deadcast needs recorded words from each of its 2–6 credited speakers; headings alone are not speech.')
    return integrity


def participation_excerpt(markdown, persona_name, max_chars=6000, participant_names=None):
    """Return only one persona's recorded turns for their continuity update."""
    own=[turn['heading']+'\n\n'+turn['body'] for turn in transcript_turns(markdown,participant_names)
        if turn['speaker'].casefold()==persona_name.casefold() and has_spoken_words(turn['body'])]
    return '\n\n'.join(own)[:max_chars]
