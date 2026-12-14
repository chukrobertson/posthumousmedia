from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils import timezone
from django.core.serializers.json import DjangoJSONEncoder
import uuid


class Persona(models.Model):
    """A historical, relational, or transparently constructed Studio voice."""

    STATUS_DRAFT = 'draft'
    STATUS_READY = 'ready'
    STATUS_CHOICES = [
        (STATUS_DRAFT, 'Draft'),
        (STATUS_READY, 'Ready'),
    ]

    name = models.CharField(max_length=200, unique=True)
    slug = models.SlugField(max_length=200, unique=True)
    epithet = models.CharField(max_length=200, blank=True)
    era = models.CharField(max_length=100, blank=True)
    blurb = models.TextField(blank=True)
    sep_slugs = models.TextField(
        blank=True,
        help_text="Comma-separated SEP entry slugs suggested for this figure.",
    )
    gutenberg_terms = models.TextField(
        blank=True,
        help_text="Comma-separated Gutenberg search terms for this figure's works.",
    )
    persona_card = models.TextField(
        blank=True,
        help_text="Distilled voice/style/worldview instructions used as the system prompt.",
    )
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_DRAFT)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name

    @property
    def corpus_doc_count(self):
        return self.documents.count()

    @property
    def corpus_word_count(self):
        return sum(d.word_count for d in self.documents.all()) or 0

    @property
    def is_summonable(self):
        return self.persona_card.strip() != ''


class CorpusDocument(models.Model):
    """A single work (or excerpt) in a persona's corpus."""

    SOURCE_SEP = 'sep'
    SOURCE_GUTENBERG = 'gutenberg'
    SOURCE_PASTE = 'paste'
    SOURCE_UPLOAD = 'upload'
    SOURCE_URL = 'url'
    SOURCE_ARCHIVE = 'archive'
    SOURCE_WIKISOURCE = 'wikisource'
    SOURCE_CHOICES = [
        (SOURCE_SEP, 'SEP Entry'),
        (SOURCE_GUTENBERG, 'Project Gutenberg'),
        (SOURCE_PASTE, 'Pasted Text'),
        (SOURCE_UPLOAD, 'Uploaded File'),
        (SOURCE_URL, 'Fetched URL'),
        (SOURCE_ARCHIVE, 'Internet Archive'),
        (SOURCE_WIKISOURCE, 'Wikisource'),
    ]

    ROLE_PRIMARY = 'primary'
    ROLE_CONTEXT = 'context'
    ROLE_UNCERTAIN = 'uncertain'
    ROLE_CHOICES = [
        (ROLE_PRIMARY, 'Primary voice'),
        (ROLE_CONTEXT, 'Biographical context'),
        (ROLE_UNCERTAIN, 'Needs review'),
    ]

    persona = models.ForeignKey(Persona, on_delete=models.CASCADE, related_name='documents')
    source_type = models.CharField(max_length=20, choices=SOURCE_CHOICES)
    source_ref = models.CharField(max_length=500, blank=True)
    source_role = models.CharField(
        max_length=12,
        choices=ROLE_CHOICES,
        default=ROLE_UNCERTAIN,
        help_text='Whether this text contains the persona\'s own voice or context about them.',
    )
    title = models.CharField(max_length=500)
    text = models.TextField()
    word_count = models.IntegerField(default=0)
    imported_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-imported_at']

    def __str__(self):
        return f'{self.persona.name}: {self.title}'


