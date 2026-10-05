from django.db import transaction
from django.db.models.signals import post_delete
from django.dispatch import receiver

from .models import PanditDocument


@receiver(post_delete, sender=PanditDocument)
def remove_document_file_after_commit(sender, instance, **kwargs):
    # Includes cascade deletes. A rolled-back replacement must keep the old file.
    storage, name = instance.file.storage, instance.file.name
    if name:
        transaction.on_commit(lambda: storage.delete(name))
