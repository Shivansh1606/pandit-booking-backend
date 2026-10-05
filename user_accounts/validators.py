#backend/user_accounts/validators.py
import re

from django.core.exceptions import ValidationError


def normalize_mobile_number(value):
    """Return a mobile number in E.164-like form, defaulting 10-digit numbers to India."""
    raw = str(value or "").strip()
    if not raw or not re.fullmatch(r"\+?[0-9\s().-]+", raw):
        raise ValidationError("Enter a valid mobile number with country code.")
    digits = re.sub(r"\D", "", raw)
    if not raw.startswith("+") and len(digits) == 10:
        digits = f"91{digits}"
    if not 10 <= len(digits) <= 15 or digits.startswith("0"):
        raise ValidationError("Enter a valid mobile number with country code.")
    if digits.startswith("91") and (len(digits) != 12 or digits[2] not in "6789"):
        raise ValidationError("Enter a valid Indian mobile number.")
    return f"+{digits}"


def validate_mobile_number(value):
    normalized = normalize_mobile_number(value)
    if normalized != value:
        raise ValidationError("Store mobile numbers in international format, for example +919876543210.")
