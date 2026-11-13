from django.urls import path

from accounts.serializers import StrictSerializer

from . import serializers as s
from . import views as v

root = "events/<uuid:event_id>/"
cost = root + "costs/<uuid:cost_id>"
transfer = root + "transfers/<uuid:transfer_id>"
revisions = type(
    "ExpenseRevisions",
    (v.Revisions, v.cost_action("reviseExpense", s.ReviseExpense)),
    {"__module__": __name__},
)
urlpatterns = [
    path(root + "expense-groups", v.Groups.as_view()),
    path(root + "expense-groups/<uuid:group_id>", v.GroupDetail.as_view()),
    path(root + "costs", v.Costs.as_view()),
    path(cost, v.CostDetail.as_view()),
    path(cost + "/revisions", revisions.as_view()),
    path(cost + "/pay", v.cost_action("payCostItem", s.ExpenseInput).as_view()),
    path(cost + "/payer-confirm", v.cost_action("confirmExpensePayer", s.RevisionDecision).as_view()),
    path(
        cost + "/shares/<uuid:share_id>/respond",
        v.cost_action("approveExpenseShare", s.ShareDecision).as_view(),
    ),
    path(cost + "/void", v.cost_action("voidCostItem", s.FinanceReason).as_view()),
    path(root + "balances", v.Balances.as_view()),
    path(root + "transfers", v.Transfers.as_view()),
    path(transfer, v.TransferDetail.as_view()),
    path(transfer + "/submit", v.transfer_action("submitTransfer", s.TransferSubmit).as_view()),
    path(transfer + "/respond", v.transfer_action("respondTransfer", s.TransferDecision).as_view()),
    path(transfer + "/cancel", v.transfer_action("cancelTransfer", StrictSerializer).as_view()),
    path(transfer + "/correction", v.transfer_action("requestTransferCorrection", s.FinanceReason).as_view()),
    path(
        transfer + "/correction/respond",
        v.transfer_action("respondTransferCorrection", s.TransferDecision).as_view(),
    ),
    path("me/finances", v.Statements.as_view()),
    path("me/finances/<uuid:event_id>", v.StatementDetail.as_view()),
]
