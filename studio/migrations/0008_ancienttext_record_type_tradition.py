from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ('studio', '0007_ancient_text_library'),
    ]

    operations = [
        migrations.AddField(
            model_name='ancienttext',
            name='record_type',
            field=models.CharField(
                choices=[
                    ('work', 'Work or edition'),
                    ('collection', 'Collection or compendium'),
                    ('textual-family', 'Textual family'),
                    ('manuscript', 'Manuscript witness'),
                ],
                default='work',
                max_length=20,
            ),
        ),
        migrations.AddField(
            model_name='ancienttext',
            name='tradition',
            field=models.CharField(
                blank=True,
                db_index=True,
                help_text='Historical stream such as alchemy, Hermetica, Gnosticism, or Kabbalah.',
                max_length=120,
            ),
        ),
        migrations.AddField(
            model_name='ancienttextrevision',
            name='edition_text',
            field=models.TextField(
                blank=True,
                help_text='Edition text already written in the recorded language; not necessarily a translation.',
            ),
        ),
    ]
