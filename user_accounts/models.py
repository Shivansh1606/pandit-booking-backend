#backend/user_accounts/models.py
import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.models import AbstractBaseUser, PermissionsMixin
from django.contrib.auth.hashers import check_password, make_password
from django.db import models
from django.utils import timezone

from .managers import UserManager
from .validators import validate_mobile_number


class User(AbstractBaseUser, PermissionsMixin):
    class Role(models.TextChoices):
        CUSTOMER = "customer", "Customer"
        PANDIT = "pandit", "Pandit"
        ADMIN = "admin", "Admin"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    email = models.EmailField(unique=True, blank=True, null=True)
    full_name = models.CharField(max_length=150)
    phone = models.CharField(
        "mobile number",
        max_length=16,
        unique=True,
        blank=True,
        null=True,
        validators=[validate_mobile_number],
    )
    role = models.CharField(max_length=20, choices=Role.choices, default=Role.CUSTOMER)
    is_active = models.BooleanField(default=True)
    is_staff = models.BooleanField(default=False)
    date_joined = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)

    objects = UserManager()

    USERNAME_FIELD = "phone"
    REQUIRED_FIELDS = ["full_name"]

    class Meta:
        ordering = ["-date_joined"]

    def __str__(self):
        return self.phone or self.email or str(self.pk)


class MobileOtpChallenge(models.Model):
    class Purpose(models.TextChoices):
        SIGNUP = "signup", "Sign up"
        PASSWORD_RESET = "password_reset", "Password reset"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    phone = models.CharField(max_length=16, db_index=True)
    purpose = models.CharField(max_length=20, choices=Purpose.choices)
    code_hash = models.CharField(max_length=128)
    expires_at = models.DateTimeField(db_index=True)
    failed_attempts = models.PositiveSmallIntegerField(default=0)
    consumed_at = models.DateTimeField(blank=True, null=True)
    delivery_confirmed = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["phone", "purpose", "created_at"])]

    @classmethod
    def create_challenge(cls, *, phone, purpose, raw_code):
        cls.objects.filter(
            phone=phone,
            purpose=purpose,
            consumed_at__isnull=True,
        ).update(consumed_at=timezone.now())
        return cls.objects.create(
            phone=phone,
            purpose=purpose,
            code_hash=make_password(raw_code),
            expires_at=timezone.now() + timedelta(seconds=settings.OTP_EXPIRY_SECONDS),
        )

    def verification_error(self, *, phone, raw_code):
        """Called with a row lock. Return errors so attempt updates can commit.

        Never raise a validation exception inside the transaction that records
        failed attempts. The service raises after leaving that transaction.
        """
        if not self.delivery_confirmed:
            return "This OTP is not available. Request a new OTP."
        if self.consumed_at:
            return "This OTP has already been used. Request a new OTP."
        if self.expires_at <= timezone.now():
            return "This OTP has expired. Request a new OTP."
        if self.failed_attempts >= settings.OTP_MAX_ATTEMPTS:
            return "Too many incorrect attempts. Request a new OTP."
        if self.phone != phone or not check_password(raw_code, self.code_hash):
            self.failed_attempts += 1
            self.save(update_fields=["failed_attempts"])
            return "The OTP is incorrect."
        return None

    def __str__(self):
        return f"{self.phone} · {self.purpose}"


class AuthRateLimit(models.Model):
    """Shared, transactional limits; identifiers are HMACs, never raw IP/phone."""

    key = models.CharField(max_length=64, primary_key=True)
    count = models.PositiveIntegerField(default=0)
    expires_at = models.DateTimeField(db_index=True)
