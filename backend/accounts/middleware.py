import uuid
from datetime import timedelta

from django.contrib.auth import logout
from django.db import OperationalError
from django.http import JsonResponse
from django.utils import timezone

from .http import error_body


class RequestIdMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.request_id = str(uuid.uuid4())
        response = self.get_response(request)
        response["X-Request-Id"] = request.request_id
        response["Cache-Control"] = "private, no-store"
        response["Referrer-Policy"] = "no-referrer"
        return response


class SessionLifetimeMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        try:
            return self.check_session(request)
        except OperationalError:
            return JsonResponse(error_body(request, "DEPENDENCY_UNAVAILABLE"), status=503)

    def check_session(self, request):
        if request.user.is_authenticated:
            from .models import LoginSession

            now = timezone.now()
            item = LoginSession.objects.filter(
                account=request.user, session_key=request.session.session_key
            ).first()
            if (
                not item
                or item.revoked_at
                or item.expires_at <= now
                or item.last_seen_at < now - timedelta(days=14)
            ):
                logout(request)
            else:
                request.login_session = item
                if item.last_seen_at < now - timedelta(minutes=1):
                    LoginSession.objects.filter(pk=item.pk).update(last_seen_at=now)
        return self.get_response(request)
