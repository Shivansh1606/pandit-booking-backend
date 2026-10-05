#backend/user_accounts/otp.py
import base64
import json
import logging
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.conf import settings
from django.utils.module_loading import import_string

logger = logging.getLogger(__name__)


class OtpDeliveryError(Exception):
    """A safe failure: never surface provider bodies, credentials, or OTPs."""


class ConsoleOtpSender:
    """Development only. Codes are shown in the development UI, not logs."""

    def send(self, *, phone, code, purpose):
        if not settings.DEBUG:
            raise OtpDeliveryError("Development SMS is disabled.")


class NoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class TwilioOtpSender:
    """Optional adapter; enable only after sender/template approval with Twilio."""

    def send(self, *, phone, code, purpose):
        credentials = f"{settings.TWILIO_API_KEY_SID}:{settings.TWILIO_API_KEY_SECRET}"
        request = Request(
            f"https://api.twilio.com/2010-04-01/Accounts/{settings.TWILIO_ACCOUNT_SID}/Messages.json",
            data=urlencode({
                "To": phone, "MessagingServiceSid": settings.TWILIO_MESSAGING_SERVICE_SID,
                "Body": settings.OTP_SMS_TEMPLATE.format(code=code),
            }).encode(),
            headers={
                "Authorization": "Basic " + base64.b64encode(credentials.encode()).decode(),
                "Content-Type": "application/x-www-form-urlencoded",
            },
            method="POST",
        )
        try:
            # Never retry an ambiguous send automatically or follow redirects.
            with build_opener(NoRedirects()).open(request, timeout=settings.OTP_SMS_TIMEOUT_SECONDS) as response:
                payload = json.loads(response.read(65536))
                if response.status != 201 or not payload.get("sid") or payload.get("error_code"):
                    raise OtpDeliveryError("SMS was not accepted.")
        except (HTTPError, URLError, TimeoutError, OSError, ValueError) as exc:
            raise OtpDeliveryError("SMS delivery is temporarily unavailable.") from exc


def send_otp(*, phone, code, purpose):
    try:
        import_string(settings.OTP_SMS_BACKEND)().send(phone=phone, code=code, purpose=purpose)
    except Exception as exc:
        # Provider exceptions can contain PII, credentials, and message bodies.
        logger.error("otp_delivery_failed")
        raise OtpDeliveryError("SMS delivery is temporarily unavailable.") from exc
