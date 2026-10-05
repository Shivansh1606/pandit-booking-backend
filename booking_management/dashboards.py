from django.db.models import Count, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from pandit_registration.models import PanditProfile
from pandit_registration.visibility import listing_status
from .models import AvailabilityWindow, Booking, PanditOffering
from .serializers import BookingSummarySerializer
from .services import available_offerings


def booking_summary(queryset, request, mode):
    now = timezone.now()
    live = Q(status__in=["requested", "quoted", "held"], expires_at__gt=now)
    counts = queryset.aggregate(
        total=Count("id"), open=Count("id", filter=live),
        requested=Count("id", filter=Q(status="requested", expires_at__gt=now)),
        quoted=Count("id", filter=Q(status="quoted", expires_at__gt=now)),
        held=Count("id", filter=Q(status="held", expires_at__gt=now)),
        closed=Count("id", filter=~live),
    )
    recent = queryset.order_by("-created_at", "id")[:5]
    attention_status = "quoted" if mode == "customer" else "requested"
    attention = queryset.filter(status=attention_status, expires_at__gt=now).order_by("expires_at", "id")[:5]
    def serialize(records):
        return BookingSummarySerializer(records, many=True, context={"request": request}).data
    return {"counts": counts, "recent": serialize(recent), "attention": serialize(attention)}


class CustomerDashboard(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response({
            "mode": "customer", "server_time": timezone.now(),
            **booking_summary(Booking.objects.filter(customer=request.user), request, "customer"),
        })


class PanditDashboard(APIView):
    permission_classes = [IsAuthenticated]

    def get(self, request):
        profile = get_object_or_404(PanditProfile.objects.select_related("user"), user=request.user)
        now = timezone.now()
        visibility = listing_status(profile)
        active_offerings = available_offerings().filter(pandit=profile).count()
        configured_offerings = PanditOffering.objects.filter(pandit=profile).count()
        working_windows = AvailabilityWindow.objects.filter(pandit=profile, is_blocked=False, ends_at__gt=now).count()
        return Response({
            "mode": "pandit", "server_time": now,
            "profile": {"id": profile.pk, "location": profile.location, "review_note": profile.review_note, "reviewed_at": profile.reviewed_at, **visibility},
            "setup": {"configured_offerings": configured_offerings, "active_offerings": active_offerings, "working_windows": working_windows},
            **booking_summary(Booking.objects.filter(pandit=profile), request, "pandit"),
        })