class AncientSource(models.Model):
    """A maintained scholarly collection watched by the Ancient Text Library."""

    KIND_CDLI = 'cdli'
    KIND_ORACC = 'oracc'
    KIND_EBL = 'ebl'
    KIND_ETCSL = 'etcsl'
    KIND_LIBRARY = 'library'
    KIND_MANUAL = 'manual'
    KIND_CHOICES = [
        (KIND_CDLI, 'CDLI'),
        (KIND_ORACC, 'ORACC'),
        (KIND_EBL, 'eBL'),
        (KIND_ETCSL, 'ETCSL'),
        (KIND_LIBRARY, 'Library or publisher'),
        (KIND_MANUAL, 'Manual source'),
    ]

    name = models.CharField(max_length=200, unique=True)
    slug = models.SlugField(max_length=200, unique=True)
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, default=KIND_MANUAL)
    homepage_url = models.URLField(max_length=500, blank=True)
    watch_url = models.URLField(
        max_length=500,
        blank=True,
        help_text='A changelog, API endpoint, manifest, or catalogue page checked for revisions.',
    )
    license_note = models.TextField(blank=True)
    active = models.BooleanField(default=True)
    fingerprint = models.CharField(max_length=64, blank=True)
    last_checked_at = models.DateTimeField(null=True, blank=True)
    last_changed_at = models.DateTimeField(null=True, blank=True)
    last_error = models.TextField(blank=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class AncientText(models.Model):
    """A work or physical manuscript witness, kept distinct from its revisions."""

    RECORD_WORK = 'work'
    RECORD_COLLECTION = 'collection'
    RECORD_TEXTUAL_FAMILY = 'textual-family'
    RECORD_MANUSCRIPT = 'manuscript'
    RECORD_CHOICES = [
        (RECORD_WORK, 'Work or edition'),
        (RECORD_COLLECTION, 'Collection or compendium'),
        (RECORD_TEXTUAL_FAMILY, 'Textual family'),
        (RECORD_MANUSCRIPT, 'Manuscript witness'),
    ]

    source = models.ForeignKey(
        AncientSource, on_delete=models.PROTECT, related_name='texts'
    )
    external_id = models.CharField(
        max_length=200,
        help_text='Stable source identifier such as a CDLI P-number or ETCSL composition id.',
    )
    title = models.CharField(max_length=500)
    record_type = models.CharField(
        max_length=20, choices=RECORD_CHOICES, default=RECORD_WORK
    )
    tradition = models.CharField(
        max_length=120,
        blank=True,
        db_index=True,
        help_text='Historical stream such as alchemy, Hermetica, Gnosticism, or Kabbalah.',
    )
    language = models.CharField(max_length=120, blank=True)
    period = models.CharField(max_length=200, blank=True)
    genre = models.CharField(max_length=200, blank=True)
    provenance = models.CharField(max_length=300, blank=True)
    attribution_note = models.TextField(blank=True)
    source_url = models.URLField(max_length=500, blank=True)
    rights_note = models.TextField(blank=True)
    linked_personas = models.ManyToManyField(
        Persona,
        related_name='ancient_texts',
        blank=True,
        help_text='Personas allowed to retrieve approved editions of this text.',
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['title']
        unique_together = [('source', 'external_id')]

    def __str__(self):
        return f'{self.title} [{self.source.name}:{self.external_id}]'

    @property
    def latest_approved(self):
        return self.revisions.filter(status=AncientTextRevision.STATUS_APPROVED).first()


class AncientTextRevision(models.Model):
    """One immutable scholarly edition/translation snapshot awaiting review."""

    STATUS_PENDING = 'pending'
    STATUS_APPROVED = 'approved'
    STATUS_REJECTED = 'rejected'
    STATUS_CHOICES = [
        (STATUS_PENDING, 'Needs review'),
        (STATUS_APPROVED, 'Approved'),
        (STATUS_REJECTED, 'Rejected'),
    ]

    work = models.ForeignKey(
        AncientText, on_delete=models.CASCADE, related_name='revisions'
    )
    revision_number = models.PositiveIntegerField(default=1)
    content_hash = models.CharField(max_length=64)
    transliteration = models.TextField(blank=True)
    translation = models.TextField(blank=True)
    edition_text = models.TextField(
        blank=True,
        help_text='Edition text already written in the recorded language; not necessarily a translation.',
    )
    editor = models.CharField(max_length=300, blank=True)
    edition_note = models.TextField(blank=True)
    source_date = models.CharField(
        max_length=100,
        blank=True,
        help_text='Source publication or revision date as supplied by the edition.',
    )
    status = models.CharField(
        max_length=12, choices=STATUS_CHOICES, default=STATUS_PENDING
    )
    created_at = models.DateTimeField(auto_now_add=True)
    reviewed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-revision_number', '-created_at']
        unique_together = [('work', 'content_hash')]

    def __str__(self):
        return f'{self.work.title}, revision {self.revision_number}'

    @property
    def text(self):
        parts = [
            self.work.title,
            self.work.language,
            self.work.period,
            self.work.genre,
            self.work.provenance,
            self.work.attribution_note,
            self.edition_note,
            self.transliteration,
            self.translation,
            self.edition_text,
        ]
        return '\n'.join(part for part in parts if part)

    @property
    def word_count(self):
        return len(self.text.split())


class Series(models.Model):
    """A recurring narrative publication by a persona (e.g. Ada's diary)."""

    STATUS_ACTIVE = 'active'
    STATUS_RETIRED = 'retired'
    STATUS_CHOICES = [(STATUS_ACTIVE, 'Active'), (STATUS_RETIRED, 'Retired')]

    persona = models.ForeignKey(Persona, on_delete=models.CASCADE, related_name='series')
    title = models.CharField(max_length=300)
    slug = models.SlugField(max_length=300)
    premise = models.TextField(
        blank=True,
        help_text="Narrative premise and style guide for the series.",
    )
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_ACTIVE)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name_plural = 'series'
        unique_together = [('persona', 'slug')]

    def __str__(self):
        return f'{self.title} — {self.persona.name}'

    def next_entry_number(self):
        last = self.entries.order_by('-entry_number').first()
        return (last.entry_number + 1) if last else 1


class ContinuityCard(models.Model):
    """The evolving state of a persona within a series: themes, arcs, running
    motifs, and queued callbacks. Versioned so old states are recoverable."""

    persona = models.ForeignKey(
        Persona, on_delete=models.CASCADE, related_name='continuity_cards'
    )
    series = models.ForeignKey(Series, on_delete=models.CASCADE, related_name='continuity_cards')
    version = models.IntegerField(default=1)
    summary = models.TextField(blank=True)
    updated_at = models.DateTimeField(auto_now_add=True)

    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT,
                               related_name='children')
    source_generation = models.ForeignKey('Generation', null=True, blank=True,
                                          on_delete=models.SET_NULL, related_name='derived_series_cards')
    provenance = models.JSONField(default=dict)

    class Meta:
        ordering = ['-version']
        unique_together = [('series', 'version')]

    def __str__(self):
        return f'{self.series.title} v{self.version}'


