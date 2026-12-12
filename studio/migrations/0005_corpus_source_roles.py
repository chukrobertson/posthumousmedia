from django.db import migrations, models


def classify_existing_documents(apps, schema_editor):
    CorpusDocument = apps.get_model('studio', 'CorpusDocument')
    CorpusDocument.objects.filter(source_type='sep').update(source_role='context')


class Migration(migrations.Migration):

    dependencies = [
        ('studio', '0004_hydrate_existing_afterlife_memory'),
    ]

    operations = [
        migrations.AlterField(
            model_name='corpusdocument',
            name='source_type',
            field=models.CharField(
                choices=[
                    ('sep', 'SEP Entry'),
                    ('gutenberg', 'Project Gutenberg'),
                    ('paste', 'Pasted Text'),
                    ('upload', 'Uploaded File'),
                    ('url', 'Fetched URL'),
                    ('archive', 'Internet Archive'),
                    ('wikisource', 'Wikisource'),
                ],
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name='corpusdocument',
            name='source_role',
            field=models.CharField(
                choices=[
                    ('primary', 'Primary voice'),
                    ('context', 'Biographical context'),
                    ('uncertain', 'Needs review'),
                ],
                default='uncertain',
                help_text="Whether this text contains the persona's own voice or context about them.",
                max_length=12,
            ),
        ),
        migrations.RunPython(classify_existing_documents, migrations.RunPython.noop),
    ]
