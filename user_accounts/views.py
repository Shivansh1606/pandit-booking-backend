#backend/user_accounts/views.py
from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
import secrets
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.parsers import JSONParser
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.response import Response
from rest_framework.serializers import ValidationError
from rest_framework.views import APIView
from rest_framework_simplejwt.serializers import TokenRefreshSerializer
from rest_framework_simplejwt.tokens import RefreshToken, TokenError
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.utils import get_md5_hash_password

from .models import MobileOtpChallenge, User
from .otp import OtpDeliveryError, send_otp
from .services import revoke_refresh_sessions
from .throttles import AuthAbuseThrottle
from .serializers import (
    LoginSerializer,
    OtpRequestSerializer,
    PasswordChangeSerializer,
    PasswordResetRequestSerializer,
    PasswordResetSerializer,
    SignUpSerializer,
    UserSerializer,
    UserUpdateSerializer,
)


def _set_refresh_cookie(response, refresh_token):
    response.set_cookie(
        key=settings.JWT_REFRESH_COOKIE_NAME,
        value=str(refresh_token),
        max_age=int(settings.SIMPLE_JWT["REFRESH_TOKEN_LIFETIME"].total_seconds()),
        path=settings.JWT_REFRESH_COOKIE_PATH,
        domain=settings.JWT_REFRESH_COOKIE_DOMAIN,
        secure=settings.JWT_REFRESH_COOKIE_SECURE,
        httponly=True,
        samesite=settings.JWT_REFRESH_COOKIE_SAMESITE,
    )


def _delete_refresh_cookie(response):
    response.delete_cookie(
        key=settings.JWT_REFRESH_COOKIE_NAME,
        path=settings.JWT_REFRESH_COOKIE_PATH,
        domain=settings.JWT_REFRESH_COOKIE_DOMAIN,
        samesite=settings.JWT_REFRESH_COOKIE_SAMESITE,
    )


def _has_ajax_header(request):
    origin = request.headers.get("Origin")
    allowed_origins = {*settings.CORS_ALLOWED_ORIGINS, f"{request.scheme}://{request.get_host()}"}
    return request.headers.get("X-Requested-With") == "XMLHttpRequest" and (
        not origin or origin in allowed_origins
    )


class AuthAPIView(APIView):
    parser_classes = [JSONParser]
    throttle_classes = [AuthAbuseThrottle]


class SignUpView(AuthAPIView):
    permission_classes = [AllowAny]
    throttle_scope = "signup"

    def post(self, request):
        serializer = SignUpSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            user = serializer.save()
        except IntegrityError as exc:
            raise ValidationError(
                {"phone": "An account with this mobile number already exists."}
            ) from exc
        refresh = RefreshToken.for_user(user)
        response = Response(
            {
                "message": "Account created successfully.",
                "access": str(refresh.access_token),
                "user": UserSerializer(user).data,
            },
            status=status.HTTP_201_CREATED,
        )
        _set_refresh_cookie(response, refresh)
        return response


class LoginView(AuthAPIView):
    permission_classes = [AllowAny]
    throttle_scope = "login"

    def post(self, request):
        serializer = LoginSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        user = serializer.validated_data["user"]
        refresh = RefreshToken.for_user(user)
        response = Response(
            {
                "message": "Login successful.",
                "access": str(refresh.access_token),
                "user": UserSerializer(user).data,
            }
        )
        _set_refresh_cookie(response, refresh)
        return response


def _issue_otp(phone, purpose):
    code = f"{secrets.randbelow(1_000_000):06d}"
    challenge = MobileOtpChallenge.create_challenge(phone=phone, purpose=purpose, raw_code=code)
    try:
        send_otp(phone=phone, code=code, purpose=purpose)
    except OtpDeliveryError:
        MobileOtpChallenge.objects.filter(pk=challenge.pk).update(consumed_at=timezone.now())
        return Response({"detail": "SMS is temporarily unavailable. Please try again later."}, status=503)
    MobileOtpChallenge.objects.filter(pk=challenge.pk).update(delivery_confirmed=True)
    payload = {
        "message": "Verification code requested. Check your mobile; delivery may take a moment.",
        "challenge_id": challenge.id,
        "expires_in": settings.OTP_EXPIRY_SECONDS,
        "resend_after": settings.OTP_RESEND_SECONDS,
    }
    if settings.DEBUG and settings.OTP_RETURN_CODE:
        payload["debug_otp"] = code
    return Response(payload, status=status.HTTP_201_CREATED)