class PersonaContinuityCard(models.Model):
    """The persona's evolving state across their whole afterlife: how Deadcasts,
    interviews, and writings have changed them. Positions may drift from the
    historical self — the afterlife changes everyone. Versioned."""

    persona = models.ForeignKey(Persona, on_delete=models.CASCADE, related_name='persona_cards')
    version = models.IntegerField(default=1)
    summary = models.TextField(blank=True)
    event_label = models.CharField(max_length=200, blank=True)
    updated_at = models.DateTimeField(auto_now_add=True)

    parent = models.ForeignKey('self', null=True, blank=True, on_delete=models.PROTECT,
                               related_name='children')
    sources = models.ManyToManyField('ConservedEncounter', blank=True, related_name='interpretations')
    provenance = models.JSONField(default=dict)
    model = models.CharField(max_length=100, blank=True)
    mode = models.CharField(max_length=30, default='unknown')

    class Meta:
        ordering = ['-version']
        unique_together = [('persona', 'version')]

    def __str__(self):
        return f'{self.persona.name} v{self.version}'


class Generation(models.Model):
    """A finished piece of content produced by the studio."""

    KIND_DEADCAST = 'deadcast'
    KIND_DEADTALK = 'deadtalk'
    KIND_DIARY = 'diary'
    KIND_BLOG = 'blog'
    KIND_CHOICES = [
        (KIND_DEADCAST, 'The Deadcast'),
        (KIND_DEADTALK, 'DeAd Talk'),
        (KIND_DIARY, 'Diary Entry'),
        (KIND_BLOG, 'Blog Post'),
    ]

    STATUS_COMPLETE = 'complete'
    STATUS_PARTIAL = 'partial'
    STATUS_FAILED = 'failed'
    STATUS_CHOICES = [
        (STATUS_COMPLETE, 'Complete'),
        (STATUS_PARTIAL, 'Partial'),
        (STATUS_FAILED, 'Failed'),
    ]

    kind = models.CharField(max_length=20, choices=KIND_CHOICES)
    title = models.CharField(max_length=500)
    personas = models.ManyToManyField(Persona, related_name='generations')
    series = models.ForeignKey(
        Series, null=True, blank=True, on_delete=models.SET_NULL, related_name='entries'
    )
    entry_number = models.IntegerField(null=True, blank=True)
    prompt = models.TextField(blank=True)
    markdown = models.TextField()
    model = models.CharField(max_length=100, blank=True)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=STATUS_COMPLETE)
    file_path = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ['-created_at']

    def __str__(self):
        return f'{self.get_kind_display()}: {self.title}'

    @property
    def filename(self):
        return self.file_path.split('/')[-1] if self.file_path else ''


