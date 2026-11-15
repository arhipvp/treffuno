from django.urls import path

from . import views

urlpatterns = [
    path("me/analytics-consent", views.ConsentView.as_view()),
    path("measurement/flows", views.FlowView.as_view()),
    path("measurement/ack", views.AckView.as_view()),
    path("staff/usage", views.UsageView.as_view()),
]