class OtpRequestView(AuthAPIView):
    permission_classes = [AllowAny]
    throttle_scope = "otp_request"

    def post(self, request):
        serializer = OtpRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        phone = serializer.validated_data["phone"]
        purpose = serializer.validated_data["purpose"]
        return _issue_otp(phone, purpose)


class RefreshTokenView(AuthAPIView):
    permission_classes = [AllowAny]
    throttle_scope = "token_refresh"

    def post(self, request):
        if not _has_ajax_header(request):
            return Response(
                {"detail": "Missing required request header."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        refresh_token = request.COOKIES.get(settings.JWT_REFRESH_COOKIE_NAME)
        if not refresh_token:
            return Response(
                {"detail": "Authentication session not found."},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        # Lock the account so password changes and simultaneous refreshes cannot
        # mint sessions from a revoked or already-rotated refresh token.
        try:
            token = RefreshToken(refresh_token)
            with transaction.atomic():
                user = User.objects.select_for_update().get(pk=token[api_settings.USER_ID_CLAIM])
                if not user.is_active or token.get(api_settings.REVOKE_TOKEN_CLAIM) != get_md5_hash_password(user.password):
                    raise AuthenticationFailed("Your session has expired. Please login again.")
                serializer = TokenRefreshSerializer(data={"refresh": refresh_token})
                serializer.is_valid(raise_exception=True)
        except (TokenError, User.DoesNotExist, KeyError, ValueError) as exc:
            raise AuthenticationFailed("Your session has expired. Please login again.") from exc
        response = Response({"access": serializer.validated_data["access"]})
        rotated_refresh = serializer.validated_data.get("refresh")
        if rotated_refresh:
            _set_refresh_cookie(response, rotated_refresh)
        return response


class LogoutView(AuthAPIView):
    permission_classes = [AllowAny]
    throttle_scope = "logout"

    def post(self, request):
        if not _has_ajax_header(request):
            return Response(
                {"detail": "Missing required request header."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        refresh_token = request.COOKIES.get(settings.JWT_REFRESH_COOKIE_NAME)
        if refresh_token:
            try:
                RefreshToken(refresh_token).blacklist()
            except TokenError:
                pass

        response = Response(status=status.HTTP_204_NO_CONTENT)
        _delete_refresh_cookie(response)
        return response


class CurrentUserView(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        user = type(request.user).objects.select_related("pandit_profile").get(pk=request.user.pk)
        return Response(UserSerializer(user).data)

    def patch(self, request):
        serializer = UserUpdateSerializer(request.user, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()
        user = type(user).objects.select_related("pandit_profile").get(pk=user.pk)
        return Response({"message": "Profile updated successfully.", "user": UserSerializer(user).data})


class PasswordChangeView(AuthAPIView):
    permission_classes = [IsAuthenticated]
    throttle_scope = "password_change"

    @transaction.atomic
    def post(self, request):
        request.user = User.objects.select_for_update().get(pk=request.user.pk)
        serializer = PasswordChangeSerializer(data=request.data, context={"request": request})
        serializer.is_valid(raise_exception=True)
        request.user.set_password(serializer.validated_data["new_password"])
        request.user.save(update_fields=["password", "updated_at"])
        revoke_refresh_sessions(request.user)
        response = Response({"message": "Password changed. Please login again."})
        _delete_refresh_cookie(response)
        return response


class PasswordResetRequestView(AuthAPIView):
    permission_classes = [AllowAny]
    throttle_scope = "otp_request"

    def post(self, request):
        serializer = PasswordResetRequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        # Identical issuance for any valid number avoids account lookup/timing
        # disclosure. Only an existing active account can complete a reset.
        return _issue_otp(serializer.validated_data["phone"], MobileOtpChallenge.Purpose.PASSWORD_RESET)


class PasswordResetView(AuthAPIView):
    permission_classes = [AllowAny]
    throttle_scope = "password_reset"

    def post(self, request):
        serializer = PasswordResetSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        response = Response({"message": "Password reset. Sign in again with your new password."})
        _delete_refresh_cookie(response)
        return response
