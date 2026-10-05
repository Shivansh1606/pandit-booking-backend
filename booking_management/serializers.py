from datetime import timedelta
from django.utils.dateparse import parse_datetime

from django.conf import settings
from django.utils import timezone
from rest_framework import serializers

from .models import AvailabilityWindow, Booking, BookingEvent, BookingQuote, PanditOffering, PujaService


class StrictSerializer(serializers.Serializer):
    def to_internal_value(self, data):
        if isinstance(data, dict) and set(data) - set(self.fields):
            raise serializers.ValidationError({"detail": "Unsupported fields in this request."})
        return super().to_internal_value(data)


class AwareDateTimeField(serializers.DateTimeField):
    def to_internal_value(self, value):
        if isinstance(value, str):
            try:
                parsed = parse_datetime(value)
            except ValueError:
                parsed = None
            if parsed is None or timezone.is_naive(parsed):
                raise serializers.ValidationError("Use an ISO timestamp with an explicit UTC offset or Z.")
        return super().to_internal_value(value)


class ServiceSerializer(serializers.ModelSerializer):
    class Meta:
        model = PujaService
        fields = ["id", "slug", "name", "summary", "description", "duration_minutes", "inclusions", "exclusions", "preparation"]


class OfferingSerializer(serializers.ModelSerializer):
    service = ServiceSerializer()
    pandit_name = serializers.CharField(source="pandit.user.full_name")
    languages = serializers.JSONField(source="pandit.languages")

    class Meta:
        model = PanditOffering
        fields = ["id", "pandit", "pandit_name", "service", "city", "pincodes", "languages", "is_active"]


class WindowSerializer(serializers.ModelSerializer):
    starts_at = AwareDateTimeField()
    ends_at = AwareDateTimeField()
    class Meta:
        model = AvailabilityWindow
        fields = ["id", "starts_at", "ends_at", "is_blocked"]
        read_only_fields = ["id"]

    def validate(self, attrs):
        start, end = attrs["starts_at"], attrs["ends_at"]
        if start <= timezone.now() or start > timezone.now() + timedelta(days=365):
            raise serializers.ValidationError("Choose a future date within the next year.")
        if end <= start or end - start > timedelta(days=7):
            raise serializers.ValidationError("A window must last more than zero and at most seven days.")
        return attrs


class RequestSerializer(StrictSerializer):
    offering_id = serializers.UUIDField(required=False)
    pandit_id = serializers.UUIDField(required=False)
    service_name = serializers.CharField(max_length=120, required=False)
    city = serializers.CharField(max_length=120, required=False)
    starts_at = AwareDateTimeField()
    pincode = serializers.RegexField(r"^[1-9][0-9]{5}$")
    language = serializers.CharField(max_length=80)
    preparation_notes = serializers.CharField(max_length=1000, allow_blank=True, default="")

    def validate(self, attrs):
        offering = "offering_id" in attrs
        required_direct = {"pandit_id", "service_name", "city"}
        direct_fields = required_direct.intersection(attrs)
        if offering and direct_fields:
            raise serializers.ValidationError("Choose either a reviewed offering or a direct Pandit enquiry, not both.")
        if not offering and direct_fields != required_direct:
            raise serializers.ValidationError("A direct enquiry requires Pandit Ji, a listed puja service and venue city.")
        if not offering and not direct_fields:
            raise serializers.ValidationError("Choose a reviewed offering or Pandit Ji.")
        return attrs


class VersionSerializer(StrictSerializer):
    expected_version = serializers.IntegerField(min_value=1)


class LineItemSerializer(StrictSerializer):
    label = serializers.CharField(max_length=120)
    amount = serializers.DecimalField(max_digits=8, decimal_places=2, min_value=0)


class QuoteInputSerializer(VersionSerializer):
    duration_minutes = serializers.IntegerField(min_value=30, max_value=720)
    line_items = LineItemSerializer(many=True, allow_empty=False, max_length=20)
    scope = serializers.CharField(min_length=20, max_length=2000)
    valid_hours = serializers.IntegerField(min_value=1, max_value=168, default=24)


class AcceptSerializer(VersionSerializer):
    quote_id = serializers.UUIDField()


class ReasonSerializer(VersionSerializer):
    reason = serializers.CharField(min_length=3, max_length=300)


class QuoteSerializer(serializers.ModelSerializer):
    class Meta:
        model = BookingQuote
        fields = ["id", "version", "starts_at", "ends_at", "buffer_minutes", "line_items", "total", "currency", "scope", "terms", "valid_until", "created_at"]


class EventSerializer(serializers.ModelSerializer):
    class Meta:
        model = BookingEvent
        fields = ["id", "status", "message", "created_at"]


class BookingSerializer(serializers.ModelSerializer):
    status = serializers.CharField(source="effective_status")
    quotes = QuoteSerializer(many=True)
    events = EventSerializer(many=True)
    viewer_role = serializers.SerializerMethodField()
    server_time = serializers.SerializerMethodField()
    payment_available = serializers.SerializerMethodField()

    class Meta:
        model = Booking
        fields = ["id", "customer_name", "pandit_name", "request_source", "service_snapshot", "starts_at", "city", "pincode", "language", "preparation_notes", "status", "version", "expires_at", "created_at", "quotes", "events", "viewer_role", "server_time", "payment_available"]

    def get_viewer_role(self, obj):
        return "customer" if obj.customer_id == self.context["request"].user.pk else "pandit"

    def get_server_time(self, _obj):
        return timezone.now().isoformat()

    def get_payment_available(self, _obj):
        return False


class BookingSummarySerializer(BookingSerializer):
    class Meta(BookingSerializer.Meta):
        fields = [field for field in BookingSerializer.Meta.fields if field not in {"quotes", "events", "preparation_notes"}]


def validate_notice(start):
    now = timezone.now()
    if start < now + timedelta(hours=settings.BOOKING_MIN_NOTICE_HOURS) or start > now + timedelta(days=365):
        raise serializers.ValidationError({"starts_at": f"Choose a time at least {settings.BOOKING_MIN_NOTICE_HOURS} hours ahead, within one year."})
