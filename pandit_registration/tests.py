#backend/pandit_registration/tests.py
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse
from rest_framework import status
from rest_framework.test import APITestCase
from rest_framework_simplejwt.tokens import RefreshToken

from .models import PanditDocument, PanditProfile


User = get_user_model()


class PanditApiTests(APITestCase):
    profile_payload = {
        "experience": 12,
        "description": "Experienced in Vedic rituals and complete family puja guidance for traditional ceremonies.",
        "availability": ["Monday", "Thursday", "Sunday"],
        "languages": ["Hindi", "Sanskrit"],
        "pooja_types": ["Griha Pravesh", "Hawan"],
        "location": "Ghaziabad",
        "contact_email": "pandit@example.com",
        "contact_phone": "+919876543210",
        "profile_image_url": "",
    }

    @classmethod
    def setUpClass(cls):
        cls._media_directory = tempfile.TemporaryDirectory()
        cls._media_override = override_settings(MEDIA_ROOT=cls._media_directory.name)
        cls._media_override.enable()
        super().setUpClass()

    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        cls._media_override.disable()
        cls._media_directory.cleanup()

    def setUp(self):
        self.user = User.objects.create_user(
            phone="+919876543210",
            email="pandit@example.com",
            full_name="Pandit Test Sharma",
            password="StrongPass!284",
        )

    def authenticate(self):
        access = str(RefreshToken.for_user(self.user).access_token)
        self.client.credentials(HTTP_AUTHORIZATION=f"Bearer {access}")

    def test_registration_requires_authentication(self):
        response = self.client.post(
            reverse("pandits:register"), self.profile_payload, format="json"
        )
        self.assertEqual(response.status_code, status.HTTP_401_UNAUTHORIZED)

    def test_authenticated_user_can_submit_pandit_profile(self):
        self.authenticate()

        response = self.client.post(
            reverse("pandits:register"), self.profile_payload, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        profile = PanditProfile.objects.get(user=self.user)
        self.assertEqual(profile.verification_status, PanditProfile.VerificationStatus.PENDING)
        self.user.refresh_from_db()
        self.assertEqual(self.user.role, User.Role.PANDIT)

    def test_pending_profile_is_not_public(self):
        PanditProfile.objects.create(user=self.user, **self.profile_payload)

        response = self.client.get(reverse("pandits:list"))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["count"], 0)

    def test_existing_profile_is_updated_without_creating_a_duplicate(self):
        self.authenticate()
        self.client.post(reverse("pandits:register"), self.profile_payload, format="json")

        response = self.client.post(
            reverse("pandits:register"), self.profile_payload, format="json"
        )

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(PanditProfile.objects.filter(user=self.user).count(), 1)
        self.assertEqual(response.data["profile"]["verification_status"], "pending")

    def test_verified_profile_is_public(self):
        profile = PanditProfile.objects.create(
            user=self.user,
            **self.profile_payload,
        )
        PanditDocument.objects.create(
            profile=profile, document_type="identity", identity_proof_kind="masked_aadhaar",
            file="synthetic.pdf", original_name="synthetic.pdf", content_type="application/pdf",
            file_size=20, sha256="0" * 64, verification_status="verified",
        )
        profile.verification_status = PanditProfile.VerificationStatus.VERIFIED
        profile.save()

        response = self.client.get(reverse("pandits:detail", kwargs={"pk": profile.pk}))

        self.assertEqual(response.status_code, status.HTTP_200_OK)
        self.assertEqual(response.data["name"], "Pandit Test Sharma")

    def test_pandit_can_upload_private_identity_document(self):
        self.authenticate()
        self.client.post(reverse("pandits:register"), self.profile_payload, format="json")
        document = SimpleUploadedFile(
            "masked-aadhaar.pdf",
            b"%PDF-1.4\n% private test document",
            content_type="application/pdf",
        )
        response = self.client.post(
            reverse("pandits:document-list"),
            {
                "document_type": "identity",
                "identity_proof_kind": "masked_aadhaar",
                "file": document,
            },
            format="multipart",
        )
        self.assertEqual(response.status_code, status.HTTP_201_CREATED)
        self.assertEqual(PanditDocument.objects.get().verification_status, "pending")
        self.assertNotIn("file", response.data)

    def test_document_rejects_mismatched_file_content(self):
        self.authenticate()
        self.client.post(reverse("pandits:register"), self.profile_payload, format="json")
        fake_pdf = SimpleUploadedFile("identity.pdf", b"not-a-pdf", content_type="application/pdf")
        response = self.client.post(
            reverse("pandits:document-list"),
            {"document_type": "identity", "identity_proof_kind": "masked_aadhaar", "file": fake_pdf},
            format="multipart",
        )
        self.assertEqual(response.status_code, status.HTTP_400_BAD_REQUEST)
