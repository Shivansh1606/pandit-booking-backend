import hashlib
import json
import uuid
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.exceptions import APIException, PermissionDenied, ValidationError

from pandit_registration.models import PanditProfile
from pandit_registration.visibility import public_profiles
from .models import AvailabilityWindow, Booking, BookingEvent, BookingQuote, IdempotencyRecord, PanditOffering, PujaService, Reservation
from .serializers import ServiceSerializer, validate_notice


class Conflict(APIException):
    status_code = 409
    default_code = "booking_conflict"
    default_detail = "This booking changed. Refresh and try again."


TERMS = "Milestone 2 pre-payment agreement v1: this quote can create a temporary hold only. No payment is collected and no ceremony is confirmed. You may cancel without a platform charge. The hold expires automatically."


def available_offerings():
    return PanditOffering.objects.select_related("service", "pandit__user").filter(
        is_active=True, service__is_published=True,
        pandit__is_active=True, pandit__user__is_active=True,
        pandit__verification_status="verified",
        pandit__documents__document_type="identity",
        pandit__documents__verification_status="verified",
    ).exclude(competence_review_note="").distinct()


def require_provider(profile):
    if not profile.is_active or not profile.user.is_active or profile.verification_status != "verified" or not profile.has_verified_identity_document:
        raise Conflict("Pandit Ji is not currently eligible for new booking commitments.")


def locked_offering(offering_id):
    offering = PanditOffering.objects.select_for_update().get(pk=offering_id)
    # Serialize activation/publishing changes with commitment decisions as well.
    service = PujaService.objects.select_for_update().get(pk=offering.service_id)
    if not offering.is_active or not service.is_published or not offering.competence_review_note.strip():
        raise Conflict("This service offering is no longer available.")
    offering.service = service
    return offering


def transition(booking, status, message, actor=None):
    booking.status = status
    booking.version += 1
    booking.save(update_fields=["status", "version", "expires_at", "updated_at"])
    BookingEvent.objects.create(booking=booking, actor=actor, status=status, message=message)


def expire_locked_provider(profile):
    """Caller holds provider mutex. Lazy expiry also runs without a scheduler."""
    now = timezone.now()
    due = Booking.objects.select_for_update().filter(
        pandit=profile, status__in=["requested", "quoted", "held"], expires_at__lte=now,
    )
    for booking in due:
        Reservation.objects.filter(booking=booking, active=True).update(active=False)
        transition(booking, "expired", "The response or temporary hold window expired. No payment was collected.")


def blocked_interval(start, duration, buffer):
    return start - timedelta(minutes=buffer), start + timedelta(minutes=duration + buffer)


def ensure_capacity(profile, start, end):
    if not AvailabilityWindow.objects.filter(pandit=profile, is_blocked=False, starts_at__lte=start, ends_at__gte=end).exists():
        raise Conflict("This time and its preparation/travel buffer are outside Pandit Ji’s published working windows.")
    if AvailabilityWindow.objects.filter(pandit=profile, is_blocked=True, starts_at__lt=end, ends_at__gt=start).exists():
        raise Conflict("Pandit Ji has blocked this time. Please choose another schedule.")
    if Reservation.objects.filter(pandit=profile, active=True, starts_at__lt=end, ends_at__gt=start).exists():
        raise Conflict("This time is already held. Choose another schedule or try after the other hold expires.")


def ensure_quote_capacity(profile, start, end, *, publish_direct_window=False):
    """Validate quote capacity and optionally publish an exact direct-enquiry window.

    The provider row is already locked by ``change_booking``, so the availability
    declaration, quote, audit event and idempotency record share one transaction.
    A direct quote may publish working time, but it can never override a block or
    an active reservation.
    """
    published = False
    has_working_window = AvailabilityWindow.objects.filter(
        pandit=profile, is_blocked=False, starts_at__lte=start, ends_at__gte=end,
    ).exists()
    if publish_direct_window and not has_working_window:
        if AvailabilityWindow.objects.filter(
            pandit=profile, is_blocked=True, starts_at__lt=end, ends_at__gt=start,
        ).exists():
            raise Conflict("Pandit Ji has blocked this time. Please choose another schedule.")
        if Reservation.objects.filter(
            pandit=profile, active=True, starts_at__lt=end, ends_at__gt=start,
        ).exists():
            raise Conflict("This time is already held. Choose another schedule or try after the other hold expires.")
        AvailabilityWindow.objects.create(
            pandit=profile, starts_at=start, ends_at=end, is_blocked=False,
        )
        published = True
    ensure_capacity(profile, start, end)
    return published