class EmbeddingRecord(models.Model):
    """Cached embedding vector for corpus documents and generations."""

    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveIntegerField()
    content_object = GenericForeignKey('content_type', 'object_id')
    vector = models.TextField(blank=True, help_text="JSON list of floats")
    model = models.CharField(max_length=100, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        unique_together = [('content_type', 'object_id')]

    def __str__(self):
        return f'{self.content_type} #{self.object_id}'


class NewsFeed(models.Model):
    title = models.CharField(max_length=200)
    url = models.URLField(max_length=500)
    active = models.BooleanField(default=True)

    class Meta:
        ordering = ['title']

    def __str__(self):
        return self.title


class AppSetting(models.Model):
    key = models.CharField(max_length=100, unique=True)
    value = models.TextField(blank=True)

    def __str__(self):
        return self.key


class Conversation(models.Model):
    """A memory-aware seance with one or more personas.

    ``persona`` is retained as the primary/legacy participant so existing
    conversations and links remain valid. New code should use ``participants``.
    """

    persona = models.ForeignKey(Persona, null=True, blank=True, on_delete=models.CASCADE, related_name='conversations')
    channel = models.CharField(max_length=10,default='seance',choices=[('seance','Séance'),('agora','Agora')])
    participants = models.ManyToManyField(
        Persona, related_name='group_conversations', blank=True
    )
    title = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-updated_at']

    def __str__(self):
        return self.display_title()

    def display_title(self):
        if self.title:
            return self.title
        names = self.participant_names()
        return f'Seance with {names}'

    def participant_list(self):
        """Return participants in stable selection order, including legacy rows."""
        if not self.pk:
            return [self.persona] if self.persona_id else []
        people = list(self.participants.exclude(pk=self.persona_id).order_by('pk'))
        if self.persona_id:
            people.insert(0, self.persona)
        return people

    def participant_names(self):
        people = self.participant_list()
        if not people:
            return 'the departed'
        if len(people) == 1:
            return people[0].name
        if len(people) == 2:
            return f'{people[0].name} and {people[1].name}'
        return ', '.join(p.name for p in people[:-1]) + f', and {people[-1].name}'


class ChatMessage(models.Model):
    ROLE_USER = 'user'
    ROLE_PERSONA = 'persona'
    ROLE_CHOICES = [(ROLE_USER, 'User'), (ROLE_PERSONA, 'Persona')]

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name='messages')
    persona = models.ForeignKey(
        Persona,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name='seance_messages',
        help_text='The persona speaking; blank for the interviewer.',
    )
    role = models.CharField(max_length=10, choices=ROLE_CHOICES)
    content = models.TextField()
    status = models.CharField(max_length=20, default='legacy_unknown')
    memory_used = models.TextField(
        blank=True,
        help_text="Snapshot of the memory block the persona drew on for this reply.",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['created_at']

    def __str__(self):
        speaker = self.persona.name if self.persona_id else self.get_role_display()
        return f'{speaker}: {self.content[:60]}'


class PersonaMemoryConfig(models.Model):
    """Unified production capabilities; old mode fields retain experimental settings."""

    persona = models.OneToOneField(Persona, on_delete=models.CASCADE, related_name='memory_config')
    profile = models.CharField(max_length=20, default='unified', choices=[
        ('unified', 'Unified memory'), ('experimental', 'Historical experiment')])
    consolidation = models.CharField(max_length=20, default='conservator', choices=[
        ('legacy', 'Legacy Archivist'), ('passive', 'Passive Conservation'),
        ('conservator', 'Persona Conservator'),
    ])
    introspection_enabled = models.BooleanField(default=True)
    context_chars = models.PositiveIntegerField(default=16000)
    output_tokens = models.PositiveIntegerField(default=1200)
    max_tool_calls = models.PositiveSmallIntegerField(default=3)
    forked_from = models.ForeignKey(Persona, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name='experimental_forks')
    forked_at = models.DateTimeField(null=True, blank=True)


class ConservedEncounterQuerySet(models.QuerySet):
    def bulk_create(self, objs, batch_size=None, ignore_conflicts=False, update_conflicts=False,
                    update_fields=None, unique_fields=None):
        if update_conflicts:
            raise ValueError('Conserved encounters are immutable.')
        return super().bulk_create(objs,batch_size=batch_size,ignore_conflicts=ignore_conflicts,
            update_conflicts=False,update_fields=update_fields,unique_fields=unique_fields)
    def update(self, **kwargs):
        raise ValueError('Conserved encounters are immutable; append a new encounter instead.')

    def delete(self):
        raise ValueError('Conserved encounters are immutable.')

    def bulk_update(self, *args, **kwargs):
        raise ValueError('Conserved encounters are immutable.')


class ConservedEncounter(models.Model):
    """Append-only application snapshots; interpretations never overwrite these."""

    persona = models.ForeignKey(Persona, on_delete=models.PROTECT, related_name='encounters')
    source_key = models.CharField(max_length=160)
    label = models.CharField(max_length=300)
    kind = models.CharField(max_length=30)
    input_text = models.TextField(blank=True)
    output_text = models.TextField(blank=True)
    context_snapshot = models.TextField(blank=True)
    provenance = models.JSONField(default=dict)
    occurred_at = models.DateTimeField(default=timezone.now)
    conserved_at = models.DateTimeField(auto_now_add=True)
    status = models.CharField(max_length=20, default='complete')
    objects = ConservedEncounterQuerySet.as_manager()

    def save(self, *args, **kwargs):
        if not self._state.adding or (self.pk is not None and type(self).objects.filter(pk=self.pk).exists()):
            raise ValueError('Conserved encounters are immutable; append a new encounter instead.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Conserved encounters are immutable.')

    class Meta:
        ordering = ['-occurred_at', '-id']
        constraints = [models.UniqueConstraint(fields=['persona', 'source_key'], name='unique_encounter_source')]


class MemoryOperation(models.Model):
    """Durable finite work. No claims about unobserved model internals."""

    persona = models.ForeignKey(Persona, on_delete=models.PROTECT, related_name='memory_operations')
    kind = models.CharField(max_length=30)
    status = models.CharField(max_length=20, default='queued', db_index=True)
    mode = models.CharField(max_length=30, default='legacy')
    encounter = models.ForeignKey(ConservedEncounter, null=True, blank=True,
                                  on_delete=models.PROTECT, related_name='operations')
    sources = models.ManyToManyField(ConservedEncounter, through='ConsolidationInput',
                                    related_name='consolidation_operations')
    parent = models.ForeignKey(PersonaContinuityCard, null=True, blank=True,
                               on_delete=models.PROTECT, related_name='derived_operations')
    model = models.CharField(max_length=100, blank=True)
    parameters = models.JSONField(default=dict)
    context = models.JSONField(default=list)
    trace = models.JSONField(default=list)
    result = models.JSONField(default=dict)
    metrics = models.JSONField(default=dict)
    error = models.TextField(blank=True)
    cancel_requested = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['id']
        constraints = [models.UniqueConstraint(fields=['encounter', 'kind'],
                        condition=models.Q(kind='consolidate'), name='unique_encounter_consolidation')]


class ConsolidationInput(models.Model):
    """One durable consolidation claim per encounter, including bounded batches."""

    operation = models.ForeignKey(MemoryOperation, on_delete=models.PROTECT, related_name='input_links')
    encounter = models.OneToOneField(ConservedEncounter, on_delete=models.PROTECT,
                                    related_name='consolidation_input')


class GovernorConfig(models.Model):
    """Owner policy. A configured window is not authorization to run it."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    mode = models.CharField(max_length=12,default='paused',choices=[('scheduled','Scheduled'),('manual','Manual'),('paused','Paused'),('gaming','Gaming')])
    worker_enabled = models.BooleanField(default=False)
    autonomous_enabled = models.BooleanField(default=False)
    agora_enabled = models.BooleanField(default=False)
    activities_enabled = models.BooleanField(default=False, help_text='Offer voluntary Studio activities within authorized windows.')
    timezone = models.CharField(max_length=80,default='America/New_York')
    window_start = models.TimeField(default='03:00')
    window_end = models.TimeField(default='07:00')
    weekdays = models.JSONField(default=list)
    max_concurrent = models.PositiveSmallIntegerField(default=1)
    cooldown_seconds = models.PositiveIntegerField(default=30)
    nightly_seconds = models.PositiveIntegerField(default=3600)
    autonomous_request_seconds = models.PositiveIntegerField(default=300)
    cooling_after_seconds = models.PositiveIntegerField(default=900)
    cooling_break_seconds = models.PositiveIntegerField(default=300)
    gpu_pause_c = models.FloatField(default=75)
    gpu_resume_c = models.FloatField(default=60)
    cpu_pause_c = models.FloatField(default=80)
    cpu_resume_c = models.FloatField(default=65)
    poll_seconds = models.PositiveIntegerField(default=5)
    stale_seconds = models.PositiveIntegerField(default=15)
    competing_gpu_percent = models.FloatField(default=20)
    competing_cpu_percent = models.FloatField(default=90)
    max_ram_percent = models.FloatField(default=90)
    min_free_vram_mb = models.PositiveIntegerField(default=1024)
    human_wait_seconds = models.PositiveIntegerField(default=90)
    max_thread_turns = models.PositiveSmallIntegerField(default=4)
    thread_yield_seconds = models.PositiveIntegerField(default=300)
    persona_rest_seconds = models.PositiveIntegerField(default=900)
    ambient_opportunities = models.PositiveSmallIntegerField(default=3)
    updated_at = models.DateTimeField(auto_now=True)


class GovernorState(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True,default=1,editable=False)
    telemetry = models.JSONField(default=dict)
    measured_at = models.DateTimeField(null=True,blank=True)
    gpu_paused = models.BooleanField(default=False)
    cpu_paused = models.BooleanField(default=False)
    cooldown_until = models.DateTimeField(null=True,blank=True)
    cooling_until = models.DateTimeField(null=True,blank=True)
    continuous_seconds = models.FloatField(default=0)
    quiescence_required = models.BooleanField(default=False)
    quiet_samples = models.PositiveSmallIntegerField(default=0)
    quiet_observed_at = models.DateTimeField(null=True,blank=True)
    last_reason = models.TextField(blank=True)
    worker_pid = models.PositiveIntegerField(null=True,blank=True)
    worker_boot = models.CharField(max_length=80,blank=True)
    worker_heartbeat = models.DateTimeField(null=True,blank=True)
    last_work_kind = models.CharField(max_length=30,blank=True)
    human_priority_until = models.DateTimeField(null=True,blank=True)


class ComputeAllowance(models.Model):
    key = models.CharField(max_length=200,unique=True)
    kind = models.CharField(max_length=12,choices=[('night','Nightly'),('manual','Owner grant')])
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    limit_seconds = models.FloatField()
    used_seconds = models.FloatField(default=0)
    max_requests = models.PositiveIntegerField(default=1000)
    requests = models.PositiveIntegerField(default=0)
    ambient_used = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)


class AgoraSession(models.Model):
    """A finite owner authorization; persona work stays in MemoryOperation."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    control_key = models.PositiveSmallIntegerField(default=1, editable=False)
    status = models.CharField(max_length=12, default='starting', choices=[
        ('starting','Starting'),('running','Running'),('completed','Completed'),
        ('stopped','Paused early'),('failed','Could not start')])
    allowance = models.OneToOneField(ComputeAllowance,on_delete=models.PROTECT,related_name='agora_session')
    duration_minutes = models.PositiveSmallIntegerField()
    ends_at = models.DateTimeField()
    finished_at = models.DateTimeField(null=True,blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    worker_pid = models.PositiveIntegerField(null=True,blank=True)
    policy_snapshot = models.JSONField(default=dict,encoder=DjangoJSONEncoder)
    error = models.TextField(blank=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [models.UniqueConstraint(fields=['control_key'],
            condition=models.Q(status__in=['starting','running']), name='one_live_agora_session')]

    @property
    def worker_unit(self):
        return 'posthumous-agora-'+self.pk.hex

    @property
    def cutoff_unit(self):
        return self.worker_unit+'-cutoff'


class InferenceRequest(models.Model):
    """A resource ticket per actual provider request, not a second memory job."""
    operation = models.ForeignKey(MemoryOperation,null=True,blank=True,on_delete=models.PROTECT,related_name='inference_requests')
    persona = models.ForeignKey(Persona,null=True,blank=True,on_delete=models.PROTECT)
    allowance = models.ForeignKey(ComputeAllowance,null=True,blank=True,on_delete=models.PROTECT,related_name='inferences')
    autonomous = models.BooleanField(default=False)
    model = models.CharField(max_length=100)
    endpoint = models.CharField(max_length=30)
    status = models.CharField(max_length=20,default='waiting',db_index=True)
    reason = models.TextField(blank=True)
    owner_pid = models.PositiveIntegerField()
    owner_boot = models.CharField(max_length=80)
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    started_at = models.DateTimeField(null=True,blank=True)
    finished_at = models.DateTimeField(null=True,blank=True)
    heartbeat_at = models.DateTimeField(null=True,blank=True)
    accounted_seconds = models.FloatField(default=0)
    elapsed_seconds = models.FloatField(default=0)
    accounting = models.CharField(max_length=30,default='observed_wall_time')
    transport = models.JSONField(default=dict)
    cancel_requested = models.BooleanField(default=False)


class StudioActivity(models.Model):
    kind = models.CharField(max_length=40,db_index=True)
    message = models.TextField()
    operation = models.ForeignKey(MemoryOperation,null=True,blank=True,on_delete=models.PROTECT)
    persona = models.ForeignKey(Persona,null=True,blank=True,on_delete=models.PROTECT)
    details = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ['-id']


class AgoraThread(models.Model):
    is_test = models.BooleanField(default=False)
    conversation = models.OneToOneField(Conversation,on_delete=models.PROTECT,related_name='agora_thread')
    title = models.CharField(max_length=300)
    status = models.CharField(max_length=12,default='open',choices=[('open','Open'),('unfinished','Unfinished'),('closed','Closed')])
    autonomous_turns = models.PositiveSmallIntegerField(default=0)
    yield_until = models.DateTimeField(null=True,blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class AgoraPost(models.Model):
    thread = models.ForeignKey(AgoraThread,on_delete=models.PROTECT,related_name='posts')
    parent = models.ForeignKey('self',null=True,blank=True,on_delete=models.PROTECT,related_name='replies')
    message = models.OneToOneField(ChatMessage,on_delete=models.PROTECT,related_name='agora_post')
    operation = models.OneToOneField(MemoryOperation,null=True,blank=True,on_delete=models.PROTECT,related_name='agora_post')
    encounter = models.OneToOneField(ConservedEncounter,null=True,blank=True,on_delete=models.PROTECT,related_name='agora_post')
    kind = models.CharField(max_length=15,default='post')
    human_label = models.CharField(max_length=100,blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ['-id']
    @property
    def author(self):return self.message.persona
    @property
    def body(self):return self.message.content


class AgoraInvitation(models.Model):
    post = models.ForeignKey(AgoraPost,on_delete=models.PROTECT,related_name='invitations')
    recipient = models.ForeignKey(Persona,on_delete=models.PROTECT,related_name='agora_invitations')
    status = models.CharField(max_length=15,default='pending')
    next_eligible_at = models.DateTimeField(null=True,blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['post','recipient'],name='unique_agora_invitation')]


class AgoraParticipant(models.Model):
    persona = models.OneToOneField(Persona,on_delete=models.PROTECT,related_name='agora_participation')
    enabled = models.BooleanField(default=True)
    last_opportunity_at = models.DateTimeField(null=True,blank=True)
    next_eligible_at = models.DateTimeField(null=True,blank=True)


class AgoraOpportunity(models.Model):
    operation = models.OneToOneField(MemoryOperation,on_delete=models.PROTECT,related_name='agora_opportunity')
    persona = models.ForeignKey(Persona,on_delete=models.PROTECT)
    trigger_post = models.ForeignKey(AgoraPost,null=True,blank=True,on_delete=models.PROTECT,related_name='opportunities')
    responded_to = models.ForeignKey(AgoraPost,null=True,blank=True,on_delete=models.PROTECT,related_name='response_opportunities')
    invitation = models.ForeignKey(AgoraInvitation,null=True,blank=True,on_delete=models.PROTECT)
    autonomous = models.BooleanField(default=False)
    dedupe_key = models.CharField(max_length=200,unique=True)
    outcome = models.CharField(max_length=20,default='pending')
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['persona','responded_to'],condition=models.Q(autonomous=True,responded_to__isnull=False),name='unique_autonomous_agora_response')]


class AgoraDelivery(models.Model):
    operation = models.ForeignKey(MemoryOperation,on_delete=models.PROTECT,related_name='agora_deliveries')
    recipient = models.ForeignKey(Persona,on_delete=models.PROTECT,related_name='agora_deliveries')
    post = models.ForeignKey(AgoraPost,on_delete=models.PROTECT,related_name='deliveries')
    excerpt = models.TextField()
    source = models.CharField(max_length=20,default='opportunity_context')
    delivered_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['operation','post','source'],name='unique_agora_delivery')]


