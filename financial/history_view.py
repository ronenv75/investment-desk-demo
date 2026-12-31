from decimal import Decimal, localcontext

from .metrics import context, ratio


def rows(snapshot, fund):
    return [h for h in snapshot["holdings"].values() if h["Fund ID"] == fund]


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
