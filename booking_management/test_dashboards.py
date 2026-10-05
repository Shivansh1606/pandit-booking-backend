"""Private summaries and public visibility must agree without auto-approving anyone."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from pandit_registration.models import PanditDocument, PanditProfile
from pandit_registration.visibility import listing_status
from user_accounts.serializers import UserSerializer
from .models import Booking
from .tests import fixtures


class DashboardTests(TestCase):
    def setUp(self):
        cache.clear()
        self.customer, self.other, self.provider, self.profile, self.offering, self.start, self.window = fixtures()
        self.client = APIClient()

    def booking(self, customer=None, status="requested", expired=False, **changes):
        customer = customer or self.customer
        return Booking.objects.create(
            customer=customer, pandit=self.profile, offering=self.offering,
            customer_name=customer.full_name, pandit_name=self.provider.full_name,
            service_snapshot={"name": "Synthetic Hawan", "duration_minutes": 60},
            starts_at=self.start, city="Noida", pincode="201301", language="Hindi",
            preparation_notes="Private detail excluded from dashboard summaries.",
            status=status, expires_at=timezone.now() + timedelta(hours=-1 if expired else 3),
            **changes,
        )

    def test_dashboards_require_authentication_and_are_not_cacheable(self):
        for role in ["customer", "pandit"]:
            response = self.client.get(f"/api/v1/dashboards/{role}/")
            self.assertEqual(response.status_code, 401)
            self.assertIn("no-store", response["Cache-Control"])

    def test_customer_counts_are_scoped_and_not_limited_to_preview_page(self):
        for _ in range(7):
            self.booking()
        self.booking(customer=self.other)
        self.client.force_authenticate(self.customer)
        response = self.client.get("/api/v1/dashboards/customer/?customer=another-account")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["counts"]["total"], 7)
        self.assertEqual(response.data["counts"]["open"], 7)
        self.assertEqual(len(response.data["recent"]), 5)
        self.assertEqual(response.data["attention"], [])
        for row in response.data["recent"]:
            self.assertEqual(row["customer_name"], self.customer.full_name)
            for private_field in ["preparation_notes", "quotes", "events", "documents", "phone"]:
                self.assertNotIn(private_field, row)
        self.assertIn("no-store", response["Cache-Control"])

    def test_expired_records_are_closed_without_dashboard_writing_them(self):
        requested = self.booking()
        quoted = self.booking(status="quoted")
        self.booking(status="held")
        expired = self.booking(status="quoted", expired=True)
        self.booking(status="cancelled")
        self.client.force_authenticate(self.customer)
        data = self.client.get("/api/v1/dashboards/customer/").data
        self.assertEqual(data["counts"], {"total": 5, "open": 3, "requested": 1, "quoted": 1, "held": 1, "closed": 2})
        self.assertEqual([row["id"] for row in data["attention"]], [str(quoted.pk)])
        self.assertEqual(next(row["status"] for row in data["recent"] if row["id"] == str(expired.pk)), "expired")
        expired.refresh_from_db()
        self.assertEqual(expired.status, "quoted")
        self.client.force_authenticate(self.provider)
        data = self.client.get("/api/v1/dashboards/pandit/").data
        self.assertEqual([row["id"] for row in data["attention"]], [str(requested.pk)])

    def test_provider_can_use_customer_space_but_only_sees_own_customer_requests(self):
        self.booking()
        self.client.force_authenticate(self.provider)
        data = self.client.get("/api/v1/dashboards/customer/").data
        self.assertEqual(data["counts"]["total"], 0)
        self.assertEqual(data["recent"], [])
        self.assertNotIn("profile", data)

    def test_customer_and_staff_cannot_inspect_another_pandit_dashboard(self):
        self.other.is_staff = True
        self.other.save()
        for account in [self.customer, self.other]:
            self.client.force_authenticate(account)
            self.assertEqual(self.client.get(f"/api/v1/dashboards/pandit/?pandit={self.profile.pk}").status_code, 404)
        second_profile = PanditProfile.objects.create(user=self.other, experience=2, location="Delhi", description="Synthetic second provider")
        self.booking()
        self.client.force_authenticate(self.other)
        data = self.client.get(f"/api/v1/dashboards/pandit/?pandit={self.profile.pk}").data
        self.assertEqual(data["profile"]["id"], second_profile.pk)
        self.assertEqual(data["counts"]["total"], 0)
        self.assertEqual(data["recent"], [])

    def test_identity_approval_alone_does_not_publish_pending_profile(self):
        self.profile.verification_status = "pending"
        self.profile.save()
        self.client.force_authenticate(self.provider)
        data = self.client.get("/api/v1/dashboards/pandit/").data
        self.assertFalse(data["profile"]["is_public"])
        self.assertTrue(data["profile"]["identity_verified"])
        self.assertEqual([reason["code"] for reason in data["profile"]["reasons"]], ["profile_pending"])
        self.assertNotIn("documents", data["profile"])
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "pending")
        self.assertEqual(self.client.get("/api/v1/pandits/").data["count"], 0)
        self.assertEqual(self.client.get(f"/api/v1/pandits/{self.profile.pk}/").status_code, 404)

    def test_verified_profile_is_public_even_without_active_offerings(self):
        self.offering.is_active = False
        self.offering.save()
        self.client.force_authenticate(self.provider)
        data = self.client.get("/api/v1/dashboards/pandit/").data
        self.assertTrue(data["profile"]["is_public"])
        self.assertEqual(data["setup"], {"configured_offerings": 1, "active_offerings": 0, "working_windows": 1})
        self.client.force_authenticate(None)
        self.assertEqual(self.client.get("/api/v1/pandits/?city=Noida&puja=Hawan&language=Hindi").data["count"], 1)
        self.assertEqual(self.client.get(f"/api/v1/pandits/{self.profile.pk}/").status_code, 200)
        self.assertEqual(self.client.get("/api/v1/offerings/").data["count"], 0)

    def test_visibility_diagnostics_match_each_public_exclusion(self):
        cases = [
            (PanditProfile.objects.filter(pk=self.profile.pk), {"is_active": False}, "listing_inactive"),
            (get_user_model().objects.filter(pk=self.provider.pk), {"is_active": False}, "account_inactive"),
            (PanditDocument.objects.filter(profile=self.profile), {"verification_status": "pending"}, "identity_pending"),
            (PanditProfile.objects.filter(pk=self.profile.pk), {"verification_status": "rejected"}, "profile_changes_required"),
        ]
        for queryset, fields, expected_reason in cases:
            with self.subTest(reason=expected_reason):
                original = {key: queryset.values_list(key, flat=True).first() for key in fields}
                queryset.update(**fields)
                profile = PanditProfile.objects.select_related("user").get(pk=self.profile.pk)
                state = listing_status(profile)
                self.assertFalse(state["is_public"])
                self.assertIn(expected_reason, [reason["code"] for reason in state["reasons"]])
                self.assertEqual(self.client.get("/api/v1/pandits/").data["count"], 0)
                self.assertEqual(self.client.get(f"/api/v1/pandits/{self.profile.pk}/").status_code, 404)
                queryset.update(**original)

    def test_account_payload_selects_dashboard_from_profile_not_legacy_role(self):
        self.assertEqual(UserSerializer(self.customer).data["dashboard_path"], "/customer/dashboard")
        self.profile.verification_status = "pending"
        self.profile.save()
        provider = get_user_model().objects.get(pk=self.provider.pk)
        self.assertEqual(UserSerializer(provider).data["dashboard_path"], "/pandit/dashboard")

    def test_owner_listing_activation_is_read_only(self):
        self.client.force_authenticate(self.provider)
        response = self.client.patch("/api/v1/pandits/me/", {"is_active": False}, format="json")
        self.assertEqual(response.status_code, 200)
        self.profile.refresh_from_db()
        self.assertTrue(self.profile.is_active)
        self.assertTrue(response.data["is_active"])