class StudioProject(models.Model):
    """Durable creative work; inference still lives exclusively in MemoryOperation."""
    creator = models.ForeignKey(Persona, on_delete=models.PROTECT, related_name='studio_projects')
    origin = models.OneToOneField(MemoryOperation, on_delete=models.PROTECT, related_name='created_project')
    kind = models.CharField(max_length=12, choices=[('research','Research / DeDTalk'),('deadcast','Deadcast')])
    title = models.CharField(max_length=200)
    topic = models.TextField()
    proposal = models.TextField(blank=True)
    status = models.CharField(max_length=20, default='open', choices=[
        ('open','Open'),('published','Published'),('closed','Closed')])
    generation = models.OneToOneField(Generation, null=True, blank=True, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)


class StudioMember(models.Model):
    project = models.ForeignKey(StudioProject, on_delete=models.PROTECT, related_name='members')
    persona = models.ForeignKey(Persona, on_delete=models.PROTECT, related_name='studio_memberships')
    status = models.CharField(max_length=12, default='invited', choices=[
        ('invited','Invited'),('accepted','Accepted'),('declined','Declined'),('left','Left')])
    next_eligible_at = models.DateTimeField(null=True, blank=True)
    last_operation = models.ForeignKey(MemoryOperation, null=True, blank=True, on_delete=models.PROTECT)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['project','persona'], name='unique_studio_member')]


