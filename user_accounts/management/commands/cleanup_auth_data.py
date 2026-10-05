from datetime import timedelta

from django.core.management.base import BaseCommand
from django.utils import timezone

from user_accounts.models import AuthRateLimit, MobileOtpChallenge


class Command(BaseCommand):
    help = "Preview expired auth data cleanup; --apply removes only OTPs expired >7 days and rate buckets expired >1 day."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")

    def handle(self, *args, **options):
        now = timezone.now()
        challenges = MobileOtpChallenge.objects.filter(expires_at__lt=now - timedelta(days=7))
        buckets = AuthRateLimit.objects.filter(expires_at__lt=now - timedelta(days=1))
        self.stdout.write(f"Expired OTP challenges: {challenges.count()}; expired rate buckets: {buckets.count()}")
        if options["apply"]:
            challenges.delete()
            buckets.delete()
            self.stdout.write("Expired authentication records removed; accounts and documents were not modified.")
        else:
            self.stdout.write("Dry run only. Add --apply to remove these expired authentication records.")
