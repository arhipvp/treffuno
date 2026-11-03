import uuid

from django.db import OperationalError
from django.http import JsonResponse
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.response import Response
from rest_framework.views import exception_handler as default_handler


class DomainError(APIException):
    def __init__(self, code, status=409, fields=None, retry_after=900):
        self.status_code = status
        self.code = code
        self.fields = fields or []
        self.retry_after = retry_after
        super().__init__(code)


def error_body(request, code, fields=None):
    return {
        "code": code,
        "message_key": code.lower(),
        "request_id": getattr(request, "request_id", str(uuid.uuid4())),
        "fields": fields or [],
    }


def exception_handler(exc, context):
    request = context["request"]
    if isinstance(exc, OperationalError):
        return Response(error_body(request, "DEPENDENCY_UNAVAILABLE"), status=503)
    if isinstance(exc, DomainError):
        response = Response(error_body(request, exc.code, exc.fields), status=exc.status_code)
        if exc.status_code == 429:
            response["Retry-After"] = str(exc.retry_after)
        return response
    if isinstance(exc, ValidationError):
        detail = exc.detail if isinstance(exc.detail, dict) else {"non_field_errors": exc.detail}
        fields = [
            {"field": key, "code": getattr(value, "code", "invalid")}
            for key, values in detail.items()
            for value in (values if isinstance(values, list) else [values])
        ]
        return Response(error_body(request, "VALIDATION_ERROR", fields), status=422)
    response = default_handler(exc, context)
    if response is not None:
        codes = {
            400: "BAD_REQUEST",
            401: "AUTHENTICATION_REQUIRED",
            403: "ACCESS_DENIED",
            404: "NOT_FOUND",
            405: "METHOD_NOT_ALLOWED",
            415: "UNSUPPORTED_MEDIA_TYPE",
            429: "RATE_LIMITED",
        }
        response.data = error_body(request, codes.get(response.status_code, "REQUEST_FAILED"))
    return response


def csrf_failure(request, reason=""):
    return JsonResponse(error_body(request, "CSRF_FAILED"), status=403)
