from django.db.models import Q

from events import services as d
from events.models import Membership
from preparation import core as p

from . import access, arithmetic, services
from .models import FinanceState, Transfer


def version(obj):
    return {"id": obj.pk, "revision": obj.revision, "etag": d.tag(obj)}


class Projection:
    def __init__(self, event, member, scope, personal_only=False):
        self.event = event
        self.member = member
        self.scope = scope
        self.personal_only = personal_only
        self.rights = d.permissions(event, member)
        self.people = {member.pk: member}

    def person(self, identifier, counterparty=False):
        if identifier not in self.people:
            self.people[identifier] = Membership.objects.select_related("account").get(pk=identifier)
        row = self.people[identifier]
        own = identifier == self.member.pk
        visible = own or self.rights.get("members.view") or (counterparty and self.scope == "own")
        return {
            "member_id": identifier,
            "name": row.account.display_name
            if visible and row.account_id and row.account.state == "active"
            else "",
            "is_self": own,
            "former": row.state != "accepted",
        }

    def group(self, group):
        edit = access.can_write(self.event, self.member) and access.organizer(self.event, self.member)
        return {
            **version(group),
            "title": group.title,
            "sort_key": group.sort_key,
            "allowed_actions": ["edit", "delete"]
            if edit
            and self.rights.get("finances.edit.any")
            and (self.scope == "all" or group.author_id == self.member.pk)
            else [],
        }

    def expense(self, revision, current):
        shares = list(revision.shares.all())
        payer_self = revision.payer_id == self.member.pk
        owns = payer_self or any(share.member_id == self.member.pk for share in shares)
        authored = revision.item.author_id == self.member.pk and not self.personal_only
        if self.scope != "all" and not owns and not authored:
            return None
        payer_review = payer_self and current and revision.payer_state == "pending"
        visible_shares = (
            shares
            if self.scope == "all" or payer_review
            else [share for share in shares if share.member_id == self.member.pk]
        )
        return {
            **version(revision),
            "number": revision.number,
            "title": revision.title,
            "payer_member_id": revision.payer_id,
            "payer": self.person(revision.payer_id, counterparty=owns),
            "amount_cents": revision.amount_cents,
            "occurred_on": revision.occurred_on,
            "method": revision.method,
            "payer_state": revision.payer_state,
            "policy_snapshot": revision.policy_snapshot,
            "reason": revision.reason if self.scope == "all" or payer_self else "",
            "is_void": revision.is_void,
            "superseded": revision.superseded_at is not None,
            "shares": [
                self.share(share, current and revision.payer_state == "approved") for share in visible_shares
            ],
            "allowed_actions": ["confirm_payer"]
            if payer_self and current and revision.payer_state == "pending"
            else [],
        }

    def share(self, share, current):
        own = share.member_id == self.member.pk
        allowed = []
        if current and own and share.amount_cents and share.state != "withdrawn":
            if share.state != "approved":
                allowed.append("approve")
            if share.state != "disputed":
                allowed.append("dispute")
        return {
            **version(share),
            "member_id": share.member_id,
            "member": self.person(share.member_id),
            "amount_cents": share.amount_cents,
            "state": share.state,
            "reason": share.reason if own or self.scope == "all" else "",
            "decision_basis": share.decision_basis,
            "input_weight": share.input_weight,
            "basis_points": share.basis_points,
            "allowed_actions": allowed,
        }

    def cost(self, item):
        from materials.access import refs

        revision = item.active_expense_revision
        expense = self.expense(revision, item.state == "paid") if revision else None
        allowed = []
        if (
            not self.personal_only
            and not item.deleted
            and item.state == "planned"
            and access.can_edit(item, self.member)
        ):
            allowed += ["edit", "delete"]
            if access.can_create(self.event, self.member, actual=True):
                allowed.append("pay")
        if (
            not self.personal_only
            and not item.deleted
            and item.state == "paid"
            and access.can_edit(item, self.member, actual=True)
        ):
            allowed += ["edit", "void"]
            if access.can_revise(item, self.member):
                allowed.append("revise")
        task = (
            item.task_id
            if not self.personal_only
            and item.task_id
            and not item.task.deleted
            and self.rights.get("event.view")
            else None
        )
        if task and not p.can_read(self.event, self.member.account, "tasks"):
            task = None
        public_metadata = (
            self.scope == "all"
            or (item.author_id == self.member.pk and not self.personal_only)
            or (revision and revision.payer_id == self.member.pk)
        )
        show_workspace_metadata = not self.personal_only and (not revision or expense is not None)
        return {
            **version(item),
            "attachments": [] if item.deleted else refs("cost_item", item.pk, self.member.account),
            "title": item.title if not revision or expense else "",
            "note": item.note if public_metadata else "",
            "group_id": item.group_id if show_workspace_metadata else None,
            "task_id": task if show_workspace_metadata else None,
            "estimated_amount_cents": item.estimated_amount_cents if public_metadata else None,
            "state": item.state,
            "expense_revision_id": expense["id"] if expense else None,
            "expense": expense,
            "allowed_actions": allowed,
        }

    def transfer(self, value):
        sender = value.sender_id == self.member.pk
        receiver = value.receiver_id == self.member.pk
        related = sender or receiver
        corrections = list(value.corrections.order_by("created_at", "id"))
        pending = next((row for row in corrections if row.state == "pending"), None)
        allowed = []
        if sender and value.state == "draft":
            allowed.append("submit")
        if sender and value.state in {"draft", "pending"}:
            allowed.append("cancel")
        if receiver and value.state == "pending":
            allowed += ["confirm", "reject"]
        if related and value.state == "confirmed" and value.sender.account_id and value.receiver.account_id:
            if not pending:
                allowed.append("request_correction")
            elif pending.requested_by_id != self.member.pk:
                allowed.append("respond_correction")
        return {
            **version(value),
            "sender_member_id": value.sender_id,
            "receiver_member_id": value.receiver_id,
            "sender": self.person(value.sender_id, counterparty=related),
            "receiver": self.person(value.receiver_id, counterparty=related),
            "amount_cents": value.amount_cents,
            "occurred_on": value.occurred_on,
            "note": value.note,
            "state": value.state,
            "has_pending_duplicate": value.has_pending_duplicate,
            "response_reason": value.response_reason,
            "corrections": [
                {
                    **version(row),
                    "requested_by": row.requested_by_id,
                    "responded_by": row.responded_by_id,
                    "state": row.state,
                    "reason": row.reason,
                    "response_reason": row.response_reason,
                }
                for row in corrections
            ],
            "allowed_actions": allowed,
        }

    def balances(self):
        balances, unsettled = services.snapshot(self.event)
        pending = Transfer.objects.filter(event=self.event, state="pending")
        candidates = arithmetic.recommendations(balances)
        if self.scope == "own":
            identifiers = [self.member.pk]
            pending = pending.filter(Q(sender=self.member) | Q(receiver=self.member))
            candidates = [
                row
                for row in candidates
                if self.member.pk in {row["sender_member_id"], row["receiver_member_id"]}
            ]
        else:
            identifiers = sorted(balances.keys() | unsettled.keys() | {self.member.pk})
        self.people.update(
            {row.pk: row for row in Membership.objects.filter(pk__in=identifiers).select_related("account")}
        )
        rows = [
            {
                "member": self.person(identifier),
                "member_id": identifier,
                "balance_cents": balances[identifier],
                **unsettled[identifier],
            }
            for identifier in identifiers
        ]
        result = {
            "scope": self.scope,
            "currency": "EUR",
            "balances": rows,
            "recommendations": [
                {
                    **row,
                    "sender": self.person(row["sender_member_id"], counterparty=True),
                    "receiver": self.person(row["receiver_member_id"], counterparty=True),
                }
                for row in candidates
            ],
            "incomplete": any(row["pending_share_cents"] or row["disputed_share_cents"] for row in rows)
            or pending.exists(),
            "allowed_actions": ["record_transfer"] if access.prior_financial_fact(self.member) else [],
        }
        if self.scope == "all":
            result["finance_revision"] = (
                FinanceState.objects.filter(event=self.event).values_list("revision", flat=True).first() or 0
            )
        return result
