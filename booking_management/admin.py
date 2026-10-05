from django.contrib import admin
from .models import AvailabilityWindow, Booking, BookingEvent, BookingQuote, IdempotencyRecord, PanditOffering, PujaService, Reservation


@admin.register(PujaService)
class ServiceAdmin(admin.ModelAdmin):
    list_display = ["name", "is_published", "duration_minutes"]
    list_filter = ["is_published"]
    search_fields = ["name", "slug"]
    prepopulated_fields = {"slug": ("name",)}


@admin.register(PanditOffering)
class OfferingAdmin(admin.ModelAdmin):
    list_display = ["service", "pandit", "city", "is_active"]
    list_filter = ["is_active", "city"]
    search_fields = ["pandit__user__full_name", "service__name"]
    autocomplete_fields = ["service"]


class ReadOnlyAdmin(admin.ModelAdmin):
    actions = None

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Booking)
class BookingAdmin(ReadOnlyAdmin):
    list_display = ["id", "customer_name", "pandit_name", "starts_at", "status", "expires_at"]
    list_filter = ["status", "city"]
    search_fields = ["=id", "customer_name", "pandit_name"]


for model in (AvailabilityWindow, BookingQuote, BookingEvent, Reservation, IdempotencyRecord):
    admin.site.register(model, ReadOnlyAdmin)