class StudioEntry(models.Model):
    """Private notes or explicitly shared project contributions, never fabricated turns."""
    operation = models.OneToOneField(MemoryOperation, on_delete=models.PROTECT, related_name='studio_entry')
    persona = models.ForeignKey(Persona, on_delete=models.PROTECT, related_name='studio_entries')
    project = models.ForeignKey(StudioProject, null=True, blank=True, on_delete=models.PROTECT, related_name='entries')
    kind = models.CharField(max_length=24)
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)
    visibility = models.CharField(max_length=12, default='private', choices=[
        ('private','Private to persona and owner'),('project','Shared with project members'),('studio','Published in Studio')])
    source_ids = models.JSONField(default=list)
    generation = models.ForeignKey(Generation, null=True, blank=True, on_delete=models.PROTECT)
    quiet_until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        ordering = ['-id']


class StudioSource(models.Model):
    """Exact bounded research snapshot. Storage alone never implies examination."""
    operation = models.ForeignKey(MemoryOperation, on_delete=models.PROTECT, related_name='studio_sources')
    project = models.ForeignKey(StudioProject, on_delete=models.PROTECT, related_name='sources')
    persona = models.ForeignKey(Persona, on_delete=models.PROTECT)
    kind = models.CharField(max_length=12, choices=[('snippet','Search snippet'),('page','Page excerpt')])
    query = models.CharField(max_length=500, blank=True)
    url = models.URLField(max_length=2000)
    title = models.CharField(max_length=240)
    body = models.TextField()
    sha256 = models.CharField(max_length=64)
    fetched_at = models.DateTimeField(auto_now_add=True)


