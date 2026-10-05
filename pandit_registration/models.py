#backend/pandit_registration/models.py
import uuid
from pathlib import Path

from django.conf import settings
from django.core.validators import MaxValueValidator, MinValueValidator
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone


def private_document_upload_path(instance, filename):
    suffix = Path(filename).suffix.lower()
    return f"pandit-documents/{instance.profile_id}/{uuid.uuid4().hex}{suffix}"


class PanditProfile(models.Model):
    class VerificationStatus(models.TextChoices):
        PENDING = "pending", "Pending review"
        VERIFIED = "verified", "Verified"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="pandit_profile",
    )
    experience = models.PositiveSmallIntegerField(
        validators=[MinValueValidator(0), MaxValueValidator(70)]
    )
    description = models.TextField(max_length=600)
    availability = models.JSONField(default=list)
    languages = models.JSONField(default=list)
    pooja_types = models.JSONField(default=list)
    location = models.CharField(max_length=120, db_index=True)
    contact_email = models.EmailField(blank=True)
    contact_phone = models.CharField(max_length=20)
    profile_image_url = models.URLField(blank=True)
    verification_status = models.CharField(
        max_length=20,
        choices=VerificationStatus.choices,
        default=VerificationStatus.PENDING,
        db_index=True,
    )
    review_note = models.CharField(max_length=300, blank=True)
    reviewed_at = models.DateTimeField(blank=True, null=True)
    is_active = models.BooleanField(default=True)
    rating = models.DecimalField(
        max_digits=2,
        decimal_places=1,
        default=0,
        validators=[MinValueValidator(0), MaxValueValidator(5)],
    )
    review_count = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-rating", "-created_at"]
        permissions = [("review_panditprofile", "Can approve or reject Pandit profiles")]
        indexes = [
            models.Index(
                fields=["verification_status", "is_active"],
                name="pandits_pan_verific_7f9bc8_idx",
            ),
            models.Index(
                fields=["location", "verification_status"],
                name="pandits_pan_locatio_78e17d_idx",
            ),
        ]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(rating__gte=0, rating__lte=5),
                name="pandit_rating_between_zero_and_five",
            ),
            models.CheckConstraint(
                condition=models.Q(experience__gte=0, experience__lte=70),
                name="pandit_experience_between_zero_and_seventy",
            ),
        ]

    def __str__(self):
        return f"{self.user.full_name} ({self.verification_status})"

    def clean(self):
        super().clean()
        if self.verification_status == self.VerificationStatus.VERIFIED and not self.has_verified_identity_document:
            raise ValidationError({"verification_status": "A verified identity document is required before approving this profile."})

    def save(self, *args, **kwargs):
        # All supported evidence mutations use this same parent lock.
        with transaction.atomic():
            if not self._state.adding:
                type(self).objects.select_for_update().get(pk=self.pk)
            self.clean()
            return super().save(*args, **kwargs)

    @property
    def has_verified_identity_document(self):
        return self.documents.filter(
            document_type=PanditDocument.DocumentType.IDENTITY,
            verification_status=PanditDocument.VerificationStatus.VERIFIED,
        ).exists()


class PanditDocument(models.Model):
    class DocumentType(models.TextChoices):
        IDENTITY = "identity", "Identity proof"
        ADDRESS = "address", "Address proof"
        QUALIFICATION = "qualification", "Priest qualification / certificate"

    class IdentityProofKind(models.TextChoices):
        MASKED_AADHAAR = "masked_aadhaar", "Masked Aadhaar"
        VOTER_ID = "voter_id", "Voter ID"
        DRIVING_LICENCE = "driving_licence", "Driving licence"
        PASSPORT = "passport", "Passport"
        OTHER = "other", "Other government ID"

    class VerificationStatus(models.TextChoices):
        PENDING = "pending", "Pending review"
        VERIFIED = "verified", "Verified"
        REJECTED = "rejected", "Rejected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    profile = models.ForeignKey(
        PanditProfile,
        on_delete=models.CASCADE,
        related_name="documents",
    )
    document_type = models.CharField(max_length=30, choices=DocumentType.choices)
    identity_proof_kind = models.CharField(
        max_length=30,
        choices=IdentityProofKind.choices,
        blank=True,
    )
    file = models.FileField(upload_to=private_document_upload_path, max_length=255)
    original_name = models.CharField(max_length=180)
    content_type = models.CharField(max_length=80)
    file_size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64, db_index=True)
    verification_status = models.CharField(
        max_length=20,
        choices=VerificationStatus.choices,
        default=VerificationStatus.PENDING,
        db_index=True,
    )
    review_note = models.CharField(max_length=300, blank=True)
    reviewed_at = models.DateTimeField(blank=True, null=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["document_type", "-created_at"]
        permissions = [
            ("download_panditdocument", "Can download private Pandit documents"),
            ("review_panditdocument", "Can approve or reject Pandit documents"),
        ]
        indexes = [
            models.Index(fields=["profile", "document_type", "verification_status"]),
        ]

    def save(self, *args, **kwargs):
        with transaction.atomic():
            profile = PanditProfile.objects.select_for_update().get(pk=self.profile_id)
            previous = type(self).objects.filter(pk=self.pk).first() if not self._state.adding else None
            result = super().save(*args, **kwargs)
            if previous and previous.document_type == self.DocumentType.IDENTITY and (
                self.verification_status != self.VerificationStatus.VERIFIED
                or previous.file.name != self.file.name
                or self.document_type != self.DocumentType.IDENTITY
            ):
                reset_profile_review(profile)
            return result

    def delete(self, *args, **kwargs):
        with transaction.atomic():
            profile = PanditProfile.objects.select_for_update().get(pk=self.profile_id)
            result = super().delete(*args, **kwargs)
            reset_profile_review(profile)
            return result

    def __str__(self):
        return f"{self.profile.user.full_name} · {self.get_document_type_display()}"


def reset_profile_review(profile):
    profile.verification_status = PanditProfile.VerificationStatus.PENDING
    profile.review_note = ""
    profile.reviewed_at = None
    profile.save(update_fields=["verification_status", "review_note", "reviewed_at", "updated_at"])


class DocumentAccessLog(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    document_id = models.UUIDField()
    accessed_at = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        ordering = ["-accessed_at"]
