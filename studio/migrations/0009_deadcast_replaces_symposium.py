from django.db import migrations, models


def rename_kind(apps, schema_editor):
    Generation = apps.get_model('studio', 'Generation')
    Generation.objects.filter(kind='symposium').update(kind='deadcast')


def restore_kind(apps, schema_editor):
    Generation = apps.get_model('studio', 'Generation')
    Generation.objects.filter(kind='deadcast').update(kind='symposium')


class Migration(migrations.Migration):

    dependencies = [
        ('studio', '0008_ancienttext_record_type_tradition'),
    ]

    operations = [
        migrations.RunPython(rename_kind, restore_kind),
        migrations.AlterField(
            model_name='generation',
            name='kind',
            field=models.CharField(
                choices=[
                    ('deadcast', 'The Deadcast'),
                    ('deadtalk', 'DeAd Talk'),
                    ('diary', 'Diary Entry'),
                    ('blog', 'Blog Post'),
                ],
                max_length=20,
            ),
        ),
    ]
