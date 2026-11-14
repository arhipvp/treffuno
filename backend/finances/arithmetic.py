from collections import defaultdict

from accounts.http import DomainError


def split_cents(amount, method, shares):
    """Allocate the full amount without binary floating-point arithmetic."""
    identifiers = [share["member_id"] for share in shares]
    if len(set(identifiers)) != len(identifiers):
        raise DomainError("DUPLICATE_SHARE_MEMBER", 422)
    if method == "exact":
        values = [share["amount_cents"] for share in shares]
        if sum(values) != amount:
            raise DomainError("SPLIT_TOTAL_MISMATCH", 422)
        return dict(zip(identifiers, values, strict=True))

    weights = {
        "equal": lambda share: 1,
        "weights": lambda share: share["weight"],
        "percent": lambda share: share["basis_points"],
    }
    total = sum(weights[method](share) for share in shares)
    if not total or (method == "percent" and total != 10_000):
        raise DomainError("SPLIT_TOTAL_MISMATCH", 422)
    amounts = {}
    remainders = []
    for share in shares:
        identifier = share["member_id"]
        cents, remainder = divmod(amount * weights[method](share), total)
        amounts[identifier] = cents
        remainders.append((-remainder, identifier))
    remainder_count = amount - sum(amounts.values())
    for _, identifier in sorted(remainders)[:remainder_count]:
        amounts[identifier] += 1
    return amounts


def compute(shares, transfers):
    balances = defaultdict(int)
    unsettled = defaultdict(lambda: {"pending_share_cents": 0, "disputed_share_cents": 0})
    for payer, member, cents, state, payer_state in shares:
        if "withdrawn" in (state, payer_state):
            continue
        if state == "approved" and payer_state == "approved":
            balances[payer] += cents
            balances[member] -= cents
        elif cents:
            field = "disputed_share_cents" if state == "disputed" else "pending_share_cents"
            for identifier in {payer, member}:
                unsettled[identifier][field] += cents
    for sender, receiver, cents in transfers:
        balances[sender] += cents
        balances[receiver] -= cents
    return balances, unsettled


def recommendations(balances):
    creditors = sorted([(-cents, identifier) for identifier, cents in balances.items() if cents > 0])
    debtors = sorted([(cents, identifier) for identifier, cents in balances.items() if cents < 0])
    result = []
    creditor = debtor = 0
    while creditor < len(creditors) and debtor < len(debtors):
        credit, receiver = creditors[creditor]
        debt, sender = debtors[debtor]
        amount = min(-credit, -debt)
        result.append({"sender_member_id": sender, "receiver_member_id": receiver, "amount_cents": amount})
        if credit + amount == 0:
            creditor += 1
        else:
            creditors[creditor] = credit + amount, receiver
        if debt + amount == 0:
            debtor += 1
        else:
            debtors[debtor] = debt + amount, sender
    return result
