import math
from datetime import timedelta

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import salted_hmac
from rest_framework.exceptions import Throttled
from rest_framework.throttling import BaseThrottle

from .models import AuthRateLimit
from .validators import normalize_mobile_number


def consume_limit(scope, identifier, limit, seconds):
    """A bounded shared window. Row locking works across PostgreSQL workers."""
    key = salted_hmac("auth-rate-limit", f"{scope}:{identifier}", algorithm="sha256").hexdigest()
    now = timezone.now()
    wait = None
    with transaction.atomic():
        AuthRateLimit.objects.get_or_create(
            key=key, defaults={"expires_at": now + timedelta(seconds=seconds)},
        )
        bucket = AuthRateLimit.objects.select_for_update().get(pk=key)
        now = timezone.now()
        if bucket.expires_at <= now:
            bucket.count = 0
            bucket.expires_at = now + timedelta(seconds=seconds)
        if bucket.count >= limit:
            wait = max(1, math.ceil((bucket.expires_at - now).total_seconds()))
        else:
            bucket.count += 1
            bucket.save(update_fields=["count", "expires_at"])
    if wait:
        raise Throttled(wait=wait)


class AuthAbuseThrottle(BaseThrottle):
    """IP budgets plus per-number limits; never trusts client-supplied XFF.

    Reverse proxies must sanitize forwarding headers and set REMOTE_ADDR through
    a trusted deployment layer. A proxy IP without that setup limits all users.
    """

    def allow_request(self, request, view):
        scope = getattr(view, "throttle_scope", "auth")
        limit, seconds = settings.AUTH_RATE_LIMITS[scope]
        consume_limit(f"{scope}:ip", request.META.get("REMOTE_ADDR", "unknown"), limit, seconds)
        if scope in {"otp_request", "login"}:
            if not isinstance(request.data, dict):
                return True  # Let the serializer return a structured 400.
            try:
                phone = normalize_mobile_number(request.data.get("phone", ""))
            except ValidationError:
                return True  # The serializer rejects invalid phone numbers.
            if scope == "otp_request":
                consume_limit("sms:phone:hour", phone, settings.OTP_PHONE_HOURLY_LIMIT, 3600)
                consume_limit("sms:phone:cooldown", phone, 1, settings.OTP_RESEND_SECONDS)
                consume_limit("sms:global:hour", "all", settings.OTP_GLOBAL_HOURLY_LIMIT, 3600)
            else:
                consume_limit("login:phone", phone, settings.LOGIN_PHONE_LIMIT, 900)
        return True
