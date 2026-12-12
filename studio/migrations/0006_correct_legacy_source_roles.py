from django.db import migrations


CONTEXT_TITLE_CUES = (
    'biography',
    'life of',
    'history of',
    'study of',
    'recollections of',
)


def correct_legacy_roles(apps, schema_editor):
    CorpusDocument = apps.get_model('studio', 'CorpusDocument')
    # Before the source-role UI existed, Gutenberg imports did not retain a
    # verified author relationship. Return them to review instead of making a
    # potentially disrespectful authorship claim.
    CorpusDocument.objects.filter(source_type='gutenberg', source_role='primary').update(
        source_role='uncertain'
    )
    for document in CorpusDocument.objects.filter(source_role='uncertain'):
        title = document.title.lower()
        if any(cue in title for cue in CONTEXT_TITLE_CUES):
            document.source_role = 'context'
            document.save(update_fields=['source_role'])


class Migration(migrations.Migration):

    dependencies = [
        ('studio', '0005_corpus_source_roles'),
    ]

    operations = [
        migrations.RunPython(correct_legacy_roles, migrations.RunPython.noop),
    ]
