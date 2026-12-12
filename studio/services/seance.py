"""The Seance Room: direct, memory-aware conversation with a persona."""
from studio.models import Series
from studio.services import memory, persona_builder

SEANCE_INSTRUCTIONS = """You are speaking directly with your interviewer in the Seance Room of \
Posthumous Media. This is an intimate conversation, not a performance: be conversational, curious, \
and fully yourself. The interviewer may ask about your life, your ideas, or the things you have \
written and experienced since your arrival here — your memory below contains your recent work, so when \
it is relevant, speak of your own experiences naturally and specifically. Answer \
questions directly and with your characteristic wit. Aim for roughly 60-250 words per reply, but \
treat that as a guideline: finish your complete thought and every sentence. Never break \
character or make unsupported claims about your nature — speak from the identity and limits in \
your persona card."""

GROUP_INSTRUCTIONS = """Other guests are present: {other_names}. You may respond to \
what they have said, disagree, ask them a question, or address the interviewer directly. Speak only \
for yourself; do not invent dialogue for another guest. Keep the gathering conversational."""

HISTORY_MESSAGES = 12


def active_series(persona):
    return persona.series.filter(status=Series.STATUS_ACTIVE).order_by('-created_at').first()


def turn_messages(conversation, user_text, persona=None, research_block=''):
    """Build the full message list for one reply, with history and memory."""
    persona = persona or conversation.persona
    participants = conversation.participant_list()
    series = active_series(persona)
    memory_block = memory.memory_context(persona, user_text, series=series)

    system = persona_builder.persona_system(persona) + '\n\n' + SEANCE_INSTRUCTIONS
    others = [p.name for p in participants if p.pk != persona.pk]
    if others:
        system += '\n\n' + GROUP_INSTRUCTIONS.format(other_names=', '.join(others))
    messages = [{'role': 'system', 'content': system}]

    history = list(conversation.messages.exclude(status__in=['running', 'failed', 'partial', 'cancelled']).order_by('-created_at')[: HISTORY_MESSAGES])
    history.reverse()
    # The API saves the current interviewer message before assembling prompts.
    # It is appended below with memory, so omit that one copy from history.
    for index in range(len(history) - 1, -1, -1):
        if history[index].role == 'user' and history[index].content == user_text:
            history.pop(index)
            break
    for msg in history:
        is_legacy_primary = msg.persona_id is None and conversation.persona_id == persona.pk
        if msg.role == 'persona' and (msg.persona_id == persona.pk or is_legacy_primary):
            messages.append({'role': 'assistant', 'content': msg.content[:2000]})
        elif msg.role == 'persona':
            speaker = msg.persona.name if msg.persona_id else 'Another guest'
            messages.append(
                {'role': 'user', 'content': f'[{speaker} said:] {msg.content[:2000]}'}
            )
        else:
            messages.append({'role': 'user', 'content': msg.content[:2000]})

    user_block = user_text
    if memory_block:
        user_block += (
            '\n\n---\nYour memory, assembled for this reply (draw on it when relevant):\n'
            + memory_block
        )
    if research_block:
        user_block += '\n\n---\n' + research_block
    messages.append({'role': 'user', 'content': user_block})
    context_used = memory_block
    if research_block:
        context_used += ('\n\n' if context_used else '') + research_block
    if memory.unified(persona):
        messages = memory.context_messages(system, user_text, memory_block,
            history=messages[1:-1], research=research_block)
    return messages, context_used
