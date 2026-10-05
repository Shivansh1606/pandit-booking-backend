from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):
    dependencies = [("bookings", "0002_postgres_reservation_exclusion")]

    operations = [
        migrations.AlterField(
            model_name="booking",
            name="offering",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                to="bookings.panditoffering",
            ),
        ),
        migrations.AddField(
            model_name="booking",
            name="request_source",
            field=models.CharField(
                choices=[
                    ("reviewed_offering", "Reviewed service offering"),
                    ("direct_enquiry", "Direct availability enquiry"),
                ],
                db_index=True,
                default="reviewed_offering",
                max_length=24,
            ),
        ),
    ]
