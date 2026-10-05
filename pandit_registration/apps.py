#backend/pandit_registration/apps.py
from django.apps import AppConfig


class PanditRegistrationConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "pandit_registration"
    # Keep the historical label so this rename never recreates production tables.
    label = "pandits"
    verbose_name = "Pandit registration and verification"

    def ready(self):
        from . import signals  # noqa: F401
