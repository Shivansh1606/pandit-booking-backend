#backend/pandit_registration/serializers.py
import hashlib
from pathlib import Path

from django.db import transaction
from django.urls import reverse
from rest_framework import serializers

from user_accounts.models import User
from user_accounts.validators import normalize_mobile_number
from django.core.exceptions import ValidationError as DjangoValidationError

from .models import PanditDocument, PanditProfile


DAYS_OF_WEEK = (
    "Sunday",
    "Monday",
    "Tuesday",
    "Wednesday",
    "Thursday",
    "Friday",
    "Saturday",
)


def _unique_clean_list(values):
    result = []
    seen = set()
    for value in values:
        cleaned = value.strip()
        key = cleaned.casefold()
        if cleaned and key not in seen:
            seen.add(key)
            result.append(cleaned)
    return result


class PublicPanditSerializer(serializers.ModelSerializer):
    name = serializers.CharField(source="user.full_name", read_only=True)
    profile_pic_url = serializers.CharField(source="profile_image_url", read_only=True)
    rating = serializers.FloatField(read_only=True)

    class Meta:
        model = PanditProfile
        fields = (
            "id",
            "name",
            "experience",
            "description",
            "availability",
            "languages",
            "pooja_types",
            "location",
            "profile_pic_url",
            "rating",
            "review_count",
        )


class PanditRegistrationSerializer(serializers.ModelSerializer):
    full_name = serializers.CharField(source="user.full_name", read_only=True)
    account_phone = serializers.CharField(source="user.phone", read_only=True)
    account_email = serializers.EmailField(source="user.email", read_only=True, allow_null=True)
    availability = serializers.ListField(
        child=serializers.ChoiceField(choices=DAYS_OF_WEEK),
        min_length=1,
        max_length=7,
    )
    languages = serializers.ListField(
        child=serializers.CharField(max_length=50), min_length=1, max_length=10
    )
    pooja_types = serializers.ListField(
        child=serializers.CharField(max_length=100), min_length=1, max_length=20
    )

    class Meta:
        model = PanditProfile
        fields = (
            "id",
            "full_name",
            "account_phone",
            "account_email",
            "experience",
            "description",
            "availability",
            "languages",
            "pooja_types",
            "location",
            "contact_email",
            "contact_phone",
            "profile_image_url",
            "is_active",
            "verification_status",
            "review_note",
            "reviewed_at",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "is_active",
            "verification_status",
            "review_note",
            "reviewed_at",
            "created_at",
            "updated_at",
        )

    def validate_languages(self, value):
        cleaned = _unique_clean_list(value)
        if not cleaned:
            raise serializers.ValidationError("Add at least one language.")
        return cleaned

    def validate_pooja_types(self, value):
        cleaned = _unique_clean_list(value)
        if not cleaned:
            raise serializers.ValidationError("Add at least one puja specialisation.")
        return cleaned

    def validate_availability(self, value):
        return list(dict.fromkeys(value))

    def validate_contact_phone(self, value):
        try:
            phone = normalize_mobile_number(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages[0]) from exc
        request = self.context.get("request")
        if request and phone != request.user.phone:
            raise serializers.ValidationError("Use your verified account mobile number. Mobile-number changes require a separate verification flow.")
        return phone

    @transaction.atomic
    def create(self, validated_data):
        user = self.context["request"].user
        profile = PanditProfile.objects.create(user=user, **validated_data)
        user.role = User.Role.PANDIT
        user.save(update_fields=["role", "updated_at"])
        return profile

    @transaction.atomic
    def update(self, instance, validated_data):
        for field, value in validated_data.items():
            setattr(instance, field, value)
        instance.verification_status = PanditProfile.VerificationStatus.PENDING
        instance.review_note = ""
        instance.reviewed_at = None
        instance.save()
        return instance


class PanditDocumentSerializer(serializers.ModelSerializer):
    document_type_display = serializers.CharField(source="get_document_type_display", read_only=True)
    identity_proof_kind_display = serializers.CharField(source="get_identity_proof_kind_display", read_only=True)
    download_url = serializers.SerializerMethodField()
    file = serializers.FileField(write_only=True)

    class Meta:
        model = PanditDocument
        fields = (
            "id",
            "document_type",
            "document_type_display",
            "identity_proof_kind",
            "identity_proof_kind_display",
            "file",
            "original_name",
            "content_type",
            "file_size",
            "verification_status",
            "review_note",
            "download_url",
            "created_at",
            "updated_at",
        )
        read_only_fields = (
            "id",
            "original_name",
            "content_type",
            "file_size",
            "verification_status",
            "review_note",
            "download_url",
            "created_at",
            "updated_at",
        )

    def get_download_url(self, obj):
        request = self.context.get("request")
        path = reverse("pandits:document-download", kwargs={"pk": obj.pk})
        return request.build_absolute_uri(path) if request else path

    def validate_file(self, uploaded_file):
        if uploaded_file.size > 5 * 1024 * 1024:
            raise serializers.ValidationError("Document must be 5 MB or smaller.")

        suffix = Path(uploaded_file.name).suffix.lower()
        allowed_content_types = {
            ".pdf": ("application/pdf", b"%PDF-"),
            ".jpg": ("image/jpeg", b"\xff\xd8\xff"),
            ".jpeg": ("image/jpeg", b"\xff\xd8\xff"),
            ".png": ("image/png", b"\x89PNG\r\n\x1a\n"),
        }
        expected = allowed_content_types.get(suffix)
        if not expected:
            raise serializers.ValidationError("Upload a PDF, JPG, JPEG or PNG file.")
        content_type, signature = expected
        header = uploaded_file.read(max(len(signature), 8))
        uploaded_file.seek(0)
        if uploaded_file.content_type != content_type or not header.startswith(signature):
            raise serializers.ValidationError("The file content does not match its extension.")
        return uploaded_file

    def validate(self, attrs):
        if (
            attrs["document_type"] == PanditDocument.DocumentType.IDENTITY
            and not attrs.get("identity_proof_kind")
        ):
            raise serializers.ValidationError(
                {"identity_proof_kind": "Select the identity proof type."}
            )
        if attrs["document_type"] != PanditDocument.DocumentType.IDENTITY:
            attrs["identity_proof_kind"] = ""
        return attrs

    @transaction.atomic
    def create(self, validated_data):
        uploaded_file = validated_data["file"]
        digest = hashlib.sha256()
        for chunk in uploaded_file.chunks():
            digest.update(chunk)
        uploaded_file.seek(0)
        profile = PanditProfile.objects.select_for_update().get(pk=validated_data["profile"].pk)
        validated_data["profile"] = profile
        file_hash = digest.hexdigest()
        if PanditDocument.objects.filter(profile=profile, sha256=file_hash).exists():
            raise serializers.ValidationError({"file": "This document has already been uploaded."})

        if validated_data["document_type"] == PanditDocument.DocumentType.IDENTITY:
            for document in profile.documents.filter(document_type=PanditDocument.DocumentType.IDENTITY):
                document.delete()

        document = PanditDocument.objects.create(
            **validated_data,
            original_name=Path(uploaded_file.name).name[:180],
            content_type=uploaded_file.content_type,
            file_size=uploaded_file.size,
            sha256=file_hash,
        )
        profile.verification_status = PanditProfile.VerificationStatus.PENDING
        profile.review_note = ""
        profile.reviewed_at = None
        profile.save(update_fields=["verification_status", "review_note", "reviewed_at", "updated_at"])
        return document
