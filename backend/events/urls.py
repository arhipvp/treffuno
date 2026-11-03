from django.urls import path

from accounts.serializers import AckSerializer, StrictSerializer

from . import serializers as s
from . import views as v

urlpatterns = [
    path("events", v.EventsView.as_view()),
    path("events/<uuid:event_id>", v.EventView.as_view()),
    path("events/<uuid:event_id>/settings", v.SettingsView.as_view()),
    path("events/<uuid:event_id>/roles", v.RolesView.as_view()),
    path("events/<uuid:event_id>/ownership", v.OwnershipView.as_view()),
    path("events/<uuid:event_id>/members", v.MembersView.as_view()),
    path("events/<uuid:event_id>/participation", v.ParticipationView.as_view()),
    path("events/<uuid:event_id>/invitations", v.InvitationsView.as_view()),
    path("me/invitations", v.MyInvitationsView.as_view()),
    path("me/invitations/<uuid:invitation_id>", v.MyInvitationView.as_view()),
    path("guest-invitations/<uuid:invitation_id>/preview", v.GuestPreviewView.as_view()),
    path("guest-invitations/<uuid:invitation_id>/respond", v.GuestRespondView.as_view()),
    path("guest-invitations/<uuid:invitation_id>/claim", v.GuestClaimView.as_view()),
    path("shared-invitations/<uuid:share_id>/preview", v.SharePreviewView.as_view()),
    path("shared-invitations/<uuid:share_id>/join", v.ShareJoinView.as_view()),
    path("me/contacts", v.ContactsView.as_view()),
    path("me/contacts/<uuid:contact_id>", v.ContactView.as_view()),
    path("me/contact-suggestions", v.SuggestionsView.as_view()),
    path("me/blocks", v.BlocksView.as_view()),
    path("me/blocks/<uuid:block_id>", v.BlockView.as_view()),
]

# A single domain dispatcher implements these named actions; each binding has an explicit schema.
actions = [
    ("open", "openPlanning", s.Reason, s.EventDTO, "event.info.write"),
    ("complete", "completeEvent", s.Reason, s.EventDTO, "event.archive"),
    ("archive", "archiveEvent", s.Reason, s.EventDTO, "event.archive"),
    ("reopen", "reopenEvent", s.Reason, s.EventDTO, "event.archive"),
    ("cancel", "cancelEvent", s.Reason, s.EventDTO, "event.cancel"),
    ("visibility", "setVisibility", s.Visibility, s.EventDTO, "event.visibility"),
    ("ownership", "createOwnershipOffer", s.OwnershipCreate, s.OwnershipDTO, "event.ownership"),
    ("ownership", "revokeOwnershipOffer", StrictSerializer, AckSerializer, "event.ownership"),
    ("ownership/accept", "acceptOwnership", s.OwnershipAccept, s.EventDTO, "own"),
    ("members/<uuid:member_id>", "updateMemberRole", s.MemberRole, s.MemberDTO, "event.roles.write"),
    ("members/<uuid:member_id>", "removeMember", s.Reason, s.MemberDTO, "members.manage"),
    ("participation", "respondRsvp", s.Rsvp, s.MemberDTO, "own"),
    ("leave", "leaveEvent", s.Reason, s.MemberDTO, "own"),
    ("invitations", "createInvitation", s.InvitationCreate, s.InviteCreatedDTO, "members.invite"),
    ("invitations/<uuid:invitation_id>", "revokeInvitation", s.Reason, AckSerializer, "members.invite"),
    (
        "invitations/<uuid:invitation_id>/rotate",
        "rotateInvitation",
        StrictSerializer,
        s.LinkDTO,
        "members.invite",
    ),
    ("share-link", "createShareLink", StrictSerializer, s.LinkDTO, "members.invite"),
    ("share-link/rotate", "rotateShareLink", StrictSerializer, s.LinkDTO, "members.invite"),
    (
        "members/<uuid:member_id>/approve",
        "approveApplication",
        StrictSerializer,
        s.MemberDTO,
        "members.manage",
    ),
    ("members/<uuid:member_id>/reject", "rejectApplication", s.Reason, s.MemberDTO, "members.manage"),
    (
        "waitlist/<uuid:member_id>/offer",
        "offerWaitlist",
        StrictSerializer,
        s.InviteCreatedDTO,
        "members.manage",
    ),
    ("participation/offer", "acceptSeatOffer", StrictSerializer, s.MemberDTO, "own"),
    ("waitlist/reorder", "reorderWaitlist", s.IdList, AckSerializer, "members.manage"),
    ("participation/waitlist/resume", "resumeWaitlist", StrictSerializer, s.MemberDTO, "own"),
]
for route, operation, body, result, permission in actions:
    method = (
        "put"
        if operation == "setVisibility"
        else "patch"
        if operation == "updateMemberRole"
        else "delete"
        if operation in {"revokeOwnershipOffer", "removeMember", "revokeInvitation"}
        else "post"
    )
    cls = v.action_view(
        operation,
        body,
        result,
        permission,
        method,
        own=permission == "own",
        etag=operation not in {"createInvitation", "createShareLink", "rotateShareLink"},
    )
    url = "events/<uuid:event_id>/" + route
    # Django resolves a URL before the HTTP method: combine methods on shared resources.
    existing = next((p for p in urlpatterns if str(p.pattern) == url), None)
    if existing:
        old = existing.callback.view_class
        combined = type(operation + "Resource", (cls, old), {"__module__": __name__})
        urlpatterns[urlpatterns.index(existing)] = path(url, combined.as_view())
    else:
        urlpatterns.append(path(url, cls.as_view()))
