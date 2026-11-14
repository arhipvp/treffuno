from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("events", "0002_membership_discussion_baseline"),
        ("notifications", "0003_preferences_calendar_sync_pending"),
    ]

    operations = [
        migrations.AddField(
            model_name="delivery",
            name="guest_receipt",
            field=models.ForeignKey(null=True, on_delete=models.SET_NULL, to="events.invitationtoken"),
        ),
    ]