def run_command(actor, key, operation, data, action):
    try:
        key = uuid.UUID(str(key))
    except (ValueError, TypeError, AttributeError):
        raise ValidationError({"detail": "A UUID Idempotency-Key header is required."})
    fingerprint = hashlib.sha256(json.dumps(data, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()
    with transaction.atomic():
        locked_actor = get_user_model().objects.select_for_update().get(pk=actor.pk)
        if not locked_actor.is_active:
            raise PermissionDenied("This account is inactive.")
        prior = IdempotencyRecord.objects.filter(actor=actor, key=key, operation=operation).first()
        if prior:
            if prior.payload_hash != fingerprint:
                raise Conflict("This retry key was already used with different details. Start a new action.")
            return prior.booking, True
        booking = action()
        IdempotencyRecord.objects.create(actor=actor, key=key, operation=operation, payload_hash=fingerprint, booking=booking)
        return booking, False


def create_request(actor, data):
    offering = None
    if data.get("offering_id"):
        visible_offering = get_object_or_404(available_offerings(), pk=data["offering_id"])
        profile = PanditProfile.objects.select_for_update().get(pk=visible_offering.pandit_id)
        offering = locked_offering(visible_offering.pk)
        service_snapshot = dict(ServiceSerializer(offering.service).data)
        city = offering.city
        request_source = Booking.RequestSource.REVIEWED_OFFERING
    else:
        visible_profile = get_object_or_404(public_profiles(), pk=data["pandit_id"])
        profile = PanditProfile.objects.select_for_update().get(pk=visible_profile.pk)
        listed_service = next(
            (name.strip() for name in profile.pooja_types if isinstance(name, str) and name.strip().casefold() == data["service_name"].strip().casefold()),
            None,
        )
        if not listed_service:
            raise ValidationError({"service_name": "Choose a puja specialisation currently listed by this Pandit Ji."})
        service_snapshot = {
            "name": listed_service,
            "slug": "",
            "summary": "Direct availability enquiry based on Pandit Ji’s public specialisations.",
            "description": "Scope, duration, inclusions and charges must be agreed in Pandit Ji’s quote.",
            "duration_minutes": None,
            "inclusions": [],
            "exclusions": [],
            "preparation": [],
        }
        city = data["city"].strip()
        request_source = Booking.RequestSource.DIRECT_ENQUIRY
    require_provider(profile)
    if actor.pk == profile.user_id:
        raise ValidationError("You cannot request your own service.")
    if not actor.phone:
        raise PermissionDenied("A mobile-based account is required to submit a request.")
    if offering and data["pincode"] not in offering.pincodes:
        raise ValidationError({"pincode": "This Pandit offering does not cover that pincode."})
    if data["language"] not in profile.languages:
        raise ValidationError({"language": "Choose a language listed by this Pandit Ji."})
    validate_notice(data["starts_at"])
    expire_locked_provider(profile)
    if Booking.objects.filter(customer=actor, status__in=["requested", "quoted", "held"], expires_at__gt=timezone.now()).count() >= 10:
        raise Conflict("You already have 10 open requests. Resolve or cancel one before sending another.")
    if offering:
        start, end = blocked_interval(data["starts_at"], offering.service.duration_minutes, settings.BOOKING_BUFFER_MINUTES)
        ensure_capacity(profile, start, end)
    booking = Booking.objects.create(
        customer=actor, customer_name=actor.full_name, pandit=profile, pandit_name=profile.user.full_name,
        offering=offering, request_source=request_source, service_snapshot=service_snapshot,
        starts_at=data["starts_at"], city=city, pincode=data["pincode"], language=data["language"],
        preparation_notes=data["preparation_notes"],
        expires_at=min(timezone.now() + timedelta(hours=settings.BOOKING_REQUEST_HOURS), data["starts_at"]),
    )
    event_message = "Request sent to Pandit Ji. No slot is reserved yet."
    if request_source == Booking.RequestSource.DIRECT_ENQUIRY:
        event_message = "Direct availability enquiry sent to Pandit Ji. Service scope and calendar availability still need review; no slot is reserved."
    BookingEvent.objects.create(booking=booking, actor=actor, status="requested", message=event_message)
    return booking


def scoped_bookings(actor):
    return Booking.objects.filter(Q(customer=actor) | Q(pandit__user=actor)).select_related("pandit").prefetch_related("quotes", "events")


def change_booking(actor, booking_id, command, data):
    initial = get_object_or_404(scoped_bookings(actor), pk=booking_id)
    profile = PanditProfile.objects.select_for_update().get(pk=initial.pandit_id)
    expire_locked_provider(profile)
    booking = Booking.objects.select_for_update().get(pk=initial.pk)
    if booking.version != data["expected_version"]:
        raise Conflict("This request has changed or expired. Refresh it before continuing.")
    customer_action = command in {"accept", "cancel"}
    if (customer_action and booking.customer_id != actor.pk) or (not customer_action and profile.user_id != actor.pk):
        raise PermissionDenied("You cannot perform this action on this booking.")
    if booking.status not in {"requested", "quoted", "held"}:
        raise Conflict("This request is closed. Start a new request if you still need the service.")
    if command == "cancel":
        Reservation.objects.filter(booking=booking, active=True).update(active=False)
        transition(booking, "cancelled", f"Customer cancelled: {data['reason']}", actor)
        return booking
    if command == "decline":
        if booking.status == "held":
            raise Conflict("An accepted hold cannot be declined. Wait for expiry or ask the customer to cancel.")
        transition(booking, "declined", f"Pandit declined: {data['reason']}", actor)
        return booking
    require_provider(profile)
    if booking.offering_id:
        offering = locked_offering(booking.offering_id)
        if booking.pincode not in offering.pincodes or booking.language not in profile.languages:
            raise Conflict("Service coverage or language support changed. Please start a new request.")
    elif booking.language not in profile.languages:
        raise Conflict("Language support changed. Please start a new request.")
    validate_notice(booking.starts_at)
    if command == "quote":
        if booking.status == "held":
            raise Conflict("An accepted quote cannot be rewritten while its hold is active.")
        total = sum((item["amount"] for item in data["line_items"]), Decimal("0.00"))
        if not 0 < total <= Decimal("999999.99"):
            raise ValidationError({"line_items": "Quote total must be greater than zero and at most INR 999,999.99."})
        buffer = settings.BOOKING_BUFFER_MINUTES
        start, end = blocked_interval(booking.starts_at, data["duration_minutes"], buffer)
        published_window = ensure_quote_capacity(
            profile,
            start,
            end,
            publish_direct_window=booking.request_source == Booking.RequestSource.DIRECT_ENQUIRY,
        )
        valid_until = min(timezone.now() + timedelta(hours=data["valid_hours"]), booking.starts_at - timedelta(hours=settings.BOOKING_MIN_NOTICE_HOURS))
        if valid_until <= timezone.now():
            raise Conflict("The advance-notice window elapsed. Request a later ceremony time.")
        quote = BookingQuote.objects.create(
            booking=booking, version=booking.quotes.count() + 1, starts_at=booking.starts_at,
            ends_at=booking.starts_at + timedelta(minutes=data["duration_minutes"]), buffer_minutes=buffer,
            line_items=[{"label": item["label"], "amount": str(item["amount"])} for item in data["line_items"]],
            total=total, scope=data["scope"], terms=TERMS,
            valid_until=valid_until,
        )
        booking.expires_at = quote.valid_until
        message = f"Quote version {quote.version} is ready for review. Availability is not reserved."
        if published_window:
            message = (
                f"Quote version {quote.version} is ready for review. Pandit Ji published a working window "
                "for this direct enquiry; the slot is not reserved."
            )
        transition(booking, "quoted", message, actor)
        return booking
    if command == "accept":
        if booking.status != "quoted":
            raise Conflict("Only the latest open quote can be accepted.")
        quote = booking.quotes.first()
        if not quote or quote.pk != data["quote_id"] or quote.valid_until <= timezone.now():
            raise Conflict("This quote is outdated or expired. Review the latest quote.")
        start = quote.starts_at - timedelta(minutes=quote.buffer_minutes)
        end = quote.ends_at + timedelta(minutes=quote.buffer_minutes)
        ensure_capacity(profile, start, end)
        until = min(timezone.now() + timedelta(seconds=settings.BOOKING_HOLD_SECONDS), quote.valid_until)
        if until <= timezone.now():
            raise Conflict("The quote expired while availability was checked. Refresh the request.")
        try:
            with transaction.atomic():
                Reservation.objects.create(booking=booking, quote=quote, pandit=profile, starts_at=start, ends_at=end, expires_at=until)
        except IntegrityError as exc:
            raise Conflict("The slot was taken while you were reviewing it. Refresh and choose another schedule.") from exc
        booking.expires_at = until
        transition(booking, "held", "Quote accepted and slot temporarily held. Payment is not enabled; this is not a confirmed ceremony.", actor)
        return booking
    raise ValidationError("Unknown booking action.")
