import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from unittest import skipUnless
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.core.exceptions import ValidationError as ModelValidationError
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from pandit_registration.models import PanditDocument, PanditProfile
from .models import AvailabilityWindow, Booking, BookingEvent, BookingQuote, IdempotencyRecord, PanditOffering, PujaService, Reservation
from .services import change_booking, run_command


def fixtures():
    user_model = get_user_model()
    customer = user_model.objects.create_user(phone="919800000001", full_name="Test Customer", password="Test-only-password7!")
    other = user_model.objects.create_user(phone="919800000002", full_name="Other Customer", password="Test-only-password7!")
    provider = user_model.objects.create_user(phone="919800000003", full_name="Test Pandit", password="Test-only-password7!")
    profile = PanditProfile.objects.create(user=provider, experience=5, description="Test profile", location="Noida", contact_phone=provider.phone, languages=["Hindi"], pooja_types=["Hawan"])
    PanditDocument.objects.create(profile=profile, document_type="identity", file="synthetic-id.pdf", original_name="synthetic-id.pdf", content_type="application/pdf", file_size=30, sha256="a" * 64, verification_status="verified")
    profile.verification_status = "verified"
    profile.save()
    service = PujaService.objects.create(slug="test-hawan", name="Test Hawan", summary="Synthetic test service", description="Synthetic test scope", duration_minutes=60, is_published=True, inclusions=["Ritual guidance"], exclusions=["Travel outside agreed area"], preparation=["Discuss samagri"])
    offering = PanditOffering.objects.create(pandit=profile, service=service, city="Noida", pincodes=["201301"], is_active=True, competence_review_note="Synthetic test review")
    start = (timezone.now() + timedelta(days=5)).replace(microsecond=0)
    window = AvailabilityWindow.objects.create(pandit=profile, starts_at=start - timedelta(hours=3), ends_at=start + timedelta(hours=15))
    return customer, other, provider, profile, offering, start, window


