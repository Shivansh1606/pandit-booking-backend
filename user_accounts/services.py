from django.db import transaction
from django.utils import timezone
from rest_framework.exceptions import ValidationError
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

from .models import MobileOtpChallenge


def with_verified_otp(*, challenge_id, phone, purpose, code, action):
    """Consume once and commit the account action atomically, or commit attempts.

    Request-wide ATOMIC_REQUESTS must remain disabled (checked at startup).
    Validation errors are deliberately raised OUTSIDE the transaction.
    """
    error = None
    result = None
    with transaction.atomic():
        challenge = MobileOtpChallenge.objects.select_for_update().filter(
            pk=challenge_id, purpose=purpose,
        ).first()
        error = (
            challenge.verification_error(phone=phone, raw_code=code)
            if challenge else "OTP request was not found."
        )
        if not error:
            result = action()
            challenge.consumed_at = timezone.now()
            challenge.save(update_fields=["consumed_at"])
    if error:
        raise ValidationError({"otp_code": error})
    return result


def revoke_refresh_sessions(user):
    for token in OutstandingToken.objects.filter(user=user).iterator():
        BlacklistedToken.objects.get_or_create(token=token)
