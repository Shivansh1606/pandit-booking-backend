#backend/user_accounts/tests.py
from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.test import override_settings
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken


User = get_user_model()


@override_settings(DEBUG=True, OTP_RETURN_CODE=True)
class AuthenticationApiTests(APITestCase):
    phone = "+919876543210"
    password = "StrongPass!284"

    def signup_payload(self, *, phone=None, email="customer@example.com"):
        selected_phone = phone or self.phone
        otp_response = self.client.post(
            reverse("accounts:otp-request"),
            {"phone": selected_phone, "purpose": "signup"},
            format="json",
        )
        self.assertEqual(otp_response.status_code, status.HTTP_201_CREATED)
        return {
            "email": email,
            "full_name": "Test Customer",
            "phone": selected_phone,
            "password": self.password,
            "password_confirm": self.password,
            "otp_challenge_id": otp_response.data["challenge_id"],
            "otp_code": otp_response.data["debug_otp"],
        }

    def test_signup_requires_mobile_otp_and_sets_refresh_cookie(self):
        response = self.client.post(
            reverse("accounts:signup"), self.signup_payload(), format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIn("access", response.data)
        self.assertTrue(response.cookies[settings.JWT_REFRESH_COOKIE_NAME]["httponly"])
        user = User.objects.get(phone=self.phone)
        self.assertTrue(user.check_password(self.password))

    def test_email_is_optional(self):
        response = self.client.post(
            reverse("accounts:signup"), self.signup_payload(email=None), format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertIsNone(User.objects.get(phone=self.phone).email)

    def test_incorrect_otp_is_rejected(self):
        payload = self.signup_payload()
        payload["otp_code"] = "000000" if payload["otp_code"] != "000000" else "111111"
        response = self.client.post(reverse("accounts:signup"), payload, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertFalse(User.objects.filter(phone=self.phone).exists())

    def test_login_uses_mobile_number_and_password(self):
        User.objects.create_user(phone=self.phone, full_name="Test Customer", password=self.password)
        response = self.client.post(
            reverse("accounts:login"),
            {"phone": "9876543210", "password": self.password},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("access", response.data)
        self.assertNotIn("refresh", response.data)

    def test_invalid_login_is_generic(self):
        response = self.client.post(
            reverse("accounts:login"),
            {"phone": "9876543210", "password": "WrongPass!123"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
        self.assertIn("Invalid mobile number or password", str(response.data))

    def test_refresh_requires_custom_header(self):
        signup_response = self.client.post(reverse("accounts:signup"), self.signup_payload(), format="json")
        self.client.cookies[settings.JWT_REFRESH_COOKIE_NAME] = signup_response.cookies[settings.JWT_REFRESH_COOKIE_NAME].value
        response = self.client.post(reverse("accounts:token-refresh"), {}, format="json")
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)

    def test_refresh_rotates_cookie(self):
        signup_response = self.client.post(reverse("accounts:signup"), self.signup_payload(), format="json")
        self.client.cookies[settings.JWT_REFRESH_COOKIE_NAME] = signup_response.cookies[settings.JWT_REFRESH_COOKIE_NAME].value
        response = self.client.post(reverse("accounts:token-refresh"), {}, format="json", HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertIn("access", response.data)
        self.assertIn(settings.JWT_REFRESH_COOKIE_NAME, response.cookies)

    def test_current_user_requires_authentication(self):
        response = self.client.get(reverse("accounts:me"))
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_authenticated_user_can_update_name_and_optional_email(self):
        user = User.objects.create_user(phone=self.phone, full_name="Old Name", password=self.password)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}")
        response = self.client.patch(
            reverse("accounts:me"),
            {"full_name": "Updated Customer", "email": "updated@example.com"},
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_200_OK)
        user.refresh_from_db()
        self.assertEqual(user.full_name, "Updated Customer")
        self.assertEqual(user.email, "updated@example.com")

    def test_password_change_requires_current_password(self):
        user = User.objects.create_user(phone=self.phone, full_name="Customer", password=self.password)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {RefreshToken.for_user(user).access_token}")
        response = self.client.post(
            reverse("accounts:password-change"),
            {
                "current_password": "incorrect-password",
                "new_password": "AnotherStrong!284",
                "new_password_confirm": "AnotherStrong!284",
            },
            format="json",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
