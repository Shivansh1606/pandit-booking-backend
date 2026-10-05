#backend/pandit_registration/migrations/0001_initial.py
import django.core.validators
import django.db.models.deletion
import uuid
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="PanditProfile",
            fields=[
                ("id", models.UUIDField(default=uuid.uuid4, editable=False, primary_key=True, serialize=False)),
                ("experience", models.PositiveSmallIntegerField(validators=[django.core.validators.MinValueValidator(0), django.core.validators.MaxValueValidator(70)])),
                ("description", models.TextField(max_length=600)),
                ("availability", models.JSONField(default=list)),
                ("languages", models.JSONField(default=list)),
                ("pooja_types", models.JSONField(default=list)),
                ("location", models.CharField(db_index=True, max_length=120)),
                ("contact_email", models.EmailField(max_length=254)),
                ("contact_phone", models.CharField(max_length=20)),
                ("profile_image_url", models.URLField(blank=True)),
                ("verification_status", models.CharField(choices=[("pending", "Pending review"), ("verified", "Verified"), ("rejected", "Rejected")], db_index=True, default="pending", max_length=20)),
                ("is_active", models.BooleanField(default=True)),
                ("rating", models.DecimalField(decimal_places=1, default=0, max_digits=2, validators=[django.core.validators.MinValueValidator(0), django.core.validators.MaxValueValidator(5)])),
                ("review_count", models.PositiveIntegerField(default=0)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("user", models.OneToOneField(on_delete=django.db.models.deletion.CASCADE, related_name="pandit_profile", to=settings.AUTH_USER_MODEL)),
            ],
            options={"ordering": ["-rating", "-created_at"]},
        ),
        migrations.AddIndex(
            model_name="panditprofile",
            index=models.Index(fields=["verification_status", "is_active"], name="pandits_pan_verific_7f9bc8_idx"),
        ),
        migrations.AddIndex(
            model_name="panditprofile",
            index=models.Index(fields=["location", "verification_status"], name="pandits_pan_locatio_78e17d_idx"),
        ),
        migrations.AddConstraint(
            model_name="panditprofile",
            constraint=models.CheckConstraint(condition=models.Q(("rating__gte", 0), ("rating__lte", 5)), name="pandit_rating_between_zero_and_five"),
        ),
        migrations.AddConstraint(
            model_name="panditprofile",
            constraint=models.CheckConstraint(condition=models.Q(("experience__gte", 0), ("experience__lte", 70)), name="pandit_experience_between_zero_and_seventy"),
        ),
    ]
