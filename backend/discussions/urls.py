from django.urls import path

from . import views as v

E = "events/<uuid:event_id>/"
urlpatterns = [
    path(E + "channels", v.Channels.as_view()),
    path(E + "channels/<uuid:channel_id>", v.ChannelDetail.as_view()),
    path(E + "channels/<uuid:channel_id>/messages", v.Messages.as_view()),
    path(E + "channels/<uuid:channel_id>/read", v.Read.as_view()),
    path(E + "messages/<uuid:message_id>", v.MessageDetail.as_view()),
    path(E + "comments", v.Comments.as_view()),
    path(E + "comments/<uuid:comment_id>", v.CommentDetail.as_view()),
    path(E + "history", v.History.as_view()),
]
