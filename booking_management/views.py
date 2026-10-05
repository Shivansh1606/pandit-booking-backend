import re
from datetime import timedelta

from django.db import transaction
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from rest_framework import generics
from rest_framework.exceptions import NotFound, ValidationError
from rest_framework.parsers import JSONParser
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from pandit_registration.models import PanditProfile
from user_accounts.throttles import consume_limit
from .models import AvailabilityWindow, Booking, PujaService, Reservation
from .serializers import AcceptSerializer, BookingSerializer, BookingSummarySerializer, OfferingSerializer, QuoteInputSerializer, ReasonSerializer, RequestSerializer, ServiceSerializer, WindowSerializer
from .services import Conflict, available_offerings, change_booking, create_request, expire_locked_provider, run_command, scoped_bookings


class ServiceList(generics.ListAPIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    serializer_class = ServiceSerializer
    queryset = PujaService.objects.filter(is_published=True)


class ServiceDetail(generics.RetrieveAPIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    serializer_class = ServiceSerializer
    lookup_field = "slug"
    queryset = PujaService.objects.filter(is_published=True)


class OfferingList(generics.ListAPIView):
    permission_classes = [AllowAny]
    authentication_classes = []
    serializer_class = OfferingSerializer

    def get_queryset(self):
        qs = available_offerings()
        for key, field in [("pandit", "pandit_id"), ("service", "service__slug"), ("city", "city__iexact")]:
            value = self.request.query_params.get(key, "").strip()
            if value:
                if len(value) > 120:
                    raise ValidationError({key: "Filter is too long."})
                if key == "pandit":
                    from rest_framework.serializers import UUIDField
                    value = UUIDField().run_validation(value)
                qs = qs.filter(**{field: value})
        pincode = self.request.query_params.get("pincode", "").strip()
        if pincode:
            if not re.fullmatch(r"[1-9][0-9]{5}", pincode):
                raise ValidationError({"pincode": "Enter a valid six-digit pincode."})
            # Match the entire JSON string token, not a substring of another pincode.
            qs = qs.filter(pincodes__icontains=f'"{pincode}"')
        return qs


class PublicAvailability(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def get(self, request, pandit_id):
        if not available_offerings().filter(pandit_id=pandit_id).exists():
            raise NotFound("This Pandit has no active service offerings.")
        now = timezone.now()
        windows = AvailabilityWindow.objects.filter(pandit_id=pandit_id, ends_at__gt=now, starts_at__lt=now + timedelta(days=90))[:200]
        holds = Reservation.objects.filter(pandit_id=pandit_id, active=True, expires_at__gt=now).values("starts_at", "ends_at")[:200]
        return Response({"server_time": now, "timezone": "Asia/Kolkata", "windows": WindowSerializer(windows, many=True).data, "busy": list(holds), "notice": "Working windows are informational. Only quote acceptance reserves capacity. Results cover the next 90 days, up to 200 windows."})


class PrivateAPIView(APIView):
    permission_classes = [IsAuthenticated]
    parser_classes = [JSONParser]

    def budget(self, request):
        consume_limit("booking:write", str(request.user.pk), 60, 3600)


class MySchedule(PrivateAPIView):
    def get(self, request):
        profile = get_object_or_404(PanditProfile, user=request.user)
        windows = AvailabilityWindow.objects.filter(pandit=profile, ends_at__gt=timezone.now())[:200]
        offerings = profile.offerings.select_related("service", "pandit__user").all()
        return Response({"windows": WindowSerializer(windows, many=True).data, "offerings": OfferingSerializer(offerings, many=True).data})

    def post(self, request):
        self.budget(request)
        serializer = WindowSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            profile = get_object_or_404(PanditProfile.objects.select_for_update(), user=request.user)
            expire_locked_provider(profile)
            data = serializer.validated_data
            data.setdefault("is_blocked", False)
            if AvailabilityWindow.objects.filter(pandit=profile, ends_at__gt=timezone.now()).count() >= 200:
                raise Conflict("You already have 200 future windows. Remove obsolete ones first.")
            if data.get("is_blocked") and Reservation.objects.filter(pandit=profile, active=True, starts_at__lt=data["ends_at"], ends_at__gt=data["starts_at"]).exists():
                raise Conflict("An accepted hold overlaps this block. Resolve it before changing your schedule.")
            window, created = AvailabilityWindow.objects.get_or_create(pandit=profile, **data)
        return Response(WindowSerializer(window).data, status=201 if created else 200)


class DeleteWindow(PrivateAPIView):
    def delete(self, request, window_id):
        self.budget(request)
        with transaction.atomic():
            profile = get_object_or_404(PanditProfile.objects.select_for_update(), user=request.user)
            expire_locked_provider(profile)
            window = get_object_or_404(AvailabilityWindow, pk=window_id, pandit=profile)
            if not window.is_blocked and Reservation.objects.filter(pandit=profile, active=True, starts_at__lt=window.ends_at, ends_at__gt=window.starts_at).exists():
                raise Conflict("This working window overlaps an accepted hold and cannot be removed yet.")
            window.delete()
        return Response(status=204)


class BookingList(generics.ListAPIView, PrivateAPIView):
    serializer_class = BookingSummarySerializer

    def get_queryset(self):
        qs = scoped_bookings(self.request.user).prefetch_related(None)
        role = self.request.query_params.get("role", "customer")
        if role == "customer":
            return qs.filter(customer=self.request.user)
        if role == "pandit":
            return qs.filter(pandit__user=self.request.user)
        raise ValidationError({"role": "Choose customer or pandit."})

    def post(self, request):
        self.budget(request)
        serializer = RequestSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        booking, replay = run_command(request.user, request.headers.get("Idempotency-Key"), "create", serializer.validated_data, lambda: create_request(request.user, serializer.validated_data))
        response = Response(BookingSerializer(booking, context={"request": request}).data, status=200 if replay else 201)
        response["Location"] = reverse("booking-detail", kwargs={"pk": booking.pk})
        return response


class BookingDetail(generics.RetrieveAPIView):
    permission_classes = [IsAuthenticated]
    serializer_class = BookingSerializer

    def get_queryset(self):
        return scoped_bookings(self.request.user)


class BookingAction(PrivateAPIView):
    def post(self, request, pk, command):
        self.budget(request)
        serializer_class = {"quote": QuoteInputSerializer, "accept": AcceptSerializer, "cancel": ReasonSerializer, "decline": ReasonSerializer}[command]
        serializer = serializer_class(data=request.data)
        serializer.is_valid(raise_exception=True)
        booking, _replay = run_command(request.user, request.headers.get("Idempotency-Key"), f"{pk}:{command}", serializer.validated_data, lambda: change_booking(request.user, pk, command, serializer.validated_data))
        return Response(BookingSerializer(booking, context={"request": request}).data)
