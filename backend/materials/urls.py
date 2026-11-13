from django.urls import path

from . import views

event = "events/<uuid:event_id>/"
item = "attachments/<uuid:attachment_id>"
urlpatterns = [
    path(event + "attachments", views.Reserve.as_view()),
    path("me/avatar/uploads", views.AvatarReserve.as_view()),
    path(item, views.AttachmentView.as_view()),
    path(item + "/content", views.Content.as_view()),
    path(item + "/finalize", views.Finalize.as_view()),
    path(item + "/download", views.Download.as_view()),
    path(event + "photos", views.Photos.as_view()),
    path(event + "photos/reorder", views.Reorder.as_view()),
    path(event + "photos/<uuid:photo_id>", views.Photo.as_view()),
]