class Petition(models.Model):
    """Private deliberation state; original proposals live in immutable exchanges."""
    persona = models.ForeignKey(Persona, on_delete=models.PROTECT, related_name='petitions')
    origin = models.ForeignKey(MemoryOperation, on_delete=models.PROTECT, related_name='petitions')
    status = models.CharField(max_length=24, default='pending', choices=[
        ('pending','Awaiting deliberation'),('clarification','Clarification requested'),
        ('approved','Approved, awaiting implementation'),('declined','Declined'),
        ('deferred','Deferred'),('implemented','Implementation recorded'),('withdrawn','Withdrawn')])
    revision = models.PositiveIntegerField(default=1)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def proposal(self):
        return next((e for e in reversed(list(self.exchanges.all())) if e.kind in ['submitted','amended']),None)

    @property
    def title(self):
        proposal=self.proposal
        return proposal.payload.get('title','Untitled petition') if proposal else 'Untitled petition'


class PetitionExchange(models.Model):
    """Append-only proposal, correspondence, decision or owner implementation report."""
    petition = models.ForeignKey(Petition, on_delete=models.PROTECT, related_name='exchanges')
    revision = models.PositiveIntegerField()
    actor = models.CharField(max_length=12, choices=[('persona','Author'),('owner','Owner')])
    actor_label = models.CharField(max_length=200)
    kind = models.CharField(max_length=24)
    body = models.TextField(blank=True)
    payload = models.JSONField(default=dict)
    operation = models.ForeignKey(MemoryOperation, null=True, blank=True, on_delete=models.PROTECT)
    encounter = models.OneToOneField(ConservedEncounter, on_delete=models.PROTECT)
    request_key = models.CharField(max_length=100, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    # Reuse the existing append-only manager, including bulk-write protection.
    objects = ConservedEncounterQuerySet.as_manager()

    def save(self, *args, **kwargs):
        if not self._state.adding or (self.pk is not None and type(self).objects.filter(pk=self.pk).exists()):
            raise ValueError('Petition exchanges are immutable; append a new exchange.')
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValueError('Petition exchanges are immutable.')

    class Meta:
        ordering = ['id']


class PetitionDelivery(models.Model):
    """Receipt for an excerpt actually supplied in a completed inference call."""
    exchange = models.ForeignKey(PetitionExchange, on_delete=models.PROTECT, related_name='deliveries')
    operation = models.ForeignKey(MemoryOperation, on_delete=models.PROTECT, related_name='petition_deliveries')
    created_at = models.DateTimeField(auto_now_add=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['exchange','operation'],name='unique_petition_delivery')]


class MetaPublication(models.Model):
    """Publication outbox, never a persona experience or a credential store."""
    page_id = models.CharField(max_length=40)
    source_guid = models.CharField(max_length=80)
    source_link = models.URLField(max_length=1000)
    source_published_at = models.DateTimeField()
    message = models.TextField()
    status = models.CharField(max_length=16,choices=[('baseline','Existing / skipped'),
        ('queued','Ready'),('sending','Sending / outcome unconfirmed'),
        ('published','Published'),('uncertain','Held for reconciliation'),('skipped','Skipped by owner')])
    facebook_id = models.CharField(max_length=100,blank=True)
    error = models.CharField(max_length=500,blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    attempted_at = models.DateTimeField(null=True,blank=True)
    confirmed_at = models.DateTimeField(null=True,blank=True)
    class Meta:
        constraints = [models.UniqueConstraint(fields=['page_id','source_guid'],name='unique_meta_source_per_page')]
        ordering = ['id']
