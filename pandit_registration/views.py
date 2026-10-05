#backend/pandit_registration/views.py
from django.db import IntegrityError, transaction
from django.db.models.functions import Lower
from django.shortcuts import get_object_or_404
from rest_framework import generics, status
from rest_framework.exceptions import NotFound
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.serializers import ValidationError

from .models import PanditDocument, PanditProfile
from .visibility import public_profiles
from .documents import can_review_documents, document_response
from .serializers import PanditDocumentSerializer, PanditRegistrationSerializer, PublicPanditSerializer


class PublicPanditListView(generics.ListAPIView):
    permission_classes = [AllowAny]
    serializer_class = PublicPanditSerializer

    def get_queryset(self):
        queryset = public_profiles()
        city = self.request.query_params.get("city", "").strip()
        if city:
            queryset = queryset.filter(location__icontains=city)
        puja = self.request.query_params.get("puja", "").strip()
        language = self.request.query_params.get("language", "").strip()
        if len(city) > 120 or len(puja) > 100 or len(language) > 80:
            raise ValidationError("One or more directory filters are too long.")
        if puja:
            queryset = queryset.filter(pooja_types__icontains=puja)
        if language:
            import json
            queryset = queryset.filter(languages__icontains=json.dumps(language, ensure_ascii=False))
        sort = self.request.query_params.get("sort", "default")
        if sort == "experience":
            return queryset.order_by("-experience", "id")
        if sort == "name":
            return queryset.order_by(Lower("user__full_name"), "id")
        return queryset.order_by("-rating", "-created_at", "id")


class PublicPanditDetailView(generics.RetrieveAPIView):
    permission_classes = [AllowAny]
    serializer_class = PublicPanditSerializer
    queryset = public_profiles()


class PanditRegistrationView(generics.GenericAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = PanditRegistrationSerializer
    throttle_scope = "pandit_registration"

    @transaction.atomic
    def create(self, request, *args, **kwargs):
        existing_profile = PanditProfile.objects.filter(user=request.user).first()
        serializer = self.get_serializer(
            existing_profile,
            data=request.data,
        )
        serializer.is_valid(raise_exception=True)
        try:
            profile = serializer.save()
        except IntegrityError as exc:
            raise ValidationError(
                {"detail": "A Pandit profile already exists for this account."}
            ) from exc
        return Response(
            {
                "message": (
                    "Pandit profile updated and resubmitted for verification."
                    if existing_profile
                    else "Pandit profile submitted for verification."
                ),
                "profile": PanditRegistrationSerializer(profile).data,
            },
            status=status.HTTP_200_OK if existing_profile else status.HTTP_201_CREATED,
        )

    post = create


class MyPanditProfileView(generics.RetrieveUpdateAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = PanditRegistrationSerializer
    http_method_names = ["get", "put", "patch", "head", "options"]

    def get_object(self):
        try:
            return PanditProfile.objects.get(user=self.request.user)
        except PanditProfile.DoesNotExist as exc:
            raise NotFound("No Pandit profile exists for this account.") from exc


class MyPanditDocumentListCreateView(generics.ListCreateAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = PanditDocumentSerializer
    parser_classes = [MultiPartParser, FormParser]
    throttle_scope = "document_upload"

    def get_queryset(self):
        return PanditDocument.objects.filter(profile__user=self.request.user)

    def perform_create(self, serializer):
        try:
            profile = self.request.user.pandit_profile
        except PanditProfile.DoesNotExist as exc:
            raise NotFound("Create your Pandit profile before uploading documents.") from exc
        serializer.save(profile=profile)


class MyPanditDocumentDetailView(generics.DestroyAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = PanditDocumentSerializer

    def get_queryset(self):
        return PanditDocument.objects.filter(profile__user=self.request.user)

    @transaction.atomic
    def perform_destroy(self, instance):
        instance.delete()


class PanditDocumentDownloadView(generics.GenericAPIView):
    permission_classes = [IsAuthenticated]

    def get(self, request, pk):
        queryset = PanditDocument.objects.select_related("profile__user")
        if not can_review_documents(request.user):
            queryset = queryset.filter(profile__user=request.user)
        document = get_object_or_404(queryset, pk=pk)
        return document_response(document, request.user)
