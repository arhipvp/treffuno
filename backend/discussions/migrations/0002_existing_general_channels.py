from django.db import migrations


def backfill(apps, schema_editor):
    Event = apps.get_model("events", "Event")
    Channel = apps.get_model("discussions", "Channel")
    State = apps.get_model("discussions", "DiscussionState")
    ids = list(Event.objects.values_list("pk", flat=True))
    Channel.objects.bulk_create(
        [Channel(event_id=identifier, kind="general", title="General") for identifier in ids], batch_size=500
    )
    State.objects.bulk_create([State(event_id=identifier) for identifier in ids], batch_size=500)


class Migration(migrations.Migration):
    dependencies = [("discussions", "0001_initial")]
    operations = [migrations.RunPython(backfill, migrations.RunPython.noop)]
