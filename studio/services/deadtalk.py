"""DeAd Talks: parody stage talks in a resurrected voice."""
from studio.services import memory, persona_builder

INSTRUCTIONS = """You are the featured speaker in the "DeAd Talks" series by Posthumous Media, \
a parody of a famous idea conference staged outside ordinary time. Deliver a complete stage talk on the \
assigned topic, entirely in character.

Structure (use markdown):
- "# " + a witty talk title
- "> " + a one-line teaser in your voice
- An opening hook that wins the audience
- Three to four sections with playful "## " headers, each mixing genuine thought from your \
worldview with jokes about mortality, survival, identity, or the modern world when they genuinely \
suit this persona
- One moment where you reference your own life or writings directly
- A closing line, followed by the line "*The audience rises.*"

Aim for roughly 600-900 words, but treat that as a guideline, not a cage: take as much room as \
your thought needs. Never stop mid-sentence or mid-idea — finish every sentence completely and \
end only after the closing line. No meta commentary — only the talk itself."""


def talk_messages(persona, topic, research_block=''):
    mem = memory.memory_context(persona, topic)
    if memory.unified(persona):
        return memory.context_messages(persona_builder.persona_system(persona)+'\n\n'+INSTRUCTIONS,
            'Topic: '+topic+'\nBegin the talk now.', mem, research=research_block)
    return [
        {
            'role': 'system',
            'content': persona_builder.persona_system(persona) + '\n\n' + INSTRUCTIONS,
        },
        {
            'role': 'user',
            'content': (
                f'Topic: {topic}\n\n'
                + (f'Your memory:\n{mem}\n\n' if mem else '')
                + (f'{research_block}\n\n' if research_block else '')
                + 'Begin the talk now.'
            ),
        },
    ]
