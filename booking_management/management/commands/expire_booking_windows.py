from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone
from booking_management.models import Booking
from booking_management.services import expire_locked_provider
from pandit_registration.models import PanditProfile


class Command(BaseCommand):
    help = "Reconcile expired requests, quotes and holds. Dry-run unless --apply is supplied."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        due = Booking.objects.filter(status__in=["requested", "quoted", "held"], expires_at__lte=timezone.now())
        self.stdout.write(f"Expired open records: {due.count()}")
        if not options["apply"]:
            self.stdout.write("Preview only. Use --apply to release holds and append expiry events.")
            return
        for profile_id in due.order_by().values_list("pandit_id", flat=True).distinct().iterator():
            with transaction.atomic():
                profile = PanditProfile.objects.select_for_update().get(pk=profile_id)
                expire_locked_provider(profile)
        self.stdout.write(self.style.SUCCESS("Expiry reconciliation complete. No history was deleted."))
