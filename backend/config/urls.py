from django.http import JsonResponse
from django.urls import include, path
from drf_spectacular.views import SpectacularAPIView

from accounts import views as v
from accounts.health import live, ready
from accounts.http import error_body

urlpatterns = [
    path("api/v1/", include("measurement.urls")),
    path("api/v1/", include("data_rights.urls")),
    path("api/v1/", include("notifications.urls")),
    path("api/v1/", include("materials.urls")),
    path("api/v1/", include("finances.urls")),
    path("api/v1/", include("discussions.urls")),
    path("api/v1/", include("preparation.urls")),
    path("api/v1/", include("events.urls")),
    path("health/live/", live),
    path("health/ready/", ready),
    path("api/schema/", SpectacularAPIView.as_view(), name="schema"),
]
for route, view in [
    ("auth/csrf", v.CsrfView),
    ("auth/register", v.RegisterView),
    ("auth/verify-email", v.VerifyView),
    ("auth/email-verification", v.ResendView),
    ("auth/login", v.LoginView),
    ("auth/logout", v.LogoutView),
    ("auth/password-reset", v.ResetRequestView),
    ("auth/password-reset/complete", v.ResetCompleteView),
    ("auth/reauthenticate", v.ReauthenticateView),
    ("me", v.MeView),
    ("me/email-change", v.EmailChangeView),
    ("me/sessions", v.SessionsView),
    ("me/sessions/<uuid:session_id>", v.RevokeSessionView),
    ("accounts", v.SearchView),
]:
    urlpatterns.append(path("api/v1/" + route, view.as_view()))


def not_found(request, exception):
    return JsonResponse(error_body(request, "NOT_FOUND"), status=404)


def server_error(request):
    return JsonResponse(error_body(request, "INTERNAL_ERROR"), status=500)


handler404 = not_found
handler500 = server_error
