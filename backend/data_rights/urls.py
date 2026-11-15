from django.urls import path

from . import views

urlpatterns = [
    path("exports", views.Exports.as_view()),
    path("exports/<uuid:export_id>", views.ExportDetail.as_view()),
    path("exports/<uuid:export_id>/download", views.ExportDownload.as_view()),
    path("me/deletion", views.Deletion.as_view()),
    path("auth/mfa/verify", views.VerifyMfa.as_view()),
    path("staff/status", views.StaffStatus.as_view()),
]
