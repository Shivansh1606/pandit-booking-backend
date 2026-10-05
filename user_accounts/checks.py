import re
from string import Formatter

from django.conf import settings
from django.core.checks import Error, Tags, register
from django.utils.module_loading import import_string


@register(Tags.security)
def authentication_configuration(app_configs, **kwargs):
    errors = []
    if settings.DATABASES["default"].get("ATOMIC_REQUESTS"):
        errors.append(Error("ATOMIC_REQUESTS must be disabled so failed OTP attempts commit.", id="accounts.E001"))
    if not 30 <= settings.OTP_EXPIRY_SECONDS <= 600 or not 1 <= settings.OTP_MAX_ATTEMPTS <= 10:
        errors.append(Error("OTP expiry must be 30–600 seconds and attempt limit 1–10.", id="accounts.E002"))
    if min(settings.OTP_RESEND_SECONDS, settings.OTP_PHONE_HOURLY_LIMIT, settings.OTP_GLOBAL_HOURLY_LIMIT, settings.LOGIN_PHONE_LIMIT) < 1:
        errors.append(Error("Authentication rate limits must be positive.", id="accounts.E003"))
    try:
        import_string(settings.OTP_SMS_BACKEND)
    except (ImportError, AttributeError, ValueError):
        errors.append(Error("OTP_SMS_BACKEND is not importable.", id="accounts.E004"))
    if settings.OTP_SMS_BACKEND == "user_accounts.otp.TwilioOtpSender":
        required = {
            "TWILIO_ACCOUNT_SID": r"AC[0-9a-fA-F]{32}",
            "TWILIO_API_KEY_SID": r"SK[0-9a-fA-F]{32}",
            "TWILIO_MESSAGING_SERVICE_SID": r"MG[0-9a-fA-F]{32}",
        }
        if any(not re.fullmatch(pattern, getattr(settings, name, "")) for name, pattern in required.items()) or not settings.TWILIO_API_KEY_SECRET:
            errors.append(Error("Configure valid Twilio account, API key and Messaging Service credentials.", id="accounts.E005"))
        try:
            fields = [(field, spec, conversion) for _, field, spec, conversion in Formatter().parse(settings.OTP_SMS_TEMPLATE) if field is not None]
            valid = fields == [("code", "", None)] and len(settings.OTP_SMS_TEMPLATE) <= 320
            settings.OTP_SMS_TEMPLATE.format(code="123456")
        except (ValueError, KeyError, IndexError, AttributeError):
            valid = False
        if not valid or not 1 <= settings.OTP_SMS_TIMEOUT_SECONDS <= 10:
            errors.append(Error("Use a short SMS template containing only {code}, and a 1–10 second timeout.", id="accounts.E006"))
    return errors
