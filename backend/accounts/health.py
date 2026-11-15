from django.db import connection
from django.http import JsonResponse

from .services import connection as valkey


def live(request):
    return JsonResponse({"status": "ok"})


def ready(request):
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM accounts_account LIMIT 1")
            cursor.execute("SELECT 1 FROM events_event LIMIT 1")
            cursor.execute("SELECT 1 FROM discussions_channel LIMIT 1")
            cursor.execute("SELECT 1 FROM finances_financestate LIMIT 1")
            cursor.execute("SELECT 1 FROM materials_attachment LIMIT 1")
            cursor.execute("SELECT 1 FROM notifications_notice LIMIT 1")
            cursor.execute("SELECT 1 FROM data_rights_exportjob LIMIT 1")
            cursor.execute("SELECT 1 FROM measurement_delivery LIMIT 1")
            cursor.execute("SELECT 1 FROM realtime_realtimeoutbox LIMIT 1")
        valkey().ping()
    except Exception:
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ok"})
