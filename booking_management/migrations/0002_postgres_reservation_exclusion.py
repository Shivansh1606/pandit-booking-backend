from django.db import migrations


def add_exclusion(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        # Provision this extension with the migration role, never the web role.
        schema_editor.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
        schema_editor.execute("""
            ALTER TABLE bookings_reservation
            ADD CONSTRAINT booking_no_overlapping_active_reservations
            EXCLUDE USING gist (
                pandit_id WITH =,
                tstzrange(starts_at, ends_at, '[)') WITH &&
            ) WHERE (active)
        """)


def remove_exclusion(apps, schema_editor):
    if schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("ALTER TABLE bookings_reservation DROP CONSTRAINT booking_no_overlapping_active_reservations")
        # btree_gist may be shared by other applications; never drop it here.


class Migration(migrations.Migration):
    dependencies = [("bookings", "0001_initial")]
    operations = [migrations.RunPython(add_exclusion, remove_exclusion)]
