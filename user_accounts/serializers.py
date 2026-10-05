#backend/user_accounts/serializers.py
from django.contrib.auth import authenticate
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from rest_framework import serializers

from .models import MobileOtpChallenge, User
from .services import revoke_refresh_sessions, with_verified_otp
from .validators import normalize_mobile_number


class UserSerializer(serializers.ModelSerializer):
    has_pandit_profile = serializers.SerializerMethodField()
    pandit_status = serializers.SerializerMethodField()
    dashboard_path = serializers.SerializerMethodField()

    class Meta:
        model = User
        fields = (
            "id", "email", "full_name", "phone", "role", "date_joined",
            "has_pandit_profile", "pandit_status",
            "dashboard_path",
        )
        read_only_fields = fields

    def get_has_pandit_profile(self, obj):
        return hasattr(obj, "pandit_profile")

    def get_pandit_status(self, obj):
        profile = getattr(obj, "pandit_profile", None)
        return profile.verification_status if profile else None

    def get_dashboard_path(self, obj):
        return "/pandit/dashboard" if hasattr(obj, "pandit_profile") else "/customer/dashboard"


class OtpRequestSerializer(serializers.Serializer):
    phone = serializers.CharField(max_length=24)
    purpose = serializers.ChoiceField(choices=[MobileOtpChallenge.Purpose.SIGNUP])

    def validate_phone(self, value):
        try:
            phone = normalize_mobile_number(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0]) from exc
        if User.objects.filter(phone=phone).exists():
            raise serializers.ValidationError("An account with this mobile number already exists.")
        return phone


class SignUpSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(required=False, allow_blank=True, allow_null=True)
    phone = serializers.CharField(max_length=24)
    password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)
    password_confirm = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)
    otp_challenge_id = serializers.UUIDField(write_only=True)
    otp_code = serializers.RegexField(r"^[0-9]{6}$", write_only=True)

    class Meta:
        model = User
        fields = (
            "email", "full_name", "phone", "password", "password_confirm",
            "otp_challenge_id", "otp_code",
        )

    def validate_phone(self, value):
        try:
            phone = normalize_mobile_number(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0]) from exc
        if User.objects.filter(phone=phone).exists():
            raise serializers.ValidationError("An account with this mobile number already exists.")
        return phone

    def validate_email(self, value):
        if not value:
            return None
        email = value.strip().lower()
        if User.objects.filter(email__iexact=email).exists():
            raise serializers.ValidationError("An account with this email already exists.")
        return email

    def validate(self, attrs):
        if attrs["password"] != attrs["password_confirm"]:
            raise serializers.ValidationError({"password_confirm": "Passwords do not match."})
        validate_password(attrs["password"], User(
            full_name=attrs.get("full_name", ""), email=attrs.get("email"), phone=attrs.get("phone"),
        ))
        return attrs

    def create(self, validated_data):
        challenge_id = validated_data.pop("otp_challenge_id")
        otp_code = validated_data.pop("otp_code")
        validated_data.pop("password_confirm")
        password = validated_data.pop("password")
        return with_verified_otp(
            challenge_id=challenge_id, phone=validated_data["phone"],
            purpose=MobileOtpChallenge.Purpose.SIGNUP, code=otp_code,
            action=lambda: User.objects.create_user(password=password, **validated_data),
        )


class LoginSerializer(serializers.Serializer):
    phone = serializers.CharField(max_length=24)
    password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)

    def validate(self, attrs):
        try:
            phone = normalize_mobile_number(attrs["phone"])
        except DjangoValidationError as exc:
            raise serializers.ValidationError("Invalid mobile number or password.") from exc
        user = authenticate(
            request=self.context.get("request"), phone=phone, password=attrs["password"]
        )
        if user is None:
            raise serializers.ValidationError("Invalid mobile number or password.")
        if not user.is_active:
            raise serializers.ValidationError("This account is inactive.")
        attrs["user"] = user
        return attrs


class UserUpdateSerializer(serializers.ModelSerializer):
    email = serializers.EmailField(required=False, allow_blank=True, allow_null=True)

    class Meta:
        model = User
        fields = ("full_name", "email")

    def validate_full_name(self, value):
        cleaned = " ".join(value.split())
        if len(cleaned) < 2:
            raise serializers.ValidationError("Enter your full name.")
        return cleaned

    def validate_email(self, value):
        if not value:
            return None
        email = value.strip().lower()
        queryset = User.objects.filter(email__iexact=email).exclude(pk=self.instance.pk)
        if queryset.exists():
            raise serializers.ValidationError("An account with this email already exists.")
        return email

    @transaction.atomic
    def update(self, instance, validated_data):
        from pandit_registration.models import PanditProfile, reset_profile_review

        locked_user = User.objects.select_for_update().get(pk=instance.pk)
        name_changed = validated_data.get("full_name", locked_user.full_name) != locked_user.full_name
        user = super().update(locked_user, validated_data)
        if name_changed:
            profile = PanditProfile.objects.select_for_update().filter(user=user).first()
            if profile:
                reset_profile_review(profile)
        return user


class PasswordChangeSerializer(serializers.Serializer):
    current_password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)
    new_password_confirm = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)

    def validate_current_password(self, value):
        if not self.context["request"].user.check_password(value):
            raise serializers.ValidationError("Current password is incorrect.")
        return value

    def validate(self, attrs):
        if attrs["new_password"] != attrs["new_password_confirm"]:
            raise serializers.ValidationError({"new_password_confirm": "Passwords do not match."})
        validate_password(attrs["new_password"], self.context["request"].user)
        return attrs


class PasswordResetRequestSerializer(serializers.Serializer):
    phone = serializers.CharField(max_length=24)

    def validate_phone(self, value):
        try:
            return normalize_mobile_number(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0]) from exc


class PasswordResetSerializer(PasswordResetRequestSerializer):
    otp_challenge_id = serializers.UUIDField(write_only=True)
    otp_code = serializers.RegexField(r"^[0-9]{6}$", write_only=True)
    new_password = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)
    new_password_confirm = serializers.CharField(write_only=True, trim_whitespace=False, max_length=128)

    def validate(self, attrs):
        if attrs["new_password"] != attrs["new_password_confirm"]:
            raise serializers.ValidationError({"new_password_confirm": "Passwords do not match."})
        validate_password(attrs["new_password"])
        return attrs

    def create(self, validated_data):
        def reset_password():
            user = User.objects.select_for_update().filter(
                phone=validated_data["phone"], is_active=True,
            ).first()
            if not user:
                raise serializers.ValidationError({"otp_code": "Unable to reset this account. Check your details or contact support."})
            try:
                validate_password(validated_data["new_password"], user)
            except DjangoValidationError as exc:
                raise serializers.ValidationError({"new_password": exc.messages}) from exc
            user.set_password(validated_data["new_password"])
            user.save(update_fields=["password", "updated_at"])
            revoke_refresh_sessions(user)
            return user

        return with_verified_otp(
            challenge_id=validated_data["otp_challenge_id"], phone=validated_data["phone"],
            purpose=MobileOtpChallenge.Purpose.PASSWORD_RESET, code=validated_data["otp_code"],
            action=reset_password,
        )
