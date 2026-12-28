from decimal import Decimal, localcontext

from .metrics import context, ratio


def rows(snapshot, fund):
    return [h for h in snapshot["holdings"].values() if h["Fund ID"] == fund]


def snapshot_issue(snapshot, fund):
    c = snapshot.get("reconciliation", {}).get(fund, {})
    if (
        snapshot.get("dictionary") != "0.2"
        or c.get("nav_status") != "ok"
        or c.get("blocked")
        or c.get("pending")
    ):
        return "incomplete_snapshot"
    items = rows(snapshot, fund)
    if not items or len(items) != c.get("holdings"):
        return "incomplete_snapshot"
    ids = {h.get("Security ID") for h in items}
    if not all(ids) or len(ids) != len(items):
        return "unverified_identity"
    return None


def complete(snapshot, fund):
    return snapshot_issue(snapshot, fund) is None


def comparison_issue(current, previous, fund):
    if previous is None:
        return "unavailable_base"
    return snapshot_issue(current, fund) or snapshot_issue(previous, fund)


def missing_reason(now, old, issue):
    if issue == "unavailable_base":
        return issue
    if any(h and not h.get("security") for h in (now, old)) or (
        now and old and now["security"] != old["security"]
    ):
        return "unverified_identity"
    return issue or "missing_position"


def classification(now, old, verified):
    if now and old:
        return (
            "existing"
            if now.get("security")
            and now["security"] == old.get("security")
            and now["fund"] == old["fund"]
            else "missing"
        )
    if verified and (now or old or {}).get("security"):
        return "new" if now else "removed"
    return "missing"


def value_change(now, old):
    if classification(now, old, False) != "existing":
        return None
    with localcontext(context()):
        return now["value"] - old["value"]


def relative_coverage(full, covered):
    if full is None or full <= 0 or covered is None or not 0 <= covered <= full:
        return None
    with localcontext(context()):
        return ratio(100 * covered, full)["display"]


def bond_scope(snapshot, fund, matched):
    """Signed K. Only the matched subset needs a row-level sum."""
    codes = {"009", "010", "012"}
    allocation = snapshot["reconciliation"][fund].get("allocation", {})
    buckets = [b for code, b in allocation.items() if code in codes]
    total = sum(b["count"] for b in buckets)
    bonds = [h for h in rows(snapshot, fund) if h.get("asset_code") in codes]
    covered = [h for h in bonds if h["Security ID"] in matched]
    with localcontext(context()):
        full = None
        if len(bonds) == total and all(
            b["covered"] == b["count"] and b["weight"] is not None for b in buckets
        ):
            full = sum((Decimal(b["weight"]) for b in buckets), Decimal(0))
        weight = None
        if all(h.get("Weight in Total Fund") is not None for h in covered):
            weight = sum(
                (Decimal(h["Weight in Total Fund"]) for h in covered), Decimal(0)
            )
    return full, weight, len(covered), total
