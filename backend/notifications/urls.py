from django.urls import path

from . import views

urlpatterns = [
    path("me/notifications", views.Notices.as_view()),
    path("me/notifications/read", views.MarkRead.as_view()),
    path("me/notification-preferences", views.PreferenceView.as_view()),
    path("events/<uuid:event_id>/calendar", views.CalendarRequest.as_view()),
    path("events/<uuid:event_id>/calendar.ics", views.CalendarFile.as_view()),
    path("guest-invitations/<uuid:invitation_id>/subscription", views.Subscribe.as_view()),
    path("guest-invitations/<uuid:invitation_id>/calendar.ics", views.GuestCalendar.as_view()),
    path("guest-notifications/verify", views.Verify.as_view()),
    path("notifications/unsubscribe", views.Unsubscribe.as_view()),
]
