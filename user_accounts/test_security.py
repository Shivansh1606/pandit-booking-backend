from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from unittest import skipUnless
from unittest.mock import MagicMock, patch

from django.conf import settings
from django.core.cache import cache
from django.db import close_old_connections, connection
from django.test import SimpleTestCase, TransactionTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from rest_framework.exceptions import Throttled, ValidationError
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

from .models import AuthRateLimit, MobileOtpChallenge, User
from .otp import OtpDeliveryError, TwilioOtpSender
from .serializers import SignUpSerializer
from .services import with_verified_otp
from .throttles import consume_limit


@override_settings(DEBUG=True, OTP_RETURN_CODE=True)
class AccountSecurityTests(APITestCase):
    phone = "+919800000001"
    password = "SyntheticPassword!8924"

    def setUp(self):
        cache.clear()

    def challenge(self, purpose="signup", **changes):
        item = MobileOtpChallenge.create_challenge(phone=self.phone, purpose=purpose, raw_code="123456")
        item.delivery_confirmed = True
        for key, value in changes.items():
            setattr(item, key, value)
        item.save()
        return item

    def signup(self, challenge, code="123456"):
        return self.client.post(reverse("accounts:signup"), {
            "full_name": "Synthetic Customer", "phone": self.phone,
            "password": self.password, "password_confirm": self.password,
            "otp_challenge_id": str(challenge.pk), "otp_code": code,
        }, format="json")

    def user(self):
        return User.objects.create_user(phone=self.phone, full_name="Synthetic Customer", password=self.password)

    def test_incorrect_attempts_persist_and_limit_rejects_even_correct_code(self):
        challenge = self.challenge()
        for attempt in range(settings.OTP_MAX_ATTEMPTS):
            self.assertEqual(self.signup(challenge, "000000").status_code, 400)
            challenge.refresh_from_db()
            self.assertEqual(challenge.failed_attempts, attempt + 1)
        self.assertEqual(self.signup(challenge).status_code, 400)
        self.assertFalse(User.objects.exists())

    def test_expired_and_undelivered_codes_cannot_register(self):
        for changes in ({"expires_at": timezone.now() - timedelta(seconds=1)}, {"delivery_confirmed": False}):
            with self.subTest(changes=changes):
                self.assertEqual(self.signup(self.challenge(**changes)).status_code, 400)

    def test_otp_is_single_use(self):
        challenge = self.challenge()
        calls = []
        arguments = dict(challenge_id=challenge.pk, phone=self.phone, purpose="signup", code="123456", action=lambda: calls.append("done"))
        with_verified_otp(**arguments)
        with self.assertRaises(ValidationError):
            with_verified_otp(**arguments)
        self.assertEqual(calls, ["done"])

    def test_resend_invalidates_old_code(self):
        old = self.challenge()
        self.challenge()
        self.assertEqual(self.signup(old).status_code, 400)

    def test_wrong_phone_cannot_consume_challenge(self):
        challenge = self.challenge()
        with self.assertRaises(ValidationError):
            with_verified_otp(challenge_id=challenge.pk, phone="+919800000002", purpose="signup", code="123456", action=lambda: self.fail("must not run"))
        challenge.refresh_from_db()
        self.assertEqual(challenge.failed_attempts, 1)
        self.assertIsNone(challenge.consumed_at)

    def test_failed_account_write_does_not_consume_valid_otp(self):
        challenge = self.challenge()
        with patch("user_accounts.serializers.User.objects.create_user", side_effect=RuntimeError("synthetic failure")):
            with self.assertRaises(RuntimeError):
                self.signup(challenge)
        challenge.refresh_from_db()
        self.assertIsNone(challenge.consumed_at)

    def test_phone_sms_cooldown_has_retry_after_header(self):
        first = self.client.post(reverse("accounts:otp-request"), {"phone": self.phone, "purpose": "signup"}, format="json")
        second = self.client.post(reverse("accounts:otp-request"), {"phone": self.phone, "purpose": "signup"}, format="json")
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 429)
        self.assertGreater(int(second["Retry-After"]), 0)
        self.assertEqual(MobileOtpChallenge.objects.count(), 1)

    def test_sms_failure_invalidates_challenge_and_hides_provider_details(self):
        with patch("user_accounts.views.send_otp", side_effect=OtpDeliveryError("private-provider-secret")):
            response = self.client.post(reverse("accounts:otp-request"), {"phone": self.phone, "purpose": "signup"}, format="json")
        self.assertEqual(response.status_code, 503)
        self.assertNotIn("private-provider-secret", str(response.data))
        self.assertIsNotNone(MobileOtpChallenge.objects.get().consumed_at)
        self.assertFalse(MobileOtpChallenge.objects.get().delivery_confirmed)

    def test_reset_request_has_same_shape_for_known_and_unknown_numbers(self):
        self.user()
        responses = [self.client.post(reverse("accounts:password-reset-request"), {"phone": phone}, format="json") for phone in [self.phone, "+919800000002"]]
        self.assertEqual([item.status_code for item in responses], [201, 201])
        self.assertEqual(set(responses[0].data), set(responses[1].data))
        self.assertEqual(responses[0].data["message"], responses[1].data["message"])

    def test_reset_revokes_access_and_refresh_tokens_and_does_not_auto_login(self):
        user = self.user()
        refresh = RefreshToken.for_user(user)
        access = str(refresh.access_token)
        challenge = self.challenge("password_reset")
        response = self.client.post(reverse("accounts:password-reset"), {
            "phone": self.phone, "otp_challenge_id": str(challenge.pk), "otp_code": "123456",
            "new_password": "AnotherSafePassword!8924", "new_password_confirm": "AnotherSafePassword!8924",
        }, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("access", response.data)
        user.refresh_from_db()
        self.assertTrue(user.check_password("AnotherSafePassword!8924"))
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")
        self.assertEqual(self.client.get(reverse("accounts:me")).status_code, 401)
        self.client.credentials()
        self.client.cookies[settings.JWT_REFRESH_COOKIE_NAME] = str(refresh)
        self.assertEqual(self.client.post(reverse("accounts:token-refresh"), {}, format="json", HTTP_X_REQUESTED_WITH="XMLHttpRequest").status_code, 401)

    def test_signup_challenge_cannot_reset_password(self):
        self.user()
        response = self.client.post(reverse("accounts:password-reset"), {
            "phone": self.phone, "otp_challenge_id": str(self.challenge().pk), "otp_code": "123456",
            "new_password": "AnotherSafePassword!8924", "new_password_confirm": "AnotherSafePassword!8924",
        }, format="json")
        self.assertEqual(response.status_code, 400)

    def test_account_specific_password_validation_returns_400_not_500(self):
        self.user()
        challenge = self.challenge("password_reset")
        from django.core.exceptions import ValidationError as DjangoValidationError
        with patch("user_accounts.serializers.validate_password", side_effect=[None, DjangoValidationError("Password is too similar to account details.")]):
            response = self.client.post(reverse("accounts:password-reset"), {
                "phone": self.phone, "otp_challenge_id": str(challenge.pk), "otp_code": "123456",
                "new_password": "AnotherSafePassword!8924", "new_password_confirm": "AnotherSafePassword!8924",
            }, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("new_password", response.data)

    def test_customer_cannot_grant_self_staff_or_admin_role(self):
        user = self.user()
        self.client.force_authenticate(user)
        self.client.patch(reverse("accounts:me"), {"is_staff": True, "role": "admin"}, format="json")
        user.refresh_from_db()
        self.assertFalse(user.is_staff)
        self.assertEqual(user.role, "customer")

    def test_unknown_number_reset_does_not_create_account(self):
        response = self.client.post(reverse("accounts:password-reset"), {
            "phone": self.phone, "otp_challenge_id": str(self.challenge("password_reset").pk), "otp_code": "123456",
            "new_password": "AnotherSafePassword!8924", "new_password_confirm": "AnotherSafePassword!8924",
        }, format="json")
        self.assertEqual(response.status_code, 400)
        self.assertFalse(User.objects.exists())

    def test_password_change_revokes_existing_access_token(self):
        user = self.user()
        token = str(RefreshToken.for_user(user).access_token)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {token}")
        response = self.client.post(reverse("accounts:password-change"), {
            "current_password": self.password, "new_password": "AnotherSafePassword!8924",
            "new_password_confirm": "AnotherSafePassword!8924",
        }, format="json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.client.get(reverse("accounts:me")).status_code, 401)

    def test_cookie_endpoints_reject_foreign_origin(self):
        response = self.client.post(reverse("accounts:logout"), {}, format="json", HTTP_X_REQUESTED_WITH="XMLHttpRequest", HTTP_ORIGIN="https://untrusted.example")
        self.assertEqual(response.status_code, 400)
        self.assertIn("no-store", response["Cache-Control"])

    def test_login_rejects_html_form_content_type(self):
        response = self.client.post(reverse("accounts:login"), {"phone": self.phone, "password": self.password})
        self.assertEqual(response.status_code, 415)

    def test_malformed_json_shape_returns_validation_error(self):
        response = self.client.post(reverse("accounts:login"), ["invalid"], format="json")
        self.assertEqual(response.status_code, 400)

    def test_phone_login_budget_survives_cache_clear(self):
        with override_settings(LOGIN_PHONE_LIMIT=1):
            self.client.post(reverse("accounts:login"), {"phone": self.phone, "password": "incorrect"}, format="json")
            cache.clear()
            response = self.client.post(reverse("accounts:login"), {"phone": self.phone, "password": "incorrect"}, format="json", REMOTE_ADDR="192.0.2.2")
        self.assertEqual(response.status_code, 429)


@override_settings(TWILIO_ACCOUNT_SID="AC" + "1" * 32, TWILIO_API_KEY_SID="SK" + "2" * 32, TWILIO_API_KEY_SECRET="synthetic-secret", TWILIO_MESSAGING_SERVICE_SID="MG" + "3" * 32)
class SmsAdapterTests(SimpleTestCase):
    def test_provider_acceptance_uses_bounded_timeout(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.status = 201
        response.read.return_value = b'{"sid":"SMsynthetic","error_code":null}'
        with patch("user_accounts.otp.build_opener") as opener:
            opener.return_value.open.return_value = response
            TwilioOtpSender().send(phone="+919800000001", code="123456", purpose="signup")
        args, kwargs = opener.return_value.open.call_args
        self.assertEqual(kwargs["timeout"], settings.OTP_SMS_TIMEOUT_SECONDS)
        self.assertTrue(args[0].full_url.startswith("https://api.twilio.com/"))
        self.assertEqual(opener.return_value.open.call_count, 1)

    def test_timeout_is_not_retried(self):
        with patch("user_accounts.otp.build_opener") as opener:
            opener.return_value.open.side_effect = TimeoutError
            with self.assertRaises(OtpDeliveryError):
                TwilioOtpSender().send(phone="+919800000001", code="123456", purpose="signup")
        self.assertEqual(opener.return_value.open.call_count, 1)


@skipUnless(connection.vendor == "postgresql", "Requires PostgreSQL row locks; SQLite is not a concurrency substitute")
class PostgreSQLAuthConcurrencyTests(TransactionTestCase):
    def run_threads(self, action, count=6):
        def isolated(_):
            close_old_connections()
            try:
                return action()
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=count) as executor:
            return list(executor.map(isolated, range(count)))

    def test_shared_limit_allows_exact_budget(self):
        def attempt():
            try:
                consume_limit("synthetic", "same-phone", 2, 60)
                return True
            except Throttled:
                return False
        self.assertEqual(sum(self.run_threads(attempt)), 2)
        self.assertEqual(AuthRateLimit.objects.get().count, 2)

    def test_same_otp_cannot_create_two_accounts_concurrently(self):
        challenge = MobileOtpChallenge.create_challenge(phone="+919800000001", purpose="signup", raw_code="123456")
        challenge.delivery_confirmed = True
        challenge.save()
        payload = {"full_name": "Synthetic Customer", "phone": challenge.phone, "password": "SyntheticPassword!8924", "password_confirm": "SyntheticPassword!8924", "otp_challenge_id": str(challenge.pk), "otp_code": "123456"}
        def attempt():
            serializer = SignUpSerializer(data=payload)
            try:
                serializer.is_valid(raise_exception=True)
                serializer.save()
                return True
            except ValidationError:
                return False
        self.assertEqual(sum(self.run_threads(attempt)), 1)
        self.assertEqual(User.objects.count(), 1)

    def test_wrong_attempts_are_not_lost_concurrently(self):
        challenge = MobileOtpChallenge.create_challenge(phone="+919800000001", purpose="signup", raw_code="123456")
        challenge.delivery_confirmed = True
        challenge.save()
        def attempt():
            try:
                with_verified_otp(challenge_id=challenge.pk, phone=challenge.phone, purpose="signup", code="000000", action=lambda: None)
            except ValidationError:
                return False
            return True
        self.assertFalse(any(self.run_threads(attempt)))
        challenge.refresh_from_db()
        self.assertEqual(challenge.failed_attempts, settings.OTP_MAX_ATTEMPTS)
