"""Isolated tests: never load .env or use the application's live database.

Set TEST_DATABASE_URL to a dedicated PostgreSQL database whose name starts with
test_hawankarao_. The Django runner creates/drops THAT database, never app data.
Without it, quick unit tests use SQLite in memory (not concurrency verification).
"""
import os

os.environ["LOAD_DOTENV"] = "False"
os.environ["DEBUG"] = "True"
os.environ["SECRET_KEY"] = "isolated-tests-only-secret-not-for-deployment-0123456789"
os.environ["USE_SQLITE"] = "True"
os.environ["OTP_SMS_BACKEND"] = "user_accounts.otp.ConsoleOtpSender"
os.environ["OTP_RETURN_CODE"] = "True"
os.environ["SECURE_SSL_REDIRECT"] = "False"
os.environ["JWT_COOKIE_SECURE"] = "False"

from .settings import *  # noqa: E402,F403

ALLOWED_HOSTS = ["testserver", "localhost", "127.0.0.1"]
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # Tests ONLY.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.InMemoryStorage"},
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}
MIDDLEWARE = [item for item in MIDDLEWARE if item != "whitenoise.middleware.WhiteNoiseMiddleware"]
LOGGING = {
    "version": 1, "disable_existing_loggers": False,
    "handlers": {"null": {"class": "logging.NullHandler"}},
    "loggers": {"django.request": {"handlers": ["null"], "propagate": False}},
}
DATABASES = {"default": {"ENGINE": "django.db.backends.sqlite3", "NAME": ":memory:"}}
if os.environ.get("TEST_DATABASE_URL"):
    test_db = environ.Env.db_url_config(os.environ["TEST_DATABASE_URL"])
    if test_db["ENGINE"] != "django.db.backends.postgresql" or not test_db["NAME"].startswith("test_hawankarao_"):
        raise ImproperlyConfigured("TEST_DATABASE_URL must name a dedicated test_hawankarao_* PostgreSQL database.")
    test_db["TEST"] = {"NAME": test_db["NAME"]}
    test_db["CONN_MAX_AGE"] = 0
    test_db["OPTIONS"] = {"connect_timeout": 5}
    DATABASES = {"default": test_db}
