#backend/user_accounts/apps.py
from django.apps import AppConfig


class UserAccountsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "user_accounts"
    # Keep the historical label so existing migrations and PostgreSQL tables remain valid.
    label = "accounts"
    verbose_name = "User accounts"

    def ready(self):
        from . import checks  # noqa: F401
        from django.conf import settings
        from django.core.exceptions import ImproperlyConfigured

        if not settings.DEBUG:
            failures = checks.authentication_configuration(None)
            if failures:
                raise ImproperlyConfigured("Unsafe authentication configuration: " + ", ".join(item.id for item in failures))
