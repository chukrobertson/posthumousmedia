from django.contrib import admin

from studio.models import (
    AncientSource,
    AncientText,
    AncientTextRevision,
    AppSetting,
    ChatMessage,
    ContinuityCard,
    Conversation,
    CorpusDocument,
    EmbeddingRecord,
    Generation,
    NewsFeed,
    Persona,
    PersonaContinuityCard,
    Series,
)


@admin.register(Persona)
class PersonaAdmin(admin.ModelAdmin):
    list_display = ['name', 'epithet', 'era', 'status', 'is_summonable']
    prepopulated_fields = {'slug': ('name',)}
    search_fields = ['name', 'epithet']


@admin.register(CorpusDocument)
class CorpusDocumentAdmin(admin.ModelAdmin):
    list_display = ['title', 'persona', 'source_type', 'source_role', 'word_count', 'imported_at']
    list_filter = ['source_type', 'source_role', 'persona']
    search_fields = ['title']


@admin.register(AncientSource)
class AncientSourceAdmin(admin.ModelAdmin):
    list_display = ['name', 'kind', 'active', 'last_checked_at', 'last_changed_at']
    list_filter = ['kind', 'active']


@admin.register(AncientText)
class AncientTextAdmin(admin.ModelAdmin):
    list_display = ['title', 'record_type', 'tradition', 'source', 'external_id', 'language', 'period']
    list_filter = ['record_type', 'tradition', 'source', 'language', 'genre']
    search_fields = ['title', 'external_id', 'tradition', 'provenance', 'attribution_note']
    filter_horizontal = ['linked_personas']


@admin.register(AncientTextRevision)
class AncientTextRevisionAdmin(admin.ModelAdmin):
    list_display = ['work', 'revision_number', 'editor', 'status', 'created_at']
    list_filter = ['status', 'work__source']
    search_fields = ['work__title', 'editor', 'translation', 'transliteration']


@admin.register(Series)
class SeriesAdmin(admin.ModelAdmin):
    list_display = ['title', 'persona', 'status', 'created_at']
    list_filter = ['status']


@admin.register(ContinuityCard)
class ContinuityCardAdmin(admin.ModelAdmin):
    list_display = ['series', 'persona', 'version', 'updated_at']


@admin.register(PersonaContinuityCard)
class PersonaContinuityCardAdmin(admin.ModelAdmin):
    list_display = ['persona', 'version', 'event_label', 'updated_at']
    list_filter = ['persona']


@admin.register(Generation)
class GenerationAdmin(admin.ModelAdmin):
    list_display = ['title', 'kind', 'series', 'model', 'created_at']
    list_filter = ['kind', 'model']
    search_fields = ['title', 'markdown']


@admin.register(NewsFeed)
class NewsFeedAdmin(admin.ModelAdmin):
    list_display = ['title', 'url', 'active']


admin.site.register(AppSetting)
admin.site.register(EmbeddingRecord)
admin.site.register(Conversation)
admin.site.register(ChatMessage)
