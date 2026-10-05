from django.apps import AppConfig


class BookingManagementConfig(AppConfig):
    name = "booking_management"
    label = "bookings"
    verbose_name = "Services and booking requests"
    default_auto_field = "django.db.models.BigAutoField"
