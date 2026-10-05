from unittest.mock import patch

from django.contrib import admin
from django.contrib.auth.models import Permission
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.forms.models import model_to_dict
from django.test import RequestFactory
from django.urls import reverse
from rest_framework.test import APITestCase

from user_accounts.models import User
from .admin import mark_documents_rejected
from .models import DocumentAccessLog, PanditDocument, PanditProfile
from .serializers import PanditDocumentSerializer


class DocumentSecurityTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user(phone="+919800000011", full_name="Synthetic Pandit", password="Synthetic!2948")
        self.other = User.objects.create_user(phone="+919800000012", full_name="Synthetic Customer")
        self.staff = User.objects.create_user(phone="+919800000013", full_name="Synthetic Staff", is_staff=True)
        self.admin_user = User.objects.create_user(phone="+919800000014", full_name="Synthetic Admin", is_staff=True, is_superuser=True)
        self.profile = PanditProfile.objects.create(user=self.owner, experience=5, description="Synthetic test only", availability=["Monday"], languages=["Hindi"], pooja_types=["Hawan"], location="Synthetic City", contact_phone=self.owner.phone)
        self.document = PanditDocument.objects.create(
            profile=self.profile, document_type="identity", identity_proof_kind="masked_aadhaar",
            file=SimpleUploadedFile("synthetic.pdf", b"%PDF-1.4 synthetic", content_type="application/pdf"),
            original_name="synthetic.pdf", file_size=18, content_type="application/pdf", sha256="0" * 64,
        )

    def download_url(self):
        return reverse("pandits:document-download", kwargs={"pk": self.document.pk})

    def approve(self):
        self.document.verification_status = "verified"
        self.document.save()
        self.profile.verification_status = "verified"
        self.profile.save()

    def test_owner_download_is_private_and_audited(self):
        self.client.force_authenticate(self.owner)
        response = self.client.get(self.download_url())
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertEqual(DocumentAccessLog.objects.get().actor, self.owner)
        self.assertTrue(b"".join(response.streaming_content).startswith(b"%PDF-"))

    def test_other_customer_and_unprivileged_staff_cannot_download(self):
        for user in [self.other, self.staff]:
            with self.subTest(user=user.pk):
                self.client.force_authenticate(user)
                self.assertEqual(self.client.get(self.download_url()).status_code, 404)
        self.assertFalse(DocumentAccessLog.objects.exists())

    def test_explicit_private_document_permission_is_required(self):
        self.staff.user_permissions.add(Permission.objects.get(codename="download_panditdocument"))
        self.client.force_authenticate(self.staff)
        response = self.client.get(self.download_url())
        self.assertEqual(response.status_code, 200)
        self.assertTrue(b"".join(response.streaming_content).startswith(b"%PDF-"))

    def test_admin_download_route_also_enforces_explicit_permission(self):
        self.client.force_login(self.staff)
        response = self.client.get(reverse("admin:pandit-document-download", args=[self.document.pk]))
        self.assertEqual(response.status_code, 403)

    def test_documents_cannot_be_listed_or_deleted_by_another_customer(self):
        self.client.force_authenticate(self.other)
        response = self.client.get(reverse("pandits:document-list"))
        self.assertEqual(response.data["count"], 0)
        response = self.client.delete(reverse("pandits:document-detail", kwargs={"pk": self.document.pk}))
        self.assertEqual(response.status_code, 404)
        self.assertTrue(PanditDocument.objects.filter(pk=self.document.pk).exists())

    def test_profile_save_rejects_verification_without_verified_identity(self):
        self.profile.verification_status = "verified"
        with self.assertRaises(ValidationError):
            self.profile.save()
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "pending")

    def test_admin_form_rejects_unverified_identity(self):
        request = RequestFactory().get("/admin/")
        request.user = self.admin_user
        form_type = admin.site._registry[PanditProfile].get_form(request, obj=self.profile)
        data = model_to_dict(self.profile)
        data["verification_status"] = "verified"
        form = form_type(data=data, instance=self.profile)
        self.assertFalse(form.is_valid())
        self.assertIn("verification_status", form.errors)

    def test_non_reviewer_cannot_edit_verification_fields(self):
        self.staff.user_permissions.add(Permission.objects.get(codename="change_panditprofile"))
        request = RequestFactory().get("/admin/")
        request.user = self.staff
        model_admin = admin.site._registry[PanditProfile]
        self.assertIn("verification_status", model_admin.get_readonly_fields(request, self.profile))
        self.assertNotIn("mark_verified", model_admin.get_actions(request))

    def test_rejected_identity_removes_profile_from_public_listing(self):
        self.approve()
        self.document.verification_status = "rejected"
        self.document.save()
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "pending")
        self.assertEqual(self.client.get(reverse("pandits:list")).data["count"], 0)

    def test_account_name_change_requires_pandit_re_review(self):
        self.approve()
        self.client.force_authenticate(self.owner)
        response = self.client.patch(reverse("accounts:me"), {"full_name": "Changed Synthetic Name"}, format="json")
        self.assertEqual(response.status_code, 200)
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "pending")

    def test_pandit_cannot_switch_to_an_unverified_contact_number(self):
        self.client.force_authenticate(self.owner)
        response = self.client.patch(reverse("pandits:me"), {"contact_phone": self.other.phone}, format="json")
        self.assertEqual(response.status_code, 400)

    def test_admin_bulk_document_rejection_also_resets_profile(self):
        self.approve()
        request = RequestFactory().post("/admin/")
        request.user = self.admin_user
        mark_documents_rejected(admin.site._registry[PanditDocument], request, PanditDocument.objects.filter(pk=self.document.pk))
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "pending")

    def test_legacy_verified_profile_without_valid_evidence_is_not_public(self):
        # Emulate pre-upgrade inconsistent data without rewriting customer data.
        PanditProfile.objects.filter(pk=self.profile.pk).update(verification_status="verified")
        self.assertEqual(self.client.get(reverse("pandits:list")).data["count"], 0)

    def test_delete_resets_review_and_removes_file_only_after_commit(self):
        self.approve()
        storage, name = self.document.file.storage, self.document.file.name
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            self.document.delete()
            self.assertTrue(storage.exists(name))
        self.assertEqual(len(callbacks), 1)
        self.assertFalse(storage.exists(name))
        self.profile.refresh_from_db()
        self.assertEqual(self.profile.verification_status, "pending")

    def test_failed_identity_replacement_preserves_original_file(self):
        storage, name = self.document.file.storage, self.document.file.name
        serializer = PanditDocumentSerializer(data={
            "document_type": "identity", "identity_proof_kind": "masked_aadhaar",
            "file": SimpleUploadedFile("replacement.pdf", b"%PDF-1.4 replacement", content_type="application/pdf"),
        })
        self.assertTrue(serializer.is_valid(), serializer.errors)
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with patch("pandit_registration.serializers.PanditDocument.objects.create", side_effect=RuntimeError("synthetic failure")):
                with self.assertRaises(RuntimeError):
                    serializer.save(profile=self.profile)
        self.assertEqual(callbacks, [])
        self.assertTrue(storage.exists(name))
        self.assertTrue(PanditDocument.objects.filter(pk=self.document.pk).exists())
