import os
from pathlib import Path
import subprocess
import sys

from django.core.exceptions import ValidationError
from django.test import SimpleTestCase, override_settings

from .checks import authentication_configuration
from .validators import normalize_mobile_number


class ConfigurationTests(SimpleTestCase):
    def test_phone_normalization_rejects_text_and_bad_country_format(self):
        self.assertEqual(normalize_mobile_number("98765 43210"), "+919876543210")
        self.assertEqual(normalize_mobile_number("+91 (98765) 43210"), "+919876543210")
        for value in ["abc9876543210", "+009876543210", "1234567890", "+919876543210123"]:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                normalize_mobile_number(value)

    @override_settings(OTP_MAX_ATTEMPTS=100)
    def test_unsafe_otp_attempt_limit_fails_checks(self):
        self.assertIn("accounts.E002", [error.id for error in authentication_configuration(None)])

    @override_settings(OTP_SMS_BACKEND="user_accounts.otp.TwilioOtpSender", TWILIO_ACCOUNT_SID="", TWILIO_API_KEY_SECRET="")
    def test_provider_cannot_be_enabled_without_configuration(self):
        self.assertIn("accounts.E005", [error.id for error in authentication_configuration(None)])

    def production_environment(self):
        result = os.environ.copy()
        result.update({
            "DJANGO_SETTINGS_MODULE": "config.settings", "LOAD_DOTENV": "False", "DEBUG": "False",
            "SECRET_KEY": "synthetic-production-check-not-a-live-secret-0123456789abcdef",
            "USE_SQLITE": "False", "OTP_SMS_BACKEND": "user_accounts.otp.TwilioOtpSender", "OTP_RETURN_CODE": "False",
            "SECURE_SSL_REDIRECT": "True", "JWT_COOKIE_SECURE": "True", "SECURE_HSTS_SECONDS": "31536000",
            "ALLOWED_HOSTS": "api.example.com", "CORS_ALLOWED_ORIGINS": "https://www.example.com",
            "CSRF_TRUSTED_ORIGINS": "https://www.example.com",
            "TWILIO_ACCOUNT_SID": "AC" + "1" * 32, "TWILIO_API_KEY_SID": "SK" + "2" * 32,
            "TWILIO_API_KEY_SECRET": "synthetic-not-live", "TWILIO_MESSAGING_SERVICE_SID": "MG" + "3" * 32,
            "PYTHONDONTWRITEBYTECODE": "1", "DATABASE_URL": "postgresql://unused:unused@127.0.0.1:1/unused",
        })
        return result

    def test_production_configuration_passes_deployment_checks_without_network(self):
        result = subprocess.run([sys.executable, "manage.py", "check", "--deploy", "--fail-level", "WARNING"], cwd=Path(__file__).resolve().parents[1], env=self.production_environment(), capture_output=True, text=True, timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_production_rejects_insecure_refresh_cookie(self):
        environment = self.production_environment()
        environment["JWT_COOKIE_SECURE"] = "False"
        result = subprocess.run([sys.executable, "-c", "import django; django.setup()"], cwd=Path(__file__).resolve().parents[1], env=environment, capture_output=True, text=True, timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("secure refresh cookies", result.stderr)
