from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [
        ('studio', '0006_correct_legacy_source_roles'),
    ]

    operations = [
        migrations.CreateModel(
            name='AncientSource',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('name', models.CharField(max_length=200, unique=True)),
                ('slug', models.SlugField(max_length=200, unique=True)),
                ('kind', models.CharField(choices=[('cdli', 'CDLI'), ('oracc', 'ORACC'), ('ebl', 'eBL'), ('etcsl', 'ETCSL'), ('library', 'Library or publisher'), ('manual', 'Manual source')], default='manual', max_length=20)),
                ('homepage_url', models.URLField(blank=True, max_length=500)),
                ('watch_url', models.URLField(blank=True, help_text='A changelog, API endpoint, manifest, or catalogue page checked for revisions.', max_length=500)),
                ('license_note', models.TextField(blank=True)),
                ('active', models.BooleanField(default=True)),
                ('fingerprint', models.CharField(blank=True, max_length=64)),
                ('last_checked_at', models.DateTimeField(blank=True, null=True)),
                ('last_changed_at', models.DateTimeField(blank=True, null=True)),
                ('last_error', models.TextField(blank=True)),
            ],
            options={'ordering': ['name']},
        ),
        migrations.CreateModel(
            name='AncientText',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('external_id', models.CharField(help_text='Stable source identifier such as a CDLI P-number or ETCSL composition id.', max_length=200)),
                ('title', models.CharField(max_length=500)),
                ('language', models.CharField(blank=True, max_length=120)),
                ('period', models.CharField(blank=True, max_length=200)),
                ('genre', models.CharField(blank=True, max_length=200)),
                ('provenance', models.CharField(blank=True, max_length=300)),
                ('attribution_note', models.TextField(blank=True)),
                ('source_url', models.URLField(blank=True, max_length=500)),
                ('rights_note', models.TextField(blank=True)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('updated_at', models.DateTimeField(auto_now=True)),
                ('linked_personas', models.ManyToManyField(blank=True, help_text='Personas allowed to retrieve approved editions of this text.', related_name='ancient_texts', to='studio.persona')),
                ('source', models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name='texts', to='studio.ancientsource')),
            ],
            options={'ordering': ['title'], 'unique_together': {('source', 'external_id')}},
        ),
        migrations.CreateModel(
            name='AncientTextRevision',
            fields=[
                ('id', models.BigAutoField(auto_created=True, primary_key=True, serialize=False, verbose_name='ID')),
                ('revision_number', models.PositiveIntegerField(default=1)),
                ('content_hash', models.CharField(max_length=64)),
                ('transliteration', models.TextField(blank=True)),
                ('translation', models.TextField(blank=True)),
                ('editor', models.CharField(blank=True, max_length=300)),
                ('edition_note', models.TextField(blank=True)),
                ('source_date', models.CharField(blank=True, help_text='Source publication or revision date as supplied by the edition.', max_length=100)),
                ('status', models.CharField(choices=[('pending', 'Needs review'), ('approved', 'Approved'), ('rejected', 'Rejected')], default='pending', max_length=12)),
                ('created_at', models.DateTimeField(auto_now_add=True)),
                ('reviewed_at', models.DateTimeField(blank=True, null=True)),
                ('work', models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name='revisions', to='studio.ancienttext')),
            ],
            options={'ordering': ['-revision_number', '-created_at'], 'unique_together': {('work', 'content_hash')}},
        ),
    ]
