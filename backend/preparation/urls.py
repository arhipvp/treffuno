from django.urls import path
from rest_framework import serializers

from accounts.serializers import StrictSerializer
from events.serializers import EventDTO

from . import serializers as s
from . import views as v


class ProgramIds(StrictSerializer):
    ids = serializers.ListField(child=serializers.UUIDField(), max_length=1000)


urlpatterns = [path("me/preparation", v.MyPreparationView.as_view())]
for resource, identifier in [
    ("program", "program_item_id"),
    ("tasks", "task_id"),
    ("polls", "poll_id"),
    ("bring", "bring_item_id"),
]:
    urlpatterns += [
        path(f"events/<uuid:event_id>/{resource}", v.resource_view(resource).as_view()),
        path(
            f"events/<uuid:event_id>/{resource}/<uuid:{identifier}>",
            v.resource_view(resource, detail=True).as_view(),
        ),
    ]

for route, operation, resource, body, result in [
    ("program/reorder", "reorderProgram", "program", ProgramIds, s.ProgramList),
    ("reschedule", "rescheduleEvent", None, s.RescheduleInput, EventDTO),
    ("tasks/<uuid:task_id>/assignment", "assignTask", "tasks", s.AssignTask, s.TaskDTO),
    (
        "tasks/<uuid:task_id>/assignment/respond",
        "respondAssignment",
        "tasks",
        s.AssignmentResponse,
        s.TaskDTO,
    ),
    ("tasks/<uuid:task_id>/assignment/release", "releaseAssignment", "tasks", s.Reason, s.TaskDTO),
    ("tasks/<uuid:task_id>/claim", "claimTask", "tasks", StrictSerializer, s.TaskDTO),
    ("tasks/<uuid:task_id>/reopen", "reopenTask", "tasks", s.Reason, s.TaskDTO),
    ("polls/<uuid:poll_id>/open", "openPoll", "polls", StrictSerializer, s.PollDTO),
    ("polls/<uuid:poll_id>/vote", "votePoll", "polls", s.VoteInput, s.PollDTO),
    ("polls/<uuid:poll_id>/close", "closePoll", "polls", s.PollDecision, s.PollDTO),
    ("polls/<uuid:poll_id>/decision", "setPollDecision", "polls", s.PollDecision, s.PollDTO),
    ("polls/<uuid:poll_id>/apply", "applyPollResult", "polls", s.ApplyPoll, EventDTO),
    ("bring/<uuid:bring_item_id>/claim", "claimBringItem", "bring", s.BringClaimInput, s.BringDTO),
    (
        "bring/<uuid:bring_item_id>/claim",
        "releaseBringClaim",
        "bring",
        s.Reason,
        s.BringDTO,
    ),
    (
        "bring/<uuid:bring_item_id>/claims/<uuid:claim_id>/fulfillment",
        "setBringFulfillment",
        "bring",
        s.FulfillmentInput,
        s.BringDTO,
    ),
]:
    method = (
        "put"
        if operation in {"votePoll", "claimBringItem"}
        else "delete"
        if operation == "releaseBringClaim"
        else "post"
    )
    url = "events/<uuid:event_id>/" + route
    cls = v.action_view(operation, resource, body, result, method)
    existing = next((p for p in urlpatterns if str(p.pattern) == url), None)
    if existing:
        cls = type(operation + "Resource", (cls, existing.callback.view_class), {"__module__": __name__})
        urlpatterns[urlpatterns.index(existing)] = path(url, cls.as_view())
    else:
        urlpatterns.append(path(url, cls.as_view()))
