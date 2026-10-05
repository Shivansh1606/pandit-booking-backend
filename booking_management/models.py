import re
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone


def validate_text_list(value):
    if not isinstance(value, list) or len(value) > 30 or any(
        not isinstance(item, str) or not item.strip() or len(item) > 300 for item in value
    ):
        raise ValidationError("Use a list of up to 30 non-empty descriptions (300 characters each).")


def validate_pincodes(value):
    if not isinstance(value, list) or not 1 <= len(value) <= 100 or any(
        not isinstance(item, str) or not re.fullmatch(r"[1-9][0-9]{5}", item) for item in value
    ):
        raise ValidationError("List 1–100 supported six-digit Indian pincodes.")


class PujaService(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    slug = models.SlugField(unique=True)
    name = models.CharField(max_length=120)
    summary = models.CharField(max_length=300)
    description = models.TextField(max_length=5000)
    duration_minutes = models.PositiveSmallIntegerField(validators=[MinValueValidator(30), MaxValueValidator(720)])
    inclusions = models.JSONField(default=list, validators=[validate_text_list])
    exclusions = models.JSONField(default=list, validators=[validate_text_list])
    preparation = models.JSONField(default=list, validators=[validate_text_list])
    is_published = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]

    def __str__(self):
        return self.name


class PanditOffering(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pandit = models.ForeignKey("pandits.PanditProfile", on_delete=models.PROTECT, related_name="offerings")
    service = models.ForeignKey(PujaService, on_delete=models.PROTECT, related_name="offerings")
    city = models.CharField(max_length=120)
    pincodes = models.JSONField(default=list, validators=[validate_pincodes])
    # Activation is an explicit operations decision, not inferred from old profile arrays.
    is_active = models.BooleanField(default=False)
    competence_review_note = models.CharField(max_length=500, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["service__name", "id"]
        constraints = [models.UniqueConstraint(fields=["pandit", "service"], name="unique_pandit_service")]

    def clean(self):
        if self.is_active and not self.competence_review_note.strip():
            raise ValidationError({"competence_review_note": "Record the service-scope review before activation."})

    def __str__(self):
        return f"{self.pandit} · {self.service}"


class AvailabilityWindow(models.Model):
    """Explicit dated working/blocked windows. No inferred weekly availability."""
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    pandit = models.ForeignKey("pandits.PanditProfile", on_delete=models.PROTECT, related_name="booking_windows")
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    is_blocked = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["starts_at", "id"]
        indexes = [models.Index(fields=["pandit", "starts_at", "ends_at"])]
        constraints = [models.CheckConstraint(condition=models.Q(ends_at__gt=models.F("starts_at")), name="availability_positive_interval")]


class Booking(models.Model):
    class RequestSource(models.TextChoices):
        REVIEWED_OFFERING = "reviewed_offering", "Reviewed service offering"
        DIRECT_ENQUIRY = "direct_enquiry", "Direct availability enquiry"

    class Status(models.TextChoices):
        REQUESTED = "requested", "Awaiting Pandit response"
        QUOTED = "quoted", "Quote ready"
        HELD = "held", "Temporary hold · not confirmed"
        EXPIRED = "expired", "Response or hold window expired"
        DECLINED = "declined", "Declined by Pandit"
        CANCELLED = "cancelled", "Cancelled · no payment collected"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    customer = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="bookings")
    pandit = models.ForeignKey("pandits.PanditProfile", on_delete=models.PROTECT, related_name="booking_requests")
    offering = models.ForeignKey(PanditOffering, on_delete=models.PROTECT, blank=True, null=True)
    request_source = models.CharField(
        max_length=24,
        choices=RequestSource.choices,
        default=RequestSource.REVIEWED_OFFERING,
        db_index=True,
    )
    customer_name = models.CharField(max_length=150)
    pandit_name = models.CharField(max_length=150)
    service_snapshot = models.JSONField()
    starts_at = models.DateTimeField()
    city = models.CharField(max_length=120)
    pincode = models.CharField(max_length=6)
    language = models.CharField(max_length=80)
    preparation_notes = models.CharField(max_length=1000, blank=True)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.REQUESTED, db_index=True)
    version = models.PositiveIntegerField(default=1)
    expires_at = models.DateTimeField(db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "id"]
        indexes = [models.Index(fields=["customer", "status"]), models.Index(fields=["pandit", "status"])]

    @property
    def effective_status(self):
        if self.status in {"requested", "quoted", "held"} and self.expires_at <= timezone.now():
            return self.Status.EXPIRED
        return self.status


class ImmutableRecord(models.Model):
    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValidationError("This history record is immutable. Create a new version instead.")
        return super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise ValidationError("History records cannot be deleted through application workflows.")


class BookingQuote(ImmutableRecord):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="quotes")
    version = models.PositiveIntegerField()
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    buffer_minutes = models.PositiveSmallIntegerField()
    line_items = models.JSONField()
    total = models.DecimalField(max_digits=10, decimal_places=2)
    currency = models.CharField(max_length=3, default="INR")
    scope = models.CharField(max_length=2000)
    terms = models.CharField(max_length=1000)
    valid_until = models.DateTimeField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(fields=["booking", "version"], name="unique_booking_quote_version"),
            models.CheckConstraint(condition=models.Q(total__gt=0), name="quote_positive_total"),
            models.CheckConstraint(condition=models.Q(ends_at__gt=models.F("starts_at")), name="quote_positive_interval"),
        ]


class Reservation(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    booking = models.OneToOneField(Booking, on_delete=models.PROTECT, related_name="reservation")
    quote = models.OneToOneField(BookingQuote, on_delete=models.PROTECT)
    pandit = models.ForeignKey("pandits.PanditProfile", on_delete=models.PROTECT)
    starts_at = models.DateTimeField()
    ends_at = models.DateTimeField()
    expires_at = models.DateTimeField(db_index=True)
    active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=models.Q(ends_at__gt=models.F("starts_at")), name="reservation_positive_interval")]
        indexes = [models.Index(fields=["pandit", "active", "starts_at"])]
        # PostgreSQL exclusion constraint is added by vendor-specific migration 0002.


class BookingEvent(ImmutableRecord):
    booking = models.ForeignKey(Booking, on_delete=models.PROTECT, related_name="events")
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True)
    status = models.CharField(max_length=20)
    message = models.CharField(max_length=500)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "id"]


class IdempotencyRecord(models.Model):
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    key = models.UUIDField()
    operation = models.CharField(max_length=120)
    payload_hash = models.CharField(max_length=64)
    booking = models.ForeignKey(Booking, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["actor", "operation", "key"], name="unique_booking_command")]