class BookingTests(TestCase):
    def setUp(self):
        cache.clear()
        self.customer, self.other, self.provider, self.profile, self.offering, self.start, self.window = fixtures()
        self.client = APIClient()
        self.client.force_authenticate(self.customer)

    def payload(self, **changes):
        return {"offering_id": str(self.offering.pk), "starts_at": self.start.isoformat(), "pincode": "201301", "language": "Hindi", **changes}

    def post(self, url, data, key=None):
        return self.client.post(url, data, format="json", HTTP_IDEMPOTENCY_KEY=str(key or uuid.uuid4()))

    def request_booking(self):
        response = self.post("/api/v1/bookings/", self.payload())
        self.assertEqual(response.status_code, 201, response.data)
        return response.data

    def quote(self, booking, **changes):
        self.client.force_authenticate(self.provider)
        response = self.post(f"/api/v1/bookings/{booking['id']}/quote/", {"expected_version": booking["version"], "duration_minutes": 60, "line_items": [{"label": "Pandit service", "amount": "1500.25"}, {"label": "Samagri", "amount": "500.50"}], "scope": "Ritual guidance with agreed samagri and venue preparation.", **changes})
        self.assertEqual(response.status_code, 200, response.data)
        return response.data

    def accept(self, quoted, key=None):
        self.client.force_authenticate(self.customer)
        return self.post(f"/api/v1/bookings/{quoted['id']}/accept/", {"expected_version": quoted["version"], "quote_id": quoted["quotes"][0]["id"]}, key)

    def test_catalogue_visibility_and_pincode_filter(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get("/api/v1/services/").data["count"], 1)
        self.assertEqual(self.client.get("/api/v1/offerings/?pincode=201301").data["count"], 1)
        self.assertEqual(self.client.get("/api/v1/offerings/?pincode=201302").data["count"], 0)
        self.assertEqual(self.client.get("/api/v1/offerings/?pandit=bad").status_code, 400)
        self.offering.service.is_published = False
        self.offering.service.save()
        self.assertEqual(self.client.get("/api/v1/services/").data["count"], 0)
        self.assertEqual(self.client.get("/api/v1/offerings/").data["count"], 0)

    def test_request_is_private_unconfirmed_and_synced(self):
        response = self.post("/api/v1/bookings/", self.payload())
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response["Location"], f"/api/v1/bookings/{response.data['id']}/")
        booking = response.data
        self.assertEqual(booking["status"], "requested")
        self.assertFalse(booking["payment_available"])
        self.assertEqual(Reservation.objects.count(), 0)
        self.assertEqual(self.client.get("/api/v1/bookings/").data["count"], 1)
        self.assertEqual(self.client.get("/api/v1/dashboards/customer/").data["counts"]["requested"], 1)
        self.client.force_authenticate(self.provider)
        self.assertEqual(self.client.get("/api/v1/bookings/?role=pandit").data["count"], 1)
        self.assertEqual(self.client.get("/api/v1/dashboards/pandit/").data["counts"]["requested"], 1)
        response = self.client.get(f"/api/v1/bookings/{booking['id']}/")
        self.assertEqual(response.data["viewer_role"], "pandit")
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("phone", response.data)

    def test_direct_enquiry_without_offering_syncs_to_both_inboxes(self):
        self.offering.is_active = False
        self.offering.save()
        self.window.delete()
        payload = {
            "pandit_id": str(self.profile.pk),
            "service_name": "Hawan",
            "city": "Noida",
            "pincode": "201301",
            "language": "Hindi",
            "starts_at": self.start.isoformat(),
            "preparation_notes": "Please discuss samagri and venue access.",
        }
        response = self.post("/api/v1/bookings/", payload)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["request_source"], "direct_enquiry")
        self.assertEqual(response.data["service_snapshot"]["name"], "Hawan")
        booking = Booking.objects.get(pk=response.data["id"])
        self.assertIsNone(booking.offering_id)
        self.assertEqual(self.client.get("/api/v1/bookings/").data["count"], 1)
        self.assertEqual(self.client.get("/api/v1/dashboards/customer/").data["counts"]["requested"], 1)
        self.client.force_authenticate(self.provider)
        self.assertEqual(self.client.get("/api/v1/bookings/?role=pandit").data["count"], 1)
        self.assertEqual(self.client.get("/api/v1/dashboards/pandit/").data["counts"]["requested"], 1)

    def test_direct_enquiry_validates_public_profile_and_listed_service(self):
        payload = {
            "pandit_id": str(self.profile.pk), "service_name": "Not listed", "city": "Noida",
            "pincode": "201301", "language": "Hindi", "starts_at": self.start.isoformat(),
        }
        self.assertEqual(self.post("/api/v1/bookings/", payload).status_code, 400)
        self.client.force_authenticate(self.provider)
        own = {**payload, "service_name": "Hawan"}
        self.assertEqual(self.post("/api/v1/bookings/", own).status_code, 400)
        self.client.force_authenticate(self.customer)
        self.profile.verification_status = "pending"
        self.profile.save()
        self.assertEqual(self.post("/api/v1/bookings/", own).status_code, 404)

    def test_direct_enquiry_quote_publishes_required_window_idempotently(self):
        self.offering.is_active = False
        self.offering.save()
        self.window.delete()
        response = self.post("/api/v1/bookings/", {
            "pandit_id": str(self.profile.pk), "service_name": "Hawan", "city": "Noida",
            "pincode": "201301", "language": "Hindi", "starts_at": self.start.isoformat(),
        })
        self.assertEqual(response.status_code, 201, response.data)
        self.client.force_authenticate(self.provider)
        quote_payload = {
            "expected_version": 1, "duration_minutes": 60,
            "line_items": [{"label": "Pandit service", "amount": "1500.00"}],
            "scope": "Ritual guidance and samagri responsibilities as discussed.",
        }
        key = uuid.uuid4()
        quoted = self.post(f"/api/v1/bookings/{response.data['id']}/quote/", quote_payload, key)
        self.assertEqual(quoted.status_code, 200, quoted.data)
        self.assertEqual(quoted.data["status"], "quoted")
        retry = self.post(f"/api/v1/bookings/{response.data['id']}/quote/", quote_payload, key)
        self.assertEqual(retry.status_code, 200, retry.data)
        window = AvailabilityWindow.objects.get(pandit=self.profile, is_blocked=False)
        self.assertEqual(window.starts_at, self.start - timedelta(minutes=30))
        self.assertEqual(window.ends_at, self.start + timedelta(minutes=90))
        self.assertEqual(BookingQuote.objects.count(), 1)
        self.assertEqual(AvailabilityWindow.objects.count(), 1)
        self.assertTrue(any("published a working window" in event["message"] for event in quoted.data["events"]))

    def test_direct_enquiry_quote_cannot_override_a_block(self):
        self.offering.is_active = False
        self.offering.save()
        self.window.delete()
        response = self.post("/api/v1/bookings/", {
            "pandit_id": str(self.profile.pk), "service_name": "Hawan", "city": "Noida",
            "pincode": "201301", "language": "Hindi", "starts_at": self.start.isoformat(),
        })
        AvailabilityWindow.objects.create(
            pandit=self.profile, starts_at=self.start - timedelta(minutes=15),
            ends_at=self.start + timedelta(minutes=15), is_blocked=True,
        )
        self.client.force_authenticate(self.provider)
        result = self.post(f"/api/v1/bookings/{response.data['id']}/quote/", {
            "expected_version": 1, "duration_minutes": 60,
            "line_items": [{"label": "Pandit service", "amount": "1500.00"}],
            "scope": "Ritual guidance and samagri responsibilities as discussed.",
        })
        self.assertEqual(result.status_code, 409, result.data)
        self.assertIn("blocked", result.data["detail"])
        self.assertFalse(AvailabilityWindow.objects.filter(is_blocked=False).exists())
        self.assertFalse(BookingQuote.objects.exists())

    def test_direct_enquiry_quote_cannot_override_an_active_hold(self):
        accepted = self.accept(self.quote(self.request_booking()))
        self.assertEqual(accepted.status_code, 200, accepted.data)
        self.window.delete()
        response = self.post("/api/v1/bookings/", {
            "pandit_id": str(self.profile.pk), "service_name": "Hawan", "city": "Noida",
            "pincode": "201301", "language": "Hindi", "starts_at": self.start.isoformat(),
        })
        self.assertEqual(response.status_code, 201, response.data)
        self.client.force_authenticate(self.provider)
        result = self.post(f"/api/v1/bookings/{response.data['id']}/quote/", {
            "expected_version": 1, "duration_minutes": 60,
            "line_items": [{"label": "Pandit service", "amount": "1500.00"}],
            "scope": "Ritual guidance and samagri responsibilities as discussed.",
        })
        self.assertEqual(result.status_code, 409, result.data)
        self.assertIn("already held", result.data["detail"])
        self.assertFalse(AvailabilityWindow.objects.exists())
        self.assertFalse(BookingQuote.objects.filter(booking_id=response.data["id"]).exists())

    def test_direct_quote_window_rolls_back_when_audit_write_fails(self):
        self.offering.is_active = False
        self.offering.save()
        self.window.delete()
        response = self.post("/api/v1/bookings/", {
            "pandit_id": str(self.profile.pk), "service_name": "Hawan", "city": "Noida",
            "pincode": "201301", "language": "Hindi", "starts_at": self.start.isoformat(),
        })
        before = IdempotencyRecord.objects.count()
        self.client.force_authenticate(self.provider)
        with patch("booking_management.services.BookingEvent.objects.create", side_effect=RuntimeError("Synthetic audit failure")):
            with self.assertRaises(RuntimeError):
                self.post(f"/api/v1/bookings/{response.data['id']}/quote/", {
                    "expected_version": 1, "duration_minutes": 60,
                    "line_items": [{"label": "Pandit service", "amount": "1500.00"}],
                    "scope": "Ritual guidance and samagri responsibilities as discussed.",
                })
        self.assertFalse(AvailabilityWindow.objects.exists())
        self.assertFalse(BookingQuote.objects.exists())
        self.assertEqual(Booking.objects.get(pk=response.data["id"]).status, "requested")
        self.assertEqual(IdempotencyRecord.objects.count(), before)

    def test_anonymous_cannot_create(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.post("/api/v1/bookings/", self.payload()).status_code, 401)

    def test_cross_account_and_staff_cannot_read_or_change(self):
        booking = self.request_booking()
        self.other.is_staff = True
        self.other.save()
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get(f"/api/v1/bookings/{booking['id']}/").status_code, 404)
        self.assertEqual(self.client.get("/api/v1/bookings/").data["count"], 0)
        self.assertEqual(self.post(f"/api/v1/bookings/{booking['id']}/cancel/", {"expected_version": 1, "reason": "Not my booking"}).status_code, 404)

    def test_idempotent_create_and_payload_mismatch(self):
        key = uuid.uuid4()
        first = self.post("/api/v1/bookings/", self.payload(), key)
        retry = self.post("/api/v1/bookings/", self.payload(), key)
        self.assertEqual(retry.status_code, 200)
        self.assertEqual(first.data["id"], retry.data["id"])
        self.assertEqual(Booking.objects.count(), 1)
        self.assertEqual(self.post("/api/v1/bookings/", self.payload(language="English"), key).status_code, 409)
        self.assertEqual(IdempotencyRecord.objects.count(), 1)

    def test_missing_key_and_unsupported_fields_rejected(self):
        self.assertEqual(self.client.post("/api/v1/bookings/", self.payload(), format="json").status_code, 400)
        self.assertEqual(self.post("/api/v1/bookings/", self.payload(status="confirmed")).status_code, 400)
        self.assertEqual(self.post("/api/v1/bookings/", []).status_code, 400)

    def test_notice_coverage_language_self_and_unscheduled_rejected(self):
        for changes in [{"starts_at": timezone.now().isoformat()}, {"pincode": "201302"}, {"language": "French"}]:
            self.assertEqual(self.post("/api/v1/bookings/", self.payload(**changes)).status_code, 400)
        self.client.force_authenticate(self.provider)
        self.assertEqual(self.post("/api/v1/bookings/", self.payload()).status_code, 400)
        self.client.force_authenticate(self.customer)
        self.window.delete()
        self.assertEqual(self.post("/api/v1/bookings/", self.payload()).status_code, 409)

    def test_quote_version_immutable_and_totals_server_computed(self):
        first = self.quote(self.request_booking())
        second = self.quote(first)
        self.assertEqual(second["quotes"][0]["version"], 2)
        self.assertEqual(second["quotes"][0]["total"], "2000.75")
        self.assertEqual(len(second["quotes"]), 2)
        original = BookingQuote.objects.get(pk=first["quotes"][0]["id"])
        original.total = 1
        with self.assertRaises(ModelValidationError):
            original.save()
        self.assertEqual(self.accept(first).status_code, 409)

    def test_wrong_role_and_client_total_rejected(self):
        booking = self.request_booking()
        response = self.post(f"/api/v1/bookings/{booking['id']}/decline/", {"expected_version": 1, "reason": "Customer cannot decline"})
        self.assertEqual(response.status_code, 403)
        self.client.force_authenticate(self.provider)
        response = self.post(f"/api/v1/bookings/{booking['id']}/quote/", {"expected_version": 1, "duration_minutes": 60, "line_items": [{"label": "Service", "amount": "100"}], "scope": "Test scope sufficiently detailed", "total": "1"})
        self.assertEqual(response.status_code, 400)

    def test_accept_creates_buffered_hold_replay_does_not_extend(self):
        quoted = self.quote(self.request_booking())
        key = uuid.uuid4()
        accepted = self.accept(quoted, key)
        self.assertEqual(accepted.status_code, 200, accepted.data)
        self.assertEqual(accepted.data["status"], "held")
        reservation = Reservation.objects.get()
        self.assertEqual(reservation.starts_at, self.start - timedelta(minutes=30))
        self.assertEqual(reservation.ends_at, self.start + timedelta(minutes=90))
        self.assertEqual(self.accept(quoted, key).data["expires_at"], accepted.data["expires_at"])
        self.assertEqual(Reservation.objects.count(), 1)

    def test_overlapping_quote_acceptance_conflicts_and_cancellation_releases(self):
        first = self.request_booking()
        second = self.request_booking()
        quoted_a, quoted_b = self.quote(first), self.quote(second)
        accepted = self.accept(quoted_a)
        self.assertEqual(self.accept(quoted_b).status_code, 409)
        cancelled = self.post(f"/api/v1/bookings/{first['id']}/cancel/", {"expected_version": accepted.data["version"], "reason": "Change of plans"})
        self.assertEqual(cancelled.data["status"], "cancelled")
        self.assertEqual(self.accept(quoted_b).status_code, 200)
        self.assertEqual(Reservation.objects.filter(active=True).count(), 1)

    def test_expired_hold_released_lazily_and_read_reports_expired(self):
        first, second = self.request_booking(), self.request_booking()
        quoted_a, quoted_b = self.quote(first), self.quote(second)
        self.accept(quoted_a)
        Booking.objects.filter(pk=first["id"]).update(expires_at=timezone.now() - timedelta(seconds=1))
        Reservation.objects.update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.client.get(f"/api/v1/bookings/{first['id']}/").data["status"], "expired")
        self.assertEqual(self.accept(quoted_b).status_code, 200)
        self.assertEqual(Reservation.objects.filter(active=True).count(), 1)
        self.assertTrue(BookingEvent.objects.filter(booking_id=first["id"], status="expired").exists())

    def test_suspended_provider_cannot_commit_new_hold(self):
        quoted = self.quote(self.request_booking())
        self.profile.verification_status = "pending"
        self.profile.save()
        self.assertEqual(self.accept(quoted).status_code, 409)

    def test_schedule_ownership_and_protection_of_hold(self):
        quoted = self.quote(self.request_booking())
        self.accept(quoted)
        self.client.force_authenticate(self.provider)
        self.assertEqual(self.client.delete(f"/api/v1/schedule/{self.window.pk}/").status_code, 409)
        self.assertEqual(self.client.post("/api/v1/schedule/", {"starts_at": self.start.isoformat(), "ends_at": (self.start + timedelta(hours=1)).isoformat(), "is_blocked": True}, format="json").status_code, 409)
        self.client.force_authenticate(self.other)
        self.assertEqual(self.client.get("/api/v1/schedule/").status_code, 404)

    def test_public_availability_never_exposes_booking_or_customer(self):
        quoted = self.quote(self.request_booking())
        self.accept(quoted)
        self.client.force_authenticate(None)
        response = self.client.get(f"/api/v1/availability/{self.profile.pk}/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(set(response.data["busy"][0]), {"starts_at", "ends_at"})

    def test_service_snapshot_survives_catalogue_edits(self):
        booking = self.request_booking()
        self.offering.service.name = "Revised title"
        self.offering.service.save()
        self.assertEqual(self.client.get(f"/api/v1/bookings/{booking['id']}/").data["service_snapshot"]["name"], "Test Hawan")

    def test_no_client_confirmation_or_payment_route(self):
        booking = self.request_booking()
        self.assertEqual(self.client.patch(f"/api/v1/bookings/{booking['id']}/", {"status": "confirmed"}, format="json").status_code, 405)
        self.assertEqual(self.post(f"/api/v1/bookings/{booking['id']}/payment-orders/", {}).status_code, 404)

    def test_naive_timestamps_are_rejected(self):
        self.assertEqual(self.post("/api/v1/bookings/", self.payload(starts_at="2027-01-02T10:00:00")).status_code, 400)

    def test_latest_version_cannot_accept_a_superseded_quote_id(self):
        old = self.quote(self.request_booking())
        current = self.quote(old)
        self.client.force_authenticate(self.customer)
        result = self.post(f"/api/v1/bookings/{current['id']}/accept/", {"expected_version": current["version"], "quote_id": old["quotes"][0]["id"]})
        self.assertEqual(result.status_code, 409)
        self.assertFalse(Reservation.objects.exists())

    def test_expired_quote_cannot_be_accepted(self):
        quoted = self.quote(self.request_booking())
        Booking.objects.filter(pk=quoted["id"]).update(expires_at=timezone.now() - timedelta(seconds=1))
        self.assertEqual(self.accept(quoted).status_code, 409)
        self.assertFalse(Reservation.objects.exists())

    def test_negative_and_zero_total_quotes_rejected(self):
        booking = self.request_booking()
        self.client.force_authenticate(self.provider)
        for amount in ["-1.00", "0.00", "NaN", "1.123"]:
            response = self.post(f"/api/v1/bookings/{booking['id']}/quote/", {"expected_version": 1, "duration_minutes": 60, "line_items": [{"label": "Service", "amount": amount}], "scope": "Test scope sufficiently detailed"})
            self.assertEqual(response.status_code, 400, response.data)
        self.assertFalse(BookingQuote.objects.exists())

    def test_quote_retry_creates_only_one_version(self):
        booking = self.request_booking()
        self.client.force_authenticate(self.provider)
        key = uuid.uuid4()
        payload = {"expected_version": 1, "duration_minutes": 60, "line_items": [{"label": "Service", "amount": "100.00"}], "scope": "Test scope sufficiently detailed"}
        for _ in range(2):
            self.assertEqual(self.post(f"/api/v1/bookings/{booking['id']}/quote/", payload, key).status_code, 200)
        self.assertEqual(BookingQuote.objects.count(), 1)

    def test_deactivated_offering_blocks_hold(self):
        quoted = self.quote(self.request_booking())
        self.offering.is_active = False
        self.offering.save()
        self.assertEqual(self.accept(quoted).status_code, 409)

    def test_failed_event_rolls_back_hold_and_command(self):
        quoted = self.quote(self.request_booking())
        before = IdempotencyRecord.objects.count()
        with patch("booking_management.services.BookingEvent.objects.create", side_effect=RuntimeError("Synthetic audit failure")):
            with self.assertRaises(RuntimeError):
                self.accept(quoted)
        self.assertFalse(Reservation.objects.exists())
        self.assertEqual(Booking.objects.get(pk=quoted["id"]).status, "quoted")
        self.assertEqual(IdempotencyRecord.objects.count(), before)

    def test_blocked_interval_prevents_request(self):
        AvailabilityWindow.objects.create(pandit=self.profile, starts_at=self.start, ends_at=self.start + timedelta(hours=1), is_blocked=True)
        self.assertEqual(self.post("/api/v1/bookings/", self.payload()).status_code, 409)

    def test_schedule_identical_retry_does_not_duplicate(self):
        self.client.force_authenticate(self.provider)
        payload = {"starts_at": (self.start + timedelta(days=1)).isoformat(), "ends_at": (self.start + timedelta(days=1, hours=4)).isoformat()}
        first = self.client.post("/api/v1/schedule/", payload, format="json")
        second = self.client.post("/api/v1/schedule/", payload, format="json")
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 200)
        self.assertEqual(first.data["id"], second.data["id"])

    def test_directory_filters_and_totals_are_server_side(self):
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get("/api/v1/pandits/?puja=Hawan&language=Hindi&sort=name").data["count"], 1)
        self.assertEqual(self.client.get("/api/v1/pandits/?language=English").data["count"], 0)
        self.assertEqual(self.client.get("/api/v1/pandits/?puja=Vivah").data["count"], 0)

    def test_preflight_allows_idempotency_header(self):
        response = self.client.options("/api/v1/bookings/", HTTP_ORIGIN="http://localhost:5173", HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST", HTTP_ACCESS_CONTROL_REQUEST_HEADERS="authorization,content-type,idempotency-key")
        self.assertIn("idempotency-key", response["Access-Control-Allow-Headers"])

    def test_admin_does_not_expose_state_mutation(self):
        from django.contrib import admin
        from django.test import RequestFactory
        request = RequestFactory().get("/admin/")
        request.user = self.provider
        for model in (Booking, BookingQuote, Reservation, BookingEvent):
            model_admin = admin.site._registry[model]
            self.assertFalse(model_admin.has_add_permission(request))
            self.assertFalse(model_admin.has_change_permission(request))
            self.assertFalse(model_admin.has_delete_permission(request))


@skipUnless(connection.vendor == "postgresql", "Requires real PostgreSQL exclusion constraints and locks")
class PostgreSQLBookingTests(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.customer, self.other, self.provider, self.profile, self.offering, self.start, self.window = fixtures()
        self.bookings = []
        for customer in (self.customer, self.other):
            booking = Booking.objects.create(customer=customer, customer_name=customer.full_name, pandit=self.profile, pandit_name=self.provider.full_name, offering=self.offering, service_snapshot={"name": "Test Hawan"}, starts_at=self.start, city="Noida", pincode="201301", language="Hindi", status="quoted", expires_at=timezone.now() + timedelta(hours=1))
            quote = BookingQuote.objects.create(booking=booking, version=1, starts_at=self.start, ends_at=self.start + timedelta(hours=1), buffer_minutes=30, line_items=[{"label": "Service", "amount": "100.00"}], total="100.00", scope="Test scope", terms="Test terms", valid_until=booking.expires_at)
            self.bookings.append((booking, quote))

    def test_simultaneous_acceptance_has_exactly_one_winner(self):
        barrier = Barrier(2)
        def accept(index):
            close_old_connections()
            try:
                booking, quote = self.bookings[index]
                actor = get_user_model().objects.get(pk=booking.customer_id)
                data = {"expected_version": 1, "quote_id": quote.pk}
                barrier.wait(timeout=10)
                try:
                    run_command(actor, uuid.uuid4(), f"{booking.pk}:accept", data, lambda: change_booking(actor, booking.pk, "accept", data))
                    return 200
                except Exception as error:
                    if getattr(error, "status_code", None) == 409:
                        return 409
                    raise
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as executor:
            self.assertEqual(sorted(executor.map(accept, [0, 1])), [200, 409])
        self.assertEqual(Reservation.objects.filter(active=True).count(), 1)

    def test_database_blocks_raw_overlap_but_allows_adjacent_intervals(self):
        first, second = self.bookings
        Reservation.objects.create(booking=first[0], quote=first[1], pandit=self.profile, starts_at=self.start, ends_at=self.start + timedelta(hours=1), expires_at=first[0].expires_at)
        with self.assertRaises(IntegrityError), transaction.atomic():
            Reservation.objects.create(booking=second[0], quote=second[1], pandit=self.profile, starts_at=self.start, ends_at=self.start + timedelta(hours=1), expires_at=second[0].expires_at)
        Reservation.objects.create(booking=second[0], quote=second[1], pandit=self.profile, starts_at=self.start + timedelta(hours=1), ends_at=self.start + timedelta(hours=2), expires_at=second[0].expires_at)
        self.assertEqual(Reservation.objects.count(), 2)
