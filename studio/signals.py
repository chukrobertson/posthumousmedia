"""Keep generic embedding cache rows in step with their source objects."""
from django.contrib.contenttypes.models import ContentType
from django.db.models.signals import post_delete
from django.dispatch import receiver

from studio.models import CorpusDocument, EmbeddingRecord, Generation


@receiver(post_delete, sender=CorpusDocument)
@receiver(post_delete, sender=Generation)
def delete_embedding_for_source(sender, instance, **kwargs):
    content_type = ContentType.objects.get_for_model(sender)
    EmbeddingRecord.objects.filter(
        content_type=content_type,
        object_id=instance.pk,
    ).delete()
